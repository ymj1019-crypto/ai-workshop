"""누적 YoY·SUE 대용 순수 함수 — 합성 FinRow 픽스처만(네트워크 0회).

무극이 사전 등록 명세: 같은 ``reprt_code``(YTD 누적)·같은 ``fs_div``·같은 결산월끼리
전년 동기를 비교한다. 단일분기 차감이 없으므로 TTM 126건 축과 무관하다.
잘못된 입력·결측·불일치는 0/중립값이 아니라 ``None`` + flag 로 남는다.
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone

import pytest

from data.dart_fin import (
    OPM_FLAT_PP,
    SUE_K,
    SUE_K_MIN,
    FinRow,
    earnings_direction,
    fin_row_available_at,
    fiscal_month_of,
    ytd_op_yoy,
    ytd_opm_d,
    ytd_rev_yoy,
    ytd_sue_proxy,
    ytd_turnaround,
)

KST = timezone(timedelta(hours=9))

_DAY = {
    "11013": (5, 16),
    "11012": (8, 14),
    "11014": (11, 14),
    "11011": (3, 20),
}
_END = {"11013": (3, 31), "11012": (6, 30), "11014": (9, 30), "11011": (12, 31)}
_SEQ = {"11013": "000001", "11012": "000002", "11014": "000003", "11011": "000004"}


def _fiscal_end(year: int, code: str, acc_mt: int = 12) -> date:
    """``acc_mt`` 월 결산 회사의 그 보고서 결산일(기본 12월 결산)."""

    total = year * 12 + (acc_mt - 1) + {"11013": 3, "11012": 6, "11014": 9, "11011": 12}[code]
    y2, m2 = total // 12, total % 12 + 1
    leap = y2 % 4 == 0 and (y2 % 100 != 0 or y2 % 400 == 0)
    last = [31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m2 - 1]
    return date(y2, m2, last)


def make_fin(
    reprt: str,
    cumulative: float | None,
    *,
    year: int,
    ticker: str = "000001",
    corp: str = "00000001",
    fs: str = "CFS",
    nm: str = "매출액",
    rcept_dt: date | None = None,
    rcept_no_prefix: date | None = None,
    rcept_no: str | None = None,
    fiscal_end: date | None = None,
) -> FinRow:
    """누적 금액 한 행(``fnlttMultiAcnt`` 모양: add 없음 → ``cumulative()`` = 당기)."""

    if rcept_dt is None:
        month, day = _DAY[reprt]
        rcept_dt = date(year + (1 if reprt == "11011" else 0), month, day)
    if rcept_no is None:
        prefix = rcept_no_prefix or rcept_dt
        rcept_no = f"{prefix:%Y%m%d}{_SEQ[reprt]}"
    return FinRow(
        ticker=ticker,
        corp_code=corp,
        fiscal_end=fiscal_end or _fiscal_end(year, reprt),
        bsns_year=year,
        reprt_code=reprt,
        fs_div=fs,
        rcept_no=rcept_no,
        rcept_dt=rcept_dt,
        thstrm_amount=cumulative,
        thstrm_add_amount=None,
        account_nm=nm,
        unit_mult=1.0,
    )


def year_fin(
    year: int,
    *,
    rev: float | None = None,
    op: float | None = None,
    code: str = "11012",
    fs: str = "CFS",
    rcept_dt: date | None = None,
    rcept_no: str | None = None,
    fiscal_end: date | None = None,
) -> list[FinRow]:
    rows = [make_fin(code, rev, year=year, fs=fs, nm="매출액", rcept_dt=rcept_dt,
                     rcept_no=rcept_no, fiscal_end=fiscal_end)] if rev is not None else []
    if op is not None:
        rows.append(make_fin(code, op, year=year, fs=fs, nm="영업이익", rcept_dt=rcept_dt,
                             rcept_no=rcept_no, fiscal_end=fiscal_end))
    return rows


# ---------------------------------------------------------------------------
# 순수 스칼라 함수
# ---------------------------------------------------------------------------

def test_scalar_yoy_returns_none_for_a_nonpositive_prior_year():
    assert ytd_rev_yoy(240.0, 200.0) == pytest.approx(0.2)
    assert ytd_rev_yoy(240.0, 0.0) is None
    assert ytd_rev_yoy(240.0, -5.0) is None
    assert ytd_rev_yoy(None, 200.0) is None
    assert ytd_op_yoy(30.0, 20.0) == pytest.approx(0.5)
    assert ytd_op_yoy(10.0, -20.0) is None


def test_scalar_opm_delta_is_in_percentage_points():
    # OPM 12.5% vs 10.0% → +2.5%p
    assert ytd_opm_d(300.0, 200.0, 2400.0, 2000.0) == pytest.approx(2.5)
    assert ytd_opm_d(300.0, None, 2400.0, 2000.0) is None
    assert ytd_opm_d(300.0, 200.0, 0.0, 2000.0) is None


def test_scalar_turnaround_flags_a_swing_to_profit():
    assert ytd_turnaround(10.0, -5.0) == 1
    assert ytd_turnaround(10.0, 0.0) == 1
    assert ytd_turnaround(10.0, 5.0) == 0
    assert ytd_turnaround(-1.0, -5.0) == 0
    assert ytd_turnaround(None, -5.0) is None


def test_sue_proxy_uses_sample_std_with_ddof_one():
    history = [10.0, 20.0, 30.0, 40.0]
    mean = sum(history) / 4
    var = sum((x - mean) ** 2 for x in history) / (4 - 1)
    expected = 25.0 / math.sqrt(var)
    proxy, n, flag = ytd_sue_proxy(25.0, history)
    assert (n, flag) == (4, "")
    assert proxy == pytest.approx(expected)
    # ddof=0 이면 값이 다르다 — 표본표준편차인지 확인
    assert proxy != pytest.approx(25.0 / math.sqrt(sum((x - mean) ** 2 for x in history) / 4))


def test_sue_proxy_flags_short_history_and_zero_std():
    assert ytd_sue_proxy(25.0, [10.0, 20.0, 30.0]) == (None, 3, "SUE_INSUFFICIENT_HISTORY")
    assert ytd_sue_proxy(25.0, [5.0, 5.0, 5.0, 5.0]) == (None, 4, "SUE_ZERO_STD")
    assert ytd_sue_proxy(None, [10.0, 20.0, 30.0, 40.0]) == (None, 4, "SUE_INSUFFICIENT_HISTORY")


def test_sue_proxy_caps_history_at_eight_changes():
    history = [float(x) for x in range(10, 22)]       # 12개 → 최근 8개만
    proxy, n, flag = ytd_sue_proxy(20.0, history)
    assert n == SUE_K == 8 and flag == ""
    used = history[-8:]
    mean = sum(used) / 8
    std = math.sqrt(sum((x - mean) ** 2 for x in used) / 7)
    assert proxy == pytest.approx(20.0 / std)


def test_fiscal_month_handles_a_june_year_end():
    assert fiscal_month_of("11013", date(2024, 3, 31)) == 12
    assert fiscal_month_of("11012", date(2024, 6, 30)) == 12
    assert fiscal_month_of("11011", date(2024, 12, 31)) == 12
    assert fiscal_month_of("11013", date(2023, 9, 30)) == 6
    assert fiscal_month_of("11011", date(2024, 6, 30)) == 6


# ---------------------------------------------------------------------------
# PIT — 늦은 접수일 다음 거래일 00:00 KST
# ---------------------------------------------------------------------------

def test_available_at_uses_the_later_of_the_two_receipt_dates():
    row = make_fin("11012", 2400.0, year=2024, rcept_dt=date(2024, 8, 14),
                   rcept_no_prefix=date(2024, 8, 12))      # 접수번호 날짜가 2일 이른 이상
    assert row.asof_dt == date(2024, 8, 14)
    assert fin_row_available_at(row) == datetime(2024, 8, 15, 0, 0, tzinfo=KST)
    # 이른 날(8/12)이 아니라 늦은 날 다음 날부터만 쓴다
    assert fin_row_available_at(row) > datetime(2024, 8, 14, 23, 59, tzinfo=KST)


def test_a_calendar_can_postpone_availability_over_a_weekend():
    friday = date(2024, 8, 16)                           # 금요일 접수
    row = make_fin("11012", 2400.0, year=2024, rcept_dt=friday)
    assert fin_row_available_at(row) == datetime(2024, 8, 17, 0, 0, tzinfo=KST)

    def next_trading_day(day: date) -> date:
        cursor = day + timedelta(days=1)
        while cursor.weekday() >= 5:
            cursor += timedelta(days=1)
        return cursor

    assert fin_row_available_at(row, next_trading_day) == datetime(2024, 8, 19, 0, 0, tzinfo=KST)
    rows = year_fin(2023, rev=2000.0, op=200.0) + year_fin(2024, rev=2400.0, op=300.0,
                                                            rcept_dt=friday)
    # 주말 저녁 — 기본(다음 달력일)은 이미 sees, 거래일 캘린더는 아직 못 본다
    at = datetime(2024, 8, 18, 12, 0, tzinfo=KST)
    assert earnings_direction(rows, as_of=at).bsns_year == 2024
    assert earnings_direction(rows, as_of=at, next_trading_day=next_trading_day).bsns_year == 2023


def test_as_of_before_the_receipt_time_cannot_see_the_report():
    rows = year_fin(2023, rev=2000.0, op=200.0) + year_fin(2024, rev=2400.0, op=300.0)
    # 반기 2024 는 2024-08-14 접수 → 08-15 00:00 부터 사용 가능
    before = earnings_direction(rows, as_of=datetime(2024, 8, 14, 18, 0, tzinfo=KST))
    assert before.bsns_year == 2023                     # 아직 2023 반기만 보인다
    after = earnings_direction(rows, as_of=datetime(2024, 8, 15, 0, 0, tzinfo=KST))
    assert after.bsns_year == 2024


def test_prior_year_uses_only_the_version_available_at_as_of():
    # FY2023 반기 원본(2023-08-14 접수) + 정정본(2024-09-10 접수, 값 다름)
    original = year_fin(2023, rev=2000.0, op=200.0, rcept_no="20230814000002")
    restated = year_fin(2023, rev=2100.0, op=210.0, rcept_dt=date(2024, 9, 10),
                        rcept_no="20240910000002")
    current = year_fin(2024, rev=2400.0, op=300.0, rcept_no="20240814000002")
    rows = original + restated + current
    early = earnings_direction(rows, as_of=datetime(2024, 9, 9, 12, 0, tzinfo=KST))
    assert early.bsns_year == 2024
    assert early.prior_revenue == 2000.0                # 정정본은 아직 미래 — 원본만 쓴다
    late = earnings_direction(rows, as_of=datetime(2024, 9, 11, 0, 0, tzinfo=KST))
    assert late.prior_revenue == 2100.0                 # 정정본이 공시된 뒤에는 최신 판


# ---------------------------------------------------------------------------
# 같은 보고서끼리 누적 YoY
# ---------------------------------------------------------------------------

def test_latest_report_is_compared_against_the_same_report_last_year():
    rows = (
        year_fin(2023, rev=2000.0, op=200.0, code="11012")
        + year_fin(2024, rev=2400.0, op=300.0, code="11012")
        + year_fin(2024, rev=1000.0, op=100.0, code="11013")
        + year_fin(2023, rev=900.0, op=90.0, code="11013")
    )
    result = earnings_direction(rows, as_of=datetime(2024, 12, 1, tzinfo=KST))
    assert (result.bsns_year, result.reprt_code) == (2024, "11012")
    assert result.ytd_revenue == 2400.0 and result.prior_revenue == 2000.0
    assert result.ytd_rev_yoy == pytest.approx(0.2)
    assert result.ytd_op_yoy == pytest.approx(0.5)
    assert result.ytd_opm == pytest.approx(300.0 / 2400.0)
    assert result.prior_opm == pytest.approx(200.0 / 2000.0)
    assert result.ytd_opm_d == pytest.approx(2.5)
    assert result.ytd_turnaround == 0
    assert result.ok and result.skipped == ""
    assert result.fs_div == "CFS" and result.fiscal_month == 12


def test_a_profit_turnaround_is_one_and_op_yoy_is_none():
    rows = year_fin(2023, rev=2000.0, op=-50.0) + year_fin(2024, rev=2400.0, op=80.0)
    result = earnings_direction(rows, as_of=datetime(2024, 12, 1, tzinfo=KST))
    assert result.ytd_turnaround == 1
    assert result.ytd_op_yoy is None
    assert "OP_YOY_NONPOSITIVE_BASE" in result.flags


def test_a_small_margin_move_is_flat():
    # 2023: 200/2000=10.00%, 2024: 201/2001≈10.045% → +0.045%p < 0.5%p
    rows = year_fin(2023, rev=2000.0, op=200.0) + year_fin(2024, rev=2001.0, op=201.0)
    result = earnings_direction(rows, as_of=datetime(2024, 12, 1, tzinfo=KST))
    assert abs(result.ytd_opm_d) < OPM_FLAT_PP
    assert result.opm_d_flag == "FLAT"
    assert "OPM_D_FLAT" in result.flags


def test_missing_operating_income_stays_none_with_a_flag():
    rows = year_fin(2023, rev=2000.0, op=None) + year_fin(2024, rev=2400.0, op=None)
    result = earnings_direction(rows, as_of=datetime(2024, 12, 1, tzinfo=KST))
    assert result.ytd_rev_yoy == pytest.approx(0.2)
    assert result.ytd_op_yoy is None and result.ytd_opm_d is None
    assert result.ytd_turnaround is None
    assert "CURRENT_OP_MISSING" in result.flags and "PRIOR_OP_MISSING" in result.flags


def test_sue_proxy_uses_same_period_history_and_reports_n_years():
    # 2016..2024 반기 누적 영업이익. 2024 변화 = 300−200 = 100
    ops = {2016: 100.0, 2017: 110.0, 2018: 125.0, 2019: 145.0, 2020: 170.0,
           2021: 180.0, 2022: 195.0, 2023: 200.0, 2024: 300.0}
    rows = []
    for y, op in ops.items():
        rows += year_fin(y, rev=2000.0 + y, op=op)
    result = earnings_direction(rows, as_of=datetime(2024, 12, 1, tzinfo=KST))
    history = [ops[y] - ops[y - 1] for y in range(2017, 2024)]     # 7개 (2017..2023)
    assert len(history) == 7
    assert result.sue_n_years == 7
    mean = sum(history) / 7
    std = math.sqrt(sum((x - mean) ** 2 for x in history) / 6)
    assert result.ytd_sue_proxy == pytest.approx(100.0 / std)

    # 데이터가 짧으면 계산하지 않는다
    short = year_fin(2022, rev=1.0, op=10.0) + year_fin(2023, rev=1.0, op=20.0) + \
        year_fin(2024, rev=1.0, op=40.0)
    short_result = earnings_direction(short, as_of=datetime(2024, 12, 1, tzinfo=KST))
    assert short_result.ytd_sue_proxy is None
    assert short_result.sue_n_years == 1
    assert "SUE_INSUFFICIENT_HISTORY" in short_result.flags


def test_sue_proxy_flags_zero_std():
    ops = {y: 10.0 * y for y in range(2019, 2024)}          # 변화가 모두 10
    ops[2024] = 150.0                                        # 변화 60
    rows = []
    for y, op in ops.items():
        rows += year_fin(y, rev=1000.0, op=op)
    result = earnings_direction(rows, as_of=datetime(2024, 12, 1, tzinfo=KST))
    assert result.ytd_sue_proxy is None
    assert result.sue_n_years == 4
    assert "SUE_ZERO_STD" in result.flags


# ---------------------------------------------------------------------------
# 키 불일치 — 계산하지 않고 명시적 skip/flag
# ---------------------------------------------------------------------------

def test_fs_div_mismatch_is_skipped_not_mixed():
    rows = year_fin(2023, rev=2000.0, op=200.0, fs="OFS") + year_fin(2024, rev=2400.0, op=300.0)
    result = earnings_direction(rows, as_of=datetime(2024, 12, 1, tzinfo=KST))
    assert result.skipped == "FS_DIV_MISMATCH"
    assert result.flags == ("FS_DIV_MISMATCH",)
    assert result.ytd_rev_yoy is None and result.ytd_op_yoy is None and result.ytd_sue_proxy is None
    assert result.ytd_revenue is None


def test_cfs_is_preferred_when_both_bases_exist_in_both_years():
    rows = (
        year_fin(2023, rev=2000.0, op=200.0, fs="CFS")
        + year_fin(2023, rev=1000.0, op=100.0, fs="OFS")
        + year_fin(2024, rev=2400.0, op=300.0, fs="CFS")
        + year_fin(2024, rev=1200.0, op=150.0, fs="OFS")
    )
    result = earnings_direction(rows, as_of=datetime(2024, 12, 1, tzinfo=KST))
    assert result.fs_div == "CFS"
    assert result.ytd_revenue == 2400.0 and result.prior_revenue == 2000.0
    # OFS 를 강제하면 그것끼리 비교한다
    ofs = earnings_direction(rows, as_of=datetime(2024, 12, 1, tzinfo=KST), fs_div="OFS")
    assert ofs.fs_div == "OFS" and ofs.ytd_revenue == 1200.0 and ofs.prior_revenue == 1000.0


def test_a_fiscal_month_mismatch_is_skipped():
    rows = (
        year_fin(2023, rev=2000.0, op=200.0, fiscal_end=date(2023, 5, 31))   # 11월 결산처럼
        + year_fin(2024, rev=2400.0, op=300.0, fiscal_end=date(2024, 6, 30))
    )
    result = earnings_direction(rows, as_of=datetime(2024, 12, 1, tzinfo=KST))
    assert result.skipped == "FISCAL_MONTH_MISMATCH"
    assert result.ytd_rev_yoy is None and result.ytd_sue_proxy is None


def test_a_missing_same_report_code_is_skipped():
    # 2024 3Q 는 있지만 2023 3Q 가 없다 → 같은 보고서끼리 비교할 수 없다
    rows = (
        year_fin(2023, rev=2000.0, op=200.0, code="11012")
        + year_fin(2024, rev=2400.0, op=300.0, code="11012")
        + year_fin(2024, rev=3600.0, op=450.0, code="11014")
    )
    result = earnings_direction(rows, as_of=datetime(2024, 12, 1, tzinfo=KST))
    assert (result.bsns_year, result.reprt_code) == (2024, "11014")
    assert result.skipped == "REPRT_CODE_MISMATCH"
    assert result.ytd_rev_yoy is None


def test_no_available_report_is_a_flag_not_a_number():
    rows = year_fin(2024, rev=2400.0, op=300.0)
    result = earnings_direction(rows, as_of=datetime(2024, 1, 1, tzinfo=KST))
    assert result.skipped == "NO_AVAILABLE_REPORT"
    assert result.ytd_rev_yoy is None and result.ytd_sue_proxy is None


def test_a_three_month_row_is_ignored_and_the_cumulative_value_is_used():
    # 같은 반기 보고서에 당기 3개월(add 있는 행)과 누적 행이 있으면 누적(``thstrm_add_amount``)을 쓴다
    cumulative_row = make_fin("11012", 2400.0, year=2024, nm="매출액")
    three_month_row = FinRow(
        ticker="000001", corp_code="00000001", fiscal_end=date(2024, 6, 30), bsns_year=2024,
        reprt_code="11012", fs_div="CFS", rcept_no=cumulative_row.rcept_no,
        rcept_dt=date(2024, 8, 14), thstrm_amount=1200.0, thstrm_add_amount=2400.0,
        account_nm="매출액", unit_mult=1.0,
    )
    rows = year_fin(2023, rev=2000.0, op=200.0) + [cumulative_row, three_month_row] + \
        year_fin(2024, rev=None, op=300.0)
    result = earnings_direction(rows, as_of=datetime(2024, 12, 1, tzinfo=KST))
    assert result.ytd_revenue == 2400.0              # 3개월 1200 이 아니라 누적 2400
    assert result.ytd_rev_yoy == pytest.approx(0.2)


def test_the_result_serialises_without_inventing_values():
    rows = year_fin(2023, rev=2000.0, op=200.0) + year_fin(2024, rev=2400.0, op=300.0)
    result = earnings_direction(rows, as_of=datetime(2024, 12, 1, tzinfo=KST))
    payload = result.as_dict()
    for key in ("ytd_rev_yoy", "ytd_op_yoy", "ytd_opm_d", "ytd_turnaround",
                "ytd_sue_proxy", "sue_n_years", "flags", "skipped", "as_of"):
        assert key in payload
    assert payload["ytd_sue_proxy"] is None            # 데이터 부족 — 0 이 아니다
    assert payload["flags"] == ["SUE_INSUFFICIENT_HISTORY"]
