import unittest

from helpers import make_book

from ussb.costs import BASE
from ussb.engine import RunConfig, run
from ussb.metrics import slice_result, summarize, yearly_returns
from ussb.report import render_markdown
from ussb.robustness import GateThresholds, evaluate_gates, gate_summary, joy_r1_audit
from ussb.strategies import CoreA65, MomentumC1


class ReportTests(unittest.TestCase):
    def _study(self):
        book = make_book(330, {
            "QQQ": (100.0, 0.0010), "QQQM": (100.0, 0.0010),
            "SPY": (100.0, 0.0004), "SPYM": (30.0, 0.0004),
            "SGOV": (100.0, 0.0001), "BIL": (91.0, 0.0001), "IEF": (90.0, 0.0001),
        }, start_year=2020)
        cfg = RunConfig(capital=680.0, costs=BASE)
        strat = {"A 65/35": CoreA65, "C1 k=없음": lambda: MomentumC1(trail_atr=0.0)}
        results = {n: run(book, f(), cfg, start="2020-01-01") for n, f in strat.items()}
        base = summarize(results["A 65/35"])
        detail = {}
        for name, res in results.items():
            m = summarize(res)
            cut = res.equity[len(res.equity) // 2][0]
            oos = summarize(slice_result(res, cut, None))
            ins = summarize(slice_result(res, None, cut))
            gates = evaluate_gates(base, m, oos, m, GateThresholds())
            detail[name] = {
                "result": res, "metrics": m, "is": ins, "oos": oos,
                "stress": {"비용 2배": m, "스트레스(수수료 .375·슬리피지 .15)": m, "슬리피지 3배": m},
                "fractional": m, "gates": gates, "gate_summary": gate_summary(gates),
                "joy": joy_r1_audit(res, res, res, res),
                "yearly": yearly_returns(res), "frac_result": res, "oos_ci": (0.01, 0.2),
            }
        return {
            "generated_at": "2026-12-11 00:00:00",
            "meta": {
                "eval_start": "2020-01-02", "eval_end": "2021-04-01", "data_start": "2019-01-01",
                "capital": 680.0, "cost_name": "base", "roundtrip": BASE.roundtrip,
                "commission_roundtrip": BASE.commission_roundtrip, "slippage_side": BASE.slippage,
                "fractional": False, "min_trade_usd": 0.0, "split_date": "2020-08-01",
                "split_ratio": 0.6, "tickers": book.tickers(),
                "proxies": {"QQQM": {"proxy": "QQQ", "until": "2020-10-13"}},
                "raw_first": {"QQQM": "2020-10-13"},
                "offline": True, "years": 1.3,
            },
            "detail": detail, "base": base,
            "benchmarks": {},
            "sensitivity": {"C1 트레일 k": {"rows": [
                {"label": "없음", "cagr": 0.1, "mdd": -0.2, "sharpe": 0.8, "sells": 5,
                 "cost": 1.0, "final": 900.0, "returns": [0.001] * 50},
            ], "sign_retention": 1.0, "cliff": 1.1}},
            "pbo": 0.25,
            "book_dates": {tk: ("2020-01-02", "2021-04-01") for tk in book.tickers()},
        }

    def test_render_contains_sections(self):
        md = render_markdown(self._study())
        for heading in ["# 미장 오프라인 스윙 백테스트", "## 0. 한 화면 요약", "## 4. A 65/35 대비 게이트",
                        "## 5. 과최적화", "### 5.4 정수주", "## 6. 트레이드 통계",
                        "## 8. 재현 명령", "## 부록"]:
            self.assertIn(heading, md)
        self.assertIn("A 65/35", md)
        self.assertIn("C1 k=없음", md)
        self.assertNotIn("None", md)

    def test_render_5y_period_note(self):
        study = self._study()
        study["meta"]["eval_start"] = "2021-12-13"
        study["meta"]["eval_end"] = "2026-12-10"
        md = render_markdown(study)
        self.assertIn("기간 주의", md)


if __name__ == "__main__":
    unittest.main()
