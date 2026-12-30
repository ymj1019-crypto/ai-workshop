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
  **사업보고서(11011)의 당기 금액은 4분기가 아니다** — 그 행의 ``thstrm_amount``
  를 단일분기로 쓰면 연간이 한 번 더 들어가 ratio 0.6~0.9의 거짓 불일치가 난다
  (무극이 §0-4 · 조이 F6). 그래서 ``single()``은 11011에 ``None``을 준다.
* **접수일은 둘 다 보존하고 as-of는 늦은 날** — ``rcept_no_dt``(접수번호 앞 8자리)와
  ``rcept_dt``(응답 접수일자)가 하루~엿새 벌어질 수 있다(18시 이후 제출은 익일 접수).
  ``asof_dt = max(둘)``을 쓰므로 게시 전 값을 미리 쓰지 않는다(조이 F1 · C1).
* **매출 계정만, 결정적으로** — ``compute_ttm``이 매출 행만 남기고, 같은 보고서에
  후보가 여럿이면 ``REVENUE_PRIORITY`` 순서로 고른다. 계정 필터가 없으면 정렬 첫
  행(``당기순이익``)이 매출로 쓰인다(조이 F5).
* **결산월 ≠ 12** — ``acc_mt``로 ``fiscal_end``를 계산하고, TTM은 달력 분기가
  아니라 **그 회사의 4분기** 기준이다.
* **연결/별도 혼재 금지** — ``fs_div``가 키다. ``CFS`` 우선, 없으면 ``OFS``
  (``FS_FALLBACK_OFS``). 두 판을 한 시계열에 섞지 않는다.
"""

from __future__ import annotations

import calendar
import math
import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Tuple

__all__ = [
    "KST",
    "REPRT_CODES",
    "REPRT_DATASETS",
    "REPRT_PRIORITY",
    "DART_FIN_COLUMNS",
    "REVENUE_ACCOUNTS",
    "REVENUE_PRIORITY",
    "OPERATING_INCOME_ACCOUNTS",
    "TTM_TOLERANCE",
    "TTM_SCOPE_ANNUAL",
    "TTM_SCOPE_ROLLING",
    "FinRow",
    "TTMResult",
    "fiscal_end_for",
    "parse_amount",
    "amount_with_mult",
    "fin_dataset_for",
    "select_fs_div",
    "choose_report_version",
    "fin_rows_from_multi_account",
    "latest_rows_by_report",
    "is_revenue_row",
    "is_operating_income_row",
    "revenue_rank",
    "revenue_key",
    "ambiguous_revenue_codes",
    "single_quarter_values",
    "compute_ttm",
    "ttm_mismatch_ratio",
    "OPM_FLAT_PP",
    "SUE_K",
    "SUE_K_MIN",
    "EarningsDirection",
    "fiscal_month_of",
    "fin_row_available_at",
    "ytd_rev_yoy",
    "ytd_op_yoy",
    "ytd_opm_d",
    "ytd_turnaround",
    "ytd_sue_proxy",
    "earnings_direction",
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

#: TTM 기준. 기본은 **마지막 확정 사업연도 연간**(기존 점수·지표와 호환)이고,
#: ``ROLLING_4Q``는 최근 4개 단일분기를 연도 경계 너머로 이어 붙인다.
#: 기본 전환은 전략 점수에 닿는 결정이라 별건이다(무극이 §2.4) — 그래서 결과마다
#: ``ttm_scope``를 붙여 어느 기준인지 숨기지 않는다.
TTM_SCOPE_ANNUAL = "ANNUAL_LAST_FY"
TTM_SCOPE_ROLLING = "ROLLING_4Q"

#: 롤링 창의 분기 간격 기대 범위(일). 3개월 = 89~92일.
ROLLING_GAP_MIN, ROLLING_GAP_MAX = 80, 100

#: 매출로 읽는 계정명(회사별 표기). 정규화는 **읽을 때** 한다.
REVENUE_ACCOUNTS: Tuple[str, ...] = ("매출액", "수익(매출액)", "영업수익", "매출")

#: 같은 보고서에 매출 후보가 여럿일 때 고르는 순서(앞이 우선). IFRS 표준 id가 가장 정확하다.
REVENUE_PRIORITY: Tuple[str, ...] = (
    "ifrs-full_Revenue", "ifrs_Revenue", "dart_Revenue",
    "매출액", "수익(매출액)", "영업수익", "매출",
)

#: 영업이익 계정명 — 매출과 같은 방식으로 TTM 검산을 붙일 수 있다(조이 R7).
OPERATING_INCOME_ACCOUNTS: Tuple[str, ...] = ("영업이익", "영업이익(손실)", "영업손실")

DART_FIN_COLUMNS: Tuple[str, ...] = (
    "ticker", "corp_code", "fiscal_end", "bsns_year", "reprt_code", "fs_div",
    "rcept_no", "rcept_dt", "rcept_no_dt", "asof_dt", "date_status", "date_diff_days",
    "thstrm_amount", "thstrm_add_amount", "frmtrm_amount",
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
    """``"1,234"``·``"1,234백만원"``·``"(1,234)"``·``"△1,234"``·``"-"``·``""`` → 숫자 또는 ``None``.

    ``-``와 빈 문자열은 **0이 아니라 없음**이다. 0으로 만들면 "미공개"와
    "금액 0"이 같아진다.

    괄호와 ``△``·``▲``는 **음수**다. DART 표는 손실·차감을 ``(1,234)``·``△1,234``로
    적는데, 부호를 버리면 값이 부호만 뒤집힌 채 통과한다(조이 F/P4).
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
        value = float(match.group(0).replace(",", ""))
    except ValueError:  # pragma: no cover - 정규식이 숫자만 잡는다
        return None
    if raw.startswith(("(", "△", "▲")):
        value = -abs(value)
    return value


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
    rcept_no_dt: Optional[date] = None
    asof_dt: Optional[date] = None
    flags: Tuple[str, ...] = field(default=(), compare=False)

    def __post_init__(self) -> None:
        """접수번호 날짜를 채우고 as-of를 **늦은 날**로 고정한다.

        저장소에 두 날짜 열이 없던 기존 파티션(``528b414``)도 이 계산으로 같은
        as-of를 얻는다 — 행을 지우거나 다시 받을 필요가 없다.
        """

        prefix = self.rcept_no_dt
        if prefix is None:
            prefix = _date_from_prefix(self.rcept_no)
        asof = self.asof_dt
        if asof is None:
            known = [day for day in (prefix, self.rcept_dt) if day is not None]
            asof = max(known) if known else None
        object.__setattr__(self, "rcept_no_dt", prefix)
        object.__setattr__(self, "asof_dt", asof)

    @property
    def available_at(self) -> datetime:
        """쓸 수 있는 시각 — **as-of 다음 날 00:00**(공시 원장과 같은 기본값).

        ``rcept_dt``가 접수번호 날짜보다 늦으면(18시 이후 제출 → 익일 접수) 늦은
        날을 쓴다. 이른 날을 쓰면 최대 6일을 미리 아는 것이 된다(조이 F1).
        """

        base = self.asof_dt or self.rcept_dt
        return datetime.combine(base + timedelta(days=1), time(0, 0), tzinfo=KST)

    @property
    def date_status(self) -> str:
        if self.rcept_no_dt is not None and self.rcept_no_dt != self.rcept_dt:
            return "DATE_MISMATCH"
        return "OK"

    @property
    def date_diff_days(self) -> int:
        """부호 있는 차이(접수일자 − 접수번호 날짜).

        양수는 정상(익일 접수), **음수는 접수번호가 더 늦는 이상**이다. 절댓값만
        남기면 이 둘을 구분할 수 없다(조이 F2).
        """

        if self.rcept_no_dt is None:
            return 0
        return (self.rcept_dt - self.rcept_no_dt).days

    @property
    def dataset(self) -> str:
        return fin_dataset_for(self.reprt_code)

    def cumulative(self) -> Optional[float]:
        """누적 금액(1Q·반기·3Q·연간 모두 "그 기간까지의 누적")."""

        if self.thstrm_add_amount is not None:
            return self.thstrm_add_amount
        return self.thstrm_amount

    def single(self) -> Optional[float]:
        """명시된 **단일분기** 금액. 없거나 그것이 단일분기가 아니면 ``None``.

        ``fnlttSinglAcntAll``은 ``thstrm_amount``(당기 3개월)와
        ``thstrm_add_amount``(누적)를 둘 다 주므로 단일분기를 직접 알 수 있다.
        ``fnlttMultiAcnt``은 누적만 주므로 ``thstrm_add_amount``가 없고, 그때는
        :func:`single_quarter_values`가 누적을 차감해 만든다.

        **사업보고서(11011)는 ``None``** — 그 행의 당기 금액은 연간(12개월)이다.
        이 구분이 없으면 연간이 4분기 하나로 합산되어 ``Σ4분기 = 연간 + Q1+Q2+Q3``
        가 되고, ratio 0.6~0.9의 거짓 ``TTM_MISMATCH``가 생긴다.
        """

        if self.reprt_code == "11011" or self.thstrm_add_amount is None:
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

        def day(value: Optional[date]) -> str:
            return "" if value is None else value.isoformat()

        return {
            "ticker": self.ticker,
            "corp_code": self.corp_code,
            "fiscal_end": self.fiscal_end.isoformat(),
            "bsns_year": str(int(self.bsns_year)),
            "reprt_code": self.reprt_code,
            "fs_div": self.fs_div,
            "rcept_no": self.rcept_no,
            "rcept_dt": self.rcept_dt.isoformat(),
            "rcept_no_dt": day(self.rcept_no_dt),
            "asof_dt": day(self.asof_dt),
            "date_status": self.date_status,
            "date_diff_days": "" if self.rcept_no_dt is None else str(self.date_diff_days),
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


def _date_from_prefix(rcept_no: str) -> Optional[date]:
    """접수번호 앞 8자리 → 날짜. 형식이 아니면 ``None``."""

    raw = str(rcept_no or "").strip()
    if not _RCEPT_RE.match(raw):
        return None
    try:
        return date(int(raw[0:4]), int(raw[4:6]), int(raw[6:8]))
    except ValueError:
        return None


def _rcept_dates_of(
    raw: Mapping[str, object], *, fallback: Optional[date]
) -> Tuple[str, Optional[date], date, date, Tuple[str, ...]]:
    """``(rcept_no, rcept_no_dt, rcept_dt, asof_dt, flags)``.

    두 날짜를 **둘 다** 남긴다. 접수번호가 날짜로 풀리지 않으면 접수일자로 대신하고
    ``RCEPT_NO_MISSING``을 남긴다(시점을 추정하지 않는다는 규칙의 표시).
    """

    rcept_no = str(raw.get("rcept_no", "") or "").strip()
    prefix = _date_from_prefix(rcept_no)
    flags: List[str] = []
    if prefix is None:
        flags.append("RCEPT_NO_MISSING")
    raw_dt = str(raw.get("rcept_dt", "") or "").strip()
    rcept_dt: Optional[date] = None
    if raw_dt:
        for fmt in ("%Y%m%d", "%Y-%m-%d"):
            try:
                rcept_dt = datetime.strptime(raw_dt, fmt).date()
                break
            except ValueError:
                continue
        if rcept_dt is None:
            flags.append("BAD_RCEPT_DT")
    if rcept_dt is None:
        if prefix is not None:
            rcept_dt = prefix
        else:
            if fallback is None:
                raise DartFinError("rcept_no도 rcept_dt도 없고 fallback 날짜도 없다")
            rcept_dt = fallback
            flags.append("RCEPT_DT_DERIVED")
    asof = max(day for day in (prefix, rcept_dt) if day is not None)
    if prefix is not None and prefix != rcept_dt:
        flags.append("DATE_MISMATCH")
    return rcept_no, prefix, rcept_dt, asof, tuple(flags)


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
        rcept_no, rcept_no_dt, rcept_dt, asof_dt, flags = _rcept_dates_of(raw, fallback=collected_on)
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
                rcept_no_dt=rcept_no_dt,
                asof_dt=asof_dt,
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

def is_revenue_row(row: FinRow) -> bool:
    """매출로 읽을 행인가 — 계정명 별칭 또는 IFRS 표준 id."""

    name = row.account_nm.strip()
    if name in REVENUE_ACCOUNTS:
        return True
    # IFRS 표준 id가 오면 그쪽이 더 정확하다.
    return row.account_id.strip() in ("ifrs-full_Revenue", "ifrs_Revenue", "dart_Revenue")


def is_operating_income_row(row: FinRow) -> bool:
    """영업이익으로 읽을 행인가 — 매출과 같은 방식으로 TTM을 검산할 수 있다(조이 R7)."""

    name = row.account_nm.strip()
    if name in OPERATING_INCOME_ACCOUNTS:
        return True
    return row.account_id.strip() in ("ifrs-full_OperatingProfit", "ifrs_OperatingProfit")


def revenue_key(row: FinRow) -> str:
    """정규 계정 키 — 분기별로 같은 계정을 골랐는지 판정하는 값.

    IFRS 표준 id가 있으면 id, 없으면 대표 계정명, 매출이 아니면
    ``NON_REVENUE:<계정>``이다. 계정 혼재는 검산 비율이 0으로 나와 드러나지
    않으므로(텔레스코핑) 별도 지표(P2)로만 잡힌다.
    """

    account_id = row.account_id.strip()
    name = row.account_nm.strip()
    if account_id in ("ifrs-full_Revenue", "ifrs_Revenue", "dart_Revenue"):
        return account_id
    if name in REVENUE_ACCOUNTS:
        return name
    if account_id:
        return f"NON_REVENUE:{account_id}"
    return f"NON_REVENUE:{name}" if name else "NON_REVENUE:"


def revenue_rank(row: FinRow) -> int:
    """매출 후보 우선순위 — 클수록 우선. ``REVENUE_PRIORITY`` 앞쪽이 가장 정확하다."""

    account_id = row.account_id.strip()
    name = row.account_nm.strip()
    for index, candidate in enumerate(REVENUE_PRIORITY):
        if account_id == candidate or name == candidate:
            return len(REVENUE_PRIORITY) - index
    return 0


def latest_rows_by_report(rows: Sequence[FinRow]) -> Dict[str, FinRow]:
    """``reprt_code``별 최신 판 한 행.

    같은 보고서에 판이 여럿이면 ``(available_at, rcept_no)``가 가장 큰 행을 고른다.
    그 뒤에도 갈리면(같은 보고서·같은 접수번호의 여러 계정) **매출 우선순위 →
    계정명 → 계정 id → sj_div** 순으로 고정한다. 이 결정 규칙이 없으면 파티션의 행 순서가
    값을 바꾼다(조이 F5) — 저장 순서가 달라지면 같은 데이터에서 다른 매출이 나온다.

    :func:`single_quarter_values`·:func:`compute_ttm`·진단 도구가 **같은 선택**을
    하도록 이 함수 하나를 공유한다.
    """

    latest: Dict[str, FinRow] = {}
    for code in REPRT_CODES:
        bucket = [r for r in rows if r.reprt_code == code]
        if bucket:
            latest[code] = max(
                bucket,
                key=lambda r: (r.available_at, r.rcept_no, revenue_rank(r),
                               r.account_nm, r.account_id, r.sj_div),
            )
    return latest


def ambiguous_revenue_codes(rows: Sequence[FinRow]) -> Tuple[str, ...]:
    """같은 판본에 매출 후보가 여럿이고 **누적값이 서로 다른** 보고서 코드.

    표기만 다른 중복(값이 같음)은 모호하지 않다. 값이 다르면 어느 계정을 고르느냐가
    매출을 바꾸므로 ``AMBIGUOUS_REVENUE``로 드러낸다(조이 R5).
    """

    ambiguous: List[str] = []
    for code in REPRT_CODES:
        bucket = [r for r in rows if r.reprt_code == code and is_revenue_row(r)]
        if not bucket:
            continue
        latest_key = max((r.available_at, r.rcept_no) for r in bucket)
        values = {
            r.cumulative()
            for r in bucket
            if (r.available_at, r.rcept_no) == latest_key and r.cumulative() is not None
        }
        if len(values) > 1:
            ambiguous.append(code)
    return tuple(ambiguous)


def single_quarter_values(rows: Sequence[FinRow]) -> Tuple[Dict[str, float], Dict[str, Optional[float]]]:
    """누적 → 단일분기. ``(단일분기 dict, 누적 dict)``.

    같은 ``reprt_code``에 판이 여럿이면 :func:`latest_rows_by_report`가 고른 행을 쓴다.

    단일분기를 **직접 주는 행**(``thstrm_add_amount`` 있음)은 그 값을 쓰고, 주지
    않는 행(``fnlttMultiAcnt``)은 누적을 차감해 만든다:
    ``Q2=반기−1Q``, ``Q3=3Q누적−반기``, ``Q4=연간−3Q누적``.

    **연간(11011)의 당기 금액은 단일분기로 쓰지 않는다.** 그 값은 12개월 합이라
    4분기로 넣으면 연간이 두 번 들어간다. 그래서 Q4는 언제나 ``연간 − 3Q누적``이다.

    직접 값과 차감 값이 섞이면 ``Σ4분기 ≠ 연간``이 나올 수 있고, 그것을
    ``TTM_MISMATCH``로 드러낸다 — 차감만으로 만들면 항상 같아져 검산이 무의미해진다.
    """

    latest_by_code = latest_rows_by_report(rows)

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


def _quarter_points(pool: Sequence[FinRow]) -> List[Tuple[date, str, int, float]]:
    """사용 가능한 단일분기를 ``(결산일, 보고서, 사업연도, 값)`` 으로 펼쳐 날짜순 정렬."""

    points: Dict[date, Tuple[date, str, int, float]] = {}
    for year in sorted({r.bsns_year for r in pool}):
        year_rows = [r for r in pool if r.bsns_year == year]
        latest = latest_rows_by_report(year_rows)
        single, _ = single_quarter_values(year_rows)
        for code, value in single.items():
            row = latest.get(code)
            if row is not None:
                points[row.fiscal_end] = (row.fiscal_end, code, int(year), float(value))
    return sorted(points.values())


def _rolling_window(
    points: Sequence[Tuple[date, str, int, float]]
) -> Optional[Tuple[Tuple[date, str, int, float], ...]]:
    """최근 4개 분기가 **3개월 간격으로 이어지는지** 확인하고 그 창을 돌려준다.

    중간 분기가 비면(간격 180일 등) 창을 만들지 않는다 — 보간하지 않는다.
    """

    if len(points) < 4:
        return None
    window = tuple(points[-4:])
    for prev, current in zip(window, window[1:]):
        gap = (current[0] - prev[0]).days
        if not ROLLING_GAP_MIN <= gap <= ROLLING_GAP_MAX:
            return None
    return window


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
    scope: str = TTM_SCOPE_ANNUAL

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
            # 어느 기준의 TTM인지 숨기지 않는다(무극이 §2.4 · §5.4-5).
            "ttm_scope": self.scope,
            "quarters": [q for q, _ in self.quarters],
            "annual_value": self.annual_value,
            "mismatch_ratio": self.mismatch_ratio,
            "flags": list(self.flags),
        }


def _rolling_result(
    pool: Sequence[FinRow],
    ticker: str,
    t: datetime,
    flags: Sequence[str],
) -> TTMResult:
    """최근 4개 단일분기 합 — 연도 경계를 넘어 이어 붙인다.

    예: 2026-11 시점 = FY2025 Q4 + 2026 Q1~Q3. 마지막 확정 사업연도만 쓰는 기본
    기준(``ANNUAL_LAST_FY``)과 달리 분기마다 갱신된다. 검산 비율은 한 사업연도의
    연간과 비교하는 값이 아니므로 ``None``이다(연간 검산은 기본 기준의 몫).
    """

    window = _rolling_window(_quarter_points(pool))
    if window is None:
        return TTMResult(
            ticker=ticker,
            as_of=t,
            value=None,
            flags=tuple(flags) + ("NO_TTM",),
            scope=TTM_SCOPE_ROLLING,
        )
    quarters = tuple((code, value) for _, code, _, value in window)
    value = sum(item[3] for item in window)
    extra: Tuple[str, ...] = () if value > 0 else ("NO_TTM",)
    return TTMResult(
        ticker=ticker,
        as_of=t,
        value=value if value > 0 else None,
        quarters=quarters,
        annual_value=None,
        mismatch_ratio=None,
        flags=tuple(flags) + extra,
        scope=TTM_SCOPE_ROLLING,
    )


def compute_ttm(
    rows: Sequence[FinRow],
    ticker: str,
    t: datetime,
    *,
    fs_div: Optional[str] = None,
    tolerance: float = TTM_TOLERANCE,
    scope: str = TTM_SCOPE_ANNUAL,
) -> TTMResult:
    """``t`` 시점의 ``rev_TTM``.

    * **매출 행만** 쓴다(:func:`is_revenue_row`). 계정 필터가 없으면 정렬 첫 행
      (``당기순이익``)이 매출로 쓰인다(조이 F5).
    * ``t`` 이후에 공시된 판은 쓰지 않는다(``available_at ≤ t``, as-of는 늦은 날).
    * ``scope=TTM_SCOPE_ANNUAL``(기본) = 마지막 확정 사업연도의 4분기 합 + 연간 검산.
      ``scope=TTM_SCOPE_ROLLING`` = 최근 4개 단일분기(연도 경계 넘음) — 분기마다 갱신된다.
    """

    if scope not in (TTM_SCOPE_ANNUAL, TTM_SCOPE_ROLLING):
        raise DartFinError(f"scope는 {TTM_SCOPE_ANNUAL}/{TTM_SCOPE_ROLLING}이다: {scope!r}")
    if t.tzinfo is None:
        t = t.replace(tzinfo=KST)
    pool = [r for r in rows if r.ticker == ticker and r.available_at <= t]
    if not pool:
        return TTMResult(ticker=ticker, as_of=t, value=None, flags=("NO_FIN_ROW",), scope=scope)
    flags: List[str] = []
    pool = [r for r in pool if is_revenue_row(r)]
    if not pool:
        return TTMResult(ticker=ticker, as_of=t, value=None,
                         flags=("NO_REV_ACCOUNT",), scope=scope)
    if fs_div is None:
        try:
            fs_div, basis_flags = select_fs_div(pool)
        except DartFinError:
            return TTMResult(ticker=ticker, as_of=t, value=None, flags=("NO_FS_DIV",), scope=scope)
        flags.extend(basis_flags)
    pool = [r for r in pool if r.fs_div == fs_div]
    if not pool:
        return TTMResult(ticker=ticker, as_of=t, value=None, flags=("NO_FIN_ROW",), scope=scope)
    if ambiguous_revenue_codes(pool):
        flags.append("AMBIGUOUS_REVENUE")

    if scope == TTM_SCOPE_ROLLING:
        return _rolling_result(pool, ticker, t, flags)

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
            scope=scope,
        )
    return TTMResult(
        ticker=ticker,
        as_of=t,
        value=None,
        flags=tuple(flags + ["NO_TTM"]),
        scope=scope,
    )


# ---------------------------------------------------------------------------
# 이익 방향 — 같은 보고서끼리 누적(YTD) YoY · SUE 대용 (단일분기 차감 없이)
#
# TTM 126건은 단일분기 값을 누적에서 차감할 때 생겼다. 그래서 이익 방향은 같은
# ``reprt_code``(연초 이후 누적)끼리 전년 동기를 비교한다 — 차감이 필요 없다.
# 모든 값은 PIT 규칙으로 자른다: 사용 행의 늦은 접수일(``asof_dt``) 다음 거래일
# 00:00 KST 이후에만 그 행을 쓴다(거래일 캘린더가 없으면 다음 달력일, 호출자 주입).
# 결측·불일치는 0이나 중립값으로 채우지 않고 ``None`` + 명시적 flag로 남긴다.
# ---------------------------------------------------------------------------

#: 영업이익률 변화가 이 값(%p)보다 작으면 ``FLAT``.
OPM_FLAT_PP = 0.5
#: SUE 대용 — 목표 과거 같은 기간 변화 수 / 최소 수
SUE_K = 8
SUE_K_MIN = 4


def fiscal_month_of(reprt_code: str, fiscal_end: date) -> int:
    """보고서 종류 × 보고서 결산일 → **사업연도 결산월**(1~12). 6월 결산이면 6."""

    if reprt_code not in REPRT_CODES:
        raise DartFinError(f"reprt_code는 {tuple(REPRT_CODES)} 중 하나다: {reprt_code!r}")
    shift = {"11013": 3, "11012": 6, "11014": 9, "11011": 12}[reprt_code]
    month = fiscal_end.month - shift
    while month <= 0:
        month += 12
    while month > 12:
        month -= 12
    return month


def fin_row_available_at(
    row: FinRow,
    next_trading_day: Optional[Callable[[date], date]] = None,
) -> datetime:
    """그 행을 쓸 수 있는 시각 — 사용 행의 **늦은 접수일 다음 거래일 00:00 KST**.

    두 접수일(``rcept_no_dt``·``rcept_dt``)이 다르면 늦은 날(``asof_dt``)을 쓴다.
    ``next_trading_day`` 를 주면 그 함수로 다음 거래일을 잡고(KRX 달력 등), 없으면
    다음 달력일을 쓴다.
    """

    receipt = row.asof_dt
    if receipt is None:
        known = [d for d in (row.rcept_no_dt, row.rcept_dt) if d is not None]
        receipt = max(known) if known else row.rcept_dt
    nxt = next_trading_day(receipt) if next_trading_day is not None else receipt + timedelta(days=1)
    return datetime.combine(nxt, time(0, 0), tzinfo=KST)


def ytd_rev_yoy(current: Optional[float], prior: Optional[float]) -> Optional[float]:
    """누적 매출 YoY. 전년 ``<= 0`` 또는 결측 → ``None`` (0으로 채우지 않는다)."""

    if current is None or prior is None or prior <= 0:
        return None
    return current / prior - 1.0


def ytd_op_yoy(current: Optional[float], prior: Optional[float]) -> Optional[float]:
    """누적 영업이익 YoY. 전년 ``<= 0`` 또는 결측 → ``None``."""

    if current is None or prior is None or prior <= 0:
        return None
    return current / prior - 1.0


def ytd_opm_d(
    op_current: Optional[float],
    op_prior: Optional[float],
    rev_current: Optional[float],
    rev_prior: Optional[float],
) -> Optional[float]:
    """영업이익률 변화(%p) = (올해 OPM − 전년 OPM) × 100. 모자라면 ``None``."""

    if op_current is None or op_prior is None or rev_current is None or rev_prior is None:
        return None
    if rev_current <= 0 or rev_prior <= 0:
        return None
    return (op_current / rev_current - op_prior / rev_prior) * 100.0


def ytd_turnaround(op_current: Optional[float], op_prior: Optional[float]) -> Optional[int]:
    """흑자 전환 — 전년 같은 기간 누적 ``<= 0`` ∧ 올해 ``> 0`` → 1, 아니면 0. 결측 ``None``."""

    if op_current is None or op_prior is None:
        return None
    return 1 if (op_prior <= 0 and op_current > 0) else 0


def ytd_sue_proxy(
    current_change: Optional[float],
    history: Sequence[Optional[float]],
    *,
    k: int = SUE_K,
    k_min: int = SUE_K_MIN,
) -> Tuple[Optional[float], int, str]:
    """SUE 대용 = 전년 대비 변화 ÷ 과거 같은 기간 변화 ``k``개의 표본표준편차(ddof=1).

    반환 ``(proxy, sue_n_years, flag)``.
    ``sue_n_years < k_min`` → ``(None, n, "SUE_INSUFFICIENT_HISTORY")``;
    표준편차 0 → ``(None, n, "SUE_ZERO_STD")``.
    """

    used = [float(x) for x in history if x is not None][-k:]
    n = len(used)
    if current_change is None or n < k_min:
        return None, n, "SUE_INSUFFICIENT_HISTORY"
    mean = sum(used) / n
    var = sum((x - mean) ** 2 for x in used) / (n - 1)
    std = math.sqrt(var)
    if std == 0.0 or not math.isfinite(std):
        return None, n, "SUE_ZERO_STD"
    return float(current_change) / std, n, ""


@dataclass(frozen=True)
class EarningsDirection:
    """같은 보고서끼리 누적 YoY로 본 이익 방향 — 결측·불일치는 ``None`` + flag."""

    ticker: str
    as_of: datetime
    bsns_year: Optional[int]
    reprt_code: str
    fs_div: Optional[str]
    fiscal_month: Optional[int]
    ytd_revenue: Optional[float]
    ytd_operating_income: Optional[float]
    prior_revenue: Optional[float]
    prior_operating_income: Optional[float]
    ytd_opm: Optional[float]
    prior_opm: Optional[float]
    ytd_rev_yoy: Optional[float]
    ytd_op_yoy: Optional[float]
    ytd_opm_d: Optional[float]
    opm_d_flag: str = ""
    ytd_turnaround: Optional[int] = None
    ytd_sue_proxy: Optional[float] = None
    sue_n_years: int = 0
    #: "" 이면 계산됨. 아니면 비교를 건넌 사유 코드(FS_DIV_MISMATCH 등).
    skipped: str = ""
    flags: Tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.skipped

    def as_dict(self) -> Dict[str, object]:
        return {
            "ticker": self.ticker,
            "as_of": self.as_of.isoformat(),
            "bsns_year": self.bsns_year,
            "reprt_code": self.reprt_code,
            "fs_div": self.fs_div,
            "fiscal_month": self.fiscal_month,
            "ytd_revenue": self.ytd_revenue,
            "ytd_operating_income": self.ytd_operating_income,
            "prior_revenue": self.prior_revenue,
            "prior_operating_income": self.prior_operating_income,
            "ytd_opm": self.ytd_opm,
            "prior_opm": self.prior_opm,
            "ytd_rev_yoy": self.ytd_rev_yoy,
            "ytd_op_yoy": self.ytd_op_yoy,
            "ytd_opm_d": self.ytd_opm_d,
            "opm_d_flag": self.opm_d_flag,
            "ytd_turnaround": self.ytd_turnaround,
            "ytd_sue_proxy": self.ytd_sue_proxy,
            "sue_n_years": self.sue_n_years,
            "skipped": self.skipped,
            "flags": list(self.flags),
        }


def earnings_direction(
    rows: Sequence[FinRow],
    *,
    as_of: datetime,
    ticker: Optional[str] = None,
    reprt_code: Optional[str] = None,
    fs_div: Optional[str] = None,
    next_trading_day: Optional[Callable[[date], date]] = None,
    sue_k: int = SUE_K,
    sue_k_min: int = SUE_K_MIN,
) -> EarningsDirection:
    """``as_of`` 시점에 알 수 있는 **가장 최근 누적 보고서**의 이익 방향.

    * 같은 ``reprt_code``(YTD 누적)끼리 ``bsns_year`` 와 ``bsns_year − 1`` 을 비교한다.
    * ``fs_div`` 는 한 비교 안에서 고정한다(CFS 우선, 없으면 OFS). 전년 같은 보고서에
      같은 판이 없으면 ``FS_DIV_MISMATCH`` 로 건넌다.
    * 결산월(``fiscal_month_of``)이 다르면 ``FISCAL_MONTH_MISMATCH``, 전년 같은
      ``reprt_code`` 가 없으면 ``REPRT_CODE_MISMATCH`` 로 건넌다.
    * 행의 사용 가능 시각은 :func:`fin_row_available_at` — 늦은 접수일 다음 거래일
      00:00 KST. ``as_of`` 는 그 시각 이후에만 그 행을 본다(양쪽 시점 모두).
    """

    if as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=KST)
    as_of = as_of.astimezone(KST)
    if reprt_code is not None and reprt_code not in REPRT_CODES:
        raise DartFinError(f"reprt_code는 {tuple(REPRT_CODES)} 중 하나다: {reprt_code!r}")

    pool = [
        r for r in rows
        if (ticker is None or r.ticker == ticker)
        and fin_row_available_at(r, next_trading_day) <= as_of
    ]
    if reprt_code is not None:
        pool = [r for r in pool if r.reprt_code == reprt_code]
    revenue_rows = [r for r in pool if is_revenue_row(r)]
    op_rows = [r for r in pool if is_operating_income_row(r)]
    resolved_ticker = ticker or (rows[0].ticker if rows else "")

    def _skipped(
        flag_code: str,
        *,
        bsns_year: Optional[int] = None,
        code: str = "",
        basis: Optional[str] = None,
        month: Optional[int] = None,
    ) -> EarningsDirection:
        return EarningsDirection(
            ticker=resolved_ticker, as_of=as_of, bsns_year=bsns_year,
            reprt_code=code or (reprt_code or ""), fs_div=basis, fiscal_month=month,
            ytd_revenue=None, ytd_operating_income=None, prior_revenue=None,
            prior_operating_income=None, ytd_opm=None, prior_opm=None,
            ytd_rev_yoy=None, ytd_op_yoy=None, ytd_opm_d=None, ytd_turnaround=None,
            ytd_sue_proxy=None, sue_n_years=0, skipped=flag_code, flags=(flag_code,),
        )

    if not revenue_rows:
        return _skipped("NO_AVAILABLE_REPORT")

    # 1) 가장 최근 누적 보고서 (bsns_year, reprt_code)
    keys = sorted({(r.bsns_year, r.reprt_code) for r in revenue_rows})
    fiscal_end_by_key = {
        (y, c): max(r.fiscal_end for r in revenue_rows if r.bsns_year == y and r.reprt_code == c)
        for y, c in keys
    }
    year, code = max(
        keys,
        key=lambda key: (fiscal_end_by_key[key], REPRT_PRIORITY.get(key[1], 0), key[0]),
    )

    current_all = [r for r in revenue_rows if r.bsns_year == year and r.reprt_code == code]
    if fs_div is not None:
        basis = fs_div
    else:
        try:
            basis, _ = select_fs_div(current_all)
        except DartFinError:
            return _skipped("FS_DIV_MISMATCH", bsns_year=year, code=code)
    current_rev_rows = [r for r in current_all if r.fs_div == basis]
    if not current_rev_rows:
        return _skipped("FS_DIV_MISMATCH", bsns_year=year, code=code, basis=basis)

    # 2) 전년 같은 reprt_code — 같은 fs_div 인가
    prior_year = int(year) - 1
    prior_all = [r for r in revenue_rows if r.bsns_year == prior_year and r.reprt_code == code]
    prior_rev_rows = [r for r in prior_all if r.fs_div == basis]
    if not prior_rev_rows:
        flag_code = "FS_DIV_MISMATCH" if prior_all else "REPRT_CODE_MISMATCH"
        return _skipped(flag_code, bsns_year=year, code=code, basis=basis)

    # 3) 결산월 일치
    cur_rev_row = latest_rows_by_report(current_rev_rows)[code]
    prior_rev_row = latest_rows_by_report(prior_rev_rows)[code]
    cur_month = fiscal_month_of(code, cur_rev_row.fiscal_end)
    prior_month = fiscal_month_of(code, prior_rev_row.fiscal_end)
    if cur_month != prior_month:
        return _skipped(
            "FISCAL_MONTH_MISMATCH", bsns_year=year, code=code, basis=basis, month=cur_month
        )

    flags: List[str] = []

    def _cumulative(source, y: int, rcode: str, b: str) -> Optional[float]:
        picked = latest_rows_by_report(
            [r for r in source if r.bsns_year == y and r.reprt_code == rcode and r.fs_div == b]
        )
        row = picked.get(rcode)
        return row.cumulative() if row is not None else None

    cur_rev = cur_rev_row.cumulative()
    prior_rev = prior_rev_row.cumulative()
    cur_op = _cumulative(op_rows, year, code, basis)
    prior_op = _cumulative(op_rows, prior_year, code, basis)
    for label, value in (
        ("CURRENT_REV_MISSING", cur_rev),
        ("PRIOR_REV_MISSING", prior_rev),
        ("CURRENT_OP_MISSING", cur_op),
        ("PRIOR_OP_MISSING", prior_op),
    ):
        if value is None:
            flags.append(label)

    rev_yoy = ytd_rev_yoy(cur_rev, prior_rev)
    if rev_yoy is None and cur_rev is not None and prior_rev is not None and prior_rev <= 0:
        flags.append("REV_YOY_NONPOSITIVE_BASE")
    op_yoy = ytd_op_yoy(cur_op, prior_op)
    if op_yoy is None and cur_op is not None and prior_op is not None and prior_op <= 0:
        flags.append("OP_YOY_NONPOSITIVE_BASE")

    opm = (cur_op / cur_rev) if (cur_op is not None and cur_rev is not None and cur_rev > 0) else None
    prior_opm = (
        (prior_op / prior_rev)
        if (prior_op is not None and prior_rev is not None and prior_rev > 0)
        else None
    )
    opm_d = ytd_opm_d(cur_op, prior_op, cur_rev, prior_rev)
    opm_d_flag = ""
    if opm_d is None:
        if cur_op is not None and prior_op is not None:
            flags.append("OPM_D_NA")
    elif abs(opm_d) < OPM_FLAT_PP:
        opm_d_flag = "FLAT"
        flags.append("OPM_D_FLAT")

    turnaround = ytd_turnaround(cur_op, prior_op)
    if turnaround is None:
        flags.append("TURNAROUND_NA")

    # 4) SUE 대용 — 같은 reprt_code·fs_div·결산월의 과거 누적 영업이익 변화
    op_by_year: Dict[int, float] = {}
    for y in range(int(year) - sue_k - 1, int(year) + 1):
        picked = latest_rows_by_report(
            [r for r in revenue_rows if r.bsns_year == y and r.reprt_code == code and r.fs_div == basis]
        )
        rev_row = picked.get(code)
        if rev_row is None or fiscal_month_of(code, rev_row.fiscal_end) != cur_month:
            continue
        value = _cumulative(op_rows, y, code, basis)
        if value is not None:
            op_by_year[y] = value
    history: List[float] = []
    for y in range(int(year) - sue_k, int(year)):
        if y in op_by_year and (y - 1) in op_by_year:
            history.append(op_by_year[y] - op_by_year[y - 1])
    current_change = (cur_op - prior_op) if (cur_op is not None and prior_op is not None) else None
    sue, sue_n, sue_flag = ytd_sue_proxy(current_change, history, k=sue_k, k_min=sue_k_min)
    if sue_flag:
        flags.append(sue_flag)

    return EarningsDirection(
        ticker=resolved_ticker,
        as_of=as_of,
        bsns_year=int(year),
        reprt_code=code,
        fs_div=basis,
        fiscal_month=cur_month,
        ytd_revenue=cur_rev,
        ytd_operating_income=cur_op,
        prior_revenue=prior_rev,
        prior_operating_income=prior_op,
        ytd_opm=opm,
        prior_opm=prior_opm,
        ytd_rev_yoy=rev_yoy,
        ytd_op_yoy=op_yoy,
        ytd_opm_d=opm_d,
        opm_d_flag=opm_d_flag,
        ytd_turnaround=turnaround,
        ytd_sue_proxy=sue,
        sue_n_years=sue_n,
        skipped="",
        flags=tuple(flags),
    )
