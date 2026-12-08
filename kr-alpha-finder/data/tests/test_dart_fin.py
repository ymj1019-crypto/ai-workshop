"""DART 재무 원장 — 결산월·누적→단일분기·TTM 검산·PIT 선택."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from data.dart_fin import (
    DART_FIN_COLUMNS,
    FinRow,
    amount_with_mult,
    choose_report_version,
    compute_ttm,
    fin_rows_from_multi_account,
    fiscal_end_for,
    parse_amount,
    select_fs_div,
    single_quarter_values,
    ttm_mismatch_ratio,
)

KST = timezone(timedelta(hours=9))


def row(
    reprt: str,
    amount: float | None,
    *,
    rcept: str,
    ticker: str = "123456",
    fs: str = "CFS",
    year: int = 2024,
    fiscal_end: date | None = None,
    nm: str = "매출액",
    account_id: str = "",
    add: float | None = None,
) -> FinRow:
    end = fiscal_end or fiscal_end_for(year, 12, reprt)
    return FinRow(
        ticker=ticker, corp_code="00123456",
        fiscal_end=end, bsns_year=year, reprt_code=reprt, fs_div=fs,
        rcept_no=rcept, rcept_dt=date(int(rcept[:4]), int(rcept[4:6]), int(rcept[6:8])),
        thstrm_amount=amount, thstrm_add_amount=add,
        account_id=account_id, account_nm=nm,
    )


def four_quarters(*, annual: float = 450.0, start: int = 2024) -> list[FinRow]:
    return [
        row("11013", 100.0, rcept=f"{start}0516000001"),
        row("11012", 220.0, rcept=f"{start}0814000002"),
        row("11014", 330.0, rcept=f"{start}1114000003"),
        row("11011", annual, rcept=f"{start + 1}0320000004", year=start),
    ]


# -- 결산일 ------------------------------------------------------------------

@pytest.mark.parametrize(
    "reprt,expected",
    [
        ("11013", date(2024, 3, 31)),
        ("11012", date(2024, 6, 30)),
        ("11014", date(2024, 9, 30)),
        ("11011", date(2024, 12, 31)),
    ],
)
def test_fiscal_end_for_december_year_end(reprt, expected):
    assert fiscal_end_for(2024, 12, reprt) == expected


def test_fiscal_end_rolls_over_for_a_june_year_end():
    # 6월 결산사의 2024 사업연도는 2023-07-01 ~ 2024-06-30 이다.
    assert fiscal_end_for(2024, 6, "11011") == date(2024, 6, 30)
    assert fiscal_end_for(2024, 6, "11013") == date(2023, 9, 30)
    assert fiscal_end_for(2024, 6, "11012") == date(2023, 12, 31)
    assert fiscal_end_for(2024, 6, "11014") == date(2024, 3, 31)


def test_fiscal_end_rejects_unknown_report_code():
    with pytest.raises(ValueError):
        fiscal_end_for(2024, 12, "11010")


# -- 금액 --------------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [("1,234", 1234.0), ("-", None), ("", None), ("미공개", None)])
def test_parse_amount_keeps_missing_as_missing(text, expected):
    assert parse_amount(text) == expected


def test_amount_with_mult_reads_the_unit_from_the_cell():
    value, mult = amount_with_mult("1,234백만원")
    assert value == 1_234_000_000
    assert mult == 1_000_000
    value, mult = amount_with_mult("5억원")
    assert value == 500_000_000 and mult == 100_000_000


# -- fnlttMultiAcnt 정규화 ---------------------------------------------------

def _payload(*items):
    return {
        "status": "000",
        "list": [
            {
                "corp_code": corp,
                "fs_div": fs,
                "account_nm": nm,
                "thstrm_amount": amount,
                **({"rcept_no": rcept} if rcept else {}),
            }
            for corp, fs, nm, amount, rcept in items
        ],
    }


def test_multi_account_rows_derive_rcept_dt_from_the_receipt_number():
    rows = fin_rows_from_multi_account(
        _payload(("00123456", "CFS", "매출액", "1,000", "20240516000123")),
        bsns_year=2024, reprt_code="11013", acc_mt_by_corp={"00123456": 12},
    )
    assert rows[0].rcept_dt == date(2024, 5, 16)
    assert rows[0].fiscal_end == date(2024, 3, 31)
    assert rows[0].flags == ("NO_TICKER",)   # ticker_by_corp를 주지 않았다


def test_multi_account_without_rcept_no_is_marked_not_usable():
    rows = fin_rows_from_multi_account(
        _payload(("00123456", "CFS", "매출액", "1,000", None)),
        bsns_year=2024, reprt_code="11011", acc_mt_by_corp={"00123456": 12},
        collected_on=date(2026, 12, 8),
    )
    assert "RCEPT_NO_MISSING" in rows[0].flags
    assert "RCEPT_DT_DERIVED" in rows[0].flags
    assert rows[0].rcept_dt == date(2026, 12, 8)


def test_multi_account_rejects_missing_fs_div_instead_of_assuming_cfs():
    with pytest.raises(ValueError):
        fin_rows_from_multi_account(
            _payload(("00123456", "", "매출액", "1,000", "20240516000123")),
            bsns_year=2024, reprt_code="11013", acc_mt_by_corp={},
        )


def test_multi_account_marks_an_assumed_december_year_end():
    rows = fin_rows_from_multi_account(
        _payload(("00123456", "CFS", "매출액", "1,000", "20240516000123")),
        bsns_year=2024, reprt_code="11013", acc_mt_by_corp={},
    )
    assert "ACC_MT_ASSUMED" in rows[0].flags


def test_fin_row_rejects_bad_fs_div():
    with pytest.raises(ValueError):
        row("11013", 1.0, rcept="20240516000123", fs="XYZ").row()


def test_fin_columns_are_fixed():
    assert tuple(row("11013", 1.0, rcept="20240516000123").row()) == DART_FIN_COLUMNS


# -- 누적 → 단일분기 ---------------------------------------------------------

def test_cumulative_reports_become_single_quarter_values():
    single, cumulative = single_quarter_values(four_quarters())
    assert single == {"11013": 100.0, "11012": 120.0, "11014": 110.0, "11011": 120.0}
    assert cumulative["11011"] == 450.0


def explicit_quarters(*, annual_total: float = 450.0, q4_single: float = 120.0) -> list[FinRow]:
    """단일분기(thstrm_amount)와 누적(thstrm_add_amount)을 모두 주는 행 — 검산 가능."""

    return [
        row("11013", 100.0, rcept="2024051600001", add=100.0),
        row("11012", 120.0, rcept="2024081400002", add=220.0),
        row("11014", 110.0, rcept="2024111400003", add=330.0),
        row("11011", q4_single, rcept="2025032000004", add=annual_total),
    ]


def test_mismatch_ratio_is_calculated_against_the_annual_total():
    single, cumulative = single_quarter_values(explicit_quarters(annual_total=500.0))
    ratio = ttm_mismatch_ratio(single, cumulative["11011"])
    assert ratio == pytest.approx(0.1)


def test_mismatch_ratio_is_none_without_four_quarters():
    single, cumulative = single_quarter_values(four_quarters()[:3])
    assert ttm_mismatch_ratio(single, cumulative["11011"]) is None


# -- TTM --------------------------------------------------------------------

def test_ttm_sums_four_single_quarters():
    result = compute_ttm(four_quarters(), "123456", datetime(2025, 4, 1, tzinfo=KST))
    assert result.value == 450.0
    assert result.is_available
    assert not result.mismatch
    assert [q for q, _ in result.quarters] == ["11013", "11012", "11014", "11011"]


def test_ttm_flags_a_mismatch_above_half_a_percent():
    rows = explicit_quarters(annual_total=500.0)
    result = compute_ttm(rows, "123456", datetime(2025, 4, 1, tzinfo=KST))
    assert result.mismatch is True
    assert result.value == 450.0


def test_ttm_does_not_flag_a_consistent_chain():
    result = compute_ttm(explicit_quarters(annual_total=450.0), "123456", datetime(2025, 4, 1, tzinfo=KST))
    assert result.mismatch is False
    assert result.value == 450.0


def test_ttm_is_not_built_before_the_annual_report_is_available():
    result = compute_ttm(four_quarters(), "123456", datetime(2025, 3, 1, tzinfo=KST))
    assert result.value is None
    assert "NO_TTM" in result.flags


def test_ttm_ignores_another_year_when_the_latest_is_incomplete():
    rows = four_quarters(annual=450.0, start=2024)
    extra = [
        row("11013", 90.0, rcept="2025051500005", year=2025),
        row("11012", 190.0, rcept="2025081400006", year=2025),
        row("11014", 300.0, rcept="2025111400007", year=2025),
    ]
    result = compute_ttm(rows + extra, "123456", datetime(2025, 12, 1, tzinfo=KST))
    # 2025년은 3분기까지뿐 → 2025년으로는 TTM을 못 만들지만 2024년 4분기는 이미 지났다.
    assert result.value == 450.0


def test_ttm_reports_no_rev_when_revenue_is_not_positive():
    rows = four_quarters(annual=-20.0)
    result = compute_ttm(rows, "123456", datetime(2025, 4, 1, tzinfo=KST))
    assert result.value is None
    assert result.na_reason() == "NA:NO_REV"


def test_ttm_falls_back_to_ofs_and_flags_it():
    rows = [
        row(r.reprt_code, r.thstrm_amount, rcept=r.rcept_no, fs="OFS")
        for r in four_quarters()
    ]
    result = compute_ttm(rows, "123456", datetime(2025, 4, 1, tzinfo=KST))
    assert "FS_FALLBACK_OFS" in result.flags
    assert result.value == 450.0


def test_ttm_does_not_mix_cfs_and_ofs():
    rows = four_quarters() + [row("11013", 1.0, rcept="2024051600999", fs="OFS")]
    result = compute_ttm(rows, "123456", datetime(2025, 4, 1, tzinfo=KST))
    assert result.value == 450.0


def test_ttm_returns_none_for_an_unknown_ticker():
    result = compute_ttm(four_quarters(), "999999", datetime(2025, 4, 1, tzinfo=KST))
    assert result.value is None and "NO_FIN_ROW" in result.flags


# -- 선택 규칙 ---------------------------------------------------------------

def test_report_priority_prefers_annual_then_half_then_q3_then_q1():
    end = date(2024, 12, 31)
    rows = [
        row("11013", 1.0, rcept="2024051600001", fiscal_end=end),
        row("11014", 3.0, rcept="2024111400003", fiscal_end=end),
        row("11012", 2.0, rcept="2024081400002", fiscal_end=end),
        row("11011", 4.0, rcept="2025032000004", fiscal_end=end),
    ]
    chosen = choose_report_version(rows, end, datetime(2025, 4, 1, tzinfo=KST))
    assert chosen is not None and chosen.reprt_code == "11011"


def test_report_version_respects_pit_window():
    end = date(2024, 12, 31)
    rows = [row("11011", 4.0, rcept="2025032000004", fiscal_end=end)]
    assert choose_report_version(rows, end, datetime(2025, 3, 1, tzinfo=KST)) is None


def test_fs_div_prefers_cfs_and_flags_the_fallback():
    assert select_fs_div([row("11013", 1, rcept="2024051600001")]) == ("CFS", ())
    basis, flags = select_fs_div([row("11013", 1, rcept="2024051600001", fs="OFS")])
    assert basis == "OFS" and flags == ("FS_FALLBACK_OFS",)
