"""데이터 공급자 테스트 — KIS 응답 정규화·확정봉 규칙·fail-closed.

네트워크는 쓰지 않는다. `FakeClient` 가 KIS 응답 모양(문자열 필드)을 흉내낸다.
"""
from __future__ import annotations

import datetime
import unittest
from unittest import mock
from pathlib import Path

import _support

from protina_curiox import feed
from protina_curiox.config import Config
from protina_curiox.guards import MarketFilterBlocked, QuoteFailed
from protina_curiox.kis import Quote

SAMPLE = Path(__file__).resolve().parents[1] / "sample"
PROTINA = str(SAMPLE / "468530_20261210.json")
CURIOX = str(SAMPLE / "445680_20261210.json")
MARKET = str(SAMPLE / "kosdaq_20261210.json")


def business_days(count: int, end: datetime.date = datetime.date(2026, 12, 10)):
    days, cursor = [], end
    while len(days) < count:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor -= datetime.timedelta(days=1)
    return list(reversed(days))


def stock_rows(count: int, *, price: float = 70_000.0):
    return [{"stck_bsop_date": d.strftime("%Y%m%d"), "stck_oprc": str(price),
             "stck_hgpr": str(price * 1.02), "stck_lwpr": str(price * 0.98),
             "stck_clpr": str(price), "acml_vol": "100000"}
            for d in business_days(count)]


def index_rows(count: int):
    return [{"stck_bsop_date": d.strftime("%Y%m%d"), "bstp_nmix_oprc": "730.0",
             "bstp_nmix_hgpr": "740.0", "bstp_nmix_lwpr": "720.0",
             "bstp_nmix_prpr": "733.78", "acml_vol": "700000"}
            for d in business_days(count)]


class FakeClient:
    def __init__(self, *, stock=None, index=None, index_missing=False, quote=71_700,
                 stock_error=None):
        self._stock = stock if stock is not None else stock_rows(80)
        self._index = index if index is not None else index_rows(70)
        self.index_missing = index_missing
        self._quote = quote
        self.stock_error = stock_error
        self.calls = []

    def daily_bars_paged(self, symbol, *, sessions=200, end=None, max_calls=8):
        self.calls.append(("daily", symbol))
        if self.stock_error:
            raise self.stock_error
        return self._stock

    def index_bars(self, symbol=None, *, sessions=90, end=None, max_calls=6):
        self.calls.append(("index", symbol))
        if self.index_missing:
            raise QuoteFailed("지수 조회 실패")
        return self._index

    def quote(self, symbol):
        return Quote(symbol=symbol, last=self._quote, ask1=self._quote, bid1=self._quote,
                     volume=1000)


class NormalizeTest(unittest.TestCase):
    def test_stock_rows_map_to_bars(self):
        bars = feed.normalize_daily_rows(stock_rows(3))
        self.assertEqual(len(bars), 3)
        self.assertEqual(bars[0].date, "2026-12-08")
        self.assertEqual(bars[-1].close, 70_000)
        self.assertEqual(bars[-1].turnover, 70_000 * 100_000)

    def test_rows_are_sorted_and_deduped(self):
        rows = stock_rows(3)[::-1]
        rows.append(dict(rows[-1], stck_clpr="71,000"))
        bars = feed.normalize_daily_rows(rows)
        self.assertEqual([b.date for b in bars], sorted(b.date for b in bars))
        self.assertEqual(bars[0].close, 71_000, "같은 날짜는 마지막 값")

    def test_bad_rows_are_dropped_but_good_rows_kept(self):
        rows = stock_rows(2) + [
            {"stck_bsop_date": "", "stck_clpr": "1"},                       # 날짜 없음
            {"stck_bsop_date": "20261211", "stck_clpr": "0"},               # 종가 0
            {"stck_bsop_date": "20261212", "stck_oprc": "10", "stck_hgpr": "5",
             "stck_lwpr": "9", "stck_clpr": "7"},                           # 고가<저가
        ]
        self.assertEqual(len(feed.normalize_daily_rows(rows)), 2)

    def test_no_usable_rows_raises(self):
        with self.assertRaises(QuoteFailed):
            feed.normalize_daily_rows([{"stck_bsop_date": ""}])

    def test_index_rows_use_bstp_fields(self):
        bars = feed.normalize_index_rows(index_rows(2))
        self.assertEqual(bars[-1].close, 733.78)
        self.assertEqual(bars[-1].low, 720.0)


class TrimUnconfirmedTest(unittest.TestCase):
    def _bars(self):
        return [feed.Bar(date="2026-12-10", open=1, high=2, low=1, close=2, volume=1),
                feed.Bar(date="2026-12-11", open=1, high=2, low=1, close=2, volume=1)]

    def test_drops_today_before_close_on_weekday(self):
        now = datetime.datetime(2026, 12, 11, 10, 0, tzinfo=feed_mod_kst())
        bars = feed.trim_unconfirmed(self._bars(), now)
        self.assertEqual([b.date for b in bars], ["2026-12-10"])

    def test_keeps_today_after_close(self):
        now = datetime.datetime(2026, 12, 11, 15, 31, tzinfo=feed_mod_kst())
        self.assertEqual(len(feed.trim_unconfirmed(self._bars(), now)), 2)

    def test_keeps_on_weekend(self):
        now = datetime.datetime(2026, 12, 12, 10, 0, tzinfo=feed_mod_kst())
        self.assertEqual(len(feed.trim_unconfirmed(self._bars(), now)), 2)


def feed_mod_kst():
    return feed.now_kst().tzinfo


class SampleFeedTest(unittest.TestCase):
    def test_loads_two_symbols_and_index(self):
        sample = feed.SampleFeed([PROTINA, CURIOX], MARKET)
        prices, market = sample.load(Config())
        self.assertEqual(sorted(prices), ["445680", "468530"])
        self.assertEqual(len(prices["468530"]), 200)
        self.assertEqual(len(market), 200)
        quote = sample.quote("468530")
        self.assertEqual(quote.last, 71_700)

    def test_as_of_trims_bars(self):
        sample = feed.SampleFeed([PROTINA], MARKET, as_of="2026-12-09")
        prices, market = sample.load(Config())
        self.assertEqual(prices["468530"][-1].date, "2026-12-09")
        self.assertEqual(market[-1].date, "2026-12-09")


class LiveFeedTest(unittest.TestCase):
    # 테스트 봉은 2026-12-10 까지 — 그 다음 날 장중(12-11 10:00 KST)을 기준 시각으로 고정한다.
    NOW = datetime.datetime(2026, 12, 11, 10, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=9)))

    def setUp(self):
        patcher = mock.patch.object(feed, "now_kst", lambda: self.NOW)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _feed(self, client, cfg=None):
        return feed.LiveFeed(client, cfg or Config(), sessions=200)

    def test_reads_bars_and_quote(self):
        client = FakeClient()
        livefeed = self._feed(client)
        bars = livefeed.bars("468530")
        self.assertEqual(len(bars), 80)
        self.assertEqual(livefeed.quote("468530").last, 71_700)
        self.assertEqual(livefeed.quote("468530").last, 71_700)
        self.assertEqual([c[0] for c in client.calls].count("daily"), 1, "봉은 한 번만 조회")

    def test_short_history_fails_closed(self):
        with self.assertRaises(QuoteFailed):
            self._feed(FakeClient(stock=stock_rows(30))).bars("468530")

    def test_index_failure_blocks_entries_when_filter_on(self):
        with self.assertRaises(MarketFilterBlocked):
            self._feed(FakeClient(index_missing=True)).load(Config())

    def test_index_failure_is_tolerated_when_filter_off(self):
        cfg = Config()
        cfg.entry.require_market_filter = False
        prices, market = self._feed(FakeClient(index_missing=True)).load(cfg)
        self.assertEqual(market, [])
        self.assertIn("468530", prices)

    def test_short_index_history_blocks_entries(self):
        with self.assertRaises(MarketFilterBlocked):
            self._feed(FakeClient(index=index_rows(20))).load(Config())


class FreshnessTest(unittest.TestCase):
    KST = datetime.timezone(datetime.timedelta(hours=9))

    def _at(self, day, hour=10):
        return datetime.datetime(2026, 12, day, hour, 0, tzinfo=self.KST)

    def test_expected_last_bar_is_previous_weekday(self):
        # 2026-12-23 수 → 12-22 화, 12-21 월 → 12-18 금
        self.assertEqual(feed.expected_last_bar_date(self._at(23)), "2026-12-22")
        self.assertEqual(feed.expected_last_bar_date(self._at(21)), "2026-12-18")
        self.assertEqual(feed.expected_last_bar_date(self._at(20)), "2026-12-18")   # 일요일

    def test_fresh_bars_pass_and_stale_bars_fail(self):
        good = [feed.Bar(date="2026-12-22", open=1, high=1, low=1, close=1, volume=1)]
        self.assertEqual(feed.ensure_fresh_bars(good, now=self._at(23)), good)
        stale = [feed.Bar(date="2026-12-18", open=1, high=1, low=1, close=1, volume=1)]
        with self.assertRaises(QuoteFailed) as ctx:
            feed.ensure_fresh_bars(stale, now=self._at(23))
        self.assertIn("신선도", str(ctx.exception))
        with self.assertRaises(QuoteFailed):
            feed.ensure_fresh_bars([], now=self._at(23))

    def test_livefeed_rejects_stale_stock_bars(self):
        client = FakeClient()
        livefeed = feed.LiveFeed(client, Config(), sessions=200)
        # 기준 시각을 봉 마지막 날(12-10)보다 1주일 뒤로 두면 신선도 가드가 막는다
        later = datetime.datetime(2026, 12, 18, 10, 0, tzinfo=self.KST)
        with mock.patch.object(feed, "now_kst", lambda: later):
            with self.assertRaises(QuoteFailed):
                livefeed.bars("468530")


if __name__ == "__main__":
    unittest.main()
