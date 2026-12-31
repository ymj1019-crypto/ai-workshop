"""실시간 섀도 경로 — 피드 스텁으로 네트워크 없이 한 번 훑는다."""
from __future__ import annotations

import json
import unittest
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import runner

from _support import TempCase
from test_feed import KIS_LIVE

from intraday import config as config_mod
from intraday import feed_naver, simulator, watch
from intraday.bars1m import Bar
from intraday.clock import KST
from intraday.errors import QuoteFailed
from intraday.exit_rules import Position
from intraday.feed_rest import Quote, parse_quote
from intraday.shadow import ShadowLog, summarize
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


def index_rows(count: int = 70, *, start: float = 700.0, step: float = 1.0) -> list[dict]:
    """DAY 이전 확정 지수 일봉 — 60일선 필터 입력."""
    from datetime import date, timedelta
    rows = []
    price = start
    cursor = date(2026, 9, 1)
    while len(rows) < count:
        if cursor.weekday() < 5:
            rows.append({"date": cursor.isoformat(), "close": price})
            price += step
        cursor += timedelta(days=1)
    return rows


class StubGateFeed(StubFeed):
    """게이트 입력(지수 일봉·대조 소스)을 함께 주는 스텁."""

    daily_source = "kis"
    cross_source = "naver_regular_close"

    def __init__(self, sample, *, market=None, cross=None):
        super().__init__(sample)
        self.market = market if market is not None else []
        self.cross = cross if cross is not None else []

    def market_rows(self):
        return list(self.market)

    def cross_daily(self, symbol):
        return list(self.cross) if self._mine(symbol) else []


class GateTaggingTest(TempCase):
    """레드팀 지적 4번 — 섀도 사건에도 게이트 태그가 붙고 요약이 분리된다."""

    def setUp(self):
        super().setUp()
        self.store = Store(self.cfg.state_path).ensure()
        self.log = ShadowLog(self.cfg.log_path, DAY)
        self.sample = simulator.make_sample("win")

    def test_no_index_rows_means_unverified(self):
        run = watch.run_once(self.cfg, StubGateFeed(self.sample), self.store, self.log, day=DAY,
                             drop_forming=False)
        entry = [event for event in run.events if event["type"] == "entry"][0]
        self.assertEqual(entry["market_filter"], "UNKNOWN")
        self.assertFalse(entry["blackout"])
        self.assertEqual(entry["sample_bucket"], "unverified")
        summary = summarize(self.log.read())
        self.assertEqual(summary["buckets"]["unverified"]["entries"], 1)
        self.assertEqual(summary["normal"]["entries"], 0)

    def test_filter_on_gives_normal_bucket(self):
        feed = StubGateFeed(self.sample, market=index_rows(70, step=1.0), cross=self.sample.daily)
        run = watch.run_once(self.cfg, feed, self.store, self.log, day=DAY, drop_forming=False)
        entry = [event for event in run.events if event["type"] == "entry"][0]
        self.assertEqual(entry["market_filter"], "ON")
        self.assertEqual(entry["sample_bucket"], "normal")
        self.assertEqual(run.summary["gates"]["468530"]["sample_bucket"], "normal")

    def test_filter_off_gives_restricted_bucket(self):
        feed = StubGateFeed(self.sample, market=index_rows(70, step=-1.0))
        run = watch.run_once(self.cfg, feed, self.store, self.log, day=DAY, drop_forming=False)
        entry = [event for event in run.events if event["type"] == "entry"][0]
        self.assertEqual(entry["market_filter"], "OFF")
        self.assertEqual(entry["sample_bucket"], "restricted")

    def test_blackout_marks_restricted(self):
        self.cfg.blackouts = [config_mod.BlackoutWindow("AET", "2026-11-25", "2026-12-05")]
        feed = StubGateFeed(self.sample, market=index_rows(70, step=1.0))
        run = watch.run_once(self.cfg, feed, self.store, self.log, day=DAY, drop_forming=False)
        entry = [event for event in run.events if event["type"] == "entry"][0]
        self.assertTrue(entry["blackout"])
        self.assertEqual(entry["blackout_name"], "AET")
        self.assertEqual(entry["sample_bucket"], "restricted")

    def test_prev_close_mismatch_blocks_entry(self):
        cross = [{"date": row["date"], "close": float(row["close"])} for row in self.sample.daily]
        for row in cross:
            if row["date"] < DAY:
                row["close"] = row["close"] * 0.97      # 3% 낮은 전일 종가
        feed = StubGateFeed(self.sample, market=index_rows(70), cross=cross)
        run = watch.run_once(self.cfg, feed, self.store, self.log, day=DAY, drop_forming=False)
        self.assertEqual([e for e in run.events if e["type"] == "entry"], [])
        minute = [e for e in run.events if e["type"] == "minute"][0]
        self.assertIn("D1", minute["codes"])
        self.assertEqual(minute["cross_check"], "MISMATCH")
        self.assertEqual(run.summary["circuit"]["entries"], 0)

    def test_prev_close_agreement_recorded(self):
        feed = StubGateFeed(self.sample, market=index_rows(70),
                            cross=[dict(row) for row in self.sample.daily])
        run = watch.run_once(self.cfg, feed, self.store, self.log, day=DAY, drop_forming=False)
        entry = [event for event in run.events if event["type"] == "entry"][0]
        self.assertEqual(entry["sample_bucket"], "normal")
        self.assertEqual(entry["cross_check"], "OK")
        self.assertTrue(self.store.read_summary(DAY)["gates"]["468530"]["market"]["state"])

    def test_missing_or_stale_cross_check_observes_in_shadow_and_blocks_live_cfg(self):
        stale = {"date": self.sample.daily[0]["date"], "close": 69_500}
        for cross, status in [([], "SKIPPED_MISSING"), ([stale], "SKIPPED_STALE")]:
            for dry_run, allow_live in [(True, False), (False, False), (True, True), (False, True)]:
                with self.subTest(status=status, dry_run=dry_run, allow_live=allow_live):
                    folder = self.tmp / f"{status}-{dry_run}-{allow_live}"
                    cfg = replace(self.cfg, dry_run=dry_run, allow_live=allow_live,
                                  shared_lock_dir=str(folder / "locks"))
                    store = Store(folder / "output")
                    log = ShadowLog(folder / "events", DAY)
                    feed = StubGateFeed(self.sample, cross=cross)
                    run = watch.run_once(cfg, feed, store, log, day=DAY, drop_forming=False)
                    shadow = dry_run and not allow_live
                    self.assertEqual(run.summary["circuit"]["entries"], int(shadow))
                    minutes = [event for event in run.events if event["type"] == "minute"]
                    self.assertTrue(minutes)
                    self.assertTrue(all(("D1" in event["codes"]) == (not shadow)
                                        for event in minutes))
                    self.assertTrue(all(event["cross_check"] == status for event in minutes))
                    record = store.read_summary(DAY)["gates"]["468530"]
                    self.assertEqual(record["cross_check"], status)
                    if cross:
                        self.assertEqual(record["prev_close_alt_date"], stale["date"])
                        self.assertEqual(record["prev_close_alt"], stale["close"])

    def test_stale_or_missing_kis_close_blocks_even_in_shadow(self):
        last = max(row["date"] for row in self.sample.daily if row["date"] < DAY)
        close = next(row["close"] for row in self.sample.daily if row["date"] == last)
        for status in ("PRIMARY_STALE", "PRIMARY_MISSING"):
            with self.subTest(status=status):
                rows = [] if status == "PRIMARY_MISSING" else [
                    {**row, "close": close} for row in self.sample.daily if row["date"] < last]
                feed = StubGateFeed(self.sample, cross=[{"date": last, "close": close}])
                feed.daily_rows = lambda _symbol, rows=rows: rows
                folder = self.tmp / status
                run = watch.run_once(replace(self.cfg, shared_lock_dir=str(folder / "locks")),
                                     feed, Store(folder / "out"), ShadowLog(folder / "events", DAY),
                                     day=DAY, drop_forming=False)
                minutes = [event for event in run.events if event["type"] == "minute"]
                self.assertTrue(minutes)
                self.assertTrue(all(event["cross_check"] == status and "D1" in event["codes"]
                                    for event in minutes))
                self.assertEqual(run.summary["circuit"]["entries"], 0)

    def test_unverified_close_is_not_counted_as_normal_sample(self):
        for cross, bucket in (([], "unverified"),
                              (self.sample.daily, "normal")):
            with self.subTest(bucket=bucket):
                folder = self.tmp / bucket
                feed = StubGateFeed(self.sample, market=index_rows(), cross=cross)
                store = Store(folder / "out")
                run = watch.run_once(replace(self.cfg, shared_lock_dir=str(folder / "locks")),
                                     feed, store, ShadowLog(folder / "events", DAY),
                                     day=DAY, drop_forming=False)
                entry = [event for event in run.events if event["type"] == "entry"][0]
                self.assertEqual(entry["sample_bucket"], bucket)
                self.assertEqual(store.read_summary(DAY)["gates"]["468530"]["sample_bucket"], bucket)

    def test_summary_records_cross_check_without_any_bars(self):
        feed = StubGateFeed(self.sample)
        feed.minute_bars = lambda _symbol: []
        run = watch.run_once(self.cfg, feed, self.store, self.log, day=DAY, drop_forming=False)
        self.assertEqual(run.events, [])
        summary = self.store.read_summary(DAY)
        self.assertEqual(summary["circuit"]["entries"], 0)
        self.assertEqual(summary["gates"]["468530"]["cross_check"], "SKIPPED_MISSING")


class WatchViTest(TempCase):
    @patch("intraday.watch.now_kst", return_value=datetime(2026, 12, 1, 10, tzinfo=KST))
    def test_engine_cooldown_for_active_or_unknown_kis_vi(self, _now):
        feed = StubFeed(simulator.make_sample("win"))
        store = Store(self.cfg.state_path).ensure()
        symbol = "468530"
        for code in ("N", "Y", "0", "1", "?", "", None):
            with self.subTest(code=code):
                out = dict(KIS_LIVE["price"]["output"])
                if code is None:
                    del out["vi_cls_code"]
                else:
                    out["vi_cls_code"] = code
                quote = parse_quote(symbol, {**KIS_LIVE["price"], "output": out})
                feed.quote = lambda _symbol: quote
                contexts = watch._contexts(self.cfg, feed, DAY)
                engine = watch.Engine(self.cfg, store, day=DAY)
                engine.start_day(DAY, contexts)
                bar = replace(feed.minute_bars(symbol)[0], hhmm=959)
                events = engine.on_bar(symbol, bar, ask1_qty=100_000)
                minute = next(event for event in events if event["type"] == "minute")
                self.assertEqual("F5" in minute["codes"], code != "N")
                self.assertEqual(contexts[symbol].vi_triggers, int(code != "N"))
                self.assertEqual(contexts[symbol].vi_last_hhmm, None if code == "N" else 1000)


class NaverIndexFileTest(TempCase):
    def test_missing_index_file_means_unknown(self):
        feed = watch.NaverShadowFeed(symbols=("468530",), index_path=self.tmp / "nope.json")
        self.assertEqual(feed.market_rows(), [])

    def test_index_file_is_read(self):
        path = feed_naver.save_index_rows(index_rows(5), self.tmp / "KQ11.json")
        feed = watch.NaverShadowFeed(symbols=("468530",), index_path=path)
        self.assertEqual(len(feed.market_rows()), 5)
        self.assertEqual(feed.cross_daily("468530"), [])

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


class CycleFeed:
    """주기마다 주어진 봉까지만 돌려주는 오프라인 피드."""

    name = "cycle"

    def __init__(self, samples, day, count, *, fail_symbol=None):
        self.samples = {sample.symbol: sample for sample in samples}
        self.day = day
        self.count = count
        self.fail_symbol = fail_symbol
        self.quotes = []

    def minute_bars(self, symbol):
        return self.samples[symbol].bars(self.day)[:self.count]

    def daily_rows(self, symbol):
        return self.samples[symbol].daily

    def quote(self, symbol):
        if symbol == self.fail_symbol and symbol in self.quotes:
            raise QuoteFailed("시험용 호가 실패")
        self.quotes.append(symbol)
        return None


class WatchLoopTest(TempCase):
    def setUp(self):
        super().setUp()
        fsync = patch("intraday.state.os.fsync")
        fsync.start()
        self.addCleanup(fsync.stop)

    def _cycle(self, folder, samples, day, count, *, fail_symbol=None):
        universe = replace(self.cfg.universe, static_symbols=[sample.symbol for sample in samples])
        cfg = replace(self.cfg, universe=universe,
                      shared_lock_dir=str(folder / "locks"))
        store = Store(folder / "output")
        feed = CycleFeed(samples, day, count, fail_symbol=fail_symbol)
        run = watch.run_once(cfg, feed, store, ShadowLog(folder / "events", day),
                             day=day, drop_forming=False)
        return run, store, feed

    def _snapshot(self, run, store, symbols):
        return (run.summary["circuit"], run.summary["trades"], run.summary["open"],
                store.load_positions(symbols), store.read_orders(run.day))

    def _compare(self, scenario, samples, steps):
        day = samples[0].dates()[0]
        bars = samples[0].bars(day)
        folder = self.tmp / f"{scenario}-{steps}"
        baseline, store, _ = self._cycle(folder / "once", samples, day, len(bars))
        symbols = tuple(sample.symbol for sample in samples)
        expected = self._snapshot(baseline, store, symbols)
        events = []
        count = 0
        while count < len(bars):
            for step in steps:
                count = min(count + step, len(bars))
                run, store, _ = self._cycle(folder / "loop", samples, day, count)
                events.extend(run.events)
                if count == len(bars):
                    break
        self.assertEqual(run.summary["circuit"], baseline.summary["circuit"])
        self.assertEqual(len(events), len(baseline.events))
        for actual, event in zip(events, baseline.events):
            self.assertEqual(actual, event)
        self.assertEqual(self._snapshot(run, store, symbols), expected)
        again, store, feed = self._cycle(folder / "loop", samples, day, len(bars))
        self.assertEqual(again.events, [])
        self.assertEqual(self._snapshot(again, store, symbols), expected)
        self.assertEqual(feed.quotes, [])

    def test_each_sample_matches_minute_cycles(self):
        for scenario in simulator.SCENARIOS:
            with self.subTest(scenario=scenario):
                self._compare(scenario, [simulator.make_sample(scenario)], (1,))

    def test_irregular_cycles_match(self):
        for scenario in simulator.SCENARIOS:
            with self.subTest(scenario=scenario):
                self._compare(scenario, [simulator.make_sample(scenario)], (1, 3, 7))

    def test_two_symbols_match(self):
        self._compare("pair", list(simulator.make_pair("win").values()), (1,))

    def _signal_count(self, samples):
        bars = samples[0].bars(DAY)
        run, _, _ = self._cycle(self.tmp / "reference", samples, DAY, len(bars))
        signal = next(e for e in run.events if e.get("reason") == "SIGNAL")
        return next(i for i, bar in enumerate(bars, 1) if bar.hhmm == signal["hhmm"])

    def test_restart_fills_signal_once_on_following_bar(self):
        samples = [simulator.make_sample("win")]
        count = self._signal_count(samples)
        folder = self.tmp / "resume"
        run, _, _ = self._cycle(folder, samples, DAY, count)
        self.assertEqual(run.events[-1].get("reason"), "SIGNAL")
        run, store, _ = self._cycle(folder, samples, DAY, count + 1)
        entries = [e for e in run.events if e["type"] == "entry"]
        self.assertEqual([e["hhmm"] for e in entries], [samples[0].bars(DAY)[count].hhmm])
        again, store, _ = self._cycle(folder, samples, DAY, count + 1)
        self.assertEqual(again.events, [])
        self.assertEqual(len(store.read_orders(DAY)), 1)

    def test_invalid_pending_is_discarded(self):
        samples = [simulator.make_sample("win")]
        count = self._signal_count(samples)
        cases = {
            "stale": "PROGRESS_MISMATCH", "wrong-symbol": "SYMBOL_MISMATCH",
            "outside-contexts": "NO_CONTEXT", "held": "ALREADY_HELD",
            "held-prior-day": "ALREADY_HELD", "bad-qty": "INVALID_PENDING",
            "bad-budget": "INVALID_PENDING", "bad-decision": "INVALID_PENDING",
            "bad-entry": "INVALID_PENDING", "corrupt": None, "other-day": None,
        }
        for case, reason in cases.items():
            with self.subTest(case=case):
                folder = self.tmp / case
                _, store, _ = self._cycle(folder, samples, DAY, count)
                path = store.dir / f"loop-{DAY}.json"
                symbol = samples[0].symbol
                hhmm = samples[0].bars(DAY)[count - 1].hhmm
                bars = count + int(reason is not None)
                if case == "corrupt":
                    path.write_text("{", encoding="utf-8")
                elif case == "other-day":
                    path.rename(store.dir / "loop-2026-11-30.json")
                else:
                    saved = json.loads(path.read_text(encoding="utf-8"))
                    pending = saved["pending"][samples[0].symbol]
                    if case == "stale":
                        hhmm -= 1
                        pending["decision"]["hhmm"] = hhmm
                    elif case == "wrong-symbol":
                        pending["decision"]["symbol"] = pending["budget"]["symbol"] = "445680"
                    elif case == "outside-contexts":
                        saved["pending"]["445680"] = saved["pending"].pop(symbol)
                        symbol = "445680"
                    elif case in ("held", "held-prior-day"):
                        entry_date = DAY if case == "held" else "2026-11-30"
                        store.save_position(Position(symbol, entry_date, 1, 70_000, hhmm))
                        bars = count
                    elif case == "bad-decision":
                        pending["decision"] = []
                        hhmm = None
                    elif case == "bad-entry":
                        saved["pending"][symbol] = None
                        hhmm = None
                    elif case == "bad-qty":
                        pending["qty"] = "10"
                    else:
                        pending["budget"]["budget_krw"] = []
                    atomic_write_json(path, saved)
                run, store, _ = self._cycle(folder, samples, DAY, bars)
                self.assertEqual(run.summary["circuit"]["entries"], 0)
                self.assertEqual(store.read_orders(DAY), [])

                dropped = [event for event in run.events if event["type"] == "pending_dropped"]
                self.assertEqual(len(dropped), int(reason is not None))
                if reason is not None:
                    event = dropped[0]
                    self.assertEqual((event["date"], event["symbol"], event["hhmm"], event["reason"]),
                                     (DAY, symbol, hhmm, reason))
                pending, _ = store.load_loop(DAY)
                if bars > count:
                    self.assertEqual(set(pending), {samples[0].symbol})
                    replacement = pending[samples[0].symbol]["decision"]
                    self.assertEqual(replacement["hhmm"], samples[0].bars(DAY)[count].hhmm)
                else:
                    self.assertEqual(pending, {})
                again, store, _ = self._cycle(folder, samples, DAY, bars)
                self.assertEqual(again.events, [])
                self.assertEqual(store.load_loop(DAY)[0], pending)
                log = ShadowLog(folder / "events", DAY)
                self.assertEqual([event for event in log.read() if event["type"] == "pending_dropped"],
                                 dropped)

    @patch("intraday.watch.now_kst")
    def test_close_drops_pending_once_when_one_symbol_lacks_close_bar(self, now):
        samples = [simulator.make_sample("win"), simulator.make_sample("win", symbol="445680")]
        symbol, other = (sample.symbol for sample in samples)
        now.return_value = datetime(2026, 12, 1, 10, tzinfo=KST)
        count = self._signal_count(samples[:1])
        folder = self.tmp / "missing-close"
        _, store, feed = self._cycle(folder, samples, DAY, count)
        pending, trades = store.load_loop(DAY)
        pending = {symbol: pending[symbol]}
        store.save_loop(DAY, pending, trades)
        universe = replace(self.cfg.universe, static_symbols=[symbol, other])
        cfg = replace(self.cfg, universe=universe, shared_lock_dir=str(folder / "locks"))
        log = ShadowLog(folder / "events", DAY)
        partial_bars = feed.minute_bars
        feed.minute_bars = lambda ticker: (
            partial_bars(ticker) if ticker == symbol else [samples[1].bars(DAY)[-1]])

        now.return_value = datetime(2026, 12, 1, 15, 30, 59, tzinfo=KST)
        before = watch.run_once(cfg, feed, store, log, day=DAY)
        self.assertEqual(before.events, [])
        self.assertEqual(store.load_loop(DAY)[0], pending)

        now.return_value = datetime(2026, 12, 1, 15, 31, tzinfo=KST)
        closed = watch.run_once(cfg, feed, store, log, day=DAY)
        self.assertEqual(closed.processed, {other: 1530})
        dropped = [event for event in closed.events if event["type"] == "pending_dropped"]
        self.assertEqual(len(dropped), 1)
        event = dropped[0]
        self.assertEqual((event["date"], event["symbol"], event["hhmm"], event["reason"]),
                         (DAY, symbol, pending[symbol]["decision"]["hhmm"], "SESSION_CLOSED"))
        self.assertIn("sample_bucket", event)
        self.assertEqual(store.load_loop(DAY)[0], {})
        self.assertEqual(store.read_orders(DAY), [])
        self.assertEqual(watch.run_once(cfg, feed, store, log, day=DAY).events, [])
        self.assertEqual([event for event in log.read() if event["type"] == "pending_dropped"],
                         dropped)

    def test_runner_runs_a_close_cycle_if_previous_cycle_crosses_close(self):
        moments = [datetime(2026, 12, 1, 15, 30, 59, tzinfo=KST),
                   datetime(2026, 12, 1, 15, 31, tzinfo=KST)]
        cycle_times = []

        def run_cycle(*args, **kwargs):
            cycle_times.append(moments[0])
            if len(moments) > 1:
                moments.pop(0)
            return watch.ShadowRun(DAY)

        args = SimpleNamespace(date=DAY, source="shadow", interval=60, once=False,
                               force=False, spread_ticks=1)
        expected = moments[:]
        with (patch("runner.now_kst", side_effect=lambda: moments[0]),
              patch("intraday.clock.now_kst", side_effect=lambda: moments[0]),
              patch.object(watch.NaverShadowFeed, "refresh"),
              patch.object(watch, "run_once", side_effect=run_cycle),
              patch("runner.time.sleep") as sleep,
              patch("builtins.print")):
            self.assertEqual(runner.cmd_watch(self.cfg, args), 0)
        self.assertEqual(cycle_times, expected)
        sleep.assert_called_once_with(60)

    def test_quote_failure_after_other_symbol_fill_can_resume(self):
        samples = [simulator.make_sample("win", symbol="445680"),
                   simulator.make_sample("win")]
        count = self._signal_count(samples)
        folder = self.tmp / "failure"
        baseline, expected, _ = self._cycle(self.tmp / "baseline", samples, DAY, count + 1)
        self._cycle(folder, samples, DAY, count)
        with self.assertRaises(QuoteFailed):
            self._cycle(folder, samples, DAY, count + 1, fail_symbol=samples[1].symbol)
        store = Store(folder / "output")
        self.assertEqual(store.load_circuit(DAY).entries, 1)
        self.assertEqual(len(store.read_orders(DAY)), 1)
        bars = samples[0].bars(DAY)
        self.assertEqual(store.load_progress(DAY), {
            samples[0].symbol: bars[count].hhmm,
            samples[1].symbol: bars[count - 1].hhmm,
        })
        run, store, _ = self._cycle(folder, samples, DAY, count + 1)
        self.assertEqual([e["symbol"] for e in run.events if e["type"] == "entry"],
                         [samples[1].symbol])
        symbols = tuple(sample.symbol for sample in samples)
        self.assertEqual(self._snapshot(run, store, symbols),
                         self._snapshot(baseline, expected, symbols))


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
        cfg = replace(self.cfg, dry_run=False, allow_live=True)
        run = watch.run_once(cfg, feed, store, log, day="2026-12-01", drop_forming=False)
        self.assertEqual(run.summary["feed"], "shadow(naver)")
        self.assertEqual(run.processed["468530"], 901)
        self.assertTrue(run.events)
        for event in run.events:
            self.assertEqual(event["cross_check"], "NOT_APPLICABLE")
            self.assertNotIn("D1", event["codes"])


class AtomicWriteTest(TempCase):
    def test_atomic_json(self):
        path = self.tmp / "deep" / "x.json"
        atomic_write_json(path, {"a": 1})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"a": 1})
        self.assertFalse(list((self.tmp / "deep").glob("*.tmp")))


if __name__ == "__main__":
    unittest.main()
