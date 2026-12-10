"""일봉 BYMD 페이지네이션 · 매수가능금액(psamount) 정규화 · 전송 전 주문가능 확인 테스트.

덮는 것
  - daily(): KEYB(ctx_area_*)가 비어 와도 BYMD(조회 기준일)를 과거로 밀어 300거래일을 모음
  - daily(): KEYB 연속조회 우선, 낡은 KEYB면 BYMD로 넘어감, 중복 날짜 병합
  - daily(): 최대 호출 상한(무한 루프 방지), 1페이지 실패=예외 / 이후 페이지 실패=모은 만큼
  - parse_buying_power(): 외화/통합 두 기준, 문자열·콤마·빈값·수량×단가 보정
  - runner: --plan 주문가능 줄, 조회 실패 시 한 줄 경고, --send 전 주문가능 초과 차단(exit 11)
    및 기존 가드(ALLOW_LIVE 9 · 원화 상한 10) 뒤에 온다는 순서
  - runner: 당일 중복 전송 차단(exit 12)과 미체결 조회 실패 시 fail-closed 중단(exit 13)
    — 정상 조회·미체결 있음·네트워크/API 예외·--force-resend 는 락만 우회·검사 순서
  - runner: --send 에서 주문가능금액(psamount) 조회 실패 시 fail-closed 중단(exit 14)
    — --plan 은 경고만, 0/빈값·조회 대상 없음은 막지 않음(0/빈값), 검사 순서

실행: python3 -m unittest discover -s tests  (kis-us-dual-mom 폴더에서)
네트워크·실 KIS 호출 없음.
"""
from __future__ import annotations

import contextlib
import datetime as dt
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
from usdm.config import load_config                                 # noqa: E402
from usdm.guard import LiveOrderLimitExceeded                       # noqa: E402
from usdm.kis import (DAILY_MAX_CALLS, KISClient, KISError,          # noqa: E402
                      LiveTradingBlocked, parse_buying_power, parse_usd_amount)

SAMPLE = Path(__file__).resolve().parents[1] / "sample" / "prices_20261204.json"
SAMPLE_SERIES = {k: [tuple(x) for x in v]
                 for k, v in json.loads(SAMPLE.read_text(encoding="utf-8"))["tickers"].items()}

ENV_KEYS = ("ALLOW_LIVE", "DRY_RUN", "KIS_ENV", "MAX_LIVE_ORDER_KRW", "USD_KRW_RATE",
            "KIS_APP_KEY", "KIS_APP_SECRET", "KIS_CANO", "KIS_ACNT_PRDT_CD", "KIS_NAV_USD")


@contextlib.contextmanager
def env(**kw):
    with mock.patch.dict(os.environ, kw, clear=False):
        for k in ENV_KEYS:
            if k not in kw:
                os.environ.pop(k, None)
        yield


# ---------------------------------------------------------------- 일봉 페이지네이션
BASE = dt.date(2026, 12, 4)


def page(end: dt.date, n: int = 100, key: str = "") -> dict:
    """end 부터 하루씩 거슬러 n행짜리 일봉 페이지(실응답 모양)."""
    rows = [{"xymd": (end - dt.timedelta(days=i)).strftime("%Y%m%d"),
             "clos": f"{100 + i * 0.01:.2f}"} for i in range(n)]
    out: dict = {"rt_cd": "0", "output2": rows}
    if key:
        out["ctx_area_fk100"] = key
    return out


class PagingClient(KISClient):
    """_get 만 갈아 끼운 클라이언트 — pages 를 호출 순서대로 돌려준다(모자라면 마지막 반복)."""

    def __init__(self, pages: list):
        super().__init__(load_config(None, env="paper"))
        self.pages = list(pages)
        self.calls: list[dict] = []

    def _get(self, path: str, tr_id: str, params: dict) -> dict:
        self.calls.append(dict(params))
        res = self.pages[min(len(self.calls) - 1, len(self.pages) - 1)]
        if isinstance(res, Exception):
            raise res
        return res


class TestDailyPaging(unittest.TestCase):
    def test_bymd_paging_collects_300_without_keyb(self):
        # 실전 증상: 100행마다 KEYB가 비어 와 100행에서 멈춘다 → BYMD로 계속 모아야 한다.
        client = PagingClient([page(BASE - dt.timedelta(days=100 * k)) for k in range(4)])
        got = client.daily("NAS", "SPY", sessions=300)

        self.assertEqual(len(got), 300)
        self.assertEqual(len({d for d, _ in got}), 300)
        self.assertEqual(got, sorted(got))                       # 오래된 → 최신
        self.assertTrue(all(len(d) == 10 and d[4] == "-" and d[7] == "-" for d, _ in got))
        self.assertEqual(len(client.calls), 3)                    # 300을 채우면 즉시 종료
        self.assertTrue(all("KEYB" not in c for c in client.calls))
        # 두 번째 호출의 BYMD = 첫 페이지의 가장 오래된 날짜 하루 전
        self.assertEqual(client.calls[1]["BYMD"],
                         (BASE - dt.timedelta(days=100)).strftime("%Y%m%d"))

    def test_bymd_supplied_is_used_for_first_call(self):
        client = PagingClient([page(BASE, n=40)])
        client.daily("NAS", "SPY", sessions=300, bymd="20261204")
        self.assertEqual(client.calls[0]["BYMD"], "20261204")
        self.assertEqual(len(client.calls), 1)                    # 40행 = 그 이전 데이터 없음

    def test_keyb_continuation_keeps_bymd_then_advances(self):
        client = PagingClient([page(BASE, key="K1"),
                               page(BASE - dt.timedelta(days=100)),
                               page(BASE - dt.timedelta(days=200))])
        got = client.daily("NAS", "SPY", sessions=300)

        self.assertEqual(client.calls[1]["KEYB"], "K1")
        self.assertEqual(client.calls[1]["BYMD"], client.calls[0]["BYMD"])   # 같은 BYMD + KEYB
        self.assertNotIn("KEYB", client.calls[2])                            # KEYB 없으면 BYMD
        self.assertEqual(client.calls[2]["BYMD"],
                         (BASE - dt.timedelta(days=200)).strftime("%Y%m%d"))
        self.assertEqual(len(got), 300)

    def test_stale_keyb_falls_back_to_bymd(self):
        # 서버가 같은 페이지 + 같은 KEYB를 다시 주는 경우에도 BYMD로 넘어가 계속 모은다.
        same = page(BASE, key="K1")
        client = PagingClient([same, dict(same), page(BASE - dt.timedelta(days=100))])
        got = client.daily("NAS", "SPY", sessions=200)

        self.assertEqual(len(got), 200)
        self.assertEqual(len(client.calls), 3)
        self.assertNotIn("KEYB", client.calls[2])
        self.assertEqual(client.calls[2]["BYMD"],
                         (BASE - dt.timedelta(days=100)).strftime("%Y%m%d"))

    def test_overlapping_pages_are_merged_without_duplicates(self):
        client = PagingClient([page(BASE), page(BASE - dt.timedelta(days=50))])
        got = client.daily("NAS", "SPY", sessions=150)

        self.assertEqual(len(got), 150)
        self.assertEqual(len({d for d, _ in got}), 150)
        merged = dict(got)
        # 겹치는 날짜는 나중 페이지 값이 남는다(dict 병합, 기존 동작)
        self.assertEqual(merged[(BASE - dt.timedelta(days=50)).isoformat()], 100.0)

    def test_call_cap_stops_runaway_paging(self):
        pages = [page(BASE - dt.timedelta(days=100 * k)) for k in range(25)]
        client = PagingClient(pages)
        got = client.daily("NAS", "SPY", sessions=10 ** 6)
        self.assertEqual(len(client.calls), DAILY_MAX_CALLS)      # 기본 상한 20
        self.assertEqual(len(got), DAILY_MAX_CALLS * 100)

    def test_call_cap_parameter(self):
        pages = [page(BASE - dt.timedelta(days=100 * k)) for k in range(25)]
        client = PagingClient(pages)
        got = client.daily("NAS", "SPY", sessions=10 ** 6, max_calls=3)
        self.assertEqual(len(client.calls), 3)
        self.assertEqual(len(got), 300)

    def test_first_page_failure_raises(self):
        client = PagingClient([KISError("HTTP 500 /dailyprice")])
        with self.assertRaises(KISError):
            client.daily("NAS", "SPY", sessions=300)

    def test_later_page_failure_returns_partial(self):
        # 1페이지(최근)는 성공 → 이후 실패는 모은 만큼 반환(짧으면 호출부가 판정).
        client = PagingClient([page(BASE), KISError("HTTP 500 /dailyprice")])
        got = client.daily("NAS", "SPY", sessions=300)
        self.assertEqual(len(got), 100)


# ---------------------------------------------------------------- 매수가능금액 정규화
class TestParseUsdAmount(unittest.TestCase):
    def test_accepts_strings_commas_dollars(self):
        self.assertEqual(parse_usd_amount("2498.76"), 2498.76)
        self.assertEqual(parse_usd_amount("2,498.76"), 2498.76)
        self.assertEqual(parse_usd_amount(" $2,498.76 "), 2498.76)
        self.assertEqual(parse_usd_amount(2498.76), 2498.76)
        self.assertEqual(parse_usd_amount("0"), 0.0)

    def test_unreadable_is_none(self):
        for v in (None, "", "  ", "abc", "$", "--", float("nan"), float("inf"), True):
            self.assertIsNone(parse_usd_amount(v), repr(v))


class TestParseBuyingPower(unittest.TestCase):
    def test_integrated_only_when_foreign_is_zero(self):
        # 실전 조회 그대로: 외화 $0, 통합 $2,498.76
        bp = parse_buying_power({"ovrs_ord_psbl_amt": "0", "max_ord_psbl_qty": "0",
                                 "frcr_ord_psbl_amt1": "2498.76", "ovrs_max_ord_psbl_qty": "29"})
        self.assertIsNone(bp.foreign_usd)
        self.assertEqual(bp.integrated_usd, 2498.76)
        self.assertEqual(bp.applied_usd, 2498.76)
        self.assertEqual(bp.basis, "통합증거금 기준")
        self.assertEqual(bp.source, "frcr_ord_psbl_amt1")

    def test_foreign_only(self):
        bp = parse_buying_power({"ovrs_ord_psbl_amt": "1,234.56"})
        self.assertEqual(bp.applied_usd, 1234.56)
        self.assertEqual(bp.basis, "외화 기준")
        self.assertEqual(bp.source, "ovrs_ord_psbl_amt")
        self.assertIsNone(bp.integrated_usd)

    def test_both_present_uses_priority_order(self):
        # 우선순위: echm_af → frcr_ord_psbl_amt1 → ord_psbl_frcr_amt → ovrs_ord_psbl_amt
        bp = parse_buying_power({"ovrs_ord_psbl_amt": "3000", "frcr_ord_psbl_amt1": "2500"})
        self.assertEqual(bp.applied_usd, 2500)
        self.assertEqual(bp.basis, "통합증거금 기준")
        self.assertEqual(bp.source, "frcr_ord_psbl_amt1")
        self.assertEqual(bp.foreign_usd, 3000)          # 외화 기준도 함께 보여 준다

    def test_echm_af_is_first_priority(self):
        bp = parse_buying_power({"ovrs_ord_psbl_amt": "5000", "frcr_ord_psbl_amt1": "3000",
                                 "echm_af_ord_psbl_amt": "2,498.76"})
        self.assertEqual(bp.applied_usd, 2498.76)
        self.assertEqual(bp.source, "echm_af_ord_psbl_amt")
        self.assertEqual(bp.basis, "통합증거금 기준")
        self.assertEqual(bp.integrated_usd, 2498.76)

    def test_fields_recorded_for_log(self):
        bp = parse_buying_power({"ovrs_ord_psbl_amt": "0", "echm_af_ord_psbl_amt": "1234.5",
                                 "unknown_field": "9"})
        self.assertEqual(bp.fields.get("echm_af_ord_psbl_amt"), "1234.5")
        self.assertEqual(bp.fields.get("ovrs_ord_psbl_amt"), "0")
        self.assertNotIn("unknown_field", bp.fields)

    def test_after_exchange_field_counts_as_integrated(self):
        bp = parse_buying_power({"echm_af_ord_psbl_amt": "777.77"})
        self.assertEqual(bp.integrated_usd, 777.77)
        self.assertEqual(bp.basis, "통합증거금 기준")
        self.assertEqual(bp.source, "echm_af_ord_psbl_amt")

    def test_foreign_amount_alias(self):
        bp = parse_buying_power({"ord_psbl_frcr_amt": "500"})
        self.assertEqual(bp.applied_usd, 500.0)
        self.assertEqual(bp.basis, "외화 기준")

    def test_all_zero_is_unknown_not_zero_money(self):
        bp = parse_buying_power({"ovrs_ord_psbl_amt": "0", "max_ord_psbl_qty": "0",
                                 "frcr_ord_psbl_amt1": "0.0000", "ovrs_max_ord_psbl_qty": "0"})
        self.assertEqual(bp.applied_usd, 0.0)
        self.assertEqual(bp.basis, "")
        self.assertIsNone(bp.foreign_usd)

    def test_garbage_and_negative_ignored(self):
        bp = parse_buying_power({"ovrs_ord_psbl_amt": "abc", "frcr_ord_psbl_amt1": "-10"})
        self.assertEqual(bp.applied_usd, 0.0)
        self.assertEqual(bp.basis, "")

    def test_empty_output(self):
        bp = parse_buying_power({})
        self.assertEqual(bp.applied_usd, 0.0)
        self.assertIsNone(bp.foreign_usd)

    def test_qty_times_price_fallback(self):
        bp = parse_buying_power({"max_ord_psbl_qty": "10"}, price=85.71)
        self.assertAlmostEqual(bp.foreign_usd, 857.10, places=6)
        self.assertIn("max_ord_psbl_qty", bp.source)

    def test_integrated_qty_times_price_fallback(self):
        bp = parse_buying_power({"ovrs_max_ord_psbl_qty": "29"}, price=85.71)
        self.assertAlmostEqual(bp.integrated_usd, 29 * 85.71, places=6)
        self.assertEqual(bp.basis, "통합증거금 기준")

    def test_currency_passthrough(self):
        self.assertEqual(parse_buying_power({"tr_crcy_cd": "USD"}).currency, "USD")

    def test_psamount_returns_output_and_normalizes(self):
        class C(KISClient):
            def __init__(self):
                super().__init__(load_config(None, env="paper"))
                self.params: dict = {}

            def _get(self, path, tr_id, params):
                self.params = dict(params)
                return {"rt_cd": "0", "output": {
                    "tr_crcy_cd": "USD", "ovrs_ord_psbl_amt": "0.0000",
                    "frcr_ord_psbl_amt1": "2,498.76", "ovrs_max_ord_psbl_qty": "29"}}

        c = C()
        bp = parse_buying_power(c.psamount("SPYM", 85.71, "AMEX"), price=85.71)
        self.assertEqual(bp.applied_usd, 2498.76)
        self.assertEqual(c.params["OVRS_EXCG_CD"], "AMEX")
        self.assertEqual(c.params["ITEM_CD"], "SPYM")
        self.assertEqual(c.params["OVRS_ORD_UNPR"], "85.71")


# ---------------------------------------------------------------- runner 표시·전송 전 확인
FOREIGN_ZERO_INTEGRATED = {"tr_crcy_cd": "USD", "ovrs_ord_psbl_amt": "0.0000",
                           "max_ord_psbl_qty": "0", "frcr_ord_psbl_amt1": "2,498.76",
                           "ovrs_max_ord_psbl_qty": "29"}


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


class RunnerHarness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "state"
        self.logdir = Path(self.tmp.name) / "logs"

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


def lock_for(day: str | None = None, **extra) -> dict:
    return {"at": "2026-12-09T23:40:00+09:00", "day": day or runner.now_kst().strftime("%Y%m%d"),
            "pid": 1234, "accepted": 1, "orders": 1, **extra}


def accepted_order(**kw) -> dict:
    order = {"side": "buy", "ticker": "SGOV", "qty": 6, "limit_price": 100.97}
    order.update(kw)
    return {"order": order, "ok": True, "odno": "O1", "msg": "", "resp": {}}


class TestPlanBuyingPowerLine(RunnerHarness):
    def test_plan_prints_buying_power_line(self):
        code, out, _ = self.run_main(["--plan", "--nav", "7500"],
                                     fake_kis(FOREIGN_ZERO_INTEGRATED)[0])
        self.assertEqual(code, 0)
        self.assertIn("주문가능: 외화 n/a / 통합 $2,498.76 → "
                      "적용 $2,498.76 (frcr_ord_psbl_amt1 · 통합증거금 기준)", out)

    def test_plan_log_records_psamount_fields(self):
        # 집 PC에서 실제 응답과 대조할 수 있게 아는 필드 원문을 계획 로그에 남긴다.
        code, _, _ = self.run_main(["--plan", "--nav", "7500"],
                                   fake_kis(FOREIGN_ZERO_INTEGRATED)[0])
        self.assertEqual(code, 0)
        record = json.loads((self.logdir / f"{runner.now_kst():%Y-%m-%d}-plan.jsonl")
                            .read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(record["buying_power"]["source"], "frcr_ord_psbl_amt1")
        self.assertEqual(record["buying_power"]["fields"]["frcr_ord_psbl_amt1"], "2,498.76")

    def test_plan_query_failure_is_one_line_and_exit_0(self):
        code, out, _ = self.run_main(["--plan", "--nav", "7500"],
                                     fake_kis(error=KISError("HTTP 500 /inquire-psamount"))[0])
        self.assertEqual(code, 0)                                  # 계획은 --nav 기준으로 계속
        self.assertIn("주문가능 조회 실패", out)
        self.assertIn("HTTP 500", out)

    def test_plan_prints_warning_but_exit_0(self):
        code, out, _ = self.run_main(["--plan", "--nav", "7500"],
                                     fake_kis({"frcr_ord_psbl_amt1": "100"})[0])
        self.assertEqual(code, 0)
        self.assertIn("주문이 거부될 수 있습니다", out)


class TestSendBuyingPowerGuard(RunnerHarness):
    def test_send_blocked_when_need_exceeds_orderable(self):
        fake, made = fake_kis({"frcr_ord_psbl_amt1": "100"})
        with mock.patch.object(runner, "send_orders") as send:
            code, _, err = self.run_main(["--send", "--nav", "7500"], fake,
                                         DRY_RUN="false")
        self.assertEqual(code, runner.EXIT_INSUFFICIENT)
        self.assertEqual(code, 11)
        send.assert_not_called()                                   # 한 건도 안 나간다
        self.assertIn("주문을 보내지 않았습니다", err)
        self.assertIn("frcr_ord_psbl_amt1", err)

    def test_send_proceeds_when_orderable_is_enough(self):
        fake, _ = fake_kis({"frcr_ord_psbl_amt1": "1000000"})
        with mock.patch.object(runner, "send_orders", return_value=[]) as send:
            code, _, _ = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
        self.assertEqual(code, 0)
        send.assert_called_once()

    def test_send_proceeds_when_all_fields_zero(self):
        # 외화·통합 모두 0/빈값 = '확인 불가' → 막지 않는다(쿼리 실패와 같은 취급).
        fake, _ = fake_kis({"ovrs_ord_psbl_amt": "0", "frcr_ord_psbl_amt1": "0"})
        with mock.patch.object(runner, "send_orders", return_value=[]) as send:
            code, _, _ = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
        self.assertEqual(code, 0)
        send.assert_called_once()

    def test_send_blocked_when_query_fails(self):
        # fail-closed(14): 주문가능금액을 확인하지 못했으면 보내지 않는다.
        fake, _ = fake_kis(error=KISError("HTTP 500 /inquire-psamount"))
        with mock.patch.object(runner, "send_orders") as send:
            code, _, err = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
        self.assertEqual(code, runner.EXIT_BUYING_POWER_CHECK_FAILED)
        self.assertEqual(code, 14)
        send.assert_not_called()                                   # 한 건도 안 나간다
        self.assertIn("주문가능금액 조회 실패", err)
        self.assertIn("HTTP 500", err)
        self.assertIn("주문을 한 건도 보내지 않았습니다", err)
        self.assertIn("14", err)

    def test_live_lock_still_comes_first(self):
        # ALLOW_LIVE 없음(exit 9)은 주문가능 부족(exit 11)보다 먼저다.
        fake, _ = fake_kis({"frcr_ord_psbl_amt1": "1"})
        with mock.patch.object(runner, "send_orders") as send:
            err, _, _ = self.run_main(["--env", "live", "--send", "--nav", "7500"], fake,
                                      DRY_RUN="false")
        self.assertIsInstance(err, LiveTradingBlocked)
        send.assert_not_called()

    def test_live_krw_cap_still_comes_before_orderable_check(self):
        # 원화 상한(exit 10)도 주문가능 부족(exit 11)보다 먼저다.
        fake, _ = fake_kis({"frcr_ord_psbl_amt1": "1"}, holdings={})
        with mock.patch.object(runner, "send_orders") as send:
            err, _, _ = self.run_main(["--env", "live", "--send", "--nav", "800"], fake,
                                      ALLOW_LIVE="true", DRY_RUN="false")
        self.assertIsInstance(err, LiveOrderLimitExceeded)
        send.assert_not_called()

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


class TestDuplicateSendGuard(RunnerHarness):
    """당일 중복 전송 방지 — 락 파일(exit 12)과 미체결 주문 확인(12), 조회 실패는 fail-closed(13)."""

    def day(self) -> str:
        return runner.now_kst().strftime("%Y%m%d")

    def existing_lock(self) -> Path:
        return runner.write_send_lock(self.state, self.day(), sent=[accepted_order()], order_count=1)

    def test_lock_blocks_resend(self):
        lock = self.existing_lock()
        self.assertTrue(lock.exists())
        with mock.patch.object(runner, "send_orders") as send:
            code, _, err = self.run_main(["--send", "--nav", "7500"],
                                         fake_kis({"frcr_ord_psbl_amt1": "1000000"})[0],
                                         DRY_RUN="false")
        self.assertEqual(code, runner.EXIT_DUPLICATE_SEND)
        self.assertEqual(code, 12)
        send.assert_not_called()
        self.assertIn("이미 전송한 기록", err)
        self.assertIn("--force-resend", err)

    def test_force_resend_bypasses_lock(self):
        self.existing_lock()
        with mock.patch.object(runner, "send_orders", return_value=[accepted_order()]) as send:
            code, _, err = self.run_main(["--send", "--nav", "7500", "--force-resend"],
                                         fake_kis({"frcr_ord_psbl_amt1": "1000000"})[0],
                                         DRY_RUN="false")
        self.assertEqual(code, 0)
        send.assert_called_once()
        self.assertIn("--force-resend", err)

    def test_lock_written_after_accepted_order(self):
        with mock.patch.object(runner, "send_orders", return_value=[accepted_order()]):
            code, out, _ = self.run_main(["--send", "--nav", "7500"],
                                         fake_kis({"frcr_ord_psbl_amt1": "1000000"})[0],
                                         DRY_RUN="false")
        self.assertEqual(code, 0)
        lock = runner.send_lock_path(self.state, self.day())
        self.assertTrue(lock.exists())
        data = json.loads(lock.read_text(encoding="utf-8"))
        self.assertEqual(data["accepted"], 1)
        self.assertEqual(data["day"], self.day())
        self.assertEqual(data["accepted_orders"][0]["ticker"], "SGOV")
        self.assertIn("pid", data)
        self.assertIn("당일 전송 락", out)

    def test_no_lock_for_plan(self):
        code, _, _ = self.run_main(["--plan", "--nav", "7500"],
                                   fake_kis(FOREIGN_ZERO_INTEGRATED)[0])
        self.assertEqual(code, 0)
        self.assertFalse(runner.send_lock_path(self.state, self.day()).exists())

    def test_plan_ignores_existing_lock(self):
        self.existing_lock()
        code, _, _ = self.run_main(["--plan", "--nav", "7500"],
                                   fake_kis(FOREIGN_ZERO_INTEGRATED)[0])
        self.assertEqual(code, 0)

    def test_no_lock_when_all_orders_rejected(self):
        rejected = [{"order": {"side": "buy", "ticker": "SGOV", "qty": 6,
                                "limit_price": 100.97},
                     "ok": False, "odno": "", "msg": "주문가능금액이 부족합니다", "resp": {}}]
        with mock.patch.object(runner, "send_orders", return_value=rejected):
            code, _, err = self.run_main(["--send", "--nav", "7500"],
                                         fake_kis({"frcr_ord_psbl_amt1": "1000000"})[0],
                                         DRY_RUN="false")
        self.assertEqual(code, 0)
        self.assertFalse(runner.send_lock_path(self.state, self.day()).exists())
        self.assertIn("락을 남기지 않았습니다", err)

    def test_unfilled_order_blocks_send(self):
        rows = [{"odno": "O7", "pdno": "SPYM", "nccs_qty": "6", "ft_ord_qty": "6",
                 "prcs_stat_name": "접수", "sll_buy_dvsn_cd_name": "매수"}]
        with mock.patch.object(runner, "send_orders") as send:
            code, _, err = self.run_main(["--send", "--nav", "7500"],
                                         fake_kis({"frcr_ord_psbl_amt1": "1000000"},
                                                  ccnl_rows=rows)[0],
                                         DRY_RUN="false")
        self.assertEqual(code, runner.EXIT_DUPLICATE_SEND)
        send.assert_not_called()
        self.assertIn("미체결", err)
        self.assertIn("SPYM", err)
        self.assertIn("O7", err)

    def test_filled_only_rows_do_not_block(self):
        rows = [{"odno": "O8", "pdno": "SPYM", "nccs_qty": "0", "ft_ord_qty": "6",
                 "prcs_stat_name": "체결", "sll_buy_dvsn_cd_name": "매수"}]
        with mock.patch.object(runner, "send_orders", return_value=[accepted_order()]) as send:
            code, _, _ = self.run_main(["--send", "--nav", "7500"],
                                       fake_kis({"frcr_ord_psbl_amt1": "1000000"},
                                                ccnl_rows=rows)[0],
                                       DRY_RUN="false")
        self.assertEqual(code, 0)
        send.assert_called_once()

    def test_unfilled_query_failure_blocks_send(self):
        # fail-closed: 미체결을 확인하지 못하면 보내지 않는다(경고 후 진행 금지).
        with mock.patch.object(runner, "send_orders") as send:
            code, _, err = self.run_main(["--send", "--nav", "7500"],
                                         fake_kis({"frcr_ord_psbl_amt1": "1000000"},
                                                  ccnl_error=KISError("HTTP 500 /inquire-ccnl"))[0],
                                         DRY_RUN="false")
        self.assertEqual(code, runner.EXIT_OPEN_ORDER_CHECK_FAILED)
        self.assertEqual(code, 13)
        send.assert_not_called()                                   # 한 건도 안 나간다
        self.assertIn("미체결 주문 조회 실패", err)
        self.assertIn("HTTP 500", err)
        self.assertIn("주문을 한 건도 보내지 않았습니다", err)
        self.assertIn("--reconcile", err)
        self.assertIn("--skip-open-order-check", err)
        self.assertIn("13", err)
        self.assertNotIn("그대로 진행", err)                       # 예전 fail-open 문구가 남지 않는다

    def test_unfilled_query_network_error_also_blocks(self):
        # API 오류뿐 아니라 순수 네트워크/타임아웃 오류도 같은 fail-closed 다.
        for exc in (ConnectionError("connection reset by peer"), TimeoutError("timed out"),
                    OSError("getaddrinfo failed"), ValueError("응답 형식 오류")):
            with self.subTest(exc=type(exc).__name__), \
                    mock.patch.object(runner, "send_orders") as send:
                code, _, err = self.run_main(["--send", "--nav", "7500"],
                                             fake_kis({"frcr_ord_psbl_amt1": "1000000"},
                                                      ccnl_error=exc)[0],
                                             DRY_RUN="false")
                self.assertEqual(code, runner.EXIT_OPEN_ORDER_CHECK_FAILED)
                send.assert_not_called()
                self.assertIn("미체결 주문 조회 실패", err)

    def test_unfilled_query_failure_leaves_no_lock(self):
        with mock.patch.object(runner, "send_orders") as send:
            code, _, _ = self.run_main(["--send", "--nav", "7500"],
                                       fake_kis({"frcr_ord_psbl_amt1": "1000000"},
                                                ccnl_error=KISError("HTTP 503"))[0],
                                       DRY_RUN="false")
        self.assertEqual(code, 13)
        send.assert_not_called()
        self.assertFalse(runner.send_lock_path(self.state, self.day()).exists())

    def test_unfilled_query_success_and_empty_proceeds(self):
        fake, made = fake_kis({"frcr_ord_psbl_amt1": "1000000"}, ccnl_rows=[])
        with mock.patch.object(runner, "send_orders", return_value=[accepted_order()]) as send:
            code, _, _ = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
        self.assertEqual(code, 0)
        send.assert_called_once()
        self.assertEqual(made["client"].ccnl_calls, [self.day()])   # 오늘 날짜로 한 번 조회

    def test_force_resend_still_checks_unfilled_and_blocks_on_failure(self):
        # --force-resend 는 당일 락만 우회한다 — 미체결 조회는 그대로 하고, 조회 실패는 13 으로 막는다.
        fake, made = fake_kis({"frcr_ord_psbl_amt1": "1000000"},
                              ccnl_error=KISError("HTTP 500 /inquire-ccnl"))
        with mock.patch.object(runner, "send_orders") as send:
            code, _, err = self.run_main(["--send", "--nav", "7500", "--force-resend"],
                                         fake, DRY_RUN="false")
        self.assertEqual(code, runner.EXIT_OPEN_ORDER_CHECK_FAILED)
        self.assertEqual(code, 13)
        send.assert_not_called()
        self.assertEqual(made["client"].ccnl_calls, [self.day()])  # 조회를 건너뛰지 않는다
        self.assertIn("미체결 주문 조회 실패", err)

    def test_force_resend_still_blocks_on_unfilled_rows(self):
        rows = [{"odno": "O7", "pdno": "SPYM", "nccs_qty": "6", "ft_ord_qty": "6",
                 "prcs_stat_name": "접수", "sll_buy_dvsn_cd_name": "매수"}]
        fake, made = fake_kis({"frcr_ord_psbl_amt1": "1000000"}, ccnl_rows=rows)
        with mock.patch.object(runner, "send_orders") as send:
            code, _, err = self.run_main(["--send", "--nav", "7500", "--force-resend"],
                                         fake, DRY_RUN="false")
        self.assertEqual(code, runner.EXIT_DUPLICATE_SEND)
        self.assertEqual(code, 12)
        send.assert_not_called()
        self.assertEqual(made["client"].ccnl_calls, [self.day()])
        self.assertIn("--skip-open-order-check", err)

    def test_force_resend_without_pending_still_sends(self):
        # 락은 우회하고, 미체결 0건 확인까지 마쳤으면 보낸다(재전송의 원래 쓰임새).
        fake, made = fake_kis({"frcr_ord_psbl_amt1": "1000000"}, ccnl_rows=[])
        with mock.patch.object(runner, "send_orders", return_value=[accepted_order()]) as send:
            code, _, err = self.run_main(["--send", "--nav", "7500", "--force-resend"],
                                         fake, DRY_RUN="false")
        self.assertEqual(code, 0)
        send.assert_called_once()
        self.assertEqual(made["client"].ccnl_calls, [self.day()])

    def test_plan_does_not_query_unfilled(self):
        # --plan 은 주문을 보내지 않으므로 미체결 조회도 하지 않는다(조회 실패가 계획을 막지 않음).
        fake, made = fake_kis(FOREIGN_ZERO_INTEGRATED, ccnl_error=KISError("HTTP 500 /inquire-ccnl"))
        code, _, err = self.run_main(["--plan", "--nav", "7500"], fake)
        self.assertEqual(code, 0)
        self.assertEqual(made["client"].ccnl_calls, [])
        self.assertNotIn("미체결 주문 조회 실패", err)

    def test_lock_check_comes_before_unfilled_query(self):
        # 락(12)이 있으면 미체결 조회를 하지도 않고 끝난다 — 조회 실패(13)가 락 차단을 가리지 않는다.
        self.existing_lock()
        fake, made = fake_kis({"frcr_ord_psbl_amt1": "1000000"},
                              ccnl_error=KISError("HTTP 500 /inquire-ccnl"))
        with mock.patch.object(runner, "send_orders") as send:
            code, _, _ = self.run_main(["--send", "--nav", "7500"], fake, DRY_RUN="false")
        self.assertEqual(code, runner.EXIT_DUPLICATE_SEND)
        send.assert_not_called()
        self.assertEqual(made["client"].ccnl_calls, [])

    def test_unfilled_query_failure_comes_before_orderable_check(self):
        # 조회 실패(13)는 주문가능 부족(11)보다 먼저다 — 순서: 중복(12·13) → 주문가능(11).
        with mock.patch.object(runner, "send_orders") as send:
            code, _, _ = self.run_main(["--send", "--nav", "7500"],
                                       fake_kis({"frcr_ord_psbl_amt1": "1"},
                                                ccnl_error=KISError("HTTP 500 /inquire-ccnl"))[0],
                                       DRY_RUN="false")
        self.assertEqual(code, runner.EXIT_OPEN_ORDER_CHECK_FAILED)
        send.assert_not_called()

    def test_fail_closed_is_paper_too(self):
        # 모의(paper)도 같은 검사를 본다(가상 자금으로도 중복 주문은 막는다).
        with mock.patch.object(runner, "send_orders") as send:
            code, _, _ = self.run_main(["--send", "--nav", "7500"],
                                       fake_kis({"frcr_ord_psbl_amt1": "1000000"},
                                                ccnl_error=KISError("HTTP 500"))[0],
                                       KIS_ENV="paper", DRY_RUN="false")
        self.assertEqual(code, 13)
        send.assert_not_called()

    def test_duplicate_check_comes_before_orderable_check(self):
        # 락이 있으면 주문가능 부족(11)보다 중복 차단(12)이 먼저다.
        self.existing_lock()
        with mock.patch.object(runner, "send_orders") as send:
            code, _, _ = self.run_main(["--send", "--nav", "7500"],
                                       fake_kis({"frcr_ord_psbl_amt1": "1"})[0],
                                       DRY_RUN="false")
        self.assertEqual(code, 12)
        send.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
