"""Fixture determinism and the evidence modules that sit around the pipeline."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from alpha_finder.evidence import EvidenceError, build_assessment, coverage, latest_assessments
from alpha_finder.fixtures import (
    EXPECTED_MEMBERS_AT_T0,
    T0,
    add_future_data,
    build_full_fixture,
)
from alpha_finder.pit import PITViolation
from alpha_finder.recommendations import Recommendation, RecommendationLedger, LedgerError
from alpha_finder.schema import KST
from alpha_finder.tracking import hypothesis_status, track


def test_fixture_is_deterministic():
    a = build_full_fixture("a")
    b = build_full_fixture("b")
    assert a.fingerprint(T0) == b.fingerprint(T0)
    assert a.audit(T0).records == b.audit(T0).records


def test_fixture_has_exactly_one_company_per_exclusion(store):
    from alpha_finder.universe import build_universe

    universe = build_universe(store, T0)
    assert universe.tickers == EXPECTED_MEMBERS_AT_T0


def test_ai_assessment_with_future_evidence_is_refused(store):
    with pytest.raises(EvidenceError):
        build_assessment(store, T0, "100002", 80.0, ("FIX-FUTURE-2",), "미래 공시 인용",
                         model_version="ai-test-v1")


def test_ai_assessment_carries_evidence_ids(store):
    record = build_assessment(store, T0, "100001", 74.0, ("FIX-2026-1101",),
                              "수주 근거", model_version="ai-test-v1")
    assert record.evidence_doc_ids == ("FIX-2026-1101",)
    assert record.model_version == "ai-test-v1"


def test_ai_coverage_is_measurable(store):
    assessments = latest_assessments(store, T0)
    stats = coverage(EXPECTED_MEMBERS_AT_T0, assessments)
    assert stats["universe"] == 6
    assert stats["ai_scored"] == 4
    assert 0 < stats["ai_coverage"] < 1


def test_recommendation_ledger_is_append_only(tmp_path):
    ledger = RecommendationLedger(tmp_path / "recs.jsonl")
    rec = Recommendation(
        rec_id="20261130T1800-100001-NEW", as_of=T0, ticker="100001", name="합성소재",
        status="NEW", hypothesis="수주 인식", snapshot_sha256="b" * 64,
        score_quant=72.0, score_ai=78.0, score_total=74.4,
        evidence=("FIX-2026-1101",),
    )
    ledger.append(rec)
    with pytest.raises(LedgerError):
        ledger.append(rec)
    reloaded = RecommendationLedger(tmp_path / "recs.jsonl")
    assert reloaded.rows()[0].ticker == "100001"
    dropped = Recommendation(
        rec_id="20261201T1800-100001-DROPPED", as_of=datetime(2026, 12, 1, 18, 0, tzinfo=KST),
        ticker="100001", name="합성소재", status="DROPPED", hypothesis="수주 인식",
        snapshot_sha256="c" * 64, score_quant=70.0, score_ai=None, score_total=70.0,
        reason="계약 해지 공시",
    )
    reloaded.append(dropped)
    assert reloaded.status_of("100001", datetime(2026, 12, 2, 18, 0, tzinfo=KST)) == "DROPPED"
    assert reloaded.open_positions() == ()


def test_dropped_recommendation_needs_a_reason():
    with pytest.raises(LedgerError):
        Recommendation(
            rec_id="x", as_of=T0, ticker="100001", name="합성소재", status="DROPPED",
            hypothesis="h", snapshot_sha256="", score_quant=0.0, score_ai=None,
            score_total=0.0,
        )


def test_tracking_returns_none_until_the_horizon_exists(store):
    early = datetime(2026, 11, 25, 18, 0, tzinfo=KST)
    result = track(store, "100001", early, horizons=(5, 20, 60))
    assert result.horizons[20] is None
    assert "INSUFFICIENT_HISTORY:20" in result.flags
    assert hypothesis_status(result, horizon=20) == "PENDING"


def test_tracking_labels_after_future_data_arrives(store):
    after = store.clone()
    add_future_data(after, T0)
    result = track(after, "100001", T0, horizons=(5,))
    assert result.horizons[5] is not None
    assert result.entry_date == date(2026, 11, 30)
    assert hypothesis_status(result, horizon=5) in ("INTACT", "WEAK", "BROKEN")
