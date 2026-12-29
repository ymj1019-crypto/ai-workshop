"""KIS REST 조회 어댑터 · 네이버 분봉 파서 테스트(네트워크 없음)."""
from __future__ import annotations

import json
import unittest
import urllib.parse
from datetime import date, timedelta
from pathlib import Path

from unittest.mock import patch

from _support import TempCase

from intraday import feed_naver, feed_rest
from intraday.gates import resolve_prev_close
from intraday.watch import KisShadowFeed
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


KIS_LIVE = json.loads(Path(__file__).with_name("kis_live_20261229_0901.json").read_text(
    encoding="utf-8"))
QUOTE_ENVELOPE = KIS_LIVE["price"]


# 공식 주식당일분봉조회(v1_국내주식-022)의 체결 시각 필드는 stck_cntg_hour 다.
MINUTE_ENVELOPE = {
    "rt_cd": "0",
    "output2": [
        {"stck_cntg_hour": "093200", "stck_prpr": "75200", "stck_oprc": "75000",
         "stck_hgpr": "75300", "stck_lwpr": "74900", "cntg_vol": "1200",
         "acml_vol": "50000", "acml_tr_pbmn": "3700000000"},
        {"stck_cntg_hour": "093100", "stck_prpr": "75000", "stck_oprc": "74900",
         "stck_hgpr": "75100", "stck_lwpr": "74800", "cntg_vol": "900",
         "acml_vol": "48800", "acml_tr_pbmn": "3610000000"},
        {"stck_cntg_hour": "", "stck_prpr": ""},
    ],
}


class QuoteParseTest(unittest.TestCase):
    def test_quote_fields(self):
        quote = feed_rest.parse_quote("468530", QUOTE_ENVELOPE)
        self.assertEqual((quote.last, quote.open, quote.volume), (110_700, 108_000, 1_000))
        self.assertEqual((quote.ask1, quote.bid1, quote.ask1_qty, quote.bid1_qty), (0, 0, 0, 0))
        self.assertAlmostEqual(quote.change_pct, 2.50)
        self.assertFalse(quote.vi_active)
        self.assertFalse(quote.halted)
        self.assertEqual(quote.prev_close, 108_000)
        self.assertEqual(quote.to_dict()["prev_close"], 108_000)

    def test_quote_halted_flag(self):
        for field, values in (("temp_stop_yn", ("Y", None, "", "?")),
                              ("iscd_stat_cls_code", ("58", None, ""))):
            for value in values:
                with self.subTest(field=field, value=value):
                    out = dict(QUOTE_ENVELOPE["output"])
                    if value is None:
                        del out[field]
                    else:
                        out[field] = value
                    self.assertTrue(feed_rest.parse_quote("468530", {**QUOTE_ENVELOPE, "output": out}).halted)

    def test_non_halt_status_codes(self):
        for code in ("00", "51", "52", "53", "54", "55", "56", "57", "59"):
            with self.subTest(code=code):
                out = {**QUOTE_ENVELOPE["output"], "iscd_stat_cls_code": code, "trht_yn": "Y"}
                self.assertFalse(feed_rest.parse_quote("468530", {**QUOTE_ENVELOPE, "output": out}).halted)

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

    def test_legacy_hotc_alias_still_parses(self):
        """구 fixture 호환 — 예전 오타 키(stck_cntg_hotc)도 받는다."""
        envelope = {"rt_cd": "0", "output2": [
            {"stck_cntg_hotc": "093100", "stck_prpr": "75000", "cntg_vol": "900"}]}
        bars = feed_rest.parse_minute_bars("468530", envelope)
        self.assertEqual([bar.hhmm for bar in bars], [931])

    def test_duplicate_minute_rows_are_merged_keeping_first(self):
        envelope = {"rt_cd": "0", "output2": [
            {"stck_cntg_hour": "093100", "stck_prpr": "75000", "cntg_vol": "900"},
            {"stck_cntg_hour": "093100", "stck_prpr": "74000", "cntg_vol": "100"},
            {"stck_cntg_hour": "093000", "stck_prpr": "74800", "cntg_vol": "500"}]}
        bars = feed_rest.parse_minute_bars("468530", envelope)
        self.assertEqual([bar.hhmm for bar in bars], [930, 931])
        self.assertEqual(len(bars), 2)
        self.assertEqual(bars[1].close, 75_000)         # 먼저 온(최신) 행 유지
        self.assertEqual(bars[1].volume, 900)

    def test_rows_without_official_hour_field_are_dropped(self):
        envelope = {"rt_cd": "0", "output2": [
            {"stck_prpr": "75000", "cntg_vol": "900"}, {"stck_cntg_hour": "093000"}]}
        self.assertEqual(feed_rest.parse_minute_bars("468530", envelope), [])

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
        self.assertEqual([r["date"] for r in rows], ["2026-12-10", "2026-12-11"])


class KisDailyKeyAlignmentTest(unittest.TestCase):
    """레드팀 지적 1번 — KIS 일봉이 `daily_stats` 와 같은 키·같은 날짜 형식을 내는가."""

    ENVELOPE = {"rt_cd": "0", "output2": [
        {"stck_bsop_date": "20261211", "stck_oprc": "68,500", "stck_hgpr": "74,400",
         "stck_lwpr": "67,000", "stck_clpr": "68,900", "acml_vol": "260,993"},
        {"stck_bsop_date": "20261210", "stck_oprc": "70,300", "stck_hgpr": "75,700",
         "stck_lwpr": "68,700", "stck_clpr": "72,300", "acml_vol": "285,999"},
        {"stck_bsop_date": "20261214", "stck_oprc": "74,000", "stck_hgpr": "79,200",
         "stck_lwpr": "71,400", "stck_clpr": "77,100", "acml_vol": "328,081"},
    ]}

    def test_keys_match_naver_parser(self):
        rows = feed_rest.parse_daily_rows(self.ENVELOPE)
        bought = feed_naver.parse_daily_payload(DAILY_TEXT)
        self.assertEqual(set(rows[0]), set(bought[0]))
        self.assertEqual([r["date"] for r in rows], ["2026-12-10", "2026-12-11", "2026-12-14"])
        self.assertEqual(rows[-1]["close"], 77_100.0)
        self.assertEqual(rows[-1]["volume"], 328_081)

    def test_prev_close_is_extracted(self):
        """전일 종가가 0으로 읽혀 항상 차단되던 버그의 회귀 방지."""
        rows = feed_rest.parse_daily_rows(self.ENVELOPE)
        stats = feed_naver.daily_stats(rows, "2026-12-14")
        self.assertEqual(stats.prev_close, 68_900.0)      # 12/11 종가
        self.assertEqual(stats.prev_high, 74_400.0)
        self.assertEqual(stats.sessions, 2)

    def test_zero_close_rows_are_dropped(self):
        envelope = {"rt_cd": "0", "output2": [
            {"stck_bsop_date": "20261211", "stck_clpr": "0"},
            {"stck_bsop_date": "20261210", "stck_clpr": "72,300"},
        ]}
        rows = feed_rest.parse_daily_rows(envelope)
        self.assertEqual([r["date"] for r in rows], ["2026-12-10"])

    def test_index_daily_rows(self):
        envelope = {"rt_cd": "0", "output2": [
            {"stck_bsop_date": "20261211", "bstp_nmix_prpr": "707.88"},
            {"stck_bsop_date": "20261210", "bstp_nmix_prpr": "733.78"},
            {"stck_bsop_date": "", "bstp_nmix_prpr": ""},
        ]}
        rows = feed_rest.parse_index_rows(envelope)
        self.assertEqual([r["date"] for r in rows], ["2026-12-10", "2026-12-11"])
        self.assertEqual(rows[-1]["close"], 707.88)

    def test_index_call_uses_whitelisted_tr(self):
        opener = FakeOpener({"rt_cd": "0", "output2": []})
        transport = feed_rest.ReadOnlyTransport(access_token="t", opener=opener)
        feed = feed_rest.RestFeed(cfg=None, transport=transport)
        feed.index_daily("20260101", "20261214")
        request = opener.requests[0]
        self.assertEqual(request.headers.get("Tr_id"), feed_rest.TR_INDEX_DAILY)
        self.assertIn(feed_rest.PATH_INDEX_DAILY, request.full_url)
        self.assertEqual(request.method, "GET")
        query = urllib.parse.parse_qs(urllib.parse.urlparse(request.full_url).query)
        self.assertEqual(set(query), {"FID_COND_MRKT_DIV_CODE", "FID_INPUT_ISCD",
                                      "FID_INPUT_DATE_1", "FID_INPUT_DATE_2",
                                      "FID_PERIOD_DIV_CODE"})   # 공식 5개만


class PagedIndexDailyTest(unittest.TestCase):
    """지수 일봉 FHKUP03500100 은 1회 최대 50건 — 과거로 밀며 반복 조회해 MA60 을 채운다."""

    @staticmethod
    def business_days(count: int, end: date) -> list[date]:
        days: list[date] = []
        cursor = end
        while len(days) < count:
            if cursor.weekday() < 5:
                days.append(cursor)
            cursor -= timedelta(days=1)
        return sorted(days)

    class PagedOpener:
        """요청 종료일(FID_INPUT_DATE_2)에서 거꾸로 50행씩 잘라 응답하는 가짜 opener."""

        def __init__(self, days: list[date], *, fixed: list[dict] | None = None):
            self.days = sorted(days)
            self.fixed = fixed
            self.requests: list = []

        def __call__(self, request, timeout=None):
            self.requests.append(request)
            if self.fixed is not None:
                rows = self.fixed
            else:
                query = urllib.parse.parse_qs(urllib.parse.urlparse(request.full_url).query)
                start = query.get("FID_INPUT_DATE_1", [""])[0]
                end = query.get("FID_INPUT_DATE_2", [""])[0]
                window = [d for d in self.days if start <= d.strftime("%Y%m%d") <= end]
                rows = [{"stck_bsop_date": d.strftime("%Y%m%d"),
                         "bstp_nmix_prpr": f"{1000 + i:.2f}"} for i, d in enumerate(window[-50:])]
            return FakeResponse(json.dumps({"rt_cd": "0", "output2": rows}).encode())

    def make_feed(self, opener) -> feed_rest.RestFeed:
        transport = feed_rest.ReadOnlyTransport(access_token="t", opener=opener)
        return feed_rest.RestFeed(cfg=None, transport=transport)

    def test_pages_back_until_60_sessions_are_available(self):
        from intraday import gates
        day_end = date(2026, 12, 11)                  # 12/14(월)의 직전 거래일
        opener = self.PagedOpener(self.business_days(120, day_end))
        rows = self.make_feed(opener).index_daily("20260101", "20261214")
        self.assertEqual(len(rows), feed_rest.INDEX_DAILY_TARGET_SESSIONS)   # 100거래일
        dates = [row["date"] for row in rows]
        self.assertEqual(dates, sorted(dates))
        self.assertEqual(len(dates), len(set(dates)))                        # 중복 제거
        self.assertEqual(len(opener.requests), 2)                            # 50건 × 2페이지
        self.assertTrue(all(r.headers.get("Tr_id") == feed_rest.TR_INDEX_DAILY
                            for r in opener.requests))
        state = gates.market_filter_state(rows, "2026-12-14")
        self.assertTrue(state.known)                                         # UNKNOWN 아님
        self.assertEqual(state.sessions, 100)

    def test_dedupes_overlapping_rows_across_pages(self):
        days = self.business_days(80, date(2026, 12, 11))
        overlap = [{"stck_bsop_date": d.strftime("%Y%m%d"), "bstp_nmix_prpr": "1500.00"}
                   for d in days[-50:]]
        opener = self.PagedOpener(days, fixed=overlap)  # 같은 페이지를 계속 돌려줌
        rows = self.make_feed(opener).index_daily("20260101", "20261214")
        self.assertEqual(len(rows), 50)                 # 새 날짜 0 → 중복 제거 후 멈춤
        self.assertEqual(len(opener.requests), 2)        # 무한 호출 방지

    def test_respects_max_pages(self):
        days = self.business_days(120, date(2026, 12, 11))
        opener = self.PagedOpener(days)
        rows = self.make_feed(opener).index_daily("20260101", "20261214", max_pages=1)
        self.assertEqual(len(rows), 50)
        self.assertEqual(len(opener.requests), 1)

    def test_stops_at_start_boundary(self):
        days = self.business_days(120, date(2026, 12, 11))
        opener = self.PagedOpener(days)
        rows = self.make_feed(opener).index_daily("20261101", "20261214")
        self.assertTrue(all(row["date"] >= "2026-11-01" for row in rows))
        self.assertLessEqual(len(opener.requests), 3)
        self.assertEqual(len(rows), len({row["date"] for row in rows}))

    def test_empty_response_makes_single_call(self):
        opener = self.PagedOpener([])
        self.assertEqual(self.make_feed(opener).index_daily("20260101", "20261214"), [])
        self.assertEqual(len(opener.requests), 1)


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
        responses = {"FHKST01010100": FakeOpener(QUOTE_ENVELOPE),
                     "FHKST01010200": FakeOpener(KIS_LIVE["book"])}

        def opener(request, timeout=None):
            self.assertEqual(request.get_method(), "GET")
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)
            self.assertEqual(query, {"FID_COND_MRKT_DIV_CODE": ["J"], "FID_INPUT_ISCD": ["468530"]})
            return responses[request.headers["Tr_id"]](request, timeout)

        feed = feed_rest.build_feed(self.cfg, environ={"KIS_ACCESS_TOKEN": "t"}, opener=opener)
        quote = feed.quote("468530")
        self.assertEqual(quote.last, 110_700)
        self.assertEqual((quote.ask1, quote.bid1, quote.ask1_qty, quote.bid1_qty), (110_900, 110_700, 49, 27))
        requests = responses["FHKST01010200"].requests
        self.assertEqual(len(requests), 1)
        self.assertEqual(urllib.parse.urlsplit(requests[0].full_url).path,
                         "/uapi/domestic-stock/v1/quotations/inquire-asking-price-exp-ccn")

    def test_quote_fails_on_book_error(self):
        transport = lambda _base, _path, tr, _params, _body: (
            QUOTE_ENVELOPE if tr == feed_rest.TR_PRICE else {"rt_cd": "1", "msg_cd": "EGW00201"})
        with self.assertRaises(feed_rest.KisCallError) as ctx:
            feed_rest.RestFeed(self.cfg, transport).quote("468530")
        self.assertEqual(ctx.exception.msg_cd, "EGW00201")

    def test_quote_fails_on_invalid_book_fields(self):
        for field in ("askp1", "bidp1", "askp_rsqn1", "bidp_rsqn1"):
            for value in (None, "", "?", "-1", "nan", "inf"):
                with self.subTest(field=field, value=value):
                    out = dict(KIS_LIVE["book"]["output1"])
                    if value is None:
                        del out[field]
                    else:
                        out[field] = value
                    book = {**KIS_LIVE["book"], "output1": out}
                    transport = lambda _base, _path, tr, _params, _body: (
                        QUOTE_ENVELOPE if tr == feed_rest.TR_PRICE else book)
                    with self.assertRaises(QuoteFailed):
                        feed_rest.RestFeed(self.cfg, transport).quote("468530")

    def test_quote_accepts_zero_book_fields(self):
        book = {**KIS_LIVE["book"], "output1": {
            field: "0" for field in ("askp1", "bidp1", "askp_rsqn1", "bidp_rsqn1")}}
        transport = lambda _base, _path, tr, _params, _body: (
            QUOTE_ENVELOPE if tr == feed_rest.TR_PRICE else book)
        feed = feed_rest.RestFeed(self.cfg, transport)
        self.assertEqual(feed.quote("468530"), feed_rest.parse_quote("468530", QUOTE_ENVELOPE))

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



class NaverRegularCloseTest(unittest.TestCase):
    """12/23 섀도에서 쓰인 12/22 정규장 종가와 네이버 일봉의 실측값."""

    def test_observed_after_hours_mismatches_but_regular_close_agrees(self):
        shadow = KisShadowFeed(cfg=None, feed=None)
        for symbol, regular, after_hours in (("468530", 93_200, 92_600),
                                             ("445680", 57_800, 58_300)):
            with self.subTest(symbol=symbol):
                primary = [{"date": "2026-12-22", "close": regular}]
                daily_text = f'[["20261222", 90000, 95000, 55000, {after_hours}, 100]]'
                old = resolve_prev_close(primary, feed_naver.parse_daily_payload(daily_text),
                                         "2026-12-23")
                self.assertEqual(old.agreement, "mismatch")
                self.assertGreater(old.diff_pct, 0.3)

                minutes = (f'<item data="202612221530|null|null|null|{regular}|100" />'
                           f'<item data="202612221959|null|null|null|{after_hours}|200" />')
                with patch.object(feed_naver.urllib.request, "urlopen", FakeOpener(minutes.encode())):
                    cross = shadow.cross_daily(symbol)
                check = resolve_prev_close(primary, cross, "2026-12-23",
                                           secondary_source=shadow.cross_source)
                self.assertEqual(check.agreement, "ok")
                self.assertEqual(check.prev_close, regular)
                self.assertEqual(check.secondary_source, "naver_regular_close")

    def test_closing_rows_only_include_dates_with_a_1530_bar(self):
        minutes = (MINUTE_XML +
                   '<item data="202612151529|null|null|null|78000|100" />'
                   '<item data="202612151531|null|null|null|77900|101" />')
        days = feed_naver.parse_minute_payload(minutes, "468530")
        expected = [{"date": "2026-12-14", "close": 77_100}]
        self.assertEqual(feed_naver.regular_close_rows(days), expected)
        opener = FakeOpener(minutes.encode())
        self.assertEqual(feed_naver.fetch_regular_closes("468530", opener=opener), expected)
        self.assertEqual(len(opener.requests), 1)
        self.assertIn("timeframe=minute", opener.requests[0].full_url)

    def test_sample_changes_only_close_on_matching_dates(self):
        daily = (DAILY_TEXT +
                 '["20261214", 72000, 79000, 71000, 77000, 258000],'
                 '["20261215", 77500, 79000, 76000, 77900, 200000]')
        minutes = MINUTE_XML + '<item data="202612151529|null|null|null|78000|100" />'
        sample = feed_naver.build_sample("468530", minutes, daily, fetched_at="now")
        expected = feed_naver.parse_daily_payload(daily)
        expected[2]["close"] = 77_100
        self.assertEqual(sample.daily, expected)

    def test_fetch_failure_raises_and_shadow_uses_single_source(self):
        with patch.object(feed_naver.urllib.request, "urlopen", side_effect=TimeoutError) as opener:
            shadow = KisShadowFeed(cfg=None, feed=None)
            cross = shadow.cross_daily("468530")
            self.assertEqual(cross, [])
            self.assertEqual(resolve_prev_close([{"date": "2026-12-22", "close": 93_200}],
                                                cross, "2026-12-23").agreement, "single_source")
            with self.assertRaises(QuoteFailed):
                feed_naver.fetch_regular_closes("468530", opener=opener)

    def test_fetch_distinguishes_missing_1530_from_an_invalid_payload(self):
        minutes = b'<item data="202612151529|null|null|null|78000|100" />'
        self.assertEqual(feed_naver.fetch_regular_closes("468530", opener=FakeOpener(minutes)),
                         [])
        with self.assertRaises(QuoteFailed):
            feed_naver.fetch_regular_closes("468530", opener=FakeOpener(b"<empty/>"))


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
