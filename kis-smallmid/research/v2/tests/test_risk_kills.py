"""Risk gates and kill switches (target: 15+)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from v2.config import Config, DEFAULT
from v2.risk import KILL_KEYS, GateDecision, KillSwitch, RiskManager

D = date(2024, 3, 5)


def ks(**over):
    return KillSwitch(Config.overlay(DEFAULT, **over))


def gate(rm=None, **over):
    rm = rm or RiskManager(DEFAULT)
    kw = dict(session=D, nav=100_000_000, peak_nav=100_000_000, day_pnl_pct=0.0,
              week_pnl_pct=0.0, loss_streak=0, positions=0, sector="SFT",
              sector_counts={}, earned_today=0, market_open=True, active_kills={})
    kw.update(over)
    return rm.gate(**kw)


def test_six_kill_switches_are_declared():
    assert KILL_KEYS == ("KS_DAILY", "KS_WEEK", "KS_STREAK", "KS_MDD", "KS_DATA", "KS_FILTER")


def test_daily_loss_switch_fires_and_expires_next_session():
    k = ks()
    assert k.on_day(D, 97_000_000, -0.03) == ["KS_DAILY"]
    assert "KS_DAILY" in k.active(D)
    assert k.active(D + timedelta(days=1)) == {}


def test_daily_loss_switch_does_not_fire_inside_the_limit():
    k = ks()
    assert k.on_day(D, 99_000_000, -0.01) == []


def test_weekly_loss_switch_blocks_the_next_week():
    k = ks()
    assert k.on_week(D, -0.05) == ["KS_WEEK"]
    assert "KS_WEEK" in k.active(D + timedelta(days=3))
    assert k.active(D + timedelta(days=10)) == {}


def test_streak_switch_fires_at_five_losses():
    k = ks()
    for i in range(4):
        assert k.on_trade(D, -1.0) == []
    assert k.on_trade(D, -1.0) == ["KS_STREAK"]
    assert k.loss_streak == 0          # the switch, not the counter, holds the block
    assert "KS_STREAK" in k.active(D)


def test_a_win_resets_the_streak():
    k = ks()
    k.on_trade(D, -1.0)
    k.on_trade(D, -1.0)
    k.on_trade(D, 5.0)
    assert k.loss_streak == 0


def test_cooldown_is_applied_after_the_streak_when_configured():
    k = ks(R_COOLDOWN_DAYS=2)
    for _ in range(5):
        k.on_trade(D, -1.0)
    assert k.cooldown_until == D + timedelta(days=2)


def test_mdd_switch_latches_and_needs_a_human_to_reset():
    k = ks()
    assert k.on_drawdown(D, 89_000_000, 100_000_000) == ["KS_MDD"]
    assert "KS_MDD" in k.active(D + timedelta(days=400))
    with pytest.raises(PermissionError):
        k.reset("KS_MDD")
    k.reset("KS_MDD", manual=True)
    assert k.active(D) == {}


def test_mdd_switch_can_be_disabled_for_the_v1_comparison():
    k = ks(R_MDD_ENABLED=False)
    assert k.on_drawdown(D, 50_000_000, 100_000_000) == []


def test_external_switches_are_named_and_expire():
    k = ks()
    k.set_external("KS_DATA", D, "stale feed", until=D)
    assert "KS_DATA" in k.active(D)
    assert k.active(D + timedelta(days=1)) == {}
    with pytest.raises(ValueError):
        k.set_external("KS_MDD", D, "nope")


def test_kill_state_round_trips():
    k = ks()
    k.on_day(D, 97_000_000, -0.03)
    k.on_trade(D, -1.0)
    restored = KillSwitch.from_state(DEFAULT, k.to_state())
    assert restored.state == k.state
    assert restored.loss_streak == k.loss_streak


# -- gates ----------------------------------------------------------------
def test_gate_allows_a_normal_entry():
    assert gate().allowed is True


@pytest.mark.parametrize("over,code", [
    ({"market_open": False}, "F_MARKET"),
    ({"day_pnl_pct": -0.03}, "F_KILL"),
    ({"week_pnl_pct": -0.05}, "F_KILL"),
    ({"loss_streak": 5}, "F_KILL"),
    ({"positions": 5}, "F_SLOTS"),
    ({"sector_counts": {"SFT": 2}}, "F_SECTOR_CAP"),
    ({"earned_today": 2}, "F_DAILY_CAP"),
    ({"data_ok": False}, "F_DATA"),
    ({"nav": 89_000_000}, "F_KILL"),
])
def test_gate_blocks_with_the_right_reason(over, code):
    g = gate(**over)
    assert g.allowed is False and g.reject_code == code


def test_gate_blocks_when_a_kill_switch_is_active():
    g = gate(active_kills={"KS_WEEK": {"since": D.isoformat(), "until": None, "reason": "x"}})
    assert g.allowed is False and g.reject_code == "F_KILL"


def test_kill_switch_does_not_stop_exits():
    """A blocked entry gate must never be consulted for a sell decision."""
    k = ks()
    k.on_drawdown(D, 80_000_000, 100_000_000)
    assert k.blocked(D) is True
    # portfolio exit policy has no gate parameter at all: exits are unconditional
    import inspect
    from v2.portfolio import Portfolio
    sig = inspect.signature(Portfolio.evaluate_exits)
    assert "active_kills" not in sig.parameters
    assert "gate" not in sig.parameters


def test_mdd_multiplier_ramp():
    rm = RiskManager(DEFAULT)
    assert rm.mdd_multiplier(100, 100) == 1.0
    assert rm.mdd_multiplier(98, 100) == 1.0        # -2%: full size
    assert rm.mdd_multiplier(96, 100) == 0.5        # -4%: half
    assert rm.mdd_multiplier(94, 100) == 0.25       # -6%: quarter
    assert rm.mdd_multiplier(89, 100) == 0.0        # -11%: stopped


def test_mdd_multiplier_is_one_when_disabled():
    rm = RiskManager(Config.overlay(DEFAULT, R_MDD_ENABLED=False))
    assert rm.mdd_multiplier(50, 100) == 1.0


def test_out_of_range_parameters_are_refused_not_clamped():
    from v2.errors import ConfigError
    with pytest.raises(ConfigError):
        Config.overlay(DEFAULT, R_MAX_POSITIONS=9)
    with pytest.raises(ConfigError):
        Config.overlay(DEFAULT, X_SL_PCT=0.5)
    with pytest.raises(ConfigError):
        Config.overlay(DEFAULT, NOT_A_KEY=1)
    with pytest.raises(ConfigError):
        Config.overlay(DEFAULT, B_FILL_MODE="teleport")
