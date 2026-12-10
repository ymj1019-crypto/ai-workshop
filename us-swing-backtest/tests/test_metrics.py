import unittest

from helpers import make_book

from ussb.costs import BASE
from ussb.engine import RunConfig, run
from ussb.metrics import (
    max_drawdown,
    slice_result,
    summarize,
    top_n_removed_return,
    yearly_returns,
)
from ussb.strategies import BuyHold


class MetricTests(unittest.TestCase):
    def test_max_drawdown(self):
        self.assertAlmostEqual(max_drawdown([100, 120, 90, 110]), -0.25)
        self.assertAlmostEqual(max_drawdown([100, 110, 120]), 0.0)

    def test_summarize_basic(self):
        book = make_book(300, {"SPY": (100.0, 0.001)}, start_year=2020)
        res = run(book, BuyHold("SPY"), RunConfig(capital=680.0), start="2020-01-01")
        m = summarize(res)
        self.assertGreater(m.cagr, 0)
        self.assertLessEqual(m.mdd, 0)
        self.assertEqual(m.sells, 0)
        self.assertGreater(m.final, 680.0)
        self.assertAlmostEqual(m.total_return, m.final / m.initial - 1)

    def test_yearly_returns_keys(self):
        book = make_book(600, {"SPY": (100.0, 0.0008)}, start_year=2020)
        res = run(book, BuyHold("SPY"), RunConfig(capital=680.0), start="2020-01-01")
        y = yearly_returns(res)
        self.assertGreaterEqual(len(y), 2)
        self.assertTrue(all(k.isdigit() and len(k) == 4 for k in y))

    def test_slice_result_rebases(self):
        book = make_book(400, {"SPY": (100.0, 0.001)}, start_year=2020)
        res = run(book, BuyHold("SPY"), RunConfig(capital=680.0), start="2020-01-01")
        cut = res.equity[len(res.equity) // 2][0]
        part = slice_result(res, cut, None)
        self.assertEqual(part.initial, part.equity[0][1])
        self.assertGreaterEqual(part.start, cut)
        self.assertLessEqual(part.final, res.final)

    def test_top_n_removed(self):
        book = make_book(300, {"SPY": (100.0, 0.001)}, start_year=2020)
        res = run(book, BuyHold("SPY"), RunConfig(capital=680.0), start="2020-01-01")
        # 매도가 없으면 제거 효과 0
        self.assertAlmostEqual(top_n_removed_return(res, 3), res.final / res.initial - 1)


if __name__ == "__main__":
    unittest.main()
