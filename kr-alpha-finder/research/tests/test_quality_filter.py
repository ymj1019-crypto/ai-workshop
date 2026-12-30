"""질 함정 필터 — 무극이 사전 등록 코드·문턱, af-v3 배점 무변경 검증.

모든 종목·수치는 합성 더미다(실제 종목·추천 없음).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest

from alpha_finder.quality import (
    EXEMPT_FIN,
    EXEMPT_HOLDING,
    GOV_HISTORY_MISSING,
    NO_DEBT,
    QF_INPUT_MISSING_PREFIX,
    QF_OCF_NA,
    QF_W_DEBT_ELEVATED,
    QF_W_DILUTION_90D,
    QF_W_OCF_DIVERGENCE,
    QF_X1_GOVERNANCE,
    QF_X2_CAPITAL_IMPAIR,
    QF_X3_DEBT_RATIO,
    QF_X4_INT_COVERAGE,
    QF_X5_CHRONIC_LOSS,
    TURNAROUND_WATCH,
    QualityConfig,
    QualityInput,
    annotate_ranking,
    evaluate_quality,
    filter_before_rank,
    screen_quality,
)
from alpha_finder.scoring import (
    AF_V2_BLOCK_WEIGHTS,
    AF_V3_BLOCK_WEIGHTS,
    QuantScore,
    rank,
)
from alpha_finder.schema import KST

AS_OF = datetime(2026, 12, 28, 18, 0, tzinfo=KST)


def good(ticker: str = "100001", **overrides) -> QualityInput:
    base = dict(
        ticker=ticker,
        sector="MANUFACTURING",
        admin_flag=False,
        trading_halt=False,
        audit_opinion="CLEAN",
        governance_history_known=True,
        total_equity=100_000_000_000.0,
        debt_ratio=1.0,
        interest_coverage_by_year={2023: 5.0, 2024: 6.0},
        operating_income_by_year={2022: 10e9, 2023: 12e9, 2024: 15e9},
        latest_ytd_operating_income=8e9,
        operating_cash_flow_by_year={2022: 9e9, 2023: 11e9, 2024: 14e9},
        dilution_disclosures=[],
    )
    base.update(overrides)
    return QualityInput(**base)


def evaluate(data: QualityInput, **config_kwargs):
    return evaluate_quality(data.ticker, data, config=QualityConfig(**config_kwargs), as_of=AS_OF)


# ---------------------------------------------------------------------------
# 배점 무변경
# ---------------------------------------------------------------------------

def test_af_v3_weights_are_untouched_by_the_filter():
    assert dict(AF_V3_BLOCK_WEIGHTS) == {"b1": 35.0, "b2": 29.0, "b3": 18.0, "b5": 12.0, "b6": 6.0}
    assert AF_V2_BLOCK_WEIGHTS["b4"] == 0.0
    assert sum(AF_V3_BLOCK_WEIGHTS.values()) == 100.0


# ---------------------------------------------------------------------------
# 통과 · 토글
# ---------------------------------------------------------------------------

def test_a_clean_name_passes_with_no_warnings():
    decision = evaluate(good())
    assert decision.passed
    assert decision.excluded_by == ()
    assert decision.warnings == ()
    assert decision.flags == ()


def test_the_filter_can_be_switched_off_entirely():
    decision = evaluate(good(debt_ratio=9.0), enabled=False)
    assert decision.passed
    assert decision.flags == ("QF_DISABLED",)


def test_each_rule_has_its_own_toggle():
    bad_debt = good(debt_ratio=5.0)
    assert not evaluate(bad_debt).passed
    assert evaluate(bad_debt, x3_debt_ratio=False).passed


# ---------------------------------------------------------------------------
# 제외 QF_X1 ~ QF_X5
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "overrides",
    [
        {"admin_flag": True},
        {"trading_halt": True},
        {"audit_opinion": "ADVERSE"},
        {"audit_opinion": "DISCLAIMER"},
        {"audit_opinion": "QUALIFIED"},
    ],
)
def test_governance_traps_are_excluded(overrides):
    decision = evaluate(good(**overrides))
    assert not decision.passed
    assert QF_X1_GOVERNANCE in decision.excluded_by
    assert QF_X1_GOVERNANCE in decision.flags


def test_missing_governance_history_is_flagged_not_guessed():
    decision = evaluate(good(governance_history_known=False))
    assert decision.passed                         # 기본 정책 flag — 추측으로 제외하지 않는다
    assert GOV_HISTORY_MISSING in decision.flags
    assert QF_X1_GOVERNANCE not in decision.excluded_by

    excluded_policy = evaluate(
        good(governance_history_known=False), missing_history_policy="exclude"
    )
    assert not excluded_policy.passed
    assert QF_X1_GOVERNANCE in excluded_policy.excluded_by


def test_a_missing_audit_opinion_is_an_input_flag_not_a_clean_pass():
    decision = evaluate(good(audit_opinion=None))
    assert decision.passed
    assert f"{QF_INPUT_MISSING_PREFIX}AUDIT_OPINION" in decision.flags


def test_capital_impairment_is_excluded_at_or_below_zero():
    for equity in (0.0, -1.0):
        decision = evaluate(good(total_equity=equity))
        assert not decision.passed
        assert QF_X2_CAPITAL_IMPAIR in decision.excluded_by


def test_a_missing_equity_is_an_input_flag_not_zero():
    decision = evaluate(good(total_equity=None))
    assert decision.passed
    assert f"{QF_INPUT_MISSING_PREFIX}TOTAL_EQUITY" in decision.flags
    assert QF_X2_CAPITAL_IMPAIR not in decision.excluded_by


def test_debt_ratio_over_four_hundred_percent_is_excluded():
    decision = evaluate(good(debt_ratio=4.01))
    assert not decision.passed and QF_X3_DEBT_RATIO in decision.excluded_by
    at_limit = evaluate(good(debt_ratio=4.0))
    assert at_limit.passed and QF_W_DEBT_ELEVATED in at_limit.warnings   # 400% 는 경고


def test_financials_are_exempt_from_the_debt_ratio_rule():
    decision = evaluate(good(sector="BANK", debt_ratio=9.0))
    assert decision.passed
    assert EXEMPT_FIN in decision.flags
    assert QF_W_DEBT_ELEVATED not in decision.warnings


def test_debt_ratio_between_two_and_four_hundred_is_a_warning():
    decision = evaluate(good(debt_ratio=3.0))
    assert decision.passed
    assert decision.warnings == (QF_W_DEBT_ELEVATED,)
    at_two = evaluate(good(debt_ratio=2.0))
    assert QF_W_DEBT_ELEVATED not in at_two.warnings


def test_interest_coverage_below_one_for_two_years_is_excluded():
    decision = evaluate(good(interest_coverage_by_year={2023: 0.4, 2024: 0.9}))
    assert not decision.passed and QF_X4_INT_COVERAGE in decision.excluded_by
    one_year_only = evaluate(good(interest_coverage_by_year={2023: 5.0, 2024: 0.9}))
    assert one_year_only.passed


def test_interest_coverage_needs_two_consecutive_years():
    decision = evaluate(good(interest_coverage_by_year={2022: 0.5, 2024: 0.5}))
    assert decision.passed
    assert f"{QF_INPUT_MISSING_PREFIX}INTEREST_COVERAGE" in decision.flags


def test_zero_interest_expense_is_no_debt_exempt():
    decision = evaluate(good(
        interest_coverage_by_year={2023: 0.0, 2024: 0.0},     # 값이 있어도
        interest_expense_by_year={2023: 0.0, 2024: 0.0},      # 이자비용 0 → 무차입
    ))
    assert decision.passed
    assert NO_DEBT in decision.flags


def test_holding_companies_are_exempt_from_interest_coverage():
    decision = evaluate(good(sector="HOLDING", interest_coverage_by_year={2023: 0.1, 2024: 0.1}))
    assert decision.passed
    assert EXEMPT_HOLDING in decision.flags


def test_three_year_chronic_loss_needs_a_live_turnaround_signal():
    losses = {2022: -10e9, 2023: -12e9, 2024: -8e9}
    dead = evaluate(good(operating_income_by_year=losses, latest_ytd_operating_income=-1e9))
    assert not dead.passed and QF_X5_CHRONIC_LOSS in dead.excluded_by

    alive = evaluate(good(operating_income_by_year=losses, latest_ytd_operating_income=2e9))
    assert alive.passed
    assert TURNAROUND_WATCH in alive.flags
    assert QF_X5_CHRONIC_LOSS not in alive.excluded_by


def test_chronic_loss_without_latest_ytd_is_flagged_not_excluded():
    losses = {2022: -10e9, 2023: -12e9, 2024: -8e9}
    decision = evaluate(good(operating_income_by_year=losses, latest_ytd_operating_income=None))
    assert decision.passed
    assert f"{QF_INPUT_MISSING_PREFIX}LATEST_YTD_OPERATING_INCOME" in decision.flags


def test_a_broken_year_sequence_is_an_input_flag():
    decision = evaluate(good(operating_income_by_year={2021: -1e9, 2023: -1e9, 2024: -1e9},
                             latest_ytd_operating_income=-1e9))
    assert decision.passed
    assert f"{QF_INPUT_MISSING_PREFIX}OPERATING_INCOME_HISTORY" in decision.flags


# ---------------------------------------------------------------------------
# 경고 QF_W*
# ---------------------------------------------------------------------------

def test_ocf_divergence_warns_only_when_three_year_ocf_is_negative_on_profit():
    decision = evaluate(good(
        operating_cash_flow_by_year={2022: -5e9, 2023: -3e9, 2024: -2e9},
        operating_income_by_year={2022: 4e9, 2023: 5e9, 2024: 6e9},
        latest_ytd_operating_income=3e9,
    ))
    assert decision.passed
    assert QF_W_OCF_DIVERGENCE in decision.warnings


def test_ocf_na_when_the_three_year_window_is_missing():
    decision = evaluate(good(operating_cash_flow_by_year=None))
    assert decision.passed
    assert QF_OCF_NA in decision.flags
    assert f"{QF_INPUT_MISSING_PREFIX}OPERATING_CASH_FLOW" in decision.flags


def test_dilution_within_ninety_calendar_days_warns():
    day = AS_OF.date()
    recent = evaluate(good(dilution_disclosures=[("CB_BW", day - timedelta(days=89))]))
    assert recent.passed and QF_W_DILUTION_90D in recent.warnings
    edge = evaluate(good(dilution_disclosures=[("RIGHTS_OFFERING", day - timedelta(days=90))]))
    assert QF_W_DILUTION_90D in edge.warnings
    old = evaluate(good(dilution_disclosures=[("CB_BW", day - timedelta(days=91))]))
    assert QF_W_DILUTION_90D not in old.warnings
    future = evaluate(good(dilution_disclosures=[("CB_BW", day + timedelta(days=1))]))
    assert QF_W_DILUTION_90D not in future.warnings


def test_an_ordinary_disclosure_is_not_a_dilution_warning():
    decision = evaluate(good(dilution_disclosures=[("ORDER_WIN", AS_OF.date())]))
    assert QF_W_DILUTION_90D not in decision.warnings
    assert decision.warnings == ()


def test_dilution_window_without_as_of_is_an_input_flag():
    decision = evaluate_quality("100001", good(), as_of=None)
    assert f"{QF_INPUT_MISSING_PREFIX}AS_OF" in decision.flags


def test_unknown_inputs_are_flagged_never_filled_with_zero():
    bare = QualityInput(ticker="100009", governance_history_known=True)
    decision = evaluate(bare)
    assert decision.passed
    missing = [f for f in decision.flags if f.startswith(QF_INPUT_MISSING_PREFIX)]
    assert f"{QF_INPUT_MISSING_PREFIX}ADMIN_FLAG" in missing
    assert f"{QF_INPUT_MISSING_PREFIX}TRADING_HALT" in missing
    assert f"{QF_INPUT_MISSING_PREFIX}AUDIT_OPINION" in missing
    assert f"{QF_INPUT_MISSING_PREFIX}DEBT_RATIO" in missing
    assert f"{QF_INPUT_MISSING_PREFIX}TOTAL_EQUITY" in missing


# ---------------------------------------------------------------------------
# 묶음 · 순위 전/후 단계
# ---------------------------------------------------------------------------

def test_screen_quality_records_reasons_and_warning_counts():
    screen = screen_quality(
        [
            good("100001"),
            good("100002", debt_ratio=3.0),
            good("100003", debt_ratio=5.0),
            good("100004", audit_opinion="ADVERSE"),
        ],
        as_of=AS_OF,
    )
    assert screen.passed_tickers() == ("100001", "100002")
    assert screen.excluded_tickers() == ("100003", "100004")
    assert screen.reason_counts() == {QF_X1_GOVERNANCE: 1, QF_X3_DEBT_RATIO: 1}
    assert screen.warning_counts() == {QF_W_DEBT_ELEVATED: 1}
    payload = screen.payload()
    assert payload["universe"] == 4 and payload["passed"] == 2 and payload["excluded"] == 2


def _snapshot():
    names = {"100001": "합성A", "100002": "합성B", "100003": "합성C"}
    quant = {
        "100001": QuantScore("100001", 72.0, 72.0, {"b1": 0.8, "b2": 0.6, "b3": 0.7, "b5": 0.5, "b6": 0.6},
                             rule_version="af-v3"),
        "100002": QuantScore("100002", 68.0, 68.0, {"b1": 0.7, "b2": 0.5, "b3": 0.6, "b5": 0.5, "b6": 0.5},
                             rule_version="af-v3"),
        "100003": QuantScore("100003", 80.0, 80.0, {"b1": 0.9, "b2": 0.8, "b3": 0.8, "b5": 0.7, "b6": 0.7},
                             rule_version="af-v3"),
    }
    return rank(names, quant, as_of=AS_OF, mode="quant_only", rule_version="af-v3")


def test_filter_before_rank_removes_only_the_excluded_scores():
    screen = screen_quality(
        [good("100001"), good("100002", debt_ratio=3.0), good("100003", debt_ratio=5.0)],
        as_of=AS_OF,
    )
    snapshot = _snapshot()
    kept = filter_before_rank({r.ticker: None for r in snapshot.rows}, screen)
    assert set(kept) == {"100001", "100002"}
    # 점수 객체 자체는 바꾸지 않는다
    scores = {r.ticker: r.score_quant for r in snapshot.rows}
    assert scores == {"100001": 72.0, "100002": 68.0, "100003": 80.0}


def test_annotate_ranking_keeps_scores_and_drops_excluded_rows():
    screen = screen_quality(
        [good("100001"), good("100002", debt_ratio=3.0), good("100003", debt_ratio=5.0)],
        as_of=AS_OF,
    )
    snapshot = _snapshot()
    after = annotate_ranking(snapshot, screen, drop_excluded=True)
    assert [r.ticker for r in after.rows] == ["100001", "100002"]
    assert [r.rank for r in after.rows] == [1, 2]
    assert {r.ticker: r.score_quant for r in after.rows} == {"100001": 72.0, "100002": 68.0}
    row2 = after.rows[1]
    assert QF_W_DEBT_ELEVATED in row2.flags
    assert "QUALITY_FILTER_ON" in after.flags
    assert "QF_EXCLUDED_N:1" in after.flags


def test_annotate_ranking_can_keep_excluded_rows_with_the_reason_flag():
    screen = screen_quality(
        [good("100001"), good("100002"), good("100003", debt_ratio=5.0)], as_of=AS_OF
    )
    after = annotate_ranking(_snapshot(), screen, drop_excluded=False)
    assert [r.ticker for r in after.rows] == ["100003", "100001", "100002"]
    row3 = after.rows[0]                       # 점수 80 → 1위, 탈락이지만 행은 남긴다
    assert f"QF_EXCLUDED:{QF_X3_DEBT_RATIO}" in row3.flags
    assert row3.score_quant == 80.0             # 점수 무변경
