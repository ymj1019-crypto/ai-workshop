"""상장폐지 2년 배치 — 커버리지 3조건·state·역산·저널·수동 CSV 적재."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from data.delisted import (
    BATCH_WINDOWS,
    COVERAGE_DENOMINATOR,
    DELISTED_QUOTE_COLUMNS,
    DELISTING_MASTER_COLUMNS,
    QUOTE_COLUMNS,
    append_journal,
    batch_done,
    batch_window,
    coverage_af,
    coverage_of,
    delisting_return,
    journal_entry,
    load_master_csv,
    mark_quote_states,
    read_journal,
    required_delisted_count,
    reverse_adj_factor,
    sessions_before,
)

KST = timezone(timedelta(hours=9))


def weekdays(start: date, end: date) -> list[date]:
    out = []
    day = start
    while day <= end:
        if day.weekday() < 5:
            out.append(day)
        day += timedelta(days=1)
    return out


DAYS = weekdays(date(2024, 1, 1), date(2024, 6, 28))


# -- 창·모수 ----------------------------------------------------------------

def test_there_are_six_two_year_windows_covering_2015_to_2026():
    assert len(BATCH_WINDOWS) == 6
    assert BATCH_WINDOWS[0][1] == date(2015, 1, 1)
    assert BATCH_WINDOWS[-1][2] == date(2026, 12, 31)


def test_unknown_batch_window_is_refused():
    with pytest.raises(ValueError):
        batch_window("2024-01-01_2024-12-31")


def test_target_is_254_of_317():
    assert COVERAGE_DENOMINATOR == 317
    assert required_delisted_count(317) == 254


def test_coverage_af_uses_317_as_the_denominator():
    ratio, ok, denominator = coverage_af(["000001"] * 3 + ["000002"], denominator=317)
    assert (ok, denominator) == (2, 317)
    assert ratio == pytest.approx(2 / 317)


def test_sessions_before_counts_back_from_the_delisting_day():
    delisting = date(2024, 6, 28)
    boundary = sessions_before(DAYS, delisting, 10)
    assert boundary == DAYS[-10]          # 폐지일을 1번째로 세고 10번째 거래일
    assert boundary < delisting


# -- 수집 성공 3조건 ---------------------------------------------------------

def test_a_complete_history_is_a_success():
    days = DAYS
    result = coverage_of("123456", days, delisting_date=date(2024, 6, 28), trading_days=DAYS,
                         listing_start=date(2024, 1, 1))
    assert result.success is True
    assert result.tail_ok and result.presence_ok


def test_a_fragment_with_only_the_first_row_fails():
    result = coverage_of("123456", [date(2024, 1, 2)], delisting_date=date(2024, 6, 28),
                         trading_days=DAYS, listing_start=date(2024, 1, 1))
    assert result.success is False
    assert "FRAGMENT" in result.reasons


def test_a_truncated_tail_fails_even_with_many_rows():
    days = [d for d in DAYS if d <= date(2024, 5, 1)]
    result = coverage_of("123456", days, delisting_date=date(2024, 6, 28), trading_days=DAYS,
                         listing_start=date(2024, 1, 1))
    assert result.success is False
    assert "TAIL_TRUNCATED" in result.reasons


def test_low_presence_fails():
    days = [d for d in DAYS if (d - date(2024, 1, 1)).days % 4 == 0] + [date(2024, 6, 27), date(2024, 6, 28)]
    result = coverage_of("123456", days, delisting_date=date(2024, 6, 28), trading_days=DAYS,
                         listing_start=date(2024, 1, 1))
    assert result.success is False
    assert "PRESENCE_LOW" in result.reasons


def test_no_rows_at_all_is_not_a_success():
    result = coverage_of("123456", [], delisting_date=date(2024, 6, 28), trading_days=DAYS)
    assert result.success is False and result.reasons == ("NO_ROW",)


# -- state ------------------------------------------------------------------

def _quote(day: date, *, close: str = "10,000", marcap: str = "100,000,000", shares: str = "10,000"):
    return {
        "BAS_DD": day.isoformat(), "ISU_CD": "123456", "ISU_NM": "가상폐지",
        "MKT_NM": "KOSDAQ", "SECT_TP_NM": "",
        "TDD_CLSPRC": close, "CMPPREVDD_PRC": "", "FLUC_RT": "",
        "TDD_OPNPRC": "", "TDD_HGPRC": "", "TDD_LWPRC": "",
        "ACC_TRDVOL": "100", "ACC_TRDVAL": "1,000,000",
        "MKTCAP": marcap, "LIST_SHRS": shares,
    }


def test_cleanup_window_is_marked_and_missing_days_become_halt():
    rows = [_quote(date(2024, 6, 25)), _quote(date(2024, 6, 26))]
    marked = mark_quote_states(
        rows, cleanup_start=date(2024, 6, 25), cleanup_end=date(2024, 6, 26),
        trading_days=[date(2024, 6, 24), date(2024, 6, 25), date(2024, 6, 26), date(2024, 6, 27)],
        listing_start=date(2024, 6, 24), delisting_date=date(2024, 6, 27), batch_id="2023-01-01_2024-12-31",
    )
    by_day = {r["BAS_DD"]: r for r in marked}
    assert by_day["2024-06-25"]["state"] == "CLEANUP"
    assert by_day["2024-06-24"]["state"] == "HALT"
    assert by_day["2024-06-24"]["TDD_CLSPRC"] == ""
    assert by_day["2024-06-27"]["state"] == "HALT"  # 폐지일에도 거래 행이 없으면 결측


def test_no_rows_are_created_after_the_delisting_date():
    rows = [_quote(date(2024, 6, 27))]
    marked = mark_quote_states(
        rows, cleanup_start=None, cleanup_end=None,
        trading_days=weekdays(date(2024, 6, 24), date(2024, 7, 5)),
        listing_start=date(2024, 6, 24), delisting_date=date(2024, 6, 27),
    )
    assert max(r["BAS_DD"] for r in marked) == "2024-06-27"


def test_created_halt_rows_have_no_fabricated_prices():
    rows = [_quote(date(2024, 6, 24))]
    marked = mark_quote_states(
        rows, cleanup_start=None, cleanup_end=None,
        trading_days=[date(2024, 6, 24), date(2024, 6, 25)],
        listing_start=date(2024, 6, 24), delisting_date=date(2024, 6, 26),
    )
    halt = [r for r in marked if r["state"] == "HALT"]
    assert halt and all(r["TDD_CLSPRC"] == "" and r["MKTCAP"] == "" for r in halt)


def test_delisted_quote_columns_are_daily_quotes_plus_three():
    assert DELISTED_QUOTE_COLUMNS[:15] == QUOTE_COLUMNS
    assert DELISTED_QUOTE_COLUMNS[15:] == ("adj_factor_source", "state", "batch_id")


# -- 수정주가 역산 -----------------------------------------------------------

def test_consistent_market_cap_reverse_calculates_to_no_split():
    factor, source = reverse_adj_factor(100_000_000, 10_000, 10_000)
    assert factor == 1.0 and source == "DERIVED_MARCAP"


def test_an_inconsistent_reverse_calculation_is_not_guessed():
    factor, source = reverse_adj_factor(100_000_000, 10_000, 5_000)
    assert factor is None and source == "NONE"


def test_missing_inputs_give_none_and_none_source():
    assert reverse_adj_factor(None, 10_000, 10_000) == (None, "NONE")


# -- 정리매매 손실 -----------------------------------------------------------

def test_delisting_return_reports_data_missing_instead_of_zero():
    assert delisting_return([10_000], []) == (None, "DATA_MISSING")


def test_delisting_return_is_measured_when_cleanup_prices_exist():
    value, status = delisting_return([10_000], [6_000])
    assert status == "MEASURED" and value == pytest.approx(-0.4)


# -- 원본 CSV ---------------------------------------------------------------

MASTER_CSV = """종목코드,종목명,폐지일,상장폐지사유,정리매매시작일,정리매매종료일,상장일
123456,가상폐지,2024-06-28,감사의견거절,2024-06-25,2024-06-27,2020-01-02
"""


def test_master_csv_accepts_korean_headers_and_keeps_the_source_hash(tmp_path):
    path = tmp_path / "master.csv"
    path.write_text(MASTER_CSV, encoding="utf-8")
    records, audit = load_master_csv(path, market="KOSDAQ", batch_id="2023-01-01_2024-12-31")
    assert len(records) == 1
    record = records[0]
    assert record.reason_class == "AUDIT_OPINION"
    assert record.cleanup_start == date(2024, 6, 25)
    assert len(audit["source_file_sha256"]) == 64
    assert tuple(record.row()) == DELISTING_MASTER_COLUMNS


def test_master_csv_rejects_a_delisting_outside_the_window(tmp_path):
    path = tmp_path / "master.csv"
    path.write_text(MASTER_CSV.replace("2024-06-28", "2021-06-28"), encoding="utf-8")
    records, audit = load_master_csv(path, market="KOSDAQ", batch_id="2023-01-01_2024-12-31")
    assert records == []
    assert audit["rejected"]


def test_master_csv_rejects_a_row_without_a_delisting_date(tmp_path):
    path = tmp_path / "master.csv"
    path.write_text(MASTER_CSV.replace("2024-06-28", ""), encoding="utf-8")
    records, audit = load_master_csv(path, market="KOSDAQ", batch_id="2023-01-01_2024-12-31")
    assert records == [] and audit["rejected"]


# -- 저널 -------------------------------------------------------------------

def test_journal_keeps_the_raw_sha_and_can_be_read_back(tmp_path):
    path = tmp_path / "batch_journal.jsonl"
    entry = journal_entry(
        batch_id="2023-01-01_2024-12-31", market="KOSDAQ",
        audit={"source_file_sha256": "a" * 64}, rows=10, codes=2,
        started_at="s", finished_at="f", crosscheck={"coverage_af": 0.81},
    )
    append_journal(path, entry)
    rows = read_journal(path)
    assert rows[0]["source_file_sha256"] == "a" * 64
    assert rows[0]["window"] == {"from": "2023-01-01", "to": "2024-12-31"}
    assert batch_done(rows, "2023-01-01_2024-12-31", "KOSDAQ") is True
    assert batch_done(rows, "2023-01-01_2024-12-31", "KOSPI") is False


def test_an_empty_window_is_recorded_as_empty_without_a_partition(tmp_path):
    entry = journal_entry(batch_id="2015-01-01_2016-12-31", market="KOSPI",
                          audit={"source_file_sha256": ""}, rows=0, codes=0,
                          started_at="s", finished_at="f")
    assert entry.empty is True
    assert entry.payload()["empty"] is True


def test_a_batch_with_errors_is_not_treated_as_done():
    rows = [{"batch_id": "2015-01-01_2016-12-31", "market": "KOSPI", "errors": ["boom"]}]
    assert batch_done(rows, "2015-01-01_2016-12-31", "KOSPI") is False
