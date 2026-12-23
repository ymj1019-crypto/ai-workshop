"""가드 테스트 — 종목·잠금·상한·중복·갭·슬리피지·유동성."""
from __future__ import annotations

import unittest

import _support  # noqa: F401

from protina_curiox import guards  # noqa: E402
from protina_curiox.config import (  # noqa: E402
    Config,
    HARD_CAP_PER_SYMBOL_KRW,
    HARD_CAP_TOTAL_KRW,
)


def live_cfg(**over) -> Config:
    cfg = Config(env="live", dry_run=False, allow_live=True)
    for key, value in over.items():
        setattr(cfg, key, value)
    return cfg


class LiveGateTest(unittest.TestCase):
    def test_default_config_is_blocked(self):
        with self.assertRaises(guards.LiveBlocked) as ctx:
            guards.require_live(Config())
        self.assertEqual(ctx.exception.code, guards.EXIT_LIVE_BLOCKED)

    def test_each_missing_condition_blocks(self):
        cases = [
            Config(env="paper", dry_run=False, allow_live=True),
            Config(env="live", dry_run=True, allow_live=True),
            Config(env="live", dry_run=False, allow_live=False),
        ]
        for cfg in cases:
            with self.subTest(cfg=(cfg.env, cfg.dry_run, cfg.allow_live)):
                with self.assertRaises(guards.LiveBlocked):
                    guards.require_live(cfg)

    def test_all_three_opens(self):
        guards.require_live(live_cfg())  # 예외가 없어야 한다

    def test_reason_lists_missing_items(self):
        gate = guards.live_gate(Config())
        self.assertIn("KIS_ENV=live", gate.reason())
        self.assertIn("DRY_RUN=false", gate.reason())
        self.assertIn("ALLOW_LIVE", gate.reason())

    def test_dry_run_must_be_false_for_send(self):
        with self.assertRaises(guards.GuardBlocked) as ctx:
            guards.require_dry_run_off(Config(dry_run=True))
        self.assertEqual(ctx.exception.code, guards.EXIT_DRY_RUN_REQUIRED)


class SymbolGuardTest(unittest.TestCase):
    def test_whitelist_has_five_symbols(self):
        for code in ("468530", "445680", "397030", "475830", "141080"):
            guards.require_symbol(Config(), code)
        with self.assertRaises(guards.SymbolGuardBlocked) as ctx:
            guards.require_symbol(Config(), "005930")
        self.assertEqual(ctx.exception.code, guards.EXIT_SYMBOL_GUARD)
        self.assertIn("5종목 전용", ctx.exception.message)

    def test_new_bio_symbols_share_same_caps(self):
        """새 3종목도 종목당 40만·합산 80만 — 1원 초과 차단은 그대로."""
        cfg = Config()
        for code in ("397030", "475830", "141080"):
            guards.require_caps(cfg, symbol=code, plan_amount_krw=400_000, used_total_krw=0)
            with self.assertRaises(guards.CapExceeded):
                guards.require_caps(cfg, symbol=code, plan_amount_krw=400_001, used_total_krw=0)
            guards.require_caps(cfg, symbol=code, plan_amount_krw=400_000, used_total_krw=400_000)
            with self.assertRaises(guards.CapExceeded):
                guards.require_caps(cfg, symbol=code, plan_amount_krw=1, used_total_krw=800_000)


class CapGuardTest(unittest.TestCase):
    def test_per_symbol_boundary_passes(self):
        guards.check_per_symbol_cap(Config(), 400_000)

    def test_per_symbol_one_won_over_blocks(self):
        with self.assertRaises(guards.CapExceeded) as ctx:
            guards.check_per_symbol_cap(Config(), 400_001)
        self.assertEqual(ctx.exception.code, guards.EXIT_CAP_EXCEEDED)

    def test_total_boundary_is_800k(self):
        cfg = Config()
        guards.check_total_cap(cfg, 800_000)
        with self.assertRaises(guards.CapExceeded):
            guards.check_total_cap(cfg, 800_001)

    def test_cap_argument_is_clamped_by_hard_cap(self):
        """설정이 상한을 넘겨 넘어와도 하드캡에서 잘린다(두 번째 층)."""
        with self.assertRaises(guards.CapExceeded):
            guards.check_cap(400_001, cap_krw=10_000_000, what="테스트",
                             hard_cap=HARD_CAP_PER_SYMBOL_KRW)
        with self.assertRaises(guards.CapExceeded):
            guards.check_cap(800_001, cap_krw=10_000_000, what="테스트",
                             hard_cap=HARD_CAP_TOTAL_KRW)

    def test_hard_caps(self):
        self.assertEqual(HARD_CAP_PER_SYMBOL_KRW, 400_000)
        self.assertEqual(HARD_CAP_TOTAL_KRW, 800_000)


class TwoSymbolCapModeTest(unittest.TestCase):
    """종목당 40만·합산 80만 확정 상한의 두 모드를 그대로 검증한다."""

    def test_combined_four_hundred_thousand_mode(self):
        """per=40만, total=40만 — A가 30만 원 보유면 B는 10만 원까지만."""
        cfg = Config(max_per_symbol_krw=400_000, max_total_krw=400_000)
        self.assertEqual(cfg.cap_mode, "total_binding")
        used = 300_000.0
        room = guards.remaining_total_budget(cfg, used)
        self.assertEqual(room, 100_000.0)
        # B 종목 10만 원은 통과, 10만 1원은 차단
        guards.require_caps(cfg, symbol="445680", plan_amount_krw=room, used_total_krw=used)
        with self.assertRaises(guards.CapExceeded):
            guards.require_caps(cfg, symbol="445680", plan_amount_krw=room + 1,
                                used_total_krw=used)

    def test_per_symbol_four_hundred_thousand_mode(self):
        """per=40만, total=80만(기본) — A가 30만 원 보유여도 B는 40만 원까지."""
        cfg = Config()
        self.assertEqual(cfg.cap_mode, "per_symbol")
        guards.require_caps(cfg, symbol="445680", plan_amount_krw=400_000,
                            used_total_krw=300_000)
        with self.assertRaises(guards.CapExceeded):
            guards.require_caps(cfg, symbol="445680", plan_amount_krw=400_001,
                                used_total_krw=300_000)

    def test_three_hundred_thousand_plus_five_hundred_thousand_blocked(self):
        """1종목 30만 + 다른 종목 50만 — 종목당 40만 상한을 넘으므로 차단."""
        cfg = Config()
        with self.assertRaises(guards.CapExceeded):
            guards.require_caps(cfg, symbol="445680", plan_amount_krw=500_000,
                                used_total_krw=300_000)

    def test_both_fully_invested_blocks_third_order(self):
        cfg = Config()
        guards.require_caps(cfg, symbol="468530", plan_amount_krw=400_000,
                            used_total_krw=400_000)
        with self.assertRaises(guards.CapExceeded):
            guards.require_caps(cfg, symbol="445680", plan_amount_krw=1,
                                used_total_krw=800_000)

    def test_per_symbol_cap_binds_first(self):
        cfg = Config()
        with self.assertRaises(guards.CapExceeded):
            guards.require_caps(cfg, symbol="468530", plan_amount_krw=500_000,
                                used_total_krw=0)

    def test_unknown_symbol_in_caps(self):
        with self.assertRaises(guards.SymbolGuardBlocked):
            guards.require_caps(Config(), symbol="000660", plan_amount_krw=1_000)


class DailyGuardTest(unittest.TestCase):
    def test_count_limit(self):
        cfg = Config()
        cfg.orders.max_daily_orders = 3
        guards.check_daily_count(cfg, today_count=2, adding=1)
        with self.assertRaises(guards.DailyCountExceeded):
            guards.check_daily_count(cfg, today_count=3, adding=1)


class LiquidityGuardTest(unittest.TestCase):
    def test_order_share_limit(self):
        turnover = 16_470_000_000  # 164.7억
        limit = turnover * 0.005    # 8,235만
        guards.check_liquidity_order(limit, avg_turnover_krw=turnover, share=0.005)
        with self.assertRaises(guards.CapExceeded):
            guards.check_liquidity_order(limit + 1, avg_turnover_krw=turnover, share=0.005)

    def test_zero_turnover_is_quote_failure(self):
        with self.assertRaises(guards.QuoteFailed):
            guards.check_liquidity_order(1_000, avg_turnover_krw=0, share=0.005)


class GapGuardTest(unittest.TestCase):
    def test_gap_band(self):
        guards.check_gap(10_000, 10_600, up_pct=6, down_pct=5)   # 경계 통과
        guards.check_gap(10_000, 9_500, up_pct=6, down_pct=5)
        with self.assertRaises(guards.PlanInvalid):
            guards.check_gap(10_000, 10_700, up_pct=6, down_pct=5)
        with self.assertRaises(guards.PlanInvalid):
            guards.check_gap(10_000, 9_400, up_pct=6, down_pct=5)


class SlippageGuardTest(unittest.TestCase):
    def test_slippage_cap(self):
        guards.check_slippage(71_700, 72_100, max_pct=0.006)
        with self.assertRaises(guards.PlanInvalid):
            guards.check_slippage(71_700, 72_500, max_pct=0.006)


if __name__ == "__main__":
    unittest.main()
