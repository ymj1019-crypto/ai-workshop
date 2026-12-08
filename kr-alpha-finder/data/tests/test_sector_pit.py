"""sector_pit — 접수일 유효기간·KSIC 대분류 대체·매핑표·열화 보고."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from data.sector_pit import (
    KSIC_MAJOR,
    SECTOR_PIT_COLUMNS,
    SectorMapRow,
    SectorPitError,
    SectorTag,
    build_sector_rows,
    load_sector_map,
    map_coverage,
    map_ksic,
    neutral_unit,
    normalize_ksic,
    sector_basis_of,
    stale_ratio,
    tag_at,
)

KST = timezone(timedelta(hours=9))


def tag(
    year: int,
    *,
    rcept: date,
    ksic: str = "264",
    sector_code: str = "SEMI",
    basis: str = "KRX",
    ticker: str = "123456",
    status: str = "PARSED",
) -> SectorTag:
    return SectorTag(
        ticker=ticker, corp_code="00123456", bsns_year=year,
        fiscal_end=date(year, 12, 31), rcept_no=f"{rcept.strftime('%Y%m%d')}000123",
        rcept_dt=rcept, ksic_code=ksic, ksic_name="전자부품",
        ksic_rev="11" if year >= 2024 else "10",
        sector_code=sector_code, sector_name="반도체", sector_basis=basis,
        tag_status=status, locator="table:1/row:4",
    )


MAP_ROWS = [
    SectorMapRow("264", "전자부품 제조업", "C", "SEMI", "반도체", "HIGH", "주력"),
    SectorMapRow("26", "전자·통신장비", "C", "", "", "MEDIUM", "중분류만"),
    SectorMapRow("10", "식료품", "C", "FOOD", "음식료", "HIGH", ""),
]


# -- KSIC 정규화 -------------------------------------------------------------

def test_explicit_ksic_major_is_accepted():
    assert normalize_ksic("KSIC:C", "11") == ("C", ())


def test_a_numeric_ksic_code_does_not_reveal_its_major_here():
    major, flags = normalize_ksic("264", "10")
    assert major is None
    assert "KSIC_MAJOR_UNRESOLVED" in flags


def test_unknown_ksic_revision_is_flagged():
    _major, flags = normalize_ksic("KSIC:C", "9")
    assert "UNKNOWN_KSIC_REV:9" in flags


def test_major_letters_are_the_same_in_both_revisions():
    from data.sector_pit import KSIC_REV_CROSSWALK

    assert KSIC_REV_CROSSWALK["10"] == KSIC_REV_CROSSWALK["11"]
    assert set(KSIC_REV_CROSSWALK["11"]) == set(KSIC_MAJOR)


# -- 매핑표 ------------------------------------------------------------------

def test_longest_prefix_wins():
    mapped = map_ksic("2649", MAP_ROWS)
    assert mapped is not None and mapped.sector_code == "SEMI"
    mapped = map_ksic("269", MAP_ROWS)
    assert mapped is not None and mapped.sector_code == "KSIC:C"
    assert mapped.basis == "KSIC_MAJOR"


def test_unmapped_code_is_not_stretched_to_a_neighbour():
    assert map_ksic("551", MAP_ROWS) is None


def test_coverage_counts_only_matched_codes():
    ratio, hit, total = map_coverage(["264", "2649", "551", ""], MAP_ROWS)
    assert (hit, total) == (2, 3)
    assert ratio == pytest.approx(2 / 3)


def test_map_rows_reject_a_bad_confidence():
    with pytest.raises(SectorPitError):
        SectorMapRow("264", "전자", "C", "SEMI", "반도체", "SURE", "").row()


def test_load_sector_map_reads_csv(tmp_path):
    path = tmp_path / "map.csv"
    path.write_text(
        "ksic_code,ksic_name,ksic_major,krx_sector_code,krx_sector_name,map_confidence,map_note\n"
        "264,전자부품,C,SEMI,반도체,HIGH,주력\n",
        encoding="utf-8",
    )
    rows = load_sector_map(path)
    assert rows[0].krx_sector_code == "SEMI" and rows[0].map_confidence == "HIGH"


# -- 유효기간 ----------------------------------------------------------------

def test_valid_to_is_the_day_before_the_next_tag():
    rows = build_sector_rows([
        tag(2023, rcept=date(2023, 3, 15)),
        tag(2024, rcept=date(2024, 3, 20)),
    ])
    by_year = {r.bsns_year: r for r in rows}
    assert by_year[2023].valid_from == date(2023, 3, 16)
    assert by_year[2023].valid_to == date(2024, 3, 20)
    assert by_year[2024].valid_from == date(2024, 3, 21)
    assert by_year[2024].valid_to is None


def test_delisted_ticker_tag_ends_at_the_delisting_date():
    rows = build_sector_rows(
        [tag(2023, rcept=date(2023, 3, 15))],
        delisting_by_ticker={"123456": date(2024, 5, 10)},
    )
    assert rows[0].valid_to == date(2024, 5, 10)
    assert rows[0].tag_status == "STALE"


def test_a_tag_without_a_sector_code_is_unclassified():
    rows = build_sector_rows([tag(2024, rcept=date(2024, 3, 20), sector_code="")])
    assert rows[0].tag_status == "UNCLASSIFIED"


def test_sector_columns_are_fixed():
    rows = build_sector_rows([tag(2024, rcept=date(2024, 3, 20))])
    assert tuple(rows[0].row()) == SECTOR_PIT_COLUMNS


def test_sector_row_rejects_an_unknown_basis():
    from dataclasses import replace

    row = build_sector_rows([tag(2024, rcept=date(2024, 3, 20))])[0]
    with pytest.raises(SectorPitError):
        replace(row, sector_basis="WICS").row()


# -- 시점 조회 ----------------------------------------------------------------

def _two_tags():
    return build_sector_rows([
        tag(2023, rcept=date(2023, 3, 15), sector_code="OLD", basis="KSIC_MAJOR"),
        tag(2024, rcept=date(2024, 3, 20), sector_code="SEMI"),
    ])


def test_the_day_of_receipt_still_returns_the_old_tag():
    rows = _two_tags()
    view, _flags = tag_at(rows, "123456", datetime(2024, 3, 20, 15, 30, tzinfo=KST))
    assert view is not None and view.sector_code == "OLD"


def test_the_day_after_receipt_returns_the_new_tag():
    rows = _two_tags()
    view, _flags = tag_at(rows, "123456", datetime(2024, 3, 21, 9, 0, tzinfo=KST))
    assert view is not None and view.sector_code == "SEMI"


def test_before_any_tag_the_ticker_is_unknown():
    rows = _two_tags()
    view, flags = tag_at(rows, "123456", datetime(2023, 1, 2, tzinfo=KST))
    assert view is None and flags == ("SECTOR_UNKNOWN",)


def test_a_tag_older_than_a_year_is_flagged_stale():
    rows = build_sector_rows([tag(2024, rcept=date(2024, 3, 20))])
    _view, flags = tag_at(rows, "123456", datetime(2025, 6, 1, tzinfo=KST))
    assert "SECTOR_STALE" in flags


def test_future_reports_do_not_change_the_past_tag():
    rows = _two_tags()
    view, _ = tag_at(rows, "123456", datetime(2023, 12, 31, tzinfo=KST))
    assert view is not None and view.sector_code == "OLD"


def test_stale_ratio_uses_tagged_names_as_the_denominator():
    rows = build_sector_rows([tag(2024, rcept=date(2024, 3, 20))])
    ratio, stale, tagged = stale_ratio(
        rows, ["123456", "999999"], datetime(2025, 6, 1, tzinfo=KST)
    )
    assert (stale, tagged) == (1, 1)
    assert ratio == 1.0


def test_basis_falls_back_to_ksic_major_if_any_tag_lacks_a_krx_code():
    rows = _two_tags()
    assert sector_basis_of(rows) == "KSIC_MAJOR"
    only_krx = build_sector_rows([tag(2024, rcept=date(2024, 3, 20))])
    assert sector_basis_of(only_krx) == "KRX"


def test_neutral_unit_uses_the_ksic_letter_for_the_fallback():
    row = build_sector_rows([tag(2024, rcept=date(2024, 3, 20), sector_code="KSIC:C", basis="KSIC_MAJOR")])[0]
    assert neutral_unit(row) == "KSIC:C"
