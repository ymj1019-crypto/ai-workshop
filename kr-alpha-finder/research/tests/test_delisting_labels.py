"""상장폐지 라벨 — 유니버스 편입·censored 청산·state 제외·합병 절단."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from alpha_finder.delisting import (
    EXCLUDED_STATES,
    Exit,
    break_at_merger,
    censored_ratio,
    is_member_at,
    realised_return,
    resolve_exit,
    usable_price_rows,
)

KST = timezone(timedelta(hours=9))


def bar(day: str, close: float, *, state: str = "NORMAL"):
    return {"data_date": day, "close": close, "state": state}


# -- 유니버스 ----------------------------------------------------------------

def test_a_name_is_a_member_only_while_it_is_listed():
    listing = date(2024, 1, 2)
    delisting = date(2024, 6, 28)
    at = lambda d: datetime(d.year, d.month, d.day, 12, tzinfo=KST)  # noqa: E731
    assert is_member_at(t=at(date(2024, 1, 2)), listing_date=listing, delisting_date=delisting) is True
    assert is_member_at(t=at(date(2024, 6, 27)), listing_date=listing, delisting_date=delisting) is True
    assert is_member_at(t=at(date(2024, 6, 28)), listing_date=listing, delisting_date=delisting) is False
    assert is_member_at(t=at(date(2023, 12, 29)), listing_date=listing, delisting_date=delisting) is False


# -- 수익률에 쓸 수 있는 행 ---------------------------------------------------

def test_cleanup_and_halt_rows_are_not_used_for_returns():
    rows = [bar("2024-06-25", 1000, state="CLEANUP"), bar("2024-06-26", 900, state="HALT"),
            bar("2024-06-24", 1100)]
    usable = usable_price_rows(rows, start=date(2024, 6, 21), end=date(2024, 6, 28))
    assert [r["data_date"] for r in usable] == ["2024-06-24"]
    assert set(EXCLUDED_STATES) == {"CLEANUP", "HALT"}


def test_rows_without_a_price_are_skipped():
    rows = [{"data_date": "2024-06-24", "close": ""}]
    assert usable_price_rows(rows, start=date(2024, 6, 21), end=date(2024, 6, 28)) == []


# -- 청산 -------------------------------------------------------------------

def test_delisting_inside_the_window_is_censored_and_exits_at_the_last_close():
    rows = [bar("2024-06-24", 1000), bar("2024-06-27", 800)]
    exit_ = resolve_exit(rows, ticker="123456", start=date(2024, 6, 21),
                         horizon_end=date(2024, 12, 31), delisting_date=date(2024, 6, 28))
    assert exit_.censored is True
    assert exit_.exit_day == date(2024, 6, 27)
    assert exit_.exit_price == 800
    assert "DELISTED_IN_WINDOW" in exit_.flags


def test_a_name_alive_at_the_horizon_is_not_censored():
    rows = [bar("2024-12-30", 1200)]
    exit_ = resolve_exit(rows, ticker="123456", start=date(2024, 6, 21),
                         horizon_end=date(2024, 12, 31))
    assert exit_.censored is False and exit_.exit_price == 1200


def test_no_price_is_not_a_zero_return():
    exit_ = resolve_exit([], ticker="123456", start=date(2024, 6, 21), horizon_end=date(2024, 12, 31))
    assert exit_.is_exit is False
    assert "NO_PRICE" in exit_.flags
    assert realised_return(1000, exit_) is None


def test_return_is_measured_from_entry_to_exit():
    exit_ = Exit("123456", date(2024, 12, 30), 1200, censored=False)
    assert realised_return(1000, exit_) == pytest.approx(0.2)


def test_censored_ratio_counts_only_resolved_exits():
    exits = [
        Exit("A", date(2024, 6, 27), 1.0, censored=True),
        Exit("B", date(2024, 12, 30), 1.0, censored=False),
        Exit("C", None, None, censored=False),
    ]
    ratio, censored, n = censored_ratio(exits)
    assert (censored, n) == (1, 2)
    assert ratio == pytest.approx(0.5)


# -- 합병 -------------------------------------------------------------------

def test_a_merger_breaks_the_series():
    rows = [bar("2024-01-02", 1000), bar("2024-05-02", 1100), bar("2024-05-03", 2000)]
    kept = break_at_merger(rows, merger_date=date(2024, 5, 3))
    assert [r["data_date"] for r in kept] == ["2024-01-02", "2024-05-02"]


def test_without_a_merger_date_the_series_is_unchanged():
    rows = [bar("2024-01-02", 1000)]
    assert break_at_merger(rows, merger_date=None) == rows
