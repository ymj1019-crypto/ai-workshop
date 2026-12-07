"""Score separation: quant and AI are stored apart, and ranking is deterministic."""

from __future__ import annotations

from dataclasses import replace

import pytest

from alpha_finder.backtest import PipelineConfig, run_pipeline
from alpha_finder.fixtures import T0
from alpha_finder.scoring import NEUTRAL, percentile_scores, score_quant


def test_ranking_is_deterministic(store):
    a = run_pipeline(store, T0, PipelineConfig()).snapshot
    b = run_pipeline(store, T0, PipelineConfig()).snapshot
    assert [r.payload() for r in a.rows] == [r.payload() for r in b.rows]


def test_every_row_has_three_columns(store):
    snapshot = run_pipeline(store, T0, PipelineConfig()).snapshot
    assert snapshot.rows
    for row in snapshot.rows:
        assert row.score_quant is not None
        assert row.score_total is not None
        # score_ai may be None (unassessed), but the total still blends neutral
        assert 0 <= row.score_quant <= 100
        assert 0 <= row.score_total <= 100


def test_quant_only_mode_hides_ai(store):
    snapshot = run_pipeline(store, T0, PipelineConfig(mode="quant_only")).snapshot
    assert all(r.score_ai is None for r in snapshot.rows)
    assert all(r.score_total == r.score_quant for r in snapshot.rows)


def test_total_mode_moves_assessed_names(store):
    quant = run_pipeline(store, T0, PipelineConfig(mode="quant_only")).snapshot
    total = run_pipeline(store, T0, PipelineConfig(mode="total")).snapshot
    assessed = [r.ticker for r in total.rows if r.score_ai is not None]
    assert assessed, "fixture must contain AI assessments"
    assert any(
        quant.row(t).score_total != total.row(t).score_total for t in assessed
    )


def test_ai_only_mode_is_a_separate_experiment(store):
    snapshot = run_pipeline(store, T0, PipelineConfig(mode="ai_only")).snapshot
    assert snapshot.mode == "ai_only"
    assessed = [r for r in snapshot.rows if r.score_ai is not None]
    unassessed = [r for r in snapshot.rows if r.score_ai is None]
    assert all(r.score_total == NEUTRAL for r in unassessed)
    assert assessed


def test_percentile_ties_are_averaged():
    scores = percentile_scores({"a": 1.0, "b": 1.0, "c": 3.0})
    assert scores["a"] == scores["b"]
    assert scores["c"] == 100.0


def test_missing_values_are_not_scored_as_zero():
    scores = percentile_scores({"a": 1.0, "b": None, "c": 3.0})
    assert scores["b"] is None
    assert scores["a"] == 0.0 and scores["c"] == 100.0


def test_quant_weights_sum_to_one():
    from alpha_finder.scoring import QUANT_WEIGHTS

    assert pytest.approx(sum(QUANT_WEIGHTS.values())) == 1.0


def test_rank_order_is_by_total_then_quant_then_ticker(store):
    snapshot = run_pipeline(store, T0, PipelineConfig()).snapshot
    keys = [(-r.score_total, -r.score_quant, r.ticker) for r in snapshot.rows]
    assert keys == sorted(keys)
    assert [r.rank for r in snapshot.rows] == list(range(1, len(snapshot.rows) + 1))


def test_universe_membership_and_ranking_agree(store):
    result = run_pipeline(store, T0, PipelineConfig())
    assert set(result.snapshot.tickers()) == set(result.universe.tickers)
