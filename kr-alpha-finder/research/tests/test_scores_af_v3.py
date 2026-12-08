"""af-v3 원장 — b2 포함 5블록·재정규화 금지·원장 분리·NA 3상태."""

from __future__ import annotations

import pytest

from alpha_finder.scoring import (
    AF_V3_BLOCK_WEIGHTS,
    RULE_VERSION,
    RULE_VERSION_AF_V3,
    active_block_weights,
    active_block_weights_v3,
    assert_same_ledger,
    b2_percentile_inputs,
    ledger_path,
    score_af_v2,
    score_af_v3,
)


def full_inputs(*, b2=None):
    b2 = b2 if b2 is not None else {
        "c_ratio": 0.8, "c_size": 0.6, "shareholder_return": 0.7, "new_business": 0.5,
    }
    return {
        "b1": {"rev_yoy": 0.9, "g_accel": 0.7, "opm_d": 0.5, "op_yoy": 0.6},
        "b2": b2,
        "b3": {"ev_ebitda_inv": 0.4, "per_inv": 0.6, "pbr_inv": 0.3, "peg_inv": 0.2},
        "b5": {"sector_lead_accel": 0.5, "sector_mom120": 0.5},
        "b6": {"vol20_inv": 0.6, "ma20_gap_inv": 0.5, "trend60": 0.7, "turnover_spike_avoid": 0.4},
    }


# -- 가중·원장 ---------------------------------------------------------------

def test_v3_weights_are_the_registered_35_29_18_12_6():
    assert AF_V3_BLOCK_WEIGHTS == {"b1": 35.0, "b2": 29.0, "b3": 18.0, "b5": 12.0, "b6": 6.0}
    weights, flags = active_block_weights_v3()
    assert sum(weights.values()) == pytest.approx(1.0)
    assert weights["b2"] == pytest.approx(0.29)
    assert "B2_ON" in flags
    assert all("WEIGHT_RENORM" not in f for f in flags)


def test_v3_refuses_to_turn_b2_off_again():
    with pytest.raises(ValueError):
        active_block_weights_v3(("b2",))


def test_v3_has_no_weight_renormalisation_for_other_blocks():
    with pytest.raises(ValueError):
        active_block_weights_v3(("b3",))


def test_v2_renormalisation_is_unchanged():
    weights, flags = active_block_weights(("b2",))
    assert weights["b1"] == pytest.approx(35 / 71)
    assert weights["b3"] == pytest.approx(18 / 71)
    assert "WEIGHT_RENORM:b2" in flags


def test_ledger_paths_are_separate():
    assert ledger_path("af-v2") == "ledger/af-v2"
    assert ledger_path("af-v3") == "ledger/af-v3"
    assert_same_ledger("af-v3", "af-v3")
    with pytest.raises(ValueError):
        assert_same_ledger("af-v2", "af-v3")


def test_the_quantitative_flow_name_is_reserved():
    with pytest.raises(ValueError):
        ledger_path("af-quant-v2")
    with pytest.raises(ValueError):
        ledger_path("af-v9")


# -- 점수 --------------------------------------------------------------------

def test_v3_scores_all_five_blocks():
    scores = score_af_v3(["123456"], {"123456": full_inputs()})
    score = scores["123456"]
    assert score.rule_version == RULE_VERSION_AF_V3
    assert set(score.blocks) == {"b1", "b2", "b3", "b5", "b6"}
    assert score.score_quant is not None
    expected = 100 * (
        0.35 * (10 * 0.9 + 8 * 0.7 + 7 * 0.5 + 5 * 0.6) / 30
        + 0.29 * (8 * 0.8 + 4 * 0.6 + 7 * 0.7 + 6 * 0.5) / 25
        + 0.18 * (5 * 0.4 + 4 * 0.6 + 3 * 0.3 + 3 * 0.2) / 15
        + 0.12 * (6 * 0.5 + 4 * 0.5) / 10
        + 0.06 * (2 * 0.6 + 1 * 0.5 + 1 * 0.7 + 1 * 0.4) / 5
    )
    assert score.score_quant == pytest.approx(expected, rel=1e-6)


def test_v3_leaves_incomplete_names_out_of_the_ranking():
    partial = full_inputs(b2={"c_ratio": 0.8, "c_size": 0.6})   # 12/25 = 48%
    score = score_af_v3(["123456"], {"123456": partial})["123456"]
    assert score.score_quant is None
    assert "SCORE_INCOMPLETE" in score.missing
    assert "SCORE_INCOMPLETE:b2" in score.flags


def test_contracts_only_at_48_percent_reproduces_the_b2_blackout():
    """계약만 준비된 상태에서 켜면 유니버스 전원이 순위에서 사라진다(게이트 근거)."""

    tickers = ["000001", "000002", "000003"]
    partial = full_inputs(b2={"c_ratio": 0.9, "c_size": 0.4})
    scores = score_af_v3(tickers, {ticker: partial for ticker in tickers})
    assert all(score.score_quant is None for score in scores.values())


def test_a_pending_b2_subfactor_counts_against_the_seventy_percent_rule():
    pending = full_inputs(b2={"c_ratio": None, "c_size": None,
                             "shareholder_return": 0.7, "new_business": 0.5})
    score = score_af_v3(["123456"], {"123456": pending})["123456"]
    assert score.score_quant is None
    assert "BLOCK_SHARE:b2=0.52" in score.flags


def test_v2_still_uses_its_own_rule_version():
    scores = score_af_v2(["123456"], {"123456": full_inputs()}, absent_blocks=("b2",))
    assert scores["123456"].rule_version == RULE_VERSION == "af-v2"
    assert "b2" not in scores["123456"].blocks


# -- NA → 백분위 입력 --------------------------------------------------------

class Raw:
    def __init__(self, na, flags=()):
        self.na = na
        self.flags = tuple(flags)


def test_pending_becomes_none_and_not_applicable_removes_the_key():
    inputs, flags, applicable = b2_percentile_inputs(
        {"123456": Raw({"c_ratio": "NA:PENDING", "c_size": "NA:NO_REV"},
                       ["TTM_MISMATCH"])},
        {"123456": {"c_ratio": 0.5, "c_size": 0.5, "shareholder_return": 0.5, "new_business": 0.5}},
    )
    values = inputs["123456"]["b2"]
    assert values["c_ratio"] is None            # 적용 가능·미측정
    assert "c_size" not in values               # 적용 불가
    assert values["shareholder_return"] == 0.5
    assert "c_ratio:NA:PENDING" in flags["123456"]
    assert "c_size:NA:NO_REV" in flags["123456"]
    assert "TTM_MISMATCH" in flags["123456"]
    # c_ratio(PENDING)는 배점에 남고 c_size(적용 불가)는 빠진다 → 25-4 = 21
    assert applicable["123456"] == 21.0


def test_a_not_applicable_subfactor_shrinks_the_applicable_weight():
    _inputs, _flags, applicable = b2_percentile_inputs(
        {"123456": Raw({"c_ratio": "NA:NO_REV", "c_size": "NA:NO_REV",
                        "shareholder_return": "NA:NO_SHARES"})},
        {"123456": {"new_business": 0.5}},
    )
    assert applicable["123456"] == 6.0     # new_business만 적용 가능


def test_nobody_home_uses_the_percentile_of_zero():
    inputs, _flags, _applicable = b2_percentile_inputs(
        {"123456": Raw({"c_ratio": "NA:NO_NOBODY", "c_size": "NA:NO_NOBODY"})},
        {"123456": {"c_ratio": 0.0, "c_size": 0.0}},
    )
    assert inputs["123456"]["b2"]["c_ratio"] == 0.0
