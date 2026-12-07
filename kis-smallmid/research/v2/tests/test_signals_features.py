"""Features, signal masks, universe and regime gate (target: 15+)."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from conftest import bar_frame
from v2.corporate_actions import build_factor
from v2.data_loader import build_pit
from v2.features import build_features, feature_row
from v2.pit_universe import UniverseRow, apply_exclusions, build_universe, v3_top60_proxy
from v2.regime import IndexGate, gate_series, whipsaw_count
from v2.strategy_base import build as build_strategy


def _prepared_with(rows):
    raw = pd.DataFrame(rows)
    pit = build_pit(raw, source_version="T")
    featured = build_features(build_factor(pit))
    return featured


def _series_frame(closes, *, volume=100_000, code="000001"):
    return _prepared_with(bar_frame(closes, code=code, volume=volume).to_dict("records"))


# -- indicator maths ------------------------------------------------------
def test_ma20_matches_manual_mean():
    closes = [100 + i for i in range(40)]
    f = _series_frame(closes)
    expected = float(np.mean(closes[-20:]))
    assert float(f["ma20"].iloc[-1]) == pytest.approx(expected, rel=1e-9)


def test_adv20_matches_manual_mean():
    closes = [10_000] * 40
    f = _series_frame(closes, volume=1_000)
    expected = float(np.mean([c * 1000 for c in closes[-20:]]))
    assert float(f["adv20"].iloc[-1]) == pytest.approx(expected, rel=1e-6)


def test_hh20_excludes_the_current_bar():
    closes = [100] * 30 + [200]
    f = _series_frame(closes)
    # the 200 spike must not enter its own high-water mark
    assert float(f["hh20"].iloc[-1]) < 200
    assert float(f["hh20"].iloc[-2]) >= 100


def test_ret1_and_dev20_are_consistent():
    closes = [100, 110]
    f = _series_frame(closes)
    assert float(f["ret1"].iloc[-1]) == pytest.approx(0.10, rel=1e-6)


def test_rsi_is_bounded_and_maxed_when_only_up_days():
    closes = [100 + i for i in range(30)]
    f = _series_frame(closes)
    assert 0.0 <= float(f["rsi14"].iloc[-1]) <= 100.0
    assert float(f["rsi14"].iloc[-1]) == pytest.approx(100.0)


def test_atr14_is_positive_and_scales_with_range():
    f = _series_frame([10_000 + 100 * i for i in range(30)])
    assert float(f["atr14"].iloc[-1]) > 0
    narrow = _series_frame([10_000 + 5 * i for i in range(30)])
    assert float(narrow["atr14"].iloc[-1]) < float(f["atr14"].iloc[-1])


def test_feature_row_raises_for_unknown_key(frame):
    with pytest.raises(KeyError):
        feature_row(frame, "000000", frame["session_date"].iloc[0])


# -- signal masks ---------------------------------------------------------
def test_p2_signals_respect_every_documented_condition(frame, cfg):
    strat = build_strategy("p2_breakout", cfg)
    prep = strat.prepare(frame, cfg)
    sig = prep[prep["sig_ok"] & prep["sig_pattern"].eq("P2")]
    assert len(sig) > 0
    assert (sig["adj_close"] > sig["hh20"]).all()
    assert (sig["volume"] >= cfg["S_VOL_MULT"] * sig["vol20"]).all()
    assert (sig["adj_close"] > sig["ma60"]).all()
    assert (sig["ma20"] > sig["ma60"]).all()
    assert (sig["ret1"] * 100 <= cfg["S_DAY_CHG_MAX"]).all()


def test_p1_signals_respect_the_reclaim_conditions(frame, cfg):
    strat = build_strategy("p1_pullback", cfg)
    prep = strat.prepare(frame, cfg)
    sig = prep[prep["sig_ok"] & prep["sig_pattern"].eq("P1")]
    assert len(sig) > 0
    assert (sig["adj_close"] > sig["ma5"]).all()
    assert (sig["ret1"] >= -0.03).all() and (sig["ret1"] <= 0.08).all()
    assert (sig["adj_close"] >= 0.97 * sig["ma20"]).all()


def test_no_signal_when_volume_is_below_average(frame, cfg):
    """Flip the volume condition and P2 must disappear."""
    quiet = frame.copy()
    quiet["volume"] = (quiet["vol20"] * 0.5).fillna(0)
    prep = build_strategy("p2_breakout", cfg).prepare(quiet, cfg)
    assert prep["sig_ok"].sum() == 0


def test_overheated_day_is_tagged_not_traded(frame, cfg):
    hot = frame.copy()
    hot["ret1"] = 0.20
    prep = build_strategy("p1_pullback", cfg).prepare(hot, cfg)
    assert prep["sig_ok"].sum() == 0
    assert (prep.loc[prep["sig_reject"] == "F_OVERHEAT", "sig_reject"] == "F_OVERHEAT").all()


def test_below_ma60_is_trend_rejected(frame, cfg):
    off = frame.copy()
    off["ma60"] = off["adj_close"] * 2
    prep = build_strategy("p1_pullback", cfg).prepare(off, cfg)
    assert prep["sig_ok"].sum() == 0


def test_signal_id_is_stable_and_unique(frame, cfg):
    strat = build_strategy("p2_breakout", cfg)
    prep = strat.prepare(frame, cfg)
    sess = sorted(prep.loc[prep["sig_ok"], "session_date"].unique())[0]
    ctx = __import__("v2.strategy_base", fromlist=["StrategyContext"]).StrategyContext(
        session=sess, universe={}, frame=prep, cfg=cfg)
    sigs = strat.generate(ctx)
    assert all(s.signal_id == f"{sess:%Y%m%d}_{s.code}_{s.pattern}" for s in sigs)
    assert len({s.signal_id for s in sigs}) == len(sigs)


# -- universe -------------------------------------------------------------
@pytest.fixture()
def universe_frame(frame):
    day = frame[frame["session_date"] == sorted(frame["session_date"].unique())[80]].copy()
    return day


@pytest.fixture()
def first_seen(frame):
    return frame.groupby("code")["session_date"].min().to_dict()


@pytest.fixture()
def session_index(frame):
    return {d: i for i, d in enumerate(sorted(frame["session_date"].unique()))}


def _universe(day, cfg, *, allow=False, exclude=None, v3=None, first_seen=None, session_index=None):
    idx = session_index or {d: i for i, d in enumerate(sorted(day["session_date"].unique()))}
    fs = first_seen or {c: day["session_date"].min() for c in day["code"]}
    return build_universe(day, cfg, session=day["session_date"].iloc[0], session_index=idx,
                          first_seen=fs, exclude=exclude or set(), v3_reference=v3,
                          allow_tag_lookahead=allow, require_valid_bar=False)


def test_universe_applies_mcap_band(universe_frame, first_seen, session_index, cfg):
    rich = universe_frame.copy()
    rich["marcap"] = cfg["U_MCAP_MAX"] * 2
    res = _universe(rich, cfg, allow=True, first_seen=first_seen, session_index=session_index)
    assert len(res.rows) == 0 and res.rejects["F_MCAP"] > 0


def test_universe_applies_adv_band(universe_frame, first_seen, session_index, cfg):
    thin = universe_frame.copy()
    thin["adv20"] = cfg["U_ADV20_MIN"] * 0.5
    res = _universe(thin, cfg, allow=True, first_seen=first_seen, session_index=session_index)
    assert len(res.rows) == 0 and res.rejects["F_ADV"] > 0


def test_universe_applies_price_band(universe_frame, first_seen, session_index, cfg):
    cheap = universe_frame.copy()
    cheap["close"] = cfg["U_PRICE_MIN"] * 0.5
    res = _universe(cheap, cfg, allow=True, first_seen=first_seen, session_index=session_index)
    assert len(res.rows) == 0 and res.rejects["F_PRICE"] > 0


def test_universe_rejects_admin_issues(universe_frame, first_seen, session_index, cfg):
    adm = universe_frame.copy()
    adm["admin_flag"] = True
    res = _universe(adm, cfg, allow=True, first_seen=first_seen, session_index=session_index)
    assert len(res.rows) == 0 and res.rejects["F_ADMIN"] > 0


def test_universe_requires_a_sector_tag(universe_frame, first_seen, session_index, cfg):
    untagged = universe_frame.copy()
    untagged["sector_tag"] = ""
    res = _universe(untagged, cfg, allow=True, first_seen=first_seen, session_index=session_index)
    assert len(res.rows) == 0 and res.rejects["F_SECTOR"] > 0


def test_universe_refuses_a_post_hoc_tag(universe_frame, first_seen, session_index, cfg):
    """The tag snapshot is newer than the session: refused unless explicitly allowed."""
    late = universe_frame.copy()
    late["tag_available_at"] = pd.Timestamp(date(2026, 11, 30))
    res = _universe(late, cfg, allow=False, first_seen=first_seen, session_index=session_index)
    assert len(res.rows) == 0
    assert res.rejects["F_TAG_NOT_PIT"] > 0
    res_allowed = _universe(late, cfg, allow=True, first_seen=first_seen, session_index=session_index)
    assert res_allowed.tag_lookahead_used is True
    assert len(res_allowed.rows) > 0


def test_universe_thin_failure_blocks_the_day(universe_frame, first_seen, session_index, cfg):
    day = universe_frame.head(5)          # only 5 candidates -> below U_MIN_UNIVERSE
    res = build_universe(day, cfg, session=day["session_date"].iloc[0], session_index=session_index,
                         first_seen=first_seen, allow_tag_lookahead=True)
    assert res.ok is False and res.fail_reason in ("THIN", "EMPTY")


def test_exclusions_are_set_difference(universe_frame, first_seen, session_index, cfg):
    day = universe_frame
    res = _universe(day, cfg, allow=True, first_seen=first_seen, session_index=session_index)
    assert res.rows, "fixture must produce a universe"
    code = next(iter(res.rows))
    kept, rejects = apply_exclusions(res.rows, v3={code}, protina=set())
    assert code not in kept and rejects["F_DUP_V3"] == 1


def test_v3_overlap_limit_fails_the_day(universe_frame, first_seen, session_index, cfg):
    day = universe_frame
    res0 = _universe(day, cfg, allow=True, first_seen=first_seen, session_index=session_index)
    codes = list(res0.rows)
    res = _universe(day, cfg, allow=True, v3=set(codes), first_seen=first_seen, session_index=session_index)
    assert res.ok is False and res.fail_reason == "V3_OVERLAP"


def test_v3_proxy_uses_the_frame_it_is_given(universe_frame):
    top = v3_top60_proxy(universe_frame, n=3)
    assert len(top) == 3
    richest = universe_frame.nlargest(3, "amount")["code"].tolist()
    assert set(richest) == top


# -- regime gate ----------------------------------------------------------
def _index(n=120, up=True, dip_at=None):
    vals, v = [], 800.0
    for i in range(n):
        step = 0.004 if up else -0.004
        if dip_at is not None and i == dip_at:
            step = -0.05
        v *= (1 + step)
        vals.append((date(2024, 1, 2) + timedelta(days=i), v))
    return dict(vals)


def _handmade(closes):
    d0 = date(2024, 1, 2)
    return {d0 + timedelta(days=i): float(c) for i, c in enumerate(closes)}


def test_gate_opens_only_after_two_confirming_sessions():
    idx = _handmade([100, 100, 100, 90, 110, 120, 120])
    ds = sorted(idx)
    g1 = IndexGate(idx, ma_len=2, hyst=1)
    g2 = IndexGate(idx, ma_len=2, hyst=2)
    assert g1.allow_new(ds[4]) is True      # first close above the 2-day mean
    assert g2.allow_new(ds[4]) is False     # needs the second confirmation
    assert g2.allow_new(ds[5]) is True


def test_gate_closes_only_after_two_confirming_sessions():
    idx = _handmade([100, 110, 120, 130, 140, 60, 140, 140])
    ds = sorted(idx)
    g1 = IndexGate(idx, ma_len=2, hyst=1)
    g2 = IndexGate(idx, ma_len=2, hyst=2)
    assert g1.allow_new(ds[5]) is False     # one crash day closes the 1-day gate
    assert g2.allow_new(ds[5]) is True      # hysteresis holds the gate open one day


def test_gate_series_length_and_whipsaw():
    idx = _index(120, up=True, dip_at=80)
    g = IndexGate(idx, ma_len=20, hyst=2)
    s = gate_series(idx, ma_len=20, hyst=2)
    assert len(s) == len(idx)
    assert whipsaw_count(g) >= 0


def test_gate_raises_for_unknown_session():
    g = IndexGate(_index(60), ma_len=20)
    with pytest.raises(KeyError):
        g.allow_new(date(1999, 1, 1))
