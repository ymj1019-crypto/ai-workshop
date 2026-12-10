import unittest

from helpers import make_book

from ussb.costs import BASE, CostModel
from ussb.engine import RunConfig, run
from ussb.strategies import BuyHold, CoreA65


class EngineTests(unittest.TestCase):
    def test_buy_hold_integer_and_cash(self):
        book = make_book(60, {"SPY": (100.0, 0.001)}, start_year=2021)
        cfg = RunConfig(capital=680.0, costs=BASE)
        res = run(book, BuyHold("SPY"), cfg, start="2021-01-01")
        self.assertEqual(len(res.buys), 1)
        qty = res.buys[0].qty
        self.assertEqual(qty, int(qty))          # 정수주
        self.assertLessEqual(qty, 6)             # floor(680/(100*1.0005*1.0025))
        for row in res.daily:
            self.assertGreaterEqual(row.cash, -1e-6)
            self.assertGreaterEqual(row.equity, 0)

    def test_no_lookahead_trade_after_decision(self):
        book = make_book(30, {"SPY": (100.0, 0.001)}, start_year=2021)
        res = run(book, BuyHold("SPY"), RunConfig(capital=680.0), start="2021-01-01")
        decision_date = res.decisions[0][0]
        self.assertGreater(res.buys[0].date, decision_date)

    def test_sell_before_buy(self):
        """A→B 교체 시 매도가 매수보다 먼저 기록되고 현금이 음수가 되지 않는다."""
        book = make_book(20, {"AAA": (50.0, 0.0), "BBB": (50.0, 0.0)}, start_year=2021)

        class Switch:
            name = "switch"

            def __init__(self):
                self.n = 0

            def warmup_days(self):
                return 0

            def on_close(self, ctx):
                self.n += 1
                if self.n == 2:
                    return {"AAA": 1.0}
                if self.n == 8:
                    return {"BBB": 1.0}
                return None

        res = run(book, Switch(), RunConfig(capital=680.0), start="2021-01-01")
        self.assertEqual([t.side for t in res.trades], ["buy", "sell", "buy"])
        self.assertEqual(res.trades[1].ticker, "AAA")
        self.assertTrue(all(r.cash >= -1e-6 for r in res.daily))

    def test_round_lot_skip_recorded(self):
        book = make_book(20, {"SPY": (250.0, 0.0)}, start_year=2021)

        class SmallWeight:
            name = "small"

            def warmup_days(self):
                return 0

            def on_close(self, ctx):
                if ctx.index == 1:
                    return {"SPY": 0.25}   # 0.25*680=170 < 250 → 0주
                return None

        res = run(book, SmallWeight(), RunConfig(capital=680.0), start="2021-01-01")
        self.assertEqual(len(res.buys), 0)
        reasons = [s.reason for s in res.skips]
        self.assertIn("round_lot", reasons)

    def test_cash_never_negative_with_rebalance(self):
        book = make_book(340, {"QQQM": (100.0, 0.001), "SGOV": (100.0, 0.0001),
                              "QQQ": (100.0, 0.001), "SPY": (100.0, 0.0002),
                              "SPYM": (30.0, 0.0002), "BIL": (91.0, 0.0001),
                              "IEF": (90.0, 0.0001)}, start_year=2021)
        res = run(book, CoreA65(), RunConfig(capital=680.0), start="2021-01-01")
        self.assertTrue(all(r.cash >= -1e-6 for r in res.daily))
        self.assertGreater(len(res.trades), 0)

    def test_fractional_mode_has_fractional_qty(self):
        book = make_book(40, {"SPY": (300.0, 0.001)}, start_year=2021)
        res = run(book, BuyHold("SPY"), RunConfig(capital=680.0, fractional=True), start="2021-01-01")
        self.assertFalse(float(res.buys[0].qty).is_integer())

    def test_total_fees_positive(self):
        book = make_book(60, {"SPY": (100.0, 0.001)}, start_year=2021)
        res = run(book, BuyHold("SPY"), RunConfig(capital=680.0), start="2021-01-01")
        self.assertGreater(res.total_fees(), 0.0)

    def test_min_trade_usd_blocks_small_order(self):
        book = make_book(30, {"SPY": (20.0, 0.0)}, start_year=2021)

        class Tiny:
            name = "tiny"

            def warmup_days(self):
                return 0

            def on_close(self, ctx):
                return {"SPY": 0.03} if ctx.index == 1 else None   # 0.03×680 = $20 < $25
                

        res = run(book, Tiny(), RunConfig(capital=680.0, min_trade_usd=25.0), start="2021-01-01")
        self.assertEqual(len(res.buys), 0)
        self.assertIn("min_trade", [s.reason for s in res.skips])


if __name__ == "__main__":
    unittest.main()
