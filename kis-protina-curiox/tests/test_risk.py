"""리스크 상태머신 테스트 — 손절·본절·추적·절반익절·추세이탈·시간청산."""
from __future__ import annotations

import unittest

import _support

from protina_curiox import risk
from protina_curiox.config import Config


def make_position(entry=70_000, qty=10, atr=7_000):
    cfg = Config()
    return cfg, risk.new_position(symbol="468530", entry_date="2026-01-01",
                                  entry_price=entry, qty=qty, atr14=atr, cfg=cfg)


class InitialStopTest(unittest.TestCase):
    def test_clamps_low_atr_to_eight_percent(self):
        cfg = Config()
        d, stop = risk.initial_stop(100_000, 1_000, cfg)   # 2×ATR = 2% → 8%로 올린다
        self.assertAlmostEqual(d, 0.08)
        self.assertEqual(stop, 92_000)

    def test_clamps_high_atr_to_twenty_two_percent(self):
        cfg = Config()
        d, stop = risk.initial_stop(100_000, 20_000, cfg)  # 2×ATR = 40% → 22%로 자른다
        self.assertAlmostEqual(d, 0.22)
        self.assertEqual(stop, 78_000)

    def test_mid_atr_uses_two_atr(self):
        cfg = Config()
        d, _stop = risk.initial_stop(100_000, 5_000, cfg)
        self.assertAlmostEqual(d, 0.10)

    def test_zero_atr_rejected(self):
        with self.assertRaises(ValueError):
            risk.initial_stop(70_000, 0, Config())


class StateMachineTest(unittest.TestCase):
    def test_stop_hit_exits_at_stop_price(self):
        cfg, pos = make_position()
        bar = _support.bar("2026-01-02", open_=69_000, high=69_500, low=pos.stop_price - 100,
                           close=65_000)
        actions, after = risk.evaluate_day(pos, bar, ma20=60_000, atr14=7_000, cfg=cfg)
        self.assertEqual(actions[0].kind, "stop")
        self.assertEqual(actions[0].price, pos.stop_price)
        self.assertEqual(after.qty, 0)

    def test_gap_down_fills_at_open(self):
        cfg, pos = make_position()
        gap_open = pos.stop_price - 5_000
        bar = _support.bar("2026-01-02", open_=gap_open, high=gap_open + 500,
                           low=gap_open - 500, close=gap_open)
        actions, _ = risk.evaluate_day(pos, bar, ma20=60_000, atr14=7_000, cfg=cfg)
        self.assertEqual(actions[0].kind, "gap_stop")
        self.assertEqual(actions[0].price, gap_open)

    def test_stop_is_checked_before_take_profit_on_same_bar(self):
        cfg, pos = make_position()
        target = pos.avg_price * (1 + cfg.risk.take_profit_r * pos.initial_stop_pct)
        bar = _support.bar("2026-01-02", open_=70_000, high=target + 1_000,
                           low=pos.stop_price - 10, close=70_000)
        actions, after = risk.evaluate_day(pos, bar, ma20=60_000, atr14=7_000, cfg=cfg)
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].kind, "stop")
        self.assertEqual(after.qty, 0)

    def test_take_profit_sells_half_at_two_r(self):
        cfg, pos = make_position(qty=10)
        target = pos.avg_price * (1 + cfg.risk.take_profit_r * pos.initial_stop_pct)
        bar = _support.bar("2026-01-02", open_=71_000, high=target + 100,
                           low=67_000, close=target)
        actions, after = risk.evaluate_day(pos, bar, ma20=60_000, atr14=7_000, cfg=cfg)
        kinds = [a.kind for a in actions]
        self.assertIn("take_profit", kinds)
        tp = next(a for a in actions if a.kind == "take_profit")
        self.assertEqual(tp.qty, 5)
        self.assertEqual(after.qty, 5)
        self.assertTrue(after.half_sold)

    def test_breakeven_moves_stop_to_entry_at_one_r(self):
        cfg, pos = make_position()
        trigger = pos.avg_price * (1 + cfg.risk.breakeven_r * pos.initial_stop_pct)
        bar = _support.bar("2026-01-02", open_=70_500, high=trigger + 100,
                           low=69_000, close=trigger)
        actions, after = risk.evaluate_day(pos, bar, ma20=60_000, atr14=7_000, cfg=cfg)
        self.assertIn("breakeven", [a.kind for a in actions])
        self.assertAlmostEqual(after.stop_price, pos.avg_price)

    def test_trailing_stop_after_one_and_half_r(self):
        cfg, pos = make_position()
        pos.stop_price = pos.avg_price  # 본절 이후 상태
        high_close = pos.avg_price * (1 + 1.6 * pos.initial_stop_pct)
        bar = _support.bar("2026-01-02", open_=high_close, high=high_close + 500,
                           low=high_close - 500, close=high_close)
        actions, after = risk.evaluate_day(pos, bar, ma20=60_000, atr14=7_000, cfg=cfg)
        self.assertIn("trail", [a.kind for a in actions])
        self.assertGreater(after.stop_price, pos.avg_price)
        self.assertAlmostEqual(after.stop_price,
                               high_close - cfg.risk.trail_atr_mult * 7_000, delta=1)

    def test_trend_exit_pending_then_filled_next_open(self):
        cfg, pos = make_position()
        below = _support.bar("2026-01-02", open_=69_000, high=69_500, low=68_000, close=68_000)
        _a, pos1 = risk.evaluate_day(pos, below, ma20=70_000, atr14=7_000, cfg=cfg)
        self.assertEqual(pos1.below_ma_days, 1)
        below2 = _support.bar("2026-01-03", open_=68_000, high=68_500, low=67_000, close=67_500)
        actions2, pos2 = risk.evaluate_day(pos1, below2, ma20=70_000, atr14=7_000, cfg=cfg)
        self.assertEqual(pos2.pending_exit, "trend_exit")
        nxt = _support.bar("2026-01-04", open_=67_000, high=67_500, low=66_000, close=66_500)
        actions3, pos3 = risk.evaluate_day(pos2, nxt, ma20=70_000, atr14=7_000, cfg=cfg)
        self.assertEqual(actions3[0].kind, "trend_exit")
        self.assertEqual(actions3[0].price, nxt.open)
        self.assertEqual(pos3.qty, 0)

    def test_trend_exit_counter_resets_on_recovery(self):
        cfg, pos = make_position()
        bar1 = _support.bar("2026-01-02", open_=69_000, high=69_500, low=68_000, close=68_000)
        _a, pos1 = risk.evaluate_day(pos, bar1, ma20=70_000, atr14=7_000, cfg=cfg)
        bar2 = _support.bar("2026-01-03", open_=70_500, high=71_000, low=70_000, close=70_500)
        _b, pos2 = risk.evaluate_day(pos1, bar2, ma20=70_000, atr14=7_000, cfg=cfg)
        self.assertEqual(pos2.below_ma_days, 0)
        self.assertIsNone(pos2.pending_exit)

    def test_time_exit_after_twenty_days(self):
        cfg, pos = make_position()
        pos.days_held = cfg.risk.time_exit_days - 1
        bar = _support.bar("2026-01-02", open_=71_000, high=72_000, low=70_000, close=71_000)
        _a, pos1 = risk.evaluate_day(pos, bar, ma20=60_000, atr14=7_000, cfg=cfg)
        self.assertEqual(pos1.days_held, cfg.risk.time_exit_days)
        self.assertEqual(pos1.pending_exit, "time_exit")
        nxt = _support.bar("2026-01-03", open_=71_000, high=71_500, low=70_500, close=71_200)
        actions, pos2 = risk.evaluate_day(pos1, nxt, ma20=60_000, atr14=7_000, cfg=cfg)
        self.assertEqual(actions[0].kind, "time_exit")
        self.assertEqual(pos2.qty, 0)

    def test_older_bar_rejected(self):
        cfg, pos = make_position()
        same = _support.bar("2026-01-01", open_=70_000, high=70_000, low=70_000, close=70_000)
        with self.assertRaises(ValueError):
            risk.evaluate_day(pos, same, ma20=70_000, atr14=7_000, cfg=cfg)

    def test_position_round_trip(self):
        _cfg, pos = make_position()
        again = risk.Position.from_dict(pos.to_dict())
        self.assertEqual(again.to_dict(), pos.to_dict())


class SeriesTest(unittest.TestCase):
    def test_evaluate_series_stops_out_and_ignores_post_exit_bars(self):
        cfg, pos = make_position()
        bars = [
            _support.bar("2026-01-02", open_=70_000, high=71_000, low=65_000, close=66_000),
            _support.bar("2026-01-03", open_=60_000, high=60_500, low=55_000, close=56_000),
            _support.bar("2026-01-04", open_=56_000, high=57_000, low=55_000, close=56_500),
        ]
        ma20 = [None, None, None]
        atr = [7_000, 7_000, 7_000]
        actions, after = risk.evaluate_series(pos, bars, ma20, atr, cfg)
        self.assertEqual(after.qty, 0)
        self.assertEqual(actions[0].kind, "stop")
        self.assertLessEqual(len(actions), 2)  # 청산 뒤 봉은 평가하지 않는다


if __name__ == "__main__":
    unittest.main()
