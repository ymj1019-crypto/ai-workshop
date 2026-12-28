"""장중 감시 루프 테스트 — 진입·청산·중복 방지·잠금, 전부 오프라인.

`watch` 는 실주문 경로를 그대로 쓰므로, 여기서 확인하는 것은
  1) 잠금이 닫혀 있으면 주문이 0건인가
  2) 잠금이 열렸을 때 계획/청산이 **한 번만** 나가는가
  3) 갭·슬리피지·유동성 가드가 실주문 앞에서 작동하는가
다.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _support

import runner
from protina_curiox import feed, guards, kis, risk, state as state_mod
from protina_curiox.config import Config

SAMPLE = Path(__file__).resolve().parents[1] / "sample"
PROTINA = str(SAMPLE / "468530_20261210.json")
CURIOX = str(SAMPLE / "445680_20261210.json")
MARKET = str(SAMPLE / "kosdaq_20261210.json")


class SpyTransport:
    def __init__(self, response=None):
        self.calls = []
        self.response = response or {"rt_cd": "0", "output": {"ODNO": "0001"}}

    def __call__(self, base_url, path, tr_id, params, body):
        self.calls.append({"path": path, "tr_id": tr_id, "body": dict(body or {}),
                           "params": params})
        return self.response


class QuoteFeed(feed.SampleFeed):
    """샘플 봉 + 지정한 현재가(장중 시세 흉내)."""

    def __init__(self, quote: int, **kwargs):
        super().__init__(**kwargs)
        self._quote = quote

    def quote(self, symbol):
        base = super().quote(symbol)
        return kis.Quote(symbol=symbol, last=self._quote, ask1=self._quote + 100,
                         bid1=self._quote, volume=base.volume)


def live_cfg(**over) -> Config:
    cfg = Config(env="live", dry_run=False, allow_live=True)
    cfg.entry.require_market_filter = False
    for key, value in over.items():
        setattr(cfg, key, value)
    return cfg


def shadow_cfg() -> Config:
    cfg = Config()
    cfg.entry.require_market_filter = False
    return cfg


def args_for(**over) -> argparse.Namespace:
    base = dict(source="live", mode="ladder", allow_breakout=False, day=None,
                interval=60, iterations=1, once=True, force=False, as_of="2026-12-09",
                prices=[PROTINA, CURIOX], market=MARKET, sessions=200, symbol=None,
                no_market_filter=True, json=False, strict=False, config=None)
    base.update(over)
    return argparse.Namespace(**base)


def watch(cfg, client, feed_obj, **over):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = runner.watch_once(cfg, args_for(**over), feed_obj, client=client)
    return code, out.getvalue()


def client_for(cfg, transport):
    return kis.KisClient(cfg, transport=transport, cano="1", acnt_prdt_cd="01",
                         app_key="k", app_secret="s", access_token="t")


def journal(tmp) -> list[dict]:
    path = Path(tmp) / f"orders-{state_mod.today_kst()}.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


class ShadowWatchTest(unittest.TestCase):
    def test_locked_gate_sends_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = shadow_cfg()
            cfg.state_dir = tmp
            transport = SpyTransport()
            code, out = watch(cfg, client_for(cfg, None), feed.SampleFeed(
                [_support.ENTRY_FIXTURE, CURIOX], MARKET))
            self.assertEqual(code, guards.EXIT_LIVE_BLOCKED)
            self.assertIn("주문 0건", out)
            self.assertEqual(journal(tmp), [])
            self.assertEqual(transport.calls, [])


class LiveWatchTest(unittest.TestCase):
    def test_entry_plan_is_sent_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg()
            cfg.state_dir = tmp
            transport = SpyTransport()
            client = client_for(cfg, transport)
            feed_obj = feed.SampleFeed([_support.ENTRY_FIXTURE, CURIOX], MARKET)
            code, out = watch(cfg, client, feed_obj)
            self.assertEqual(code, guards.EXIT_OK, out)
            rows = journal(tmp)
            self.assertEqual(len(rows), 2, "프로티나 2차 분할 매수")
            self.assertTrue(all(r["state"] == "sent" and r["side"] == "buy" for r in rows))
            self.assertTrue(all(r["dry_run"] is False for r in rows))
            self.assertEqual(len(transport.calls), 2)
            self.assertEqual(transport.calls[0]["tr_id"], kis.TR_ORDER_BUY)
            self.assertEqual(transport.calls[0]["body"]["ORD_DVSN"], "00")
            self.assertLessEqual(sum(r["amount_krw"] for r in rows), 400_000)
            locks = list(Path(tmp).glob("*-send-*.lock"))
            self.assertEqual(len(locks), 1, "당일 락은 'sent' 상태로 남아 중복 전송을 막는다")
            self.assertEqual(json.loads(locks[0].read_text(encoding="utf-8"))["state"], "sent")

            # 같은 날 두 번째 주기 — 포지션이 남아 있으니 다시 사지 않는다[치명 1]
            code2, out2 = watch(cfg, client, feed_obj)
            self.assertEqual(code2, guards.EXIT_OK)
            self.assertEqual(len(journal(tmp)), 2)
            self.assertEqual(len(transport.calls), 2)
            self.assertIn("유지", out2)
            position = state_mod.Store(tmp).load_position("468530")
            self.assertIsNotNone(position, "매수 뒤 포지션 파일이 남아야 손절·노출 계산이 돈다")
            self.assertEqual(position.qty, 5)

    def test_quote_gap_cancels_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg()
            cfg.state_dir = tmp
            transport = SpyTransport()
            feed_obj = QuoteFeed(90_000, prices=[_support.ENTRY_FIXTURE, CURIOX], market=MARKET)
            with self.assertRaises(guards.PlanInvalid):
                watch(cfg, client_for(cfg, transport), feed_obj)
            self.assertEqual(journal(tmp), [])
            self.assertEqual(transport.calls, [])

    def test_stop_breach_sends_single_sell(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg()
            cfg.state_dir = tmp
            store = state_mod.Store(tmp)
            position = risk.new_position(symbol="468530", entry_date="2026-12-01",
                                         entry_price=90_000, qty=3, atr14=5_000, cfg=cfg)
            position.last_date = "2026-12-10"
            store.save_position(position)
            transport = SpyTransport()
            feed_obj = QuoteFeed(60_000, prices=[PROTINA, CURIOX], market=MARKET,
                                 as_of="2026-12-09")
            code, out = watch(cfg, client_for(cfg, transport), feed_obj)
            self.assertEqual(code, guards.EXIT_OK, out)
            rows = journal(tmp)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["side"], "sell")
            self.assertEqual(rows[0]["qty"], 3)
            self.assertEqual(transport.calls[0]["tr_id"], kis.TR_ORDER_SELL)
            self.assertTrue(store.load_position("468530").pending_exit.startswith("watch_stop"))
            # 다음 주기에는 같은 청산을 다시 보내지 않는다
            watch(cfg, client_for(cfg, transport), feed_obj)
            self.assertEqual(len(journal(tmp)), 1)
            self.assertEqual(len(transport.calls), 1)

    def test_hold_when_price_above_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg()
            cfg.state_dir = tmp
            store = state_mod.Store(tmp)
            position = risk.new_position(symbol="468530", entry_date="2026-12-01",
                                         entry_price=90_000, qty=3, atr14=5_000, cfg=cfg)
            position.last_date = "2026-12-10"
            store.save_position(position)
            transport = SpyTransport()
            feed_obj = QuoteFeed(85_000, prices=[PROTINA, CURIOX], market=MARKET,
                                 as_of="2026-12-09")
            code, out = watch(cfg, client_for(cfg, transport), feed_obj)
            self.assertEqual(code, guards.EXIT_OK, out)
            self.assertEqual(journal(tmp), [])
            self.assertIn("유지", out)


class SendBuysTest(unittest.TestCase):
    def test_two_symbol_plans_are_not_double_counted_against_total_cap(self):
        """A 31.7만 + B 31.7만 = 63.4만 — 두 번째 종목 주문이 합산 상한에 잘못 막히면 안 된다."""
        from types import SimpleNamespace

        def plan(code):
            return SimpleNamespace(
                symbol=code, signal_date="2026-12-09", total_qty=5, total_amount=317_000,
                avg_price=63_400, stop_price=49_000, stop_pct=22.0,
                tranches=[
                    SimpleNamespace(label="1차", qty=3, limit_price=64_100, amount=192_300),
                    SimpleNamespace(label="2차", qty=2, limit_price=62_350, amount=124_700),
                ])

        decision = SimpleNamespace(signal_close=69_300,
                                   snapshot=SimpleNamespace(avg_turnover_20=1.6e10, atr14=7_000))
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg()
            cfg.state_dir = tmp
            store = state_mod.Store(tmp)
            transport = SpyTransport()
            feed_obj = QuoteFeed(69_300, prices=[PROTINA, CURIOX], market=MARKET,
                                 as_of="2026-12-09")
            plans = [("468530", decision, plan("468530")),
                     ("445680", decision, plan("445680"))]
            with contextlib.redirect_stdout(io.StringIO()):
                code = runner._send_buys(cfg, store, state_mod.today_kst(),
                                         client_for(cfg, transport), plans,
                                         634_000, feed_obj)
            self.assertEqual(code, guards.EXIT_OK)
            self.assertEqual(len(transport.calls), 4, "두 종목 × 2차 분할 = 4건")
            self.assertEqual(len(journal(tmp)), 4)
            self.assertEqual(sum(r["amount_krw"] for r in journal(tmp)), 634_000)

    def test_second_symbol_blocked_when_total_cap_really_exceeded(self):
        from types import SimpleNamespace

        plan = SimpleNamespace(
            symbol="445680", signal_date="2026-12-09", total_qty=5, total_amount=317_000,
            tranches=[SimpleNamespace(label="1차", qty=5, limit_price=63_400, amount=317_000)])
        decision = SimpleNamespace(signal_close=69_300,
                                   snapshot=SimpleNamespace(avg_turnover_20=1.6e10))
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg()
            cfg.state_dir = tmp
            store = state_mod.Store(tmp)
            transport = SpyTransport()
            feed_obj = QuoteFeed(69_300, prices=[PROTINA, CURIOX], market=MARKET,
                                 as_of="2026-12-09")
            with self.assertRaises(guards.CapExceeded):
                with contextlib.redirect_stdout(io.StringIO()):
                    runner._send_buys(cfg, store, state_mod.today_kst(),
                                      client_for(cfg, transport), [("445680", decision, plan)],
                                      917_000, feed_obj)  # 보유 60만 + 이 계획 31.7만 = 91.7만 > 80만
            self.assertEqual(transport.calls, [])


class SessionTest(unittest.TestCase):
    def _at(self, hour, minute, day=11):
        return datetime.datetime(2026, 12, day, hour, minute, tzinfo=kis.KST)

    def test_session_window(self):
        self.assertFalse(runner.in_session(self._at(9, 0)))
        self.assertTrue(runner.in_session(self._at(9, 5)))
        self.assertTrue(runner.in_session(self._at(15, 20)))
        self.assertFalse(runner.in_session(self._at(15, 21)))
        self.assertFalse(runner.in_session(datetime.datetime(2026, 12, 12, 10, 0,
                                                             tzinfo=kis.KST)),
                         "주말은 장 시간이 아니다")


class WatchCliTest(unittest.TestCase):
    def run_cli(self, argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env or {}, clear=True):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = runner.main(argv)
        return code, out.getvalue(), err.getvalue()

    def _config(self, tmp):
        path = Path(tmp) / "config.json"
        path.write_text(json.dumps({"state_dir": tmp}), encoding="utf-8")
        return str(path)

    def test_watch_once_shadow_never_sends(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, _err = self.run_cli(
                ["--config", self._config(tmp), "watch", "--once", "--force",
                 "--prices", _support.ENTRY_FIXTURE, "--no-market-filter"], env={})
            self.assertEqual(code, guards.EXIT_LIVE_BLOCKED)
            self.assertIn("섀도/계획 전용", out)
            self.assertEqual(journal(tmp), [])

    def test_watch_with_live_gate_but_sample_data_never_sends(self):
        with tempfile.TemporaryDirectory() as tmp:
            # CLI 가드(높음 4) 때문에 실전 모드에서는 --config 로 임시 폴더를 못 준다.
            # 여기서는 감시 본체가 샘플 데이터로 주문하지 않는다는 것만 확인한다.
            cfg = live_cfg()
            cfg.state_dir = tmp
            out = io.StringIO()
            with mock.patch.dict(os.environ, {}, clear=True), \
                    contextlib.redirect_stdout(out):
                code = runner.cmd_watch(cfg, args_for(once=True, force=True, source="sample",
                                                 prices=[_support.ENTRY_FIXTURE]))
            self.assertEqual(code, guards.EXIT_LIVE_BLOCKED)
            self.assertIn("실시간", out.getvalue())
            self.assertEqual(journal(tmp), [], "샘플 데이터로는 실주문하지 않는다")


if __name__ == "__main__":
    unittest.main()
