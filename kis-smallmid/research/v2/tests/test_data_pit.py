"""Data pipeline and PIT contract (target: 20+)."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from conftest import bar_frame, make_rows
from v2.data_loader import (KST, PIT_FIELDS, YearlyParquetStore, build_pit, frame_hash,
                            quality_report, raw_version, session_close_ts, source_hash,
                            valid_bar_mask, verify_schema)
from v2.data_loader import load_marcap_year


# -- schema ---------------------------------------------------------------
def test_pit_has_exactly_21_fields(pit_one):
    assert len(PIT_FIELDS) == 21
    assert set(PIT_FIELDS) <= set(pit_one.columns)


@pytest.mark.parametrize("field", PIT_FIELDS)
def test_every_field_present_and_non_null(pit_one, field):
    assert field in pit_one.columns
    if field in ("listing_date", "delisting_date", "tag_available_at"):
        return                       # legitimately unknown without a master snapshot
    assert pit_one[field].notna().all()


def test_available_at_is_after_the_session_close(pit_one):
    ts = pd.to_datetime(pit_one["available_at"]).iloc[0]
    assert ts.hour == 15 and ts.minute == 30
    assert ts.date() == pit_one["session_date"].iloc[0]


def test_session_close_is_timezone_aware_kst():
    ts = session_close_ts(date(2024, 3, 5))
    assert ts.tzinfo is not None
    assert ts.utcoffset() == timedelta(hours=9)


def test_schema_verifier_flags_a_missing_field(pit_one):
    broken = pit_one.drop(columns=["available_at"])
    assert any("missing fields" in e for e in verify_schema(broken))


def test_schema_verifier_flags_null_available_at(pit_one):
    broken = pit_one.copy()
    broken.loc[0, "available_at"] = None
    assert "null available_at" in verify_schema(broken)


def test_schema_verifier_flags_duplicate_rows(pit_one):
    dup = pd.concat([pit_one, pit_one], ignore_index=True)
    assert any("duplicate" in e for e in verify_schema(dup))


def test_schema_verifier_flags_short_code(pit_one):
    bad = pit_one.copy()
    bad.loc[0, "code"] = "12345"
    assert any("6-digit" in e for e in verify_schema(bad))


def test_schema_verifier_flags_missing_data_version(pit_one):
    bad = pit_one.copy()
    bad["data_version"] = ""
    assert "missing data_version" in verify_schema(bad)


# -- bar validity ---------------------------------------------------------
@pytest.mark.parametrize("row,valid", [
    (dict(Open=100, High=110, Low=90, Close=105, Volume=10), True),
    (dict(Open=100, High=95, Low=90, Close=105, Volume=10), False),   # high below close
    (dict(Open=100, High=110, Low=101, Close=105, Volume=10), False),  # low above open
    (dict(Open=0, High=110, Low=90, Close=105, Volume=10), False),    # zero open
    (dict(Open=100, High=110, Low=90, Close=105, Volume=0), False),   # no trading
], ids=["ok", "high<close", "low>open", "zero-open", "zero-volume"])
def test_valid_bar_rules(row, valid):
    df = make_rows(row)
    assert bool(valid_bar_mask(df).iloc[0]) is valid


def test_build_pit_marks_invalid_rows(pit_one):
    df = make_rows(dict(Volume=0))
    pit = build_pit(df, source_version="T")
    assert pit["valid_bar"].iloc[0] == False  # noqa: E712


def test_build_pit_carries_listing_and_delisting_dates():
    df = make_rows(dict(ListingDate=date(2010, 1, 4), DelistingDate=date(2024, 6, 1)))
    pit = build_pit(df, source_version="T")
    assert pit["listing_date"].iloc[0] == date(2010, 1, 4)
    assert pit["delisting_date"].iloc[0] == date(2024, 6, 1)


def test_build_pit_flags_admin_window():
    df = make_rows(dict(ArrantEnforceDate=date(2024, 1, 1), ArrantEndDate=date(2024, 2, 1)))
    pit = build_pit(df, source_version="T")
    assert bool(pit["admin_flag"].iloc[0]) is True


def test_tag_available_at_is_recorded():
    desc = pd.DataFrame({"Code": ["000001"], "Industry": ["소프트웨어 개발업"],
                         "Products": ["SI"], "ListingDate": [date(2010, 1, 4)]})
    df = make_rows()
    pit = build_pit(df, desc=desc, tagger=lambda i, p: "SFT", tag_as_of=date(2026, 11, 30),
                    source_version="T")
    assert pit["sector_tag"].iloc[0] == "SFT"
    assert pd.Timestamp(pit["tag_available_at"].iloc[0]).date() == date(2026, 11, 30)


# -- hashes ---------------------------------------------------------------
def test_frame_hash_ignores_row_order(pit_one):
    shuffled = pit_one.sample(frac=1.0, random_state=1).reset_index(drop=True)
    assert frame_hash(pit_one) == frame_hash(shuffled)


def test_frame_hash_changes_with_content(pit_one):
    other = pit_one.copy()
    other.loc[0, "close"] = float(other.loc[0, "close"]) + 1
    assert frame_hash(pit_one) != frame_hash(other)


def test_raw_version_is_stable_and_order_free():
    a = make_rows(dict(Code="000001"), dict(Code="000002"))
    b = a.iloc[::-1].reset_index(drop=True)
    assert raw_version(a) == raw_version(b)


def test_source_hash_uses_file_bytes(tmp_path):
    p1 = tmp_path / "a.csv"
    p2 = tmp_path / "b.csv"
    p1.write_text("x")
    p2.write_text("x")
    assert source_hash([p1]) != source_hash([p2])      # name is part of the snapshot


# -- quality report -------------------------------------------------------
def test_quality_report_counts_rows_and_codes(pit_one):
    q = quality_report(pit_one)
    assert q.rows == 1 and q.codes == 1 and q.sessions == 1


def test_quality_report_warns_when_delisting_is_absent(pit_one):
    q = quality_report(pit_one)
    assert any("SURVIVORSHIP" in w for w in q.warnings)


def test_quality_report_warns_on_tag_lookahead():
    desc = pd.DataFrame({"Code": ["000001"], "Industry": ["소프트웨어"], "Products": [""],
                         "ListingDate": [date(2010, 1, 4)]})
    pit = build_pit(make_rows(), desc=desc, tagger=lambda i, p: "SFT",
                    tag_as_of=date(2026, 11, 30), source_version="T")
    q = quality_report(pit)
    assert any("TAG_LOOKAHEAD" in w for w in q.warnings)


def test_g0_gate_fails_on_short_history(pit_one):
    ok, reasons = quality_report(pit_one).gate_g0_ok()
    assert not ok and any("sessions" in r for r in reasons)


def test_g0_gate_fails_when_schema_is_broken(pit_one):
    ok, reasons = quality_report(pit_one.drop(columns=["adj_factor"])).gate_g0_ok()
    assert not ok


# -- yearly store ---------------------------------------------------------
def test_yearly_store_lists_and_streams(tmp_path):
    df = bar_frame([100, 101, 102, 103, 104])
    df["Date"] = pd.to_datetime(df["Date"])
    df.to_parquet(tmp_path / "marcap-2024.parquet", index=False)
    store = YearlyParquetStore(tmp_path)
    assert store.years() == [2024]
    assert len(store.frame(2024)) == 5
    store.release()
    assert store._cache is None


def test_missing_marcap_file_is_a_data_error(tmp_path):
    from v2.errors import DataUnavailable
    with pytest.raises(DataUnavailable):
        load_marcap_year(tmp_path / "nope.parquet")
