"""Execution engine and cost model (target: 20+).

The 13 scenarios are exercised by name so a missing one is a test failure.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from v2.config import Config, DEFAULT
from v2.costs import CostModel, TAX_BY_YEAR, price_limit, round_to_tick, tax_rate, tick_size
from v2.data_loader import KST
from v2.errors import DataUnavailable, ProvenanceError
from v2.execution import (SCENARIOS, Bar, BookSnapshot, ExecutionEngine, FillMode, Intrabar,
                          OrderRequest, Provenance, Scenario, validate_mode)
from v2.synthetic import synthetic_book

DAY = date(2024, 3, 5)
TS = datetime(2024, 3, 5, 9, 0, tzinfo=KST)


def bar(o, h=None, l=None, c=None, *, volume=10_000, valid=True):
    return Bar(code="000001", session=DAY, open=o, high=h or o * 1.01, low=l or o * 0.99,
               close=c or o, volume=volume, amount=o * volume, valid=valid)


def req(qty=100, *, adv20=1e9, side="BUY", ref=10_000.0, reason="ENTRY"):
    return OrderRequest(order_id=f"o-{side}-{qty}", code="000001", side=side, qty=qty,
                        session=DAY, ref_close=ref, decision_ts=TS, adv20=adv20,
                        market="KOSDAQ", reason=reason)


def engine(mode="next_open", **over):
    cfg = Config.overlay(DEFAULT, B_FILL_MODE=mode, **over)
    return cfg, ExecutionEngine(cfg, CostModel(cfg), mode=mode)


def test_thirteen_scenarios_are_declared():
    assert len(SCENARIOS) == 13
    assert set(SCENARIOS) == {s.value for s in Scenario}


@pytest.mark.parametrize("name", [m.value for m in FillMode])
def test_every_fill_mode_parses(name):
    assert validate_mode(name).value == name


def test_unknown_fill_mode_raises():
    with pytest.raises(ValueError):
        validate_mode("carrier_pigeon")


# -- scenario 1..5: daily bar paths --------------------------------------
def test_normal_entry_fills_at_the_open_plus_costs():
    cfg, eng = engine()
    res = eng.entry(req(), bar(10_000))
    assert res.status == "FILLED" and res.qty == 100
    assert res.price > 10_000                      # slippage applied
    assert res.scenario == Scenario.NORMAL.value


def test_gap_up_beyond_the_cap_cancels_the_entry():
    cfg, eng = engine()
    res = eng.entry(req(), bar(10_400))            # +4% vs +3% cap
    assert res.status == "UNFILLED" and res.reject_code == "F_GAP_UP"
    assert res.scenario == Scenario.GAP_UP.value


def test_gap_down_beyond_the_floor_cancels_the_entry():
    cfg, eng = engine()
    res = eng.entry(req(), bar(9_600))             # -4%
    assert res.reject_code == "F_GAP_DOWN"


def test_limit_up_locked_open_cannot_be_bought():
    cfg, eng = engine()
    up = price_limit(10_000)
    res = eng.entry(req(), bar(up))
    assert res.reject_code == "F_LOCKED_UP"
    assert res.scenario == Scenario.LOCKED_UP.value


def test_limit_down_locked_open_cannot_be_sold():
    cfg, eng = engine()
    out = eng.exit(req(side="SELL", ref=10_000), bar(price_limit(10_000, "down")), at="open")
    assert out.reject_code == "F_LOCKED_DOWN"


def test_halt_day_blocks_the_fill():
    cfg, eng = engine()
    res = eng.entry(req(), bar(10_000, volume=0))
    assert res.reject_code == "F_HALT" and res.scenario == Scenario.HALT.value


def test_missing_bar_blocks_the_fill():
    cfg, eng = engine()
    res = eng.entry(req(), None)
    assert res.reject_code == "F_NO_BAR" and res.scenario == Scenario.NO_BAR.value


# -- scenario 6/7: participation and depth --------------------------------
def test_participation_stress_binds_on_the_actual_order_size():
    cfg, eng = engine(B_PARTIAL_STRESS=True, E_PARTICIPATION=0.5)
    # order notional = 100 * 10,000 = 1,000,000 = 0.1% of ADV -> well inside 50%
    res = eng.entry(req(qty=100, adv20=1e9), bar(10_000))
    assert res.status == "FILLED" and res.qty == 100


def test_participation_stress_truncates_a_large_order():
    cfg, eng = engine(B_PARTIAL_STRESS=True, E_PARTICIPATION=0.5)
    # order = 60,000 * 10,000 = 6e8 = 60% of ADV -> cap at 50% -> 83%
    res = eng.entry(req(qty=60_000, adv20=1e9), bar(10_000))
    assert res.status == "PARTIAL"
    assert res.scenario == Scenario.PARTIAL_ADV.value
    assert res.qty == pytest.approx(50_000, rel=0.01)


def test_without_stress_a_large_order_is_not_truncated():
    cfg, eng = engine(B_PARTIAL_STRESS=False)
    res = eng.entry(req(qty=60_000, adv20=1e9), bar(10_000))
    assert res.status == "FILLED" and res.qty == 60_000


def test_depth_cap_truncates_partial_in_book_mode():
    cfg, eng = engine(mode="book_shadow", E_ALLOW_SYNTHETIC_BOOK=True)
    eng.books = {"000001": [synthetic_book(10_000, qty=(10, 10, 10), ts=TS)]}
    res = eng.entry(req(qty=100), None)
    assert res.status == "PARTIAL" and res.qty == 10
    assert res.scenario == Scenario.PARTIAL_DEPTH.value


def test_depth_absence_rejects_the_order():
    cfg, eng = engine(mode="book_shadow", E_ALLOW_SYNTHETIC_BOOK=True)
    eng.books = {"000001": [synthetic_book(10_000, qty=(0, 0, 0), ts=TS)]}
    res = eng.entry(req(qty=100), None)
    assert res.reject_code == "F_DEPTH"


# -- scenario 8..11: book quality ----------------------------------------
def test_wide_spread_is_rejected():
    cfg, eng = engine(mode="book_shadow", E_ALLOW_SYNTHETIC_BOOK=True)
    eng.books = {"000001": [synthetic_book(10_000, spread_ticks=8, ts=TS)]}
    res = eng.entry(req(qty=10), None)
    assert res.reject_code == "F_SPREAD" and res.scenario == Scenario.SPREAD_WIDE.value


def test_stale_book_is_a_data_error():
    cfg, eng = engine(mode="book_shadow")
    old = synthetic_book(10_000, ts=TS - timedelta(minutes=30))
    eng.books = {"000001": [old]}
    with pytest.raises(DataUnavailable):
        eng.entry(req(qty=10), None)


def test_synthetic_book_is_refused_by_default():
    cfg, eng = engine(mode="book_shadow")
    eng.books = {"000001": [synthetic_book(10_000, ts=TS)]}          # tagged SYNTHETIC
    with pytest.raises(ProvenanceError):
        eng.entry(req(qty=10), None)


def test_synthetic_book_allowed_is_tagged_in_the_result():
    cfg, eng = engine(mode="book_shadow", E_ALLOW_SYNTHETIC_BOOK=True)
    eng.books = {"000001": [synthetic_book(10_000, ts=TS)]}
    res = eng.entry(req(qty=10), None)
    assert res.status == "FILLED"
    assert res.provenance == Provenance.SYNTHETIC.value


def test_measured_book_is_not_flagged_synthetic():
    cfg, eng = engine(mode="book_shadow", E_ALLOW_SYNTHETIC_BOOK=False)
    snap = synthetic_book(10_000, ts=TS)
    measured = BookSnapshot(ts=snap.ts, bid1=snap.bid1, ask1=snap.ask1,
                            bid_qty=snap.bid_qty, ask_qty=snap.ask_qty,
                            provenance=Provenance.MEASURED)
    eng.books = {"000001": [measured]}
    res = eng.entry(req(qty=10), None)
    assert res.status == "FILLED" and res.provenance == Provenance.MEASURED.value


def test_missing_book_for_intraday_mode_is_a_data_error():
    cfg, eng = engine(mode="min_1")
    with pytest.raises(DataUnavailable):
        eng.entry(req(), bar(10_000))


# -- scenario 12/13: delisting and same-bar stop/target -------------------
def test_stop_and_target_in_one_bar_resolves_to_the_stop():
    cfg, eng = engine()
    b = bar(10_000, h=11_500, l=9_000, c=10_500)
    kind, price = eng.stop_and_target(b, stop=9_300, target=11_000)
    assert kind == Scenario.STOP_AND_TARGET.value
    assert price <= 9_300


def test_stop_only_hit_fills_at_the_stop():
    cfg, eng = engine()
    b = bar(10_000, h=10_200, l=9_200, c=9_400)
    kind, price = eng.stop_and_target(b, stop=9_300, target=11_000)
    assert kind == "SL" and price == pytest.approx(9_300)


def test_target_only_hit_fills_at_the_target():
    cfg, eng = engine()
    b = bar(10_000, h=11_200, l=9_900, c=11_000)
    kind, price = eng.stop_and_target(b, stop=9_300, target=11_000)
    assert kind == "TP" and price == pytest.approx(11_000)


def test_gap_through_the_stop_fills_at_the_open():
    cfg, eng = engine()
    b = bar(9_000, h=9_100, l=8_900)
    res = eng.exit(req(side="SELL"), b, stop_price=9_300, at="open")
    assert res.status == "FILLED" and res.price < 9_300


# -- intraday modes -------------------------------------------------------
def test_intraday_entry_waits_for_the_entry_window():
    cfg, eng = engine(mode="min_5")
    bars = [Intrabar(datetime(2024, 3, 5, 9, 0, tzinfo=KST), 10_000, 10_050, 9_950, 10_020, 100,
                     Provenance.MEASURED),
            Intrabar(datetime(2024, 3, 5, 9, 15, tzinfo=KST), 10_030, 10_080, 10_000, 10_060, 120,
                     Provenance.MEASURED)]
    eng.intraday = {"000001": bars}
    res = eng.entry(req(qty=10), None)
    assert res.status == "FILLED"
    assert res.price >= 10_030          # the 09:15 bar, not the 09:00 one


def test_intraday_entry_refuses_when_no_bar_is_in_the_window():
    cfg, eng = engine(mode="min_1")
    late = Intrabar(datetime(2024, 3, 5, 15, 0, tzinfo=KST), 10_000, 10_100, 9_900, 10_050, 10,
                    Provenance.MEASURED)
    eng.intraday = {"000001": [late]}
    res = eng.entry(req(qty=10), None)
    assert res.reject_code == "F_TIME"


def test_intraday_exit_uses_the_first_bar_under_the_stop():
    cfg, eng = engine(mode="min_5")
    bars = [Intrabar(datetime(2024, 3, 5, 9, 0, tzinfo=KST), 10_000, 10_050, 9_900, 9_950, 100,
                     Provenance.MEASURED),
            Intrabar(datetime(2024, 3, 5, 9, 5, tzinfo=KST), 9_500, 9_520, 9_200, 9_300, 100,
                     Provenance.MEASURED)]
    eng.intraday = {"000001": bars}
    res = eng.exit(req(side="SELL"), None, stop_price=9_300)
    assert res.status == "FILLED" and res.price <= 9_500


# -- costs ----------------------------------------------------------------
@pytest.mark.parametrize("year,kospi,kosdaq", [(2021, 0.0023, 0.0023), (2024, 0.0018, 0.0018),
                                               (2025, 0.0015, 0.0015), (2026, 0.0020, 0.0020)])
def test_tax_table_by_year_and_market(year, kospi, kosdaq):
    assert tax_rate("KOSPI", date(year, 6, 1)) == pytest.approx(kospi)
    assert tax_rate("KOSDAQ", date(year, 6, 1)) == pytest.approx(kosdaq)
    assert tax_rate("STK", date(year, 6, 1)) == pytest.approx(kospi)


def test_2026_tax_change_applies_from_the_settlement_date():
    assert tax_rate("KOSDAQ", date(2025, 12, 26)) == pytest.approx(0.0015)
    assert tax_rate("KOSDAQ", date(2025, 12, 29)) == pytest.approx(0.0020)


def test_spec_tax_mode_is_the_design_comparison():
    assert tax_rate("KOSPI", date(2024, 1, 2), mode="spec") == 0.0
    assert tax_rate("KOSDAQ", date(2024, 1, 2), mode="spec") == pytest.approx(0.0015)


@pytest.mark.parametrize("price,tick", [(1_500, 1), (3_000, 5), (15_000, 10), (30_000, 50),
                                        (150_000, 100), (300_000, 500), (600_000, 1_000)])
def test_tick_table(price, tick):
    assert tick_size(price) == tick


def test_round_to_tick_respects_the_side():
    assert round_to_tick(10_234, "down") == 10_230
    assert round_to_tick(10_234, "up") == 10_240


def test_price_limit_is_thirty_percent_on_the_tick_grid():
    up = price_limit(10_000)
    assert up == pytest.approx(13_000)
    assert up % tick_size(up) == 0
    assert price_limit(10_000, "down") == pytest.approx(7_000)


def test_fee_and_slippage_are_linear():
    cfg, eng = engine()
    c = CostModel(cfg)
    cost = c.buy(10_000, 100)
    assert cost.fee == pytest.approx(cost.notional * cfg["B_FEE"])
    assert cost.slippage == pytest.approx(cost.notional * cfg["B_SLIP"])


def test_impact_grows_with_participation_and_is_capped():
    cfg, eng = engine()
    c = CostModel(cfg)
    small = c.impact(1e6, 1e9)
    big = c.impact(5e8, 1e9)
    assert big > small > 0
    assert c.impact(1e12, 1e9) <= 1e12 * c.impact_cap + 1


def test_sell_cost_includes_tax_buy_does_not():
    cfg, eng = engine()
    c = CostModel(cfg)
    assert c.buy(10_000, 100).tax == 0.0
    assert c.sell(10_000, 100, "KOSDAQ", date(2024, 3, 5)).tax > 0


def test_round_trip_pct_matches_its_components():
    cfg, eng = engine()
    c = CostModel(cfg)
    rt = c.round_trip_pct("KOSDAQ", date(2024, 3, 5))
    expected = 2 * cfg["B_FEE"] + 2 * cfg["B_SLIP"] + TAX_BY_YEAR[2024][1]
    assert rt == pytest.approx(expected)


def test_cost_model_is_deterministic():
    cfg, eng = engine()
    c = CostModel(cfg)
    assert c.sell(9_900, 137, "KOSDAQ", date(2025, 4, 1)).total == \
           c.sell(9_900, 137, "KOSDAQ", date(2025, 4, 1)).total
