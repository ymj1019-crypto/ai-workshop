"""Score policy: one registered formula, three columns, and no fill-ins.

2026-12-08 결정 ①~②에 맞춰 다시 쓴 테스트다. 이전 버전은 "AI가 없으면 중립 50으로
블렌드된다"를 통과 조건으로 삼았는데, 그것이 바로 D15였다. 이제 통과 조건은 반대다.
"""

from __future__ import annotations

import pytest

from alpha_finder.backtest import PipelineConfig, run_pipeline
from alpha_finder.fixtures import T0
from alpha_finder.scoring import (
    AF_V2_BLOCK_WEIGHTS,
    AF_V2_SUBFACTOR_WEIGHTS,
    AI_BLEND,
    MIN_APPLICABLE_SHARE,
    active_block_weights,
    percentile_scores,
    score_af_v2,
)


def test_ranking_is_deterministic(store):
    a = run_pipeline(store, T0, PipelineConfig()).snapshot
    b = run_pipeline(store, T0, PipelineConfig()).snapshot
    assert [r.payload() for r in a.rows] == [r.payload() for r in b.rows]
    assert a.sha256() == b.sha256()


def test_every_row_has_three_columns(store):
    snapshot = run_pipeline(store, T0, PipelineConfig()).snapshot
    assert snapshot.rows
    for row in snapshot.rows:
        assert row.score_quant is not None
        assert row.score_total is not None
        assert row.score_af_v2 == row.score_quant          # 같은 식의 병렬 칸
        assert 0 <= row.score_quant <= 100
        assert 0 <= row.score_total <= 100


def test_score_total_equals_quant_before_g3(store):
    """AI 가중 0% — 총점은 정량 점수와 같고, AI는 별도 칸에만 남는다."""
    snapshot = run_pipeline(store, T0, PipelineConfig(mode="total")).snapshot
    assert AI_BLEND == 0.0
    assert snapshot.ai_blend == 0.0
    assert snapshot.rows
    assert all(r.score_total == r.score_quant for r in snapshot.rows)
    assessed = [r for r in snapshot.rows if r.score_ai is not None]
    assert assessed, "fixture must contain AI assessments"


def test_ai_missing_is_unassessed_not_neutral(store):
    """AI 미평가 종목은 50으로 블렌드되지 않는다 — 미평가로 남는다."""
    snapshot = run_pipeline(store, T0, PipelineConfig()).snapshot
    unassessed = [r for r in snapshot.rows if r.score_ai is None]
    assert unassessed
    assert all("AI_MISSING" in r.flags for r in unassessed)
    assert all(r.score_total == r.score_quant for r in unassessed)


def test_quant_only_mode_hides_ai(store):
    snapshot = run_pipeline(store, T0, PipelineConfig(mode="quant_only")).snapshot
    assert all(r.score_ai is None for r in snapshot.rows)
    assert all(r.score_total == r.score_quant for r in snapshot.rows)


def test_ai_only_mode_is_a_separate_experiment(store):
    snapshot = run_pipeline(store, T0, PipelineConfig(mode="ai_only")).snapshot
    assert snapshot.mode == "ai_only"
    assert snapshot.rows
    assert all(r.score_ai is not None for r in snapshot.rows)
    assert all(r.score_total == r.score_ai for r in snapshot.rows)
    unassessed = [r for r in snapshot.incomplete if "AI_ONLY_UNASSESSED" in r.flags]
    assert unassessed


def test_percentile_ties_are_averaged():
    scores = percentile_scores({"a": 1.0, "b": 1.0, "c": 3.0})
    assert scores["a"] == scores["b"]
    assert scores["c"] == 100.0


def test_missing_values_are_not_scored_as_zero():
    scores = percentile_scores({"a": 1.0, "b": None, "c": 3.0})
    assert scores["b"] is None
    assert scores["a"] == 0.0 and scores["c"] == 100.0


def test_single_observation_has_no_percentile():
    """1개 관측에는 백분위가 없다 — 50으로 채우지 않는다(D15)."""
    assert percentile_scores({"a": 3.0}) == {"a": None}


def test_rank_order_is_by_total_then_quant_then_ticker(store):
    snapshot = run_pipeline(store, T0, PipelineConfig()).snapshot
    keys = [(-r.score_total, -r.score_quant, r.ticker) for r in snapshot.rows]
    assert keys == sorted(keys)
    assert [r.rank for r in snapshot.rows] == list(range(1, len(snapshot.rows) + 1))


def test_every_member_is_either_ranked_or_named_incomplete(store):
    """0종목도 정상이지만, 빠진 종목은 이유와 함께 남는다(조용히 사라지지 않는다)."""
    result = run_pipeline(store, T0, PipelineConfig())
    seen = set(result.snapshot.tickers()) | {r.ticker for r in result.snapshot.incomplete}
    assert seen == set(result.universe.tickers)
    assert len(result.snapshot.tickers()) + len(result.snapshot.incomplete) == len(result.universe.members)


# ---------------------------------------------------------------------------
# 등록된 가중치 · 재정규화 (결정 ①, D5)
# ---------------------------------------------------------------------------

def test_registered_block_weights_are_mugeuk_v2_with_b4_out():
    assert sum(AF_V2_BLOCK_WEIGHTS.values()) == 100.0
    assert AF_V2_BLOCK_WEIGHTS["b1"] == 35.0
    assert AF_V2_BLOCK_WEIGHTS["b2"] == 29.0
    assert AF_V2_BLOCK_WEIGHTS["b3"] == 18.0
    assert AF_V2_BLOCK_WEIGHTS["b4"] == 0.0     # 영구 제외
    assert AF_V2_BLOCK_WEIGHTS["b5"] == 12.0
    assert AF_V2_BLOCK_WEIGHTS["b6"] == 6.0


def test_active_weights_sum_to_one_and_flag_the_renormalisation():
    weights, flags = active_block_weights()
    assert pytest.approx(sum(weights.values())) == 1.0
    assert "b4" not in weights
    assert "B4_EXCLUDED" in flags

    renorm, renorm_flags = active_block_weights(("b2",))
    assert pytest.approx(sum(renorm.values())) == 1.0
    assert "b2" not in renorm
    assert pytest.approx(renorm["b1"]) == 35.0 / 71.0
    assert any(f.startswith("WEIGHT_RENORM:b2") for f in renorm_flags)


def test_renormalising_b4_twice_is_rejected():
    with pytest.raises(ValueError):
        active_block_weights(("b4",))
    with pytest.raises(ValueError):
        active_block_weights(("b9",))


def test_snapshot_records_the_weights_it_used(store):
    snapshot = run_pipeline(store, T0, PipelineConfig()).snapshot
    assert snapshot.rule_version == "af-v2"
    assert snapshot.block_weights
    assert pytest.approx(sum(snapshot.block_weights.values())) == 1.0
    assert any(f.startswith("WEIGHT_RENORM:b2") for f in snapshot.flags)
    assert "block_weights" in snapshot.payload()


# ---------------------------------------------------------------------------
# af-v2 = 무극이 §6.1 6블록
# ---------------------------------------------------------------------------

def _full_except(block: str, subfactor: str) -> dict:
    """One ticker with every applicable sub-factor only in `block`."""
    return {block: {subfactor: 1.0}}


def test_af_v2_scores_blocks_with_internal_weights():
    weights, _ = active_block_weights(("b2",))
    inputs = {"100001": {
        "b1": {"rev_yoy": 1.0, "opm_d": 1.0, "op_yoy": 1.0},
        "b3": {"per_inv": 1.0, "pbr_inv": 1.0, "ev_ebitda_inv": 1.0},
        "b5": {"sector_lead_accel": 1.0},
        "b6": {"vol20_inv": 1.0, "ma20_gap_inv": 1.0, "trend60": 1.0, "turnover_spike_avoid": 1.0},
    }}
    score = score_af_v2(["100001"], inputs, absent_blocks=("b2",))["100001"]
    assert pytest.approx(score.score_quant) == 100.0
    assert score.score_af_v2 == score.score_quant
    assert score.missing == ()
    for block in ("b1", "b3", "b5", "b6"):
        assert score.blocks[block] == 1.0
    assert pytest.approx(weights["b1"]) == 35.0 / 71.0


def test_af_v2_missing_subfactors_are_not_filled():
    """b1의 30% 초과가 결측이면 점수 미산출 — 0도 중립 50도 아니다."""
    inputs = {"100001": {
        "b1": {"rev_yoy": 1.0, "g_accel": None, "opm_d": None, "op_yoy": None},
        "b3": {"per_inv": 1.0},
        "b5": {"sector_lead_accel": 1.0},
        "b6": {"vol20_inv": 1.0},
    }}
    score = score_af_v2(["100001"], inputs, absent_blocks=("b2",))["100001"]
    assert score.score_quant is None
    assert score.score_af_v2 is None
    assert "SCORE_INCOMPLETE" in score.missing
    assert "SCORE_INCOMPLETE:b1" in score.flags


def test_af_v2_applicable_basis_ignores_non_applicable_subfactors():
    """D1의 훅: 적용 불가(키 없음)는 분모에서 빼고, 적용 가능한데 미측정은 분모에 남긴다."""
    applicable_only = {"100001": {"b1": {"rev_yoy": 1.0, "opm_d": 0.0, "op_yoy": 0.0}}}
    score = score_af_v2(["100001"], applicable_only, absent_blocks=("b2",))["100001"]
    # b3·b5·b6이 아예 적용 불가 → 그 블록은 BLOCK_ABSENT로 미산출
    assert score.blocks["b3"] is None
    assert "BLOCK_ABSENT:b3" in score.flags
    assert score.score_quant is None

    with_narrow_block = {"100001": {
        "b1": {"rev_yoy": 1.0, "opm_d": 0.0, "op_yoy": 0.0},
        "b3": {"pbr_inv": 0.5},
        "b5": {"sector_lead_accel": 0.5},
        "b6": {"vol20_inv": 0.5},
    }}
    score = score_af_v2(["100001"], with_narrow_block, absent_blocks=("b2",))["100001"]
    assert score.score_quant is not None
    assert "NARROW_BLOCK:b3" in score.flags      # 한 서브팩터 블록은 감사 대상


def test_af_v2_completeness_threshold_is_seventy_percent():
    below = {"t": {"b1": {"rev_yoy": 1.0, "opm_d": None, "op_yoy": None}}}
    # 10/22 = 45% < 70% → 미산출
    assert MIN_APPLICABLE_SHARE == 0.70
    assert score_af_v2(["t"], below)["t"].blocks["b1"] is None
    at_threshold = {"t": {"b1": {"rev_yoy": 1.0, "opm_d": 1.0, "op_yoy": None}}}
    # (10+7)/22 = 77% ≥ 70% → 산출
    assert score_af_v2(["t"], at_threshold)["t"].blocks["b1"] == 1.0


def test_subfactor_weights_match_mugeuk_section_6_1():
    assert AF_V2_SUBFACTOR_WEIGHTS["b1"] == {"rev_yoy": 10.0, "g_accel": 8.0, "opm_d": 7.0, "op_yoy": 5.0}
    assert AF_V2_SUBFACTOR_WEIGHTS["b3"] == {"ev_ebitda_inv": 5.0, "per_inv": 4.0, "pbr_inv": 3.0, "peg_inv": 3.0}
    assert AF_V2_SUBFACTOR_WEIGHTS["b6"] == {"vol20_inv": 2.0, "ma20_gap_inv": 1.0, "trend60": 1.0, "turnover_spike_avoid": 1.0}
    assert sum(AF_V2_SUBFACTOR_WEIGHTS["b1"].values()) == 30.0
    assert sum(AF_V2_SUBFACTOR_WEIGHTS["b2"].values()) == 25.0
