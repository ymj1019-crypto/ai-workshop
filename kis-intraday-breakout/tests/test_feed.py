"""KIS REST 조회 어댑터 · 네이버 분봉 파서 테스트(네트워크 없음)."""
from __future__ import annotations

import json
import unittest

from _support import TempCase

from intraday import feed_naver, feed_rest
from intraday.errors import LiveBlocked, QuoteFailed


class FakeResponse:
    def __init__(self, payload: bytes):
        self.payload = payload

    def read(self) -> bytes:
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        return None


class FakeOpener:
    def __init__(self, payload: dict | bytes = b'{"rt_cd":"0"}'):
        self.payload = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.requests: list = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        return FakeResponse(self.payload)


QUOTE_ENVELOPE = {
    "rt_cd": "0",
    "output": {
        "stck_prpr": "75,500", "stck_oprc": "74,000", "stck_hgpr": "78,800",
        "stck_lwpr": "71,400", "askp1": "75,600", "bidp1": "75,500",
        "askp_rsqn1": "120", "bidp_rsqn1": "80", "acml_vol": "328081",
        "acml_tr_pbmn": "25600000000", "prdy_ctrt": "9.58",
        "vi_cls_code": "0", "trht_yn": "N",
    },
}

MINUTE_ENVELOPE = {
    "rt_cd": "0",
    "output2": [
        {"stck_cntg_hotc": "093200", "stck_prpr": "75200", "stck_oprc": "75000",
         "stck_hgpr": "75300", "stck_lwpr": "74900", "cntg_vol": "1200",
         "acml_vol": "50000", "acml_tr_pbmn": "3700000000"},
        {"stck_cntg_hotc": "093100", "stck_prpr": "75000", "stck_oprc": "74900",
         "stck_hgpr": "75100", "stck_lwpr": "74800", "cntg_vol": "900",
         "acml_vol": "48800", "acml_tr_pbmn": "3610000000"},
        {"stck_cntg_hotc": "", "stck_prpr": ""},
    ],
}


class QuoteParseTest(unittest.TestCase):
    def test_quote_fields(self):
        quote = feed_rest.parse_quote("468530", QUOTE_ENVELOPE)
        self.assertEqual(quote.last, 75_500)
        self.assertEqual(quote.open, 74_000)
        self.assertEqual(quote.ask1, 75_600)
        self.assertEqual(quote.ask1_qty, 120)
        self.assertEqual(quote.volume, 328_081)
        self.assertAlmostEqual(quote.change_pct, 9.58)
        self.assertEqual(quote.spread, 100)
        self.assertFalse(quote.halted)

    def test_quote_halted_flag(self):
        envelope = json.loads(json.dumps(QUOTE_ENVELOPE))
        envelope["output"]["trht_yn"] = "Y"
        self.assertTrue(feed_rest.parse_quote("468530", envelope).halted)

    def test_quote_error_code(self):
        with self.assertRaises(QuoteFailed):
            feed_rest.parse_quote("468530", {"rt_cd": "1", "msg1": "실패"})

    def test_quote_zero_price(self):
        envelope = {"rt_cd": "0", "output": {"stck_prpr": "0"}}
        with self.assertRaises(QuoteFailed):
            feed_rest.parse_quote("468530", envelope)


class MinuteParseTest(unittest.TestCase):
    def test_bars_are_sorted_and_parsed(self):
        bars = feed_rest.parse_minute_bars("468530", MINUTE_ENVELOPE)
        self.assertEqual([bar.hhmm for bar in bars], [931, 932])
        self.assertEqual(bars[0].volume, 900)
        self.assertEqual(bars[1].open, 75_000)

    def test_error_code(self):
        with self.assertRaises(QuoteFailed):
            feed_rest.parse_minute_bars("468530", {"rt_cd": "1"})

    def test_daily_rows_sorted(self):
        envelope = {"rt_cd": "0", "output2": [
            {"stck_bsop_date": "20261211", "stck_clpr": "68900"},
            {"stck_bsop_date": "", "stck_clpr": ""},
            {"stck_bsop_date": "20261210", "stck_clpr": "72300"},
        ]}
        rows = feed_rest.parse_daily_rows(envelope)
        self.assertEqual([r["stck_bsop_date"] for r in rows], ["20261210", "20261211"])


class TransportTest(unittest.TestCase):
    def test_get_only_with_whitelist(self):
        opener = FakeOpener({"rt_cd": "0", "output": {}})
        transport = feed_rest.ReadOnlyTransport(access_token="t", opener=opener)
        envelope = transport(feed_rest.BASE_URL_LIVE, feed_rest.PATH_PRICE,
                             feed_rest.TR_PRICE, feed_rest.price_params("468530"), None)
        self.assertEqual(envelope["rt_cd"], "0")
        request = opener.requests[0]
        self.assertEqual(request.method, "GET")
        self.assertIn("FID_INPUT_ISCD=468530", request.full_url)
        self.assertEqual(request.headers.get("Tr_id"), feed_rest.TR_PRICE)

    def test_body_rejected(self):
        transport = feed_rest.ReadOnlyTransport(access_token="t", opener=FakeOpener())
        with self.assertRaises(LiveBlocked):
            transport(feed_rest.BASE_URL_LIVE, feed_rest.PATH_PRICE, feed_rest.TR_PRICE,
                      {"a": 1}, {"PDNO": "468530"})

    def test_order_tr_rejected(self):
        transport = feed_rest.ReadOnlyTransport(access_token="t", opener=FakeOpener())
        with self.assertRaises(LiveBlocked):
            transport(feed_rest.BASE_URL_LIVE, "/uapi/domestic-stock/v1/trading/order-cash",
                      "TTTC0802U", {}, None)

    def test_missing_token(self):
        transport = feed_rest.ReadOnlyTransport(access_token="", opener=FakeOpener())
        with self.assertRaises(QuoteFailed):
            transport(feed_rest.BASE_URL_LIVE, feed_rest.PATH_PRICE, feed_rest.TR_PRICE, {}, None)

    def test_token_cache_read_only(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "token_cache.json"
            cache.write_text(json.dumps({"access_token": "abc", "expires_at": 9_999_999_999}),
                             encoding="utf-8")
            self.assertEqual(feed_rest.token_from_swing_cache(tmp), "abc")
            cache.write_text(json.dumps({"access_token": "abc", "expires_at": 1}),
                             encoding="utf-8")
            self.assertEqual(feed_rest.token_from_swing_cache(tmp), "")

    def test_missing_token_cache_is_empty(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(feed_rest.token_from_swing_cache(tmp), "")

    def test_corrupt_token_cache_is_empty(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "token_cache.json").write_text("oops", encoding="utf-8")
            self.assertEqual(feed_rest.token_from_swing_cache(tmp), "")


class BuildFeedTest(TempCase):
    def test_without_token_fails_closed(self):
        with self.assertRaises(QuoteFailed):
            feed_rest.build_feed(self.cfg, environ={})

    def test_with_env_token(self):
        feed = feed_rest.build_feed(self.cfg, environ={"KIS_ACCESS_TOKEN": "t"},
                                    opener=FakeOpener({"rt_cd": "0", "output": QUOTE_ENVELOPE["output"]}))
        self.assertEqual(feed.quote("468530").last, 75_500)

    def test_symbol_guard(self):
        feed = feed_rest.build_feed(self.cfg, environ={"KIS_ACCESS_TOKEN": "t"})
        with self.assertRaises(Exception):
            feed.quote("005930")


class PagedMinuteTest(unittest.TestCase):
    def test_walks_back_until_floor(self):
        pages = {
            "153000": [931, 932, 933],
            "093100": [900, 901, 902],
        }

        class Feed(feed_rest.RestFeed):
            def minute_bars(self, symbol, hour="153000"):
                from intraday.bars1m import Bar
                return [Bar(hhmm=h, open=1, high=1, low=1, close=1, volume=1)
                        for h in pages.get(hour, [])]

        feed = Feed(cfg=None, transport=None)
        bars = feed.minute_bars_paged("468530", max_calls=5)
        self.assertEqual([bar.hhmm for bar in bars], [900, 901, 902, 931, 932, 933])

    def test_stops_when_page_repeats(self):
        from intraday.bars1m import Bar

        class Feed(feed_rest.RestFeed):
            calls = 0

            def minute_bars(self, symbol, hour="153000"):
                Feed.calls += 1
                return [Bar(hhmm=931, open=1, high=1, low=1, close=1, volume=1)]

        feed = Feed(cfg=None, transport=None)
        bars = feed.minute_bars_paged("468530", max_calls=5)
        self.assertEqual(len(bars), 1)
        self.assertEqual(Feed.calls, 2)     # 같은 페이지가 오면 멈춘다


MINUTE_XML = """<?xml version="1.0" encoding="EUC-KR" ?>
<protocol><chartdata symbol="468530" count="4" timeframe="minute">
<item data="202612140900|null|null|null|72300|10693" />
<item data="202612140901|null|null|null|72400|12000" />
<item data="202612141530|null|null|null|77100|252699" />
<item data="202612141959|null|null|null|77000|257978" />
</chartdata></protocol>"""

DAILY_TEXT = """[['날짜', '시가', '고가', '저가', '종가', '거래량', '외국인소진율'],
["20261210", 70300, 75700, 68700, 72300, 285999, 3.89],
["20261211", 68500, 74400, 67000, 68900, 260993, 4.03]]
"""


class NaverParseTest(unittest.TestCase):
    def test_minute_payload_keeps_session_only(self):
        days = feed_naver.parse_minute_payload(MINUTE_XML, "468530")
        self.assertEqual(list(days), ["2026-12-14"])
        self.assertEqual([row[0] for row in days["2026-12-14"]], [900, 901, 1530])

    def test_daily_payload(self):
        rows = feed_naver.parse_daily_payload(DAILY_TEXT)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[-1]["close"], 68_900)
        self.assertEqual(rows[-1]["date"], "2026-12-11")

    def test_build_sample_derives_minute_volume(self):
        sample = feed_naver.build_sample("468530", MINUTE_XML, DAILY_TEXT, fetched_at="now")
        bars = sample.bars("2026-12-14")
        self.assertEqual(bars[0].volume, 10_693)          # 첫 봉 = 누적 그대로
        self.assertEqual(bars[1].volume, 1_307)           # 12,000 − 10,693
        self.assertEqual(bars[1].open, 72_300)            # 시가 = 직전 종가
        self.assertEqual(len(sample.daily), 2)

    def test_build_sample_without_minutes_fails(self):
        with self.assertRaises(QuoteFailed):
            feed_naver.build_sample("468530", "<empty/>", DAILY_TEXT)

    def test_sample_roundtrip(self):
        sample = feed_naver.build_sample("468530", MINUTE_XML, DAILY_TEXT, fetched_at="now")
        revived = feed_naver.SymbolSample.from_dict(sample.to_dict())
        self.assertEqual([b.hhmm for b in revived.bars("2026-12-14")],
                         [b.hhmm for b in sample.bars("2026-12-14")])


class DailyStatsTest(unittest.TestCase):
    def setUp(self):
        self.daily = [{"date": f"2026-11-{day:02d}", "open": 100, "high": 110, "low": 90,
                       "close": 100 + day, "volume": 1000 * day} for day in range(1, 21)]
        self.daily.append({"date": "2026-12-14", "open": 200, "high": 300, "low": 100,
                           "close": 250, "volume": 9_999})

    def test_uses_prior_days_only(self):
        stats = feed_naver.daily_stats(self.daily, "2026-12-14")
        self.assertEqual(stats.prev_close, 120.0)          # 11-20 종가 = 120
        self.assertEqual(stats.prev_high, 110.0)
        self.assertEqual(stats.sessions, 20)
        self.assertAlmostEqual(stats.ma5, (116 + 117 + 118 + 119 + 120) / 5)
        self.assertNotEqual(stats.avg_volume_20, 9_999)

    def test_avg_volume_and_turnover(self):
        stats = feed_naver.daily_stats(self.daily, "2026-12-14")
        expected = sum(1000 * day for day in range(1, 21)) / 20
        self.assertAlmostEqual(stats.avg_volume_20, expected)

    def test_empty_history(self):
        stats = feed_naver.daily_stats([], "2026-12-14")
        self.assertEqual(stats.prev_close, 0.0)
        self.assertEqual(stats.sessions, 0)


if __name__ == "__main__":
    unittest.main()
