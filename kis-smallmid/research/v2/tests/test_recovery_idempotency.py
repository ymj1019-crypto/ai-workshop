"""Recovery, restart and idempotency (target: 10+).

The question these tests answer: if the process dies mid-day, does the next run
double-count anything, lose the drawdown high-water mark, or reset a kill switch?
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from v2.config import Config, DEFAULT
from v2.engine import BacktestEngine
from v2.errors import LedgerInvariantError
from v2.ledger import OperationalLedger, SignalLedger, SignalRecord
from v2.portfolio import Portfolio
from v2.risk import KillSwitch
from v2.strategy_base import build as build_strategy
from v2.validation import result_digest

D0 = date(2024, 3, 5)
D1 = D0 + timedelta(days=1)


def _buy(led, *, order="o1", code="000001", qty=100, price=10_000):
    return led.apply_buy(order_id=order, code=code, qty=qty, price=price, fee=15,
                         session=D0, sector="SFT", pattern="P1", stop=9_300,
                         session_index=0, nav_now=10_000_000)


def test_ledger_state_round_trip_preserves_everything():
    led = OperationalLedger(10_000_000)
    _buy(led)
    led.record_nav(D0, 10_050_000, exposure=0.1)
    led.set_kill("KS_DAILY", since=D0, until=D0, reason="test")
    state = led.to_state()
    restored = OperationalLedger.from_state(state)
    assert restored.cash == pytest.approx(led.cash)
    assert restored.positions["000001"].qty == 100
    assert restored.peak_nav == led.peak_nav
    assert restored.nav_history == led.nav_history
    assert restored.active_kills(D0) == led.active_kills(D0)


def test_restored_ledger_refuses_to_replay_an_applied_order():
    led = OperationalLedger(10_000_000)
    _buy(led, order="once")
    restored = OperationalLedger.from_state(led.to_state())
    with pytest.raises(LedgerInvariantError):
        _buy(restored, order="once", code="000002")


def test_restored_ledger_keeps_the_drawdown_high_water_mark():
    led = OperationalLedger(10_000_000)
    led.record_nav(D0, 12_000_000)
    led.record_nav(D1, 10_800_000)
    restored = OperationalLedger.from_state(led.to_state())
    assert restored.peak_nav == 12_000_000
    assert restored.nav({"x": 1}) == pytest.approx(10_000_000)


def test_version_mismatch_is_refused():
    led = OperationalLedger(1_000_000)
    state = led.to_state()
    state["version"] = 999
    with pytest.raises(LedgerInvariantError):
        OperationalLedger.from_state(state)


def test_signal_ledger_is_idempotent_by_signal_id():
    sl = SignalLedger()
    rec = SignalRecord(signal_id="20240305_000001_P1", session=D0, code="000001",
                       pattern="P1", sector="SFT", ref_close=10_000, adv20=1e9)
    sl.record(rec)
    sl.record(rec)
    assert len(sl) == 1


def test_signal_ledger_reject_counts_are_stable():
    sl = SignalLedger()
    for i in range(3):
        sl.reject(signal_id=f"s{i}", session=D0, code="000001", pattern="P1",
                  stage="EXEC", code_reason="F_GAP_UP")
    assert sl.reject_counts() == {"F_GAP_UP": 3}


def test_signal_ledger_has_no_money_side():
    sl = SignalLedger()
    for attr in ("cash", "positions", "orders", "apply_buy", "apply_sell", "nav"):
        assert not hasattr(sl, attr)


def test_operational_ledger_has_no_signal_side():
    led = OperationalLedger(1_000_000)
    for attr in ("mark_path", "reject", "signal_rows", "mfe_pct"):
        assert not hasattr(led, attr)


def test_ledger_modules_do_not_import_each_other():
    import pathlib
    base = pathlib.Path(__file__).resolve().parents[1] / "ledger"
    op = (base / "operational.py").read_text(encoding="utf-8")
    sig = (base / "signals.py").read_text(encoding="utf-8")
    assert "from .signals" not in op and "import signals" not in op
    assert "from .operational" not in sig and "import operational" not in sig


def test_duplicate_fill_is_detected_as_an_invariant_breach():
    led = OperationalLedger(10_000_000)
    _buy(led, order="a")
    led.fills.append(led.fills[0])          # simulate a double write
    assert any("I5" in e for e in led.invariants())


def test_backtest_is_deterministic_across_runs(market, small_cfg):
    def once():
        eng = BacktestEngine(small_cfg, market.frame, build_strategy("p1_pullback", small_cfg))
        return result_digest(eng.run())

    assert once() == once()


def test_backtest_result_does_not_depend_on_frame_row_order(market, small_cfg):
    shuffled = market.frame.sample(frac=1.0, random_state=3).reset_index(drop=True)
    a = BacktestEngine(small_cfg, market.frame, build_strategy("p1_pullback", small_cfg)).run()
    b = BacktestEngine(small_cfg, shuffled, build_strategy("p1_pullback", small_cfg)).run()
    assert result_digest(a) == result_digest(b)


def test_portfolio_state_round_trip(market, small_cfg):
    eng = BacktestEngine(small_cfg, market.frame, build_strategy("p1_pullback", small_cfg))
    res = eng.run()
    pf = Portfolio(ledger=res.ledger, cfg=small_cfg, marks={"000001": 1.0})
    restored = Portfolio.from_state(pf.state(), small_cfg)
    assert restored.ledger.cash == pytest.approx(pf.ledger.cash)
    assert restored.marks == pf.marks


def test_kill_switch_state_survives_a_restart():
    k = KillSwitch(DEFAULT)
    k.on_drawdown(D0, 80_000_000, 100_000_000)
    restored = KillSwitch.from_state(DEFAULT, k.to_state())
    assert "KS_MDD" in restored.active(D1)
