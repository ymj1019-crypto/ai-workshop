import unittest

from helpers import make_book

from ussb.costs import BASE
from ussb.engine import RunConfig, run
from ussb.strategies import CoreA65, LowPriceSwing, MomentumC1, _apply_band


class StrategyTests(unittest.TestCase):
    def test_a65_picks_strongest_risk_asset(self):
        book = make_book(300, {
            "QQQ": (100.0, 0.0012), "QQQM": (100.0, 0.0012),
            "SPY": (100.0, 0.0002), "SPYM": (100.0, 0.0002),
            "SGOV": (100.0, 0.0001), "BIL": (91.0, 0.0001), "IEF": (90.0, 0.0001),
        }, start_year=2020)
        res = run(book, CoreA65(), RunConfig(capital=680.0), start="2020-01-01")
        self.assertTrue(res.decisions)
        target = res.decisions[0][1]
        self.assertIn("QQQM", target)
        self.assertAlmostEqual(target["QQQM"], 0.65)
        self.assertAlmostEqual(target["SGOV"], 0.35)

    def test_a65_goes_to_cash_when_all_negative(self):
        book = make_book(300, {
            "QQQ": (100.0, -0.002), "QQQM": (100.0, -0.002),
            "SPY": (100.0, -0.002), "SPYM": (30.0, -0.002),
            "SGOV": (100.0, 0.0001), "BIL": (91.0, 0.0001), "IEF": (90.0, -0.001),
        }, start_year=2020)
        res = run(book, CoreA65(), RunConfig(capital=680.0), start="2020-01-01")
        target = res.decisions[0][1]
        self.assertEqual(list(target.keys()), ["SGOV"])
        self.assertAlmostEqual(target["SGOV"], 1.0)

    def test_c1_picks_riser_and_holds_cash_in_downtrend(self):
        up = make_book(320, {
            "QQQ": (100.0, 0.0015), "QQQM": (100.0, 0.0015),
            "SPY": (100.0, 0.0003), "SPYM": (30.0, 0.0003),
            "BIL": (91.0, 0.0001), "SGOV": (100.0, 0.0001), "IEF": (90.0, 0.0),
        }, start_year=2020)
        res = run(up, MomentumC1(trail_atr=0.0), RunConfig(capital=680.0), start="2020-01-01")
        self.assertEqual(res.decisions[0][1], {"QQQM": 1.0})

        down = make_book(320, {
            "QQQ": (100.0, -0.002), "QQQM": (100.0, -0.002),
            "SPY": (100.0, -0.001), "SPYM": (30.0, -0.001),
            "BIL": (91.0, 0.0001), "SGOV": (100.0, 0.0001), "IEF": (90.0, 0.0),
        }, start_year=2020)
        res2 = run(down, MomentumC1(trail_atr=6.0), RunConfig(capital=680.0), start="2020-01-01")
        self.assertEqual(res2.decisions[0][1], {})

    def test_band_keeps_current_inside_band(self):
        targets = {"QQQM": 0.65, "SGOV": 0.35}
        current = {"QQQM": 0.63, "SGOV": 0.37}
        out = _apply_band(targets, current, 0.05)
        self.assertAlmostEqual(out["QQQM"], 0.63)

    def test_band_closes_stray_position(self):
        targets = {"SPYM": 0.65, "SGOV": 0.35}
        current = {"QQQM": 0.60, "SGOV": 0.40}
        out = _apply_band(targets, current, 0.05)
        self.assertEqual(out.get("QQQM", 0.0), 0.0)   # 목표에 없는 보유는 청산 대상

    def test_low_price_filter_excludes_expensive(self):
        book = make_book(300, {
            "XLF": (200.0, 0.002), "SGOV": (100.0, 0.0001), "BIL": (91.0, 0.0001),
            "SPY": (100.0, 0.0002), "QQQ": (100.0, 0.0002),
        }, start_year=2020)
        res = run(book, LowPriceSwing(), RunConfig(capital=680.0), start="2020-01-01")
        self.assertEqual(len(res.buys), 0)

    def test_low_price_entry_can_fire(self):
        from helpers import business_days
        from ussb.data import Bar, PriceBook

        dates = business_days(340, 2020)
        bars = []
        for i, d in enumerate(dates):
            px = 30.0 if i < 300 else 30.5 + 0.5 * (i - 300)
            bars.append(Bar(date=d, open=px, high=px * 1.004, low=px * 0.996,
                            close=px, adj_close=px, volume=1000.0))
        book = PriceBook({"XLF": bars, "SGOV": bars, "BIL": bars})
        res = run(book, LowPriceSwing(), RunConfig(capital=680.0), start="2020-01-01")
        self.assertGreaterEqual(len(res.buys), 1)
        self.assertEqual(res.buys[0].ticker, "XLF")


if __name__ == "__main__":
    unittest.main()
