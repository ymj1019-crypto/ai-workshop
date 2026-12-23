"""계획기 테스트 — 호가단위·분할 배분·상한·손절폭·시뮬레이션."""
from __future__ import annotations

import unittest

import _support

from protina_curiox import plan as planner
from protina_curiox.config import Config, HARD_CAP_PER_SYMBOL_KRW
from protina_curiox.guards import PlanInvalid
from protina_curiox.indicators import snapshot

# 2026-12-10 실측 스냅샷과 같은 값(샘플 봉에서 계산).
LEVELS = {
    "date": "2026-12-10", "close": 71_700.0,
    "ma5": 65_300.0, "ma10": 66_530.0, "ma20": 62_955.0, "ma60": 51_487.5,
    "atr14": 6_888.7, "avg_turnover_20": 16_470_000_000.0,
}


def snap(**over):
    from protina_curiox.indicators import Snapshot
    data = {
        "date": "2026-12-10", "close": 71_700.0,
        "ma5": 65_300.0, "ma10": 66_530.0, "ma20": 62_955.0, "ma60": 51_487.5,
        "gap_ma5_pct": 9.8, "gap_ma20_pct": 13.89, "gap_ma60_pct": 39.26,
        "atr14": 6_888.7, "atr14_pct": 9.61, "rsi14": 63.6,
        "avg_turnover_20": 16_470_000_000.0, "avg_volume_20": 257_419.0,
        "high20": 75_700.0, "low20": 47_550.0,
    }
    data.update(over)
    return Snapshot(**data)


class TickTest(unittest.TestCase):
    def test_tick_table(self):
        cases = {1_500: 1, 4_999: 5, 19_999: 10, 49_999: 50, 199_999: 100,
                 499_999: 500, 500_000: 1_000, 71_700: 100}
        for price, tick in cases.items():
            with self.subTest(price=price):
                self.assertEqual(planner.tick_size(price), tick)

    def test_round_directions(self):
        self.assertEqual(planner.round_to_tick(65_350, "down"), 65_300)
        self.assertEqual(planner.round_to_tick(65_301, "up"), 65_400)
        self.assertIn(planner.round_to_tick(65_350, "nearest"), (65_300, 65_400))

    def test_zero_price_rejected(self):
        with self.assertRaises(PlanInvalid):
            planner.tick_size(0)


class EntryPlanTest(unittest.TestCase):
    def setUp(self):
        self.cfg = Config()

    def test_plan_stays_inside_cap_and_uses_whole_shares(self):
        p = planner.build_entry_plan(self.cfg, snap(), symbol="468530")
        self.assertLessEqual(p.total_amount, HARD_CAP_PER_SYMBOL_KRW)
        self.assertLessEqual(p.total_amount, 400_000)
        self.assertEqual(p.total_qty, sum(t.qty for t in p.tranches))
        self.assertEqual(p.total_amount, sum(t.amount for t in p.tranches))
        for t in p.tranches:
            self.assertIsInstance(t.qty, int)
            self.assertGreaterEqual(t.qty, 1)
            self.assertEqual(t.amount, t.qty * t.limit_price)
            self.assertEqual(t.limit_price % planner.tick_size(t.limit_price), 0)

    def test_first_tranche_is_above_second(self):
        p = planner.build_entry_plan(self.cfg, snap(), symbol="468530")
        self.assertGreater(p.tranches[0].limit_price, p.tranches[1].limit_price)

    def test_avg_price_between_tranche_prices(self):
        p = planner.build_entry_plan(self.cfg, snap(), symbol="468530")
        self.assertLessEqual(p.tranches[1].limit_price, p.avg_price)
        self.assertLessEqual(p.avg_price, p.tranches[0].limit_price)

    def test_stop_is_clamped_8_to_22_percent(self):
        p = planner.build_entry_plan(self.cfg, snap(), symbol="468530")
        self.assertGreaterEqual(p.stop_pct, 8.0)
        self.assertLessEqual(p.stop_pct, 22.0)
        self.assertLess(p.stop_price, p.avg_price)

    def test_risk_levels_are_consistent(self):
        p = planner.build_entry_plan(self.cfg, snap(), symbol="468530")
        self.assertGreater(p.take_profit_price, p.breakeven_price)
        self.assertGreater(p.breakeven_price, p.avg_price)
        self.assertGreater(p.max_loss_krw, 0)
        # 1R = 평균단가 × D
        self.assertAlmostEqual(p.r_unit, p.avg_price * p.stop_pct / 100, delta=2)

    def test_available_cash_shrinks_plan(self):
        full = planner.build_entry_plan(self.cfg, snap(), symbol="468530")
        small = planner.build_entry_plan(self.cfg, snap(), symbol="468530", available_krw=200_000)
        self.assertLessEqual(small.total_amount, 200_000)
        self.assertLess(small.total_qty, full.total_qty)

    def test_liquidity_share_caps_quantity(self):
        thin = snap(avg_turnover_20=20_000_000)  # 2천만 → 0.5% = 10만 원
        p = planner.build_entry_plan(self.cfg, thin, symbol="468530")
        self.assertLessEqual(p.tranches[0].amount, 100_000)

    def test_zero_budget_raises(self):
        with self.assertRaises(PlanInvalid):
            planner.build_entry_plan(self.cfg, snap(ma5=5_000_000, ma20=4_000_000), symbol="468530")

    def test_one_share_unaffordable_is_blocked_not_cap_raised(self):
        """40만 상한으로 1주도 못 사는 가격(예: 리가켐바이오 고가 구간)은 상한을 올리지 않고 차단한다."""
        cfg = Config()
        self.assertEqual(cfg.effective_per_symbol_cap, 400_000)
        with self.assertRaises(PlanInvalid) as ctx:
            planner.build_entry_plan(cfg, snap(ma5=450_000, ma20=430_000), symbol="141080")
        self.assertIn("1주도 살 수 없습니다", str(ctx.exception))
        # 1주 가격이 상한(40만)을 넘으면 상한도, 설정 상한도 그대로 유지된다
        self.assertEqual(cfg.effective_per_symbol_cap, 400_000)
        self.assertEqual(cfg.effective_total_cap, 800_000)

    def test_new_symbol_plan_respects_400k_cap(self):
        for code in ("397030", "475830", "141080"):
            p = planner.build_entry_plan(self.cfg, snap(), symbol=code)
            self.assertGreater(p.total_qty, 0)
            self.assertLessEqual(p.total_amount, 400_000)

    def test_one_share_fits_but_tranche_share_does_not_is_blocked(self):
        """분할 몫(60%)이 1주에 못 미치면 기존 동작대로 계획 없음(차단) — 상한을 올리지 않는다."""
        with self.assertRaises(PlanInvalid):
            planner.build_entry_plan(self.cfg, snap(ma5=390_000, ma20=380_000), symbol="141080")

    def test_confirm_mode_second_tranche_is_above_first(self):
        p = planner.build_entry_plan(self.cfg, snap(), symbol="468530", mode="confirm")
        self.assertGreater(p.tranches[1].limit_price, p.tranches[0].limit_price)

    def test_lower_configured_cap_is_respected(self):
        cfg = Config(max_per_symbol_krw=250_000)
        p = planner.build_entry_plan(cfg, snap(), symbol="468530")
        self.assertLessEqual(p.total_amount, 250_000)

    def test_configured_cap_above_400k_is_clamped_by_hard_cap(self):
        """하드캡(종목당 40만)은 설정으로 올릴 수 없다 — 계획도 40만에서 잘린다."""
        cfg = Config(max_per_symbol_krw=1_000_000)
        self.assertEqual(cfg.effective_per_symbol_cap, 400_000)
        p = planner.build_entry_plan(cfg, snap(), symbol="468530")
        self.assertLessEqual(p.total_amount, 400_000)


class ExitPlanTest(unittest.TestCase):
    def test_sell_rounds_up(self):
        exit_plan = planner.build_exit_plan(Config(), 10, 71_701, "stop", symbol="468530")
        self.assertEqual(exit_plan.limit_price, 71_800)
        self.assertEqual(exit_plan.qty, 10)

    def test_zero_quantity_rejected(self):
        with self.assertRaises(PlanInvalid):
            planner.build_exit_plan(Config(), 0, 71_700, "stop", symbol="468530")


class FillSimulationTest(unittest.TestCase):
    def test_fills_in_order(self):
        p = planner.build_entry_plan(Config(), snap(), symbol="468530")
        bars = [
            _support.bar("2026-12-11", open_=70_000, high=71_000, low=65_000, close=68_000),
            _support.bar("2026-12-12", open_=66_000, high=67_000, low=62_000, close=63_000),
        ]
        fills = planner.simulate_fills(p, bars)
        self.assertEqual([f["label"] for f in fills],
                         [p.tranches[0].label, p.tranches[1].label])

    def test_unfilled_reported(self):
        p = planner.build_entry_plan(Config(), snap(), symbol="468530")
        bars = [_support.bar("2026-12-11", open_=75_000, high=76_000, low=72_000, close=75_000)]
        fills = planner.simulate_fills(p, bars)
        self.assertEqual(fills[-1]["label"], "미체결")


class SnapshotFromBarsTest(unittest.TestCase):
    def test_snapshot_matches_reported_values(self):
        bars = _support.series([50_000 + i * 100 for i in range(70)])
        snap_obj = snapshot(bars)
        self.assertEqual(snap_obj.date, bars[-1].date)
        self.assertAlmostEqual(snap_obj.ma5, sum(b.close for b in bars[-5:]) / 5, places=6)
        self.assertGreater(snap_obj.atr14, 0)


if __name__ == "__main__":
    unittest.main()
