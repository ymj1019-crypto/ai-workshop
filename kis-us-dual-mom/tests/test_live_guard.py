"""실전 2중 잠금(ALLOW_LIVE)과 100만 원 상한 가드 테스트 — 네트워크·실 API 호출 없음.

덮는 것
  - config: ALLOW_LIVE 해석(env 전용, true/1/yes 만), MAX_LIVE_ORDER_KRW 상한 절단,
    USD_KRW_RATE 보수적 기본값
  - guard: 매수 소요 계산(수수료 포함·매도 제외), 계획 상한 경계, 1건 상한
  - KISClient.order: 모의 통과 / 실전 잠금 / 실전 1건 상한 / 매도는 건별 상한 미적용
  - runner.main: live --send 잠금·드라이런·상한 차단·상한 이내 전송, paper 무영향

실행: python -m unittest discover -s tests -v  (kis-us-dual-mom 폴더에서)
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

import runner                                                    # noqa: E402
from usdm.config import (HARD_MAX_LIVE_ORDER_KRW, load_config,    # noqa: E402
                         parse_allow_live, parse_krw_amount, parse_usd_krw_rate)
from usdm.guard import (DEFAULT_USD_KRW, KRW_HARD_CAP, LiveOrderLimitExceeded,  # noqa: E402
                        buy_requirement_usd, check_live_buy_cap, check_single_live_order,
                        limit_krw_of)
from usdm.kis import KISClient, LiveTradingBlocked                 # noqa: E402
from usdm.plan import Order                                      # noqa: E402

SAMPLE = Path(__file__).resolve().parents[1] / "sample" / "prices_20261204.json"

# 테스트는 주변 환경을 믿지 않는다 — 이 키들은 매번 지우고 시작한다.
ENV_KEYS = ("ALLOW_LIVE", "DRY_RUN", "KIS_ENV", "MAX_LIVE_ORDER_KRW", "USD_KRW_RATE",
            "KIS_APP_KEY", "KIS_APP_SECRET", "KIS_CANO", "KIS_ACNT_PRDT_CD", "KIS_NAV_USD")


@contextlib.contextmanager
def env(**kw):
    """kw 만 남기고 ENV_KEYS 는 지운 상태로 실행한다(종료 시 원복)."""
    with mock.patch.dict(os.environ, kw, clear=False):
        for k in ENV_KEYS:
            if k not in kw:
                os.environ.pop(k, None)
        yield


def buy(ticker: str, qty: int, price: float, fee: float = 0.0, side: str = "buy") -> Order:
    return Order(side, ticker, qty, price, "NASD", est_amount=qty * price, est_fee=fee)


class TestAllowLiveParsing(unittest.TestCase):
    def test_truthy_only_true_1_yes(self):
        for v in ("true", "TRUE", " True ", "1", "yes", "YES"):
            self.assertTrue(parse_allow_live(v), v)
        for v in (None, "", "false", "0", "no", "on", "y", "truee", "2"):
            self.assertFalse(parse_allow_live(v), v)

    def test_allow_live_is_env_only(self):
        with env(ALLOW_LIVE="true"):
            self.assertTrue(load_config(None, env="live").allow_live)
        with env():
            self.assertFalse(load_config(None, env="live").allow_live)
        with env(ALLOW_LIVE="false"):
            self.assertFalse(load_config(None, env="live").allow_live)

    def test_config_file_allow_live_is_ignored(self):
        # config.json 을 복사해도 잠금이 열리지 않아야 한다(env 전용 스위치).
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump({"allow_live": True}, f)
            path = f.name
        try:
            with env():
                self.assertFalse(load_config(path, env="live").allow_live)
        finally:
            os.unlink(path)


class TestKrwCapParsing(unittest.TestCase):
    def test_default_is_hard_cap(self):
        self.assertEqual(parse_krw_amount(None), HARD_MAX_LIVE_ORDER_KRW)
        self.assertEqual(parse_krw_amount(""), HARD_MAX_LIVE_ORDER_KRW)
        self.assertEqual(parse_krw_amount("garbage"), HARD_MAX_LIVE_ORDER_KRW)
        self.assertEqual(parse_krw_amount(0), HARD_MAX_LIVE_ORDER_KRW)
        self.assertEqual(parse_krw_amount(-1000), HARD_MAX_LIVE_ORDER_KRW)
        self.assertEqual(parse_krw_amount(float("nan")), HARD_MAX_LIVE_ORDER_KRW)

    def test_can_lower_within_hard_cap(self):
        self.assertEqual(parse_krw_amount(300_000), 300_000.0)
        self.assertEqual(parse_krw_amount("500000"), 500_000.0)
        self.assertEqual(parse_krw_amount(999_999.5), 999_999.5)

    def test_cannot_raise_above_hard_cap(self):
        self.assertEqual(parse_krw_amount(2_000_000), HARD_MAX_LIVE_ORDER_KRW)
        self.assertEqual(parse_krw_amount("1000001"), HARD_MAX_LIVE_ORDER_KRW)

    def test_env_cap_lowered_and_clamped(self):
        with env(MAX_LIVE_ORDER_KRW="300000"):
            cfg = load_config(None, env="live")
            self.assertEqual(cfg.max_live_order_krw, 300_000.0)
            self.assertEqual(limit_krw_of(cfg), 300_000.0)
            self.assertEqual(cfg.notes, [])
        with env(MAX_LIVE_ORDER_KRW="5000000"):
            cfg = load_config(None, env="live")
            self.assertEqual(cfg.max_live_order_krw, HARD_MAX_LIVE_ORDER_KRW)
            self.assertTrue(any("코드 상한" in n for n in cfg.notes))

    def test_bad_env_cap_does_not_loosen_config_value(self):
        # 환경변수를 잘못 적었다고 설정 파일의 더 낮은 상한이 되레 올라가면 안 된다.
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump({"max_live_order_krw": 200_000}, f)
            path = f.name
        try:
            with env(MAX_LIVE_ORDER_KRW="oops"):
                cfg = load_config(path, env="live")
            self.assertEqual(cfg.max_live_order_krw, 200_000.0)
        finally:
            os.unlink(path)


class TestUsdKrwRate(unittest.TestCase):
    def test_default_conservative_rate(self):
        self.assertEqual(parse_usd_krw_rate(None), DEFAULT_USD_KRW)
        self.assertEqual(parse_usd_krw_rate("abc"), DEFAULT_USD_KRW)
        self.assertEqual(parse_usd_krw_rate(-1400), DEFAULT_USD_KRW)      # 음수
        self.assertEqual(parse_usd_krw_rate(0), DEFAULT_USD_KRW)
        self.assertEqual(parse_usd_krw_rate(12), DEFAULT_USD_KRW)         # 상식 범위 밖(낮음)
        self.assertEqual(parse_usd_krw_rate(99_999), DEFAULT_USD_KRW)     # 상식 범위 밖(높음)

    def test_plausible_rate_used(self):
        self.assertEqual(parse_usd_krw_rate(1_300), 1_300.0)
        self.assertEqual(parse_usd_krw_rate("1450.5"), 1_450.5)

    def test_env_rate_flows_into_config(self):
        with env(USD_KRW_RATE="1300"):
            self.assertEqual(load_config(None, env="live").usd_krw_rate, 1_300.0)
        with env(USD_KRW_RATE="oops"):
            cfg = load_config(None, env="live")
            self.assertEqual(cfg.usd_krw_rate, DEFAULT_USD_KRW)
            self.assertTrue(any("USD_KRW_RATE" in n for n in cfg.notes))


class TestBuyRequirement(unittest.TestCase):
    def test_buys_only_and_includes_fees(self):
        orders = [buy("SPYM", 4, 86.14, 0.8614), buy("SGOV", 2, 100.97, 0.5049),
                  buy("SPYM", 5, 85.28, 1.0, side="sell")]
        got = buy_requirement_usd(orders)
        self.assertAlmostEqual(got, 344.56 + 0.8614 + 201.94 + 0.5049, places=6)

    def test_accepts_plan_record_dicts(self):
        rows = [{"side": "buy", "est_amount": 100.0, "est_fee": 0.25},
                {"side": "sell", "est_amount": 900.0, "est_fee": 2.0}]
        self.assertAlmostEqual(buy_requirement_usd(rows), 100.25, places=6)

    def test_no_buys_is_zero(self):
        self.assertEqual(buy_requirement_usd([]), 0.0)
        self.assertEqual(buy_requirement_usd([buy("SPYM", 1, 85.0, side="sell")]), 0.0)


class TestPlanCap(unittest.TestCase):
    def cfg(self, **envkw):
        with env(**envkw):
            return load_config(None, env="live")

    def test_under_cap_passes(self):
        cfg = self.cfg(USD_KRW_RATE="1450")
        # $547.87 × 1450 = 794,411원 < 1,000,000원
        info = check_live_buy_cap(cfg, [buy("SPYM", 4, 86.14, 0.8614), buy("SGOV", 2, 100.97, 0.5049)])
        self.assertAlmostEqual(info["usd"], 547.8663, places=3)
        self.assertAlmostEqual(info["krw"], 794_406.0, places=0)
        self.assertEqual(info["limit_krw"], 1_000_000)
        self.assertEqual(info["buy_orders"], 2)

    def test_over_cap_blocks(self):
        cfg = self.cfg(USD_KRW_RATE="1450")
        orders = [buy("SPYM", 6, 86.14, 1.2921), buy("SGOV", 2, 100.97, 0.5049)]
        with self.assertRaises(LiveOrderLimitExceeded) as ctx:
            check_live_buy_cap(cfg, orders)
        err = ctx.exception
        self.assertGreater(err.total_krw, 1_000_000)
        self.assertEqual(err.limit_krw, 1_000_000)
        self.assertAlmostEqual(err.rate, 1450.0)

    def test_boundary_exactly_at_cap_passes(self):
        cfg = self.cfg(USD_KRW_RATE="1000", MAX_LIVE_ORDER_KRW="1000000")
        # $1,000 × 1000원 = 정확히 1,000,000원
        info = check_live_buy_cap(cfg, [buy("SPYM", 10, 100.0)])
        self.assertEqual(info["krw"], 1_000_000.0)
        # 1원만 넘어도 막는다
        with self.assertRaises(LiveOrderLimitExceeded):
            check_live_buy_cap(cfg, [buy("SPYM", 10, 100.0, 0.01)])

    def test_missing_rate_uses_conservative_default(self):
        cfg = self.cfg()                       # USD_KRW_RATE 없음
        self.assertEqual(cfg.usd_krw_rate, DEFAULT_USD_KRW)
        # $700 × 1450 = 1,015,000원 → 기본 환율만으로도 100만 원 초과를 잡는다
        with self.assertRaises(LiveOrderLimitExceeded):
            check_live_buy_cap(cfg, [buy("SPY", 1, 700.0)])

    def test_lowered_cap_applies(self):
        cfg = self.cfg(MAX_LIVE_ORDER_KRW="300000", USD_KRW_RATE="1450")
        with self.assertRaises(LiveOrderLimitExceeded):
            check_live_buy_cap(cfg, [buy("SPYM", 4, 86.14, 0.8614)])   # 약 500,000원
        info = check_live_buy_cap(cfg, [buy("SPYM", 1, 86.14, 0.2154)])  # 약 125,000원
        self.assertLess(info["krw"], 300_000)

    def test_sells_do_not_raise_the_limit(self):
        cfg = self.cfg(USD_KRW_RATE="1450")
        orders = [buy("SPY", 6, 728.08, 10.9, side="sell"),    # 큰 매도
                  buy("SPYM", 7, 86.14, 1.5)]                  # 매수 604.5 + 1.5
        info = check_live_buy_cap(cfg, orders)
        self.assertAlmostEqual(info["usd"], 604.48, places=6)   # 매도는 상계하지 않는다
        with self.assertRaises(LiveOrderLimitExceeded):
            check_live_buy_cap(cfg, [buy("SPY", 6, 728.08, 10.9, side="sell"),
                                     buy("SPYM", 20, 86.14, 4.3)])   # 매수 $1,727


class TestSingleOrderCap(unittest.TestCase):
    def test_single_buy_over_cap_blocked(self):
        with env(USD_KRW_RATE="1450"):
            cfg = load_config(None, env="live")
        with self.assertRaises(LiveOrderLimitExceeded):
            check_single_live_order(cfg, "buy", "SPY", 1, 700.0, 1.75)   # $701.75 × 1450
        self.assertAlmostEqual(check_single_live_order(cfg, "buy", "SPYM", 1, 86.14, 0.0025),
                               86.14 * 1.0025 * 1450, places=2)

    def test_sell_not_capped_per_order(self):
        with env(USD_KRW_RATE="1450"):
            cfg = load_config(None, env="live")
        self.assertEqual(check_single_live_order(cfg, "sell", "SPY", 10, 728.08), 0.0)


class RecordingClient(KISClient):
    """_post 만 갈아 끼운 클라이언트 — 실제 HTTP 없음."""

    def __init__(self, cfg):
        super().__init__(cfg)
        self.posts: list[tuple[str, dict]] = []

    def _post(self, path: str, tr_id: str, body: dict) -> dict:
        self.posts.append((tr_id, body))
        return {"rt_cd": "0", "output": {"ODNO": "O1"}}


class TestKisClientLiveGuard(unittest.TestCase):
    def make(self, **envkw) -> RecordingClient:
        with env(**envkw):
            return RecordingClient(load_config(None, env="live"))

    def test_paper_order_still_sends(self):
        with env():
            client = RecordingClient(load_config(None, env="paper"))
        res = client.order("buy", "SPYM", 1, 86.14, "AMEX")
        self.assertEqual(str(res["rt_cd"]), "0")
        self.assertEqual(client.posts[0][0], "VTTT1002U")

    def test_live_locked_without_allow_live(self):
        client = self.make()
        with self.assertRaises(LiveTradingBlocked):
            client.order("buy", "SPYM", 1, 86.14, "AMEX")
        self.assertEqual(client.posts, [])          # 호출 자체가 없다

    def test_live_allow_live_false_is_locked(self):
        client = self.make(ALLOW_LIVE="false")
        with self.assertRaises(LiveTradingBlocked):
            client.order("buy", "SPYM", 1, 86.14, "AMEX")
        self.assertEqual(client.posts, [])

    def test_live_unlocked_small_buy_sends_live_tr(self):
        client = self.make(ALLOW_LIVE="true")
        res = client.order("buy", "SPYM", 1, 86.14, "AMEX")
        self.assertEqual(str(res["rt_cd"]), "0")
        self.assertEqual(client.posts[0][0], "TTTT1002U")   # 실전 매수 TR

    def test_live_single_order_over_cap_is_not_sent(self):
        client = self.make(ALLOW_LIVE="true")                # 기본 환율 1450
        with self.assertRaises(LiveOrderLimitExceeded):
            client.order("buy", "SPY", 1, 700.0, "AMEX")     # $700 × 1450 = 1,015,000원
        self.assertEqual(client.posts, [])

    def test_live_sell_not_capped_per_order(self):
        client = self.make(ALLOW_LIVE="true")
        res = client.order("sell", "SPY", 10, 728.08, "AMEX")
        self.assertEqual(str(res["rt_cd"]), "0")
        self.assertEqual(client.posts[0][0], "TTTT1006U")

    def test_cap_limit_exceeded_is_not_a_kis_rejection(self):
        # send_orders 가 '거부 1건'으로 삼키고 다음 주문을 계속 보내면 안 된다.
        from usdm.kis import KISError
        self.assertFalse(issubclass(LiveOrderLimitExceeded, KISError))


class RunnerHarness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def run_main(self, argv: list[str], **envkw):
        out, err = io.StringIO(), io.StringIO()
        # 이 파일은 실전 잠금·원화 상한만 본다. --send 경로의 당일 중복 게이트는
        # 오늘 미체결 0건으로 고정해 둔다(미체결 조회 게이트 자체는
        # test_kis_paging_psamount.py 의 TestDuplicateSendGuard 가 덮는다 — 실제 클라이언트로
        # 나가면 앱키가 없어 조회 실패(13)로 멈춘다).
        with env(**envkw), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(runner, "unfilled_orders", return_value=[]):
            code = runner.main(argv + ["--prices", str(SAMPLE), "--as-of", "2026-11-30",
                                       "--logdir", self.tmp.name,
                                       "--config", str(Path(self.tmp.name) / "config.json")])
        return code, out.getvalue(), err.getvalue()


class TestRunnerLiveSend(RunnerHarness):
    """장중 실주문 없음 — send_orders 를 가짜로 바꿔 '어디까지 갔는지'만 본다."""

    def test_live_send_without_allow_live_is_blocked(self):
        with mock.patch.object(runner, "send_orders") as send:
            with self.assertRaises(LiveTradingBlocked):
                self.run_main(["--env", "live", "--send", "--nav", "600"], DRY_RUN="false")
        send.assert_not_called()

    def test_live_send_with_allow_live_but_dry_run_returns_3(self):
        with mock.patch.object(runner, "send_orders") as send:
            code, _, err = self.run_main(["--env", "live", "--send", "--nav", "600"],
                                         ALLOW_LIVE="true")
        self.assertEqual(code, runner.EXIT_DRY_RUN)
        self.assertIn("DRY_RUN", err)
        send.assert_not_called()

    def test_live_send_over_cap_blocks_before_any_order(self):
        with mock.patch.object(runner, "send_orders") as send:
            with self.assertRaises(LiveOrderLimitExceeded) as ctx:
                self.run_main(["--env", "live", "--send", "--nav", "800"],
                              ALLOW_LIVE="true", DRY_RUN="false")
        send.assert_not_called()             # 매도 포함 한 건도 안 나간다
        self.assertGreater(ctx.exception.total_krw, 1_000_000)

    def test_live_send_under_cap_sends(self):
        with mock.patch.object(runner, "send_orders", return_value=[]) as send:
            code, out, _ = self.run_main(["--env", "live", "--send", "--nav", "600"],
                                         ALLOW_LIVE="true", DRY_RUN="false")
        self.assertEqual(code, 0)
        send.assert_called_once()
        self.assertIn("실전 상한", out)
        self.assertIn("통과", out)

    def test_live_plan_only_warns_over_cap_and_exits_0(self):
        # --send 가 아니면 계획만 보여 주고 멈춘다(차단 예고만).
        code, out, _ = self.run_main(["--env", "live", "--nav", "800"], ALLOW_LIVE="true")
        self.assertEqual(code, 0)
        self.assertIn("실전 상한 초과", out)

    def test_paper_send_is_not_krw_capped(self):
        # 모의는 가상 자금이라 원화 상한을 적용하지 않는다(기존 동작 유지).
        with mock.patch.object(runner, "send_orders", return_value=[]) as send:
            code, out, _ = self.run_main(["--env", "paper", "--send", "--nav", "7500"],
                                         DRY_RUN="false")
        self.assertEqual(code, 0)
        send.assert_called_once()
        self.assertNotIn("실전 상한", out)

    def test_live_lowered_cap_blocks_at_300k(self):
        with mock.patch.object(runner, "send_orders") as send:
            with self.assertRaises(LiveOrderLimitExceeded):
                self.run_main(["--env", "live", "--send", "--nav", "600"],
                              ALLOW_LIVE="true", DRY_RUN="false", MAX_LIVE_ORDER_KRW="300000")
        send.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
