"""data(수집·원값) ↔ research(백분위·점수) 통합 — b2가 실제로 순위에 붙는가.

이 테스트는 두 패키지가 **같은 계약**(NA 3상태·70% 규칙·af-v3 배점)을 쓰는지 확인한다.
네트워크는 쓰지 않는다.
"""

from __future__ import annotations

import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RESEARCH_DIR = PROJECT_ROOT / "research"
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

from alpha_finder.scoring import (  # noqa: E402
    RULE_VERSION_AF_V3,
    active_block_weights_v3,
    b2_percentile_inputs,
    rank,
    score_af_v3,
)
from alpha_finder.sector import neu_percentiles  # noqa: E402
from data.b2 import B2Inputs, compute_b2_raw  # noqa: E402
from data.dart_fin import TTMResult  # noqa: E402

KST = timezone(timedelta(hours=9))
T = datetime(2025, 6, 30, 12, 0, tzinfo=KST)

TICKERS = [f"{i:06d}" for i in range(1, 13)]
SECTORS = {ticker: ("SEMI" if index % 2 == 0 else "FOOD") for index, ticker in enumerate(TICKERS)}


def fact(rcept: str, ticker: str, fact_type: str, *, amount=None, shares=None):
    return {
        "rcept_no": rcept, "ticker": ticker, "fact_type": fact_type,
        "amount": "" if amount is None else str(amount),
        "shares": "" if shares is None else str(shares),
        "fact_status": "PARSED",
    }


def build_inputs(ticker: str, index: int, *, extra_facts=()) -> B2Inputs:
    facts = [
        fact("20250110000001", ticker, "CONTRACT_NEW", amount=100 + index * 10),
        fact("20250210000002", ticker, "DIVIDEND", amount=20 + index),
        fact("20250310000003", ticker, "SHARE_CANCEL", amount=0, shares=1000 + index),
        *extra_facts,
    ]
    available = {
        f["rcept_no"]: datetime.strptime(f["rcept_no"][:8], "%Y%m%d").replace(tzinfo=KST)
        + timedelta(days=1)
        for f in facts
    }
    return B2Inputs(
        ticker=ticker, as_of=T, facts=facts, available_by_rcept=available,
        rev_ttm=TTMResult(ticker=ticker, as_of=T, value=1000.0 + index * 50, quarters=()),
        equity=10_000.0, marcap=100_000.0, shares_outstanding=1_000_000,
        current_segments={"기존": 900.0, "신규": 100.0 + index},
        previous_segments={"기존": 1000.0},
    )


def build_scores(*, extra_by_ticker=None):
    raws = {}
    for index, ticker in enumerate(TICKERS):
        extra = (extra_by_ticker or {}).get(ticker, ())
        raws[ticker] = compute_b2_raw(build_inputs(ticker, index, extra_facts=extra))

    def percentiles_for(attr: str):
        values = {ticker: getattr(raw, attr) for ticker, raw in raws.items()}
        return neu_percentiles(values, SECTORS)

    per_attr = {attr: percentiles_for(attr) for attr in ("c_ratio", "c_size", "tshare", "burn", "new_business")}
    percentiles = {}
    for ticker in TICKERS:
        neu_tshare = per_attr["tshare"][ticker]
        neu_burn = per_attr["burn"][ticker]
        shareholder = None
        if neu_tshare is not None and neu_burn is not None:
            shareholder = 0.6 * neu_tshare + 0.4 * neu_burn
        percentiles[ticker] = {
            "c_ratio": per_attr["c_ratio"][ticker],
            "c_size": per_attr["c_size"][ticker],
            "shareholder_return": shareholder,
            "new_business": per_attr["new_business"][ticker],
        }
    inputs, flags, applicable = b2_percentile_inputs(raws, percentiles)
    for index, ticker in enumerate(TICKERS):
        base = (index + 1) / len(TICKERS)
        inputs[ticker].update({
            "b1": {"rev_yoy": base, "g_accel": 1 - base, "opm_d": base, "op_yoy": 1 - base},
            "b3": {"ev_ebitda_inv": base, "per_inv": 1 - base, "pbr_inv": base, "peg_inv": 1 - base},
            "b5": {"sector_lead_accel": base, "sector_mom120": 1 - base},
            "b6": {"vol20_inv": base, "ma20_gap_inv": 1 - base, "trend60": base,
                   "turnover_spike_avoid": 1 - base},
        })
    scores = score_af_v3(TICKERS, inputs, flags=flags, b2_applicable_weight=applicable)
    return raws, scores


def test_every_ticker_gets_a_score_with_b2_attached():
    _raws, scores = build_scores()
    assert all(score.score_quant is not None for score in scores.values())
    assert all(score.rule_version == RULE_VERSION_AF_V3 for score in scores.values())
    assert all("b2" in score.blocks and score.blocks["b2"] is not None for score in scores.values())


def test_the_ranking_is_deterministic_and_uses_the_v3_ledger():
    _raws, scores = build_scores()
    weights, _flags = active_block_weights_v3()
    names = {ticker: f"가상{ticker}" for ticker in TICKERS}
    snapshot = rank(names, scores, as_of=T, rule_version=RULE_VERSION_AF_V3, block_weights=weights)
    assert len(snapshot.rows) == 12
    assert snapshot.rule_version == "af-v3"
    again = rank(names, scores, as_of=T, rule_version=RULE_VERSION_AF_V3, block_weights=weights)
    assert snapshot.sha256() == again.sha256()


def test_a_future_filing_does_not_change_todays_b2():
    _raws, _before = build_scores()
    future = fact("20250710000009", TICKERS[0], "CONTRACT_NEW", amount=9_999)
    raw_before = compute_b2_raw(build_inputs(TICKERS[0], 0))
    raw_after = compute_b2_raw(build_inputs(TICKERS[0], 0, extra_facts=(future,)))
    # available_at(2025-07-11) > T 이므로 원값이 달라지면 안 된다.
    assert raw_after.c_ratio == raw_before.c_ratio
    assert raw_after.c_size == raw_before.c_size


def test_a_missing_revenue_ticker_loses_only_the_contract_subfactors():
    inputs = build_inputs(TICKERS[0], 0)
    without_rev = B2Inputs(
        ticker=inputs.ticker, as_of=inputs.as_of, facts=inputs.facts,
        available_by_rcept=inputs.available_by_rcept,
        rev_ttm=TTMResult(ticker=inputs.ticker, as_of=T, value=None),
        equity=inputs.equity, marcap=inputs.marcap, shares_outstanding=inputs.shares_outstanding,
        current_segments=inputs.current_segments, previous_segments=inputs.previous_segments,
    )
    raw = compute_b2_raw(without_rev)
    assert raw.na["c_ratio"] == "NA:NO_REV"
    assert raw.shareholder_return_raw is not None and raw.new_business is not None
