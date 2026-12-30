"""Module 15 — 질 함정 필터(Quality Trap Filter): 점수는 그대로, 탈락·경고만 기록.

**배점 무변경.** ``af-v3`` 배점(35/29/18/12/6, ``b4=0``)은 이 모듈이 건드리지 않는다.
질은 점수에 더하지 않고, 순위 계산 **전/후** 단계에서

* 탈락(제외) 사유를 기록하고(``excluded_by``) — 순위에서 뺄지 결정한다.
* 경고·결측 플래그를 남긴다(``warnings`` · ``flags``).

무극이 사전 등록 명세의 코드·문턱을 그대로 쓴다.

제외(``QF_X*``)
  * ``QF_X1_GOVERNANCE`` — 감사의견 비적정 · 관리종목 · 거래정지. 이력이 없으면
    추측하지 않고 ``GOV_HISTORY_MISSING`` 으로 남긴다(``missing_history_policy``).
  * ``QF_X2_CAPITAL_IMPAIR`` — 자본총계 ``<= 0``.
  * ``QF_X3_DEBT_RATIO`` — 부채비율 ``> 400%`` (금융 ``EXEMPT_FIN``).
  * ``QF_X4_INT_COVERAGE`` — 연간 영업이익/이자비용 ``< 1.0`` 2년 연속
    (무차입 ``NO_DEBT`` · 금융 · 지주 면제).
  * ``QF_X5_CHRONIC_LOSS`` — 3년 연속 영업적자 ∧ 최신 누적 영업이익 ``<= 0``.
    최신 누적 영업이익 ``> 0`` 이면 ``TURNAROUND_WATCH`` 로 통과시킨다.

경고(``QF_W*``)
  * ``QF_W_DEBT_ELEVATED`` — ``200% < 부채비율 <= 400%``.
  * ``QF_W_OCF_DIVERGENCE`` — 3년 누적 OCF ``< 0`` ∧ 3년 누적 영업이익 ``> 0``.
    미충족(자료 없음)이면 ``QF_OCF_NA``.
  * ``QF_W_DILUTION_90D`` — 최근 90역일 CB/BW/유증 공시.

입력 결측은 추측·0 대체 없이 ``QF_INPUT_MISSING:<항목>`` 으로 남긴다.
각 규칙은 :class:`QualityConfig` 의 토글(켬/끔)으로 끌 수 있다.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .schema import KST

# ---------------------------------------------------------------------------
# 코드
# ---------------------------------------------------------------------------

QF_X1_GOVERNANCE = "QF_X1_GOVERNANCE"
QF_X2_CAPITAL_IMPAIR = "QF_X2_CAPITAL_IMPAIR"
QF_X3_DEBT_RATIO = "QF_X3_DEBT_RATIO"
QF_X4_INT_COVERAGE = "QF_X4_INT_COVERAGE"
QF_X5_CHRONIC_LOSS = "QF_X5_CHRONIC_LOSS"

QF_W_DEBT_ELEVATED = "QF_W_DEBT_ELEVATED"
QF_W_OCF_DIVERGENCE = "QF_W_OCF_DIVERGENCE"
QF_W_DILUTION_90D = "QF_W_DILUTION_90D"

GOV_HISTORY_MISSING = "GOV_HISTORY_MISSING"
EXEMPT_FIN = "EXEMPT_FIN"
EXEMPT_HOLDING = "EXEMPT_HOLDING"
NO_DEBT = "NO_DEBT"
TURNAROUND_WATCH = "TURNAROUND_WATCH"
QF_OCF_NA = "QF_OCF_NA"
QF_INPUT_MISSING_PREFIX = "QF_INPUT_MISSING:"

EXCLUSION_CODES: Tuple[str, ...] = (
    QF_X1_GOVERNANCE, QF_X2_CAPITAL_IMPAIR, QF_X3_DEBT_RATIO,
    QF_X4_INT_COVERAGE, QF_X5_CHRONIC_LOSS,
)
WARNING_CODES: Tuple[str, ...] = (
    QF_W_DEBT_ELEVATED, QF_W_OCF_DIVERGENCE, QF_W_DILUTION_90D,
)

QUALITY_LABELS: Mapping[str, str] = {
    QF_X1_GOVERNANCE: "감사의견 비적정·관리종목·거래정지",
    QF_X2_CAPITAL_IMPAIR: "자본총계 0 이하(자본잠식)",
    QF_X3_DEBT_RATIO: "부채비율 400% 초과",
    QF_X4_INT_COVERAGE: "이자보상배율 1 미만 2년 연속",
    QF_X5_CHRONIC_LOSS: "3년 연속 영업적자 무전환",
    QF_W_DEBT_ELEVATED: "부채비율 200% 초과 400% 이하",
    QF_W_OCF_DIVERGENCE: "3년 누적 영업현금흐름 음수 ∧ 3년 누적 영업이익 양수",
    QF_W_DILUTION_90D: "최근 90역일 CB·BW·유상증자 공시",
    GOV_HISTORY_MISSING: "관리·감사의견 이력 없음",
    EXEMPT_FIN: "금융업 면제",
    EXEMPT_HOLDING: "지주회사 면제",
    NO_DEBT: "무차입 면제",
    TURNAROUND_WATCH: "3년 연속 적자이나 최신 누적 영업이익 흑자 — 추적 통과",
    QF_OCF_NA: "영업현금흐름 3년 자료 없음",
}

#: 적정으로 보는 감사의견 표기(소문자 정규화). 그 밖의 알려진 비적정 표기는 제외.
CLEAN_AUDIT_OPINIONS: Tuple[str, ...] = ("CLEAN", "UNQUALIFIED", "적정")
NON_CLEAN_AUDIT_OPINIONS: Tuple[str, ...] = (
    "QUALIFIED", "ADVERSE", "DISCLAIMER", "OPINION_DENIED", "비적정", "한정", "부적정", "의견거절",
)

#: 희석 위험 공시로 보는 범주 조각(대문자 부분 일치).
DILUTION_KEYWORDS: Tuple[str, ...] = (
    "CB_BW", "RIGHTS_OFFERING", "CB", "BW", "유상증자", "전환사채", "신주인수권",
)

FINANCIAL_SECTORS: Tuple[str, ...] = ("BANK", "INSURANCE", "SECURITIES", "FINANCE")
HOLDING_SECTORS: Tuple[str, ...] = ("HOLDING",)


# ---------------------------------------------------------------------------
# 입력 · 설정 · 결정
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class QualityInput:
    """한 종목의 질 함정 판정 입력. 모르는 값은 추측하지 않고 ``None`` 으로 둔다."""

    ticker: str
    sector: Optional[str] = None
    is_financial: Optional[bool] = None
    is_holding: Optional[bool] = None

    # X1 거버넌스 — admin_flag/trading_halt/audit_opinion 이 None 이면 입력 결측.
    admin_flag: Optional[bool] = None
    trading_halt: Optional[bool] = None
    audit_opinion: Optional[str] = None
    governance_history_known: bool = True

    # X2 · X3
    total_equity: Optional[float] = None
    debt_ratio: Optional[float] = None           # 비율: 4.0 = 400%

    # X4 — 연도 → 연간 영업이익/이자비용. 이자비용 0 이면 무차입(NO_DEBT).
    interest_coverage_by_year: Optional[Mapping[int, Optional[float]]] = None
    interest_expense_by_year: Optional[Mapping[int, Optional[float]]] = None

    # X5 · 경고 — 연도 → 값
    operating_income_by_year: Optional[Mapping[int, Optional[float]]] = None
    latest_ytd_operating_income: Optional[float] = None
    operating_cash_flow_by_year: Optional[Mapping[int, Optional[float]]] = None

    # 희석 경고 — (범주 또는 제목, 날짜)
    dilution_disclosures: Optional[Sequence[Tuple[str, date]]] = None


@dataclass(frozen=True)
class QualityConfig:
    """각 규칙 켬/끔 토글과 사전 등록 문턱(무극이 명세)."""

    enabled: bool = True
    x1_governance: bool = True
    x2_capital_impair: bool = True
    x3_debt_ratio: bool = True
    x4_int_coverage: bool = True
    x5_chronic_loss: bool = True
    w_debt_elevated: bool = True
    w_ocf_divergence: bool = True
    w_dilution_90d: bool = True

    debt_ratio_max: float = 4.0             # 400%
    debt_ratio_elevated: float = 2.0        # 200%
    int_coverage_min: float = 1.0
    int_coverage_years: int = 2
    chronic_loss_years: int = 3
    ocf_years: int = 3
    dilution_window_days: int = 90
    financial_exempt: bool = True
    holding_exempt: bool = True
    #: 거버넌스 이력이 없을 때: "flag"(GOV_HISTORY_MISSING 표시하고 통과) | "exclude"
    missing_history_policy: str = "flag"


@dataclass(frozen=True)
class QualityDecision:
    ticker: str
    passed: bool
    excluded_by: Tuple[str, ...] = ()
    warnings: Tuple[str, ...] = ()
    flags: Tuple[str, ...] = ()
    details: Tuple[str, ...] = ()

    @property
    def excluded(self) -> bool:
        return not self.passed

    def payload(self) -> dict:
        return {
            "ticker": self.ticker,
            "passed": self.passed,
            "excluded_by": list(self.excluded_by),
            "warnings": list(self.warnings),
            "flags": list(self.flags),
            "details": list(self.details),
        }


@dataclass(frozen=True)
class QualityScreen:
    as_of: Optional[datetime]
    config: QualityConfig
    decisions: Mapping[str, QualityDecision] = field(default_factory=dict)
    order: Tuple[str, ...] = ()

    # -- 결과 -------------------------------------------------------------
    def passed_tickers(self) -> Tuple[str, ...]:
        return tuple(t for t in self.order if self.decisions[t].passed)

    def excluded_tickers(self) -> Tuple[str, ...]:
        return tuple(t for t in self.order if not self.decisions[t].passed)

    def passed(self) -> Tuple[str, ...]:
        return self.passed_tickers()

    def excluded(self) -> Tuple[str, ...]:
        return self.excluded_tickers()

    def decision(self, ticker: str) -> Optional[QualityDecision]:
        return self.decisions.get(ticker)

    def reason_counts(self) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for ticker in self.order:
            for code in self.decisions[ticker].excluded_by:
                counts[code] = counts.get(code, 0) + 1
        return dict(sorted(counts.items()))

    def warning_counts(self) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for ticker in self.order:
            for code in self.decisions[ticker].warnings:
                counts[code] = counts.get(code, 0) + 1
        return dict(sorted(counts.items()))

    def flag_counts(self) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for ticker in self.order:
            for code in self.decisions[ticker].flags:
                counts[code] = counts.get(code, 0) + 1
        return dict(sorted(counts.items()))

    def payload(self) -> dict:
        return {
            "as_of": None if self.as_of is None else self.as_of.isoformat(),
            "enabled": self.config.enabled,
            "universe": len(self.order),
            "passed": len(self.passed_tickers()),
            "excluded": len(self.excluded_tickers()),
            "reason_counts": self.reason_counts(),
            "warning_counts": self.warning_counts(),
            "flag_counts": self.flag_counts(),
            "decisions": [self.decisions[t].payload() for t in self.order],
        }


# ---------------------------------------------------------------------------
# 보조
# ---------------------------------------------------------------------------

def _missing(item: str) -> str:
    return f"{QF_INPUT_MISSING_PREFIX}{item}"


def _is_financial(data: QualityInput) -> bool:
    if data.is_financial is not None:
        return bool(data.is_financial)
    return (data.sector or "").upper() in FINANCIAL_SECTORS


def _is_holding(data: QualityInput) -> bool:
    if data.is_holding is not None:
        return bool(data.is_holding)
    return (data.sector or "").upper() in HOLDING_SECTORS


def _recent_years(series: Optional[Mapping[int, Optional[float]]]) -> List[int]:
    if not series:
        return []
    return sorted(int(y) for y, v in series.items() if v is not None)


def _consecutive(years: Sequence[int]) -> bool:
    return len(years) > 0 and list(years) == list(range(years[0], years[0] + len(years)))


def _opinion_state(text: Optional[str]) -> Optional[str]:
    """'CLEAN' | 'NON_CLEAN' | None(모름)."""

    if text is None:
        return None
    raw = str(text).strip()
    if not raw:
        return None
    upper = raw.upper()
    if upper in CLEAN_AUDIT_OPINIONS or raw in CLEAN_AUDIT_OPINIONS:
        return "CLEAN"
    if upper in NON_CLEAN_AUDIT_OPINIONS or raw in NON_CLEAN_AUDIT_OPINIONS:
        return "NON_CLEAN"
    return None


def _is_dilution(label: str) -> bool:
    upper = str(label or "").upper()
    return any(keyword.upper() in upper for keyword in DILUTION_KEYWORDS)


# ---------------------------------------------------------------------------
# 판정 — 한 종목
# ---------------------------------------------------------------------------

def evaluate_quality(
    ticker: str,
    data: QualityInput,
    *,
    config: Optional[QualityConfig] = None,
    as_of: Optional[datetime] = None,
) -> QualityDecision:
    """한 종목의 질 함정 필터 판정. 점수를 계산하지 않는다 — 탈락·경고만 기록한다."""

    cfg = config or QualityConfig()
    flags: List[str] = []
    warnings: List[str] = []
    excluded: List[str] = []
    details: List[str] = []

    def exclude(code: str, detail: str) -> None:
        if code not in excluded:
            excluded.append(code)
        details.append(detail)

    if not cfg.enabled:
        return QualityDecision(ticker=ticker, passed=True, flags=("QF_DISABLED",))

    financial = _is_financial(data)
    holding = _is_holding(data)

    # ---- X1 거버넌스 ---------------------------------------------------
    if cfg.x1_governance:
        if not data.governance_history_known:
            flags.append(GOV_HISTORY_MISSING)
            details.append(GOV_HISTORY_MISSING)
            if cfg.missing_history_policy == "exclude":
                exclude(QF_X1_GOVERNANCE, "거버넌스 이력 없음(정책 exclude)")
        else:
            bad: List[str] = []
            if data.admin_flag is None:
                flags.append(_missing("ADMIN_FLAG"))
            elif data.admin_flag:
                bad.append("관리종목")
            if data.trading_halt is None:
                flags.append(_missing("TRADING_HALT"))
            elif data.trading_halt:
                bad.append("거래정지")
            opinion = _opinion_state(data.audit_opinion)
            if opinion is None:
                flags.append(_missing("AUDIT_OPINION"))
            elif opinion == "NON_CLEAN":
                bad.append(f"감사의견 {data.audit_opinion}")
            if bad:
                exclude(QF_X1_GOVERNANCE, " · ".join(bad))

    # ---- X2 자본잠식 ---------------------------------------------------
    if cfg.x2_capital_impair:
        if data.total_equity is None:
            flags.append(_missing("TOTAL_EQUITY"))
        elif data.total_equity <= 0:
            exclude(QF_X2_CAPITAL_IMPAIR, f"자본총계 {data.total_equity:,.0f} <= 0")

    # ---- X3 부채비율 ---------------------------------------------------
    debt_exempt = financial and cfg.financial_exempt
    if debt_exempt and (cfg.x3_debt_ratio or cfg.w_debt_elevated):
        flags.append(EXEMPT_FIN)
    if cfg.x3_debt_ratio and not debt_exempt:
        if data.debt_ratio is None:
            flags.append(_missing("DEBT_RATIO"))
        elif data.debt_ratio > cfg.debt_ratio_max:
            exclude(QF_X3_DEBT_RATIO, f"부채비율 {data.debt_ratio:.0%} > {cfg.debt_ratio_max:.0%}")

    # ---- 경고: 부채비율 200~400% --------------------------------------
    if cfg.w_debt_elevated and not debt_exempt and data.debt_ratio is not None:
        if cfg.debt_ratio_elevated < data.debt_ratio <= cfg.debt_ratio_max:
            warnings.append(QF_W_DEBT_ELEVATED)
            details.append(f"부채비율 {data.debt_ratio:.0%} — 200% 초과 경고")

    # ---- X4 이자보상배율 ----------------------------------------------
    if cfg.x4_int_coverage:
        if financial and cfg.financial_exempt:
            pass                                   # 이미 EXEMPT_FIN
        elif holding and cfg.holding_exempt:
            flags.append(EXEMPT_HOLDING)
        else:
            coverage = data.interest_coverage_by_year
            expense_by_year = data.interest_expense_by_year or {}
            years = _recent_years(coverage)
            no_debt = False
            if years:
                latest = years[-1]
                latest_expense = expense_by_year.get(latest)
                if latest_expense is not None and latest_expense == 0:
                    no_debt = True
            if no_debt:
                flags.append(NO_DEBT)
            elif not years:
                flags.append(_missing("INTEREST_COVERAGE"))
            else:
                need = max(1, int(cfg.int_coverage_years))
                window = years[-need:]
                if len(window) < need or not _consecutive(window):
                    flags.append(_missing("INTEREST_COVERAGE"))
                elif all(coverage[y] is not None and coverage[y] < cfg.int_coverage_min
                         for y in window):
                    exclude(
                        QF_X4_INT_COVERAGE,
                        "이자보상배율 " + ", ".join(f"{y}:{coverage[y]:.2f}" for y in window)
                        + f" < {cfg.int_coverage_min:g} {need}년 연속",
                    )

    # ---- X5 3년 연속 영업적자 -----------------------------------------
    if cfg.x5_chronic_loss:
        oi = data.operating_income_by_year
        years = _recent_years(oi)
        need = max(1, int(cfg.chronic_loss_years))
        window = years[-need:]
        if len(window) < need or not _consecutive(window):
            flags.append(_missing("OPERATING_INCOME_HISTORY"))
        elif all(oi[y] < 0 for y in window):
            latest_ytd = data.latest_ytd_operating_income
            if latest_ytd is None:
                flags.append(_missing("LATEST_YTD_OPERATING_INCOME"))
            elif latest_ytd > 0:
                flags.append(TURNAROUND_WATCH)
                details.append(f"3년 연속 영업적자이나 최신 누적 영업이익 {latest_ytd:,.0f} > 0")
            else:
                exclude(
                    QF_X5_CHRONIC_LOSS,
                    "3년 연속 영업적자(" + ", ".join(f"{y}:{oi[y]:,.0f}" for y in window)
                    + f") · 최신 누적 영업이익 {latest_ytd:,.0f} <= 0",
                )

    # ---- 경고: OCF 괴리 -------------------------------------------------
    if cfg.w_ocf_divergence:
        ocf = data.operating_cash_flow_by_year
        oi = data.operating_income_by_year
        need = max(1, int(cfg.ocf_years))
        ocf_years = _recent_years(ocf)
        oi_years = set(_recent_years(oi))
        window = ocf_years[-need:]
        if (len(window) < need or not _consecutive(window)
                or any(y not in oi_years for y in window)):
            flags.append(QF_OCF_NA)
            flags.append(_missing("OPERATING_CASH_FLOW"))
        else:
            ocf_sum = sum(ocf[y] for y in window)
            oi_sum = sum(oi[y] for y in window)
            if ocf_sum < 0 and oi_sum > 0:
                warnings.append(QF_W_OCF_DIVERGENCE)
                details.append(
                    f"{window[0]}~{window[-1]} OCF 합 {ocf_sum:,.0f} < 0 · "
                    f"영업이익 합 {oi_sum:,.0f} > 0"
                )

    # ---- 경고: 90역일 희석 공시 ----------------------------------------
    if cfg.w_dilution_90d:
        if data.dilution_disclosures is None:
            flags.append(_missing("DILUTION_DISCLOSURES"))
        elif as_of is None:
            flags.append(_missing("AS_OF"))
        else:
            day = as_of.astimezone(KST).date() if as_of.tzinfo else as_of.date()
            start = day - timedelta(days=int(cfg.dilution_window_days))
            hits = [
                (label, when) for label, when in data.dilution_disclosures
                if _is_dilution(label) and start <= when <= day
            ]
            if hits:
                warnings.append(QF_W_DILUTION_90D)
                details.append(
                    "최근 90역일 희석 공시: "
                    + ", ".join(f"{label}({when.isoformat()})" for label, when in sorted(hits, key=lambda h: h[1]))
                )

    passed = not excluded
    all_flags = tuple(dict.fromkeys([*warnings, *flags, *excluded]))
    return QualityDecision(
        ticker=ticker,
        passed=passed,
        excluded_by=tuple(excluded),
        warnings=tuple(dict.fromkeys(warnings)),
        flags=all_flags,
        details=tuple(details),
    )


# ---------------------------------------------------------------------------
# 묶음 — 순위 전/후 단계
# ---------------------------------------------------------------------------

def screen_quality(
    inputs: "Sequence[QualityInput] | Mapping[str, QualityInput]",
    *,
    config: Optional[QualityConfig] = None,
    as_of: Optional[datetime] = None,
) -> QualityScreen:
    """입력 묶음 → :class:`QualityScreen`. 입력 순서를 보존한다(결정적)."""

    cfg = config or QualityConfig()
    if isinstance(inputs, Mapping):
        ordered = list(inputs.values())
    else:
        ordered = list(inputs)
    decisions: Dict[str, QualityDecision] = {}
    order: List[str] = []
    for item in ordered:
        ticker = item.ticker
        if ticker in decisions:
            continue
        order.append(ticker)
        decisions[ticker] = evaluate_quality(ticker, item, config=cfg, as_of=as_of)
    return QualityScreen(as_of=as_of, config=cfg, decisions=decisions, order=tuple(order))


def filter_before_rank(
    quant: Mapping[str, object],
    screen: QualityScreen,
) -> Dict[str, object]:
    """순위 계산 **전** 필터 — 탈락 종목을 뺀 ``QuantScore`` 사전(점수는 그대로)."""

    return {ticker: score for ticker, score in quant.items()
            if (screen.decision(ticker) is None or screen.decisions[ticker].passed)}


def annotate_ranking(
    snapshot,
    screen: QualityScreen,
    *,
    drop_excluded: bool = True,
):
    """순위 계산 **후** 필터 — 점수·순서는 그대로, 경고 플래그를 붙이고 탈락 행을 뺄 수 있다.

    ``RankingSnapshot`` 을 돌려준다(점수 값은 바꾸지 않는다). ``drop_excluded`` 를
    거짓으로 두면 탈락 행도 ``QF_EXCLUDED:<이유>`` 플래그와 함께 남는다.
    """

    new_rows = []
    excluded_in_rows = 0
    for row in snapshot.rows:
        decision = screen.decision(row.ticker)
        extra: Tuple[str, ...] = ()
        if decision is not None:
            extra = tuple(f"QF_EXCLUDED:{code}" for code in decision.excluded_by) + tuple(
                decision.warnings
            ) + tuple(f for f in decision.flags if f.startswith(QF_INPUT_MISSING_PREFIX)
                      or f in (TURNAROUND_WATCH,))
        if decision is not None and not decision.passed:
            excluded_in_rows += 1
            if drop_excluded:
                continue
        merged_flags = tuple(dict.fromkeys([*extra, *row.flags]))
        if merged_flags != row.flags:
            new_rows.append(replace(row, flags=merged_flags))
        else:
            new_rows.append(row)
    ranked = tuple(replace(r, rank=i + 1) for i, r in enumerate(new_rows))
    run_flags = tuple(dict.fromkeys([
        *snapshot.flags,
        "QUALITY_FILTER_ON",
        f"QF_EXCLUDED_N:{excluded_in_rows}",
    ]))
    return replace(snapshot, rows=ranked, flags=run_flags)


# ---------------------------------------------------------------------------
# 기존 레코드에서 입력 만들기
# ---------------------------------------------------------------------------

def quality_input_from_records(
    ticker: str,
    *,
    listing=None,
    views_by_year: Optional[Mapping[int, object]] = None,
    disclosures: Sequence[object] = (),
    as_of: Optional[datetime] = None,
    audit_opinion: Optional[str] = None,
    interest_coverage_by_year: Optional[Mapping[int, Optional[float]]] = None,
    interest_expense_by_year: Optional[Mapping[int, Optional[float]]] = None,
    sector: Optional[str] = None,
) -> QualityInput:
    """``ListingRecord``·연도별 ``StatementView``·``DisclosureRecord`` → :class:`QualityInput`.

    모르는 값은 채우지 않는다 — 통합 결측은 ``None`` 으로 두고 필터가
    ``QF_INPUT_MISSING:<항목>`` 으로 드러낸다.
    """

    views = {int(y): v for y, v in (views_by_year or {}).items() if v is not None}
    latest_year = max(views) if views else None
    latest = views.get(latest_year) if latest_year is not None else None

    operating_income_by_year: Optional[Dict[int, Optional[float]]] = None
    cash_flow_by_year: Optional[Dict[int, Optional[float]]] = None
    if views:
        operating_income_by_year = {
            y: v.get("operating_income") for y, v in views.items()
        }
        cash_flow_by_year = {y: v.get("cash_flow_ops") for y, v in views.items()}

    total_equity = latest.get("equity") if latest is not None else None
    debt_ratio = None
    if latest is not None:
        debt_ratio = getattr(latest, "debt_ratio", None)
        if debt_ratio is None:
            equity = latest.get("equity")
            liab = latest.get("total_liabilities")
            if equity is not None and equity > 0 and liab is not None:
                debt_ratio = liab / equity

    governance_known = False
    admin_flag: Optional[bool] = None
    trading_halt: Optional[bool] = None
    if listing is not None:
        admin_flag = bool(listing.admin_flag)
        trading_halt = bool(listing.trading_halt)
        governance_known = bool(getattr(listing, "admin_known", True))
    opinion_state = _opinion_state(audit_opinion)
    if opinion_state is None:
        governance_known = False

    dilution: Optional[List[Tuple[str, date]]] = None
    for item in disclosures:
        when = getattr(item, "published_at", None)
        label = f"{getattr(item, 'category', '')} {getattr(item, 'title', '')}".strip()
        if when is None:
            continue
        if dilution is None:
            dilution = []
        dilution.append((label, when))

    return QualityInput(
        ticker=ticker,
        sector=sector if sector is not None else getattr(listing, "sector", None),
        admin_flag=admin_flag,
        trading_halt=trading_halt,
        audit_opinion=audit_opinion,
        governance_history_known=governance_known,
        total_equity=total_equity,
        debt_ratio=debt_ratio,
        interest_coverage_by_year=interest_coverage_by_year,
        interest_expense_by_year=interest_expense_by_year,
        operating_income_by_year=operating_income_by_year,
        latest_ytd_operating_income=(latest.get("operating_income") if latest is not None else None),
        operating_cash_flow_by_year=cash_flow_by_year,
        dilution_disclosures=dilution,
    )
