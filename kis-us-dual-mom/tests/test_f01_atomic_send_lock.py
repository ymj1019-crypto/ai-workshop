"""F-01 테스트 — 당일 전송 락의 원자적 점유 + 전송 중 예외 안전성. 네트워크·KIS 실호출 없음.

덮는 것
  1) 원자적 점유(acquire_send_lock)
     - open(...,"x") 로 state="sending" 락을 만들고, 두 번째 점유는 None(→ 종료코드 12).
     - 8개 스레드가 동시에 노려도 정확히 1개만 이긴다(뮤텍스).
     - --force-resend(force=True)는 사람이 확인한 경우 — 기존 락을 지우고 다시 잡는다.
  2) 점유가 **전송 전**이라는 것
     - send_orders 가 불리는 순간 락 파일이 이미 state="sending" 으로 존재한다.
     - 다른 실행이 점유 중(sending)이면 main 은 12 로 끝나고 send_orders 를 부르지 않는다.
  3) try/finally 기록
     - 전송 중 네트워크 오류(transport) → 남은 주문 중단 + 접수·미확인 내역 orders.jsonl 기록 +
       락 state="partial" + 종료코드 16.
     - 전송 중 KeyboardInterrupt/창 닫기 → 예외는 그대로 올라가지만, 이미 접수된 내역과 partial 락이 남는다.
     - 전부 거부 → 락을 남기지 않는다(기존 동작 유지).
  4) kis.py 의 requests 예외 → KISError(transport) 변환과 전송 루프 중단.

실행: python3 -m unittest discover -s tests  (kis-us-dual-mom 폴더에서)
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import runner                                                       # noqa: E402
from usdm.config import load_config                                  # noqa: E402
from usdm.kis import KISClient, KISError                             # noqa: E402
from usdm.plan import Order                                          # noqa: E402

SAMPLE = Path(__file__).resolve().parents[1] / "sample" / "prices_20261204.json"
SAMPLE_SERIES = {k: [tuple(x) for x in v]
                 for k, v in json.loads(SAMPLE.read_text(encoding="utf-8"))["tickers"].items()}

ENV_KEYS = ("ALLOW_LIVE", "DRY_RUN", "KIS_ENV", "MAX_LIVE_ORDER_KRW", "USD_KRW_RATE",
            "KIS_APP_KEY", "KIS_APP_SECRET", "KIS_CANO", "KIS_ACNT_PRDT_CD", "KIS_NAV_USD")

ENOUGH = {"frcr_ord_psbl_amt1": "1000000"}


@contextlib.contextmanager
def env(**kw):
    with mock.patch.dict(os.environ, kw, clear=False):
        for k in ENV_KEYS:
            if k not in kw:
                os.environ.pop(k, None)
        yield


def ok_order(**kw) -> dict:
    order = {"side": "buy", "ticker": "SGOV", "qty": 6, "limit_price": 100.97}
    order.update(kw)
    return {"order": order, "ok": True, "odno": "O1", "msg": "", "resp": {}}


def fake_kis(*, holdings=None, psamount=None, on_order=None):
    """runner.KISClient 자리에 끼우는 가짜 클라이언트. on_order(n) 이 예외를 던질 수 있다."""
    made: dict = {"orders": []}
    held = {} if holdings is None else dict(holdings)

    class Fake:
        def __init__(self, cfg, **kw):
            self.cfg = cfg
            made["client"] = self

        def daily(self, excd, symbol, *, sessions=300, bymd=""):
            return SAMPLE_SERIES.get(symbol, [])

        def holdings(self):
            return dict(held)

        def nav_usd(self):
            return 7500.0

        def psamount(self, ticker, price, excg="NASD"):
            return dict(psamount if psamount is not None else ENOUGH)

        def ccnl(self, start, end=""):
            return []

        def order(self, side, ticker, qty, price, excg):
            made["orders"].append((side, ticker, qty))
            n = len(made["orders"])
            if on_order is not None:
                on_order(n)
            return {"rt_cd": "0", "output": {"ODNO": f"O{n}"}}

    return Fake, made


def transport_error() -> KISError:
    return KISError("네트워크 오류(ConnectionError): connection reset by peer", transport=True)


class Harness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "state"
        self.logdir = Path(self.tmp.name) / "logs"

    def day(self) -> str:
        return runner.now_kst().strftime("%Y%m%d")

    def lock_file(self) -> Path:
        return runner.send_lock_path(self.state, self.day())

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
            except BaseException as e:      # KeyboardInterrupt 도 그대로 넘겨 테스트가 판단
                return e, out.getvalue(), err.getvalue()
        return code, out.getvalue(), err.getvalue()

    def order_rows(self) -> list | None:
        f = self.logdir / f"{runner.now_kst():%Y-%m-%d}-orders.jsonl"
        if not f.exists():
            return None
        return [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line]

    def lock_data(self) -> dict | None:
        p = self.lock_file()
        if not p.exists():
            return None
        return json.loads(p.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- 1) 원자적 점유
class TestAcquireSendLock(Harness):
    def orders(self) -> list[Order]:
        return [Order("sell", "SPYM", 5, 85.28, "AMEX"),
                Order("buy", "SGOV", 1, 100.97, "NYSE")]

    def test_creates_sending_lock(self):
        p = runner.acquire_send_lock(self.state, self.day(), orders=self.orders())
        self.assertIsNotNone(p)
        data = self.lock_data()
        self.assertEqual(data["state"], "sending")
        self.assertEqual(data["pid"], os.getpid())
        self.assertEqual(data["orders"], 2)
        self.assertEqual([o["ticker"] for o in data["order_list"]], ["SPYM", "SGOV"])

    def test_second_acquire_loses(self):
        self.assertIsNotNone(runner.acquire_send_lock(self.state, self.day(), orders=self.orders()))
        self.assertIsNone(runner.acquire_send_lock(self.state, self.day(), orders=self.orders()))

    def test_force_reacquires_after_human_reconcile(self):
        self.assertIsNotNone(runner.acquire_send_lock(self.state, self.day(), orders=self.orders()))
        p = runner.acquire_send_lock(self.state, self.day(), orders=1, force=True)
        self.assertIsNotNone(p)
        self.assertEqual(self.lock_data()["orders"], 1)

    def test_read_reports_sending_state(self):
        runner.acquire_send_lock(self.state, self.day(), orders=self.orders())
        lock = runner.read_send_lock(self.state, self.day())
        self.assertEqual(lock["state"], "sending")
        self.assertEqual(lock["pid"], os.getpid())

    def test_only_one_wins_under_race(self):
        # 뮤텍스 성질 — 8개 스레드가 같은 순간에 노려도 정확히 1개만 락을 만든다.
        workers = 8
        barrier = threading.Barrier(workers)
        results: list = []
        lock = threading.Lock()

        def go():
            barrier.wait(10)
            got = runner.acquire_send_lock(self.state, self.day(), orders=1)
            with lock:
                results.append(got)

        threads = [threading.Thread(target=go) for _ in range(workers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(sum(1 for r in results if r is not None), 1)
        self.assertEqual(len(results), workers)
        self.assertEqual(self.lock_data()["state"], "sending")


# ---------------------------------------------------------------- 2) 전송 전 점유
class TestLockHeldBeforeSending(Harness):
    def test_lock_exists_and_says_sending_while_send_orders_runs(self):
        seen: dict = {}

        def probe(client, orders, *, records=None, out=print):
            data = json.loads(self.lock_file().read_text(encoding="utf-8"))
            seen.update(data)
            return [ok_order()]

        fake, _ = fake_kis(holdings={})
        with mock.patch.object(runner, "send_orders", probe):
            code, _, _ = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
        self.assertEqual(code, 0)
        self.assertEqual(seen["state"], "sending")           # 보내는 순간 이미 점유돼 있다
        self.assertEqual(seen["pid"], os.getpid())
        self.assertGreaterEqual(seen["orders"], 1)
        self.assertEqual(len(seen["order_list"]), seen["orders"])
        final = self.lock_data()
        self.assertEqual(final["accepted"], 1)
        self.assertIn(final["state"], {"done", "partial"})    # sending 에서 확정으로 바뀐다
        self.assertNotEqual(final["state"], "sending")

    def test_existing_sending_lock_blocks_with_12(self):
        p = runner.send_lock_path(self.state, self.day())
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"state": "sending", "pid": 999999, "at": "2026-12-10T23:40:00+0900",
                                 "orders": 20}), encoding="utf-8")
        fake, made = fake_kis(holdings={})
        with mock.patch.object(runner, "send_orders") as send:
            code, _, err = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
        self.assertEqual(code, runner.EXIT_DUPLICATE_SEND)
        self.assertEqual(code, 12)
        send.assert_not_called()
        self.assertEqual(made["orders"], [])
        self.assertIsNone(self.order_rows())
        self.assertIn("전송이 진행 중이거나 중단된", err)
        self.assertIn("--reconcile", err)

    def test_losing_the_race_inside_main_blocks_with_12(self):
        # 두 실행이 검사를 모두 통과한 뒤 점유에서 진 경우 — 주문은 나가지 않는다.
        fake, made = fake_kis(holdings={})
        with mock.patch.object(runner, "acquire_send_lock", return_value=None), \
                mock.patch.object(runner, "send_orders") as send:
            code, _, err = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
        self.assertEqual(code, 12)
        send.assert_not_called()
        self.assertEqual(made["orders"], [])
        self.assertIn("다른 실행이 오늘", err)

    def test_force_resend_skips_existing_lock_and_reacquires(self):
        p = runner.send_lock_path(self.state, self.day())
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"state": "done", "pid": 1, "accepted": 3}), encoding="utf-8")
        fake, _ = fake_kis(holdings={})
        with mock.patch.object(runner, "send_orders", return_value=[ok_order()]) as send:
            code, _, _ = self.run_main(["--send", "--nav", "7500", "--force-resend"], fake,
                                       DRY_RUN="false")
        self.assertEqual(code, 0)
        send.assert_called_once()
        data = self.lock_data()
        self.assertEqual(data["pid"], os.getpid())          # 새로 점유한 락
        self.assertEqual(data["accepted"], 1)               # 목이 1건만 접수로 돌려줬다
        self.assertEqual(data["state"], "partial")


# ---------------------------------------------------------------- 3) finally 기록
class TestSendLoopFinally(Harness):
    def test_transport_error_stops_remaining_and_records_partial(self):
        def boom(n):
            if n == 2:
                raise transport_error()

        fake, made = fake_kis(holdings={}, on_order=boom)
        code, _, err = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
        self.assertEqual(code, runner.EXIT_SEND_INCOMPLETE)
        self.assertEqual(code, 16)
        self.assertEqual(len(made["orders"]), 2)              # 3번째 주문은 호출조차 안 된다
        rows = self.order_rows()
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0]["ok"])
        self.assertTrue(rows[1]["transport"])
        self.assertFalse(rows[1]["ok"])
        self.assertEqual(self.lock_data()["state"], "partial")
        self.assertIn("접수 여부를 확인하지 못한 주문", err)
        self.assertIn("--reconcile", err)

    def test_keyboard_interrupt_still_records_accepted_orders(self):
        # 창 닫기·Ctrl+C 로 프로세스가 끊겨도 이미 접수된 주문은 로그·락에 남는다.
        def interrupt(n):
            if n == 2:
                raise KeyboardInterrupt

        fake, made = fake_kis(holdings={}, on_order=interrupt)
        res, _, _ = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
        self.assertIsInstance(res, KeyboardInterrupt)
        self.assertEqual(len(made["orders"]), 2)
        rows = self.order_rows()
        self.assertIsNotNone(rows)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["ok"])
        self.assertEqual(self.lock_data()["state"], "partial")

    def test_all_rejected_leaves_no_lock(self):
        def reject(n):
            raise KISError("주문가능금액이 부족합니다", rt_cd="1", msg_cd="APBK1234")

        fake, _ = fake_kis(holdings={}, on_order=reject)
        code, _, err = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
        self.assertEqual(code, 0)
        self.assertIsNone(self.lock_data())
        rows = self.order_rows()
        self.assertTrue(rows and all(not r["ok"] for r in rows))
        self.assertIn("모든 주문이 거부되어", err)

    def test_partial_acceptance_marks_lock_partial(self):
        def reject_second(n):
            if n == 2:
                raise KISError("호가 오류", rt_cd="1")

        fake, _ = fake_kis(holdings={}, on_order=reject_second)
        code, _, _ = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
        self.assertEqual(code, 0)
        data = self.lock_data()
        self.assertEqual(data["state"], "partial")
        self.assertEqual(data["rejected"], 1)
        self.assertGreaterEqual(data["accepted"], 1)


# ---------------------------------------------------------------- 4) requests → KISError
class _FakeRequests:
    """requests 모듈 대역 — post/get 이 네트워크 예외를 던진다."""

    class exceptions:                                      # noqa: N801 (requests 모양)
        class RequestException(Exception):
            pass

        class ConnectionError(RequestException):            # noqa: A001
            pass

        class Timeout(RequestException):
            pass

    RequestException = exceptions.RequestException

    def post(self, *a, **k):
        raise self.exceptions.ConnectionError("connection reset by peer")

    def get(self, *a, **k):
        raise self.exceptions.Timeout("timed out")


class TestTransportConversion(unittest.TestCase):
    def client(self) -> KISClient:
        c = KISClient(load_config(None, env="paper"))
        c._throttle = lambda: None                          # 유량 대기 없이
        c._headers = lambda tr_id: {}                       # 토큰·앱키 없이
        return c

    def test_post_network_error_becomes_transport_kiserror(self):
        with mock.patch.dict(sys.modules, {"requests": _FakeRequests()}):
            with self.assertRaises(KISError) as cm:
                self.client()._post("/uapi/x", "T", {})
        self.assertTrue(cm.exception.transport)
        self.assertIn("네트워크 오류", str(cm.exception))

    def test_get_network_error_becomes_transport_kiserror(self):
        with mock.patch.dict(sys.modules, {"requests": _FakeRequests()}):
            with self.assertRaises(KISError) as cm:
                self.client()._get("/uapi/x", "T", {})
        self.assertTrue(cm.exception.transport)

    def test_order_call_reraises_transport_instead_of_making_a_rejection(self):
        c = self.client()
        c._post = mock.Mock(side_effect=transport_error())
        with self.assertRaises(KISError) as cm:
            c._order_call("TTTT1002U", {})
        self.assertTrue(cm.exception.transport)

    def test_order_call_still_turns_http_errors_into_rejections(self):
        c = self.client()
        c._post = mock.Mock(side_effect=KISError("HTTP 404 /order", rt_cd="1"))
        res = c._order_call("TTTT1002U", {})
        self.assertEqual(str(res["rt_cd"]), "1")
        self.assertIn("HTTP 404", res["msg1"])

    def test_send_orders_stops_on_transport_error(self):
        calls: list = []

        class Trader:
            def order(self, side, ticker, qty, price, excg):
                calls.append((side, ticker))
                if len(calls) == 2:
                    raise transport_error()
                return {"rt_cd": "0", "output": {"ODNO": "O1"}}

        orders = [Order("sell", "SPYM", 5, 85.28, "AMEX"),
                  Order("buy", "SGOV", 1, 100.97, "NYSE"),
                  Order("buy", "IEF", 1, 90.43, "NASD")]
        sent = runner.send_orders(Trader(), orders, out=lambda *a, **k: None)
        self.assertEqual(len(calls), 2)                      # 3번째는 보내지 않는다
        self.assertTrue(sent[0]["ok"])
        self.assertTrue(sent[1]["transport"])
        self.assertEqual(len(sent), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
