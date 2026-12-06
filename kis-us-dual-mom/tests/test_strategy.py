"""로직 단위 테스트 — 네트워크·API 호출 없음.

실행: python -m unittest discover -s tests -v  (kis-us-dual-mom 폴더에서)
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from usdm import strategy                       # noqa: E402
from usdm.config import load_config, DEFAULT_CONFIG  # noqa: E402
from usdm.kis import KISClient, LiveTradingBlocked    # noqa: E402
from usdm.plan import plan_orders, limit_price, fee_of  # noqa: E402

SAMPLE = Path(__file__).resolve().parents[1] / "sample" / "prices_20261204.json"

FEES = {"commission": 0.0025, "sec_fee_sell": 0.0000206, "taf_per_share_sell": 0.0}
EXCH = {tk: "NASD" for tk in ("SPY", "SPYM", "QQQ", "QQQM", "IEF", "SGOV", "BIL")}


def business_days(start: str, n: int) -> list[str]:
    """평일만 나열(테스트용 달력)."""
    d = dt.date.fromisoformat(start)
    out = []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += dt.timedelta(days=1)
    return out


def series(dates: list[str], start: float, step: float = 0.001, start_at: int = 0) -> list[tuple[str, float]]:
    out, p = [], start
    for i, d in enumerate(dates):
        if i >= start_at:
            p *= (1 + step)
        out.append((d, round(p, 4)))
    return out


class TestSignal(unittest.TestCase):
    def setUp(self):
        self.days = business_days("2025-01-01", 400)
        self.prices = {
            "SPY": series(self.days, 400.0, 0.0004),
            "QQQ": series(self.days, 500.0, 0.0002),
            "IEF": series(self.days, 95.0, -0.0003),
        }
        self.t = self.days[-1]

    def test_month_end_is_last_business_day_of_month(self):
        ends = strategy.month_end_dates(self.prices["SPY"])
        self.assertTrue(ends[0].endswith("-01-31"))
        self.assertEqual(ends[1], "2025-02-28")      # 주말은 달력에 없다
        self.assertEqual(ends, sorted(ends))

    def test_last_completed_month_end_skips_running_month(self):
        ends = strategy.month_end_dates(self.prices["SPY"])
        # 시리즈 마지막 날이 속한 달은 완결되지 않았으므로 그 앞 월말을 쓴는다
        today = self.prices["SPY"][-1][0]
        got = strategy.last_completed_month_end(self.prices["SPY"], today=today)
        self.assertEqual(got, ends[-2] if ends[-1][:7] == today[:7] else ends[-1])
        # 다음 달 1일에는 그 월말이 신호일
        self.assertEqual(strategy.last_completed_month_end(self.prices["SPY"], today=ends[-1]),
                         ends[-2] if len(ends) > 1 else None)

    def test_m12_exact(self):
        s = [("2025-01-02", 100.0), ("2025-01-03", 110.0)] + [(f"2025-02-{i:02d}", 100.0) for i in range(1, 3)]
        m = strategy.momentum(self.prices["SPY"], self.t, lookback=252)
        j = [i for i, (d, _) in enumerate(self.prices["SPY"]) if d == self.t][0]
        expect = self.prices["SPY"][j][1] / self.prices["SPY"][j - 252][1] - 1
        self.assertAlmostEqual(m, expect, places=12)

    def test_m12_none_when_history_short(self):
        short = self.prices["SPY"][-100:]
        self.assertIsNone(strategy.momentum(short, short[-1][0], lookback=252))

    def test_pick_risk_prefers_higher_positive_momentum(self):
        pick = strategy.pick_risk(self.prices, self.t, ("QQQ", "SPY"), "IEF")
        self.assertEqual(pick["risk"], "SPY")          # SPY 상승률이 더 크다
        self.assertGreater(pick["m12"]["SPY"], 0)

    def test_pick_risk_falls_back_to_defensive(self):
        flat = {k: [(d, 100.0) for d, _ in self.prices[k]] for k in self.prices}
        defen = [(d, 100.0 * (1.0002 ** i)) for i, (d, _) in enumerate(self.prices["IEF"])]
        prices = {"SPY": [(d, 100.0 * (1 - 0.0002 * i)) for i, (d, _) in enumerate(self.prices["SPY"])],
                  "QQQ": [(d, 100.0 * (1 - 0.0001 * i)) for i, (d, _) in enumerate(self.prices["QQQ"])],
                  "IEF": defen}
        pick = strategy.pick_risk(prices, self.t, ("QQQ", "SPY"), "IEF")
        self.assertEqual(pick["risk"], "IEF")
        self.assertIn("방어", pick["reason"])

    def test_pick_risk_cash_regime(self):
        prices = {k: [(d, 100.0 * (1 - 0.0003 * i)) for i, (d, _) in enumerate(v)] for k, v in self.prices.items()}
        pick = strategy.pick_risk(prices, self.t, ("QQQ", "SPY"), "IEF")
        self.assertEqual(pick["risk"], "CASH")
        self.assertEqual(strategy.target_weights("CASH", 0.65, "SGOV"), {"SGOV": 1.0})


class TestTargetsAndBand(unittest.TestCase):
    def test_targets_65_35_with_alias(self):
        w = strategy.target_weights("SPY", 0.65, "SGOV", {"SPY": "SPYM"})
        self.assertEqual(w, {"SPYM": 0.65, "SGOV": 0.35})

    def test_band_keeps_drift_inside_5p(self):
        target = {"SPYM": 0.65, "SGOV": 0.35}
        current = {"SPYM": 0.66, "SGOV": 0.34}       # 1%p 드리프트
        out = strategy.apply_band(target, current, band=0.05)
        self.assertAlmostEqual(out["SPYM"], 0.66)
        self.assertAlmostEqual(out["SGOV"], 0.34)
        self.assertAlmostEqual(sum(out.values()), 1.0)

    def test_band_trades_when_asset_switches(self):
        target = {"IEF": 0.65, "SGOV": 0.35}
        current = {"SPYM": 0.65, "SGOV": 0.35}
        out = strategy.apply_band(target, current, band=0.05)
        self.assertEqual(out["IEF"], 0.65)
        self.assertEqual(out["SPYM"], 0.0)            # 기존 위험자산은 0으로 청산
        self.assertAlmostEqual(sum(out.values()), 1.0)

    def test_band_keeps_cash_leftover_as_cash(self):
        # 정수주 잔차로 합계가 1보다 작아도(93%) 밴드 안이면 거래하지 않는다
        target = {"SPYM": 0.65, "SGOV": 0.35}
        current = {"SPYM": 0.6128, "SGOV": 0.3207}
        out = strategy.apply_band(target, current, band=0.05)
        self.assertAlmostEqual(out["SPYM"], 0.6128)
        self.assertAlmostEqual(out["SGOV"], 0.3207)   # 재정규화로 현금을 주식으로 바꾸지 않는다
        self.assertAlmostEqual(sum(out.values()), 0.9335, places=4)

    def test_band_residual_stays_in_leg_not_cash(self):
        target = {"SPYM": 0.65, "SGOV": 0.35}
        current = {"SPYM": 0.70, "SGOV": 0.30}
        out = strategy.apply_band(target, current, band=0.05)
        self.assertAlmostEqual(out["SPYM"], 0.70)     # 밴드 안 → 현금으로 흘리지 않음
        self.assertAlmostEqual(out["SGOV"], 0.30)

    def test_band_liquidates_leftover_when_all_targets_in_band(self):
        # 버그2 회귀: 목표 다리가 둘 다 밴드 안이면 조기 반환에 가로막혀
        # 목표에 없는 잔여 종목(BIL)이 청산 목록에 안 잡혔다.
        target = {"SPYM": 0.65, "SGOV": 0.35}
        current = {"SPYM": 0.64, "SGOV": 0.34, "BIL": 0.02}
        out = strategy.apply_band(target, current, band=0.05)
        self.assertEqual(out["BIL"], 0.0)             # 목표 외 종목은 0으로 매도
        self.assertAlmostEqual(out["SPYM"], 0.64)     # 목표 다리는 밴드 안 → 그대로
        self.assertAlmostEqual(out["SGOV"], 0.34)

    def test_band_liquidates_leftover_while_one_leg_trades(self):
        target = {"IEF": 0.65, "SGOV": 0.35}
        current = {"SPYM": 0.40, "SGOV": 0.34, "BIL": 0.02}
        out = strategy.apply_band(target, current, band=0.05)
        self.assertEqual(out["SPYM"], 0.0)
        self.assertEqual(out["BIL"], 0.0)
        self.assertAlmostEqual(out["SGOV"], 0.34)
        self.assertAlmostEqual(out["IEF"], 0.66)      # 남는 몫(1 - 유지된 다리)은 거래하는 다리로
        self.assertAlmostEqual(sum(out.values()), 1.0)


class TestPlanning(unittest.TestCase):
    def setUp(self):
        self.prices = {"SPYM": 85.71, "SGOV": 100.47, "SPY": 728.08}

    def test_limit_price_cushion_and_rounding(self):
        self.assertEqual(limit_price(85.71, "buy", 0.005), 86.14)
        self.assertEqual(limit_price(85.71, "sell", 0.005), 85.28)

    def test_first_entry_integer_shares(self):
        res = plan_orders({"SPYM": 0.65, "SGOV": 0.35}, {}, self.prices, 7500.0,
                          lambda t: EXCH[t], FEES, cushion=0.005, ticket_usd=700.0, split_tickets=True)
        buys = [o for o in res["orders"] if o.side == "buy"]
        qty = {}
        for o in buys:
            qty[o.ticker] = qty.get(o.ticker, 0) + o.qty
        self.assertEqual(qty["SPYM"], 56)    # 4875 / 86.14 = 56.6 → 56주
        self.assertEqual(qty["SGOV"], 25)    # 2625 / 100.97 = 25.99 → 25주
        self.assertLessEqual(res["cash_after"], 7500 * 0.65 + 7500 * 0.35)  # 현금 음수 아님
        self.assertGreaterEqual(res["cash_after"], 0)
        for o in buys:                        # 1회 주문 ≤ $700 티켓
            self.assertLessEqual(o.est_amount, 700.0 + 1e-9)
            self.assertEqual(o.ord_dvsn, "00")  # 지정가 전용

    def test_sells_come_before_buys(self):
        holdings = {"SPY": 6, "SGOV": 10}     # 위험자산 교체 상황
        prices = {"SPY": 728.08, "SPYM": 85.71, "SGOV": 100.47}
        res = plan_orders({"SPYM": 0.65, "SGOV": 0.35}, holdings, prices, 7500.0,
                          lambda t: EXCH[t], FEES)
        sides = [o.side for o in res["orders"]]
        self.assertIn("sell", sides)
        self.assertEqual(sides, sorted(sides, key=lambda s: 0 if s == "sell" else 1))
        sold: dict[str, int] = {}
        for o in res["orders"]:
            if o.side == "sell":
                sold[o.ticker] = sold.get(o.ticker, 0) + o.qty
        self.assertEqual(sold["SPY"], 6)      # 전량 청산
        self.assertLessEqual(sold.get("SGOV", 0), 10)

    def test_never_sells_more_than_held(self):
        res = plan_orders({"SPYM": 0.10, "SGOV": 0.90}, {"SPYM": 3}, {"SPYM": 85.71, "SGOV": 100.47}, 7500.0,
                          lambda t: EXCH[t], FEES)
        sells = [o for o in res["orders"] if o.side == "sell" and o.ticker == "SPYM"]
        self.assertLessEqual(sum(o.qty for o in sells), 3)

    def test_ticket_cap_skips_order_above_700(self):
        # SPY 1주 728.08 > $700 → 신규 매수 통과 금지
        res = plan_orders({"SPY": 0.65, "SGOV": 0.35}, {}, {"SPY": 728.08, "SGOV": 100.47}, 7500.0,
                          lambda t: EXCH[t], FEES, ticket_usd=700.0, split_tickets=True)
        self.assertFalse([o for o in res["orders"] if o.ticker == "SPY"])
        self.assertTrue([o for o in res["orders"] if o.ticker == "SGOV"])

    def test_fees_sell_only_sec(self):
        self.assertAlmostEqual(fee_of("buy", 1000.0, 10, FEES), 2.5, places=6)
        self.assertAlmostEqual(fee_of("sell", 1000.0, 10, FEES), 2.5 + 1000 * 0.0000206, places=6)

    def test_no_orders_when_weights_on_target(self):
        holdings = {"SPYM": 56, "SGOV": 26}   # 대략 65/35
        res = plan_orders({"SPYM": 0.65, "SGOV": 0.35}, holdings, self.prices, 56 * 85.71 + 26 * 100.47,
                          lambda t: EXCH[t], FEES, min_drift_usd=25.0)
        self.assertEqual(len(res["orders"]), 0)

    def test_leftover_holding_sold_even_when_targets_in_band(self):
        # 버그2 가 주문계획까지 이어지는지: 밴드 안이어도 목표 외 잔여 종목은 매도된다.
        prices = {**self.prices, "BIL": 91.44}
        banded = strategy.apply_band({"SPYM": 0.65, "SGOV": 0.35},
                                     {"SPYM": 0.64, "SGOV": 0.34, "BIL": 0.02}, band=0.05)
        res = plan_orders(banded, {"SPYM": 56, "SGOV": 25, "BIL": 3}, prices, 7500.0,
                          lambda t: EXCH.get(t, "AMEX"), FEES)
        sells = [o for o in res["orders"] if o.side == "sell"]
        self.assertEqual([(o.ticker, o.qty) for o in sells], [("BIL", 3)])
        self.assertFalse([o for o in res["orders"] if o.side == "buy"])


class TestSafety(unittest.TestCase):
    def test_live_order_blocked(self):
        cfg = load_config(None, env="live")
        client = KISClient(cfg)
        with self.assertRaises(LiveTradingBlocked):
            client.order("buy", "SPYM", 1, 86.14, "AMEX")

    def test_default_is_dry_run_paper(self):
        for k in ("DRY_RUN", "KIS_ENV"):
            os.environ.pop(k, None)
        cfg = load_config(None)
        self.assertTrue(cfg.dry_run)
        self.assertEqual(cfg.env, "paper")

    def test_order_uses_limit_only(self):
        cfg = load_config(None, env="paper")
        self.assertEqual(DEFAULT_CONFIG["orders"]["ord_dvsn"], "00")
        self.assertEqual(cfg.orders["ord_dvsn"], "00")


class TestDefaultSignalTickers(unittest.TestCase):
    """기본 신호 티커는 실행 티커(SPYM/QQQM)와 같고, SPY/QQQ로 바꿀 수 있어야 한다."""

    def test_default_signal_universe_matches_execution_tickers(self):
        self.assertEqual(DEFAULT_CONFIG["strategy"]["signal_universe"], ["QQQM", "SPYM"])
        self.assertEqual(DEFAULT_CONFIG["strategy"]["defensive"], "IEF")

    def test_signal_universe_can_be_overridden_to_index_etfs(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump({"strategy": {"signal_universe": ["QQQ", "SPY"]}}, f)
            path = f.name
        try:
            cfg = load_config(path)
            self.assertEqual(cfg.strategy["signal_universe"], ["QQQ", "SPY"])
            self.assertEqual(cfg.strategy["defensive"], "IEF")        # 나머지 기본값은 유지
        finally:
            os.unlink(path)

    def test_sample_file_supports_default_signal(self):
        # 기본값을 SPYM/QQQM으로 쓰려면 샘플에 그 이력이 있어야 한다(300세션 = 252 룩백 + 신호일).
        raw = json.loads(SAMPLE.read_text(encoding="utf-8"))["tickers"]
        prices = {tk: sorted((str(d), float(c)) for d, c in rows) for tk, rows in raw.items()}
        st = DEFAULT_CONFIG["strategy"]
        # 신호·방어는 252룩백 + 신호일이 필요하고, 완충은 마지막 종가만 있으면 된다.
        for tk in [*st["signal_universe"], st["defensive"]]:
            self.assertIn(tk, prices)
            self.assertGreaterEqual(len(prices[tk]), 253, f"{tk} 이력 부족")
        self.assertIn(st["buffer"], prices)
        self.assertGreaterEqual(len(prices[st["buffer"]]), 1)
        pick = strategy.pick_risk(prices, "2026-11-30", tuple(st["signal_universe"]),
                                  st["defensive"], st["lookback_sessions"])
        self.assertEqual(pick["risk"], "SPYM")
        targets = strategy.target_weights(pick["risk"], st["risk_ratio"], st["buffer"], st["execution_alias"])
        self.assertEqual(targets, {"SPYM": 0.65, "SGOV": 0.35})


if __name__ == "__main__":
    unittest.main(verbosity=2)
