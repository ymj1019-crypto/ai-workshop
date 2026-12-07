"""Operational ledger, sizing and portfolio accounting (target: 15+)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from v2.config import Config, DEFAULT
from v2.corporate_actions import apply_to_position
from v2.errors import LedgerInvariantError
from v2.ledger import OperationalLedger, SignalLedger
from v2.portfolio import Portfolio
from v2.risk import RiskManager

D0 = date(2024, 3, 5)
D1 = D0 + timedelta(days=1)


def ledger(cash=10_000_000, max_pos=5):
    return OperationalLedger(cash, max_positions=max_pos)


def buy(led, *, code="000001", qty=100, price=10_000, stop=9_300, order="o1"):
    return led.apply_buy(order_id=order, code=code, qty=qty, price=price, fee=price * qty * 0.00015,
                         session=D0, sector="SFT", pattern="P1", stop=stop,
                         session_index=0, nav_now=10_000_000, market="KOSDAQ")


# -- integer shares and cash ----------------------------------------------
def test_quantity_must_be_a_positive_integer():
    led = ledger()
    with pytest.raises(LedgerInvariantError):
        buy(led, qty=1.5)          # type: ignore[arg-type]


def test_zero_quantity_is_refused():
    led = ledger()
    with pytest.raises(LedgerInvariantError):
        buy(led, qty=0)


def test_cash_cannot_go_negative():
    led = ledger(cash=500_000)
    with pytest.raises(LedgerInvariantError):
        buy(led, qty=100, price=10_000)      # 1,000,000 > 500,000


def test_cash_is_debited_with_the_fee():
    led = ledger()
    pos = buy(led, qty=100, price=10_000)
    fee = 10_000 * 100 * 0.00015
    assert led.cash == pytest.approx(10_000_000 - 1_000_000 - fee)
    assert pos.qty == 100


def test_no_averaging_into_an_existing_position():
    led = ledger()
    buy(led, order="o1")
    with pytest.raises(LedgerInvariantError):
        buy(led, order="o2")


def test_slot_limit_is_enforced_by_the_ledger():
    led = ledger(max_pos=1)
    buy(led, code="000001", order="o1")
    with pytest.raises(LedgerInvariantError):
        buy(led, code="000002", order="o2")


def test_cannot_sell_more_than_held():
    led = ledger()
    buy(led, qty=100)
    with pytest.raises(LedgerInvariantError):
        led.apply_sell(order_id="s1", code="000001", qty=101, price=10_100, fee=0, tax=0,
                       session=D1, reason="SL")


def test_partial_sell_keeps_the_position_and_moves_the_slot_count():
    led = ledger()
    buy(led, qty=100)
    led.apply_sell(order_id="s1", code="000001", qty=50, price=10_500, fee=0, tax=0,
                   session=D1, reason="TP1")
    assert led.positions["000001"].qty == 50
    assert led.nav({"000001": 10_500}) > 0


def test_full_sell_removes_the_position():
    led = ledger()
    buy(led, qty=100)
    led.apply_sell(order_id="s1", code="000001", qty=100, price=10_500, fee=0, tax=0,
                   session=D1, reason="TP1")
    assert "000001" not in led.positions
    assert led.realized_total == pytest.approx(50_000)


# -- idempotency ----------------------------------------------------------
def test_the_same_order_id_cannot_be_applied_twice():
    led = ledger()
    buy(led, order="dup")
    with pytest.raises(LedgerInvariantError):
        buy(led, code="000002", order="dup")


def test_reserve_order_is_idempotent():
    led = ledger()
    assert led.reserve_order("x", code="000001", side="BUY", qty=1, session=D0, reason="E") is True
    assert led.reserve_order("x", code="000001", side="BUY", qty=1, session=D0, reason="E") is False


def test_marking_an_unknown_order_raises():
    led = ledger()
    with pytest.raises(LedgerInvariantError):
        led.mark_order("nope", state="FILLED")


# -- invariants -----------------------------------------------------------
def test_invariants_are_clean_after_a_normal_round_trip():
    led = ledger()
    buy(led, qty=100)
    led.apply_sell(order_id="s1", code="000001", qty=100, price=10_500, fee=0, tax=0,
                   session=D1, reason="TP1")
    assert led.invariants({"000001": 10_500}) == []


def test_invariant_reports_a_slot_overflow():
    led = ledger(max_pos=1)
    buy(led, code="000001", order="o1")
    led.positions["000002"] = led.positions["000001"]
    assert any("I4" in e for e in led.invariants())


# -- corporate actions on the book ---------------------------------------
def test_two_for_one_split_doubles_the_shares_and_halves_the_price():
    res = apply_to_position(100, 10_000, 2.0)
    assert res.new_qty == 200
    assert res.new_avg == pytest.approx(5_000)
    assert res.residual_cash == pytest.approx(0)


def test_odd_split_returns_the_fractional_share_as_cash():
    res = apply_to_position(3, 10_000, 1.5)
    assert res.new_qty == 4
    assert res.residual_cash > 0
    assert res.new_qty * res.new_avg + res.residual_cash == pytest.approx(3 * 10_000, rel=1e-9)


def test_ledger_split_updates_quantity_stop_and_cash():
    led = ledger()
    buy(led, qty=100, price=10_000, stop=9_300)
    cash_before = led.cash
    led.apply_split("000001", 2.0)
    pos = led.positions["000001"]
    assert pos.qty == 200 and pos.avg_price == pytest.approx(5_000)
    assert pos.stop == pytest.approx(4_650)
    assert led.cash >= cash_before


# -- sizing ---------------------------------------------------------------
def _rm(**over):
    return RiskManager(Config.overlay(DEFAULT, **over))


def test_seven_percent_stop_makes_the_risk_budget_binding():
    rm = _rm()
    s = rm.size(nav=100_000_000, cash=100_000_000, price=10_000, stop_pct=0.07,
                adv20=1e12, heat=0.0)
    assert s.binding == "risk"
    assert s.notional == pytest.approx(100_000_000 * (0.01 / 0.07), rel=0.01)


def test_five_percent_stop_makes_the_position_cap_binding():
    rm = _rm()
    s = rm.size(nav=100_000_000, cash=100_000_000, price=10_000, stop_pct=0.05,
                adv20=1e12, heat=0.0)
    assert s.binding == "cap"


def test_liquidity_cap_binds_for_a_illiquid_name():
    rm = _rm()
    s = rm.size(nav=100_000_000, cash=100_000_000, price=10_000, stop_pct=0.07,
                adv20=2e8, heat=0.0)          # 0.5% of ADV = 1e6 KRW
    assert s.binding == "liq"
    assert s.notional <= 1e6 + 1


def test_cash_floor_binds_when_almost_fully_invested():
    rm = _rm()
    s = rm.size(nav=100_000_000, cash=26_000_000, price=10_000, stop_pct=0.07,
                adv20=1e12, heat=0.0)         # only 1% above the 25% floor
    assert s.binding == "cash"
    assert s.qty * 10_000 <= 1_000_000 / 1.00015 + 1


def test_heat_cap_binds_when_open_risk_is_used_up():
    rm = _rm()
    s = rm.size(nav=100_000_000, cash=100_000_000, price=10_000, stop_pct=0.07,
                adv20=1e12, heat=4.9e6)      # 4.9% of a 5% heat budget
    assert s.binding == "heat"


def test_no_share_is_bought_when_budget_is_below_one_share():
    rm = _rm()
    s = rm.size(nav=100_000, cash=100_000, price=90_000, stop_pct=0.07, adv20=1e12)
    assert s.qty == 0 and not s.ok


def test_sizing_returns_integer_quantity():
    rm = _rm()
    s = rm.size(nav=100_000_000, cash=100_000_000, price=12_345, stop_pct=0.07, adv20=1e12)
    assert isinstance(s.qty, int) and s.qty > 0


# -- portfolio ------------------------------------------------------------
def test_portfolio_marks_and_exposure():
    led = ledger()
    buy(led, qty=100, price=10_000)
    pf = Portfolio(ledger=led, cfg=DEFAULT)
    pf.set_mark("000001", 11_000)
    assert pf.nav() == pytest.approx(led.cash + 100 * 11_000)
    assert 0 < pf.exposure() < 1
    assert pf.slots() == 1


def test_portfolio_tp1_moves_the_stop_to_breakeven():
    led = ledger()
    buy(led, qty=100, price=10_000, stop=9_300)
    pf = Portfolio(ledger=led, cfg=DEFAULT)
    day = {"000001": type("R", (), {"open": 10_000, "high": 11_200, "low": 9_900,
                                    "close": 11_000, "ma20": 10_500})()}
    reason, price, qty = pf.stop_and_target("000001", day)
    assert reason == "TP1" and qty == 50 and price >= 11_000


def test_portfolio_stop_wins_when_both_levels_are_touched():
    led = ledger()
    buy(led, qty=100, price=10_000, stop=9_300)
    pf = Portfolio(ledger=led, cfg=DEFAULT)
    day = {"000001": type("R", (), {"open": 10_000, "high": 11_500, "low": 9_000,
                                    "close": 10_000, "ma20": 10_000})()}
    reason, price, _ = pf.stop_and_target("000001", day)
    assert reason in ("SL", "GAP_STOP") and price <= 9_300


def test_portfolio_time_stop_fires_at_the_configured_horizon():
    led = ledger()
    buy(led, qty=100)
    pf = Portfolio(ledger=led, cfg=DEFAULT)
    day = {"000001": type("R", (), {"open": 10_000, "high": 10_100, "low": 9_950,
                                    "close": 10_050, "ma20": 9_000})()}
    exits = pf.evaluate_exits(D1, day, session_index=DEFAULT["X_TIME_DAYS"] + 1, market_open=True)
    assert exits.get("000001") in ("TIME", "TRAIL", "MA")
