"""DART 재무 원장 — 결산월·누적→단일분기·TTM 검산·PIT 선택."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from data.dart_fin import (
    DART_FIN_COLUMNS,
    TTM_SCOPE_ANNUAL,
    TTM_SCOPE_ROLLING,
    FinRow,
    amount_with_mult,
    choose_report_version,
    compute_ttm,
    fin_rows_from_multi_account,
    fiscal_end_for,
    is_operating_income_row,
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
    # 3Q 직접 3개월(115)이 누적 차이(330−220=110)와 다르다 → Σ4분기 505 vs 연간 500.
    rows = [
        row("11013", 100.0, rcept="2024051600001", add=100.0),
        row("11012", 120.0, rcept="2024081400002", add=220.0),
        row("11014", 115.0, rcept="2024111400003", add=330.0),
        row("11011", 170.0, rcept="2025032000004", add=500.0),
    ]
    single, cumulative = single_quarter_values(rows)
    assert single["11014"] == 115.0
    assert ttm_mismatch_ratio(single, cumulative["11011"]) == pytest.approx(5.0 / 500.0)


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
    rows = [
        row("11013", 100.0, rcept="2024051600001", add=100.0),
        row("11012", 120.0, rcept="2024081400002", add=220.0),
        row("11014", 115.0, rcept="2024111400003", add=330.0),
        row("11011", 170.0, rcept="2025032000004", add=500.0),
    ]
    result = compute_ttm(rows, "123456", datetime(2025, 4, 1, tzinfo=KST))
    assert result.mismatch is True
    assert result.value == 505.0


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


# -- 연간 행은 4분기가 아니다 (무극이 P1 · 조이 F6) ---------------------------

def test_annual_amount_is_never_used_as_a_single_quarter():
    single, cumulative = single_quarter_values(explicit_quarters(annual_total=500.0))
    # 연간 행 add=500·thstrm_amount=120 이지만 4분기는 500−330=170 이다.
    assert single["11011"] == 170.0
    assert cumulative["11011"] == 500.0
    assert ttm_mismatch_ratio(single, cumulative["11011"]) == 0.0


def test_single_is_none_for_the_annual_report():
    assert row("11011", 450.0, rcept="2025032000004", add=450.0).single() is None
    assert row("11012", 120.0, rcept="2024081400002", add=220.0).single() == 120.0


def test_the_old_annual_as_single_reading_would_have_flagged_a_mismatch():
    # 결함 재현(측정용): 연간 당기 금액을 4분기로 쓰면 Σ = 100+120+110+500 = 830.
    rows = explicit_quarters(annual_total=500.0)
    single, cumulative = single_quarter_values(rows)
    legacy = dict(single)
    legacy["11011"] = 500.0
    assert sum(legacy.values()) == 830.0
    assert ttm_mismatch_ratio(legacy, cumulative["11011"]) == pytest.approx(330.0 / 500.0)
    assert ttm_mismatch_ratio(single, cumulative["11011"]) == 0.0


# -- 접수일 두 값을 보존하고 as-of는 늦은 날 (조이 F1 · C1) --------------------

def test_the_later_receipt_date_decides_availability():
    r = FinRow(
        ticker="123456", corp_code="00123456", fiscal_end=date(2026, 12, 31),
        bsns_year=2026, reprt_code="11011", fs_div="CFS",
        rcept_no="20261224000103", rcept_dt=date(2026, 12, 30),
    )
    assert r.rcept_no_dt == date(2026, 12, 24)
    assert r.asof_dt == date(2026, 12, 30)
    assert r.date_status == "DATE_MISMATCH"
    assert r.date_diff_days == 6              # 부호 있는 차이(접수일자 − 접수번호 날짜)
    assert r.available_at == datetime(2026, 12, 31, tzinfo=KST)


def test_an_early_receipt_number_keeps_its_negative_direction():
    r = FinRow(
        ticker="123456", corp_code="00123456", fiscal_end=date(2026, 12, 31),
        bsns_year=2026, reprt_code="11011", fs_div="CFS",
        rcept_no="20261230000104", rcept_dt=date(2026, 12, 24),
    )
    assert r.asof_dt == date(2026, 12, 30)    # 늦은 쪽(접수번호)을 쓴다
    assert r.date_diff_days == -6             # 접수번호가 더 늦다 = 이상 신호


def test_multi_account_keeps_both_receipt_dates_when_they_differ():
    payload = {
        "status": "000",
        "list": [{
            "corp_code": "00123456", "fs_div": "CFS", "account_nm": "매출액",
            "thstrm_amount": "1,000", "rcept_no": "20261224000103", "rcept_dt": "20261230",
        }],
    }
    rows = fin_rows_from_multi_account(
        payload, bsns_year=2026, reprt_code="11011", acc_mt_by_corp={"00123456": 12},
    )
    assert rows[0].rcept_no_dt == date(2026, 12, 24)
    assert rows[0].rcept_dt == date(2026, 12, 30)
    assert rows[0].asof_dt == date(2026, 12, 30)
    assert "DATE_MISMATCH" in rows[0].flags
    assert rows[0].row()["date_status"] == "DATE_MISMATCH"
    assert rows[0].row()["date_diff_days"] == "6"


def test_there_is_no_lookahead_before_the_later_receipt_date():
    r = FinRow(
        ticker="123456", corp_code="00123456", fiscal_end=date(2026, 6, 30),
        bsns_year=2026, reprt_code="11012", fs_div="CFS",
        rcept_no="20260814000100", rcept_dt=date(2026, 8, 20), thstrm_amount=100.0,
    )
    assert r.available_at > datetime(2026, 8, 20, tzinfo=KST)


# -- 부호 파싱 (조이 P4) -----------------------------------------------------

@pytest.mark.parametrize(
    "text,expected",
    [("(1,234)", -1234.0), ("△1,234", -1234.0), ("▲500", -500.0),
     ("-1,234", -1234.0), ("1,234", 1234.0), ("(1,234백만원)", -1234.0)],
)
def test_parse_amount_reads_parentheses_and_triangles_as_negative(text, expected):
    assert parse_amount(text) == expected


def test_amount_with_mult_applies_the_unit_to_a_negative_amount():
    value, mult = amount_with_mult("(1,234백만원)")
    assert value == -1_234_000_000.0 and mult == 1_000_000


# -- 매출 계정만, 결정적으로 (조이 F5) ---------------------------------------

def revenue_and_noise() -> list[FinRow]:
    """매출 4분기 + 매출이 아닌 큰 값(당기순이익) — 필터가 없으면 순이익이 잡힌다."""

    rows = four_or_explicit()
    noise = [
        row(r.reprt_code, 9_000.0, rcept=r.rcept_no, nm="당기순이익", add=9_000.0)
        for r in rows
    ]
    return noise + rows


def four_or_explicit() -> list[FinRow]:
    return [
        row("11013", 100.0, rcept="2024051600001", add=100.0),
        row("11012", 120.0, rcept="2024081400002", add=220.0),
        row("11014", 110.0, rcept="2024111400003", add=330.0),
        row("11011", 120.0, rcept="2025032000004", add=450.0),
    ]


def test_ttm_ignores_non_revenue_accounts():
    result = compute_ttm(revenue_and_noise(), "123456", datetime(2025, 4, 1, tzinfo=KST))
    assert result.value == 450.0
    assert "AMBIGUOUS_REVENUE" not in result.flags


def test_ttm_has_no_revenue_account_when_only_other_accounts_exist():
    rows = [row("11013", 1.0, rcept="2024051600001", nm="당기순이익", add=1.0)]
    result = compute_ttm(rows, "123456", datetime(2025, 4, 1, tzinfo=KST))
    assert result.value is None and "NO_REV_ACCOUNT" in result.flags


def test_two_different_revenue_candidates_are_flagged_not_silently_chosen():
    rows = four_or_explicit()
    rows.append(row("11012", 222.0, rcept="2024081400002", nm="수익(매출액)", add=222.0))
    result = compute_ttm(rows, "123456", datetime(2025, 4, 1, tzinfo=KST))
    assert "AMBIGUOUS_REVENUE" in result.flags
    assert result.value == 450.0     # 우선순위(매출액)로 고르되 플래그를 남긴다


def test_the_chosen_account_does_not_depend_on_row_order():
    rows = four_or_explicit()
    rows.append(row("11012", 999.0, rcept="2024081400002", nm="매출", add=999.0))
    forward = compute_ttm(rows, "123456", datetime(2025, 4, 1, tzinfo=KST))
    backward = compute_ttm(list(reversed(rows)), "123456", datetime(2025, 4, 1, tzinfo=KST))
    assert forward.value == backward.value == 450.0


def test_operating_income_rows_are_recognised():
    profit = row("11013", 10.0, rcept="2024051600001", nm="영업이익", add=10.0)
    loss = row("11013", 10.0, rcept="2024051600001", nm="영업이익(손실)", add=10.0)
    assert is_operating_income_row(profit) and is_operating_income_row(loss)
    assert is_operating_income_row(
        FinRow(ticker="1", corp_code="00123456", fiscal_end=date(2024, 3, 31), bsns_year=2024,
               reprt_code="11013", fs_div="CFS", rcept_no="20240516000123",
               rcept_dt=date(2024, 5, 16), account_id="ifrs-full_OperatingProfit")
    )
    assert not is_operating_income_row(row("11013", 10.0, rcept="2024051600001"))


# -- 롤링 TTM (조이 F4 · C2) --------------------------------------------------

def two_years() -> list[FinRow]:
    """FY2025 4분기(누적·직접 포함) + FY2026 3분기 — 2026-12-01의 실제 TTM은 560."""

    rows = [
        row("11013", 100.0, rcept="2025051600001", year=2025, add=100.0),
        row("11012", 120.0, rcept="2025081400002", year=2025, add=220.0),
        row("11014", 110.0, rcept="2025111400003", year=2025, add=330.0),
        row("11011", 110.0, rcept="2026032000004", year=2025, add=440.0),
        row("11013", 130.0, rcept="2026051600005", year=2026, add=130.0),
        row("11012", 140.0, rcept="2026081400006", year=2026, add=270.0),
        row("11014", 180.0, rcept="2026111400007", year=2026, add=450.0),
    ]
    return rows


def test_annual_scope_still_returns_the_last_confirmed_fiscal_year():
    result = compute_ttm(two_years(), "123456", datetime(2026, 12, 1, tzinfo=KST))
    assert result.value == 440.0
    assert result.scope == TTM_SCOPE_ANNUAL
    assert result.payload()["ttm_scope"] == "ANNUAL_LAST_FY"


def test_rolling_scope_uses_the_last_four_quarters_across_the_year_boundary():
    result = compute_ttm(
        two_years(), "123456", datetime(2026, 12, 1, tzinfo=KST), scope=TTM_SCOPE_ROLLING
    )
    assert result.value == 560.0          # FY2025 Q4 110 + 2026 Q1 130 + Q2 140 + Q3 180
    assert [code for code, _ in result.quarters] == ["11011", "11013", "11012", "11014"]
    assert result.scope == TTM_SCOPE_ROLLING
    assert result.payload()["ttm_scope"] == "ROLLING_4Q"
    assert result.mismatch_ratio is None  # 롤링은 한 사업연도 연간과 비교하지 않는다


def test_rolling_scope_refuses_a_gap_instead_of_interpolating():
    rows = [r for r in two_years() if not (r.bsns_year == 2026 and r.reprt_code == "11012")]
    result = compute_ttm(
        rows, "123456", datetime(2026, 12, 1, tzinfo=KST), scope=TTM_SCOPE_ROLLING
    )
    assert result.value is None and "NO_TTM" in result.flags


def test_rolling_scope_needs_four_quarters():
    rows = [r for r in two_years() if r.bsns_year == 2026 and r.reprt_code != "11014"]
    result = compute_ttm(
        rows, "123456", datetime(2026, 12, 1, tzinfo=KST), scope=TTM_SCOPE_ROLLING
    )
    assert result.value is None


def test_an_unknown_scope_is_rejected():
    with pytest.raises(ValueError):
        compute_ttm(two_years(), "123456", datetime(2026, 12, 1, tzinfo=KST), scope="ROLLING")
