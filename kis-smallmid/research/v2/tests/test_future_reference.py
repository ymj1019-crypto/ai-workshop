"""Future-reference invariance.

The decisive property of a backtest: changing a price *after* the decision date
must not change any decision taken on or before it. Each test mutates future rows
and compares the earlier output bit-for-bit.
"""

from __future__ import annotations

from datetime import date
import numpy as np
import pandas as pd
import pytest

from v2.corporate_actions import build_factor
from v2.data_loader import build_pit, session_close_ts
from v2.engine import BacktestEngine
from v2.execution import Bar, ExecutionEngine, OrderRequest
from v2.costs import CostModel
from v2.features import build_features, feature_row
from v2.config import Config, DEFAULT
from v2.strategy_base import build as build_strategy
from v2.validation import result_digest
from datetime import datetime
from v2.data_loader import KST


CUT = date(2022, 8, 1)


def _mutate_future(frame: pd.DataFrame, cut: date, factor: float = 3.0) -> pd.DataFrame:
    out = frame.copy()
    mask = out["session_date"] > cut
    for col in ("open", "high", "low", "close", "adj_open", "adj_high", "adj_low", "adj_close"):
        if col in out.columns:
            out.loc[mask, col] = out.loc[mask, col] * factor
    return out


def test_features_do_not_change_when_future_bars_change(frame, cfg):
    a = build_strategy("p1_pullback", cfg).prepare(frame, cfg)
    b = build_strategy("p1_pullback", cfg).prepare(_mutate_future(frame, CUT), cfg)
    session = sorted(frame.loc[frame["session_date"] <= CUT, "session_date"].unique())[-1]
    code = frame.loc[frame["session_date"] == session, "code"].iloc[0]
    ra = feature_row(a, code, session)
    rb = feature_row(b, code, session)
    for key in ("ma5", "ma20", "ma60", "atr14", "rsi14", "adv20", "hh20", "dev20"):
        assert ra[key] == pytest.approx(rb[key], nan_ok=True), key


def test_signal_mask_does_not_change_when_future_bars_change(frame, cfg):
    a = build_strategy("p2_breakout", cfg).prepare(frame, cfg)
    b = build_strategy("p2_breakout", cfg).prepare(_mutate_future(frame, CUT), cfg)
    early_a = a[a["session_date"] <= CUT][["code", "session_date", "sig_pattern"]]
    early_b = b[b["session_date"] <= CUT][["code", "session_date", "sig_pattern"]]
    pd.testing.assert_frame_equal(early_a.reset_index(drop=True),
                                  early_b.reset_index(drop=True))


def test_backtest_trades_do_not_change_when_future_bars_change(frame, small_cfg):
    start, end = small_cfg["B_START"], CUT
    base = BacktestEngine(small_cfg, frame, build_strategy("p1_pullback", small_cfg))
    base.frame = base.frame[base.frame["session_date"] <= end]
    base.panel = __import__("v2.engine", fromlist=["MarketPanel"]).MarketPanel(base.frame)
    base.prepared = build_strategy("p1_pullback", small_cfg).prepare(base.frame, small_cfg)
    r1 = base.run(start=date.fromisoformat(start), end=end)

    mut = _mutate_future(frame, end)          # everything after the run window changes
    eng2 = BacktestEngine(small_cfg, mut, build_strategy("p1_pullback", small_cfg))
    r2 = eng2.run(start=date.fromisoformat(start), end=end)
    assert result_digest(r1) == result_digest(r2)


def test_entry_price_uses_only_the_open_not_the_days_range(frame):
    cfg = Config.overlay(DEFAULT, B_FILL_MODE="next_open")
    eng = ExecutionEngine(cfg, CostModel(cfg))
    req = OrderRequest(order_id="x", code="000001", side="BUY", qty=10, session=CUT,
                       ref_close=10_000, decision_ts=datetime(CUT.year, CUT.month, CUT.day, 9, 0, tzinfo=KST))
    quiet = Bar("000001", CUT, 10_050, 10_060, 10_040, 10_050, 10_000, 1e8)
    wild = Bar("000001", CUT, 10_050, 10_900, 9_100, 10_800, 10_000, 1e8)
    a = eng.entry(req, quiet)
    b = eng.entry(req, wild)
    assert a.price == pytest.approx(b.price)
    assert a.status == b.status == "FILLED"


def test_path_diagnostics_do_change_with_future_bars(market, small_cfg):
    """The research ledger *is* allowed to look forward; it must show it."""
    eng = BacktestEngine(small_cfg, market.frame, build_strategy("p1_pullback", small_cfg))
    r1 = eng.run()
    mutated = _mutate_future(market.frame, CUT, factor=1.2)
    eng2 = BacktestEngine(small_cfg, mutated, build_strategy("p1_pullback", small_cfg))
    r2 = eng2.run()
    a = {r.signal_id: r for r in r1.signals.rows}
    b = {r.signal_id: r for r in r2.signals.rows}
    common = [sid for sid in a if sid in b and a[sid].session <= CUT
              and a[sid].mfe_pct is not None and b[sid].mfe_pct is not None]
    assert common, "need signals before the cut to compare"
    changed = [sid for sid in common if a[sid].mfe_pct != b[sid].mfe_pct]
    assert changed, "path labels must be recomputed from the (changed) future bars"


def test_available_at_contract_blocks_a_future_value(pit_one):
    from v2.errors import PITViolation
    from v2.data_loader import verify_schema
    assert verify_schema(pit_one) == []
    # a bar whose available_at is before its own session is a contract violation
    bad = pit_one.copy()
    bad.loc[0, "available_at"] = pd.Timestamp("2000-01-01", tz="UTC")
    assert any("available_at before session" in e for e in verify_schema(bad))
