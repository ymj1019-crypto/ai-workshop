"""DART 공시 원장 — ``dart_corp_map`` · ``dart_filing`` 의 스키마와 PIT 규칙.

AF-G0 2순위 구현(무극이 설계 §3.2.1·§3.5). 이 모듈이 고정하는 것은 여섯이다.

1. **공시 식별** — ``rcept_no``(14자리)의 **앞 8자리 = 접수번호 날짜**(``rcept_no_dt``).
   OpenDART는 접수번호와 **접수일자**(``rcept_dt``)를 별도 필드로 주고, 둘은
   하루까지 어긋날 수 있다(2026-12-09 실측). 어느 쪽도 다른 쪽으로 덮지 않고
   둘 다 저장한다(:func:`resolve_receipt_dates`).
2. **백테스트 시점(as-of)은 더 늦은 날짜** — ``asof_dt = max(rcept_no_dt, rcept_dt)``.
   원 필드와 섞지 않고 별도 열로 두며, 어떤 경우에도 실제보다 이른 시점을 쓰지
   않는다(미래참조 방지). ``published_at = asof_dt`` 다.
3. **``available_at`` 3단** — ①원문의 접수시각(정밀) ②접수일이 장 종료 후임이
   확인될 때 ``asof_dt 18:00`` ③**기본값 ``asof_dt + 1일 00:00 KST``**.
   늦게 아는 것은 안전하고, 이르게 아는 것은 look-ahead다.
4. **정정 6분류 + 철회 = enum 8값** — ``report_nm`` 접두어와 ``rm``으로 결정한다.
   기재정정만 **정정 접수일부터 새 값**이고, 첨부정정·첨부추가는 값이 바뀌지
   않는다. 정정명령부과·정정제출요구는 값 대체가 아니라 신뢰도 하향, 철회는
   철회 접수일부터 원공시 무효다.
5. **``rm``은 조회 시점 상태다** — 나중에 정정이 나오면 과거 행의 ``rm``에도
   ``정``이 붙는다. 그래서 ``rm_ascollected``로 수집 시각의 값을 보존하고,
   정정 관계는 ``rcept_no``·``parent_rcept_no``로만 복원한다.
6. **중복 접수번호는 1행** — 같은 ``rcept_no``가 다시 오면(두 유형 질의
   ``I``·``B``, 같은 응답의 재수신) 1행으로 병합하고 ``pblntf_ty_q``를 연결하며
   **최신 응답 값**을 쓰되 ``response_count``로 응답 이력을 남긴다. 같은 접수번호의
   필드가 달라도 예외로 중단하지 않고 ``MERGE_CONFLICT:<필드>`` 노트로 드러낸다.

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
    "DART_FILING_UNRESOLVED_COLUMNS",
    "DART_CORP_MAP_COLUMNS",
    "DATE_OK",
    "DATE_MISMATCH",
    "UNRESOLVED_DATE",
    "DATE_STATUSES",
    "ReceiptDates",
    "DateQuality",
    "resolve_receipt_dates",
    "date_quality",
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
    "merge_stored_and_collected",
    "UnresolvedDateError",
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
#: 앞 14개는 이 패치 전 스키마이고, 뒤 5개가 접수일 규칙(as-of·비교일·응답 수)이다.
DART_FILING_COLUMNS: Tuple[str, ...] = (
    "ticker", "corp_code", "rcept_no", "rcept_dt", "report_nm",
    "correction_type", "parent_rcept_no", "rm_ascollected", "corp_cls",
    "pblntf_ty_q", "stock_code_raw", "flr_nm", "collected_at", "model_version",
    "rcept_no_dt", "asof_dt", "date_status", "date_diff_days", "response_count",
)

DART_CORP_MAP_COLUMNS: Tuple[str, ...] = (
    "corp_code", "corp_name", "stock_code", "modify_date", "snapshot_date",
)

#: as-of를 정할 수 없어 원장에 넣지 않은 공시의 분리 보관소(``dart_filing_unresolved``).
DART_FILING_UNRESOLVED_COLUMNS: Tuple[str, ...] = (
    "corp_code", "rcept_no_raw", "rcept_dt_raw", "rcept_no_dt", "report_nm",
    "pblntf_ty_q", "reason", "collected_at", "batch_day", "model_version",
)

#: 접수일 두 값의 관계. ``DATE_MISMATCH``는 저장하되 태깅하고,
#: ``UNRESOLVED_DATE``만 원장 밖으로 분리한다.
DATE_OK = "OK"
DATE_MISMATCH = "DATE_MISMATCH"
UNRESOLVED_DATE = "UNRESOLVED_DATE"
DATE_STATUSES: Tuple[str, ...] = (DATE_OK, DATE_MISMATCH, UNRESOLVED_DATE)

#: 판정 불가 사유 코드 — 자유 문자열을 쓰지 않는다.
UNRESOLVED_REASONS: Tuple[str, ...] = (
    "RCEPT_NO_BROKEN",     # 14자리 숫자/날짜가 아니다
    "RCEPT_DT_MISSING",    # 응답에 접수일자가 없다
    "RCEPT_DT_BROKEN",     # 접수일자 형식이 날짜가 아니다
)

_RCEPT_NO_RE = re.compile(r"^\d{14}$")
_PREFIX_RE = re.compile(r"^\s*(\[[^\]]+\])")
#: 접두어가 아닌 대괄호(예: ``[정정]`` 외 서식)를 구분하기 위한 허용 목록.
_KNOWN_PREFIXES = {prefix for prefix, _ in CORRECTION_PREFIXES}

_CORP_CLS_MARKET = {"Y": "KOSPI", "K": "KOSDAQ", "N": "KONEX", "E": "ETC"}


class DartLedgerError(ValueError):
    """원장 행이 계약(스키마)을 어겼다."""


class UnresolvedDateError(DartLedgerError):
    """접수일을 판정할 수 없다 — 그 공시는 ``UNRESOLVED_DATE``로 분리 보관한다.

    원장 행을 만들지 않고(``asof_dt``를 정할 수 없다), 배치를 완료로 표시하지
    않게 하는 유일한 하드 실패다. 두 날짜가 다른 것은 이 오류가 아니다.
    """

    def __init__(
        self,
        reason: str,
        message: str,
        *,
        raw: Optional[Mapping[str, object]] = None,
        pblntf_ty: str = "",
        collected_at: str = "",
    ) -> None:
        if reason not in UNRESOLVED_REASONS:
            raise DartLedgerError(f"알 수 없는 판정 불가 사유다: {reason!r}")
        super().__init__(message)
        self.reason = reason
        self.raw_payload = dict(raw or {})
        self.pblntf_ty = pblntf_ty
        self.collected_at = collected_at

    def quarantine_row(self, *, batch_day: str = "", collected_at: Optional[str] = None) -> Dict[str, str]:
        """``dart_filing_unresolved`` 한 행 — 원 응답 값은 그대로 보존한다."""

        raw = self.raw_payload
        rcept_no = str(raw.get("rcept_no", "") or "").strip()
        prefix = resolve_receipt_dates(rcept_no, raw.get("rcept_dt")).rcept_no_dt
        return {
            "corp_code": str(raw.get("corp_code", "") or "").strip(),
            "rcept_no_raw": rcept_no,
            "rcept_dt_raw": str(raw.get("rcept_dt", "") or "").strip(),
            "rcept_no_dt": prefix.isoformat() if prefix else "",
            "report_nm": str(raw.get("report_nm", "") or "").strip(),
            "pblntf_ty_q": self.pblntf_ty,
            "reason": self.reason,
            "collected_at": self.collected_at if collected_at is None else collected_at,
            "batch_day": batch_day,
            "model_version": "dart-ledger-v1",
        }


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


@dataclass(frozen=True)
class ReceiptDates:
    """접수번호 날짜 · 응답 접수일자 · 보수적 공개 시점(as-of).

    ``status``가 ``UNRESOLVED_DATE``면 ``asof_dt``는 ``None``이다 — 추정으로
    채우지 않는다.
    """

    rcept_no_dt: Optional[date]
    rcept_dt: Optional[date]
    asof_dt: Optional[date]
    status: str
    diff_days: int = 0
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.status != UNRESOLVED_DATE


def resolve_receipt_dates(rcept_no: object, rcept_dt: object) -> ReceiptDates:
    """두 접수일 값을 대조해 **보수적 as-of**를 정한다(추정 없음).

    - 둘 다 있고 같으면 ``OK``, ``asof_dt`` = 그 날짜.
    - 둘 다 있고 다르면 ``DATE_MISMATCH``, ``asof_dt`` = **더 늦은 쪽**
      (이른 쪽을 쓰면 공시를 실제보다 먼저 본 것으로 계산된다).
    - 하나가 없거나 형식이 깨졌으면 ``UNRESOLVED_DATE`` — ``asof_dt`` 없음.
    """

    text = str(rcept_no or "").strip()
    prefix: Optional[date] = None
    if _RCEPT_NO_RE.match(text):
        try:
            prefix = date(int(text[0:4]), int(text[4:6]), int(text[6:8]))
        except ValueError:
            prefix = None

    server: Optional[date] = None
    reason = ""
    if rcept_dt is None or not str(rcept_dt).strip():
        reason = "RCEPT_DT_MISSING"
    else:
        try:
            server = _normalize_de(rcept_dt)
        except DartLedgerError:
            reason = "RCEPT_DT_BROKEN"
    if prefix is None:
        reason = reason or "RCEPT_NO_BROKEN"
        return ReceiptDates(prefix, server, None, UNRESOLVED_DATE, 0, "RCEPT_NO_BROKEN")
    if server is None:
        return ReceiptDates(prefix, None, None, UNRESOLVED_DATE, 0, reason)
    diff = abs((server - prefix).days)
    if diff == 0:
        return ReceiptDates(prefix, server, prefix, DATE_OK, 0)
    return ReceiptDates(prefix, server, max(prefix, server), DATE_MISMATCH, diff)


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
    """``dart_filing`` 한 행 = 1 접수.

    ``rcept_dt``는 **응답의 접수일자**(서버 필드)이고, ``rcept_no_dt``는 접수번호
    앞 8자리 날짜다. 둘을 덮어쓰지 않고 함께 저장하며, 백테스트 시점은 항상
    ``asof_dt = max(둘)`` 이다. ``date_status``·``date_diff_days``는 그 판정의
    기록이라, 행이 스스로와 모순되면 :meth:`row`가 거절한다.
    """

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
    rcept_no_dt: Optional[date] = None
    asof_dt: Optional[date] = None
    date_status: str = DATE_OK
    date_diff_days: int = 0
    response_count: int = 1
    notes: Tuple[str, ...] = field(default=(), compare=False)

    # -- 파생 -----------------------------------------------------------
    @property
    def published_at(self) -> date:
        """백테스트가 쓰는 공개 시점 = as-of(두 접수일 중 **늦은** 날)."""

        return self.asof_dt or self.rcept_dt

    @property
    def available_at(self) -> datetime:
        """행만으로 아는 시각 — 시각 미상이므로 3순위(as-of + 1일 00:00)."""

        return available_at(self.published_at)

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
        resolved = resolve_receipt_dates(self.rcept_no, self.rcept_dt)
        if resolved.status == UNRESOLVED_DATE:
            raise DartLedgerError(f"{self.rcept_no}: 접수일을 판정할 수 없는 행은 원장에 쓸 수 없다")
        if (
            self.asof_dt != resolved.asof_dt
            or self.date_status != resolved.status
            or self.date_diff_days != resolved.diff_days
            or (self.rcept_no_dt is not None and self.rcept_no_dt != resolved.rcept_no_dt)
        ):
            raise DartLedgerError(
                f"{self.rcept_no}: 접수일 표기가 두 날짜와 맞지 않는다 "
                f"(rcept_dt={self.rcept_dt}, asof={self.asof_dt}, status={self.date_status}) "
                "— 결론은 resolve_receipt_dates로만 낸다"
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
            "rcept_no_dt": (self.rcept_no_dt or resolved.rcept_no_dt).isoformat(),
            "asof_dt": self.asof_dt.isoformat(),
            "date_status": self.date_status,
            "date_diff_days": str(self.date_diff_days),
            "response_count": str(self.response_count),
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

    두 접수일이 달라도 행을 만든다(``date_status=DATE_MISMATCH``, ``asof_dt`` =
    늦은 날). 둘 중 하나가 없거나 형식이 깨져 as-of를 정할 수 없을 때만
    :class:`UnresolvedDateError`를 던져 원장 밖으로 분리하게 한다.
    """

    if pblntf_ty not in PBLNTF_TYPES:
        raise DartLedgerError(f"pblntf_ty는 {PBLNTF_TYPES} 중 하나다: {pblntf_ty!r}")
    corp_code = str(raw.get("corp_code", "")).strip()
    if not re.fullmatch(r"\d{8}", corp_code):
        raise DartLedgerError(f"corp_code는 8자리 숫자다: {corp_code!r}")
    rcept_no = str(raw.get("rcept_no", "")).strip()
    resolved = resolve_receipt_dates(rcept_no, raw.get("rcept_dt"))
    if resolved.status == UNRESOLVED_DATE:
        # as-of를 정할 수 없다 — 추정하지 않고 원장 밖으로 분리한다(배치 미완료).
        raise UnresolvedDateError(
            resolved.reason,
            f"{rcept_no or '(접수번호 없음)'}: 접수일을 판정할 수 없다 "
            f"({resolved.reason}, rcept_no={rcept_no!r}, rcept_dt={raw.get('rcept_dt')!r})",
            raw=raw, pblntf_ty=pblntf_ty, collected_at=collected_at,
        )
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
        rcept_dt=resolved.rcept_dt or resolved.rcept_no_dt,  # type: ignore[arg-type]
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
        rcept_no_dt=resolved.rcept_no_dt,
        asof_dt=resolved.asof_dt,
        date_status=resolved.status,
        date_diff_days=resolved.diff_days,
    )
    for note in notes:
        row = row.with_note(note)
    if resolved.status == DATE_MISMATCH:
        row = row.with_note(f"DATE_MISMATCH:{resolved.diff_days}일")
    note = correction_note(report_nm, rm)
    if note.startswith("UNKNOWN_PREFIX"):
        row = row.with_note(note)
    return row


def _latest_response(current: FilingRow, candidate: FilingRow) -> Tuple[FilingRow, FilingRow]:
    """``(최신, 오래된)`` — ``collected_at`` 기준, 비었거나 같으면 **나중 입력**이 최신."""

    if candidate.collected_at and candidate.collected_at >= current.collected_at:
        return candidate, current
    if not candidate.collected_at:
        return candidate, current
    return current, candidate


def _type_union(a: str, b: str) -> str:
    order = {name: i for i, name in enumerate(PBLNTF_TYPES)}
    types = (set(str(a).split("+")) | set(str(b).split("+"))) - {""}
    return "+".join(sorted(types, key=lambda t: order.get(t, len(order))))


def merge_duplicate_filings(rows: Iterable[FilingRow], *, count_repeats: bool = True) -> List[FilingRow]:
    """같은 ``rcept_no``는 1행으로 합치고 ``pblntf_ty_q``를 ``I+B``로 연결한다.

    같은 접수번호의 응답이 여러 번 오면(두 유형 질의·재수신) **최신 응답 값을 쓰되**
    ``response_count``에 응답 개수를 남긴다(응답 이력을 지우지 않는다). 필드가
    다르면 예외로 배치를 중단하지 않고 ``MERGE_CONFLICT:<필드>`` 노트로 드러낸다 —
    중단은 접수일을 판정할 수 없을 때(:class:`UnresolvedDateError`)만이다.

    ``count_repeats=False``는 **저장된 행 + 새 수집분**을 합칠 때 쓴다. 같은 날을
    다시 받았다고 응답 수가 늘어나면 재실행할 때마다 파티션이 바뀌므로, 그때는
    큰 값을 유지한다(:func:`merge_stored_and_collected`).
    """

    merged: Dict[str, FilingRow] = {}
    for row in rows:
        current = merged.get(row.rcept_no)
        if current is None:
            merged[row.rcept_no] = row
            continue
        latest, older = _latest_response(current, row)
        if count_repeats:
            count = current.response_count + row.response_count
        else:
            count = max(current.response_count, row.response_count)
        conflicts = tuple(
            f"MERGE_CONFLICT:{attr}"
            for attr in ("corp_code", "rcept_dt", "report_nm", "correction_type", "rm_ascollected",
                         "asof_dt", "date_status")
            if getattr(current, attr) != getattr(row, attr)
        )
        merged[row.rcept_no] = replace(
            latest,
            pblntf_ty_q=_type_union(current.pblntf_ty_q, row.pblntf_ty_q),
            response_count=count,
            notes=tuple(dict.fromkeys(current.notes + row.notes + conflicts)),
        )
    return sorted(merged.values(), key=lambda r: (r.rcept_dt, r.rcept_no))


def merge_stored_and_collected(
    stored: Sequence[FilingRow], collected: Sequence[FilingRow]
) -> List[FilingRow]:
    """이미 저장된 행과 이번 수집분을 합친다(하루 파티션 재작성용).

    같은 접수번호는 최신 응답 값을 쓰고 응답 개수는 **큰 값**을 유지한다. 그래야
    같은 범위를 다시 받아도 파티션이 바뀌지 않고(멱등), 한 번의 수집 안에서 응답이
    중복된 사실은 ``response_count``에 남는다.
    """

    return merge_duplicate_filings([*stored, *collected], count_repeats=False)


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
# 접수일 품질 — 게이트 지표
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class DateQuality:
    """공시 접수일 품질 집계 — 배치·파티션 메타와 G0 리포트가 같은 값을 쓴다.

    ``total``은 원장에 넣은 공시 수, ``mismatch``는 그중 두 날짜가 다른 건수,
    ``unresolved``는 as-of를 정하지 못해 분리 보관한 건수(``total`` 밖)다.
    """

    total: int = 0
    mismatch: int = 0
    unresolved: int = 0
    max_diff_days: int = 0

    @property
    def ratio(self) -> float:
        return self.mismatch / self.total if self.total else 0.0

    def merge(self, other: "DateQuality") -> "DateQuality":
        return DateQuality(
            total=self.total + other.total,
            mismatch=self.mismatch + other.mismatch,
            unresolved=self.unresolved + other.unresolved,
            max_diff_days=max(self.max_diff_days, other.max_diff_days),
        )

    def as_meta(self) -> Dict[str, str]:
        """매니페스트·체크포인트에 남기는 문자열 표(숫자도 문자열로 고정)."""

        return {
            "filing_total": str(self.total),
            "rcept_date_mismatch": str(self.mismatch),
            "rcept_date_mismatch_ratio": f"{self.ratio:.6f}",
            "rcept_date_max_diff_days": str(self.max_diff_days),
            "unresolved_date": str(self.unresolved),
        }


def date_quality(rows: Iterable["FilingRow | Mapping[str, str]"]) -> DateQuality:
    """원장 행들(또는 저장 행 dict들)의 접수일 품질을 센다.

    이 패치 전에 쓴 파티션처럼 ``date_status`` 열이 없으면 두 날짜에서 다시
    계산한다(0으로 채우지 않는다).
    """

    total = mismatch = unresolved = 0
    max_diff = 0
    for item in rows:
        total += 1
        if isinstance(item, FilingRow):
            status, diff = item.date_status, item.date_diff_days
        else:
            status = str(item.get("date_status", "") or "")
            if status:
                try:
                    diff = int(str(item.get("date_diff_days", "") or "0"))
                except ValueError:
                    diff = 0
            else:
                resolved = resolve_receipt_dates(item.get("rcept_no", ""), item.get("rcept_dt"))
                status, diff = resolved.status, resolved.diff_days
        if status == DATE_MISMATCH:
            mismatch += 1
            max_diff = max(max_diff, int(diff))
        elif status == UNRESOLVED_DATE:
            unresolved += 1
    return DateQuality(total=total, mismatch=mismatch, unresolved=unresolved,
                       max_diff_days=max_diff)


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
    """저장 행(dict)도 :class:`FilingRow`로 올린다 — 원장 규칙을 한 곳에서 적용한다.

    이 패치 전에 쓴 파티션에는 ``rcept_no_dt``·``asof_dt``·``date_status``가 없다.
    그때는 저장된 두 값(`rcept_no`·`rcept_dt`)에서 **다시 계산**한다 — 추정하지
    않고 오늘 규칙을 그대로 적용해 읽는 시점과 쓰는 시점이 같은 결론을 낸다.
    """

    if isinstance(item, FilingRow):
        return item
    rcept_no = str(item.get("rcept_no", ""))
    rcept_dt_raw = str(item.get("rcept_dt", "") or rcept_no[:8])
    resolved = resolve_receipt_dates(rcept_no, rcept_dt_raw)
    if resolved.status == UNRESOLVED_DATE:
        # 저장된 행이라도 as-of를 정할 수 없으면 원장 계약 밖이다.
        raise DartLedgerError(
            f"{rcept_no}: 저장된 행의 접수일을 판정할 수 없다({resolved.reason}) — "
            "dart_filing_unresolved로 옮겨야 한다"
        )
    try:
        response_count = int(str(item.get("response_count", "") or "1"))
    except ValueError:
        response_count = 1
    return FilingRow(
        corp_code=str(item.get("corp_code", "")),
        rcept_no=rcept_no,
        rcept_dt=resolved.rcept_dt or resolved.rcept_no_dt,  # type: ignore[arg-type]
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
        rcept_no_dt=resolved.rcept_no_dt,
        asof_dt=resolved.asof_dt,
        date_status=resolved.status,
        date_diff_days=resolved.diff_days,
        response_count=response_count,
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
