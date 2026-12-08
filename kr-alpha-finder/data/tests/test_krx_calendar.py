"""휴장표 자산 — 2026년 17일·249거래일·게시 시각 3분기 판정.

이 파일이 고정하는 수치는 조이 AF-G0 레드팀(§2)의 교차검증 결과다:
2026년 평일 휴장 17일, 거래일 244일, 2026-01-02~12-03 = 독립 마캡 226세션.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta

import pytest

from data.krx_calendar import (
    FAULT,
    HOLIDAY,
    KST,
    PENDING,
    TRADING,
    UNKNOWN,
    WEEKEND,
    KrxCalendar,
    default_calendar,
)


@pytest.fixture(scope="module")
def cal() -> KrxCalendar:
    return default_calendar()


def test_2026_has_seventeen_weekday_holidays_and_244_trading_days(cal):
    info = cal.describe_range("2026-01-01", "2026-12-31")
    assert len(info["holidays"]) == 17
    assert len(info["trading_days"]) == 244
    assert len(info["weekends"]) == 104
    assert info["unknown_days"] == []
    assert len(info["holidays"]) + len(info["trading_days"]) + len(info["weekends"]) == 365


def test_2026_holiday_list_matches_the_verified_table(cal):
    expected = {
        "2026-01-01", "2026-02-16", "2026-02-17", "2026-02-18", "2026-03-02",
        "2026-05-01", "2026-05-05", "2026-05-25", "2026-06-03", "2026-07-17",
        "2026-08-17", "2026-09-24", "2026-09-25", "2026-10-05", "2026-10-09",
        "2026-12-25", "2026-12-31",
    }
    assert {holiday.day.isoformat() for holiday in cal.holidays if holiday.day.year == 2026} == expected
    assert all(holiday.day.weekday() < 5 for holiday in cal.holidays)


def test_backfill_range_is_249_trading_days_and_17_holidays(cal):
    """2025-12-01~2026-12-07 — 조이 §2.3의 249일(2025 21 + 2026 228)과 같다."""

    info = cal.describe_range("2025-12-01", "2026-12-07")
    assert len(info["trading_days"]) == 249
    assert len(info["holidays"]) == 17
    assert len(info["weekends"]) == 106

    december_2025 = [day for day in info["trading_days"] if day.year == 2025]
    assert len(december_2025) == 21
    assert len([day for day in info["trading_days"] if day.year == 2026]) == 228


def test_marcap_226_sessions_cross_check(cal):
    """2026-01-02~12-03 = 226거래일 — 독립 마캡 세션 수와 차집합 0이었다."""

    assert len(cal.trading_days("2026-01-02", "2026-12-03")) == 226


def test_weekend_is_never_a_trading_day(cal):
    assert cal.status("2026-12-05") == WEEKEND     # 토
    assert cal.status("2026-12-06") == WEEKEND     # 일
    assert cal.is_trading_day("2026-12-05") is False


def test_years_outside_the_table_are_unknown_not_holidays(cal):
    """2015~2024는 검증된 표가 없다 — 휴장으로 확정하지 않는다(추정 금지)."""

    for day in ("2015-01-02", "2019-05-01", "2024-12-31"):
        assert cal.status(day) == UNKNOWN
        assert cal.is_trading_day(day) is None
        verdict = cal.classify_empty(day, datetime(2026, 12, 8, 22, 0, tzinfo=KST))
        assert verdict.kind == FAULT
        assert "달력 미보장" in verdict.reason


def test_2025_november_is_not_covered_but_december_is(cal):
    assert cal.status("2025-11-28") == UNKNOWN     # 금요일이지만 표 없음
    assert cal.status("2025-12-01") == TRADING
    assert cal.status("2025-12-25") == HOLIDAY


def test_classify_empty_three_way(cal):
    now = datetime(2026, 12, 8, 22, 0, tzinfo=KST)

    holiday = cal.classify_empty("2026-10-09", now)
    assert holiday.kind == HOLIDAY and "휴장표" in holiday.reason

    # 12-07(월)의 게시 시한은 12-08(화) 08:00 — 07:59는 보류, 08:00은 장애
    assert cal.classify_empty("2026-12-07", datetime(2026, 12, 8, 7, 59, tzinfo=KST)).kind == PENDING
    fault = cal.classify_empty("2026-12-07", datetime(2026, 12, 8, 8, 0, tzinfo=KST))
    assert fault.kind == FAULT and "게시 시한" in fault.reason

    # 조이 실험 시각(21:31)에도 거래일이 휴장으로 뒤집히지 않는다
    assert cal.classify_empty("2026-12-08", datetime(2026, 12, 8, 21, 31, tzinfo=KST)).kind == PENDING


def test_publication_deadline_skips_weekend_and_holidays(cal):
    # 금요일 → 월요일 08:00
    assert cal.publication_deadline("2026-12-04") == datetime(2026, 12, 7, 8, 0, tzinfo=KST)
    # 목요일 크리스마스 이브 → 12/25(휴장)·주말을 건너 12/28 08:00
    assert cal.publication_deadline("2026-12-24") == datetime(2026, 12, 28, 8, 0, tzinfo=KST)
    assert cal.next_trading_day("2025-12-24") == date(2025, 12, 26)


def test_sources_are_recorded_for_every_holiday(cal):
    assert cal.holidays
    for holiday in cal.holidays:
        assert holiday.reason, holiday
        assert holiday.source in cal.sources, holiday
        assert "http" in cal.sources[holiday.source]
    assert "08:00" in cal.publish_rule
    assert "krx_faq" == cal.publish_source


def test_special_days_are_reported(cal):
    special = cal.special_days("2026-01-01", "2026-01-31")
    assert [item["date"] for item in special] == ["2026-01-02"]
    assert "10:00" in special[0]["reason"]


def test_table_is_data_driven_so_a_year_can_be_added_without_code():
    """표 확장은 데이터 편집이다 — 새 연도를 넣으면 그 해가 보장 구간이 된다."""

    payload = {
        "schema": "krx-calendar-v1",
        "publication": {"publish_time": "08:00", "rule": "익영업일 08:00"},
        "coverage": [{"from": "2019-01-01", "to": "2019-12-31", "state": "full"}],
        "holidays": [{"date": "2019-05-01", "reason": "근로자의 날", "source": "s"}],
        "sources": {"s": "https://example.test"},
    }
    custom = KrxCalendar(payload)
    assert custom.status("2019-05-01") == HOLIDAY
    assert custom.status("2019-05-02") == TRADING
    assert custom.status("2026-10-09") == UNKNOWN       # 이 인스턴스는 2019만 보장


def test_default_calendar_file_has_not_covered_section(cal):
    assert "2015" in cal.not_covered["years"]
    assert "G0-L" in cal.not_covered["reason"] or "L1" in cal.not_covered["reason"]


def test_blocked_dates_are_not_silently_holidays(cal):
    """게시 시한이 지난 거래일의 빈 응답은 언제나 FAULT — 실패가 조용하지 않다."""

    for hour in (8, 9, 15, 18, 21, 23):
        verdict = cal.classify_empty("2026-10-08", datetime(2026, 10, 12, hour, 0, tzinfo=KST))
        assert verdict.kind == FAULT
    # 08:00 이전은 아직 보류다(10-09 휴장 → 게시 시한 10-12 08:00)
    assert cal.classify_empty("2026-10-08", datetime(2026, 10, 12, 7, 59, tzinfo=KST)).kind == PENDING
