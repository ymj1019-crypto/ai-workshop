"""DART 원문 파서 — fact_type 12종·표 파싱·상태 4값·계약 집계.

HTML 픽스처는 실제 공시 표와 같은 "라벨 셀 | 값 셀" 형태로 작게 만든다.
네트워크는 쓰지 않는다.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from data.dart_facts import (
    DART_FACT_COLUMNS,
    FACT_TYPES,
    NA_REASONS,
    FactRow,
    dedupe_buybacks,
    detect_fact_type,
    extract_tables,
    parse_document_facts,
    segment_history,
    sum_contracts,
)

KST = timezone(timedelta(hours=9))


def table(*rows: tuple[str, ...], caption: str = "") -> str:
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f"<p>{caption}</p><table>{body}</table>"


CONTRACT_HTML = table(
    ("1. 판매ㆍ공급계약 내용",),
    ("계약금액", "1,200억원"),
    ("계약기간", "2024-01-01 ~ 2025-12-31"),
    ("회사와의 관계", "계열회사"),
    caption="단일판매ㆍ공급계약체결",
)


# -- 제목 → fact_type -------------------------------------------------------

@pytest.mark.parametrize(
    "title,fact_type",
    [
        ("단일판매ㆍ공급계약체결", "CONTRACT_NEW"),
        ("단일판매ㆍ공급계약해지", "CONTRACT_CANCEL"),
        ("자기주식취득결정", "BUYBACK_DECIDE"),
        ("자기주식취득결과보고서", "BUYBACK_RESULT"),
        ("주식소각결정", "SHARE_CANCEL"),
        ("현금ㆍ현물배당결정", "DIVIDEND"),
        ("전환사채권발행결정", "CB"),
        ("신주인수권부사채권발행결정", "BW"),
        ("유상증자결정", "RIGHTS_OFFERING"),
        ("신규시설투자등", "FACILITY"),
        ("타법인주식및출자증권취득결정", "STAKE_INVEST"),
        ("사업보고서", "SEGMENT_REV"),
    ],
)
def test_every_b2_fact_type_is_detected(title, fact_type):
    assert detect_fact_type(title) == fact_type


def test_the_enum_has_eleven_rows_and_twelve_values():
    assert len(FACT_TYPES) == 12
    # 11행 = CB·BW가 한 행. 값은 12개다.
    assert {"CB", "BW"} <= set(FACT_TYPES)


def test_unknown_title_is_not_forced_into_a_fact_type():
    assert detect_fact_type("임원ㆍ주요주주특정증권등소유상황보고서") is None


# -- 표 추출 ----------------------------------------------------------------

def test_extract_tables_reads_cells_and_caption():
    tables = extract_tables(CONTRACT_HTML)
    assert len(tables) == 1
    assert tables[0].rows[0] == ("1. 판매ㆍ공급계약 내용",)
    assert "단일판매" in tables[0].caption


# -- 계약 --------------------------------------------------------------------

def test_contract_parses_amount_period_and_relation():
    fact = parse_document_facts(
        CONTRACT_HTML, rcept_no="20240321000123", ticker="123456", fact_type="CONTRACT_NEW",
    )[0]
    assert fact.fact_status == "PARSED"
    assert fact.amount == 120_000_000_000  # 1,200억원
    assert fact.period_start == date(2024, 1, 1)
    assert fact.period_end == date(2025, 12, 31)
    assert fact.counterparty_rel == "RELATED"
    assert fact.amount_ratio_ref == "REVENUE"
    assert fact.locator.startswith("table:0")
    assert fact.parse_confidence == 1.0


def test_contract_with_a_withheld_amount_is_undisclosed_not_zero():
    html = table(("계약금액", "미공개(영업비밀)"), ("계약기간", "2024-01-01 ~ 2024-12-31"))
    fact = parse_document_facts(html, rcept_no="20240321000123", ticker="123456",
                                fact_type="CONTRACT_NEW")[0]
    assert fact.amount is None
    assert fact.fact_status == "UNDISCLOSED"
    assert "UNDISCLOSED_AMT" in fact.flags


def test_a_document_without_a_table_is_saved_as_unparsed():
    fact = parse_document_facts("<p>본문만 있다</p>", rcept_no="20240321000123",
                                ticker="123456", fact_type="CONTRACT_NEW")[0]
    assert fact.fact_status == "UNPARSED"
    assert fact.locator == "no_table"


def test_unrelated_counterparty_is_not_related():
    html = table(("계약금액", "100억원"), ("계약기간", "2024-01-01 ~ 2024-12-31"),
                 ("회사와의 관계", "해당없음"))
    fact = parse_document_facts(html, rcept_no="20240321000123", ticker="123456",
                                fact_type="CONTRACT_NEW")[0]
    assert fact.counterparty_rel == "UNDISCLOSED"


# -- 주주환원 ----------------------------------------------------------------

def test_dividend_reads_total_and_per_share_amount():
    html = table(("배당구분", "결산배당"), ("배당금총액", "50,000,000,000"), ("주당배당금", "1,000"))
    fact = parse_document_facts(html, rcept_no="20240321000123", ticker="123456",
                                fact_type="DIVIDEND")[0]
    assert fact.amount == 50_000_000_000
    assert fact.shares == 1000          # DPS를 shares 칸에 담는다(원 스펙 재사용)
    assert fact.fact_status == "PARSED"


def test_buyback_decision_and_result_are_not_double_counted():
    facts = [
        {"rcept_no": "20240321000123", "ticker": "123456", "fact_type": "BUYBACK_DECIDE", "amount": "100"},
        {"rcept_no": "20240421000456", "ticker": "123456", "fact_type": "BUYBACK_RESULT", "amount": "90"},
    ]
    kept, flags = dedupe_buybacks(facts)
    assert [f["fact_type"] for f in kept] == ["BUYBACK_RESULT"]
    assert "BUYBACK_DECIDE_DROPPED" in flags


def test_buyback_without_a_result_is_flagged_unfilled():
    facts = [{"rcept_no": "20240321000123", "ticker": "123456", "fact_type": "BUYBACK_DECIDE", "amount": "100"}]
    kept, flags = dedupe_buybacks(facts)
    assert kept and "BUYBACK_UNFILLED" in flags


def test_share_cancel_reads_the_share_count():
    html = table(("소각주식수", "1,500,000주"), ("소각금액", "9,000,000,000"))
    fact = parse_document_facts(html, rcept_no="20240321000123", ticker="123456",
                                fact_type="SHARE_CANCEL")[0]
    assert fact.shares == 1_500_000
    assert fact.amount == 9_000_000_000


# -- CB·유증·시설·출자 -------------------------------------------------------

def test_convertible_bond_reads_face_value_price_and_maturity():
    html = table(("사채의 권면총액", "30,000,000,000"), ("전환가액", "5,000"),
                 ("사채만기일", "2029-03-21"))
    fact = parse_document_facts(html, rcept_no="20240321000123", ticker="123456",
                                fact_type="CB")[0]
    assert fact.amount == 30_000_000_000
    assert fact.conversion_price == 5000
    assert fact.maturity == date(2029, 3, 21)
    assert fact.fact_status == "PARSED"


def test_facility_reads_purpose_and_period():
    html = table(("투자금액", "80,000,000,000"), ("투자목적", "생산시설 증설"),
                 ("투자기간", "2024-04-01 ~ 2026-03-31"))
    fact = parse_document_facts(html, rcept_no="20240321000123", ticker="123456",
                                fact_type="FACILITY")[0]
    assert fact.purpose == "FACILITY"
    assert fact.period_end == date(2026, 3, 31)


def test_stake_invest_marks_the_purpose_as_mna():
    html = table(("취득금액", "20,000,000,000"), ("취득주식수", "400,000"))
    fact = parse_document_facts(html, rcept_no="20240321000123", ticker="123456",
                                fact_type="STAKE_INVEST")[0]
    assert fact.purpose == "MNA"
    assert fact.amount == 20_000_000_000


# -- 부문 매출 ---------------------------------------------------------------

SEGMENT_HTML = table(
    ("부문", "매출액"),
    ("반도체", "1,000억원"),
    ("디스플레이", "400억원"),
    ("합계", "1,400억원"),
)


def test_segment_table_becomes_one_row_per_segment_and_drops_the_total():
    facts = parse_document_facts(SEGMENT_HTML, rcept_no="20240321000123", ticker="123456",
                                 fact_type="SEGMENT_REV")
    assert [f.segment_name for f in facts] == ["반도체", "디스플레이"]
    history = segment_history([f.row() for f in facts])
    assert history["123456"]["20240321000123"]["디스플레이"] == 40_000_000_000


# -- 계약 집계 ---------------------------------------------------------------

def _fact(rcept: str, fact_type: str, amount, *, status="PARSED", ticker="123456"):
    return {
        "rcept_no": rcept, "ticker": ticker, "fact_type": fact_type,
        "amount": "" if amount is None else str(amount), "fact_status": status,
    }


def _available(**pairs):
    return {
        rcept: datetime.strptime(rcept[:8], "%Y%m%d").replace(tzinfo=KST) + timedelta(days=1)
        for rcept in pairs.values()
    }


def test_contract_sum_deducts_cancellations_and_can_go_negative():
    facts = [
        _fact("20240301000001", "CONTRACT_NEW", 1000),
        _fact("20240401000002", "CONTRACT_CANCEL", 1500),
    ]
    total, audit = sum_contracts(
        facts, start_exclusive=date(2024, 1, 1), end_inclusive=date(2024, 12, 31),
        available_by_rcept=_available(a="20240301000001", b="20240401000002"),
        equity_by_ticker={"123456": 10_000},
    )
    assert total == -500          # 0으로 자르지 않는다
    assert audit["used"] == 2


def test_small_contracts_are_filtered_against_equity():
    facts = [_fact("20240301000001", "CONTRACT_NEW", 40), _fact("20240401000002", "CONTRACT_NEW", 60)]
    total, audit = sum_contracts(
        facts, start_exclusive=date(2024, 1, 1), end_inclusive=date(2024, 12, 31),
        available_by_rcept=_available(a="20240301000001", b="20240401000002"),
        equity_by_ticker={"123456": 1_000},
        small_filter_ratio=0.05,
    )
    assert total == 60 and audit["excluded_small"] == 1


def test_missing_equity_falls_back_to_market_cap_and_flags_it():
    facts = [_fact("20240301000001", "CONTRACT_NEW", 600)]
    total, audit = sum_contracts(
        facts, start_exclusive=date(2024, 1, 1), end_inclusive=date(2024, 12, 31),
        available_by_rcept=_available(a="20240301000001"),
        equity_by_ticker={}, marcap_by_ticker={"123456": 10_000},
    )
    assert total == 600
    assert "CONTRACT_FILTER:MARCAP" in audit["flags"]


def test_without_equity_or_marcap_the_subfactor_is_not_applicable():
    facts = [_fact("20240301000001", "CONTRACT_NEW", 600)]
    _total, audit = sum_contracts(
        facts, start_exclusive=date(2024, 1, 1), end_inclusive=date(2024, 12, 31),
        available_by_rcept=_available(a="20240301000001"),
    )
    assert "NA:NO_EQUITY_MARCAP" in audit["flags"]


def test_window_is_exclusive_at_the_start_and_inclusive_at_the_end():
    facts = [_fact("20240101000001", "CONTRACT_NEW", 1000), _fact("20241231000002", "CONTRACT_NEW", 1000)]
    total, _audit = sum_contracts(
        facts, start_exclusive=date(2024, 1, 1), end_inclusive=date(2024, 12, 31),
        available_by_rcept=_available(a="20240101000001", b="20241231000002"),
        equity_by_ticker={"123456": 1},
    )
    # 2024-01-01 접수분의 available_at은 01-02 → 창 안. 2024-12-31 접수분은 2025-01-01 → 창 밖.
    assert total == 1000


def test_undisclosed_and_unparsed_rows_are_counted_not_summed():
    facts = [
        _fact("20240301000001", "CONTRACT_NEW", None, status="UNDISCLOSED"),
        _fact("20240401000002", "CONTRACT_NEW", 1000, status="UNPARSED"),
    ]
    total, audit = sum_contracts(
        facts, start_exclusive=date(2024, 1, 1), end_inclusive=date(2024, 12, 31),
        available_by_rcept=_available(a="20240301000001", b="20240401000002"),
        equity_by_ticker={"123456": 1},
    )
    assert total == 0
    assert audit["pending"] == 1 and audit["unparsed"] == 1


# -- 행 계약 ----------------------------------------------------------------

def test_fact_row_rejects_an_unknown_fact_type():
    with pytest.raises(ValueError):
        FactRow(rcept_no="20240321000123", ticker="123456", fact_type="CONTRACT").row()


def test_fact_row_rejects_a_free_string_counterparty_relation():
    with pytest.raises(ValueError):
        FactRow(rcept_no="20240321000123", ticker="123456", fact_type="CONTRACT_NEW",
                counterparty_rel="계열사").row()


def test_fact_columns_are_fixed():
    fact = parse_document_facts(CONTRACT_HTML, rcept_no="20240321000123", ticker="123456",
                                fact_type="CONTRACT_NEW")[0]
    assert tuple(fact.row()) == DART_FACT_COLUMNS


def test_na_reason_enum_distinguishes_nobody_from_pending():
    assert "NA:NO_NOBODY" in NA_REASONS and "NA:PENDING" in NA_REASONS
