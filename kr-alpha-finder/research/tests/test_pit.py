"""``as_of(t)`` is the only read path, and contamination raises."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from alpha_finder.pit import (
    AppendOnlyViolation,
    DuplicateRecord,
    PITViolation,
    PitStore,
    assert_pit,
    split_at,
)
from alpha_finder.schema import KST, PriceBar
from alpha_finder.fixtures import T0


def bar(day: date, close: float = 100.0, **overrides) -> PriceBar:
    as_of = datetime.combine(day, datetime.min.time(), KST).replace(hour=15, minute=30)
    base = dict(
        ticker="100001", data_date=day, published_at=day, as_of=as_of,
        source=f"KRX:bar:{day.isoformat()}", first_collected_at=as_of,
        revisions=(), model_version="test-v1", close=close, volume=1, amount=close,
    )
    base.update(overrides)
    return PriceBar(**base)


def test_as_of_returns_only_knowable_records():
    store = PitStore()
    early = bar(date(2026, 11, 27), 100.0)
    late = bar(date(2026, 11, 30), 110.0)
    store.extend([early, late])
    rows = store.as_of(datetime(2026, 11, 27, 16, 0, tzinfo=KST))
    assert [r.data_date for r in rows] == [date(2026, 11, 27)]
    rows = store.as_of(T0)
    assert [r.data_date for r in rows] == [date(2026, 11, 27), date(2026, 11, 30)]


def test_same_day_before_close_is_not_knowable():
    store = PitStore()
    store.append(bar(date(2026, 11, 30)))
    assert store.as_of(datetime(2026, 11, 30, 15, 0, tzinfo=KST)) == ()


def test_correction_is_invisible_until_its_own_as_of():
    store = PitStore()
    original = bar(date(2026, 11, 27), 100.0)
    store.append(original)
    fixed_as_of = datetime(2026, 11, 29, 18, 0, tzinfo=KST)
    corrected = original.corrected(
        published_at=date(2026, 11, 29), as_of=fixed_as_of, source="KRX:fix:1",
        reason="정정", changes=(("close", 100.0, 105.0),), close=105.0,
    )
    store.append(corrected)
    at_t = store.as_of(datetime(2026, 11, 28, 18, 0, tzinfo=KST))
    assert len(at_t) == 1 and at_t[0].close == 100.0 and at_t[0].revision_seq == 0
    after = store.as_of(datetime(2026, 11, 30, 18, 0, tzinfo=KST))
    assert len(after) == 1 and after[0].close == 105.0 and after[0].revision_seq == 1


def test_append_only_refuses_skipped_revision():
    store = PitStore()
    original = bar(date(2026, 11, 27))
    store.append(original)
    once = original.corrected(
        published_at=date(2026, 11, 29), as_of=datetime(2026, 11, 29, 18, 0, tzinfo=KST),
        source="KRX:fix:1", reason="정정", changes=(("close", 100.0, 101.0),), close=101.0,
    )
    twice = once.corrected(
        published_at=date(2026, 11, 30), as_of=datetime(2026, 11, 30, 18, 0, tzinfo=KST),
        source="KRX:fix:2", reason="재정정", changes=(("close", 101.0, 102.0),), close=102.0,
    )
    # seq 2 arrives while only seq 0 is stored: history would have a hole
    with pytest.raises(AppendOnlyViolation):
        store.append(twice)


def test_two_versions_with_the_same_sequence_are_refused():
    store = PitStore()
    original = bar(date(2026, 11, 27))
    store.append(original)
    once = original.corrected(
        published_at=date(2026, 11, 29), as_of=datetime(2026, 11, 29, 18, 0, tzinfo=KST),
        source="KRX:fix:1", reason="정정", changes=(("close", 100.0, 101.0),), close=101.0,
    )
    store.append(once)
    competing = original.corrected(
        published_at=date(2026, 11, 29), as_of=datetime(2026, 11, 29, 19, 0, tzinfo=KST),
        source="KRX:fix:9", reason="다른 정정", changes=(("close", 100.0, 99.0),), close=99.0,
    )
    with pytest.raises(DuplicateRecord):
        store.append(competing)


def test_append_only_refuses_backwards_as_of():
    store = PitStore()
    original = bar(date(2026, 11, 27))
    store.append(original)
    corrected = original.corrected(
        published_at=date(2026, 11, 26), as_of=datetime(2026, 11, 26, 18, 0, tzinfo=KST),
        source="KRX:fix:1", reason="정정", close=99.0,
    )
    with pytest.raises((AppendOnlyViolation, ValueError)):
        store.append(corrected)


def test_duplicate_append_is_refused():
    store = PitStore()
    record = bar(date(2026, 11, 27))
    store.append(record)
    with pytest.raises(DuplicateRecord):
        store.append(record)


def test_assert_pit_names_offenders():
    store = PitStore()
    store.append(bar(date(2026, 11, 30)))
    rows = store.records
    with pytest.raises(PITViolation) as exc:
        assert_pit(rows, datetime(2026, 11, 28, 18, 0, tzinfo=KST))
    assert "100001" in str(exc.value)


def test_as_of_requires_aware_timestamp():
    with pytest.raises(PITViolation):
        PitStore().as_of(datetime(2026, 11, 30))


def test_audit_counts_by_table(store):
    audit = store.audit(T0)
    assert audit.tables["price"] > 0
    assert audit.tables["fundamental"] > 0
    assert audit.latest_as_of <= T0


def test_fingerprint_changes_only_with_knowable_content(store):
    clone = store.clone()
    fp_before = store.fingerprint(T0)
    assert clone.fingerprint(T0) == fp_before
    from alpha_finder.fixtures import add_future_data

    add_future_data(clone, T0)
    # future data is stored, the t-fingerprint does not move
    assert clone.fingerprint(T0) == fp_before
    # but the later fingerprint does
    assert clone.fingerprint(datetime(2026, 12, 10, 18, 0, tzinfo=KST)) != fp_before


def test_split_at_separates_future():
    store = PitStore()
    store.extend([bar(date(2026, 11, 27)), bar(date(2026, 11, 30))])
    knowable, future = split_at(store.records, datetime(2026, 11, 28, 18, 0, tzinfo=KST))
    assert len(knowable) == 1 and len(future) == 1


def test_leak_report_names_the_field(store):
    clone = store.clone()
    target = [r for r in store.records if isinstance(r, PriceBar) and r.ticker == "100001"][-1]
    fixed = target.corrected(
        published_at=target.published_at, as_of=datetime(2026, 11, 30, 17, 0, tzinfo=KST),
        source="KRX:fix:2", reason="정정", changes=(("close", target.close, target.close * 1.01),),
        close=target.close * 1.01,
    )
    clone.append(fixed)
    report = store.leak_report(clone, T0)
    assert not report.is_empty
    assert "close" in report.field_counts
    assert "100001" in report.tickers
    assert "누출 의심 컬럼" in report.describe()
