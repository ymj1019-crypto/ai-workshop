"""Corporate actions: splits, code changes, delistings stay joinable."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from alpha_finder.corporate_actions import (
    CodeChange,
    CorporateAction,
    TickerMap,
    adjust_bars,
    adjust_shares,
    join_on_code_change,
    price_factor,
)
from alpha_finder.schema import KST, PriceBar


def bar(day: date, close: float, ticker: str = "100001") -> PriceBar:
    as_of = datetime(day.year, day.month, day.day, 15, 30, tzinfo=KST)
    return PriceBar(
        ticker=ticker, data_date=day, published_at=day, as_of=as_of,
        source=f"KRX:bar:{ticker}:{day.isoformat()}", first_collected_at=as_of,
        revisions=(), model_version="test-v1", close=close, volume=100, amount=close * 100,
    )


def test_two_for_one_split_keeps_adjusted_series_continuous():
    bars = [bar(date(2026, 11, 25), 20_000), bar(date(2026, 11, 26), 20_200),
            bar(date(2026, 11, 27), 10_100), bar(date(2026, 11, 30), 10_200)]
    split = CorporateAction("SPLIT", "100001", date(2026, 11, 27), ratio=2.0)
    adjusted, factors = adjust_bars(bars, [split])
    closes = [b.adj_close for b in adjusted]
    assert factors[date(2026, 11, 26)] == pytest.approx(0.5)
    assert factors[date(2026, 11, 27)] == pytest.approx(1.0)
    # the raw -50% price drop disappears in the adjusted series
    assert closes[2] / closes[1] - 1 > -0.02
    # raw closes are preserved
    assert [b.close for b in adjusted] == [20_000, 20_200, 10_100, 10_200]


def test_share_count_follows_the_split():
    split = CorporateAction("SPLIT", "100001", date(2026, 11, 27), ratio=2.0)
    assert adjust_shares(1_000_000, [split], before=date(2026, 11, 1)) == 2_000_000
    assert adjust_shares(1_000_000, [split], before=date(2026, 12, 1)) == 1_000_000


def test_reverse_split_factor():
    action = CorporateAction("REVERSE_SPLIT", "100001", date(2026, 11, 27), ratio=0.2)
    assert price_factor(action) == pytest.approx(5.0)


def test_code_change_resolves_with_as_of():
    changes = (
        CodeChange("100001", "100900", date(2026, 6, 1)),
        CodeChange("100900", "101900", date(2026, 9, 1)),
    )
    tickers = TickerMap(changes)
    assert tickers.current("100001", date(2026, 5, 31)) == "100001"
    assert tickers.current("100001", date(2026, 7, 1)) == "100900"
    assert tickers.current("100001") == "101900"
    assert tickers.alias_chain("100001") == ("100001", "100900", "101900")


def test_code_change_join_relabels_and_detects_overlap():
    old = [bar(date(2026, 5, 29), 1_000, "100001"), bar(date(2026, 6, 1), 1_010, "100001")]
    new = [bar(date(2026, 6, 2), 1_020, "100900")]
    change = CodeChange("100001", "100900", date(2026, 6, 2))
    relabelled, fresh = join_on_code_change(old, new, change)
    assert [b.ticker for b in relabelled] == ["100900", "100900"]
    assert relabelled[-1].data_date == date(2026, 6, 1)
    with pytest.raises(ValueError):
        join_on_code_change(old, [bar(date(2026, 5, 29), 1_000, "100900")], change)


def test_alias_cycle_is_refused():
    with pytest.raises(ValueError):
        TickerMap((CodeChange("100001", "100002", date(2026, 1, 1)),
                   CodeChange("100002", "100001", date(2026, 2, 1))))


def test_unknown_action_kind_is_refused():
    with pytest.raises(ValueError):
        CorporateAction("MYSTERY", "100001", date(2026, 1, 1))
