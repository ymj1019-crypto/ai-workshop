import math
import unittest

from ussb.costs import BASE, CostModel, breakeven_win_rate, effective_ratio


class CostModelTests(unittest.TestCase):
    def test_roundtrip_matches_design(self):
        # 수수료 왕복 0.503%, 총 왕복 0.602% (설계 §1.1)
        self.assertAlmostEqual(BASE.commission_roundtrip, 0.0050206, places=9)
        self.assertAlmostEqual(BASE.roundtrip, 0.0060206, places=9)
        self.assertEqual(round(BASE.roundtrip * 100, 3), 0.602)

    def test_fill_prices(self):
        self.assertAlmostEqual(BASE.buy_fill_price(100.0), 100.05)
        self.assertAlmostEqual(BASE.sell_fill_price(100.0), 99.95)

    def test_shares_for_integer_lot(self):
        # $226.67 예산에 $250 종목 → 0주 (조이 §2.2(b) '스킵')
        self.assertEqual(BASE.shares_for(226.67, 250.0), 0.0)
        # $680 예산에 $85 종목 → floor(680 / (85*1.0005*1.0025)) = 7
        self.assertEqual(BASE.shares_for(680.0, 85.0), 7.0)
        # $226.67 예산에 $120 종목 → 1주, 유휴 47.1%
        q = BASE.shares_for(226.67, 120.0)
        self.assertEqual(q, 1.0)
        self.assertAlmostEqual(1 - q * 120.0 / 226.67, 0.4706, places=3)

    def test_shares_fractional(self):
        q = BASE.shares_for(680.0, 100.0, fractional=True)
        self.assertGreater(q, 6.0)
        self.assertLess(q, 7.0)

    def test_commission_and_sec_fee(self):
        px, fee = BASE.buy(100.0, 10)
        self.assertAlmostEqual(px, 100.05)
        self.assertAlmostEqual(fee, 100.05 * 10 * 0.0025)
        px, fee = BASE.sell(100.0, 10)
        self.assertAlmostEqual(px, 99.95)
        self.assertAlmostEqual(fee, 999.5 * (0.0025 + 0.0000206))

    def test_doubled_and_stress(self):
        twice = BASE.doubled()
        self.assertAlmostEqual(twice.roundtrip, BASE.roundtrip * 2, places=12)
        self.assertAlmostEqual(twice.roundtrip * 100, 1.204, places=3)
        st = BASE.stress()
        self.assertAlmostEqual(st.commission_roundtrip, 0.0075206, places=9)

    def test_breakeven_win_rate_matches_joy_table(self):
        fee_only = BASE.commission_roundtrip  # 0.0050206 (조이 표는 0.503%로 반올림 표기)
        self.assertAlmostEqual(breakeven_win_rate(0.02, 0.02, fee_only), 0.625515, places=5)
        self.assertAlmostEqual(breakeven_win_rate(0.02, 0.02, BASE.roundtrip), 0.650515, places=5)
        self.assertAlmostEqual(breakeven_win_rate(0.01, 0.01, fee_only), 0.751030, places=5)
        automatic_fx = fee_only + 0.02
        self.assertAlmostEqual(breakeven_win_rate(0.02, 0.02, automatic_fx), 1.125515, places=5)

    def test_effective_ratio_drops_with_buffer(self):
        self.assertAlmostEqual(effective_ratio(0.02, 0.02, 0.005), 0.6, places=3)


if __name__ == "__main__":
    unittest.main()
