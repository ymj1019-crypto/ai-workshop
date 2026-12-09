"""DART 공시 원장 — ``dart_corp_map`` · ``dart_filing`` 의 스키마와 PIT 규칙.

AF-G0 2순위 구현(무극이 설계 §3.2.1·§3.5). 이 모듈이 고정하는 것은 다섯이다.

1. **공시 식별** — ``rcept_no``(14자리)의 **앞 8자리 = 접수일**(``rcept_dt``),
   ``published_at = rcept_dt``. 접수번호가 곧 시점의 근거다.
2. **``available_at`` 3단** — ①원문의 접수시각(정밀) ②접수일이 장 종료 후임이
   확인될 때 ``rcept_dt 18:00`` ③**기본값 ``rcept_dt + 1일 00:00 KST``**.
   늦게 아는 것은 안전하고, 이르게 아는 것은 look-ahead다.
3. **정정 6분류 + 철회 = enum 8값** — ``report_nm`` 접두어와 ``rm``으로 결정한다.
   기재정정만 **정정 접수일부터 새 값**이고, 첨부정정·첨부추가는 값이 바뀌지
   않는다. 정정명령부과·정정제출요구는 값 대체가 아니라 신뢰도 하향, 철회는
   철회 접수일부터 원공시 무효다.
4. **``rm``은 조회 시점 상태다** — 나중에 정정이 나오면 과거 행의 ``rm``에도
   ``정``이 붙는다. 그래서 ``rm_ascollected``로 수집 시각의 값을 보존하고,
   정정 관계는 ``rcept_no``·``parent_rcept_no``로만 복원한다.
5. **중복 접수번호는 1행** — 같은 ``rcept_no``가 두 유형 질의(``I``·``B``)에
   나오면 ``pblntf_ty_q``를 ``I+B``로 연결한다. 응답 행에는 공시유형 필드가
   없으므로 "어떤 질의로 받았나"를 남겨야 나중에 복원된다.

원공시/정정본의 **값 선택**은 :func:`effective_facts`가 한다. 정정 전 판을
지우지 않고 ``available_at ≤ t``인 판 중 마지막을 고른다(append-only).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

__all__ = [
    "KST",
    "CORRECTION_TYPES",
    "PBLNTF_TYPES",
    "CORRECTION_PREFIXES",
    "VALUE_EFFECTS",
    "DART_FILING_COLUMNS",
    "DART_CORP_MAP_COLUMNS",
    "FilingRow",
    "CorpMapRow",
    "rcept_dt_from_rcept_no",
    "strip_correction_prefix",
    "classify_correction",
    "available_at",
    "resolve_ticker",
    "filing_from_list_row",
    "filing_from_row",
    "merge_duplicate_filings",
    "link_corrections",
    "count_correction_types",
    "effective_facts",
    "FilingTimeline",
]

KST = timezone(timedelta(hours=9))

#: 정정 6분류 + 원공시 + 철회 = **8값**. 자유 문자열을 쓰지 않는다.
CORRECTION_TYPES: Tuple[str, ...] = (
    "NONE",              # 원공시(접두어 없음)
    "CORRECTION",        # [기재정정] — 정정 접수일부터 새 값
    "ATTACH_FIX",        # [첨부정정] — 값 유지
    "ATTACH_ADD",        # [첨부추가] — 값 유지
    "ORDER_CORRECT",     # [정정명령부과] — 값 대체 아님, 신뢰도 하향
    "REQUEST_CORRECT",   # [정정제출요구] — 위와 같음
    "TERMS_FIX",         # [발행조건확정] — CB·유증 조건 확정(새 행)
    "WITHDRAWAL",        # rm 에 '철' — 접수일부터 원공시 무효
)

#: ``list.json`` 질의에 쓰는 4유형. 행에는 유형 필드가 없으므로 질의값을 남긴다.
PBLNTF_TYPES: Tuple[str, ...] = ("A", "B", "I", "J")

#: 접두어 → 정정 유형. **순서가 중요하다**(더 긴 접두어를 먼저 본다).
CORRECTION_PREFIXES: Tuple[Tuple[str, str], ...] = (
    ("[기재정정]", "CORRECTION"),
    ("[첨부정정]", "ATTACH_FIX"),
    ("[첨부추가]", "ATTACH_ADD"),
    ("[정정명령부과]", "ORDER_CORRECT"),
    ("[정정제출요구]", "REQUEST_CORRECT"),
    ("[발행조건확정]", "TERMS_FIX"),
    ("[정정]", "CORRECTION"),          # 표기가 짧은 원문 대응(값 대체로 본다)
)

#: 정정 유형별 "값 처리". ``REPLACE``만 새 값이 유효해진다.
VALUE_EFFECTS: Mapping[str, str] = {
    "NONE": "DEFINE",           # 그 시점 유효값
    "CORRECTION": "REPLACE",    # 정정 접수일부터 새 값
    "ATTACH_FIX": "KEEP",       # 값 유지(이력만)
    "ATTACH_ADD": "KEEP",       # 값 유지(이력만)
    "ORDER_CORRECT": "FLAG",    # 값 대체 아님 — 신뢰도 하향
    "REQUEST_CORRECT": "FLAG",  # 위와 같음
    "TERMS_FIX": "CONFIRM",     # 조건 확정(새 행)
    "WITHDRAWAL": "VOID",       # 철회 접수일부터 원공시 무효
}

#: SnapshotStore의 ``DATASET_COLUMNS``와 같은 순서. (store.py가 이 값을 읽는다)
DART_FILING_COLUMNS: Tuple[str, ...] = (
    "ticker", "corp_code", "rcept_no", "rcept_dt", "report_nm",
    "correction_type", "parent_rcept_no", "rm_ascollected", "corp_cls",
    "pblntf_ty_q", "stock_code_raw", "flr_nm", "collected_at", "model_version",
)

DART_CORP_MAP_COLUMNS: Tuple[str, ...] = (
    "corp_code", "corp_name", "stock_code", "modify_date", "snapshot_date",
)

_RCEPT_NO_RE = re.compile(r"^\d{14}$")
_PREFIX_RE = re.compile(r"^\s*(\[[^\]]+\])")
#: 접두어가 아닌 대괄호(예: ``[정정]`` 외 서식)를 구분하기 위한 허용 목록.
_KNOWN_PREFIXES = {prefix for prefix, _ in CORRECTION_PREFIXES}

_CORP_CLS_MARKET = {"Y": "KOSPI", "K": "KOSDAQ", "N": "KONEX", "E": "ETC"}


class DartLedgerError(ValueError):
    """원장 행이 계약(스키마)을 어겼다."""


# ---------------------------------------------------------------------------
# rcept_no · 접수일
# ---------------------------------------------------------------------------

def rcept_dt_from_rcept_no(rcept_no: str) -> date:
    """``rcept_no`` 앞 8자리 → 접수일. 형식이 아니면 ``DartLedgerError``."""

    text = str(rcept_no).strip()
    if not _RCEPT_NO_RE.match(text):
        raise DartLedgerError(f"rcept_no는 14자리 숫자다: {rcept_no!r}")
    try:
        return date(int(text[0:4]), int(text[4:6]), int(text[6:8]))
    except ValueError as exc:
        raise DartLedgerError(f"rcept_no 앞 8자리가 날짜가 아니다: {rcept_no!r}") from exc


def strip_correction_prefix(report_nm: str) -> Tuple[str, str]:
    """``(접두어, 접두어를 뗀 제목)``. 접두어가 없으면 ``("", 원문)``."""

    text = str(report_nm or "")
    match = _PREFIX_RE.match(text)
    if not match:
        return "", text.strip()
    prefix = match.group(1)
    if prefix not in _KNOWN_PREFIXES:
        return "", text.strip()
    return prefix, text[match.end():].strip()


def classify_correction(report_nm: str, rm: str = "") -> str:
    """``report_nm`` 접두어와 ``rm`` → ``correction_type`` (8값 enum).

    ``rm``에 ``철``이 있으면 접두어보다 우선해 ``WITHDRAWAL``이다(철회가 최종 상태).
    모르는 접두어는 원공시(``NONE``)로 두고, 그 사실은
    :func:`correction_note`가 드러낸다 — 추정해서 정정으로 만들지 않는다.
    """

    if "철" in str(rm or ""):
        return "WITHDRAWAL"
    prefix, _ = strip_correction_prefix(report_nm)
    for known, kind in CORRECTION_PREFIXES:
        if prefix == known:
            return kind
    return "NONE"


def correction_note(report_nm: str, rm: str = "") -> str:
    """분류 근거 한 줄(감사용). 분류할 수 없는 접두어는 ``UNKNOWN_PREFIX``."""

    prefix, _ = strip_correction_prefix(report_nm)
    if "철" in str(rm or ""):
        return "rm에 '철' → WITHDRAWAL"
    if not prefix:
        return ""
    for known, kind in CORRECTION_PREFIXES:
        if prefix == known:
            return f"{prefix} → {kind}"
    return f"UNKNOWN_PREFIX:{prefix}"


# ---------------------------------------------------------------------------
# available_at
# ---------------------------------------------------------------------------

def available_at(
    published_at: "date | datetime",
    *,
    receipt_time: Optional[datetime] = None,
    after_close: bool = False,
) -> datetime:
    """공시를 "그 시점에 알 수 있었다"고 볼 수 있는 가장 이른 시각(KST).

    1. ``receipt_time``이 있으면 그 값(정밀). tz가 없으면 KST로 본다.
    2. 접수일만 있고 **장 종료 후 접수임이 확인**되면 그날 18:00.
    3. 그 외(시각 미상) → **접수일 + 1일 00:00 KST**(보수·기본값).
    """

    if isinstance(published_at, datetime):
        day = published_at.date()
    else:
        day = published_at
    if receipt_time is not None:
        moment = receipt_time
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=KST)
        return moment.astimezone(KST)
    if after_close:
        return datetime.combine(day, time(18, 0), tzinfo=KST)
    return datetime.combine(day + timedelta(days=1), time(0, 0), tzinfo=KST)


# ---------------------------------------------------------------------------
# rows
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CorpMapRow:
    """``dart_corp_map`` 한 행 — 회사↔종목 매핑 스냅샷(덮어쓰지 않는다)."""

    corp_code: str
    corp_name: str
    stock_code: str
    modify_date: str
    snapshot_date: str

    def row(self) -> Dict[str, str]:
        return {
            "corp_code": self.corp_code,
            "corp_name": self.corp_name,
            "stock_code": self.stock_code,
            "modify_date": self.modify_date,
            "snapshot_date": self.snapshot_date,
        }


@dataclass(frozen=True)
class FilingRow:
    """``dart_filing`` 한 행 = 1 접수."""

    corp_code: str
    rcept_no: str
    rcept_dt: date
    report_nm: str
    correction_type: str = "NONE"
    parent_rcept_no: str = ""
    rm_ascollected: str = ""
    corp_cls: str = ""
    pblntf_ty_q: str = ""
    stock_code_raw: str = ""
    flr_nm: str = ""
    ticker: str = ""
    market: str = "ETC"
    collected_at: str = ""
    model_version: str = "dart-ledger-v1"
    notes: Tuple[str, ...] = field(default=(), compare=False)

    # -- 파생 -----------------------------------------------------------
    @property
    def published_at(self) -> date:
        return self.rcept_dt

    @property
    def available_at(self) -> datetime:
        """행만으로 아는 시각 — 시각 미상이므로 3순위(접수일 + 1일 00:00)."""

        return available_at(self.rcept_dt)

    @property
    def value_effect(self) -> str:
        return VALUE_EFFECTS[self.correction_type]

    @property
    def base_report_nm(self) -> str:
        return strip_correction_prefix(self.report_nm)[1]

    def with_note(self, note: str) -> "FilingRow":
        if not note or note in self.notes:
            return self
        return replace(self, notes=self.notes + (note,))

    def row(self) -> Dict[str, str]:
        if self.correction_type not in CORRECTION_TYPES:
            raise DartLedgerError(f"correction_type이 enum 밖이다: {self.correction_type!r}")
        if not _RCEPT_NO_RE.match(self.rcept_no):
            raise DartLedgerError(f"rcept_no 형식 오류: {self.rcept_no!r}")
        if rcept_dt_from_rcept_no(self.rcept_no) != self.rcept_dt:
            raise DartLedgerError(
                f"{self.rcept_no}: rcept_no 앞 8자리와 rcept_dt가 다르다({self.rcept_dt})"
            )
        return {
            "ticker": self.ticker,
            "corp_code": self.corp_code,
            "rcept_no": self.rcept_no,
            "rcept_dt": self.rcept_dt.isoformat(),
            "report_nm": self.report_nm,
            "correction_type": self.correction_type,
            "parent_rcept_no": self.parent_rcept_no,
            "rm_ascollected": self.rm_ascollected,
            "corp_cls": self.corp_cls,
            "pblntf_ty_q": self.pblntf_ty_q,
            "stock_code_raw": self.stock_code_raw,
            "flr_nm": self.flr_nm,
            "collected_at": self.collected_at,
            "model_version": self.model_version,
        }


def _normalize_de(value: object) -> date:
    text = str(value or "").strip()
    if not text:
        raise DartLedgerError("rcept_dt가 비어 있다")
    for fmt in ("%Y%m%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise DartLedgerError(f"rcept_dt 형식 오류: {value!r}")


def resolve_ticker(
    stock_code_raw: str,
    corp_code: str,
    *,
    corp_map: Optional[Mapping[str, str]] = None,
) -> Tuple[str, str, Tuple[str, ...]]:
    """``(ticker, 시장, notes)`` — ⑴ 응답 ``stock_code`` ⑵ corp_map 최신 ⑶ 없음.

    시장은 ``corp_cls``로 정하지 않는다(그 값은 질의 분류다). 응답의 종목코드
    유무만으로 ``ETC``를 가른다 — ticker가 없으면 ``ETC``(corp_code만 남는다).
    """

    notes: List[str] = []
    text = str(stock_code_raw or "").strip()
    if re.fullmatch(r"[0-9A-Z]{6}", text):
        return text, "", ()
    if text:
        notes.append(f"UNEXPECTED_STOCK_CODE:{text}")
    mapped = str((corp_map or {}).get(corp_code, "")).strip()
    if re.fullmatch(r"[0-9A-Z]{6}", mapped):
        notes.append("TICKER_FROM_CORP_MAP")
        return mapped, "", tuple(notes)
    notes.append("NO_STOCK_CODE")
    return "", "ETC", tuple(notes)


def filing_from_list_row(
    raw: Mapping[str, object],
    *,
    pblntf_ty: str,
    corp_map: Optional[Mapping[str, str]] = None,
    collected_at: str = "",
) -> FilingRow:
    """``list.json`` 응답 한 행 → :class:`FilingRow`.

    ``pblntf_ty_q``는 **질의에 쓴** 유형이다(행에 유형 필드가 없다).
    ``ticker``가 없으면 시장을 ``ETC``로 두고 ``corp_code``만 남긴다.
    """

    if pblntf_ty not in PBLNTF_TYPES:
        raise DartLedgerError(f"pblntf_ty는 {PBLNTF_TYPES} 중 하나다: {pblntf_ty!r}")
    corp_code = str(raw.get("corp_code", "")).strip()
    if not re.fullmatch(r"\d{8}", corp_code):
        raise DartLedgerError(f"corp_code는 8자리 숫자다: {corp_code!r}")
    rcept_no = str(raw.get("rcept_no", "")).strip()
    rcept_dt = rcept_dt_from_rcept_no(rcept_no)
    raw_dt = str(raw.get("rcept_dt", "")).strip()
    if raw_dt and _normalize_de(raw_dt) != rcept_dt:
        raise DartLedgerError(f"{rcept_no}: rcept_no와 rcept_dt({raw_dt})가 다르다")
    stock_code_raw = str(raw.get("stock_code", "") or "").strip()
    ticker, market, notes = resolve_ticker(stock_code_raw, corp_code, corp_map=corp_map)
    if not market:
        market = _CORP_CLS_MARKET.get(str(raw.get("corp_cls", "")).strip(), "")
    report_nm = str(raw.get("report_nm", "")).strip()
    rm = str(raw.get("rm", "") or "").strip()
    correction_type = classify_correction(report_nm, rm)
    row = FilingRow(
        corp_code=corp_code,
        rcept_no=rcept_no,
        rcept_dt=rcept_dt,
        report_nm=report_nm,
        correction_type=correction_type,
        rm_ascollected=rm,
        corp_cls=str(raw.get("corp_cls", "")).strip(),
        pblntf_ty_q=pblntf_ty,
        stock_code_raw=stock_code_raw,
        flr_nm=str(raw.get("flr_nm", "")).strip(),
        ticker=ticker,
        market=market or "ETC",
        collected_at=collected_at,
    )
    for note in notes:
        row = row.with_note(note)
    note = correction_note(report_nm, rm)
    if note.startswith("UNKNOWN_PREFIX"):
        row = row.with_note(note)
    return row


def merge_duplicate_filings(rows: Iterable[FilingRow]) -> List[FilingRow]:
    """같은 ``rcept_no``는 1행으로 합치고 ``pblntf_ty_q``를 ``I+B``로 연결한다.

    합칠 때 값이 다르면 **모순**이므로 ``DartLedgerError``다(같은 접수번호는
    같은 공시다). 타입 질의만 다를 수 있다.
    """

    order = {name: i for i, name in enumerate(PBLNTF_TYPES)}
    merged: Dict[str, FilingRow] = {}
    for row in rows:
        current = merged.get(row.rcept_no)
        if current is None:
            merged[row.rcept_no] = row
            continue
        for attr in ("corp_code", "rcept_dt", "report_nm", "correction_type", "rm_ascollected"):
            if getattr(current, attr) != getattr(row, attr):
                raise DartLedgerError(
                    f"{row.rcept_no}: 같은 접수번호인데 {attr}가 다르다 "
                    f"({getattr(current, attr)!r} vs {getattr(row, attr)!r})"
                )
        types = sorted(set(current.pblntf_ty_q.split("+")) | set(row.pblntf_ty_q.split("+"))
                       - {""}, key=lambda t: order.get(t, len(order)))
        merged[row.rcept_no] = replace(
            current,
            pblntf_ty_q="+".join(types),
            notes=tuple(dict.fromkeys(current.notes + row.notes)),
        )
    return sorted(merged.values(), key=lambda r: (r.rcept_dt, r.rcept_no))


def link_corrections(rows: Sequence[FilingRow]) -> List[FilingRow]:
    """정정 행에 ``parent_rcept_no``(원공시)를 붙인다.

    같은 ``(corp_code, 접두어를 뗀 제목)``의 **더 이른 원공시(NONE)** 가 부모다.
    원공시가 없으면 가장 가까운 더 이른 같은 제목 행을 부모로 두고
    ``ORPHAN_CORRECTION`` 노트를 남긴다(추정으로 원공시를 만들지 않는다).
    부모 후보가 둘 이상이면 가장 늦은·큰 접수번호를 고르고 ``AMBIGUOUS_PARENT``.
    """

    by_key: Dict[Tuple[str, str], List[FilingRow]] = {}
    for row in rows:
        by_key.setdefault((row.corp_code, row.base_report_nm), []).append(row)
    for bucket in by_key.values():
        bucket.sort(key=lambda r: (r.rcept_dt, r.rcept_no))

    out: List[FilingRow] = []
    for row in rows:
        if row.correction_type == "NONE":
            out.append(row)
            continue
        bucket = [r for r in by_key[(row.corp_code, row.base_report_nm)]
                  if (r.rcept_dt, r.rcept_no) < (row.rcept_dt, row.rcept_no)]
        roots = [r for r in bucket if r.correction_type == "NONE"]
        candidates = roots or bucket
        if not candidates:
            out.append(row.with_note("ORPHAN_CORRECTION"))
            continue
        parent = candidates[-1]
        updated = replace(row, parent_rcept_no=parent.rcept_no)
        if not roots:
            updated = updated.with_note("ORPHAN_CORRECTION")
        elif len(roots) > 1:
            updated = updated.with_note("AMBIGUOUS_PARENT")
        out.append(updated)
    return out


def count_correction_types(rows: Iterable[FilingRow]) -> Dict[str, int]:
    """유형별 분포 — ``rm`` 값 집합(§9 #9)을 대신하지 않고 **관측된 것만** 센다."""

    counts = {kind: 0 for kind in CORRECTION_TYPES}
    for row in rows:
        counts[row.correction_type] = counts.get(row.correction_type, 0) + 1
    return counts


# ---------------------------------------------------------------------------
# PIT 값 선택 — append-only
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FilingTimeline:
    """한 논리 공시(= 원공시 1건과 그 정정들)의 시점별 상태.

    ``versions``는 ``(available_at, correction_type, rcept_no)`` 오름차순이다.
    """

    root_rcept_no: str
    versions: Tuple[Tuple[datetime, str, str], ...]

    def value_at(self, t: datetime) -> Optional[str]:
        """``t``에 유효한 판의 ``rcept_no``. 없으면 ``None``.

        ``REPLACE``/``DEFINE``/``CONFIRM`` 판만 값을 정의한다. ``KEEP``은 이력만,
        ``FLAG``는 값 대체가 아니다. ``VOID``가 ``t`` 이전이면 무효다.
        """

        chosen: Optional[str] = None
        for moment, kind, rcept_no in self.versions:
            if moment > t:
                break
            effect = VALUE_EFFECTS[kind]
            if effect == "VOID":
                chosen = None
            elif effect in ("DEFINE", "REPLACE", "CONFIRM"):
                chosen = rcept_no
        return chosen

    def voided_at(self) -> Optional[datetime]:
        for moment, kind, _ in self.versions:
            if kind == "WITHDRAWAL":
                return moment
        return None

    def flags_at(self, t: datetime) -> Tuple[str, ...]:
        flags: List[str] = []
        seen_correction = any(kind == "CORRECTION" and moment <= t for moment, kind, _ in self.versions)
        if seen_correction:
            flags.append("RESTATED")
        if any(kind in ("ORDER_CORRECT", "REQUEST_CORRECT") and moment <= t
               for moment, kind, _ in self.versions):
            flags.append("ORDER_CORRECTED")
        voided = self.voided_at()
        if voided is not None and voided <= t:
            flags.append("VOIDED")
        return tuple(flags)


def _facts_root(row: Mapping[str, str]) -> str:
    return str(row.get("parent_rcept_no") or row.get("rcept_no") or "")


def _normalize_filing(item: "Mapping[str, str] | FilingRow") -> FilingRow:
    """저장 행(dict)도 :class:`FilingRow`로 올린다 — 원장 규칙을 한 곳에서 적용한다."""

    if isinstance(item, FilingRow):
        return item
    rcept_no = str(item.get("rcept_no", ""))
    return FilingRow(
        corp_code=str(item.get("corp_code", "")),
        rcept_no=rcept_no,
        rcept_dt=_normalize_de(item.get("rcept_dt") or rcept_no[:8]),
        report_nm=str(item.get("report_nm", "")),
        correction_type=str(item.get("correction_type", "NONE")) or "NONE",
        parent_rcept_no=str(item.get("parent_rcept_no", "") or ""),
        rm_ascollected=str(item.get("rm_ascollected", "") or ""),
        corp_cls=str(item.get("corp_cls", "") or ""),
        pblntf_ty_q=str(item.get("pblntf_ty_q", "") or ""),
        stock_code_raw=str(item.get("stock_code_raw", "") or ""),
        flr_nm=str(item.get("flr_nm", "") or ""),
        ticker=str(item.get("ticker", "") or ""),
        market=str(item.get("market", "ETC") or "ETC"),
        collected_at=str(item.get("collected_at", "") or ""),
        model_version=str(item.get("model_version", "dart-ledger-v1") or "dart-ledger-v1"),
    )


def filing_from_row(row: Mapping[str, str]) -> FilingRow:
    """저장된 ``dart_filing`` 한 행 → :class:`FilingRow`.

    재개(resume)에서 **이미 쌓인 파티션의 행과 새로 받은 행을 합칠 때** 쓴다.
    저장 행은 문자열 그대로이므로 원장 규칙(:class:`FilingRow`)으로 되돌려
    ``merge_duplicate_filings``·``link_corrections``를 같은 기준으로 적용한다.
    """

    return _normalize_filing(row)


def build_timelines(
    filings: Iterable[Mapping[str, str] | FilingRow],
) -> Dict[str, FilingTimeline]:
    """``root rcept_no`` → :class:`FilingTimeline`. 입력 순서에 의존하지 않는다.

    정정 행에 ``parent_rcept_no``가 비어 있으면(수집 누락·부분 범위) 같은
    회사·같은 제목의 더 이른 원공시로 **여기서 연결**한다. 연결하지 않으면
    정정본이 별개의 논리 공시가 되어 원공시 값이 영원히 남는다.
    """

    rows = [_normalize_filing(item) for item in filings]
    unlinked = [r for r in rows if r.correction_type != "NONE" and not r.parent_rcept_no]
    if unlinked:
        linked = {r.rcept_no: r for r in link_corrections(rows)}
        rows = [
            linked[r.rcept_no] if (r.correction_type != "NONE" and not r.parent_rcept_no) else r
            for r in rows
        ]

    buckets: Dict[str, List[Tuple[datetime, str, str]]] = {}
    for row in rows:
        if row.correction_type not in CORRECTION_TYPES:
            raise DartLedgerError(f"correction_type이 enum 밖이다: {row.correction_type!r}")
        root = row.parent_rcept_no or row.rcept_no
        buckets.setdefault(root, []).append((row.available_at, row.correction_type, row.rcept_no))
    return {
        root: FilingTimeline(root_rcept_no=root, versions=tuple(sorted(versions)))
        for root, versions in buckets.items()
    }


def effective_facts(
    facts: Sequence[Mapping[str, str]],
    filings: Iterable[Mapping[str, str] | FilingRow],
    t: datetime,
) -> Tuple[List[Dict[str, str]], List[str]]:
    """``t`` 시점에 유효한 fact 행만 고른다(원장 append-only).

    - 정정된 계약은 **정정 접수일 이후** 새 금액 하나만 남는다(둘 다 세지 않는다).
    - 철회된 공시는 철회 접수일 이후 창에서 빠지고, 그 이전 시점에는 남는다.
    - ``RESTATED``·``VOIDED``·``ORDER_CORRECTED`` 플래그를 행에 붙인다.

    반환하는 ``dropped``는 이 시점에 **쓰이지 않은 판**이다(더 새 판에 밀렸거나
    철회됐거나 아직 알 수 없다). 지우지 않고 세기만 한다.
    """

    if t.tzinfo is None:
        t = t.replace(tzinfo=KST)
    timelines = build_timelines(filings)
    chosen: Dict[str, Optional[str]] = {
        root: timeline.value_at(t) for root, timeline in timelines.items()
    }
    out: List[Dict[str, str]] = []
    dropped: List[str] = []
    for fact in facts:
        root = _facts_root(fact)
        rcept_no = str(fact.get("rcept_no", ""))
        winner = chosen.get(root, rcept_no)
        if winner is None:
            dropped.append(rcept_no)
            continue
        if winner != rcept_no:
            # 더 새로운 판이 유효하다 — 옛 판은 이 시점에 쓰지 않는다(감사용으로 센다).
            dropped.append(rcept_no)
            continue
        row = dict(fact)
        row.setdefault("flags", "")
        flags = [f for f in str(row.get("flags", "")).split(",") if f]
        flags.extend(timelines[root].flags_at(t))
        row["flags"] = ",".join(dict.fromkeys(flags))
        out.append(row)
    return out, dropped
