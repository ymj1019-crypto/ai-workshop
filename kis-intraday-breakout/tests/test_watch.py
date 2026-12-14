"""실시간 섀도 경로 — 피드 스텁으로 네트워크 없이 한 번 훑는다."""
from __future__ import annotations

import json
import unittest

from _support import TempCase

from intraday import simulator, watch
from intraday.bars1m import Bar
from intraday.feed_rest import Quote
from intraday.shadow import ShadowLog
from intraday.state import Store, atomic_write_json

DAY = "2026-12-01"


class StubFeed:
    name = "stub"

    def __init__(self, sample):
        self.sample = sample
        self.quotes = 0

    def _mine(self, symbol):
        return str(symbol) == str(self.sample.symbol)

    def quote(self, symbol):
        self.quotes += 1
        if not self._mine(symbol):
            return None
        return Quote(symbol=symbol, last=self.sample.bars(DAY)[-1].close, ask1=0, bid1=0,
                     ask1_qty=100_000)

    def minute_bars(self, symbol):
        return self.sample.bars(DAY) if self._mine(symbol) else []

    def daily_rows(self, symbol):
        return list(self.sample.daily) if self._mine(symbol) else []


class StubNoQuoteFeed(StubFeed):
    def quote(self, symbol):
        return None

class RunOnceTest(TempCase):
    def setUp(self):
        super().setUp()
        self.store = Store(self.cfg.state_path).ensure()
        self.log = ShadowLog(self.cfg.log_path, DAY)
        self.sample = simulator.make_sample("win")

    def test_one_pass_records_entry_and_summary(self):
        run = watch.run_once(self.cfg, StubFeed(self.sample), self.store, self.log, day=DAY,
                             drop_forming=False)
        self.assertEqual(run.day, DAY)
        self.assertEqual(run.summary["circuit"]["entries"], 1)
        self.assertEqual(run.processed["468530"], 1530)
        types = [event["type"] for event in run.events]
        self.assertIn("entry", types)
        self.assertIn("exit", types)
        self.assertTrue(self.store.read_summary(DAY))
        self.assertEqual(self.store.load_progress(DAY)["468530"], 1530)

    def test_second_pass_is_idempotent(self):
        watch.run_once(self.cfg, StubFeed(self.sample), self.store, self.log, day=DAY,
                       drop_forming=False)
        second = watch.run_once(self.cfg, StubFeed(self.sample), self.store, self.log, day=DAY,
                                drop_forming=False)
        self.assertEqual([e for e in second.events if e["type"] == "entry"], [])
        self.assertEqual(second.summary["circuit"]["entries"], 1)

    def test_describe_mentions_trade(self):
        run = watch.run_once(self.cfg, StubFeed(self.sample), self.store, self.log, day=DAY,
                             drop_forming=False)
        text = watch.describe(run)
        self.assertIn("섀도", text)
        self.assertIn("거래", text)

    def test_describe_when_nothing_happens(self):
        run = watch.ShadowRun(day=DAY, summary={"circuit": {"entries": 0}, "trades": [],
                                                "open": {}, "feed": "stub"})
        text = watch.describe(run)
        self.assertIn("거래 0건", text)

    def test_without_quote_uses_bar_prices(self):
        run = watch.run_once(self.cfg, StubNoQuoteFeed(self.sample), self.store, self.log,
                             day=DAY, drop_forming=False)
        self.assertEqual(run.summary["circuit"]["entries"], 1)


MINUTE_XML = """<protocol><chartdata>
<item data="202612010900|null|null|null|70300|3800" />
<item data="202612010901|null|null|null|70400|5600" />
</chartdata></protocol>"""

DAILY_TEXT = """[["20261128", 70000, 71000, 69000, 70000, 100000, 0.0],
["20261129", 70000, 71000, 69000, 70000, 100000, 0.0]]
"""


class NaverFeedTest(TempCase):
    def _opener(self, minute=MINUTE_XML, daily=DAILY_TEXT):
        class Response:
            def __init__(self, text):
                self.text = text

            def read(self):
                return self.text.encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return None

        def opener(request, timeout=None):
            url = request.full_url
            return Response(minute if "fchart" in url else daily)

        return opener

    def test_feed_reads_naver_payloads(self):
        feed = watch.NaverShadowFeed(symbols=("468530",), opener=self._opener())
        feed.refresh()
        self.assertIsNone(feed.quote("468530"))
        bars = feed.minute_bars("468530")
        self.assertEqual([bar.hhmm for bar in bars], [900, 901])
        self.assertEqual(len(feed.daily_rows("468530")), 2)

    def test_run_once_with_naver_feed(self):
        feed = watch.NaverShadowFeed(symbols=("468530",), opener=self._opener())
        store = Store(self.cfg.state_path).ensure()
        log = ShadowLog(self.cfg.log_path, "2026-12-01")
        run = watch.run_once(self.cfg, feed, store, log, day="2026-12-01", drop_forming=False)
        self.assertEqual(run.summary["feed"], "shadow(naver)")
        self.assertEqual(run.processed["468530"], 901)


class AtomicWriteTest(TempCase):
    def test_atomic_json(self):
        path = self.tmp / "deep" / "x.json"
        atomic_write_json(path, {"a": 1})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"a": 1})
        self.assertFalse(list((self.tmp / "deep").glob("*.tmp")))


if __name__ == "__main__":
    unittest.main()
