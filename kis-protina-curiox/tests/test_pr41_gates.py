"""PR #41 진입 게이트 경계와 주문 예정일 전달을 검증한다."""
from contextlib import redirect_stdout
from io import StringIO
import json
import unittest
from unittest import mock

import _support

from protina_curiox import backtest, guards, signals
from protina_curiox.config import Config, ConfigError, load_config
import runner


EVENT = {"name": "AET", "start": "2026-04-01", "end": "2026-04-03", "note": "학회"}
CODE = "468530"


def configured(raw):
    with mock.patch("pathlib.Path.exists", return_value=True), \
            mock.patch("pathlib.Path.read_text", return_value=json.dumps(raw)):
        return load_config("fixture.json", env={})


def rising_market():
    return _support.series([100] * 60 + [110, 111])


def signal_bars(close=10_500, prev=9_900, balance=9_600):
    return _support.series([9_000] * 45 + [10_000] * 17 + [balance, prev, close],
                           low_pad=0.02, volume=1_000_000)


class EntryGateTest(unittest.TestCase):
    def setUp(self):
        self.cfg = Config()
        self.cfg.entry.require_market_filter = False

    def test_band_boundary(self):
        for close, balance, expected, reason in (
                (10_500, 9_600, "ENTER", "trend"),
                (10_501, 9_599, "NO_SIGNAL", "ma20_band"),
                (9_500, 10_600, "NO_SIGNAL", "trend"),
                (9_499, 10_601, "NO_SIGNAL", "ma20_band")):
            with self.subTest(close=close):
                decision = signals.evaluate_entry(signal_bars(close, balance=balance), [], self.cfg)
                self.assertEqual(decision.status, expected)
                self.assertIn(reason, decision.reasons)

    def test_surge_boundary(self):
        for close, expected in ((11_000, "BLOCKED_SURGE"), (10_999, "ENTER")):
            with self.subTest(close=close):
                bars = _support.series([9_000] * 45 + [10_500] * 18 + [10_000, close],
                                       low_pad=0.02, volume=1_000_000)
                decision = signals.evaluate_entry(bars, [], self.cfg, allow_breakout=True)
                self.assertEqual(decision.status, expected)
                ok, reason = backtest._signal(bars, len(bars) - 1, self.cfg)
                self.assertEqual(ok, expected == "ENTER")
                if not ok:
                    self.assertEqual(reason, "blocked_surge")
                    self.assertEqual(decision.reasons["surge"]["change_pct"], 10.0)
                    self.assertEqual(decision.reasons["surge"]["limit_pct"], 10.0)

    def test_market_confirmation_and_immediate_reset(self):
        market = rising_market()
        cases = ((market[:60], False), (market[:61], False), (market, True),
                 (_support.series([100] * 59 + [101, 220]), True),
                 (market[:-1] + [market[-2]], False),
                 (_support.series([b.close for b in market] + [100]), False),
                 (_support.series([100] * 59 + [159, 101]), False),
                 (_support.series([100] * 59 + [110]), False))
        for bars, expected in cases:
            with self.subTest(count=len(bars), close=bars[-1].close):
                self.assertEqual(signals.market_filter(bars, Config()).ok, expected)
        cfg = configured({"entry": {"market_ma": 5, "market_confirm_days": 3}})
        self.assertFalse(signals.market_filter(market, cfg).ok)

    def test_blackout_boundaries_and_default_day(self):
        cfg = configured({"blackouts": [EVENT], "entry": {"require_market_filter": False}})
        bars = signal_bars()
        for day, expected in (("2026-03-31", "ENTER"), ("2026-04-01", "BLOCKED_BLACKOUT"),
                              ("2026-04-03", "BLOCKED_BLACKOUT"), ("2026-04-04", "ENTER")):
            with self.subTest(day=day):
                decision = signals.evaluate_entry(bars, [], cfg, day=day)
                self.assertEqual(decision.status, expected)
                if expected == "BLOCKED_BLACKOUT":
                    self.assertEqual(decision.reasons["blackout"], {"day": day, **EVENT})
        self.assertEqual(signals.evaluate_entry(bars, [], cfg).status, "ENTER")
        cfg = configured({"blackouts": [dict(EVENT, start=bars[-1].date, end=bars[-1].date)]})
        self.assertEqual(signals.evaluate_entry(bars, [], cfg).status, "BLOCKED_BLACKOUT")

    def test_config_rejects_relaxation_and_bad_ranges(self):
        for key, value in (("ma20_band_pct", 5.01), ("surge_block_pct", 10.01),
                           ("market_confirm_days", 1), ("market_confirm_days", 2.5),
                           ("ma20_band_pct", -1), ("surge_block_pct", 0)):
            with self.subTest(key=key, value=value), self.assertRaises(ConfigError):
                configured({"entry": {key: value}})

    def test_config_rejects_bad_blackout(self):
        for value in (None, {}, [None], [dict(EVENT, start="20260401")],
                      [dict(EVENT, end="2026-02-30")], [dict(EVENT, start="2026-04-04")],
                      [dict(EVENT, note=1)], [{"start": EVENT["start"], "end": EVENT["end"]}]):
            with self.subTest(value=value), self.assertRaises(ConfigError):
                configured({"blackouts": value})

    def test_backtest_uses_fill_day_and_shared_filters(self):
        bars = signal_bars() + _support.series([10_500], start="2026-03-07")
        fill_day, signal_day = bars[-1].date, bars[-2].date
        cfg = configured({"blackouts": [dict(EVENT, start=fill_day, end=fill_day)]})
        result = backtest.run_backtest(bars, [], cfg, market_filter=False)
        self.assertEqual(result.trades, [])
        self.assertEqual(result.blocked_blackout, 1)
        cfg = configured({"blackouts": [dict(EVENT, start=signal_day, end=signal_day)]})
        self.assertEqual(len(backtest.run_backtest(bars, [], cfg, market_filter=False).trades), 1)
        market = rising_market()
        self.assertEqual(backtest.run_backtest(bars, market[:61], Config()).trades, [])
        self.assertEqual(len(backtest.run_backtest(bars, market, Config()).trades), 1)
        outside = signal_bars(10_501, balance=9_599)
        self.assertFalse(backtest._signal(outside, len(outside) - 1, Config())[0])


class CommandGateTest(unittest.TestCase):
    def test_strict_surge_exit_code_with_market_filter_off(self):
        bars = _support.series([9_000] * 45 + [10_500] * 18 + [10_000, 11_000],
                               low_pad=0.02, volume=1_000_000)
        output = StringIO()
        with redirect_stdout(output), \
                mock.patch.object(runner, "load_config", return_value=Config()), \
                mock.patch.object(runner, "load_sources", return_value=({CODE: bars}, [])), \
                mock.patch.object(runner, "exposure_of", return_value=({}, 0)):
            result = runner.main(["plan", "--strict", "--no-market-filter", "--json"])
        self.assertEqual(result, guards.EXIT_PLAN_INVALID)
        self.assertIn('"status": "BLOCKED_SURGE"', output.getvalue())

    def test_each_command_passes_order_day_and_blocks_plan(self):
        cfg = configured({"blackouts": [EVENT]})
        prices = {CODE: signal_bars()}
        for command in ("plan", "portfolio", "send", "watch"):
            for explicit in (False, True):
                with self.subTest(command=command, explicit=explicit):
                    argv = [command, "--no-market-filter"]
                    if explicit:
                        argv += ["--day", EVENT["end"]]
                    if command == "plan":
                        argv += ["--strict"]
                    if command == "watch":
                        argv += ["--once", "--force"]
                    feed = mock.Mock()
                    feed.load.return_value = (prices, [])
                    output = StringIO()
                    with redirect_stdout(output), \
                            mock.patch.object(runner, "load_config", return_value=cfg), \
                            mock.patch.object(runner, "build_feed", return_value=feed), \
                            mock.patch.object(runner, "load_sources", return_value=(prices, [])), \
                            mock.patch.object(runner, "exposure_of", return_value=({}, 0)), \
                            mock.patch.object(runner.state_mod, "Store") as store, \
                            mock.patch.object(runner.state_mod, "today_kst", return_value=EVENT["start"]), \
                            mock.patch.object(runner.signals, "evaluate_entry",
                                              wraps=signals.evaluate_entry) as evaluate, \
                            mock.patch.object(runner.planner, "build_entry_plan") as planner, \
                            mock.patch.object(runner.kis.KisClient, "place_order") as order:
                        store.return_value.load_positions.return_value = {}
                        store.return_value.load_position.return_value = None
                        result = runner.main(argv)
                    self.assertEqual(evaluate.call_args.kwargs.get("day"),
                                     EVENT["end"] if explicit else EVENT["start"])
                    self.assertIn("BLOCKED_BLACKOUT", output.getvalue())
                    planner.assert_not_called()
                    order.assert_not_called()
                    self.assertEqual(result, guards.EXIT_PLAN_INVALID if command == "plan"
                                     else guards.EXIT_OK)
