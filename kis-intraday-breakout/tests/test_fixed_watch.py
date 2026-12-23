"""두산에너빌리티(034020, 코스피·기계) 고정 감시 추가 — 기본 static 2종목 불변 회귀."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import runner
from _support import TempCase, make_config

from intraday import config as config_mod
from intraday import simulator, watch
from intraday.config import ConfigError, load_config, require_universe_symbol, symbol_market, symbol_name
from intraday.feed_rest import Quote
from intraday.gates import (MARKET_FILTER_NOT_APPLICABLE, build_day_gates, gates_for_market)
from intraday.shadow import ShadowLog
from intraday.state import Store

TRACK = Path(__file__).resolve().parent.parent
EXAMPLE = TRACK / "config.example.json"
DOOSAN = TRACK / "config.doosan.json"
DAY = "2026-12-01"


def index_rows(count: int = 70, *, start: float = 700.0, step: float = 1.0) -> list[dict]:
    rows = []
    price = start
    cursor = date(2026, 9, 1)
    while len(rows) < count:
        if cursor.weekday() < 5:
            rows.append({"date": cursor.isoformat(), "close": price})
            price += step
        cursor += timedelta(days=1)
    return rows


class AllSymbolsFeed:
    """모든 종목에 같은 인조 샘플을 돌려주는 스텁 피드(게이트 태그 확인용)."""

    name = "stub-all"

    def __init__(self, sample, *, market):
        self.sample = sample
        self.market = market

    def quote(self, symbol):
        return Quote(symbol=symbol, last=self.sample.bars(DAY)[-1].close,
                     ask1=0, bid1=0, ask1_qty=100_000)

    def minute_bars(self, symbol):
        return self.sample.bars(DAY)

    def daily_rows(self, symbol):
        return list(self.sample.daily)

    def market_rows(self):
        return list(self.market)

    def cross_daily(self, symbol):
        return []


class FixedWatchConfigTest(TempCase):
    def _load(self, payload: dict):
        return load_config(self.write("c.json", json.dumps(payload)), {})

    def test_default_and_example_are_unchanged_two_symbols(self):
        cfg = load_config(None, {})
        self.assertEqual(cfg.universe.fixed_watch_symbols, [])
        self.assertEqual(cfg.symbols, ("468530", "445680"))
        raw = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.assertEqual(raw["universe"]["static_symbols"], ["468530", "445680"])
        self.assertEqual(raw["universe"]["fixed_watch_symbols"], [])
        self.assertEqual(load_config(EXAMPLE, {}).symbols, ("468530", "445680"))
        with self.assertRaises(ConfigError):
            require_universe_symbol(cfg, "034020")      # 설정 전에는 거부

    def test_doosan_example_adds_fixed_watch_only(self):
        cfg = load_config(DOOSAN, {})
        self.assertEqual(cfg.universe.mode, "static")
        self.assertEqual(cfg.universe.static_symbols, ["468530", "445680"])
        self.assertEqual(cfg.universe.fixed_watch_symbols, ["034020"])
        self.assertEqual(cfg.symbols, ("468530", "445680", "034020"))
        # 안전선 불변
        self.assertEqual(cfg.effective_per_symbol_cap, 400_000)
        self.assertEqual(cfg.effective_total_cap, 800_000)
        self.assertTrue(cfg.dry_run)
        self.assertFalse(cfg.allow_live)
        self.assertFalse(cfg.is_live())

    def test_symbol_name_and_market(self):
        self.assertEqual(symbol_name("034020"), "두산에너빌리티")
        self.assertEqual(symbol_market("034020"), "KOSPI")
        self.assertEqual(symbol_market("468530"), "KOSDAQ")

    def test_require_universe_symbol_allows_only_configured_fixed_watch(self):
        cfg = self._load({"universe": {"fixed_watch_symbols": ["034020"]}})
        self.assertEqual(require_universe_symbol(cfg, "034020"), "034020")
        self.assertEqual(require_universe_symbol(cfg, "468530"), "468530")
        with self.assertRaises(ConfigError):
            require_universe_symbol(cfg, "005930")
        self.assertEqual(cfg.allowed_symbols(DAY), {"468530", "445680", "034020"})

    def test_fixed_watch_cannot_expand_whitelist(self):
        with self.assertRaises(ConfigError) as ctx:
            self._load({"universe": {"fixed_watch_symbols": ["005930"]}})
        self.assertIn("고정 감시", str(ctx.exception))
        with self.assertRaises(ConfigError):
            self._load({"universe": {"fixed_watch_symbols": ["034020", "123450"]}})
        with self.assertRaises(ConfigError):
            self._load({"universe": {"static_symbols": ["468530", "034020"]}})   # static 확장은 여전히 금지

    def test_unknown_universe_key_still_rejected(self):
        with self.assertRaises(ConfigError):
            self._load({"universe": {"fixed_watch": ["034020"]}})


class DoosanGateTagTest(TempCase):
    def test_kosdaq_gates_unchanged_for_kosdaq_symbols(self):
        gates = build_day_gates(DAY, index_rows(70, step=1.0))
        self.assertEqual(gates.market.state, "ON")
        self.assertIs(gates_for_market(gates, "KOSDAQ"), gates)

    def test_kospi_symbol_gets_not_applicable_tag_not_kosdaq_filter(self):
        gates = build_day_gates(DAY, index_rows(70, step=-1.0))       # 코스닥 필터 OFF
        self.assertEqual(gates.market.state, "OFF")
        adapted = gates_for_market(gates, "KOSPI")
        self.assertEqual(adapted.market.state, MARKET_FILTER_NOT_APPLICABLE)
        self.assertEqual(adapted.market.close, 0.0)
        self.assertEqual(adapted.market.ma60, 0.0)
        self.assertEqual(adapted.market.sessions, 0)
        self.assertEqual(adapted.tags()["market_filter"], "NOT_APPLICABLE")
        self.assertEqual(adapted.sample_bucket, "unverified")         # KOSDAQ 정상 통과로 세지 않음
        # 블랙아웃 판정은 그대로 유지
        windows = [config_mod.BlackoutWindow("AET", "2026-11-25", "2026-12-05")]
        blackout_gates = build_day_gates(DAY, index_rows(70), windows=windows)
        adapted_b = gates_for_market(blackout_gates, "KOSPI")
        self.assertTrue(adapted_b.blackout.active)
        self.assertEqual(adapted_b.sample_bucket, "restricted")

    def test_watch_contexts_apply_per_symbol_gate_tags(self):
        cfg = make_config(self.tmp)
        cfg.universe.fixed_watch_symbols = ["034020"]
        self.assertEqual(cfg.symbols, ("468530", "445680", "034020"))
        sample = simulator.make_sample("win")
        feed = AllSymbolsFeed(sample, market=index_rows(70, step=1.0))
        contexts = watch._contexts(cfg, feed, DAY)
        self.assertEqual(contexts["468530"].gates.market.state, "ON")
        self.assertEqual(contexts["034020"].gates.market.state, MARKET_FILTER_NOT_APPLICABLE)
        self.assertEqual(contexts["034020"].gates.tags()["market_filter"], "NOT_APPLICABLE")

    def test_run_once_tags_doosan_events_not_applicable_and_keeps_caps(self):
        cfg = make_config(self.tmp)
        cfg.universe.fixed_watch_symbols = ["034020"]
        store = Store(cfg.state_path).ensure()
        log = ShadowLog(cfg.log_path, DAY)
        sample = simulator.make_sample("win")
        feed = AllSymbolsFeed(sample, market=index_rows(70, step=-1.0))    # 코스닥 OFF
        run = watch.run_once(cfg, feed, store, log, day=DAY, drop_forming=False)
        self.assertEqual(run.summary["gates"]["468530"]["market"]["state"], "OFF")
        self.assertEqual(run.summary["gates"]["034020"]["market"]["state"], "NOT_APPLICABLE")
        doosan_entries = [e for e in run.events if e.get("symbol") == "034020"
                          and e.get("type") == "entry"]
        for event in doosan_entries:
            self.assertEqual(event["market_filter"], "NOT_APPLICABLE")
            self.assertLessEqual(event["amount_krw"], 400_000)
        self.assertLessEqual(run.summary["circuit"]["entries"], cfg.limits.max_entries_per_day)


class DoosanCliTest(TempCase):
    def _config(self):
        path = self.tmp / "config.json"
        shutil.copy(DOOSAN, path)
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["swing_state_dir"] = "swing-state"
        raw["shared_lock_dir"] = "state"
        path.write_text(json.dumps(raw), encoding="utf-8")
        return path

    def _main(self, *args, env=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env or {}, clear=False):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = runner.main(["--config", str(self._config()), *args])
        return code, out.getvalue(), err.getvalue()

    def test_doctor_lists_doosan_and_keeps_safety_lines(self):
        code, out, _err = self._main("doctor")
        self.assertEqual(code, 0)
        self.assertIn("034020:두산에너빌리티", out)
        self.assertIn("고정 감시 034020", out)
        self.assertIn("상한 종목당 400,000원 · 합산 800,000원", out)

    def test_live_flag_still_exit_9_with_doosan_config(self):
        code, _out, _err = self._main("--live", "doctor")
        self.assertEqual(code, 9)
        code2, _out2, _err2 = self._main("watch", "--once", "--force", env={"DRY_RUN": "false"})
        self.assertEqual(code2, 9)


if __name__ == "__main__":
    unittest.main()
