"""The 8-field contract: required, typed, ordered, append-only."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from alpha_finder.schema import (
    KST,
    DisclosureRecord,
    FundamentalRecord,
    PriceBar,
    Revision,
    SchemaError,
    canonical_json,
    require_valid,
    sha256_hex,
    validate,
)


def _bar(**overrides) -> PriceBar:
    base = dict(
        ticker="100001",
        data_date=date(2026, 11, 27),
        published_at=date(2026, 11, 27),
        as_of=datetime(2026, 11, 27, 15, 30, tzinfo=KST),
        source="KRX:bar:100001:2026-11-27",
        first_collected_at=datetime(2026, 11, 27, 16, 0, tzinfo=KST),
        revisions=(),
        model_version="test-v1",
        close=12_000.0,
        volume=10_000,
        amount=120_000_000.0,
    )
    base.update(overrides)
    return PriceBar(**base)


def _codes(record) -> set:
    return {v.code for v in validate(record)}


def test_valid_record_has_no_violations():
    assert validate(_bar()) == []


def test_required_fields_are_the_eight_documented_ones():
    record = _bar()
    for name in ("ticker", "data_date", "published_at", "as_of", "source",
                 "first_collected_at", "revisions", "model_version"):
        assert hasattr(record, name), name


def test_model_version_is_mandatory():
    assert "MISSING_MODEL_VERSION" in _codes(_bar(model_version=""))
    assert "MISSING_MODEL_VERSION" in _codes(_bar(model_version="unknown"))


def test_ticker_format_is_checked():
    assert "BAD_TICKER" in _codes(_bar(ticker="12345"))
    assert "BAD_TICKER" in _codes(_bar(ticker="ABC123"))
    # namespaced ids are allowed for industry/sector rows
    assert "BAD_TICKER" not in _codes(_bar(ticker="IND:KOSPI"))


def test_source_prefix_must_be_registered():
    assert "BAD_SOURCE" in _codes(_bar(source="nohost"))
    assert "UNKNOWN_SOURCE" in _codes(_bar(source="BLOG:post-1"))


def test_as_of_must_be_timezone_aware():
    assert "NAIVE_DATETIME" in _codes(_bar(as_of=datetime(2026, 11, 27, 15, 30)))


def test_order_data_date_le_published_at_le_as_of():
    assert "ORDER" in _codes(_bar(published_at=date(2026, 11, 20)))
    assert "ORDER" in _codes(
        _bar(as_of=datetime(2026, 11, 26, 15, 30, tzinfo=KST))
    )


def test_first_collected_cannot_precede_availability():
    assert "ORDER" in _codes(
        _bar(first_collected_at=datetime(2026, 11, 27, 9, 0, tzinfo=KST))
    )


def test_revision_sequence_must_be_contiguous():
    rev = Revision(seq=2, published_at=date(2026, 11, 28),
                   as_of=datetime(2026, 11, 28, 18, 0, tzinfo=KST),
                   source="DART:FIX-1", reason="정정")
    assert "SEQ_GAP" in _codes(_bar(revisions=(rev,)))


def test_revision_cannot_go_backwards_in_time():
    rev = Revision(seq=1, published_at=date(2026, 11, 20),
                   as_of=datetime(2026, 11, 20, 18, 0, tzinfo=KST),
                   source="DART:FIX-1", reason="정정")
    assert "ORDER" in _codes(_bar(revisions=(rev,)))


def test_require_valid_raises_with_reason():
    with pytest.raises(SchemaError) as exc:
        require_valid(_bar(model_version=""))
    assert "model_version" in str(exc.value)


def test_correction_appends_history_and_keeps_original():
    bar = _bar()
    fixed = bar.corrected(
        published_at=date(2026, 11, 28),
        as_of=datetime(2026, 11, 28, 18, 0, tzinfo=KST),
        source="KRX:fix:1",
        reason="거래대금 정정",
        changes=(("amount", bar.amount, 130_000_000.0),),
        amount=130_000_000.0,
    )
    assert bar.amount == 120_000_000.0          # original untouched
    assert fixed.amount == 130_000_000.0
    assert fixed.revision_seq == 1
    assert fixed.supersedes == bar.record_id
    assert fixed.revisions[0].changes[0][0] == "amount"
    assert validate(fixed) == []


def test_ai_assessment_requires_evidence():
    from alpha_finder.schema import AiAssessment

    record = AiAssessment(
        ticker="100001", data_date=date(2026, 11, 28), published_at=date(2026, 11, 28),
        as_of=datetime(2026, 11, 28, 20, 0, tzinfo=KST), source="AI:m1",
        first_collected_at=datetime(2026, 11, 28, 20, 0, tzinfo=KST),
        revisions=(), model_version="m1", score_ai=70.0, evidence_doc_ids=(),
    )
    assert "MISSING_EVIDENCE" in _codes(record)


def test_canonical_json_is_order_independent_and_rounds_floats():
    a = {"b": 1.0000000000000002, "a": [1, 2]}
    b = {"a": [1, 2], "b": 1.0}
    assert canonical_json(a) == canonical_json(b)
    assert sha256_hex(a) == sha256_hex(b)


def test_industry_unavailable_convention():
    from alpha_finder.schema import IndustryRecord

    record = IndustryRecord(
        ticker="IND:SEMI_EXPORT", data_date=date(2026, 10, 31), published_at=date(2026, 10, 31),
        as_of=datetime(2026, 10, 31, 9, 0, tzinfo=KST), source="KOSIS:x",
        first_collected_at=datetime(2026, 10, 31, 9, 0, tzinfo=KST),
        revisions=(), model_version="v1", indicator="IND:SEMI_EXPORT",
        value=None, unavailable=True,
    )
    assert validate(record) == []
    bad = IndustryRecord(**{**record.__dict__, "unavailable": True, "value": 1.0})
    assert "CONFLICT" in _codes(bad)


def test_conservative_as_of_is_next_midnight():
    """무극이 §2.1: 시각 미상이면 다음 거래일 00:00 KST으로 늦춘다(빠르면 look-ahead)."""
    from datetime import datetime

    from alpha_finder.dart import conservative_as_of

    assert conservative_as_of(date(2026, 11, 27)) == datetime(2026, 11, 28, 0, 0, tzinfo=KST)
