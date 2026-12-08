"""미조인 자동 분류 — 이조이 파이프라인·3값 처리 상태·ticker↔ISIN·2단 조인.

**합성 fixture**로 검증한다. 실제 미조인 109건의 코드 목록은 저장소에 없으므로
"실데이터 분류"는 이 테스트의 대상이 아니다(README에 미실행으로 적었다).
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from data.unmapped import (
    CAUSES,
    EXCLUDE,
    HANDLINGS,
    MAPPED,
    MasterRow,
    RELINK,
    RETRY,
    UNMAPPED_UNKNOWN,
    classify_master_row,
    classify_unmapped,
    is_common_stock,
    join_quotes_to_master,
    load_corp_json,
    load_master_json,
    load_quotes_json,
    main,
    normalize_ticker,
    ticker_isin_map,
    write_table,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "unmapped_109"
AS_OF = "2026-12-03"


@pytest.fixture(scope="module")
def masters():
    rows, meta = load_master_json(FIXTURES / "master_20261203.json")
    return rows, meta


@pytest.fixture(scope="module")
def corps():
    return load_corp_json(FIXTURES / "corp_codes.json")


@pytest.fixture(scope="module")
def table(masters, corps):
    rows, meta = masters
    return classify_unmapped(
        rows,
        corps,
        as_of=AS_OF,
        universe_total=meta["universe"]["total"],
        universe_common=meta["universe"]["common"],
        synthetic=meta["synthetic"],
    )


def test_fixture_is_marked_synthetic(masters):
    _, meta = masters
    assert meta["synthetic"] is True
    assert "합성" in meta["note"]


# ---------------------------------------------------------------------------
# 1단계 — 6자리 문자열 고정
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value,expected",
    [
        ("005930", "005930"),
        (" 005930 ", "005930"),
        ("0010a0", "0010A0"),
        ("abc123", "ABC123"),
    ],
)
def test_ticker_normalization_accepts_six_alnum(value, expected):
    assert normalize_ticker(value) == (expected, "")


@pytest.mark.parametrize("value", ["KR7095570008", "5930", "0059300", "00593!", "", None, "  "])
def test_ticker_normalization_rejects_everything_else(value):
    ticker, reason = normalize_ticker(value)
    assert ticker is None
    assert reason


def test_isin_format_is_named_in_the_reason():
    _, reason = normalize_ticker("KR7095570008")
    assert "ISIN" in reason


def test_common_stock_filter():
    assert is_common_stock(MasterRow("KR7005930003", "005930", "삼성전자보통주", secugrp_nm="주권", kind_stkcert_tp_nm="보통주"))
    assert not is_common_stock(MasterRow("KR7005931001", "005935", "삼성전자우", secugrp_nm="주권", kind_stkcert_tp_nm="우선주"))
    assert not is_common_stock(MasterRow("KR7333120006", "333120", "리츠", secugrp_nm="리츠", kind_stkcert_tp_nm=""))


# ---------------------------------------------------------------------------
# 109건 분류표 — 100% 분류, 경보는 보통주 미상만
# ---------------------------------------------------------------------------


def test_all_109_unmapped_rows_are_classified(table):
    assert len(table.rows) == 149          # 마스터 149건(조인 40 + 미조인 109)
    assert len(table.unmapped) == 109
    assert all(row.cause in CAUSES for row in table.rows)
    assert all(row.handling in HANDLINGS for row in table.rows)
    assert all(row.name for row in table.rows)


def test_cause_distribution_matches_the_designed_composition(table):
    assert table.by_cause == {
        "PREFERRED_OR_CLASS": 100,
        "MAPPED": 40,
        "UNMAPPED_UNKNOWN": 3,
        "NON_EQUITY_GROUP": 2,
        "ETF_ETN_RIGHTS": 1,
        "FOREIGN_OR_KDR": 1,
        "NEW_LISTING_LAG": 1,
        "SPAC_OR_ALPHANUMERIC": 1,
    }


def test_handling_uses_the_three_values(table):
    assert table.by_handling == {"EXCLUDE": 105, "MAPPED": 40, "RETRY": 3, "RELINK": 1}
    assert {RETRY, EXCLUDE, RELINK}.issubset(set(table.by_handling))


def test_only_common_stock_unmapped_raises_alarm(table):
    alarms = table.alarms
    assert len(alarms) == 2
    assert {row.ticker for row in alarms} == {"107001", "207001"}
    assert all(row.handling == RETRY for row in alarms)
    assert all(row.cause == UNMAPPED_UNKNOWN for row in alarms)
    assert table.alarm_ratio is not None and table.alarm_ratio < 0.005


def test_preferred_shares_are_excluded_not_alarmed(table):
    preferred = [row for row in table.rows if row.cause == "PREFERRED_OR_CLASS"]
    assert len(preferred) == 100
    assert all(row.handling == EXCLUDE for row in preferred)
    assert all(not row.is_alarm for row in preferred)


def test_non_equity_group_is_excluded(table):
    rows = [row for row in table.rows if row.cause == "NON_EQUITY_GROUP"]
    assert {row.name for row in rows} == {"합성리츠1호", "합성선박1호"}
    assert all(row.handling == EXCLUDE for row in rows)


def test_foreign_kdr_detected_by_nine_prefix(table):
    row = next(row for row in table.rows if row.ticker == "900001")
    assert row.cause == "FOREIGN_OR_KDR" and row.handling == EXCLUDE


def test_spac_and_alphanumeric_ticker(table):
    row = next(row for row in table.rows if row.ticker == "0010A0")
    assert row.cause == "SPAC_OR_ALPHANUMERIC" and row.handling == EXCLUDE


def test_etf_is_excluded(table):
    row = next(row for row in table.rows if row.ticker == "208001")
    assert row.cause == "ETF_ETN_RIGHTS" and row.handling == EXCLUDE


def test_new_listing_is_retried(table):
    row = next(row for row in table.rows if row.ticker == "105001")
    assert row.cause == "NEW_LISTING_LAG" and row.handling == RETRY


def test_new_listing_window_is_seven_business_days(masters, corps):
    rows, _ = masters
    late = classify_unmapped(rows, corps, as_of="2026-12-10")
    row = next(item for item in late.rows if item.ticker == "105001")
    # 12-01 상장 → 12-10은 8영업일째: 더 이상 "시차"가 아니라 미상(경보)이다
    assert row.cause == UNMAPPED_UNKNOWN
    assert row.is_alarm


def test_code_change_candidate_is_relinked(table):
    row = next(row for row in table.rows if row.ticker == "106001")
    assert row.handling == RELINK
    assert row.corp_code == "00106077"
    assert "106777" in row.detail
    assert not row.is_alarm


# ---------------------------------------------------------------------------
# ticker ↔ ISIN 유효기간 매핑
# ---------------------------------------------------------------------------


def test_ticker_isin_intervals_split_when_the_isin_changes():
    before, _ = load_master_json(FIXTURES / "master_20261130.json")
    after, _ = load_master_json(FIXTURES / "master_20261203.json")
    intervals = ticker_isin_map([("2026-11-30", before), (AS_OF, after)])

    changed = [item for item in intervals if item.ticker == "110001"]
    assert len(changed) == 2
    assert changed[0].isin == "KR7110001009"
    assert changed[0].valid_from == date(2026, 11, 30)
    assert changed[0].valid_to == date(2026, 12, 2)
    assert changed[1].isin != changed[0].isin
    assert changed[1].valid_to is None
    assert changed[1].covers(date(2026, 12, 3))


def test_unchanged_tickers_keep_one_interval():
    before, _ = load_master_json(FIXTURES / "master_20261130.json")
    after, _ = load_master_json(FIXTURES / "master_20261203.json")
    intervals = ticker_isin_map([("2026-11-30", before), (AS_OF, after)])
    stable = [item for item in intervals if item.ticker == "110002"]
    assert len(stable) == 1
    assert stable[0].valid_from == date(2026, 11, 30)
    assert stable[0].valid_to is None


# ---------------------------------------------------------------------------
# quotes ↔ master 2단 조인
# ---------------------------------------------------------------------------


def test_two_stage_join_failure_rate_is_within_threshold(masters):
    rows, _ = masters
    quotes = load_quotes_json(FIXTURES / "quotes_20261203.json")
    result = join_quotes_to_master(quotes, rows, as_of=AS_OF)

    assert result.total == 400
    assert result.joined == 399
    assert result.unmatched == 1
    assert result.failure_rate == pytest.approx(0.0025)
    assert result.meets_threshold
    assert result.reasons == {"마스터에 없음": 1}


def test_join_detects_code_system_confusion(masters):
    """시세 ISU_CD에 표준코드(ISIN)가 들어오면 전부 실패한다 — 그게 F4였다."""

    rows, _ = masters
    quotes = [{"ISU_CD": row.isu_cd} for row in rows]
    result = join_quotes_to_master(quotes, rows, as_of=AS_OF)
    assert result.joined == 0
    assert result.failure_rate == 1.0
    assert not result.meets_threshold
    assert "형식 오류" in result.reasons


def test_join_threshold_flags_too_many_unmatched(masters):
    rows, _ = masters
    quotes = [{"ISU_CD": "299999"} for _ in range(10)]
    result = join_quotes_to_master(quotes, rows, as_of=AS_OF)
    assert result.failure_rate == 1.0
    assert not result.meets_threshold


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_writes_table_csv(tmp_path, capsys):
    out = tmp_path / "table.csv"
    json_out = tmp_path / "table.json"
    code = main(
        [
            "--master", str(FIXTURES / "master_20261203.json"),
            "--corp", str(FIXTURES / "corp_codes.json"),
            "--quotes", str(FIXTURES / "quotes_20261203.json"),
            "--as-of", AS_OF,
            "--out", str(out),
            "--json-out", str(json_out),
        ]
    )
    printed = capsys.readouterr().out
    assert code == 0
    assert "미조인 109건" in printed
    assert "경보(보통주 미조인): 2건" in printed
    assert "0.25%" in printed
    assert "합성 fixture" in printed

    lines = out.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 150                     # 헤더 + 149행
    assert lines[0].startswith("ticker,name,market,cause,handling")

    payload = json.loads(json_out.read_text(encoding="utf-8"))
    assert payload["synthetic"] is True
    assert len(payload["rows"]) == 149
    assert payload["summary"]["alarms"] == 2


def test_cli_only_unmapped_and_fail_on_alarm(tmp_path):
    out = tmp_path / "unmapped.csv"
    code = main(
        [
            "--master", str(FIXTURES / "master_20261203.json"),
            "--corp", str(FIXTURES / "corp_codes.json"),
            "--as-of", AS_OF,
            "--only-unmapped",
            "--out", str(out),
        ]
    )
    assert code == 0
    assert len(out.read_text(encoding="utf-8").strip().splitlines()) == 110

    code = main(
        [
            "--master", str(FIXTURES / "master_20261203.json"),
            "--corp", str(FIXTURES / "corp_codes.json"),
            "--as-of", AS_OF,
            "--fail-on-alarm",
        ]
    )
    assert code == 3


def test_cli_rejects_missing_inputs(monkeypatch):
    with pytest.raises(SystemExit) as excinfo:
        main(["--as-of", AS_OF])
    assert excinfo.value.code == 2


def test_write_table_is_deterministic(tmp_path, table):
    first = write_table(table, tmp_path / "a.csv").read_text(encoding="utf-8")
    second = write_table(table, tmp_path / "b.csv").read_text(encoding="utf-8")
    assert first == second
    assert first.count("\n") == 150
