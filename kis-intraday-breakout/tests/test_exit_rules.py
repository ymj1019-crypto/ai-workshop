"""청산 E1~E7 — 우선순위·수량·트레일·포지션 직렬화."""
from __future__ import annotations

import unittest

from _support import TempCase

from intraday.exit_rules import (ExitMarket, Position, advance, apply_exit, evaluate_exit,
                                 exit_plan, new_position)


def make_position(cfg, *, price=70_000, qty=5, ref=69_500, entry_hhmm=930) -> Position:
    return new_position("468530", "2026-12-14", qty=qty, entry_price=price,
                        entry_hhmm=entry_hhmm, breakout_kind="C", breakout_ref=ref, cfg=cfg)


class NewPositionTest(TempCase):
    def test_stop_and_unit(self):
        pos = make_position(self.cfg)
        self.assertAlmostEqual(pos.stop_price, 70_000 * 0.988)
        self.assertAlmostEqual(pos.r_unit, 70_000 * 0.012)
        self.assertEqual(pos.remaining_qty, 5)
        self.assertEqual(pos.source, "intraday")

    def test_swing_compatible_keys(self):
        data = make_position(self.cfg).to_dict()
        for key in ("symbol", "entry_date", "qty", "avg_price", "highest_close", "stop_price",
                    "r_unit"):
            self.assertIn(key, data)


class ExitPriorityTest(TempCase):
    def test_e1_stop(self):
        pos = make_position(self.cfg)
        decision = evaluate_exit(pos, ExitMarket(hhmm=940, price=pos.stop_price - 10), self.cfg)
        self.assertIsNotNone(decision)
        self.assertEqual(decision.kind, "E1")
        self.assertEqual(decision.qty, 5)

    def test_e1_beats_e4_on_same_bar(self):
        pos = make_position(self.cfg)
        low = ExitMarket(hhmm=940, price=pos.stop_price - 1)
        self.assertEqual(evaluate_exit(pos, low, self.cfg).kind, "E1")

    def test_e2_breakout_line_lost(self):
        pos = make_position(self.cfg, ref=72_000)
        decision = evaluate_exit(pos, ExitMarket(hhmm=940, price=71_700), self.cfg)
        self.assertEqual(decision.kind, "E2")   # 72,000 × 0.997 = 71,784

    def test_e2_not_triggered_when_ref_zero(self):
        pos = make_position(self.cfg, ref=0.0)
        decision = evaluate_exit(pos, ExitMarket(hhmm=940, price=69_000), self.cfg)
        self.assertEqual(decision.kind, "E1")

    def test_e3_vwap_two_bars(self):
        pos = make_position(self.cfg)
        decision = evaluate_exit(pos, ExitMarket(hhmm=940, price=69_900, vwap=70_000,
                                                 vwap_below_streak=2), self.cfg)
        self.assertEqual(decision.kind, "E3")
        one = evaluate_exit(pos, ExitMarket(hhmm=940, price=69_100, vwap=70_000,
                                            vwap_below_streak=1), self.cfg)
        self.assertEqual(one.kind, "E1")

    def test_e4_half_take_profit(self):
        pos = make_position(self.cfg)
        decision = evaluate_exit(pos, ExitMarket(hhmm=950, price=70_000 * 1.018), self.cfg)
        self.assertEqual(decision.kind, "E4")
        self.assertEqual(decision.qty, 2)        # 5주 → 2주 절반

    def test_e4_only_once(self):
        pos = apply_exit(make_position(self.cfg), evaluate_exit(
            make_position(self.cfg), ExitMarket(hhmm=950, price=71_300), self.cfg), 71_300, 950)
        self.assertTrue(pos.tp1_done)
        again = evaluate_exit(pos, ExitMarket(hhmm=951, price=71_400), self.cfg)
        self.assertNotEqual(getattr(again, "kind", None), "E4")

    def test_e5_trail_after_two_and_half_percent(self):
        pos = make_position(self.cfg)
        pos = advance(pos, ExitMarket(hhmm=950, price=71_800), self.cfg)
        self.assertTrue(pos.trail_active)
        decision = evaluate_exit(pos, ExitMarket(hhmm=955, price=71_200), self.cfg)
        self.assertEqual(decision.kind, "E5")

    def test_e5_needs_trail_armed(self):
        pos = make_position(self.cfg)
        pos = advance(pos, ExitMarket(hhmm=950, price=71_000), self.cfg)
        self.assertFalse(pos.trail_active)
        decision = evaluate_exit(pos, ExitMarket(hhmm=955, price=70_600), self.cfg)
        self.assertIsNone(decision)

    def test_e6_momentum_timeout(self):
        pos = make_position(self.cfg, entry_hhmm=930)
        market = ExitMarket(hhmm=950, price=70_300)
        pos = advance(pos, market, self.cfg)
        decision = evaluate_exit(pos, market, self.cfg)
        self.assertEqual(decision.kind, "E6")

    def test_e6_not_when_up_enough(self):
        pos = make_position(self.cfg, entry_hhmm=930)
        market = ExitMarket(hhmm=950, price=70_800)   # 최고 +1.1%
        pos = advance(pos, market, self.cfg)
        self.assertIsNone(evaluate_exit(pos, market, self.cfg))

    def test_e7_flat_time(self):
        pos = make_position(self.cfg)
        decision = evaluate_exit(pos, ExitMarket(hhmm=1515, price=70_500), self.cfg)
        self.assertEqual(decision.kind, "E7")
        self.assertEqual(decision.qty, 5)

    def test_profit_taking_precedes_flat_time(self):
        pos = make_position(self.cfg)
        self.assertEqual(evaluate_exit(pos, ExitMarket(hhmm=1516, price=70_000 * 1.02),
                                       self.cfg).kind, "E4")

    def test_no_decision_when_flat(self):
        pos = make_position(self.cfg)
        self.assertIsNone(evaluate_exit(pos, ExitMarket(hhmm=940, price=70_100), self.cfg))

    def test_zero_remaining_returns_none(self):
        pos = make_position(self.cfg)
        pos.remaining_qty = 0
        self.assertIsNone(evaluate_exit(pos, ExitMarket(hhmm=940, price=60_000), self.cfg))


class PositionBookTest(TempCase):
    def test_apply_exit_reduces_and_closes(self):
        pos = make_position(self.cfg)
        half = evaluate_exit(pos, ExitMarket(hhmm=950, price=71_300), self.cfg)
        pos = apply_exit(pos, half, 71_300, 950)
        self.assertEqual(pos.remaining_qty, 3)
        stop = evaluate_exit(pos, ExitMarket(hhmm=955, price=69_000), self.cfg)
        pos = apply_exit(pos, stop, 69_000, 955)
        self.assertEqual(pos.remaining_qty, 0)
        self.assertEqual(len(pos.actions), 2)

    def test_full_close_stays_zero_after_roundtrip(self):
        # 회귀: 0 을 기본값으로 쓰면 청산 뒤 remaining_qty 가 qty 로 되살아난다.
        pos = make_position(self.cfg)
        stop = evaluate_exit(pos, ExitMarket(hhmm=940, price=69_000), self.cfg)
        pos = apply_exit(pos, stop, 69_000, 940)
        self.assertEqual(pos.remaining_qty, 0)
        revived = Position.from_dict(pos.to_dict())
        self.assertEqual(revived.remaining_qty, 0)
        self.assertIsNone(evaluate_exit(revived, ExitMarket(hhmm=941, price=68_000), self.cfg))

    def test_roundtrip_keeps_fields(self):
        pos = make_position(self.cfg)
        pos = advance(pos, ExitMarket(hhmm=950, price=71_900), self.cfg)
        revived = Position.from_dict(pos.to_dict())
        self.assertAlmostEqual(revived.highest_price, 71_900)
        self.assertTrue(revived.trail_active)
        self.assertEqual(revived.breakout_ref, 69_500)

    def test_exit_plan(self):
        plan = exit_plan(make_position(self.cfg), self.cfg)
        self.assertEqual(plan["stop"], 69_160)
        self.assertEqual(plan["tp1"], 71_260)
        self.assertEqual(plan["trail_start"], 71_750)
        self.assertEqual(plan["timeout_at"], "09:50")
        self.assertEqual(plan["flat_at"], "15:15")


if __name__ == "__main__":
    unittest.main()
