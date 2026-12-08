"""상장폐지 배치 CLI — 수동 파일 적재·저널·커버리지(거래일 없으면 미실행)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from data.backfill_delisted import (
    WindowPlan,
    main,
    plan_lines,
    plan_windows,
    run_batch,
    store_trading_days,
)
from data.delisted import read_journal
from data.store import SnapshotStore

KST = timezone(timedelta(hours=9))
MARKET = "KOSDAQ"
BATCH = "2023-01-01_2024-12-31"

MASTER_CSV = (
    "종목코드,종목명,폐지일,상장폐지사유,정리매매시작일,정리매매종료일,상장일\n"
    "123456,가상폐지,2024-06-28,감사의견거절,,,2024-06-24\n"
)

QUOTE_CSV = (
    "BAS_DD,ISU_CD,ISU_NM,MKT_NM,SECT_TP_NM,TDD_CLSPRC,CMPPREVDD_PRC,FLUC_RT,"
    "TDD_OPNPRC,TDD_HGPRC,TDD_LWPRC,ACC_TRDVOL,ACC_TRDVAL,MKTCAP,LIST_SHRS\n"
    + "".join(
        f"2024-06-{day},123456,가상폐지,KOSDAQ,,10,0,0,10,10,10,100,1000,1000000,100000\n"
        for day in (24, 25, 26, 27, 28)
    )
)


@pytest.fixture()
def store(tmp_path):
    return SnapshotStore(tmp_path / "_store", format="csv")


@pytest.fixture()
def files(tmp_path):
    master = tmp_path / "master.csv"
    master.write_text(MASTER_CSV, encoding="utf-8")
    quotes = tmp_path / "quotes.csv"
    quotes.write_text(QUOTE_CSV, encoding="utf-8")
    return master, quotes


def seed_trading_days(store, days):
    for day in days:
        store.write(
            "krx_daily_quotes", MARKET, day.isoformat(),
            [{"BAS_DD": day.isoformat(), "ISU_CD": "999999", "ISU_NM": "가상상장",
              "MKT_NM": MARKET, "TDD_CLSPRC": "10"}],
        )


# -- 계획 --------------------------------------------------------------------

def test_plan_lists_six_windows_and_no_exchange_calls(tmp_path):
    plans = plan_windows(raw_dir=tmp_path, market=MARKET)
    assert len(plans) == 6
    lines = "\n".join(plan_lines(plans, market=MARKET))
    assert "거래소 호출 0회" in lines
    assert "파일 없음" in lines


def test_plan_marks_a_window_whose_files_exist(tmp_path):
    folder = tmp_path / BATCH
    folder.mkdir()
    (folder / "2023-2024_master.csv").write_text(MASTER_CSV, encoding="utf-8")
    plans = plan_windows(raw_dir=tmp_path, market=MARKET)
    plan = next(p for p in plans if p.batch_id == BATCH)
    assert plan.ready and plan.master_file is not None


def test_cli_dry_run_exits_zero(tmp_path):
    assert main(["--dry-run", "--root", str(tmp_path / "_store")]) == 0


# -- 적재 --------------------------------------------------------------------

def test_batch_writes_master_and_quote_partitions_and_the_journal(store, files, tmp_path):
    master, quotes = files
    report = run_batch(
        store, batch_id=BATCH, market=MARKET, master_csv=master, quotes_csv=quotes,
        raw_dir=tmp_path / "raw", journal_path=tmp_path / "journal.jsonl",
        now=datetime(2026, 12, 8, 21, 0, tzinfo=KST),
    )
    assert report.master_rows == 1
    assert report.quote_rows == 5
    assert store.list_partitions("krx_delisting_master", MARKET) == ["2024-12-31"]
    assert store.list_partitions("krx_delisted_quotes", MARKET) == [
        "2024-06-24", "2024-06-25", "2024-06-26", "2024-06-27", "2024-06-28"
    ]
    journal = read_journal(tmp_path / "journal.jsonl")
    assert journal[0]["source_file_sha256"]
    assert journal[0]["codes"] == 1
    # 원본은 파싱 전 그대로 보관한다.
    assert (tmp_path / "raw" / BATCH / "master.csv").exists()


def test_second_run_is_skipped_by_the_journal(store, files, tmp_path):
    master, quotes = files
    run_batch(store, batch_id=BATCH, market=MARKET, master_csv=master, quotes_csv=quotes,
              journal_path=tmp_path / "journal.jsonl")
    report = run_batch(store, batch_id=BATCH, market=MARKET, master_csv="없는파일.csv",
                       journal_path=tmp_path / "journal.jsonl")
    assert report.written == [] and report.errors == []
    assert any("완료" in note for note in report.notes)


def test_an_empty_window_is_journalled_without_a_partition(store, tmp_path):
    master = tmp_path / "empty.csv"
    master.write_text("종목코드,종목명,폐지일\n", encoding="utf-8")
    report = run_batch(store, batch_id="2015-01-01_2016-12-31", market="KOSPI",
                       master_csv=master, journal_path=tmp_path / "journal.jsonl")
    assert report.empty is True
    assert store.list_partitions("krx_delisting_master", "KOSPI") == []
    assert read_journal(tmp_path / "journal.jsonl")[0]["empty"] is True


# -- 커버리지 ----------------------------------------------------------------

def test_coverage_is_reported_against_317_when_trading_days_exist(store, files, tmp_path):
    master, quotes = files
    seed_trading_days(store, [date(2024, 6, day) for day in (24, 25, 26, 27, 28)])
    report = run_batch(
        store, batch_id=BATCH, market=MARKET, master_csv=master, quotes_csv=quotes,
        journal_path=tmp_path / "journal.jsonl", universe_codes=["123456"],
    )
    assert report.coverage_not_run == ""
    ratio, ok, denominator = report.coverage
    assert (ok, denominator) == (1, 317)
    assert ratio == pytest.approx(1 / 317)


def test_coverage_is_not_claimed_without_a_universe_code_list(store, files):
    master, quotes = files
    report = run_batch(store, batch_id=BATCH, market=MARKET, master_csv=master, quotes_csv=quotes)
    assert report.coverage is None
    assert "317" in report.coverage_not_run


def test_coverage_is_not_run_without_trading_days(store, files):
    master, quotes = files
    report = run_batch(
        store, batch_id=BATCH, market=MARKET, master_csv=master, quotes_csv=quotes,
        universe_codes=["123456"],
    )
    assert report.coverage is None
    assert "거래일" in report.coverage_not_run


def test_trading_days_come_from_stored_quote_partitions(store):
    seed_trading_days(store, [date(2024, 6, 24), date(2024, 6, 25)])
    days = store_trading_days(store, market=MARKET, start=date(2024, 6, 1), end=date(2024, 6, 30))
    assert days == [date(2024, 6, 24), date(2024, 6, 25)]
