"""The core property: past rankings do not move when future data arrives.

Two directions are checked, because a test that can only pass is not a test:

* positive — add price bars, a restatement, a disclosure, an industry print and
  an AI assessment *after* ``t``; the ``as_of(t)`` hash must be identical.
* negative — apply a correction that *was* knowable before ``t``; the hash must
  change, and the leak report must name the field. This is what proves the
  harness can see a leak at all.
"""

from __future__ import annotations

from datetime import date, datetime

import pytest

from alpha_finder.backtest import PipelineConfig, run_pipeline, verify_invariance
from alpha_finder.fixtures import T0, add_future_data
from alpha_finder.schema import KST, FundamentalRecord, PriceBar
from alpha_finder.tracking import track


def test_snapshot_hash_is_stable_across_runs(store):
    first = run_pipeline(store, T0, PipelineConfig()).snapshot
    second = run_pipeline(store, T0, PipelineConfig()).snapshot
    assert first.sha256() == second.sha256()
    assert [r.payload() for r in first.rows] == [r.payload() for r in second.rows]


def test_future_data_does_not_change_past_ranking(store):
    after = store.clone()
    added = add_future_data(after, T0)
    assert added > 0
    ok, diagnosis, before_snap, after_snap = verify_invariance(store, after, T0, PipelineConfig())
    assert ok, diagnosis
    assert before_snap.sha256() == after_snap.sha256()


def test_future_data_does_not_change_quant_only_ranking(store):
    after = store.clone()
    add_future_data(after, T0)
    cfg = PipelineConfig(mode="quant_only")
    assert run_pipeline(store, T0, cfg).snapshot.sha256() == run_pipeline(after, T0, cfg).snapshot.sha256()


def test_knowable_correction_does_change_the_ranking(store):
    """Negative control: the harness must be able to detect a leak."""
    tampered = store.clone()
    target = [r for r in store.records if isinstance(r, FundamentalRecord)
              and r.ticker == "100001" and r.data_date == date(2026, 9, 30)]
    base = max(target, key=lambda r: r.revision_seq)
    accounts = dict(base.accounts)
    accounts["revenue"] = (accounts.get("revenue") or 0) * 1.4
    # as_of 2026-11-20 is BEFORE t: this correction really was knowable
    tampered.append(base.corrected(
        published_at=date(2026, 11, 20), as_of=datetime(2026, 11, 20, 18, 0, tzinfo=KST),
        source="DART:LEAK-1", reason="정정(과거 공시)",
        changes=(("accounts.revenue", base.accounts.get("revenue"), accounts["revenue"]),),
        accounts=accounts,
    ))
    ok, diagnosis, before_snap, after_snap = verify_invariance(store, tampered, T0, PipelineConfig())
    assert not ok
    assert "accounts" in diagnosis
    assert before_snap.sha256() != after_snap.sha256()


def test_future_price_bars_only_move_labels(store):
    after = store.clone()
    add_future_data(after, T0)
    ticker = run_pipeline(store, T0, PipelineConfig()).snapshot.rows[0].ticker
    label_before = track(store, ticker, T0, horizons=(5,))
    label_after = track(after, ticker, T0, horizons=(5,))
    # entry price unchanged; the forward return exists only after future bars arrive
    assert label_before.entry_close == label_after.entry_close
    assert label_after.horizons[5] is not None


def test_ranking_at_earlier_t_is_also_invariant():
    early_t = datetime(2026, 10, 30, 18, 0, tzinfo=KST)
    from alpha_finder.fixtures import build_full_fixture

    before = build_full_fixture("early-before")
    after = build_full_fixture("early-after")
    add_future_data(after, T0)
    assert run_pipeline(before, early_t).snapshot.sha256() == run_pipeline(after, early_t).snapshot.sha256()


def test_snapshot_hash_covers_universe_config(store):
    from dataclasses import replace

    base = run_pipeline(store, T0, PipelineConfig()).snapshot
    wider = PipelineConfig(universe=replace(PipelineConfig().universe, marcap_max=6_000_000_000_000))
    other = run_pipeline(store, T0, wider).snapshot
    assert base.sha256() != other.sha256()
    assert len(other.rows) > len(base.rows)


def test_snapshot_hash_covers_rule_version(store):
    snapshot = run_pipeline(store, T0, PipelineConfig()).snapshot
    payload = snapshot.payload()
    payload["rule_version"] = "af-rank-v0"
    from alpha_finder.schema import sha256_hex

    assert sha256_hex(payload) != snapshot.sha256()
