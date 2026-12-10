import random
import unittest

from helpers import make_book

from ussb.costs import BASE, CostModel
from ussb.engine import RunConfig, run
from ussb.metrics import slice_result, summarize
from ussb.robustness import (
    GateThresholds,
    block_bootstrap_ci,
    cliff_ratio,
    evaluate_gates,
    gate_summary,
    joy_r1_audit,
    mean_trade_return,
    pbo_cscv,
    sign_retention,
    total_cost_ratio,
)
from ussb.strategies import CoreA65, MomentumC1


def _run(name="t", strat=None, cost=BASE, fractional=False):
    book = make_book(320, {
        "QQQ": (100.0, 0.0010), "QQQM": (100.0, 0.0010),
        "SPY": (100.0, 0.0004), "SPYM": (30.0, 0.0004),
        "SGOV": (100.0, 0.0001), "BIL": (91.0, 0.0001), "IEF": (90.0, 0.0001),
    }, start_year=2020)
    res = run(book, strat or CoreA65(), RunConfig(capital=680.0, costs=cost, fractional=fractional),
              start="2020-01-01")
    res.name = name
    return res


class RobustnessTests(unittest.TestCase):
    def test_gates_shape(self):
        base = _run("A")
        cand = _run("C1", MomentumC1(trail_atr=6.0))
        bm, cm = summarize(base), summarize(cand)
        part = slice_result(cand, "2020-08-01", None)
        gates = evaluate_gates(bm, cm, summarize(part), summarize(cand), GateThresholds())
        self.assertEqual([g["key"] for g in gates], ["G1", "G2", "G3", "G4", "G5", "G6", "G7"])
        self.assertIn("/", gate_summary(gates))
        self.assertTrue(all(isinstance(g["pass"], bool) for g in gates))

    def test_sign_retention(self):
        self.assertAlmostEqual(sign_retention([0.1, 0.2, 0.05]), 1.0)
        self.assertAlmostEqual(sign_retention([0.1, -0.2, 0.05]), 2 / 3)

    def test_cliff_ratio(self):
        self.assertAlmostEqual(cliff_ratio([0.1, 0.1, 0.1]), 1.0)
        self.assertGreater(cliff_ratio([0.5, 0.1, 0.1]), 3)

    def test_bootstrap_ci(self):
        rets = [0.0005 + random.Random(i).gauss(0, 0.005) for i in range(600)]
        ci = block_bootstrap_ci(rets, block=5, iters=200)
        self.assertIsNotNone(ci)
        lo, hi = ci
        self.assertLess(lo, hi)

    def test_pbo_zero_when_one_config_dominates(self):
        base = [0.001] * 400
        worse = [0.0] * 400
        worst = [-0.001] * 400
        self.assertEqual(pbo_cscv([base, worse, worst], S=10), 0.0)

    def test_pbo_high_with_pure_noise(self):
        rng = random.Random(7)
        cfgs = [[rng.gauss(0, 0.01) for _ in range(600)] for _ in range(4)]
        val = pbo_cscv(cfgs, S=10)
        self.assertIsNotNone(val)
        self.assertGreater(val, 0.3)

    def test_trade_cost_ratio_and_mean_return(self):
        res = _run("C1", MomentumC1(trail_atr=6.0))
        if res.sells:
            self.assertIsNotNone(mean_trade_return(res))
            r = total_cost_ratio(res)
            self.assertTrue(r is None or r >= 0)

    def test_joy_audit_rows(self):
        base = _run("A")
        dbl = _run("A2", cost=BASE.doubled())
        slip = _run("A3", cost=CostModel(name="slip-3x", commission=BASE.commission,
                                         sec_fee_sell=BASE.sec_fee_sell, slippage=BASE.slippage * 3))
        frac = _run("A4", fractional=True)
        rows = joy_r1_audit(base, dbl, slip, frac)
        keys = {r["key"] for r in rows}
        self.assertIn("1-4", keys)
        self.assertIn("1-7", keys)


if __name__ == "__main__":
    unittest.main()
