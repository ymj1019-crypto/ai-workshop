"""DART 공시 원장 — rcept_no·available_at 3단·정정 8값·PIT 값 선택.

네트워크 없이 순수 함수만 검사한다. 정정/철회의 "시점별 값"이 이 원장의 핵심이다.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from data.dart_ledger import (
    CORRECTION_TYPES,
    DART_FILING_COLUMNS,
    FilingRow,
    available_at,
    classify_correction,
    count_correction_types,
    effective_facts,
    filing_from_list_row,
    link_corrections,
    merge_duplicate_filings,
    rcept_dt_from_rcept_no,
    resolve_ticker,
    strip_correction_prefix,
)

KST = timezone(timedelta(hours=9))


def filing(
    rcept_no: str,
    *,
    report_nm: str = "단일판매ㆍ공급계약체결",
    rm: str = "",
    corp: str = "00123456",
    stock: str = "123456",
    ty: str = "B",
) -> FilingRow:
    return filing_from_list_row(
        {
            "corp_code": corp,
            "stock_code": stock,
            "report_nm": report_nm,
            "rcept_no": rcept_no,
            "rcept_dt": rcept_no[:8],
            "rm": rm,
            "corp_cls": "K",
            "flr_nm": "가상회사",
        },
        pblntf_ty=ty,
        collected_at="2026-12-08T21:00:00+09:00",
    )


# -- rcept_no / 접두어 ------------------------------------------------------

def test_rcept_no_prefix_is_the_receipt_date():
    assert rcept_dt_from_rcept_no("20260701000606") == date(2026, 7, 1)


@pytest.mark.parametrize("bad", ["2026070", "2026070100060a", ""])
def test_rcept_no_must_be_14_digits(bad):
    with pytest.raises(ValueError):
        rcept_dt_from_rcept_no(bad)


def test_rcept_no_with_impossible_date_is_rejected():
    with pytest.raises(ValueError):
        rcept_dt_from_rcept_no("20260231000001")


@pytest.mark.parametrize(
    "name,kind",
    [
        ("단일판매ㆍ공급계약체결", "NONE"),
        ("[기재정정]단일판매ㆍ공급계약체결", "CORRECTION"),
        ("[첨부정정]사업보고서", "ATTACH_FIX"),
        ("[첨부추가]사업보고서", "ATTACH_ADD"),
        ("[정정명령부과]분기보고서", "ORDER_CORRECT"),
        ("[정정제출요구]분기보고서", "REQUEST_CORRECT"),
        ("[발행조건확정]전환사채권발행결정", "TERMS_FIX"),
    ],
)
def test_correction_prefixes_map_to_the_six_classes(name, kind):
    assert classify_correction(name, "") == kind


def test_withdrawal_wins_over_prefix():
    assert classify_correction("[기재정정]단일판매ㆍ공급계약체결", "철") == "WITHDRAWAL"


def test_unknown_prefix_is_not_guessed_as_correction():
    assert classify_correction("[별도공지]사업보고서", "") == "NONE"
    assert strip_correction_prefix("[별도공지]사업보고서")[0] == ""


def test_correction_enum_has_exactly_eight_values():
    assert len(CORRECTION_TYPES) == 8
    assert set(CORRECTION_TYPES) == {
        "NONE", "CORRECTION", "ATTACH_FIX", "ATTACH_ADD",
        "ORDER_CORRECT", "REQUEST_CORRECT", "TERMS_FIX", "WITHDRAWAL",
    }


# -- available_at 3단 -------------------------------------------------------

def test_available_at_default_is_next_midnight():
    assert available_at(date(2024, 3, 21)) == datetime(2024, 3, 22, 0, 0, tzinfo=KST)


def test_available_at_after_close_uses_1800_same_day():
    assert available_at(date(2024, 3, 21), after_close=True) == datetime(2024, 3, 21, 18, 0, tzinfo=KST)


def test_available_at_precise_receipt_time_is_kst():
    moment = datetime(2024, 3, 21, 17, 42, tzinfo=KST)
    assert available_at(date(2024, 3, 21), receipt_time=moment) == moment


def test_available_at_naive_receipt_time_is_read_as_kst():
    naive = datetime(2024, 3, 21, 9, 5)
    assert available_at(date(2024, 3, 21), receipt_time=naive).tzinfo is not None
    assert available_at(date(2024, 3, 21), receipt_time=naive) == datetime(2024, 3, 21, 9, 5, tzinfo=KST)


# -- ticker 결정 ------------------------------------------------------------

def test_ticker_comes_from_response_stock_code():
    ticker, market, notes = resolve_ticker("060310", "00123456")
    assert (ticker, market) == ("060310", "")
    assert notes == ()


def test_ticker_falls_back_to_corp_map_latest_snapshot():
    ticker, market, notes = resolve_ticker("", "00123456", corp_map={"00123456": "900001"})
    assert ticker == "900001"
    assert "TICKER_FROM_CORP_MAP" in notes


def test_ticker_missing_moves_the_row_to_etc_without_a_ticker():
    ticker, market, notes = resolve_ticker("", "00123456")
    assert (ticker, market) == ("", "ETC")
    assert "NO_STOCK_CODE" in notes


# -- 중복·정정 연결 ---------------------------------------------------------

def test_same_rcept_no_in_two_type_queries_merges_with_plus():
    a = filing("20240321000001", ty="I")
    b = filing("20240321000001", ty="B")
    merged = merge_duplicate_filings([b, a])
    assert len(merged) == 1
    assert merged[0].pblntf_ty_q == "B+I"


def test_same_rcept_no_with_different_content_merges_and_flags_the_conflict():
    """의미 변경(2026-12-09 접수일 규칙): 예외로 배치를 중단하지 않는다.

    같은 접수번호의 응답이 다른 값을 주면 **최신 응답 값을 쓰고** 응답 개수를
    남기며, 모순은 ``MERGE_CONFLICT:<필드>`` 노트로 드러낸다(조용히 덮지 않는다).
    중단은 접수일을 판정할 수 없을 때만이다.
    """

    a = filing("20240321000001", report_nm="단일판매ㆍ공급계약체결")
    b = filing("20240321000001", report_nm="유상증자결정")
    merged = merge_duplicate_filings([a, b])
    assert len(merged) == 1
    assert merged[0].report_nm == "유상증자결정"          # 최신 응답 값
    assert merged[0].response_count == 2                  # 응답 이력은 남는다
    assert "MERGE_CONFLICT:report_nm" in merged[0].notes  # 조용히 넘기지 않는다


def test_correction_links_to_the_original_filing():
    original = filing("20240321000001")
    correction = filing("20240509000002", report_nm="[기재정정]단일판매ㆍ공급계약체결")
    linked = {row.rcept_no: row for row in link_corrections([original, correction])}
    assert linked["20240509000002"].parent_rcept_no == "20240321000001"
    assert linked["20240321000001"].parent_rcept_no == ""


def test_correction_without_original_is_marked_orphan_not_invented():
    orphan = filing("20240509000002", report_nm="[기재정정]단일판매ㆍ공급계약체결")
    linked = link_corrections([orphan])[0]
    assert linked.parent_rcept_no == ""
    assert "ORPHAN_CORRECTION" in linked.notes


def test_count_correction_types_reports_every_enum_value():
    rows = [filing("20240321000001"), filing("20240509000002", report_nm="[기재정정]단일판매ㆍ공급계약체결")]
    counts = count_correction_types(rows)
    assert counts["NONE"] == 1 and counts["CORRECTION"] == 1
    assert set(counts) == set(CORRECTION_TYPES)


# -- PIT 값 선택 ------------------------------------------------------------

def _facts(*pairs):
    return [
        {"rcept_no": rcept, "ticker": "123456", "fact_type": "CONTRACT_NEW", "amount": str(amount),
         "parent_rcept_no": parent}
        for rcept, amount, parent in pairs
    ]


def _filings():
    original = filing("20240301000001")
    correction = filing("20240501000002", report_nm="[기재정정]단일판매ㆍ공급계약체결")
    withdrawal = filing("20240701000003", report_nm="단일판매ㆍ공급계약체결", rm="철")
    return [original, correction, withdrawal]


def test_before_correction_the_original_value_is_used():
    facts = _facts(("20240301000001", 1000, ""), ("20240501000002", 700, "20240301000001"))
    selected, _dropped = effective_facts(facts, _filings(), datetime(2024, 4, 15, tzinfo=KST))
    assert [f["rcept_no"] for f in selected] == ["20240301000001"]


def test_after_correction_only_the_new_amount_counts():
    facts = _facts(("20240301000001", 1000, ""), ("20240501000002", 700, "20240301000001"))
    selected, _dropped = effective_facts(facts, _filings(), datetime(2024, 6, 1, tzinfo=KST))
    assert [f["rcept_no"] for f in selected] == ["20240501000002"]
    assert "RESTATED" in selected[0]["flags"].split(",")


def test_withdrawal_removes_the_value_only_after_its_own_availability():
    facts = _facts(("20240301000001", 1000, ""))
    filings = [filing("20240301000001"), filing("20240701000003", rm="철")]
    before, _ = effective_facts(facts, filings, datetime(2024, 6, 1, tzinfo=KST))
    after, dropped = effective_facts(facts, filings, datetime(2024, 7, 15, tzinfo=KST))
    assert len(before) == 1
    assert after == [] and dropped == ["20240301000001"]


def test_correction_without_a_parsed_fact_drops_the_stale_value():
    """정정본 금액을 아직 못 읽었으면 옛 값을 이어 쓰지 않는다(보수)."""

    facts = _facts(("20240301000001", 1000, ""))
    selected, dropped = effective_facts(facts, _filings(), datetime(2024, 6, 1, tzinfo=KST))
    assert selected == [] and dropped == ["20240301000001"]


def test_future_filing_does_not_reach_an_earlier_query():
    facts = _facts(("20240301000001", 1000, ""))
    selected, _ = effective_facts(facts, _filings(), datetime(2024, 2, 1, tzinfo=KST))
    assert selected == []


def test_attach_fix_keeps_the_value_and_adds_history_only():
    original = filing("20240301000001")
    attach = filing("20240401000009", report_nm="[첨부정정]단일판매ㆍ공급계약체결")
    facts = _facts(("20240301000001", 1000, ""))
    selected, _ = effective_facts(facts, [original, attach], datetime(2024, 5, 1, tzinfo=KST))
    assert [f["rcept_no"] for f in selected] == ["20240301000001"]


def test_order_correct_flags_without_replacing_the_value():
    original = filing("20240301000001")
    order = filing("20240401000009", report_nm="[정정명령부과]단일판매ㆍ공급계약체결")
    facts = _facts(("20240301000001", 1000, ""))
    selected, _ = effective_facts(facts, [original, order], datetime(2024, 5, 1, tzinfo=KST))
    assert [f["rcept_no"] for f in selected] == ["20240301000001"]
    assert "ORDER_CORRECTED" in selected[0]["flags"].split(",")


def test_terms_fix_defines_a_new_value_from_its_own_date():
    original = filing("20240301000001", report_nm="전환사채권발행결정")
    terms = filing("20240401000009", report_nm="[발행조건확정]전환사채권발행결정")
    facts = _facts(("20240301000001", 1000, ""), ("20240401000009", 900, "20240301000001"))
    selected, _ = effective_facts(facts, [original, terms], datetime(2024, 5, 1, tzinfo=KST))
    assert [f["rcept_no"] for f in selected] == ["20240401000009"]


# -- 행 계약 ----------------------------------------------------------------

def test_rm_ascollected_is_preserved_verbatim():
    row = filing("20240701000003", report_nm="단일판매ㆍ공급계약체결", rm="철")
    assert row.rm_ascollected == "철"
    assert row.row()["rm_ascollected"] == "철"


def test_row_rejects_rcept_dt_that_disagrees_with_rcept_no():
    row = filing("20240301000001")
    broken = FilingRow(**{**row.__dict__, "rcept_dt": date(2024, 3, 2)})
    with pytest.raises(ValueError):
        broken.row()


def test_filing_columns_are_fixed():
    row = filing("20240301000001").row()
    assert tuple(row) == DART_FILING_COLUMNS
