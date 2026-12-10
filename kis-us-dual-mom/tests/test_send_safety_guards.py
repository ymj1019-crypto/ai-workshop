"""전송 전 안전 보완 2건 테스트 — 네트워크·KIS 실호출 없음.

덮는 것
  1) 우회 범위 분리
     - --force-resend 는 **당일 전송 락만** 우회한다. 재전송에서도 미체결 주문 조회·확인을
       수행하고, 조회 실패는 13, 미체결 있음은 12 로 막는다(한 건도 보내지 않는다).
     - 미체결 검사 우회는 명시적 --skip-open-order-check 로만. 이 플래그도 당일 락은 우회하지 못한다.
     - 안내·오류 메시지가 각 플래그의 실제 범위와 맞는지(13 안내가 --force-resend 를 우회책으로
       안내하지 않는지 등).
  2) 주문가능금액(psamount) 조회 실패 fail-closed
     - --send 에서 조회가 예외로 실패하면 주문 0건 + 종료코드 14.
     - --plan 은 기존처럼 경고 한 줄 후 --nav 기준으로 계속(exit 0).
     - 조회는 됐는데 0/빈값(외화 $0 은 통합증거금 계좌에서 정상)은 막지 않는다(기존 동작).
     - 조회 대상 자체가 없으면(빈 target) 검사 대상이 아니다.
     - 검사 순서: ALLOW_LIVE(9) → DRY_RUN(3) → 원화 상한(10) → 당일 락(12) → 미체결(13·12)
       → 주문가능 조회 실패(14) → 주문가능 부족(11) → 전송.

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
from usdm.guard import LiveOrderLimitExceeded                       # noqa: E402
from usdm.kis import KISError, LiveTradingBlocked                   # noqa: E402

SAMPLE = Path(__file__).resolve().parents[1] / "sample" / "prices_20261204.json"
SAMPLE_SERIES = {k: [tuple(x) for x in v]
                 for k, v in json.loads(SAMPLE.read_text(encoding="utf-8"))["tickers"].items()}

ENV_KEYS = ("ALLOW_LIVE", "DRY_RUN", "KIS_ENV", "MAX_LIVE_ORDER_KRW", "USD_KRW_RATE",
            "KIS_APP_KEY", "KIS_APP_SECRET", "KIS_CANO", "KIS_ACNT_PRDT_CD", "KIS_NAV_USD")

FOREIGN_ZERO_INTEGRATED = {"tr_crcy_cd": "USD", "ovrs_ord_psbl_amt": "0.0000",
                           "max_ord_psbl_qty": "0", "frcr_ord_psbl_amt1": "2,498.76",
                           "ovrs_max_ord_psbl_qty": "29"}


@contextlib.contextmanager
def env(**kw):
    """kw 만 남기고 ENV_KEYS 는 지운 상태로 실행한다(종료 시 원복)."""
    with mock.patch.dict(os.environ, kw, clear=False):
        for k in ENV_KEYS:
            if k not in kw:
                os.environ.pop(k, None)
        yield


def fake_kis(output: dict | None = None, error: Exception | None = None,
             holdings: dict | None = None, ccnl_rows: list | None = None,
             ccnl_error: Exception | None = None):
    """runner.KISClient 자리에 끼우는 가짜 클라이언트 팩토리(네트워크 없음)."""
    made: dict = {}
    held = {"SPYM": 56} if holdings is None else dict(holdings)
    pending = [] if ccnl_rows is None else list(ccnl_rows)

    class Fake:
        def __init__(self, cfg, **kw):
            self.cfg = cfg
            self.psamount_calls: list[tuple] = []
            self.ccnl_calls: list[str] = []
            made["client"] = self

        def daily(self, excd, symbol, *, sessions=300, bymd=""):
            return SAMPLE_SERIES.get(symbol, [])

        def holdings(self):
            return dict(held)

        def nav_usd(self):
            return 7500.0

        def psamount(self, ticker, price, excg="NASD"):
            self.psamount_calls.append((ticker, price, excg))
            if error is not None:
                raise error
            return dict(output or {})

        def ccnl(self, start, end=""):
            self.ccnl_calls.append(start)
            if ccnl_error is not None:
                raise ccnl_error
            return [dict(r) for r in pending]

    return Fake, made


def accepted_order(**kw) -> dict:
    order = {"side": "buy", "ticker": "SGOV", "qty": 6, "limit_price": 100.97}
    order.update(kw)
    return {"order": order, "ok": True, "odno": "O1", "msg": "", "resp": {}}


def pending_row(**kw) -> dict:
    row = {"odno": "O7", "pdno": "SPYM", "nccs_qty": "6", "ft_ord_qty": "6",
           "prcs_stat_name": "접수", "sll_buy_dvsn_cd_name": "매수"}
    row.update(kw)
    return row


ENOUGH = {"frcr_ord_psbl_amt1": "1000000"}     # 계획 매수 소요보다 넉넉한 주문가능금액


class Harness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "state"
        self.logdir = Path(self.tmp.name) / "logs"

    def day(self) -> str:
        return runner.now_kst().strftime("%Y%m%d")

    def existing_lock(self) -> Path:
        return runner.write_send_lock(self.state, self.day(), sent=[accepted_order()], order_count=1)

    def run_main(self, argv: list[str], fake=None, **envkw):
        out, err = io.StringIO(), io.StringIO()
        target = fake if fake is not None else fake_kis({})[0]
        with env(**envkw), mock.patch.object(runner, "KISClient", target), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = runner.main(argv + ["--fetch", "--as-of", "2026-11-30",
                                           "--logdir", str(self.logdir),
                                           "--state-dir", str(self.state),
                                           "--config", str(Path(self.tmp.name) / "config.json")])
            except (LiveTradingBlocked, LiveOrderLimitExceeded) as e:
                return e, out.getvalue(), err.getvalue()
        return code, out.getvalue(), err.getvalue()

    def order_log_rows(self) -> list | None:
        """주문 로그가 만들어졌으면 그 행들, 아예 없으면 None(한 건도 안 보냈다는 증거)."""
        f = self.logdir / f"{runner.now_kst():%Y-%m-%d}-orders.jsonl"
        if not f.exists():
            return None
        return [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line]


# ---------------------------------------------------------------- 1) 우회 범위 분리
class TestForceResendScope(Harness):
    """--force-resend 는 당일 락만 우회한다 — 미체결 조회·확인은 그대로."""

    def test_force_resend_still_queries_unfilled_then_sends(self):
        self.existing_lock()                                  # 락이 있어도
        fake, made = fake_kis(ENOUGH, ccnl_rows=[])
        with mock.patch.object(runner, "send_orders", return_value=[accepted_order()]) as send:
            code, _, err = self.run_main(["--send", "--nav", "7500", "--force-resend"], fake,
                                         DRY_RUN="false")
        self.assertEqual(code, 0)
        send.assert_called_once()
        self.assertEqual(made["client"].ccnl_calls, [self.day()])   # 미체결 조회는 그대로 한다
        self.assertIn("당일 전송 락만 건너뜁니다", err)

    def test_force_resend_query_failure_still_fails_closed_13(self):
        # 재전송에서 미체결 조회가 실패해도 '모르면 보내지 않는다' — 13.
        fake, made = fake_kis(ENOUGH, ccnl_error=KISError("HTTP 500 /inquire-ccnl"))
        with mock.patch.object(runner, "send_orders") as send:
            code, _, err = self.run_main(["--send", "--nav", "7500", "--force-resend"], fake,
                                         DRY_RUN="false")
        self.assertEqual(code, runner.EXIT_OPEN_ORDER_CHECK_FAILED)
        self.assertEqual(code, 13)
        send.assert_not_called()
        self.assertEqual(made["client"].ccnl_calls, [self.day()])
        self.assertIsNone(self.order_log_rows())              # 한 건도 안 나갔다
        self.assertIn("미체결 주문 조회 실패", err)
        self.assertIn("--skip-open-order-check", err)         # 우회책은 새 플래그로 안내
        self.assertNotIn("보내려면 --force-resend", err)      # 옛 안내 문구가 남지 않는다

    def test_force_resend_network_error_also_fails_closed_13(self):
        for exc in (ConnectionError("connection reset by peer"), TimeoutError("timed out"),
                    OSError("getaddrinfo failed"), ValueError("응답 형식 오류")):
            with self.subTest(exc=type(exc).__name__):
                self.setUp()
                fake, _ = fake_kis(ENOUGH, ccnl_error=exc)
                with mock.patch.object(runner, "send_orders") as send:
                    code, _, _ = self.run_main(["--send", "--nav", "7500", "--force-resend"], fake,
                                               DRY_RUN="false")
                self.assertEqual(code, 13)
                send.assert_not_called()

    def test_force_resend_still_blocks_on_unfilled_rows_12(self):
        fake, made = fake_kis(ENOUGH, ccnl_rows=[pending_row()])
        with mock.patch.object(runner, "send_orders") as send:
            code, _, err = self.run_main(["--send", "--nav", "7500", "--force-resend"], fake,
                                         DRY_RUN="false")
        self.assertEqual(code, runner.EXIT_DUPLICATE_SEND)
        self.assertEqual(code, 12)
        send.assert_not_called()
        self.assertIsNone(self.order_log_rows())
        self.assertEqual(made["client"].ccnl_calls, [self.day()])
        self.assertIn("미체결", err)
        self.assertIn("O7", err)


class TestSkipOpenOrderCheck(Harness):
    """미체결 검사 우회는 명시적 --skip-open-order-check 로만, 그리고 락은 그대로 본다."""

    def test_skip_flag_skips_unfilled_query(self):
        fake, made = fake_kis(ENOUGH, ccnl_error=KISError("HTTP 500 /inquire-ccnl"))
        with mock.patch.object(runner, "send_orders", return_value=[accepted_order()]) as send:
            code, _, err = self.run_main(["--send", "--nav", "7500", "--skip-open-order-check"],
                                         fake, DRY_RUN="false")
        self.assertEqual(code, 0)
        send.assert_called_once()
        self.assertEqual(made["client"].ccnl_calls, [])        # 조회 자체를 하지 않는다
        self.assertIn("--skip-open-order-check", err)

    def test_skip_flag_ignores_pending_rows(self):
        fake, made = fake_kis(ENOUGH, ccnl_rows=[pending_row()])
        with mock.patch.object(runner, "send_orders", return_value=[accepted_order()]) as send:
            code, _, _ = self.run_main(["--send", "--nav", "7500", "--skip-open-order-check"],
                                       fake, DRY_RUN="false")
        self.assertEqual(code, 0)
        send.assert_called_once()
        self.assertEqual(made["client"].ccnl_calls, [])

    def test_skip_flag_does_not_bypass_send_lock(self):
        # 락(12)은 새 플래그로도 열리지 않는다 — 락 우회는 --force-resend 의 몫.
        self.existing_lock()
        fake, made = fake_kis(ENOUGH, ccnl_rows=[])
        with mock.patch.object(runner, "send_orders") as send:
            code, _, err = self.run_main(["--send", "--nav", "7500", "--skip-open-order-check"],
                                         fake, DRY_RUN="false")
        self.assertEqual(code, runner.EXIT_DUPLICATE_SEND)
        send.assert_not_called()
        self.assertEqual(made["client"].ccnl_calls, [])
        self.assertIn("--force-resend", err)                   # 락 안내는 그대로 --force-resend

    def test_both_flags_send_after_human_reconcile(self):
        # 사람이 --reconcile 로 확인한 경우: 락 + 미체결 확인을 둘 다 명시적으로 열면 보낸다.
        self.existing_lock()
        fake, made = fake_kis(ENOUGH, ccnl_error=KISError("HTTP 500 /inquire-ccnl"))
        with mock.patch.object(runner, "send_orders", return_value=[accepted_order()]) as send:
            code, _, _ = self.run_main(["--send", "--nav", "7500",
                                        "--force-resend", "--skip-open-order-check"], fake,
                                       DRY_RUN="false")
        self.assertEqual(code, 0)
        send.assert_called_once()
        self.assertEqual(made["client"].ccnl_calls, [])

    def test_lock_check_comes_before_open_order_check(self):
        # 락이 있으면 미체결 조회를 하지도 않고 12 로 끝난다(조회 실패 13 이 락 차단을 가리지 않는다).
        self.existing_lock()
        fake, made = fake_kis(ENOUGH, ccnl_error=KISError("HTTP 500 /inquire-ccnl"))
        with mock.patch.object(runner, "send_orders") as send:
            code, _, _ = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
        self.assertEqual(code, 12)
        send.assert_not_called()
        self.assertEqual(made["client"].ccnl_calls, [])

    def test_help_text_describes_each_scope(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                runner.main(["--help"])
        self.assertEqual(ctx.exception.code, 0)
        text = out.getvalue()
        self.assertIn("--force-resend", text)
        self.assertIn("--skip-open-order-check", text)
        self.assertIn("미체결", text)


# ---------------------------------------------------------------- 2) psamount fail-closed
class TestBuyingPowerFailClosed(Harness):
    """--send 에서 주문가능금액 조회가 예외로 실패하면 주문 0건 + 종료코드 14."""

    def test_send_blocks_with_14_and_sends_nothing(self):
        fake, made = fake_kis(error=KISError("HTTP 500 /inquire-psamount"))
        with mock.patch.object(runner, "send_orders") as send:
            code, _, err = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
        self.assertEqual(code, runner.EXIT_BUYING_POWER_CHECK_FAILED)
        self.assertEqual(code, 14)
        send.assert_not_called()
        self.assertIsNone(self.order_log_rows())
        self.assertIn("주문가능금액 조회 실패", err)
        self.assertIn("HTTP 500", err)
        self.assertIn("한 건도 보내지 않았습니다", err)
        self.assertIn("14", err)
        ticker = made["client"].psamount_calls[0][0]
        self.assertIn(f"조회 실패({ticker})", err)            # 어느 종목 조회가 실패했는지

    def test_send_blocks_for_network_errors_too(self):
        for exc in (ConnectionError("connection reset by peer"), TimeoutError("timed out"),
                    OSError("getaddrinfo failed"), ValueError("응답 형식 오류")):
            with self.subTest(exc=type(exc).__name__):
                self.setUp()
                fake, _ = fake_kis(error=exc)
                with mock.patch.object(runner, "send_orders") as send:
                    code, _, _ = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
                self.assertEqual(code, 14)
                send.assert_not_called()

    def test_plan_still_warns_and_exits_0(self):
        # --plan 은 기존 동작 유지 — 경고 한 줄, 계획은 --nav 기준으로 계속.
        fake, _ = fake_kis(error=KISError("HTTP 500 /inquire-psamount"))
        code, out, _ = self.run_main(["--plan", "--nav", "7500"], fake)
        self.assertEqual(code, 0)
        self.assertIn("주문가능 조회 실패", out)
        self.assertIn("HTTP 500", out)
        self.assertTrue((self.logdir / f"{runner.now_kst():%Y-%m-%d}-plan.jsonl").exists())

    def test_zero_or_empty_fields_still_proceed(self):
        # 조회는 성공했는데 0/빈값(외화 $0 은 통합증거금 계좌에서 정상) → 막지 않는다(기존 동작).
        fake, _ = fake_kis({"ovrs_ord_psbl_amt": "0", "frcr_ord_psbl_amt1": "0"})
        with mock.patch.object(runner, "send_orders", return_value=[accepted_order()]) as send:
            code, out, _ = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
        self.assertEqual(code, 0)
        send.assert_called_once()
        self.assertIn("확인하지 못했습니다", out)

    def test_no_target_is_not_a_failure(self):
        # buying_power_target 이 빈 문자열이면 조회 자체를 하지 않는다 — 14 검사 대상이 아니다.
        cfg = load_config(None, env="paper")
        fake, made = fake_kis(error=KISError("never called"))
        with env(), contextlib.redirect_stdout(io.StringIO()):
            res = runner.report_buying_power(fake(cfg), cfg, {"orders": []}, {})
        self.assertIsNone(res.bp)
        self.assertIsNone(res.target)
        self.assertIsNone(res.error)
        self.assertEqual(made["client"].psamount_calls, [])

    def test_success_path_reports_no_error(self):
        cfg = load_config(None, env="paper")
        with env(), contextlib.redirect_stdout(io.StringIO()):
            res = runner.report_buying_power(fake_kis(FOREIGN_ZERO_INTEGRATED)[0](cfg), cfg,
                                             {"orders": []}, {"SPYM": 85.71})
        self.assertIsNotNone(res.bp)
        self.assertEqual(res.error, None)
        self.assertEqual(res.target[0], "SPYM")

    def test_no_orders_to_send_is_not_blocked(self):
        # 밴드 안이라 보낼 주문이 0건이면 주문가능 조회가 실패해도 14 로 막지 않는다(막을 것도 없다).
        fake, _ = fake_kis(error=KISError("HTTP 500 /inquire-psamount"),
                           holdings={"SPYM": 56, "SGOV": 25})
        with mock.patch.object(runner, "send_orders") as send:
            code, out, _ = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
        self.assertEqual(code, 0)
        self.assertIn("주문 없음", out)
        self.assertIn("주문가능 조회 실패", out)

    def test_no_psamount_without_fetch(self):
        # --fetch 없이 --prices 만 쓰면 주문가능 조회 자체를 하지 않는다(기존 동작).
        out = io.StringIO()
        with env(DRY_RUN="false"), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(runner, "KISClient", fake_kis({})[0]), \
                mock.patch.object(runner, "send_orders", return_value=[]):
            code = runner.main(["--send", "--nav", "7500", "--prices", str(SAMPLE),
                                "--as-of", "2026-11-30", "--logdir", str(self.logdir),
                                "--state-dir", str(self.state),
                                "--config", str(Path(self.tmp.name) / "config.json")])
        self.assertEqual(code, 0)
        self.assertNotIn("주문가능:", out.getvalue())


class TestGuardOrdering(Harness):
    """14 는 12·13 뒤, 11 앞에서만 본다 — 앞선 실전 가드를 대체하지 않는다."""

    def test_allow_live_lock_still_first(self):
        fake, _ = fake_kis(error=KISError("HTTP 500 /inquire-psamount"))
        with mock.patch.object(runner, "send_orders") as send:
            err, _, _ = self.run_main(["--env", "live", "--send", "--nav", "7500"], fake,
                                      DRY_RUN="false")
        self.assertIsInstance(err, LiveTradingBlocked)        # 9
        send.assert_not_called()

    def test_dry_run_still_second(self):
        fake, _ = fake_kis(error=KISError("HTTP 500 /inquire-psamount"))
        with mock.patch.object(runner, "send_orders") as send:
            code, _, err = self.run_main(["--env", "live", "--send", "--nav", "7500"], fake,
                                         ALLOW_LIVE="true")
        self.assertEqual(code, runner.EXIT_DRY_RUN)           # 3
        send.assert_not_called()

    def test_krw_cap_still_before_buying_power_check(self):
        fake, _ = fake_kis(error=KISError("HTTP 500 /inquire-psamount"), holdings={})
        with mock.patch.object(runner, "send_orders") as send:
            err, _, _ = self.run_main(["--env", "live", "--send", "--nav", "800"], fake,
                                      ALLOW_LIVE="true", DRY_RUN="false")
        self.assertIsInstance(err, LiveOrderLimitExceeded)    # 10
        send.assert_not_called()

    def test_send_lock_still_before_buying_power_check(self):
        self.existing_lock()
        fake, _ = fake_kis(error=KISError("HTTP 500 /inquire-psamount"))
        with mock.patch.object(runner, "send_orders") as send:
            code, _, _ = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
        self.assertEqual(code, 12)
        send.assert_not_called()

    def test_open_order_check_failure_still_before_buying_power_check(self):
        fake, _ = fake_kis(error=KISError("HTTP 500 /inquire-psamount"),
                           ccnl_error=KISError("HTTP 500 /inquire-ccnl"))
        with mock.patch.object(runner, "send_orders") as send:
            code, _, _ = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
        self.assertEqual(code, 13)
        send.assert_not_called()

    def test_insufficient_check_still_after_buying_power_check(self):
        # 조회 실패(14)가 '주문가능 부족(11)'보다 먼저 — 조회된 금액이 없으니 11 은 보지 않는다.
        fake, _ = fake_kis({"frcr_ord_psbl_amt1": "1"}, ccnl_rows=[])
        with mock.patch.object(runner, "send_orders") as send:
            code, _, _ = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
        self.assertEqual(code, runner.EXIT_INSUFFICIENT)      # 11 (조회 성공 + 부족)
        send.assert_not_called()

    def test_paper_send_is_fail_closed_too(self):
        # 모의(paper)도 주문가능 조회 실패는 14 — 가상 자금으로도 확인 없이 보내지 않는다.
        fake, _ = fake_kis(error=KISError("HTTP 500 /inquire-psamount"))
        with mock.patch.object(runner, "send_orders") as send:
            code, _, _ = self.run_main(["--send", "--nav", "7500"], fake,
                                       KIS_ENV="paper", DRY_RUN="false")
        self.assertEqual(code, 14)
        send.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
