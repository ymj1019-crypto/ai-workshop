"""주간 리포트 v2 — PROVISIONAL 머리말·게이트 우회 차단·3종 기준일·촉매 태그.

예시는 전부 합성 더미다(실제 종목·추천·함정 꼬리표 없음).
"""

from __future__ import annotations

import json

import pytest

from alpha_finder.catalysts import CATALYST_LABELS, catalyst_tags, Catalyst
from alpha_finder.report import (
    ALLOCATION_NOTICE,
    AS_OF_FIELDS,
    NEW_CANDIDATE_GATE,
    PROVISIONAL_MODE,
    REPORT_RULE_VERSION,
    ReportError,
    build_weekly,
    data_as_of,
    is_provisional,
    representative_as_of,
    validate_weekly,
    weekly_metadata,
    write_report,
)

AS_OF = "2026-11-30T18:00:00+09:00"


def candidate(ticker: str = "100001", score=70.0, **overrides):
    data = dict(
        ticker=ticker,
        name=f"합성{ticker}",
        hypothesis="수주가 매출로 인식될 것",
        earnings_or_orders="수주 더미 공시",
        valuation_vs_price="PER 8.2, 업종 중위 11.4",
        risks="유상증자 가능성",
        score_total=score,
        rank_change="신규",
        evidence=["FIX-2026-1101"],
        catalysts=[
            {"tag": "ORDER_WIN", "label": "수주", "evidence": ["FIX-2026-1101"],
             "hypothesis": "수주 공시가 매출로 인식될 것"},
            {"tag": "VALUATION_GAP", "label": "가치 갭", "evidence": ["valuation:pbr"],
             "hypothesis": "업종 PBR 대비 할인"},
        ],
        trap_warnings=["QF_W_DEBT_ELEVATED"],
        missing_or_flags=["SUE_INSUFFICIENT_HISTORY", "QF_INPUT_MISSING:DEBT_RATIO"],
    )
    data.update(overrides)
    return data


def provisional_payload(candidates=None, focus=None, **overrides):
    cands = [candidate()] if candidates is None else candidates
    payload = {
        "week": "2026-W49",
        "as_of": AS_OF,
        "as_of_price": "2026-11-30T15:30:00+09:00",
        "as_of_disclosure": "2026-11-29T18:00:00+09:00",
        "as_of_financial": "2026-11-14T00:00:00+09:00",
        "mode": PROVISIONAL_MODE,
        "allocatable": False,
        "g0_passed": False,
        "snapshot_sha256": "b" * 64,
        "rule_version": "af-v3",
        "gate": NEW_CANDIDATE_GATE,
        "universe": {
            "members": 6, "excluded": 4, "label": "hypothesis-v0", "config_fingerprint": "abc123",
            "funnel": {"universe": 6, "MARCAP_LOW": 2, "ADV_LOW": 1, "TRADING_HALT": 1},
        },
        "new_candidates": cands,
        "focus": cands[:3] if focus is None else focus,
        "rank_changes": [],
        "data_gaps": [],
    }
    payload.update(overrides)
    return payload


def legacy_payload(candidates=None):
    cands = [candidate()] if candidates is None else candidates
    return {
        "week": "2026-W49",
        "as_of": AS_OF,
        "snapshot_sha256": "a" * 64,
        "rule_version": "af-rank-v1",
        "gate": NEW_CANDIDATE_GATE,
        "universe": {"members": 6, "excluded": 10, "label": "hypothesis-v0",
                     "config_fingerprint": "abc123"},
        "new_candidates": cands,
        "focus": cands[:3],
        "rank_changes": [],
        "data_gaps": [],
    }


# ---------------------------------------------------------------------------
# PROVISIONAL 머리말 · 기계 판독 필드
# ---------------------------------------------------------------------------

def test_provisional_header_and_allocation_notice():
    text = build_weekly(provisional_payload())
    assert "상태: **PROVISIONAL**" in text
    assert ALLOCATION_NOTICE in text            # "자본 배정·주문 입력 아님"
    assert "규칙 버전: af-v3" in text
    assert is_provisional(provisional_payload())
    assert not is_provisional(legacy_payload())


def test_machine_readable_metadata_marks_provisional_and_non_allocatable():
    meta = weekly_metadata(provisional_payload())
    assert meta["mode"] == PROVISIONAL_MODE
    assert meta["provisional"] is True
    assert meta["allocatable"] is False
    assert meta["g0_passed"] is False
    assert meta["allocation_notice"] == ALLOCATION_NOTICE
    assert meta["rule_version"] == "af-v3"
    assert meta["gate_applies_to_focus"] is True
    assert meta["include_reason_bypass"] is False


def test_a_provisional_report_cannot_claim_to_be_allocatable():
    bad = provisional_payload(allocatable=True)
    with pytest.raises(ReportError):
        validate_weekly(bad)
    bad_g0 = provisional_payload(g0_passed=True)
    with pytest.raises(ReportError):
        validate_weekly(bad_g0)


def test_a_provisional_payload_without_allocatable_keys_still_reads_false():
    payload = provisional_payload()
    payload.pop("allocatable")
    payload.pop("g0_passed")
    meta = weekly_metadata(payload)
    assert meta["allocatable"] is False and meta["g0_passed"] is False


# ---------------------------------------------------------------------------
# 게이트 — PROVISIONAL 에서는 우회도 비숫자 통과도 없다
# ---------------------------------------------------------------------------

def test_include_reason_cannot_bypass_the_gate_in_provisional_mode():
    low = candidate("100002", 52.0, include_reason="전략 검토용 수동 포함")
    text = build_weekly(provisional_payload(candidates=[low], focus=[]))
    assert "신규 상승 후보 (0종목)" in text
    assert "기준 미달로 제외: 1건" in text
    assert "PROVISIONAL: include_reason 우회 불허" in text


def test_legacy_mode_without_mode_keeps_the_old_include_reason_override():
    low = candidate("100002", 52.0, include_reason="전략 검토용 수동 포함")
    text = build_weekly(legacy_payload([low]))
    assert "신규 상승 후보 (1종목)" in text


@pytest.mark.parametrize("bad_score", [None, "N/A", "abc", float("nan"), True])
def test_a_missing_or_non_numeric_score_is_dropped_in_provisional_mode(bad_score):
    bad = candidate("100003", bad_score)
    text = build_weekly(provisional_payload(candidates=[bad], focus=[]))
    assert "신규 상승 후보 (0종목)" in text
    assert "점수 없음" in text


def test_focus_gets_the_same_gate_in_provisional_mode():
    high = candidate("100001", 72.0)
    low = candidate("100002", 55.0)                     # 60 미만
    payload = provisional_payload(candidates=[high, low], focus=[high, low])
    text = build_weekly(payload)
    assert "## 2. 집중 추적 후보 (1종목)" in text
    seq = text.split("## 2. 집중 추적 후보")[1].split("## 3.")[0]
    assert "합성100001" in seq and "합성100002" not in seq


def test_legacy_focus_is_not_gated():
    high = candidate("100001", 72.0)
    low = candidate("100002", 55.0)
    payload = legacy_payload([high, low])
    payload["focus"] = [high, low]
    text = build_weekly(payload)
    assert "## 2. 집중 추적 후보 (2종목)" in text
    seq = text.split("## 2. 집중 추적 후보")[1].split("## 3.")[0]
    assert "합성100001" in seq and "합성100002" in seq


# ---------------------------------------------------------------------------
# 데이터 기준일 3종
# ---------------------------------------------------------------------------

def test_three_as_of_fields_are_printed_with_the_oldest_as_representative():
    payload = provisional_payload()
    assert data_as_of(payload) == {
        "as_of_price": "2026-11-30T15:30:00+09:00",
        "as_of_disclosure": "2026-11-29T18:00:00+09:00",
        "as_of_financial": "2026-11-14T00:00:00+09:00",
    }
    assert representative_as_of(payload) == "2026-11-14T00:00:00+09:00"
    text = build_weekly(payload)
    assert "시세: 2026-11-30T15:30:00+09:00" in text
    assert "공시: 2026-11-29T18:00:00+09:00" in text
    assert "재무: 2026-11-14T00:00:00+09:00" in text
    assert "대표 기준일(가장 오래된 시점): 2026-11-14T00:00:00+09:00" in text


def test_partial_as_of_fields_warn_and_fall_back_to_single_as_of():
    payload = provisional_payload()
    payload.pop("as_of_disclosure")
    warnings = validate_weekly(payload)
    assert any("데이터 기준일 일부 누락" in w and "as_of_disclosure" in w for w in warnings)
    assert representative_as_of(payload) == AS_OF
    assert "데이터 기준일 —" not in build_weekly(payload)  # 3종 다 있을 때만 표시


def test_a_broken_as_of_date_is_warned_not_guessed():
    payload = provisional_payload(as_of_financial="not-a-date")
    warnings = validate_weekly(payload)
    assert any("데이터 기준일 형식 오류" in w and "as_of_financial" in w for w in warnings)


def test_legacy_single_as_of_payload_is_unchanged():
    payload = legacy_payload()
    assert representative_as_of(payload) == AS_OF
    text = build_weekly(payload)
    assert f"> 기준 시점(as_of): {AS_OF} · 규칙 버전: af-rank-v1" in text
    assert "상태: **PROVISIONAL**" not in text
    assert "데이터 기준일 —" not in text


# ---------------------------------------------------------------------------
# 촉매 태그 · 근거 공시 · 함정 경고 · 결측 표시 · 유니버스 탈락 사유
# ---------------------------------------------------------------------------

def test_candidate_block_lists_catalysts_evidence_trap_warnings_and_gaps():
    text = build_weekly(provisional_payload())
    assert "- **촉매 태그**: `ORDER_WIN` 수주 — 수주 공시가 매출로 인식될 것" in text
    assert "`VALUATION_GAP` 가치 갭" in text
    assert "- **근거 공시**: FIX-2026-1101, valuation:pbr" in text
    assert "- **함정 경고**: QF_W_DEBT_ELEVATED" in text
    assert "- **결측·표시**: SUE_INSUFFICIENT_HISTORY, QF_INPUT_MISSING:DEBT_RATIO" in text


def test_a_candidate_without_catalysts_says_none_instead_of_inventing_one():
    bare = candidate("100004", 71.0, catalysts=[], trap_warnings=[], missing_or_flags=[])
    text = build_weekly(provisional_payload(candidates=[bare], focus=[]))
    assert "- **촉매 태그**: 없음" in text
    assert "- **근거 공시**: 없음" in text
    assert "- **함정 경고**: 없음" in text
    assert "- **결측·표시**: 없음" in text


def test_universe_funnel_counts_are_printed_by_reason():
    text = build_weekly(provisional_payload())
    assert "유니버스 탈락 사유별 건수" in text
    assert "MARCAP_LOW 2건" in text
    assert "ADV_LOW 1건" in text and "TRADING_HALT 1건" in text
    assert "universe 6건" not in text


def test_catalyst_tags_carry_label_evidence_and_strength():
    t = catalyst_tags([
        Catalyst("ORDER_WIN", "100001", catalyst_time(), 0.42, ("FIX-1",), "수주 가설"),
    ])
    assert t == [{
        "tag": "ORDER_WIN",
        "label": CATALYST_LABELS["ORDER_WIN"],
        "evidence": ["FIX-1"],
        "hypothesis": "수주 가설",
        "strength": 0.42,
    }]


def catalyst_time():
    from datetime import datetime

    from alpha_finder.schema import KST

    return datetime(2026, 11, 30, 18, 0, tzinfo=KST)


# ---------------------------------------------------------------------------
# 파일 산출 — 기계 판독 meta 동반
# ---------------------------------------------------------------------------

def test_write_report_writes_a_meta_json_next_to_the_provisional_weekly(tmp_path):
    result = write_report(provisional_payload(), "weekly", tmp_path)
    assert result.path.exists()
    meta_path = result.path.with_suffix(".meta.json")
    assert meta_path.exists()
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["mode"] == PROVISIONAL_MODE
    assert meta["allocatable"] is False and meta["g0_passed"] is False
    assert meta["representative_as_of"] == "2026-11-14T00:00:00+09:00"
    assert set(AS_OF_FIELDS) <= set(meta)


def test_legacy_weekly_write_has_no_meta_sidecar(tmp_path):
    result = write_report(legacy_payload(), "weekly", tmp_path)
    assert not result.path.with_suffix(".meta.json").exists()
