"""b2 원값·적용 가능 게이트 — 도입 최소선(12/25 vs 19/25)과 70% 성립 규칙."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from data.b2 import (
    B2_INTERNAL_TOTAL,
    B2_SUBFACTOR_WEIGHTS,
    B2Inputs,
    B2Raw,
    b2_block_score,
    b2_introduction_status,
    b2_subfactor_states,
    compute_b2_raw,
    new_business_value,
    shareholder_return_raw,
)
from data.dart_fin import TTMResult

KST = timezone(timedelta(hours=9))
T = datetime(2025, 6, 30, 12, 0, tzinfo=KST)


def available(*rcepts: str) -> dict:
    return {
        rcept: datetime.strptime(rcept[:8], "%Y%m%d").replace(tzinfo=KST) + timedelta(days=1)
        for rcept in rcepts
    }


def fact(rcept: str, fact_type: str, *, amount=None, shares=None, status="PARSED", ticker="123456"):
    return {
        "rcept_no": rcept, "ticker": ticker, "fact_type": fact_type,
        "amount": "" if amount is None else str(amount),
        "shares": "" if shares is None else str(shares),
        "fact_status": status,
    }


def rev_ttm(value: float = 1000.0) -> TTMResult:
    return TTMResult(ticker="123456", as_of=T, value=value, quarters=())


# -- 도입 게이트 -------------------------------------------------------------

def test_contracts_only_is_below_the_introduction_line():
    readiness = b2_introduction_status(["c_ratio", "c_size"])
    assert readiness.weight == 12 and readiness.ratio == 0.48
    assert readiness.allowed is False
    assert readiness.absent_blocks == ("b2",)
    assert "WEIGHT_RENORM:b2" in readiness.flags
    assert readiness.rule_version == "af-v2"


def test_contracts_plus_shareholder_return_reaches_the_line():
    readiness = b2_introduction_status(["c_ratio", "c_size", "shareholder_return"])
    assert readiness.weight == 19 and readiness.ratio == 0.76
    assert readiness.allowed is True
    assert readiness.absent_blocks == ()
    assert readiness.flags == ("B2_ON",)
    assert readiness.rule_version == "af-v3"


def test_all_four_subfactors_are_fully_available():
    readiness = b2_introduction_status(B2_SUBFACTOR_WEIGHTS)
    assert readiness.weight == B2_INTERNAL_TOTAL == 25
    assert readiness.ratio == 1.0 and readiness.allowed


def test_unknown_subfactor_is_rejected():
    with pytest.raises(ValueError):
        b2_introduction_status(["c_ratio", "c_magic"])


# -- 블록 성립(70%) ----------------------------------------------------------

def _raw(**na) -> B2Raw:
    return B2Raw(ticker="123456", as_of=T, c_ratio=0.1, c_size=0.2,
                 shareholder_return_raw=0.02, new_business=0.3, na=na)


def test_block_score_is_the_weighted_average_when_everything_is_present():
    raw = _raw()
    states = b2_subfactor_states(raw)
    score, flags = b2_block_score(
        {"c_ratio": 0.9, "c_size": 0.5, "shareholder_return": 0.7, "new_business": 0.3}, states,
    )
    expected = (8 * 0.9 + 4 * 0.5 + 7 * 0.7 + 6 * 0.3) / 25
    assert score == pytest.approx(expected)
    assert flags == ()


def test_pending_subfactor_drops_the_share_below_the_gate():
    raw = B2Raw(ticker="123456", as_of=T, c_ratio=None, c_size=None,
                shareholder_return_raw=0.02, new_business=0.3,
                na={"c_ratio": "NA:PENDING", "c_size": "NA:PENDING"})
    states = b2_subfactor_states(raw)
    score, flags = b2_block_score(
        {"c_ratio": None, "c_size": None, "shareholder_return": 0.7, "new_business": 0.3}, states,
    )
    # 적용 가능 25 중 13만 측정 = 52% < 70%
    assert score is None
    assert "SCORE_INCOMPLETE:b2" in flags


def test_nobody_home_counts_as_zero_and_stays_applicable():
    raw = B2Raw(ticker="123456", as_of=T, c_ratio=0.0, c_size=0.0,
                shareholder_return_raw=0.02, new_business=0.3,
                na={"c_ratio": "NA:NO_NOBODY", "c_size": "NA:NO_NOBODY"})
    states = b2_subfactor_states(raw)
    score, flags = b2_block_score(
        {"c_ratio": 0.1, "c_size": 0.1, "shareholder_return": 0.7, "new_business": 0.3}, states,
    )
    assert score is not None and "SCORE_INCOMPLETE:b2" not in flags


def test_not_applicable_subfactors_leave_the_denominator():
    raw = B2Raw(ticker="123456", as_of=T, c_ratio=None, c_size=None,
                shareholder_return_raw=0.02, new_business=0.3,
                na={"c_ratio": "NA:NO_REV", "c_size": "NA:NO_REV"})
    states = b2_subfactor_states(raw)
    score, flags = b2_block_score({"shareholder_return": 0.7, "new_business": 0.3}, states)
    assert score == pytest.approx((7 * 0.7 + 6 * 0.3) / 13)


# -- 원값 --------------------------------------------------------------------

def test_contract_ratio_uses_revenue_and_the_small_filter():
    inputs = B2Inputs(
        ticker="123456", as_of=T,
        facts=[fact("20250110000001", "CONTRACT_NEW", amount=200)],
        available_by_rcept=available("20250110000001"),
        rev_ttm=rev_ttm(1000.0), equity=1000.0, marcap=5000.0,
    )
    raw = compute_b2_raw(inputs)
    assert raw.c_ratio == pytest.approx(0.2)
    assert raw.c_size == pytest.approx(0.2)
    assert "c_ratio" not in raw.na and "c_size" not in raw.na


def test_cancellation_can_make_the_ratio_negative():
    inputs = B2Inputs(
        ticker="123456", as_of=T,
        facts=[
            fact("20250110000001", "CONTRACT_NEW", amount=100),
            fact("20250410000002", "CONTRACT_CANCEL", amount=300),
        ],
        available_by_rcept=available("20250110000001", "20250410000002"),
        rev_ttm=rev_ttm(1000.0), equity=1000.0, marcap=5000.0,
    )
    raw = compute_b2_raw(inputs)
    assert raw.c_ratio == pytest.approx(-0.2)


def test_missing_revenue_makes_the_contract_factors_not_applicable():
    inputs = B2Inputs(
        ticker="123456", as_of=T, facts=[], available_by_rcept={},
        rev_ttm=TTMResult(ticker="123456", as_of=T, value=None, flags=("NO_TTM",)),
        equity=1000.0, marcap=5000.0,
    )
    raw = compute_b2_raw(inputs)
    assert raw.na["c_ratio"] == "NA:NO_REV"
    assert raw.c_ratio is None


def test_financial_holding_has_no_contract_factor_but_keeps_shareholder_return():
    inputs = B2Inputs(
        ticker="123456", as_of=T,
        facts=[fact("20250110000001", "DIVIDEND", amount=10)],
        available_by_rcept=available("20250110000001"),
        rev_ttm=rev_ttm(1000.0), equity=1000.0, marcap=1000.0,
        shares_outstanding=10000, is_financial_or_holding=True,
    )
    raw = compute_b2_raw(inputs)
    assert raw.na["c_ratio"] == "NA:FIN_HOLDING"
    assert raw.shareholder_return_raw is not None
    assert "FIN_HOLDING" in raw.flags


def test_no_contracts_is_zero_not_missing():
    inputs = B2Inputs(
        ticker="123456", as_of=T, facts=[], available_by_rcept={},
        rev_ttm=rev_ttm(1000.0), equity=1000.0, marcap=5000.0, shares_outstanding=10000,
    )
    raw = compute_b2_raw(inputs)
    assert raw.na["c_ratio"] == "NA:NO_NOBODY"
    assert raw.c_ratio == 0.0 and raw.c_size == 0.0


def test_undisclosed_contract_is_pending_not_zero():
    inputs = B2Inputs(
        ticker="123456", as_of=T,
        facts=[fact("20250110000001", "CONTRACT_NEW", amount=None, status="UNDISCLOSED")],
        available_by_rcept=available("20250110000001"),
        rev_ttm=rev_ttm(1000.0), equity=1000.0, marcap=5000.0, shares_outstanding=10000,
    )
    raw = compute_b2_raw(inputs)
    assert raw.na["c_ratio"] == "NA:PENDING"
    assert raw.c_ratio is None


def test_shareholder_return_combines_dividend_buyback_and_burn():
    inputs = B2Inputs(
        ticker="123456", as_of=T,
        facts=[
            fact("20250110000001", "DIVIDEND", amount=100),
            fact("20250310000002", "BUYBACK_RESULT", amount=50, shares=0),
            fact("20250510000003", "SHARE_CANCEL", amount=0, shares=1_000_000),
        ],
        available_by_rcept=available("20250110000001", "20250310000002", "20250510000003"),
        rev_ttm=rev_ttm(1000.0), equity=1000.0, marcap=10_000.0, shares_outstanding=100_000_000,
    )
    raw = compute_b2_raw(inputs)
    assert raw.tshare == pytest.approx((100 + 50) / 10_000)
    assert raw.burn == pytest.approx(1_000_000 / 100_000_000)
    assert raw.shareholder_return_raw == pytest.approx(0.6 * 0.015 + 0.4 * 0.01)


def test_missing_share_count_drops_burn_and_flags_it():
    inputs = B2Inputs(
        ticker="123456", as_of=T,
        facts=[fact("20250110000001", "DIVIDEND", amount=100)],
        available_by_rcept=available("20250110000001"),
        rev_ttm=rev_ttm(1000.0), equity=1000.0, marcap=10_000.0,
    )
    raw = compute_b2_raw(inputs)
    assert raw.burn is None
    assert "BURN_NOT_APPLICABLE" in raw.flags
    assert raw.shareholder_return_raw == pytest.approx(0.01)


def test_no_shareholder_events_is_zero():
    inputs = B2Inputs(
        ticker="123456", as_of=T, facts=[], available_by_rcept={},
        rev_ttm=rev_ttm(1000.0), equity=1000.0, marcap=10_000.0, shares_outstanding=1000,
    )
    raw = compute_b2_raw(inputs)
    assert raw.na["shareholder_return"] == "NA:NO_NOBODY"
    assert raw.shareholder_return_raw == 0.0


# -- 신규사업 ----------------------------------------------------------------

def test_new_business_formula_follows_the_registered_expression():
    assert new_business_value(l0=0, l1=0, l2=0) == 0.0
    assert new_business_value(l0=1, l1=0, l2=0) == pytest.approx(0.3)
    assert new_business_value(l0=1, l1=1, l2=1) == pytest.approx(1.0)
    assert new_business_value(l0=0, l1=1, l2=0) == pytest.approx(1.0)


def test_facility_disclosure_alone_gives_l0():
    inputs = B2Inputs(
        ticker="123456", as_of=T,
        facts=[fact("20250110000001", "FACILITY", amount=500)],
        available_by_rcept=available("20250110000001"),
        rev_ttm=rev_ttm(1000.0), equity=1000.0, marcap=5000.0, shares_outstanding=1000,
        current_segments=None, previous_segments=None,
    )
    raw = compute_b2_raw(inputs)
    assert raw.l0 == 1
    assert raw.new_business == pytest.approx(0.3)
    assert raw.na["new_business"] == "NA:NO_SEGMENT"


def test_a_new_segment_turns_on_l1_and_a_big_one_adds_l2():
    prev = {"반도체": 900.0, "디스플레이": 100.0}
    cur = {"반도체": 800.0, "디스플레이": 100.0, "전장": 100.0}
    inputs = B2Inputs(
        ticker="123456", as_of=T, facts=[], available_by_rcept={},
        rev_ttm=rev_ttm(1000.0), equity=1000.0, marcap=5000.0, shares_outstanding=1000,
        current_segments=cur, previous_segments=prev,
    )
    raw = compute_b2_raw(inputs)
    assert raw.l1 == 1 and raw.l2 == 1      # 신규 100/1000 = 10% ≥ 5%
    assert raw.new_business == pytest.approx(1.0)


def test_shareholder_return_helper_renormalises_a_single_component():
    value, flags = shareholder_return_raw(0.02, None, tshare_available=True, burn_available=False)
    assert value == pytest.approx(0.02)
    assert "SHAREHOLDER_RETURN_SINGLE_COMPONENT" in flags
