"""신호 테스트 — 시장 필터·눌림 재돌파·과열·유동성.

실데이터(샘플 200봉, 2026-12-10 마감)로 회귀 테스트를 하고, 합성 봉으로 경계 조건을 본다.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

import _support

from protina_curiox import signals
from protina_curiox.config import Config
from protina_curiox.indicators import Bar

SAMPLE = Path(__file__).resolve().parents[1] / "sample"


def load(name, as_of=None):
    data = json.loads((SAMPLE / name).read_text(encoding="utf-8"))
    bars = [Bar(date=r["date"], open=r["open"], high=r["high"], low=r["low"],
                close=r["close"], volume=r["volume"]) for r in data["bars"]]
    if as_of:
        bars = [b for b in bars if b.date <= as_of]
    return bars


class RealDataTest(unittest.TestCase):
    """2026-12-10 마감 실측 — 리포트 §2·§4 의 숫자와 같은 봉."""

    def setUp(self):
        self.prices = load("468530_20261210.json")
        self.market = load("kosdaq_20261210.json")

    def test_market_filter_blocks_on_december_10(self):
        state = signals.market_filter(self.market, Config())
        self.assertFalse(state.ok)
        self.assertAlmostEqual(state.close, 733.78, places=2)
        self.assertAlmostEqual(state.ma, 756.80, places=1)

    def test_no_new_signal_on_december_10(self):
        decision = signals.evaluate_entry(self.prices, self.market, Config())
        self.assertEqual(decision.status, "BLOCKED_MARKET")

    def test_without_market_filter_december_10_is_not_a_pullback(self):
        decision = signals.evaluate_entry(self.prices, self.market, Config(),
                                          allow_breakout=False)
        cfg = Config()
        cfg.entry.require_market_filter = False
        decision = signals.evaluate_entry(self.prices, self.market, cfg)
        self.assertEqual(decision.status, "NO_SIGNAL",
                         "12/10 종가는 MA20 밴드 밖이다")

    def test_december_9_is_outside_ma20_band(self):
        prices = load("468530_20261210.json", as_of="2026-12-09")
        market = load("kosdaq_20261210.json", as_of="2026-12-09")
        cfg = Config()
        cfg.entry.require_market_filter = False
        decision = signals.evaluate_entry(prices, market, cfg)
        self.assertEqual(decision.status, "NO_SIGNAL")
        self.assertIsNone(decision.kind)
        self.assertIsNone(decision.signal_close)
        self.assertAlmostEqual(decision.reasons["ma20_band"]["gap_pct"], 11.32, places=2)

    def test_december_9_blocked_by_market_filter_when_on(self):
        prices = load("468530_20261210.json", as_of="2026-12-09")
        market = load("kosdaq_20261210.json", as_of="2026-12-09")
        decision = signals.evaluate_entry(prices, market, Config())
        self.assertEqual(decision.status, "BLOCKED_MARKET")

    def test_liquidity_gate_blocks_when_threshold_raised(self):
        prices = load(Path(_support.ENTRY_FIXTURE))
        market = load("kosdaq_20261210.json", as_of="2026-12-09")
        cfg = Config()
        cfg.entry.require_market_filter = False
        cfg.entry.liquidity_min_eok = 10_000.0
        decision = signals.evaluate_entry(prices, market, cfg)
        self.assertEqual(decision.status, "BLOCKED_LIQUIDITY")

    def test_snapshot_matches_report(self):
        from protina_curiox.indicators import snapshot
        snap = snapshot(self.prices)
        self.assertEqual(snap.date, "2026-12-10")
        self.assertAlmostEqual(snap.close, 71_700)
        self.assertAlmostEqual(snap.ma5, 65_300, delta=1)
        self.assertAlmostEqual(snap.ma20, 62_955, delta=1)
        self.assertAlmostEqual(snap.gap_ma20_pct, 13.89, delta=0.02)
        self.assertAlmostEqual(snap.atr14_pct, 9.61, delta=0.02)
        self.assertAlmostEqual(snap.rsi14, 63.6, delta=0.1)


class SyntheticTest(unittest.TestCase):
    def test_overheat_blocks_hot_day(self):
        closes = [10_000 + i * 10 for i in range(70)]
        closes[-1] = closes[-2] * 1.20          # 당일 +20%
        bars = _support.series(closes, high_pad=0.01, low_pad=0.01)
        from protina_curiox.indicators import snapshot
        heat = signals.overheat_checks(bars, Config(), snapshot(bars))
        self.assertFalse(heat["passed"])
        self.assertFalse(heat["checks"]["change_le_cap"])

    def test_trend_condition_required(self):
        closes = [20_000 - i * 50 for i in range(70)]   # 하락 추세
        bars = _support.series(closes)
        market = _support.series([1_000 + i for i in range(70)])
        cfg = Config()
        cfg.entry.require_market_filter = False
        decision = signals.evaluate_entry(bars, market, cfg)
        self.assertEqual(decision.status, "NO_SIGNAL")
        self.assertFalse(decision.reasons["trend"]["close_above_ma20"])

    def test_missing_market_data_blocks_by_default(self):
        bars = _support.series([10_000 + i for i in range(70)])
        decision = signals.evaluate_entry(bars, [], Config())
        self.assertEqual(decision.status, "BLOCKED_MARKET")
        self.assertIn("없음", decision.market.note)

    def test_breakout_requires_volume(self):
        closes = [10_000 + i for i in range(60)] + [17_000]
        bars = _support.series(closes, volume=100_000)
        brk = signals._breakout(bars, Config())
        self.assertTrue(brk["conditions"]["close_above_20d_high"])
        self.assertFalse(brk["conditions"]["volume_1_3x"])


if __name__ == "__main__":
    unittest.main()
