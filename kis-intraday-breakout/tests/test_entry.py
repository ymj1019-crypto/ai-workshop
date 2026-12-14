"""진입 판정 C1~C9 · F1~F7 — 조건을 하나씩 깨서 사유 코드가 나오는지 본다."""
from __future__ import annotations

import dataclasses
import unittest

from _support import make_config, TempCase

from intraday.bars1m import Pullback
from intraday.config import ConfigError
from intraday.entry import EntryContext, breakout_lines, evaluate, want_qty


def base_context(**overrides) -> EntryContext:
    values = dict(
        symbol="468530", hhmm=1000, price=72_000.0, day_open=70_000.0, day_high=72_000.0,
        prev_close=70_000.0, prev_high=71_000.0, vwap=71_000.0, vwap_slope=50.0,
        minute_close=72_000.0, high10=71_800.0, rvol_value=6.0, turnover_ratio=5.0,
        spread_ticks=1, ask1_qty=10_000, want_qty=5, ma5=69_000.0,
        pullback=Pullback(peak=71_500.0, peak_hhmm=940, trough=70_900.0, depth_pct=0.84,
                          bars_since_peak=9),
        up_streak=0, vi_triggers=0, vi_last_hhmm=None, halted=False, empty_streak=0,
    )
    values.update(overrides)
    return EntryContext(**values)


class PassingBaseTest(TempCase):
    def test_base_context_passes_everything(self):
        decision = evaluate(base_context(), self.cfg)
        self.assertTrue(decision.ok, msg=[f.to_dict() for f in decision.failures])
        self.assertEqual(decision.codes(), ())
        self.assertEqual(decision.breakout_kind, "C")
        self.assertEqual(decision.breakout_ref, 71_800.0)
        self.assertEqual(decision.limit_price, 72_200)

    def test_breakout_lines_reports_all_hits(self):
        lines = dict(breakout_lines(base_context(), self.cfg.entry))
        self.assertEqual(sorted(lines), ["A", "B", "C"])
        self.assertAlmostEqual(lines["A"], 70_000 * 1.003)

    def test_change_pct_in_checks(self):
        decision = evaluate(base_context(), self.cfg)
        self.assertAlmostEqual(decision.checks["change_pct"], 2.857, places=2)

    def test_decision_serialises(self):
        payload = evaluate(base_context(), self.cfg).to_dict()
        self.assertEqual(payload["symbol"], "468530")
        self.assertEqual(payload["reason"], "OK")


class ConditionTest(TempCase):
    def _codes(self, **overrides):
        return evaluate(base_context(**overrides), self.cfg).codes()

    def test_c1_rvol_open_window_needs_five(self):
        ctx = base_context(hhmm=920, rvol_value=4.0)
        self.assertIn("C1", self._codes(hhmm=920, rvol_value=4.0))
        self.assertNotIn("C1", self._codes(hhmm=920, rvol_value=5.0))
        self.assertAlmostEqual(ctx.day_change_pct, 2.857, places=2)

    def test_c1_regular_window_needs_three(self):
        self.assertIn("C1", self._codes(rvol_value=2.9))
        self.assertNotIn("C1", self._codes(rvol_value=3.0))

    def test_c2_turnover(self):
        self.assertIn("C2", self._codes(turnover_ratio=2.0))

    def test_c3_vwap(self):
        self.assertIn("C3", self._codes(price=70_500, minute_close=72_000))
        self.assertIn("C3", self._codes(vwap=72_500))
        self.assertIn("C3", self._codes(vwap_slope=-1))

    def test_c4_breakout_none(self):
        self.assertIn("C4", self._codes(day_open=73_000, prev_high=73_000, high10=73_000,
                                        price=72_000))

    def test_c5_no_pullback(self):
        self.assertIn("C5", self._codes(pullback=None))

    def test_c5_not_rebroken(self):
        weak = Pullback(peak=73_000.0, peak_hhmm=940, trough=72_000.0, depth_pct=1.37,
                        bars_since_peak=5)
        self.assertIn("C5", self._codes(pullback=weak))

    def test_c6_and_f1_over_ten_percent(self):
        codes = self._codes(price=77_100)
        self.assertIn("C6", codes)
        self.assertIn("F1", codes)
        decision = evaluate(base_context(price=77_100), self.cfg)
        self.assertTrue(decision.permanent_ban)

    def test_c6_boundary_is_inclusive(self):
        self.assertNotIn("F1", self._codes(price=77_000))   # 정확히 +10% 는 통과

    def test_c7_below_ma5(self):
        self.assertIn("C7", self._codes(ma5=73_000))

    def test_c7_can_be_disabled_by_config(self):
        self.cfg.entry = dataclasses.replace(self.cfg.entry, require_above_ma5=False)
        self.assertNotIn("C7", self._codes(ma5=73_000))

    def test_c8_spread(self):
        self.assertIn("C8", self._codes(spread_ticks=4))
        self.assertNotIn("C8", self._codes(spread_ticks=3))

    def test_c9_time_window(self):
        self.assertIn("C9", self._codes(hhmm=904))
        self.assertIn("C9", self._codes(hhmm=1431))
        self.assertNotIn("C9", self._codes(hhmm=1430))

    def test_f2_chase_after_three_up_bars(self):
        codes = self._codes(up_streak=3, price=72_000, day_high=72_000)
        self.assertIn("F2", codes)
        self.assertNotIn("F2", self._codes(up_streak=2))

    def test_f2_needs_near_high(self):
        self.assertNotIn("F2", self._codes(up_streak=5, price=71_000, day_high=72_000))

    def test_f3_chase_without_pullback(self):
        codes = self._codes(pullback=None, day_high=72_100, price=72_000)
        self.assertIn("F3", codes)
        self.assertIn("C5", codes)

    def test_f4_open_guard(self):
        self.assertIn("F4", self._codes(hhmm=902))
        self.assertNotIn("F4", self._codes(hhmm=905))

    def test_f5_vi_cooldown(self):
        self.assertIn("F5", self._codes(vi_last_hhmm=940, vi_triggers=1))    # 20분 전
        self.assertNotIn("F5", self._codes(vi_last_hhmm=930, vi_triggers=1))  # 30분 전

    def test_f5_vi_twice_all_day(self):
        self.assertIn("F5", self._codes(vi_last_hhmm=900, vi_triggers=2))

    def test_f6_halted_and_empty_bars(self):
        self.assertIn("F6", self._codes(halted=True))
        self.assertIn("F6", self._codes(empty_streak=3))
        self.assertNotIn("F6", self._codes(empty_streak=2))

    def test_f7_ask_quantity(self):
        self.assertIn("F7", self._codes(ask1_qty=10, want_qty=5))     # 10 < 5×3
        self.assertNotIn("F7", self._codes(ask1_qty=15, want_qty=5))

    def test_failures_carry_detail_text(self):
        decision = evaluate(base_context(rvol_value=1.0), self.cfg)
        failure = [f for f in decision.failures if f.code == "C1"][0]
        self.assertIn("RVOL", failure.detail)
        self.assertEqual(failure.kind, "miss")

    def test_primary_reason_prefers_ban(self):
        decision = evaluate(base_context(price=77_100), self.cfg)
        self.assertEqual(decision.primary_reason(), "F1")


class LimitPriceTest(TempCase):
    def test_limit_has_breakout_buffer(self):
        decision = evaluate(base_context(minute_close=70_000.0), self.cfg)
        self.assertEqual(decision.limit_price, 70_200)   # 70,000 × 1.003 → 70,210 내림

    def test_limit_capped_by_ask(self):
        decision = evaluate(base_context(minute_close=70_000.0, ask1=70_100.0), self.cfg)
        self.assertEqual(decision.limit_price, 70_100)

    def test_want_qty_floor(self):
        self.assertEqual(want_qty(400_000, 73_000), 5)
        self.assertEqual(want_qty(400_000, 100_000), 4)
        self.assertEqual(want_qty(50_000, 73_000), 0)
        self.assertEqual(want_qty(0, 73_000), 0)
        self.assertEqual(want_qty(400_000, 0), 0)


class WhitelistTest(unittest.TestCase):
    def test_config_error_is_not_blocked_subclass(self):
        self.assertTrue(issubclass(ConfigError, ValueError))


if __name__ == "__main__":
    unittest.main()
