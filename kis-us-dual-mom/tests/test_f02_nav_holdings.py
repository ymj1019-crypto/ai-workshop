"""F-02 테스트 — `--nav` 와 계좌 실제 보유 불일치 차단 + 실전 매도 대금 상한 + W-07. 네트워크 없음.

덮는 것
  1) guard.nav_holdings_mismatch — 전략 외 종목(stray), 보유 평가액 > NAV×1.05, 빈 보유 통과.
  2) --send 는 불일치면 주문 0건 + 종료코드 15 (레드팀 §2.2 F-02 재현: --nav 680 + 실제 보유 100주).
  3) --plan 은 경고만 남기고 exit 0, 계획 로그에 nav_mismatch 를 남긴다.
  4) 실전 매도 대금 상한(check_live_sell_cap) — 넘으면 종료코드 10(주문 0건), 계획은 통과/초과 표시.
  5) W-07: 순수 매도 계획은 주문가능 조회 실패(14)로 막히지 않는다(매수 0건).

실행: python3 -m unittest discover -s tests  (kis-us-dual-mom 폴더에서)
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import runner                                                       # noqa: E402
from usdm.config import load_config                                  # noqa: E402
from usdm.guard import (LiveOrderLimitExceeded, LiveSellLimitExceeded,  # noqa: E402
                        check_live_sell_cap, live_sell_cap_usd, nav_holdings_mismatch)
from usdm.kis import KISError                                         # noqa: E402
from usdm.plan import Order                                           # noqa: E402

APP = Path(__file__).resolve().parents[1]
SAMPLE = APP / "sample" / "prices_20261204.json"
SAMPLE_RAW = json.loads(SAMPLE.read_text(encoding="utf-8"))["tickers"]
SAMPLE_SERIES = {k: [tuple(x) for x in v] for k, v in SAMPLE_RAW.items()}

ENV_KEYS = ("ALLOW_LIVE", "DRY_RUN", "KIS_ENV", "MAX_LIVE_ORDER_KRW", "USD_KRW_RATE",
            "KIS_APP_KEY", "KIS_APP_SECRET", "KIS_CANO", "KIS_ACNT_PRDT_CD", "KIS_NAV_USD")

STRATEGY_TICKERS = {"SPYM", "QQQM", "IEF", "SGOV", "BIL"}
ENOUGH = {"frcr_ord_psbl_amt1": "1000000"}


@contextlib.contextmanager
def env(**kw):
    with mock.patch.dict(os.environ, kw, clear=False):
        for k in ENV_KEYS:
            if k not in kw:
                os.environ.pop(k, None)
        yield


def fake_kis(*, holdings=None, psamount=None, ps_error=None):
    made: dict = {}

    class Fake:
        def __init__(self, cfg, **kw):
            self.cfg = cfg
            made["client"] = self

        def daily(self, excd, symbol, *, sessions=300, bymd=""):
            return SAMPLE_SERIES.get(symbol, [])

        def holdings(self):
            return dict(holdings or {})

        def nav_usd(self):
            return 7500.0

        def psamount(self, ticker, price, excg="NASD"):
            if ps_error is not None:
                raise ps_error
            return dict(ENOUGH if psamount is None else psamount)

        def ccnl(self, start, end=""):
            return []

        def order(self, side, ticker, qty, price, excg):
            return {"rt_cd": "0", "output": {"ODNO": "O1"}}

    return Fake, made


class Harness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "state"
        self.logdir = Path(self.tmp.name) / "logs"

    def run_main(self, argv: list[str], fake=None, **envkw):
        out, err = io.StringIO(), io.StringIO()
        target = fake if fake is not None else fake_kis()[0]
        with env(**envkw), mock.patch.object(runner, "KISClient", target), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = runner.main(argv + ["--fetch", "--as-of", "2026-11-30",
                                           "--logdir", str(self.logdir),
                                           "--state-dir", str(self.state),
                                           "--config", str(Path(self.tmp.name) / "config.json")])
            except (LiveOrderLimitExceeded,) as e:
                return e, out.getvalue(), err.getvalue()
        return code, out.getvalue(), err.getvalue()

    def order_rows(self) -> list | None:
        f = self.logdir / f"{runner.now_kst():%Y-%m-%d}-orders.jsonl"
        if not f.exists():
            return None
        return [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line]

    def plan_rows(self) -> list:
        f = self.logdir / f"{runner.now_kst():%Y-%m-%d}-plan.jsonl"
        return [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line]


# ---------------------------------------------------------------- 1) guard 단위
class TestNavMismatchGuard(unittest.TestCase):
    def test_ratio_over_105_percent_is_mismatch(self):
        got = nav_holdings_mismatch({"SPYM": 100, "IEF": 50}, {"SPYM": 85.71, "IEF": 90.88},
                                    680, STRATEGY_TICKERS)
        self.assertIsNotNone(got)
        self.assertAlmostEqual(got["held_usd"], 13115.0, places=2)
        self.assertAlmostEqual(got["ratio"], 19.2868, places=3)
        self.assertEqual(got["stray"], {})

    def test_stray_ticker_is_mismatch_even_when_small(self):
        got = nav_holdings_mismatch({"SPYM": 1, "AAPL": 1}, {"SPYM": 85.71, "AAPL": 280.0, },
                                    7500, STRATEGY_TICKERS)
        self.assertIsNotNone(got)
        self.assertEqual(got["stray"], {"AAPL": 1})

    def test_within_tolerance_passes(self):
        # NAV 7,500 · 보유 7,800 (104%) → 통과(허용 105%).
        self.assertIsNone(nav_holdings_mismatch({"SPYM": 91}, {"SPYM": 85.71}, 7500, STRATEGY_TICKERS))

    def test_exactly_105_percent_passes(self):
        self.assertIsNone(nav_holdings_mismatch({"SPYM": 100}, {"SPYM": 78.75}, 7500,
                                                STRATEGY_TICKERS))

    def test_empty_holdings_pass(self):
        self.assertIsNone(nav_holdings_mismatch({}, {}, 680, STRATEGY_TICKERS))
        self.assertIsNone(nav_holdings_mismatch(None, {}, 680, STRATEGY_TICKERS))

    def test_zero_and_negative_quantities_ignored(self):
        self.assertIsNone(nav_holdings_mismatch({"SPYM": 0, "AAPL": 0}, {"SPYM": 1, "AAPL": 1},
                                                680, STRATEGY_TICKERS))


# ---------------------------------------------------------------- 2) --send 15
class TestSendBlocksOnNavMismatch(Harness):
    def test_send_blocks_with_15_and_sends_nothing(self):
        # 레드팀 재현 그대로: --nav 680 · 실제 100주 보유 → 매도 20건·$12,623 이 '통과'로 보였다.
        fake, made = fake_kis(holdings={"SPYM": 100, "IEF": 50})
        with mock.patch.object(runner, "send_orders") as send:
            code, _, err = self.run_main(["--send", "--nav", "680"], fake, DRY_RUN="false")
        self.assertEqual(code, runner.EXIT_NAV_MISMATCH)
        self.assertEqual(code, 15)
        send.assert_not_called()
        self.assertIsNone(self.order_rows())
        self.assertIsNone(runner.read_send_lock(self.state, runner.now_kst().strftime("%Y%m%d")))
        self.assertIn("계좌 보유가 --nav와 맞지 않습니다", err)
        self.assertIn("13,115.00", err)               # 보유 평가액
        self.assertIn("15", err)

    def test_stray_ticker_blocks(self):
        # 전략 외 종목은 가격이 있어야 여기까지 온다(없으면 2). 가격을 넣은 임시 파일로 확인.
        prices = dict(SAMPLE_RAW)
        prices["AAPL"] = [[d, 280.0] for d, _ in SAMPLE_RAW["SPYM"][-30:]]
        pf = Path(self.tmp.name) / "prices_aapl.json"
        pf.write_text(json.dumps({"tickers": prices}), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with env(DRY_RUN="false"), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = runner.main(["--send", "--nav", "7500", "--prices", str(pf),
                                "--holdings", '{"SPYM": 1, "AAPL": 1}',
                                "--as-of", "2026-11-30", "--logdir", str(self.logdir),
                                "--state-dir", str(self.state),
                                "--config", str(Path(self.tmp.name) / "config.json")])
        self.assertEqual(code, 15)
        self.assertIn("전략 외 AAPL", err.getvalue())

    def test_matching_holdings_pass(self):
        # NAV 7,500 · 56주($4,799) → 64% — 계획이 정상 진행된다.
        fake, _ = fake_kis(holdings={"SPYM": 56})
        with mock.patch.object(runner, "send_orders", return_value=[]) as send:
            code, _, _ = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
        self.assertEqual(code, 0)
        send.assert_called_once()

    def test_empty_holdings_pass(self):
        fake, _ = fake_kis(holdings={})
        with mock.patch.object(runner, "send_orders", return_value=[]) as send:
            code, _, _ = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
        self.assertEqual(code, 0)
        send.assert_called_once()


# ---------------------------------------------------------------- 3) --plan 경고
class TestPlanWarnsOnly(Harness):
    def test_plan_warns_and_exits_0(self):
        fake, _ = fake_kis(holdings={"SPYM": 100, "IEF": 50})
        code, out, _ = self.run_main(["--plan", "--nav", "680"], fake)
        self.assertEqual(code, 0)
        self.assertIn("⚠ 계좌 보유가 --nav와 맞지 않습니다", out)
        self.assertIn("--send 하면 주문을 한 건도 보내지 않고 종료코드 15", out)
        record = self.plan_rows()[-1]
        self.assertIsNotNone(record["nav_mismatch"])
        self.assertAlmostEqual(record["nav_mismatch"]["held_usd"], 13115.0, places=2)

    def test_plan_records_null_when_matching(self):
        fake, _ = fake_kis(holdings={"SPYM": 56})
        code, out, _ = self.run_main(["--plan", "--nav", "7500"], fake)
        self.assertEqual(code, 0)
        self.assertNotIn("계좌 보유가 --nav와 맞지 않습니다", out)
        self.assertIsNone(self.plan_rows()[-1]["nav_mismatch"])


# ---------------------------------------------------------------- 4) 실전 매도 상한
class TestLiveSellCap(Harness):
    def cfg(self, **kw):
        with env(**kw):
            return load_config(None, env="live")

    def test_cap_formula(self):
        info = live_sell_cap_usd(self.cfg(), 680.0)
        # 원화 상한 1,000,000×2 ÷ 1,450 = $1,379.31 vs NAV×1.2 = $816 → 큰 쪽
        self.assertAlmostEqual(info["by_krw_usd"], 1379.31, places=2)
        self.assertAlmostEqual(info["by_nav_usd"], 816.0, places=2)
        self.assertAlmostEqual(info["cap_usd"], 1379.31, places=2)

    def test_cap_raises_when_sells_exceed(self):
        orders = [Order("sell", "SPYM", 30, 85.28, "AMEX", est_amount=2558.4, est_fee=6.4)]
        with self.assertRaises(LiveSellLimitExceeded) as cm:
            check_live_sell_cap(self.cfg(), orders, nav_usd=680.0)   # 상한 $1,379
        self.assertGreater(cm.exception.cap_usd, 0)
        self.assertIn("매도 상한", str(cm.exception))

    def test_buy_only_plan_is_not_affected(self):
        orders = [Order("buy", "SGOV", 6, 100.97, "NYSE", est_amount=605.82, est_fee=1.51)]
        info = check_live_sell_cap(self.cfg(), orders, nav_usd=7500.0)
        self.assertEqual(info["usd"], 0.0)

    def test_send_blocks_live_overflow_with_10(self):
        # NAV 7,500 에 87주($7,457, 99%) — 불일치는 아니지만 실전 상한(매수 소요/매도 대금)이 걸린다.
        fake, _ = fake_kis(holdings={"SPYM": 87})
        res, out, err = self.run_main(["--env", "live", "--send", "--nav", "7500"], fake,
                                      ALLOW_LIVE="true", DRY_RUN="false")
        self.assertIsInstance(res, LiveOrderLimitExceeded)     # 종료코드 10 경로
        self.assertNotIn("주문 로그:", out)
        self.assertIsNone(self.order_rows())

    def test_send_blocks_sell_only_overflow_with_sell_cap(self):
        # 매수 0건 + 매도 $10,000 — 매수 상한은 통과하고 **매도 상한**($9,000 = NAV×1.2)이 막는다.
        plan = sell_only_plan()
        plan["orders"][0].est_amount = 10000.0
        plan["orders"][0].qty = 117
        plan["sell_proceeds"] = 10000.0
        fake, _ = fake_kis(holdings={})
        with mock.patch.object(runner, "plan_orders", return_value=plan), \
                mock.patch.object(runner, "send_orders") as send:
            res, _, _ = self.run_main(["--env", "live", "--send", "--nav", "7500"], fake,
                                      ALLOW_LIVE="true", DRY_RUN="false")
        self.assertIsInstance(res, LiveSellLimitExceeded)
        self.assertEqual(res.cap_usd, 9000.0)
        send.assert_not_called()
        self.assertIsNone(self.order_rows())

    def test_plan_shows_sell_cap_line(self):
        fake, _ = fake_kis(holdings={"SPYM": 87})
        out, err = io.StringIO(), io.StringIO()
        with env(ALLOW_LIVE="true"), mock.patch.object(runner, "KISClient", fake), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = runner.main(["--env", "live", "--plan", "--nav", "7500", "--fetch",
                                "--as-of", "2026-11-30", "--logdir", str(self.logdir),
                                "--state-dir", str(self.state),
                                "--config", str(Path(self.tmp.name) / "config.json")])
        self.assertEqual(code, 0)
        text = out.getvalue()
        self.assertIn("실전 매도 상한", text)
        self.assertIn("실전 상한 초과", text)                 # 매도 대금이 상한을 넘는다는 경고


# ---------------------------------------------------------------- 5) W-07
def sell_only_plan() -> dict:
    o = Order("sell", "SPYM", 10, 85.28, "AMEX", ref_price=85.71,
              est_amount=852.80, est_fee=2.15)
    return {
        "nav": 7500.0, "cash_before": 100.0,
        "targets": {"SPYM": 0.65}, "current_value": {"SPYM": 857.1},
        "target_value": {"SPYM": 4875.0}, "delta_value": {"SPYM": -4017.9},
        "orders": [o], "sell_proceeds": 852.8, "buy_spend": 0.0, "est_fees": 2.15,
        "cash_after": 950.65, "projected_weights": {"SPYM": 0.65, "_cash": 0.35},
    }


class TestPureSellPlanNotBlockedByPsamount(Harness):
    """W-07 — 매수 0건이면 주문가능 조회 실패(14)로 매도까지 막지 않는다."""

    def test_sell_only_plan_sends_despite_psamount_failure(self):
        fake, made = fake_kis(holdings={}, ps_error=KISError("HTTP 500 /inquire-psamount"))
        with mock.patch.object(runner, "plan_orders", return_value=sell_only_plan()), \
                mock.patch.object(runner, "send_orders",
                                  side_effect=lambda client, orders, records=None, out=print: [
                                      {"order": orders[0].as_dict(), "ok": True, "odno": "O1",
                                       "msg": "", "resp": {}}]) as send:
            code, out, err = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
        self.assertEqual(code, 0)                    # 14 가 아니다
        send.assert_called_once()
        self.assertIn("주문가능 조회 실패", out)       # 경고는 그대로 남는다

    def test_buy_plan_still_blocks_with_14(self):
        # 같은 조회 실패라도 매수 주문이 있으면 14 — W-07 은 매도 전용 예외다.
        fake, _ = fake_kis(holdings={}, ps_error=KISError("HTTP 500 /inquire-psamount"))
        with mock.patch.object(runner, "send_orders") as send:
            code, _, _ = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
        self.assertEqual(code, 14)
        send.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
