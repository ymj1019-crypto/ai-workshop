"""상장폐지 종목 2년 단위 수동 배치 — ``krx_delisting_master`` · ``krx_delisted_quotes``.

AF-G0 2순위 구현(무극이 설계 §4, 결정 ⑤). 자동 API가 없다 — KRX Open API 31개
서비스에 폐지종목 서비스가 없고, 정보데이터시스템은 회원제+자동 수집 금지다.
그래서 **사람이 2년 창 단위로 내려받고 프로그램은 적재만** 한다. 이 분업을
흐리면 약관 위반이다.

고정하는 규칙

* 6창: 2015–16 · 2017–18 · 2019–20 · 2021–22 · 2023–24 · 2025–26.
* **커버리지 분모는 317**(AF 대상) 고정, 사내 4,254행 목록은 교차검증용.
  ``coverage_AF = 수집 성공 / 317``, 게이트 ``≥ 0.80`` → 목표 254종목.
* 수집 성공 3조건: ⑴ 일봉 ≥1행 ⑵ 마지막 행 ≥ 폐지일 − 10거래일
  ⑶ 상장 기간의 60% 이상 날짜에 행 존재. 파편(첫 행만)은 성공이 아니다.
* ``krx_delisted_quotes``는 ``krx_daily_quotes``와 **같은 15열** + ``adj_factor_source``
  · ``state`` · ``batch_id``.
* 폐지일 이후 행은 **0으로 채우지 않는다**. 정리매매는 ``CLEANUP``, 거래정지는
  ``HALT`` — 수익률 계산에서 제외(결측)한다.
* 수정주가는 제공되지 않는다 → ``시총/종가 = 상장주식수`` 역산으로 분할·병합을
  감지하고, 역산 불가 행은 ``adj_factor_source=NONE``으로 수정주가 계산에서 뺀다.
* ``batch_journal.jsonl``에 **원본 파일 sha256**을 남긴다 — 어떤 파일로 만든
  스냅샷인지 재현할 수 있어야 한다.
"""

from __future__ import annotations

import csv
import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

__all__ = [
    "KST",
    "BATCH_WINDOWS",
    "DELISTING_MASTER_COLUMNS",
    "DELISTED_QUOTE_COLUMNS",
    "QUOTE_COLUMNS",
    "DELISTED_STATES",
    "COVERAGE_DENOMINATOR",
    "COVERAGE_TARGET",
    "COVERAGE_MIN",
    "TAIL_TOLERANCE_SESSIONS",
    "MIN_PRESENCE_SHARE",
    "DelistingRecord",
    "QuoteState",
    "CoverageResult",
    "BatchJournal",
    "batch_window",
    "load_master_csv",
    "load_quotes_csv",
    "sessions_before",
    "coverage_of",
    "coverage_af",
    "required_delisted_count",
    "mark_quote_states",
    "reverse_adj_factor",
    "delisting_return",
    "journal_entry",
    "append_journal",
    "read_journal",
    "batch_done",
]

KST = timezone(timedelta(hours=9))

#: 2년 단위 6창. 배치 크기는 사람이 실수 없이 반복할 수 있는 단위다.
BATCH_WINDOWS: Tuple[Tuple[str, date, date], ...] = (
    ("2015-01-01_2016-12-31", date(2015, 1, 1), date(2016, 12, 31)),
    ("2017-01-01_2018-12-31", date(2017, 1, 1), date(2018, 12, 31)),
    ("2019-01-01_2020-12-31", date(2019, 1, 1), date(2020, 12, 31)),
    ("2021-01-01_2022-12-31", date(2021, 1, 1), date(2022, 12, 31)),
    ("2023-01-01_2024-12-31", date(2023, 1, 1), date(2024, 12, 31)),
    ("2025-01-01_2026-12-31", date(2025, 1, 1), date(2026, 12, 31)),
)

#: ``krx_daily_quotes``와 **같은 15열** — 두 데이터셋을 concat 할 때 매핑이 필요 없다.
QUOTE_COLUMNS: Tuple[str, ...] = (
    "BAS_DD", "ISU_CD", "ISU_NM", "MKT_NM", "SECT_TP_NM",
    "TDD_CLSPRC", "CMPPREVDD_PRC", "FLUC_RT",
    "TDD_OPNPRC", "TDD_HGPRC", "TDD_LWPRC",
    "ACC_TRDVOL", "ACC_TRDVAL", "MKTCAP", "LIST_SHRS",
)

DELISTED_QUOTE_COLUMNS: Tuple[str, ...] = QUOTE_COLUMNS + ("adj_factor_source", "state", "batch_id")

DELISTING_MASTER_COLUMNS: Tuple[str, ...] = (
    "ticker", "name", "market", "delisting_date", "delisting_reason", "reason_class",
    "to_symbol", "cleanup_start", "cleanup_end", "source_kind", "batch_id",
)

#: 시세 행의 상태. 정리매매·거래정지는 수익률 계산에서 제외한다(결측).
DELISTED_STATES: Tuple[str, ...] = ("NORMAL", "CLEANUP", "HALT")

REASON_CLASSES: Tuple[str, ...] = (
    "MERGER", "AUDIT_OPINION", "CAPITAL_IMPAIRMENT", "LOW_PRICE", "LOW_MARCAP",
    "TRANSFER", "OTHER", "UNKNOWN",
)

#: 게이트 분모 — AF 대상 317종목. 4,254행 목록은 교차검증용이다.
COVERAGE_DENOMINATOR = 317
COVERAGE_MIN = 0.80
COVERAGE_TARGET = 254  # ⌈0.8 × 317⌉

#: 수집 성공 조건 ⑵의 여유(거래일).
TAIL_TOLERANCE_SESSIONS = 10
#: 수집 성공 조건 ⑶의 하한(상장 기간 중 행이 있는 날 비율).
MIN_PRESENCE_SHARE = 0.60

ADJ_FACTOR_SOURCES: Tuple[str, ...] = ("DERIVED_MARCAP", "NONE")

_REASON_HINTS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("MERGER", ("합병", "주식교환", "포괄적")),
    ("AUDIT_OPINION", ("의견거절", "감사의견", "비적정")),
    ("CAPITAL_IMPAIRMENT", ("자본잠식", "자본전액")),
    ("LOW_PRICE", ("주가", "저가", "액면")),
    ("LOW_MARCAP", ("시가총액", "시총")),
    ("TRANSFER", ("이전", "코넥스", "이관")),
)


class DelistedError(ValueError):
    """폐지 배치 행이 계약을 어겼다."""


def _parse_day(value: object) -> Optional[date]:
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%Y%m%d", "%Y.%m.%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise DelistedError(f"날짜 형식이 아니다: {value!r}")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def batch_window(batch_id: str) -> Tuple[date, date]:
    """``batch_id`` → ``(시작, 끝)``. 6창 밖이면 거절한다."""

    for known, start, end in BATCH_WINDOWS:
        if known == batch_id:
            return start, end
    raise DelistedError(
        f"알 수 없는 배치 창: {batch_id!r} (가능: {', '.join(b[0] for b in BATCH_WINDOWS)})"
    )


# ---------------------------------------------------------------------------
# 원본 적재
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class DelistingRecord:
    """``krx_delisting_master`` 한 행."""

    ticker: str
    name: str
    market: str
    delisting_date: date
    delisting_reason: str = ""
    reason_class: str = "UNKNOWN"
    to_symbol: str = ""
    cleanup_start: Optional[date] = None
    cleanup_end: Optional[date] = None
    source_kind: str = "MANUAL_CSV"
    batch_id: str = ""
    listing_start: Optional[date] = None
    flags: Tuple[str, ...] = field(default=(), compare=False)

    def row(self) -> Dict[str, str]:
        if self.market not in ("KOSPI", "KOSDAQ"):
            raise DelistedError(f"market은 KOSPI/KOSDAQ다: {self.market!r}")
        if self.reason_class not in REASON_CLASSES:
            raise DelistedError(f"reason_class 오류: {self.reason_class!r}")
        if self.source_kind not in ("API", "MANUAL_CSV", "KIND"):
            raise DelistedError(f"source_kind 오류: {self.source_kind!r}")
        return {
            "ticker": self.ticker,
            "name": self.name,
            "market": self.market,
            "delisting_date": self.delisting_date.isoformat(),
            "delisting_reason": self.delisting_reason,
            "reason_class": self.reason_class,
            "to_symbol": self.to_symbol,
            "cleanup_start": "" if self.cleanup_start is None else self.cleanup_start.isoformat(),
            "cleanup_end": "" if self.cleanup_end is None else self.cleanup_end.isoformat(),
            "source_kind": self.source_kind,
            "batch_id": self.batch_id,
        }


def _reason_class(text: str) -> str:
    for name, words in _REASON_HINTS:
        if any(word in text for word in words):
            return name
    return "OTHER" if text.strip() else "UNKNOWN"


def load_master_csv(
    path: "str | Path",
    *,
    market: str,
    batch_id: str,
) -> Tuple[List[DelistingRecord], Dict[str, object]]:
    """수동 다운로드한 폐지 목록 CSV → 레코드 + 적재 감사 정보.

    열 이름은 사람이 받은 화면마다 다르므로 **별칭**으로 흡수한다. 없는 값을
    추정하지 않는다(폐지일이 없으면 그 행은 거절).
    """

    file = Path(path)
    if not file.exists():
        raise DelistedError(f"원본 파일이 없다: {file}")
    start, end = batch_window(batch_id)
    alias = {
        "ticker": ("ticker", "종목코드", "단축코드", "ISU_SRT_CD", "ISU_CD"),
        "name": ("name", "종목명", "회사명", "ISU_NM"),
        "delisting_date": ("delisting_date", "폐지일", "상장폐지일", "DELIST_DD"),
        "delisting_reason": ("delisting_reason", "폐지사유", "상장폐지사유", "사유"),
        "to_symbol": ("to_symbol", "변경코드", "합병코드"),
        "cleanup_start": ("cleanup_start", "정리매매시작", "정리매매시작일"),
        "cleanup_end": ("cleanup_end", "정리매매종료", "정리매매종료일"),
        "listing_start": ("listing_start", "상장일", "LIST_DD"),
    }
    records: List[DelistingRecord] = []
    rejected: List[str] = []
    with file.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for line_no, raw in enumerate(reader, start=2):
            values: Dict[str, str] = {}
            for key, names in alias.items():
                for name in names:
                    if name in raw and str(raw.get(name, "")).strip():
                        values[key] = str(raw[name]).strip()
                        break
            ticker = values.get("ticker", "")
            day = _parse_day(values.get("delisting_date")) if values.get("delisting_date") else None
            if not ticker or day is None:
                rejected.append(f"{line_no}행: 종목코드/폐지일 없음")
                continue
            if not (start <= day <= end):
                rejected.append(f"{line_no}행 {ticker}: 폐지일 {day} 가 창({start}~{end}) 밖")
                continue
            reason = values.get("delisting_reason", "")
            records.append(
                DelistingRecord(
                    ticker=ticker,
                    name=values.get("name", ""),
                    market=market,
                    delisting_date=day,
                    delisting_reason=reason,
                    reason_class=_reason_class(reason),
                    to_symbol=values.get("to_symbol", ""),
                    cleanup_start=_parse_day(values.get("cleanup_start")),
                    cleanup_end=_parse_day(values.get("cleanup_end")),
                    source_kind="MANUAL_CSV",
                    batch_id=batch_id,
                    listing_start=_parse_day(values.get("listing_start")),
                )
            )
    audit = {
        "source_file": str(file),
        "source_file_sha256": _sha256_file(file),
        "rows": len(records),
        "rejected": rejected,
        "market": market,
        "batch_id": batch_id,
        "window_from": start.isoformat(),
        "window_to": end.isoformat(),
    }
    return records, audit


def load_quotes_csv(
    path: "str | Path",
    *,
    market: str,
    batch_id: str,
) -> Tuple[List[Dict[str, str]], Dict[str, object]]:
    """수동 다운로드한 폐지 시세 CSV → 원본 15열 행 + 감사 정보.

    원주가 그대로 들어온다(수정주가 미제공). 값은 문자열로 보존한다.
    """

    file = Path(path)
    if not file.exists():
        raise DelistedError(f"원본 파일이 없다: {file}")
    batch_window(batch_id)
    rows: List[Dict[str, str]] = []
    with file.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for raw in reader:
            row = {col: str(raw.get(col, "") or "").strip() for col in QUOTE_COLUMNS}
            if not row["BAS_DD"] or not row["ISU_CD"]:
                continue
            row["BAS_DD"] = (_parse_day(row["BAS_DD"]) or date.min).isoformat()
            row["MKT_NM"] = row["MKT_NM"] or market
            rows.append(row)
    audit = {
        "source_file": str(file),
        "source_file_sha256": _sha256_file(file),
        "rows": len(rows),
        "codes": len({r["ISU_CD"] for r in rows}),
        "market": market,
        "batch_id": batch_id,
    }
    return rows, audit


# ---------------------------------------------------------------------------
# 상태·커버리지
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class QuoteState:
    state: str
    adj_factor_source: str
    reason: str = ""

    def __post_init__(self) -> None:
        if self.state not in DELISTED_STATES:
            raise DelistedError(f"state 오류: {self.state!r}")
        if self.adj_factor_source not in ADJ_FACTOR_SOURCES:
            raise DelistedError(f"adj_factor_source 오류: {self.adj_factor_source!r}")


def reverse_adj_factor(
    marcap: Optional[float],
    close: Optional[float],
    list_shrs: Optional[float],
    *,
    tolerance: float = 0.01,
) -> Tuple[Optional[float], str]:
    """``시총/종가 = 상장주식수`` 역산으로 분할·병합 여부를 감지한다.

    ``(배수, 근거)`` — 1% 이내로 맞으면 분할 없음(``1.0``, ``DERIVED_MARCAP``).
    값이 없거나 1%를 넘게 어긋나면 ``(None, "NONE")`` — **추정 금지**.
    """

    if not marcap or not close or not list_shrs or close <= 0 or list_shrs <= 0:
        return None, "NONE"
    implied = marcap / close
    if implied <= 0:
        return None, "NONE"
    factor = implied / list_shrs
    if abs(factor - 1.0) <= tolerance:
        return 1.0, "DERIVED_MARCAP"
    return None, "NONE"


def mark_quote_states(
    rows: Sequence[Mapping[str, str]],
    *,
    cleanup_start: Optional[date],
    cleanup_end: Optional[date],
    trading_days: Sequence[date],
    listing_start: Optional[date] = None,
    delisting_date: Optional[date] = None,
    batch_id: str = "",
) -> List[Dict[str, str]]:
    """폐지 시세 행에 ``state``·``adj_factor_source``·``batch_id``를 붙인다.

    - 정리매매 기간 → ``CLEANUP``
    - 상장 기간 안인데 그날 행이 없으면 → 가격 없이 ``HALT`` 행을 만든다
      (수익률 0이 아니라 결측). 폐지일 **이후**에는 행을 만들지 않는다.
    """

    by_day: Dict[date, List[Mapping[str, str]]] = {}
    for row in rows:
        day = _parse_day(row.get("BAS_DD"))
        if day is None:
            continue
        by_day.setdefault(day, []).append(row)

    out: List[Dict[str, str]] = []
    for day in sorted(by_day):
        for row in by_day[day]:
            base = {col: str(row.get(col, "") or "") for col in QUOTE_COLUMNS}
            cleanup = (
                cleanup_start is not None and cleanup_end is not None
                and cleanup_start <= day <= cleanup_end
            )
            factor, source = reverse_adj_factor(
                _float(base.get("MKTCAP")), _float(base.get("TDD_CLSPRC")), _float(base.get("LIST_SHRS"))
            )
            base.update({
                "adj_factor_source": source,
                "state": "CLEANUP" if cleanup else "NORMAL",
                "batch_id": batch_id,
            })
            _ = factor
            out.append(base)

    if delisting_date is None:
        return out
    span_start = listing_start or (min(by_day) if by_day else None)
    if span_start is None:
        return out
    ticker_name = rows[0].get("ISU_NM", "") if rows else ""
    ticker_code = rows[0].get("ISU_CD", "") if rows else ""
    for day in trading_days:
        if not (span_start <= day <= delisting_date) or day in by_day:
            continue
        out.append({
            **{col: "" for col in QUOTE_COLUMNS},
            "BAS_DD": day.isoformat(),
            "ISU_CD": ticker_code,
            "ISU_NM": ticker_name,
            "MKT_NM": (rows[0].get("MKT_NM", "") if rows else ""),
            "adj_factor_source": "NONE",
            "state": "HALT",
            "batch_id": batch_id,
        })
    out.sort(key=lambda r: (r["BAS_DD"], r["ISU_CD"]))
    return out


def _float(value: object) -> Optional[float]:
    text = str(value or "").strip().replace(",", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def sessions_before(trading_days: Sequence[date], day: date, count: int) -> Optional[date]:
    """``day`` 이전 ``count``번째 거래일(경계 판정용). 모자라면 ``None``."""

    earlier = sorted({d for d in trading_days if d <= day})
    if len(earlier) < count:
        return None
    return earlier[-count]


@dataclass(frozen=True)
class CoverageResult:
    """한 종목의 수집 성공 3조건 판정."""

    ticker: str
    rows: int
    first_day: Optional[date]
    last_day: Optional[date]
    delisting_date: Optional[date]
    tail_ok: bool
    presence_share: Optional[float]
    presence_ok: bool
    success: bool
    reasons: Tuple[str, ...] = ()

    def payload(self) -> dict:
        return {
            "ticker": self.ticker,
            "rows": self.rows,
            "first_day": None if self.first_day is None else self.first_day.isoformat(),
            "last_day": None if self.last_day is None else self.last_day.isoformat(),
            "delisting_date": None if self.delisting_date is None else self.delisting_date.isoformat(),
            "tail_ok": self.tail_ok,
            "presence_share": self.presence_share,
            "presence_ok": self.presence_ok,
            "success": self.success,
            "reasons": list(self.reasons),
        }


def coverage_of(
    ticker: str,
    quote_days: Sequence[date],
    *,
    delisting_date: Optional[date],
    trading_days: Sequence[date],
    listing_start: Optional[date] = None,
    tail_sessions: int = TAIL_TOLERANCE_SESSIONS,
    min_presence: float = MIN_PRESENCE_SHARE,
) -> CoverageResult:
    """⑴ 일봉 ≥1행 ⑵ 마지막 행 ≥ 폐지일−10거래일 ⑶ 상장기간 60% 이상."""

    days = sorted(set(quote_days))
    reasons: List[str] = []
    if not days:
        return CoverageResult(ticker, 0, None, None, delisting_date, False, None, False, False,
                              ("NO_ROW",))
    first, last = days[0], days[-1]
    tail_ok = False
    if delisting_date is None:
        reasons.append("NO_DELISTING_DATE")
    else:
        boundary = sessions_before(trading_days, delisting_date, tail_sessions) or delisting_date
        tail_ok = last >= boundary
        if not tail_ok:
            reasons.append("TAIL_TRUNCATED")
    span_start = listing_start or first
    span_end = delisting_date or last
    span_days = [d for d in trading_days if span_start <= d <= span_end]
    presence = (len(set(days) & set(span_days)) / len(span_days)) if span_days else None
    presence_ok = presence is None or presence >= min_presence
    if not presence_ok:
        reasons.append("PRESENCE_LOW")
    if len(days) == 1:
        reasons.append("FRAGMENT")
    success = bool(days) and tail_ok and presence_ok and len(days) > 1
    return CoverageResult(ticker, len(days), first, last, delisting_date, tail_ok,
                          presence, presence_ok, success, tuple(reasons))


def required_delisted_count(denominator: int = COVERAGE_DENOMINATOR, minimum: float = COVERAGE_MIN) -> int:
    """0.8 × 분모의 올림 — 317 → **254**."""

    import math

    return int(math.ceil(minimum * denominator))


def coverage_af(
    successes: Iterable[str],
    *,
    denominator: int = COVERAGE_DENOMINATOR,
) -> Tuple[float, int, int]:
    """``(coverage_AF, 성공 수, 분모)`` — 게이트에 쓰는 값."""

    ok = len(set(successes))
    return (ok / denominator if denominator else 0.0), ok, denominator


# ---------------------------------------------------------------------------
# 라벨·수익률
# ---------------------------------------------------------------------------

def delisting_return(
    normal_closes: Sequence[float],
    cleanup_closes: Sequence[float],
) -> Tuple[Optional[float], str]:
    """폐지 시 정리매매 손실. **데이터가 없으면 ``NONE``이 아니라 없다고 말한다.**

    ``(수익률, 상태)`` — 정리매매 시세가 있으면 마지막 정상 종가 대비 마지막
    정리매매 종가, 없으면 ``(None, "DATA_MISSING")``.
    """

    if not normal_closes or not cleanup_closes:
        return None, "DATA_MISSING"
    base = normal_closes[-1]
    if base <= 0:
        return None, "DATA_MISSING"
    return cleanup_closes[-1] / base - 1.0, "MEASURED"


# ---------------------------------------------------------------------------
# 배치 저널
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class BatchJournal:
    batch_id: str
    market: str
    window_from: date
    window_to: date
    source_file_sha256: str = ""
    rows: int = 0
    codes: int = 0
    empty: bool = False
    started_at: str = ""
    finished_at: str = ""
    errors: Tuple[str, ...] = ()
    crosscheck: Mapping[str, object] = field(default_factory=dict)

    def payload(self) -> dict:
        return {
            "batch_id": self.batch_id,
            "market": self.market,
            "window": {"from": self.window_from.isoformat(), "to": self.window_to.isoformat()},
            "source_file_sha256": self.source_file_sha256,
            "rows": self.rows,
            "codes": self.codes,
            "empty": self.empty,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "errors": list(self.errors),
            "crosscheck": dict(self.crosscheck),
        }


def journal_entry(
    *,
    batch_id: str,
    market: str,
    audit: Mapping[str, object],
    rows: int,
    codes: int,
    started_at: str,
    finished_at: str,
    errors: Sequence[str] = (),
    crosscheck: Optional[Mapping[str, object]] = None,
) -> BatchJournal:
    start, end = batch_window(batch_id)
    return BatchJournal(
        batch_id=batch_id,
        market=market,
        window_from=start,
        window_to=end,
        source_file_sha256=str(audit.get("source_file_sha256", "")),
        rows=int(rows),
        codes=int(codes),
        empty=int(rows) == 0,
        started_at=started_at,
        finished_at=finished_at,
        errors=tuple(errors),
        crosscheck=dict(crosscheck or {}),
    )


def append_journal(path: "str | Path", entry: BatchJournal) -> Path:
    """``batch_journal.jsonl``에 한 줄 append(원본 sha256 포함)."""

    file = Path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry.payload(), ensure_ascii=False, sort_keys=True) + "\n")
    return file


def read_journal(path: "str | Path") -> List[dict]:
    file = Path(path)
    if not file.exists():
        return []
    with file.open("r", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def batch_done(journal: Sequence[Mapping[str, object]], batch_id: str, market: str) -> bool:
    """그 창이 끝났는가 — 저널에 성공(빈 배치 포함) 기록이 있으면 끝."""

    for entry in journal:
        if entry.get("batch_id") == batch_id and entry.get("market") == market:
            if not entry.get("errors"):
                return True
    return False
