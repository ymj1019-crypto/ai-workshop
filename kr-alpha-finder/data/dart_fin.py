"""DART 재무 원장 — ``dart_fin_q1``·``h1``·``q3``·``annual`` 과 TTM.

AF-G0 2순위 구현(무극이 설계 §3.2.3·§3.6). 이 모듈이 고정하는 것.

* **데이터셋 이름에 보고서 종류, key에 결산일** — SnapshotStore 경로에
  ``reprt_code``를 넣을 자리가 없으므로 ``dart_fin_q1``/``dart_fin_h1``/
  ``dart_fin_q3``/``dart_fin_annual`` 네 데이터셋으로 나눈다.
* **행 단위가 아니라 계정 단위로 저장** — 계정 별칭 정규화는 읽을 때 한다.
  저장 시점에 합치면 원 계정명이 사라져 감사가 불가능하다.
* **``rcept_no``가 PIT의 열쇠** — ``rcept_dt``는 접수번호 앞 8자리에서 뽑는다.
  ``fnlttMultiAcnt``는 ``rcept_dt``를 주지 않는 경우가 있으므로, 없으면
  접수번호로 만들고 ``RCEPT_DT_DERIVED`` 플래그를 남긴다. 접수번호가 아예
  없으면 그 행은 PIT에 쓸 수 없다(``RCEPT_NO_MISSING``) — 추정하지 않는다.
* **TTM = 최근 4개 단일분기 합** — 누적→단일 변환은 ``Q2=반기−1Q``,
  ``Q3=3Q누적−반기``, ``Q4=연간−3Q누적``. 검산은
  ``abs(Σ4분기 − 연간)/abs(연간) ≤ 0.005``이며 넘으면 ``TTM_MISMATCH``다.
* **결산월 ≠ 12** — ``acc_mt``로 ``fiscal_end``를 계산하고, TTM은 달력 분기가
  아니라 **그 회사의 4분기** 기준이다.
* **연결/별도 혼재 금지** — ``fs_div``가 키다. ``CFS`` 우선, 없으면 ``OFS``
  (``FS_FALLBACK_OFS``). 두 판을 한 시계열에 섞지 않는다.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

__all__ = [
    "KST",
    "REPRT_CODES",
    "REPRT_DATASETS",
    "REPRT_PRIORITY",
    "DART_FIN_COLUMNS",
    "REVENUE_ACCOUNTS",
    "TTM_TOLERANCE",
    "FinRow",
    "TTMResult",
    "fiscal_end_for",
    "parse_amount",
    "amount_with_mult",
    "fin_dataset_for",
    "select_fs_div",
    "choose_report_version",
    "fin_rows_from_multi_account",
    "single_quarter_values",
    "compute_ttm",
    "ttm_mismatch_ratio",
]

KST = timezone(timedelta(hours=9))

#: ``reprt_code`` → 데이터셋 이름.
REPRT_CODES: Mapping[str, str] = {
    "11013": "dart_fin_q1",
    "11012": "dart_fin_h1",
    "11014": "dart_fin_q3",
    "11011": "dart_fin_annual",
}

REPRT_DATASETS: Tuple[str, ...] = ("dart_fin_q1", "dart_fin_h1", "dart_fin_q3", "dart_fin_annual")

#: 같은 결산일 판이 여럿일 때 우선순위: 사업 > 반기 > 3Q > 1Q.
REPRT_PRIORITY: Mapping[str, int] = {"11011": 4, "11012": 3, "11014": 2, "11013": 1}

#: TTM 검산 문턱(0.5%). 결과를 본 뒤 조정하지 않는다.
TTM_TOLERANCE = 0.005

#: 매출로 읽는 계정명(회사별 표기). 정규화는 **읽을 때** 한다.
REVENUE_ACCOUNTS: Tuple[str, ...] = ("매출액", "수익(매출액)", "영업수익", "매출")

DART_FIN_COLUMNS: Tuple[str, ...] = (
    "ticker", "corp_code", "fiscal_end", "bsns_year", "reprt_code", "fs_div",
    "rcept_no", "rcept_dt", "thstrm_amount", "thstrm_add_amount", "frmtrm_amount",
    "account_id", "account_nm", "sj_div", "unit_mult", "model_version",
)

_UNIT_SUFFIX: Tuple[Tuple[str, float], ...] = (
    ("백만원", 1_000_000.0),
    ("백만", 1_000_000.0),
    ("천원", 1_000.0),
    ("억원", 100_000_000.0),
    ("억", 100_000_000.0),
    ("원", 1.0),
)

_NUM_RE = re.compile(r"[-+]?\d[\d,]*\.?\d*")
_RCEPT_RE = re.compile(r"^\d{14}$")


class DartFinError(ValueError):
    """재무 원장 행이 계약을 어겼다."""


# ---------------------------------------------------------------------------
# fiscal_end
# ---------------------------------------------------------------------------

def _add_months(year: int, month: int, months: int) -> Tuple[int, int]:
    total = year * 12 + (month - 1) + months
    return total // 12, total % 12 + 1


def fiscal_end_for(bsns_year: int, acc_mt: "int | str", reprt_code: str) -> date:
    """``(사업연도, 결산월, 보고서 종류)`` → **그 보고서의 결산일**.

    사업연도 ``Y``는 ``(Y−1, acc_mt)`` 다음 날에 시작해 ``(Y, acc_mt)`` 말일에
    끝난다. 그래서 1Q/반기/3Q의 기간 종료일은 **전년도 결산월**에서 +3/+6/+9
    개월이다. 6월 결산사의 2024 사업연도 1Q는 2023-09-30에 끝난다.
    """

    if reprt_code not in REPRT_CODES:
        raise DartFinError(f"reprt_code는 {tuple(REPRT_CODES)} 중 하나다: {reprt_code!r}")
    month = int(str(acc_mt).strip() or 12)
    if not 1 <= month <= 12:
        raise DartFinError(f"acc_mt는 1~12다: {acc_mt!r}")
    offset = {"11013": 3, "11012": 6, "11014": 9, "11011": 12}[reprt_code]
    year, month = _add_months(int(bsns_year) - 1, month, offset)
    last = calendar.monthrange(year, month)[1]
    return date(year, month, last)


# ---------------------------------------------------------------------------
# amount parsing
# ---------------------------------------------------------------------------

def parse_amount(text: object) -> Optional[float]:
    """``"1,234"``·``"1,234백만원"``·``"-"``·``""`` → 숫자 또는 ``None``.

    ``-``와 빈 문자열은 **0이 아니라 없음**이다. 0으로 만들면 "미공개"와
    "금액 0"이 같아진다.
    """

    if text is None:
        return None
    raw = str(text).strip()
    if raw in ("", "-", "–", "—", "N/A", "n/a", "해당없음", "미공개"):
        return None
    match = _NUM_RE.search(raw)
    if not match:
        return None
    try:
        return float(match.group(0).replace(",", ""))
    except ValueError:  # pragma: no cover - 정규식이 숫자만 잡는다
        return None


def amount_with_mult(text: object) -> Tuple[Optional[float], float]:
    """``(원 단위 금액, 단위 배수)``. 배수는 표 헤더·문자열 표기에서 읽는다."""

    if text is None:
        return None, 1.0
    raw = str(text).strip()
    value = parse_amount(raw)
    if value is None:
        return None, 1.0
    for suffix, mult in _UNIT_SUFFIX:
        if suffix in raw:
            return value * mult, mult
    return value, 1.0


# ---------------------------------------------------------------------------
# rows
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FinRow:
    """``dart_fin_*`` 한 행 — 계정 하나."""

    ticker: str
    corp_code: str
    fiscal_end: date
    bsns_year: int
    reprt_code: str
    fs_div: str
    rcept_no: str
    rcept_dt: date
    thstrm_amount: Optional[float] = None
    thstrm_add_amount: Optional[float] = None
    frmtrm_amount: Optional[float] = None
    account_id: str = ""
    account_nm: str = ""
    sj_div: str = "MULTI"
    unit_mult: float = 1.0
    model_version: str = "dart-fin-v1"
    flags: Tuple[str, ...] = field(default=(), compare=False)

    @property
    def available_at(self) -> datetime:
        return datetime.combine(self.rcept_dt + timedelta(days=1), time(0, 0), tzinfo=KST)

    @property
    def dataset(self) -> str:
        return fin_dataset_for(self.reprt_code)

    def cumulative(self) -> Optional[float]:
        """누적 금액(1Q·반기·3Q·연간 모두 "그 기간까지의 누적")."""

        if self.thstrm_add_amount is not None:
            return self.thstrm_add_amount
        return self.thstrm_amount

    def single(self) -> Optional[float]:
        """명시된 **단일분기** 금액. 없으면 ``None``(차감으로 유도해야 한다).

        ``fnlttSinglAcntAll``은 ``thstrm_amount``(당기 3개월)와
        ``thstrm_add_amount``(누적)를 둘 다 주므로 단일분기를 직접 알 수 있다.
        ``fnlttMultiAcnt``은 누적만 주므로 ``thstrm_add_amount``가 없고, 그때는
        :func:`single_quarter_values`가 누적을 차감해 만든다.
        """

        if self.thstrm_add_amount is None:
            return None
        return self.thstrm_amount

    def row(self) -> Dict[str, str]:
        if self.reprt_code not in REPRT_CODES:
            raise DartFinError(f"reprt_code 형식 오류: {self.reprt_code!r}")
        if self.fs_div not in ("CFS", "OFS"):
            raise DartFinError(f"fs_div는 CFS/OFS다: {self.fs_div!r}")
        if not re.fullmatch(r"\d{8}", str(self.corp_code)):
            raise DartFinError(f"corp_code는 8자리다: {self.corp_code!r}")
        if self.rcept_no and not _RCEPT_RE.match(self.rcept_no):
            raise DartFinError(f"rcept_no는 14자리다: {self.rcept_no!r}")

        def num(value: Optional[float]) -> str:
            return "" if value is None else repr(float(value))

        return {
            "ticker": self.ticker,
            "corp_code": self.corp_code,
            "fiscal_end": self.fiscal_end.isoformat(),
            "bsns_year": str(int(self.bsns_year)),
            "reprt_code": self.reprt_code,
            "fs_div": self.fs_div,
            "rcept_no": self.rcept_no,
            "rcept_dt": self.rcept_dt.isoformat(),
            "thstrm_amount": num(self.thstrm_amount),
            "thstrm_add_amount": num(self.thstrm_add_amount),
            "frmtrm_amount": num(self.frmtrm_amount),
            "account_id": self.account_id,
            "account_nm": self.account_nm,
            "sj_div": self.sj_div,
            "unit_mult": repr(float(self.unit_mult)),
            "model_version": self.model_version,
        }


def fin_dataset_for(reprt_code: str) -> str:
    try:
        return REPRT_CODES[reprt_code]
    except KeyError as exc:
        raise DartFinError(f"reprt_code는 {tuple(REPRT_CODES)} 중 하나다: {reprt_code!r}") from exc


def _rcept_dt_of(raw: Mapping[str, object], *, fallback: Optional[date]) -> Tuple[str, date, Tuple[str, ...]]:
    """``(rcept_no, rcept_dt, flags)`` — 접수번호 앞 8자리 우선, 없으면 보수 대체."""

    rcept_no = str(raw.get("rcept_no", "") or "").strip()
    flags: List[str] = []
    if rcept_no and _RCEPT_RE.match(rcept_no):
        return rcept_no, date(int(rcept_no[0:4]), int(rcept_no[4:6]), int(rcept_no[6:8])), ()
    raw_dt = str(raw.get("rcept_dt", "") or "").strip()
    if raw_dt:
        for fmt in ("%Y%m%d", "%Y-%m-%d"):
            try:
                return rcept_no, datetime.strptime(raw_dt, fmt).date(), tuple(flags)
            except ValueError:
                continue
        flags.append("BAD_RCEPT_DT")
    if fallback is None:
        raise DartFinError("rcept_no도 rcept_dt도 없고 fallback 날짜도 없다")
    flags.extend(["RCEPT_DT_DERIVED", "RCEPT_NO_MISSING"])
    return rcept_no, fallback, tuple(flags)


def fin_rows_from_multi_account(
    payload: Mapping[str, object],
    *,
    bsns_year: int,
    reprt_code: str,
    acc_mt_by_corp: Mapping[str, object],
    ticker_by_corp: Optional[Mapping[str, str]] = None,
    collected_on: Optional[date] = None,
) -> List[FinRow]:
    """``fnlttMultiAcnt`` 응답 → :class:`FinRow` 목록(계정 단위).

    응답은 **한 시점의 현재 값**이다. 정정본이면 ``rcept_no``가 정정 접수번호로
    오므로 ``available_at``이 정정 시점 이후가 된다 — 과거 시점에 끌어다 쓰지
    않는다(설계 §3.5.4). 응답의 ``fs_div``가 비면 ``CFS``로 두지 않고
    ``DartFinError``다(연결/별도를 추정하지 않는다).
    """

    rows_raw = payload.get("list") or []
    if not isinstance(rows_raw, list):
        raise DartFinError("fnlttMultiAcnt: 'list'가 배열이 아니다")
    out: List[FinRow] = []
    tickers = ticker_by_corp or {}
    for raw in rows_raw:
        if not isinstance(raw, Mapping):
            continue
        corp_code = str(raw.get("corp_code", "")).strip()
        if not re.fullmatch(r"\d{8}", corp_code):
            raise DartFinError(f"corp_code는 8자리다: {corp_code!r}")
        fs_div = str(raw.get("fs_div", "") or "").strip()
        if fs_div not in ("CFS", "OFS"):
            raise DartFinError(f"fs_div가 CFS/OFS가 아니다({fs_div!r}) — 추정하지 않는다")
        rcept_no, rcept_dt, flags = _rcept_dt_of(raw, fallback=collected_on)
        amount, mult = amount_with_mult(raw.get("thstrm_amount"))
        add_amount, add_mult = amount_with_mult(raw.get("thstrm_add_amount"))
        prev_amount, _ = amount_with_mult(raw.get("frmtrm_amount"))
        scale = max(mult, add_mult)
        try:
            fiscal_end = fiscal_end_for(bsns_year, acc_mt_by_corp.get(corp_code, 12), reprt_code)  # type: ignore[arg-type]
            if corp_code not in acc_mt_by_corp:
                flags = flags + ("ACC_MT_ASSUMED",)
        except DartFinError:
            flags = flags + ("ACC_MT_MISSING",)
            fiscal_end = fiscal_end_for(bsns_year, 12, reprt_code)
        out.append(
            FinRow(
                ticker=tickers.get(corp_code, str(raw.get("stock_code", "") or "").strip()),
                corp_code=corp_code,
                fiscal_end=fiscal_end,
                bsns_year=int(bsns_year),
                reprt_code=reprt_code,
                fs_div=fs_div,
                rcept_no=rcept_no,
                rcept_dt=rcept_dt,
                thstrm_amount=amount,
                thstrm_add_amount=add_amount,
                frmtrm_amount=prev_amount,
                account_id=str(raw.get("account_id", "") or "").strip(),
                account_nm=str(raw.get("account_nm", "") or "").strip(),
                sj_div=str(raw.get("sj_div", "MULTI") or "MULTI").strip(),
                unit_mult=scale,
                flags=flags + (("NO_TICKER",) if not tickers.get(corp_code) and not str(raw.get("stock_code", "") or "").strip() else ()),
            )
        )
    return out


# ---------------------------------------------------------------------------
# 선택 규칙
# ---------------------------------------------------------------------------

def select_fs_div(rows: Sequence[FinRow]) -> Tuple[str, Tuple[str, ...]]:
    """``CFS`` 우선, 없으면 ``OFS``. 두 판을 한 시계열에 섞지 않는다."""

    bases = {r.fs_div for r in rows}
    if "CFS" in bases:
        return "CFS", ()
    if "OFS" in bases:
        return "OFS", ("FS_FALLBACK_OFS",)
    raise DartFinError("fs_div가 CFS/OFS인 행이 없다")


def choose_report_version(
    rows: Sequence[FinRow],
    fiscal_end: date,
    t: datetime,
) -> Optional[FinRow]:
    """같은 ``fiscal_end``에 판이 여럿일 때 하나를 고른다(경계 12행 #4).

    순서: ① ``available_at ≤ t`` ② ``available_at`` 최신 ③ ``reprt_code``
    우선순위(사업 > 반기 > 3Q > 1Q) ④ ``rcept_no`` 큰 값. 결정적이다.
    """

    if t.tzinfo is None:
        t = t.replace(tzinfo=KST)
    candidates = [r for r in rows if r.fiscal_end == fiscal_end and r.available_at <= t]
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda r: (r.available_at, REPRT_PRIORITY.get(r.reprt_code, 0), r.rcept_no),
    )


# ---------------------------------------------------------------------------
# TTM
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TTMResult:
    """분모 ``rev_TTM`` 하나의 계산 결과와 감사 정보."""

    ticker: str
    as_of: Optional[datetime]
    value: Optional[float]
    quarters: Tuple[Tuple[str, float], ...] = ()
    annual_value: Optional[float] = None
    mismatch_ratio: Optional[float] = None
    flags: Tuple[str, ...] = ()

    @property
    def is_available(self) -> bool:
        return self.value is not None and self.value > 0

    @property
    def mismatch(self) -> bool:
        return "TTM_MISMATCH" in self.flags

    def na_reason(self) -> Optional[str]:
        if self.is_available:
            return None
        return "NA:NO_REV"

    def payload(self) -> dict:
        return {
            "ticker": self.ticker,
            "as_of": None if self.as_of is None else self.as_of.isoformat(),
            "value": self.value,
            "quarters": [q for q, _ in self.quarters],
            "annual_value": self.annual_value,
            "mismatch_ratio": self.mismatch_ratio,
            "flags": list(self.flags),
        }


def _is_revenue(row: FinRow) -> bool:
    name = row.account_nm.strip()
    if name in REVENUE_ACCOUNTS:
        return True
    # IFRS 표준 id가 오면 그쪽이 더 정확하다.
    return row.account_id in ("ifrs-full_Revenue", "ifrs_Revenue", "dart_Revenue")


def single_quarter_values(rows: Sequence[FinRow]) -> Tuple[Dict[str, float], Dict[str, Optional[float]]]:
    """누적 → 단일분기. ``(단일분기 dict, 누적 dict)``.

    같은 ``reprt_code``에 판이 여럿이면 ``rcept_no``가 가장 큰 행을 쓴다(결정적).

    단일분기를 **직접 주는 행**(``thstrm_add_amount`` 있음)은 그 값을 쓰고, 주지
    않는 행(``fnlttMultiAcnt``)은 누적을 차감해 만든다:
    ``Q2=반기−1Q``, ``Q3=3Q누적−반기``, ``Q4=연간−3Q누적``.

    직접 값과 차감 값이 섞이면 ``Σ4분기 ≠ 연간``이 나올 수 있고, 그것을
    ``TTM_MISMATCH``로 드러낸다 — 차감만으로 만들면 항상 같아져 검산이 무의미해진다.
    """

    latest_by_code: Dict[str, FinRow] = {}
    for code in REPRT_CODES:
        bucket = [r for r in rows if r.reprt_code == code]
        if bucket:
            latest_by_code[code] = max(bucket, key=lambda r: (r.available_at, r.rcept_no))

    cumulative: Dict[str, Optional[float]] = {
        code: (latest_by_code[code].cumulative() if code in latest_by_code else None)
        for code in REPRT_CODES
    }
    single: Dict[str, float] = {}
    for code, latest in latest_by_code.items():
        explicit = latest.single()
        if explicit is not None:
            single[code] = explicit

    q1, h1, q3, annual = (cumulative[k] for k in ("11013", "11012", "11014", "11011"))
    if "11013" not in single and q1 is not None:
        single["11013"] = q1
    if "11012" not in single and h1 is not None and q1 is not None:
        single["11012"] = h1 - q1
    elif "11012" not in single and h1 is not None and q1 is None and "11013" in single:
        single["11012"] = h1 - single["11013"]
    if "11014" not in single and q3 is not None and h1 is not None:
        single["11014"] = q3 - h1
    elif "11014" not in single and q3 is not None and h1 is None:
        base = single.get("11012")
        if base is None and "11013" in single:
            base = single["11013"]
        if base is not None:
            single["11014"] = q3 - base
    if "11011" not in single and annual is not None and q3 is not None:
        single["11011"] = annual - q3
    return single, cumulative


def ttm_mismatch_ratio(single: Mapping[str, float], annual: Optional[float]) -> Optional[float]:
    """``abs(Σ4분기 − 연간)/abs(연간)``. 비교할 수 없으면 ``None``."""

    if annual is None or annual == 0 or len(single) < 4:
        return None
    total = sum(single.values())
    return abs(total - annual) / abs(annual)


def compute_ttm(
    rows: Sequence[FinRow],
    ticker: str,
    t: datetime,
    *,
    fs_div: Optional[str] = None,
    tolerance: float = TTM_TOLERANCE,
) -> TTMResult:
    """``t`` 시점의 ``rev_TTM``. 4분기가 모자라거나 값이 없으면 ``None``.

    ``t`` 이후에 공시된 판은 쓰지 않는다(``available_at ≤ t``). 분기가
    비연속(중간 결측)이면 TTM을 만들지 않는다 — 보간하지 않는다.
    """

    if t.tzinfo is None:
        t = t.replace(tzinfo=KST)
    pool = [r for r in rows if r.ticker == ticker and r.available_at <= t]
    if not pool:
        return TTMResult(ticker=ticker, as_of=t, value=None, flags=("NO_FIN_ROW",))
    flags: List[str] = []
    if fs_div is None:
        try:
            fs_div, basis_flags = select_fs_div(pool)
        except DartFinError:
            return TTMResult(ticker=ticker, as_of=t, value=None, flags=("NO_FS_DIV",))
        flags.extend(basis_flags)
    pool = [r for r in pool if r.fs_div == fs_div]
    if not pool:
        return TTMResult(ticker=ticker, as_of=t, value=None, flags=("NO_FIN_ROW",))

    # 가장 최근 사업연도부터 본다. 4분기가 모자라면 한 해 앞으로만 내려간다.
    annual_rows = sorted({r.bsns_year for r in pool if r.reprt_code == "11011"}, reverse=True)
    for year in annual_rows:
        year_rows = [r for r in pool if r.bsns_year == year]
        single, cumulative = single_quarter_values(year_rows)
        if len(single) < 4:
            continue
        ratio = ttm_mismatch_ratio(single, cumulative.get("11011"))
        quarters = tuple(
            (code, single[code]) for code in ("11013", "11012", "11014", "11011") if code in single
        )
        value = sum(single.values())
        if ratio is not None and ratio > tolerance:
            flags.append("TTM_MISMATCH")
        if value <= 0:
            flags.append("NO_TTM")
        return TTMResult(
            ticker=ticker,
            as_of=t,
            value=value if value > 0 else None,
            quarters=quarters,
            annual_value=cumulative.get("11011"),
            mismatch_ratio=ratio,
            flags=tuple(flags),
        )
    return TTMResult(
        ticker=ticker,
        as_of=t,
        value=None,
        flags=tuple(flags + ["NO_TTM"]),
    )
