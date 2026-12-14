"""1분봉 버퍼 — VWAP·10분 고점·RVOL·눌림·연속 카운트."""
from __future__ import annotations

import unittest

from _support import series

from intraday.bars1m import (Bar, MinuteState, avg_minute_turnover, bar_from_close, rvol,
                             turnover_ratio)
from intraday.clock import elapsed_fraction, fmt, minutes, to_hhmm


class ClockTest(unittest.TestCase):
    def test_minutes_and_back(self):
        self.assertEqual(minutes(900), 0)
        self.assertEqual(minutes(905), 5)
        self.assertEqual(minutes(1530), 390)
        self.assertEqual(to_hhmm("09:05"), 905)
        self.assertEqual(to_hhmm("0905"), 905)
        self.assertEqual(fmt(905), "09:05")

    def test_minutes_never_negative(self):
        self.assertEqual(minutes(800), 0)

    def test_elapsed_fraction_floor(self):
        self.assertAlmostEqual(elapsed_fraction(900), 0.05)
        self.assertAlmostEqual(elapsed_fraction(910), 0.05)      # 10분 = 0.026 < 하한 0.05
        self.assertAlmostEqual(elapsed_fraction(930), 30 / 390)
        self.assertAlmostEqual(elapsed_fraction(1530), 1.0)


class BarTest(unittest.TestCase):
    def test_open_is_previous_close(self):
        bar = bar_from_close(910, 70_000, 500, prev_close=69_000)
        self.assertEqual(bar.open, 69_000)
        self.assertEqual(bar.high, 70_000)
        self.assertEqual(bar.low, 70_000)

    def test_first_bar_open_equals_close(self):
        bar = bar_from_close(900, 70_000, 500)
        self.assertEqual(bar.open, 70_000)

    def test_turnover(self):
        bar = Bar(hhmm=901, open=10, high=10, low=10, close=10, volume=5)
        self.assertEqual(bar.turnover, 50.0)


class MinuteStateTest(unittest.TestCase):
    def test_vwap_is_volume_weighted(self):
        state = MinuteState()
        state.add(Bar(hhmm=901, open=100, high=100, low=100, close=100, volume=100))
        state.add(Bar(hhmm=902, open=100, high=200, low=200, close=200, volume=300))
        self.assertAlmostEqual(state.vwap(), (100 * 100 + 200 * 300) / 400)

    def test_vwap_without_volume_uses_price(self):
        state = MinuteState()
        state.add(Bar(hhmm=901, open=150, high=150, low=150, close=150, volume=0))
        self.assertEqual(state.vwap(), 150)

    def test_day_high_is_running(self):
        state = MinuteState()
        for bar in series([100, 110, 105]):
            state.add(bar)
        self.assertEqual(state.day_high, 110)
        self.assertEqual(state.day_open, 100)
        self.assertEqual(state.price, 105)

    def test_high_last_and_turnover_last(self):
        state = MinuteState()
        for bar in series([100, 110, 120, 90], volumes=[10, 10, 10, 10]):
            state.add(bar)
        self.assertEqual(state.high_last(2), 120)
        self.assertEqual(state.turnover_last(2), 120 * 10 + 90 * 10)

    def test_vwap_slope_positive_when_rising(self):
        state = MinuteState()
        for bar in series([100, 101, 102, 103, 104, 105, 106]):
            state.add(bar)
        self.assertGreater(state.vwap_slope(5), 0)

    def test_vwap_below_streak(self):
        state = MinuteState()
        # 상승 뒤 급락 — 마지막 두 봉이 VWAP 아래
        for bar in series([100, 100, 100, 100, 100, 80, 79]):
            state.add(bar)
        self.assertGreaterEqual(state.vwap_below_streak(), 2)

    def test_up_streak(self):
        state = MinuteState()
        for bar in series([100, 101, 102, 103]):
            state.add(bar)
        self.assertEqual(state.up_streak(), 3)
        state.add(bar_from_close(905, 102, 10, prev_close=103))
        self.assertEqual(state.up_streak(), 0)

    def test_empty_streak(self):
        state = MinuteState()
        state.add(Bar(hhmm=901, open=10, high=10, low=10, close=10, volume=5))
        state.add(Bar(hhmm=902, open=10, high=10, low=10, close=10, volume=0))
        state.add(Bar(hhmm=903, open=10, high=10, low=10, close=10, volume=0))
        self.assertEqual(state.empty_streak(), 2)

    def test_rejects_backwards_time(self):
        state = MinuteState()
        state.add(series([100], start=905)[0])
        with self.assertRaises(ValueError):
            state.add(series([100], start=904)[0])


class PullbackTest(unittest.TestCase):
    def test_pullback_found_then_rebreak(self):
        state = MinuteState()
        prices = [100, 101, 102, 103, 102, 101, 100.5, 100.2, 101.5, 103.5]
        for bar in series(prices):
            state.add(bar)
        found = state.pullback(20, 0.8)
        self.assertIsNotNone(found)
        # 103 고점에서 100.2 까지 = 2.7% 눌림
        self.assertAlmostEqual(found.peak, 103.0)
        self.assertAlmostEqual(found.trough, 100.2)
        self.assertGreater(found.depth_pct, 2.5)
        self.assertTrue(found.rebreak(103.5))
        self.assertFalse(found.rebreak(102.0))

    def test_no_pullback_when_dip_too_small(self):
        state = MinuteState()
        for bar in series([100, 100.1, 100.2, 100.1, 100.3]):
            state.add(bar)
        self.assertIsNone(state.pullback(20, 0.8))

    def test_no_pullback_without_history(self):
        state = MinuteState()
        self.assertIsNone(state.pullback(20, 0.8))
        state.add(series([100], start=901)[0])
        self.assertIsNone(state.pullback(20, 0.8))

    def test_peak_with_dip_after_wins_over_flat_peak(self):
        # 103 고점 → 100 눌림 → 다시 106 (고점이 마지막 봉 직전이어도 눌림 패턴을 찾는다)
        state = MinuteState()
        for bar in series([100, 103, 100, 104, 106]):
            state.add(bar)
        found = state.pullback(20, 0.8)
        self.assertIsNotNone(found)
        self.assertAlmostEqual(found.peak, 103.0)

    def test_lookback_window_limits(self):
        state = MinuteState()
        for bar in series([100, 110, 100] + [100] * 25):
            state.add(bar)
        self.assertIsNone(state.pullback(20, 0.8))   # 눌림이 창 밖으로 나갔다


class RvolTest(unittest.TestCase):
    def test_rvol_time_weighted(self):
        # 누적 50,000주 / 20일 평균 100,000주, 09:26(26분) → 0.5 / (26/390)
        self.assertAlmostEqual(rvol(50_000, 100_000, 926), 0.5 / (26 / 390), places=6)

    def test_rvol_zero_average(self):
        self.assertEqual(rvol(10_000, 0, 930), 0.0)

    def test_avg_minute_turnover(self):
        self.assertAlmostEqual(avg_minute_turnover(7_800_000_000), 20_000_000.0)
        self.assertEqual(avg_minute_turnover(0), 0.0)

    def test_turnover_ratio(self):
        state = MinuteState()
        for bar in series([100, 100, 100], volumes=[200, 200, 200]):
            state.add(bar)
        # 3분 거래대금 60,000 / 분당 평균 10,000 = 6배
        self.assertAlmostEqual(turnover_ratio(state, 10_000, 3), 6.0)
        self.assertEqual(turnover_ratio(state, 0, 3), 0.0)


if __name__ == "__main__":
    unittest.main()
