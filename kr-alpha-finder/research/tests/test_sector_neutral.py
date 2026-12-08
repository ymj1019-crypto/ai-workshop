"""업종중립 백분위(neu)와 PIT 업종 태그 — 사전 고定的 w_s·n_s<5 규칙."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from alpha_finder.sector import (
    NEU_K,
    NEU_MIN_GROUP,
    SECTOR_STALE_DAYS,
    neu_percentiles,
    percentile_ranks,
    sector_coverage,
    sector_map_at,
    tag_at,
)

KST = timezone(timedelta(hours=9))


# -- 백분위 ------------------------------------------------------------------

def test_a_single_observation_has_no_percentile():
    assert percentile_ranks({"A": 1.0}) == {"A": None}


def test_ties_share_the_average_rank():
    ranks = percentile_ranks({"A": 1.0, "B": 2.0, "C": 2.0, "D": 3.0})
    assert ranks["B"] == ranks["C"]
    assert ranks["A"] == 0.0 and ranks["D"] == 1.0


def test_missing_values_stay_missing():
    assert percentile_ranks({"A": 1.0, "B": None})["B"] is None


# -- neu --------------------------------------------------------------------

SECTORS = {
    "s1": "SEMI", "s2": "SEMI", "s3": "SEMI", "s4": "SEMI", "s5": "SEMI", "s6": "SEMI",
    "t1": "FOOD", "t2": "FOOD", "t3": "FOOD", "t4": "FOOD",
}
VALUES = {
    "s1": 1.0, "s2": 2.0, "s3": 3.0, "s4": 4.0, "s5": 5.0, "s6": 6.0,
    "t1": 10.0, "t2": 11.0, "t3": 12.0, "t4": 13.0,
}


def test_neu_mixes_sector_and_global_percentiles_with_the_registered_weight():
    neu = neu_percentiles(VALUES, SECTORS)
    # s3: 전체 2/9, 업종 2/5, n_s=6 → w_s = 6/(6+10)
    w_s = 6 / (6 + NEU_K)
    expected = w_s * (2 / 5) + (1 - w_s) * (2 / 9)
    assert neu["s3"] == pytest.approx(expected)


def test_a_small_sector_falls_back_to_the_global_percentile():
    neu = neu_percentiles(VALUES, SECTORS)
    # FOOD는 4종목 < 5 → 전체 백분위만: 10.0은 6/9
    assert neu["t1"] == pytest.approx(6 / 9)


def test_untagged_tickers_use_the_global_percentile():
    neu = neu_percentiles(VALUES, {**SECTORS, "s3": None})
    assert neu["s3"] == pytest.approx(2 / 9)


def test_the_minimum_group_size_is_the_documented_five():
    assert NEU_MIN_GROUP == 5
    assert NEU_K == 10.0


def test_lower_is_better_reverses_the_rank():
    neu = neu_percentiles(VALUES, {}, higher_is_better=False)
    assert neu["s1"] == pytest.approx(1.0)
    assert neu["t4"] == pytest.approx(0.0)


def test_sector_neutral_does_not_renormalise_the_global_rank_by_sector_size():
    """업종 수가 점수를 바꾸면 안 된다 — neu는 0~1 범위를 유지한다."""

    neu = neu_percentiles(VALUES, SECTORS)
    assert all(0.0 <= value <= 1.0 for value in neu.values() if value is not None)


# -- 태그 조회 ---------------------------------------------------------------

def row(*, ticker="123456", available="2024-03-21T00:00:00+09:00", valid_from="2024-03-21",
        valid_to="", code="SEMI", basis="KRX", status="PARSED"):
    return {
        "ticker": ticker, "sector_code": code, "sector_name": "반도체",
        "sector_basis": basis, "tag_available_at": available,
        "valid_from": valid_from, "valid_to": valid_to, "tag_status": status,
    }


def test_a_tag_is_not_visible_before_its_available_at():
    rows = [row()]
    view, flags = tag_at(rows, "123456", datetime(2024, 3, 20, 23, 0, tzinfo=KST))
    assert view is None and flags == ("SECTOR_UNKNOWN",)


def test_a_tag_is_visible_right_after_midnight_of_the_next_day():
    rows = [row()]
    view, _flags = tag_at(rows, "123456", datetime(2024, 3, 21, 0, 30, tzinfo=KST))
    assert view is not None and view.sector_code == "SEMI"


def test_valid_to_closes_the_window():
    rows = [row(valid_to="2024-06-30")]
    view, _ = tag_at(rows, "123456", datetime(2024, 7, 1, tzinfo=KST))
    assert view is None


def test_stale_is_reported_after_a_year():
    rows = [row()]
    _view, flags = tag_at(rows, "123456",
                          datetime(2024, 3, 21, tzinfo=KST) + timedelta(days=SECTOR_STALE_DAYS + 1))
    assert "SECTOR_STALE" in flags


def test_delisting_stale_status_is_carried():
    rows = [row(status="STALE")]
    _view, flags = tag_at(rows, "123456", datetime(2024, 4, 1, tzinfo=KST))
    assert "SECTOR_STALE_AT_DELISTING" in flags


def test_unclassified_tag_is_flagged():
    rows = [row(code="", status="UNCLASSIFIED")]
    _view, flags = tag_at(rows, "123456", datetime(2024, 4, 1, tzinfo=KST))
    assert "SECTOR_UNCLASSIFIED" in flags


def test_sector_map_at_returns_none_for_unknown_names():
    mapping = sector_map_at([row()], ["123456", "999999"], datetime(2024, 4, 1, tzinfo=KST))
    assert mapping == {"123456": "SEMI", "999999": None}


# -- 결측·열화 보고 ----------------------------------------------------------

def test_coverage_reports_basis_stale_ratio_and_unknown_count():
    rows = [row(), row(ticker="654321", basis="KSIC_MAJOR", code="KSIC:C")]
    coverage = sector_coverage(rows, ["123456", "654321", "999999"], datetime(2024, 4, 1, tzinfo=KST))
    assert coverage.tagged == 2 and coverage.unknown == 1
    assert coverage.basis == "KSIC_MAJOR"          # 하나라도 대체면 보수적으로 표기
    assert coverage.required_columns()["SECTOR_UNKNOWN"] == 1
    assert "SECTOR_BASIS_KSIC_MAJOR" in coverage.flags


def test_stale_ratio_denominator_is_the_tagged_count():
    old = row(available="2023-03-21T00:00:00+09:00", valid_from="2023-03-21")
    coverage = sector_coverage([old], ["123456", "999999"], datetime(2024, 6, 1, tzinfo=KST))
    assert coverage.tagged == 1 and coverage.stale == 1
    assert coverage.stale_ratio == 1.0
