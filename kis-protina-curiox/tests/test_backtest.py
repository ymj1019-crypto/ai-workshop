"""백테스트 엔진 테스트 — 룩어헤드 없음, 비중 상한, 신호 재현, 상관 계산."""
from __future__ import annotations

import json
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import _support

from protina_curiox import backtest
from protina_curiox.config import Config
from protina_curiox.indicators import Bar

SAMPLE = Path(__file__).resolve().parents[1] / "sample"


def load(name):
    data = json.loads((SAMPLE / name).read_text(encoding="utf-8"))
    return [Bar(date=r["date"], open=r["open"], high=r["high"], low=r["low"],
                close=r["close"], volume=r["volume"]) for r in data["bars"]]


class BacktestTest(unittest.TestCase):
    def setUp(self):
        self.protina = load("468530_20261210.json")
        self.curiox = load("445680_20261210.json")
        self.market = load("kosdaq_20261210.json")

    def test_no_lookahead_entry_after_signal(self):
        for bars in (self.protina, self.curiox):
            result = backtest.run_backtest(bars, self.market, Config(), market_filter=False)
            for trade in result.trades:
                self.assertGreater(trade.entry_date, trade.signal_date,
                                   "체결은 신호 다음 거래일이어야 한다")

    def test_weight_never_exceeds_twenty_percent(self):
        result = backtest.run_backtest(self.curiox, self.market, Config(), market_filter=False)
        for trade in result.trades:
            self.assertLessEqual(trade.weight, 0.20)

    def test_closed_trades_have_reason(self):
        result = backtest.run_backtest(self.curiox, self.market, Config())
        for trade in result.trades:
            if "미청산" in trade.exit_date:
                continue
            self.assertTrue(trade.exit_reason)
            self.assertIn(trade.exit_reason,
                          {"stop", "gap_stop", "trend_exit", "time_exit", "take_profit"})

    def test_mdd_is_non_negative_and_bounded(self):
        result = backtest.run_backtest(self.curiox, self.market, Config())
        self.assertGreaterEqual(result.mdd_pct, 0.0)
        self.assertLessEqual(result.mdd_pct, 100.0)

    def test_market_filter_reduces_signals(self):
        on = backtest.run_backtest(self.curiox, self.market, Config(), market_filter=True)
        off = backtest.run_backtest(self.curiox, self.market, Config(), market_filter=False)
        self.assertLessEqual(on.signals, off.signals)
        self.assertGreater(on.blocked_market, 0)

    def test_stress_costs_lower_return(self):
        base = backtest.run_backtest(self.curiox, self.market, Config())
        stress = backtest.run_backtest(self.curiox, self.market, Config(), stress_costs=True)
        self.assertLessEqual(stress.total_return_pct, base.total_return_pct + 0.5)

    def test_signal_reproduced_on_december_9(self):
        bars = [b for b in self.protina if b.date <= "2026-12-09"]
        i = len(bars) - 1
        ok, kind = backtest._signal(bars, i, Config())
        self.assertTrue(ok, "12/9 눌림 재돌파 신호가 재현되어야 한다")
        self.assertEqual(kind, "pullback")

    def test_no_signal_on_december_10(self):
        bars = self.protina
        i = len(bars) - 1
        ok, _kind = backtest._signal(bars, i, Config())
        self.assertFalse(ok, "12/10은 3일 연속 MA5 위 — 신호가 아니다")

    def test_short_history_rejected(self):
        with self.assertRaises(ValueError):
            backtest.run_backtest(self.protina[:30], self.market, Config())


class TradeReturnTest(unittest.TestCase):
    def run_trade(self, daily_prices):
        start = date(2026, 1, 1)
        prices = [(100, 101, 99, 100)] * 63 + daily_prices
        bars = [
            Bar(date=(start + timedelta(days=i)).isoformat(), open=op, high=high,
                low=low, close=close, volume=1)
            for i, (op, high, low, close) in enumerate(prices)
        ]
        with patch.object(backtest, "_signal", return_value=(True, "pullback")):
            result = backtest.run_backtest(bars, [], Config(), market_filter=False)
        self.assertEqual(len(result.trades), 1)
        trade = result.trades[0]
        self.assertEqual(trade.exit_date, bars[-1].date)
        return trade

    def test_breakeven_then_stop(self):
        trade = self.run_trade([
            (100, 111, 99, 110),
            (105, 106, 100, 101),
        ])
        self.assertEqual(trade.exit_reason, "stop")
        self.assertAlmostEqual(trade.exit_price, 100.15)
        self.assertAlmostEqual(trade.return_pct, 0.99685 / 1.00015 - 1)

    def test_trailing_stop_rises_over_multiple_days_before_exit(self):
        trade = self.run_trade([
            (100, 113, 100, 113),  # ATR 2.79, stop 106
            (113, 114, 112, 114),  # ATR 2.73, stop 107
            (114, 115, 113, 115),  # ATR 2.68, stop 108
            (110, 111, 107, 109),
        ])
        self.assertEqual(trade.exit_reason, "stop")
        self.assertEqual(trade.exit_price, 108)
        self.assertAlmostEqual(trade.return_pct, 108 * 0.99685 / (100.15 * 1.00015) - 1)

    def test_half_take_profit_then_remaining_exit(self):
        trade = self.run_trade([
            (100, 117, 99, 110),  # 50 shares at the rounded 2R target of 116
            (99, 100, 98, 99),    # 50 shares at the gap-stop open of 99
        ])
        self.assertEqual(trade.exit_reason, "gap_stop")
        self.assertEqual(trade.exit_price, 99)
        self.assertAlmostEqual(trade.return_pct,
                               ((116 + 99) / 2) * 0.99685 / (100.15 * 1.00015) - 1)


class CorrelationTest(unittest.TestCase):
    def test_self_correlation_is_one(self):
        bars = load("468530_20261210.json")
        returns = backtest.daily_returns(bars)
        self.assertAlmostEqual(backtest.correlation(returns, returns), 1.0, places=6)

    def test_too_few_days_returns_none(self):
        self.assertIsNone(backtest.correlation({"2026-12-01": 0.01}, {"2026-12-01": 0.02}))

    def test_two_symbol_correlation_in_range(self):
        a = backtest.daily_returns(load("468530_20261210.json"))
        b = backtest.daily_returns(load("445680_20261210.json"))
        value = backtest.correlation(a, b)
        self.assertIsNotNone(value)
        self.assertGreaterEqual(value, -1.0)
        self.assertLessEqual(value, 1.0)


if __name__ == "__main__":
    unittest.main()
