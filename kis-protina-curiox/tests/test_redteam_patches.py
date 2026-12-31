"""레드팀 결함 패치 회귀 테스트 — 치명 1·2, 높음 3·4·5·6·7, 중간 9.

각 테스트 이름 앞의 표시([치명 1] 등)가 보고서의 결함 번호다. 모두 오프라인이며,
전송은 `SpyTransport`(호출 기록)로만 흉내 낸다.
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
from protina_curiox.config import Config, ConfigError, load_config

SAMPLE = Path(__file__).resolve().parents[1] / "sample"
PROTINA = str(SAMPLE / "468530_20261210.json")
CURIOX = str(SAMPLE / "445680_20261210.json")
MARKET = str(SAMPLE / "kosdaq_20261210.json")
TODAY = state_mod.today_kst()
DEFAULT_CONFIG = str(Path(runner.__file__).resolve().parent / "config.json")


# ---------------------------------------------------------------- 공용 대역
class SpyTransport:
    def __init__(self, response=None, error=None):
        self.calls = []
        self.response = (response if response is not None
                         else {"rt_cd": "0", "output": {"ODNO": "0001"}})
        self.error = error

    def __call__(self, base_url, path, tr_id, params, body):
        self.calls.append({"path": path, "tr_id": tr_id, "body": dict(body or {})})
        if self.error is not None:
            raise self.error
        return self.response


class FakeFeed:
    """봉과 현재가를 직접 넣는 피드 — 확정 봉(상태머신)과 장중 시세를 따로 흉내 낸다."""

    def __init__(self, prices, quotes, market=None):
        self._prices = prices
        self._quotes = quotes
        self._market = market or []

    def load(self, cfg=None):
        return self._prices, self._market

    def quote(self, symbol):
        price = self._quotes.get(symbol)
        if price is None:
            raise guards.QuoteFailed(f"{symbol} 시세가 없습니다.")
        return kis.Quote(symbol=symbol, last=int(price), ask1=int(price) + 100,
                         bid1=int(price), volume=1_000)

    def refresh(self):
        pass


def bars_until(end: str, count: int = 30, price: float = 70_000) -> list:
    """`end` 까지 평평한 봉 — 상태머신이 '이미 처리한 구간'만 만든다."""
    last = datetime.date.fromisoformat(end)
    out = []
    for offset in range(count - 1, -1, -1):
        day = last - datetime.timedelta(days=offset)
        out.append(_support.bar(day.isoformat(), open_=price, high=price * 1.01,
                                low=price * 0.99, close=price))
    return out


def live_cfg(state_dir: str) -> Config:
    cfg = Config(env="live", dry_run=False, allow_live=True)
    cfg.entry.require_market_filter = False
    cfg.state_dir = state_dir
    return cfg


def shadow_cfg(state_dir: str) -> Config:
    cfg = Config()
    cfg.entry.require_market_filter = False
    cfg.state_dir = state_dir
    return cfg


def args_for(**over) -> argparse.Namespace:
    base = dict(source="live", mode="ladder", allow_breakout=False, day=None,
                interval=60, iterations=1, once=True, force=False, as_of="2026-12-09",
                prices=[PROTINA, CURIOX], market=MARKET, sessions=200, symbol=None,
                no_market_filter=True, json=False, strict=False, config=None)
    base.update(over)
    return argparse.Namespace(**base)


def client_for(cfg, transport):
    return kis.KisClient(cfg, transport=transport, cano="1", acnt_prdt_cd="01",
                         app_key="k", app_secret="s", access_token="t")


def watch(cfg, client, feed_obj, **over):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = runner.watch_once(cfg, args_for(**over), feed_obj, client=client)
    return code, out.getvalue()


def journal(state_dir) -> list[dict]:
    path = Path(state_dir) / f"orders-{TODAY}.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def locks(state_dir, pattern="*.lock") -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in Path(state_dir).glob(pattern)]


def hold(store, code="468530", *, entry=70_000, qty=5, atr=6_000, last_date="2026-12-08"):
    """보유 포지션 하나를 심는다(손절 58,000원 — 2×6,000/70,000 = 17.1%)."""
    position = risk.new_position(symbol=code, entry_date="2026-12-01", entry_price=entry,
                                 qty=qty, atr14=atr, cfg=Config())
    position.last_date = last_date
    store.save_position(position)
    return position


# ---------------------------------------------------------------- [치명 1]
class PositionCreationTest(unittest.TestCase):
    """매수 전송 뒤 포지션 파일이 남아야 노출·중복·손절 관리가 돈다."""

    def test_watch_entry_leaves_position_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg(tmp)
            transport = SpyTransport()
            feed_obj = feed.SampleFeed([_support.ENTRY_FIXTURE, CURIOX], MARKET, as_of="2026-12-09")
            code, out = watch(cfg, client_for(cfg, transport), feed_obj)
            self.assertEqual(code, guards.EXIT_OK, out)

            store = state_mod.Store(tmp)
            position = store.load_position("468530")
            self.assertIsNotNone(position, "매수 뒤 position-468530.json 이 없으면 치명 1 재발")
            rows = journal(tmp)
            self.assertEqual(position.qty, sum(r["qty"] for r in rows if r["side"] == "buy"))
            self.assertEqual(position.qty, 5)
            # 계획서에 보여 준 평균단가·손절가가 그대로 포지션에 들어간다
            self.assertEqual(position.avg_price, 63_460)
            self.assertEqual(position.stop_price, 49_700)
            self.assertGreater(position.r_unit, 0)
            self.assertEqual(position.tranches[0]["label"], "1차 눌림(MA5)")
            self.assertIn("포지션 저장", out)

            prices, _market = feed_obj.load(cfg)
            per, total = runner.exposure_of(cfg, prices)
            self.assertGreater(total, 0, "포지션이 노출 계산에 잡혀야 합산 상한이 다시 열리지 않는다")
            self.assertAlmostEqual(total, per["468530"], places=1)
            self.assertGreaterEqual(total, 300_000)

    def test_second_cycle_does_not_buy_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg(tmp)
            transport = SpyTransport()
            feed_obj = feed.SampleFeed([_support.ENTRY_FIXTURE, CURIOX], MARKET, as_of="2026-12-09")
            watch(cfg, client_for(cfg, transport), feed_obj)
            sent = len(transport.calls)
            code, out = watch(cfg, client_for(cfg, transport), feed_obj)
            self.assertEqual(code, guards.EXIT_OK, out)
            self.assertEqual(len(transport.calls), sent, "포지션이 있으면 다음 주기에 다시 사지 않는다")
            self.assertIn("보유 5주", out)

    def test_shadow_run_never_writes_position(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = shadow_cfg(tmp)
            feed_obj = feed.SampleFeed([_support.ENTRY_FIXTURE, CURIOX], MARKET, as_of="2026-12-09")
            code, _out = watch(cfg, client_for(cfg, None), feed_obj)
            self.assertEqual(code, guards.EXIT_LIVE_BLOCKED)
            self.assertIsNone(state_mod.Store(tmp).load_position("468530"),
                              "dry_run 에서는 실포지션 파일을 만들지 않는다")

    def test_send_command_leaves_position_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg(tmp)
            transport = SpyTransport()
            argv = ["send", "--source", "live", "--symbol", "468530",
                    "--as-of", "2026-12-09", "--no-market-filter"]
            out = io.StringIO()
            in_session = datetime.datetime(2026, 12, 10, 10, 0, tzinfo=kis.KST)
            with mock.patch.dict(os.environ, {}, clear=True), \
                    mock.patch.object(runner, "build_feed",
                                      lambda cfg, args, client=None:
                                      feed.SampleFeed([_support.ENTRY_FIXTURE, CURIOX], MARKET,
                                                      as_of="2026-12-09")), \
                    mock.patch.object(runner.kis, "now_kst", lambda: in_session), \
                    mock.patch.object(runner, "_live_transport", lambda cfg, creds: transport), \
                    contextlib.redirect_stdout(out):
                code = runner.cmd_send(cfg, runner.build_parser().parse_args(argv))
            self.assertEqual(code, guards.EXIT_OK, out.getvalue())
            self.assertEqual(len(transport.calls), 2)
            position = state_mod.Store(tmp).load_position("468530")
            self.assertIsNotNone(position, "cmd_send 도 전송 뒤 포지션을 남긴다")
            self.assertEqual(position.qty, 5)


# ---------------------------------------------------------------- [치명 2]
class DailyExitLinkageTest(unittest.TestCase):
    """확정 일봉 손절·예약청산은 실매도 주문으로 나가고, 주문 전에는 파일을 지우지 않는다."""

    def _crash_feed(self, quote=45_000):
        bars = bars_until("2026-12-08")
        bars.append(_support.bar("2026-12-09", open_=70_000, high=70_000, low=40_000,
                                 close=45_000))
        return FakeFeed({"468530": bars}, {"468530": quote})

    def test_daily_stop_sends_sell_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg(tmp)
            hold(state_mod.Store(tmp))
            transport = SpyTransport()
            code, out = watch(cfg, client_for(cfg, transport), self._crash_feed())
            self.assertEqual(code, guards.EXIT_OK, out)
            self.assertNotIn("포지션 파일 삭제", out)
            rows = journal(tmp)
            self.assertEqual(len(rows), 1, "일봉 손절도 주문 1건이 나가야 한다")
            self.assertEqual(rows[0]["side"], "sell")
            self.assertEqual(rows[0]["qty"], 5)
            self.assertEqual(rows[0]["label"], "stop")
            self.assertEqual(len(transport.calls), 1)
            self.assertEqual(transport.calls[0]["tr_id"], kis.TR_ORDER_SELL)

            position = state_mod.Store(tmp).load_position("468530")
            self.assertIsNotNone(position, "전송 성공 뒤에도 파일은 '청산 전송됨'으로 남는다")
            self.assertEqual(position.qty, 5)
            self.assertTrue(str(position.pending_exit).startswith("watch_stop"))

    def test_daily_exit_is_sent_only_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg(tmp)
            hold(state_mod.Store(tmp))
            transport = SpyTransport()
            feed_obj = self._crash_feed()
            watch(cfg, client_for(cfg, transport), feed_obj)
            code, out = watch(cfg, client_for(cfg, transport), feed_obj)
            self.assertEqual(code, guards.EXIT_OK, out)
            self.assertEqual(len(transport.calls), 1, "같은 청산을 두 번 보내지 않는다")
            self.assertIn("청산 주문 전송됨", out)

    def test_shadow_daily_stop_keeps_position_without_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = shadow_cfg(tmp)
            hold(state_mod.Store(tmp))
            code, out = watch(cfg, client_for(cfg, None), self._crash_feed())
            self.assertEqual(code, guards.EXIT_LIVE_BLOCKED, out)
            self.assertEqual(journal(tmp), [])
            position = state_mod.Store(tmp).load_position("468530")
            self.assertIsNotNone(position, "주문을 못 보냈으면 파일을 지우지 않는다")
            self.assertEqual(position.qty, 5)
            self.assertIn("청산 신호", out)


# ---------------------------------------------------------------- [높음 3]
class HalfSellLedgerTest(unittest.TestCase):
    """절반익절은 주문이 성공한 뒤에만 장부(수량·half_sold)에 반영한다."""

    def _target_feed(self, quote=96_000):
        bars = bars_until("2026-12-08")
        bars.append(_support.bar("2026-12-09", open_=70_000, high=100_000, low=70_000,
                                 close=98_000))
        return FakeFeed({"468530": bars}, {"468530": quote})

    def test_rejected_half_sell_does_not_shrink_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg(tmp)
            hold(state_mod.Store(tmp), qty=4)
            transport = SpyTransport(response={"rt_cd": "1", "msg_cd": "APBK0400",
                                               "msg1": "잔고 없음"})
            code, out = watch(cfg, client_for(cfg, transport), self._target_feed())
            self.assertEqual(code, guards.EXIT_PLAN_INVALID, out)
            position = state_mod.Store(tmp).load_position("468530")
            self.assertEqual(position.qty, 4, "거부된 주문으로 수량을 깎으면 그 주식을 다시는 못 판다")
            self.assertFalse(position.half_sold)
            self.assertEqual(journal(tmp)[0]["state"], "rejected")

    def test_accepted_half_sell_updates_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg(tmp)
            hold(state_mod.Store(tmp), qty=4)
            transport = SpyTransport()
            code, out = watch(cfg, client_for(cfg, transport), self._target_feed())
            self.assertEqual(code, guards.EXIT_OK, out)
            rows = journal(tmp)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["label"], "take_profit")
            self.assertEqual(rows[0]["qty"], 2)
            position = state_mod.Store(tmp).load_position("468530")
            self.assertEqual(position.qty, 2)
            self.assertTrue(position.half_sold)

    def test_half_sell_qty_matches_sent_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg(tmp)
            hold(state_mod.Store(tmp), qty=7)
            transport = SpyTransport()
            watch(cfg, client_for(cfg, transport), self._target_feed())
            sent_qty = int(transport.calls[0]["body"]["ORD_QTY"])
            position = state_mod.Store(tmp).load_position("468530")
            self.assertEqual(position.qty, 7 - sent_qty)


# ---------------------------------------------------------------- [높음 4]
class LiveCliGuardTest(unittest.TestCase):
    """실전 모드에서 CLI 인자로 안전선을 우회하지 못한다."""

    def _args(self, argv):
        return runner.build_parser().parse_args(argv)

    def test_day_other_than_today_is_rejected(self):
        with self.assertRaises(ConfigError) as ctx:
            runner.enforce_live_cli_guards(load_config(None, env={
                "KIS_ENV": "live", "DRY_RUN": "false", "ALLOW_LIVE": "true"}),
                self._args(["send", "--day", "2026-12-09"]))
        self.assertIn("--day", str(ctx.exception))

    def test_today_is_allowed(self):
        runner.enforce_live_cli_guards(
            load_config(None, env={"KIS_ENV": "live", "DRY_RUN": "false", "ALLOW_LIVE": "true"}),
            self._args(["send", "--day", TODAY]))

    def test_other_config_path_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = self._args(["--config", str(Path(tmp) / "config.json"), "send"])
            with self.assertRaises(ConfigError) as ctx:
                runner.enforce_live_cli_guards(
                    load_config(None, env={"KIS_ENV": "live", "DRY_RUN": "false",
                                           "ALLOW_LIVE": "true"}), args)
            self.assertIn("--config", str(ctx.exception))

    def test_default_config_path_is_allowed(self):
        runner.enforce_live_cli_guards(
            load_config(None, env={"KIS_ENV": "live", "DRY_RUN": "false", "ALLOW_LIVE": "true"}),
            self._args(["--config", DEFAULT_CONFIG, "send"]))

    def test_market_filter_and_breakout_flags_are_rejected(self):
        live = load_config(None, env={"KIS_ENV": "live", "DRY_RUN": "false", "ALLOW_LIVE": "true"})
        for flag in ("--no-market-filter", "--allow-breakout"):
            with self.assertRaises(ConfigError) as ctx:
                runner.enforce_live_cli_guards(live, self._args(["send", flag]))
            self.assertIn(flag, str(ctx.exception))

    def test_shadow_mode_still_allows_every_flag(self):
        runner.enforce_live_cli_guards(
            load_config(None, env={}),
            self._args(["send", "--day", "2026-12-09", "--no-market-filter",
                        "--allow-breakout"]))

    def test_force_is_rejected_in_live_mode(self):
        live = load_config(None, env={"KIS_ENV": "live", "DRY_RUN": "false", "ALLOW_LIVE": "true"})
        with self.assertRaises(ConfigError) as ctx:
            runner.enforce_live_cli_guards(live, self._args(["watch", "--once", "--force"]))
        self.assertIn("--force", str(ctx.exception))
        # DRY_RUN=false 만 충족해도(live_intent) 거부
        partial = load_config(None, env={"DRY_RUN": "false"})
        with self.assertRaises(ConfigError):
            runner.enforce_live_cli_guards(partial, self._args(["watch", "--once", "--force"]))
        # 섀도에서는 --force 그대로 허용
        runner.enforce_live_cli_guards(load_config(None, env={}),
                                       self._args(["watch", "--once", "--force"]))

    def test_main_returns_config_code_in_live_mode(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"KIS_ENV": "live", "DRY_RUN": "false",
                                          "ALLOW_LIVE": "true"}, clear=True):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = runner.main(["send", "--no-market-filter"])
        self.assertEqual(code, guards.EXIT_CONFIG)
        self.assertIn("--no-market-filter", err.getvalue())

    def test_main_rejects_force_watch_in_live_mode(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"KIS_ENV": "live", "DRY_RUN": "false",
                                          "ALLOW_LIVE": "true"}, clear=True):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = runner.main(["watch", "--once", "--force"])
        self.assertEqual(code, guards.EXIT_CONFIG)
        self.assertIn("--force", err.getvalue())


class SendSessionGuardTest(unittest.TestCase):
    """cmd_send 실주문 직전 장 시간(평일 09:05~15:20 KST) 검사."""

    def _run_send(self, moment):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg(tmp)
            transport = SpyTransport()
            argv = ["send", "--source", "live", "--symbol", "468530",
                    "--as-of", "2026-12-09", "--no-market-filter"]
            out = io.StringIO()
            with mock.patch.dict(os.environ, {}, clear=True), \
                    mock.patch.object(runner, "build_feed",
                                      lambda cfg, args, client=None:
                                      feed.SampleFeed([_support.ENTRY_FIXTURE, CURIOX], MARKET,
                                                      as_of="2026-12-09")), \
                    mock.patch.object(runner.kis, "now_kst", lambda: moment), \
                    mock.patch.object(runner, "_live_transport", lambda cfg, creds: transport), \
                    contextlib.redirect_stdout(out):
                code = runner.cmd_send(cfg, runner.build_parser().parse_args(argv))
            rows = Path(tmp).glob("orders-*.jsonl")
            locks = Path(tmp).glob("*.lock")
            return code, out.getvalue(), transport.calls, list(rows), list(locks)

    def test_weekend_send_is_blocked_with_code_17(self):
        code, out, calls, rows, locks = self._run_send(
            datetime.datetime(2026, 12, 12, 10, 0, tzinfo=kis.KST))    # 토요일 장중 시각
        self.assertEqual(code, guards.EXIT_OUTSIDE_SESSION)
        self.assertIn("장 시간", out)
        self.assertEqual(calls, [])
        self.assertEqual(rows, [])
        self.assertEqual(locks, [])

    def test_after_close_send_is_blocked(self):
        code, _out, calls, _rows, _locks = self._run_send(
            datetime.datetime(2026, 12, 10, 15, 21, tzinfo=kis.KST))
        self.assertEqual(code, guards.EXIT_OUTSIDE_SESSION)
        self.assertEqual(calls, [])

    def test_in_session_send_still_passes(self):
        code, _out, calls, rows, _locks = self._run_send(
            datetime.datetime(2026, 12, 10, 10, 0, tzinfo=kis.KST))
        self.assertEqual(code, guards.EXIT_OK)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(rows), 1)


class EntryRangeValidationTest(unittest.TestCase):
    """config.json 진입 조건 값의 범위 검증."""

    def _load(self, entry: dict) -> Config:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"entry": entry}), encoding="utf-8")
            return load_config(path, env={})

    def test_gap_cancel_over_range_is_rejected(self):
        with self.assertRaises(ConfigError):
            self._load({"gap_up_cancel_pct": 600})
        with self.assertRaises(ConfigError):
            self._load({"gap_down_cancel_pct": -1})

    def test_unit_confusion_is_rejected(self):
        with self.assertRaises(ConfigError):
            self._load({"gap_up_cancel_pct": 40})

    def test_rsi_over_100_is_rejected(self):
        with self.assertRaises(ConfigError):
            self._load({"overheat_max_rsi": 150})

    def test_change_range_must_be_ordered(self):
        with self.assertRaises(ConfigError):
            self._load({"max_change_pct": 5, "min_change_pct": 5})

    def test_ma_order_is_checked(self):
        with self.assertRaises(ConfigError):
            self._load({"pullback_ma_fast": 30, "pullback_ma_slow": 20})

    def test_sane_custom_values_pass(self):
        cfg = self._load({"gap_up_cancel_pct": 4.5, "overheat_max_rsi": 75,
                          "overheat_max_5d_pct": 30})
        self.assertEqual(cfg.entry.gap_up_cancel_pct, 4.5)
        self.assertEqual(cfg.entry.overheat_max_rsi, 75)


# ---------------------------------------------------------------- [높음 5]
class EmptyDryRunTest(unittest.TestCase):
    """`DRY_RUN=`(빈 값)은 거짓(실전)이 아니라 설정 오류다."""

    def test_empty_value_is_config_error(self):
        for value in ("", "   "):
            with self.assertRaises(ConfigError) as ctx:
                load_config(None, env={"DRY_RUN": value})
            self.assertIn("DRY_RUN", str(ctx.exception))

    def test_empty_value_never_opens_live(self):
        with self.assertRaises(ConfigError):
            load_config(None, env={"KIS_ENV": "live", "DRY_RUN": "", "ALLOW_LIVE": "true"})

    def test_explicit_false_still_opens_with_three_values(self):
        cfg = load_config(None, env={"KIS_ENV": "live", "DRY_RUN": "false",
                                     "ALLOW_LIVE": "true"})
        self.assertTrue(cfg.is_live())

    def test_empty_value_in_file_is_rejected_too(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"entry": {"require_market_filter": ""}}),
                            encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(path, env={})


# ---------------------------------------------------------------- [높음 6]
class FakeOpener:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, headers, data, timeout):
        self.calls.append({"method": method, "url": url, "data": data})
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class OrderTransportUnknownTest(unittest.TestCase):
    """주문 POST 의 HTTP 비-200·타임아웃은 '미확인' — 락을 유지해 이중 체결을 막는다."""

    def _transport(self, opener):
        return kis.HttpTransport(app_key="k", app_secret="s", access_token="tok",
                                 opener=opener)

    def test_post_non_200_is_unknown(self):
        transport = self._transport(FakeOpener((500, {"msg_cd": "EGW00201",
                                                      "msg1": "유량 초과"})))
        with self.assertRaises(kis.KISError) as ctx:
            transport("https://base", kis.PATH_ORDER, kis.TR_ORDER_BUY, None,
                      {"PDNO": "468530", "ORD_QTY": "1"})
        self.assertTrue(ctx.exception.transport, "HTTP 500 주문은 접수 여부 미확인")

    def test_post_timeout_is_unknown(self):
        transport = self._transport(FakeOpener(TimeoutError("timed out")))
        with self.assertRaises(kis.KISError) as ctx:
            transport("https://base", kis.PATH_ORDER, kis.TR_ORDER_BUY, None,
                      {"PDNO": "468530"})
        self.assertTrue(ctx.exception.transport)

    def test_get_non_200_stays_known(self):
        transport = self._transport(FakeOpener((500, {"msg_cd": "EGW00201"})))
        with self.assertRaises(kis.KISError) as ctx:
            transport("https://base", kis.PATH_PRICE, kis.TR_PRICE, {}, None)
        self.assertFalse(ctx.exception.transport, "조회는 상태를 바꾸지 않는다")

    def _send_with(self, transport, tmp):
        cfg = live_cfg(tmp)
        store = state_mod.Store(tmp)
        plans = runner_plans()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = runner._send_buys(cfg, store, TODAY, client_for(cfg, transport), plans,
                                     317_300, feed.SampleFeed([_support.ENTRY_FIXTURE, CURIOX], MARKET,
                                                              as_of="2026-12-09"))
        return code, out.getvalue(), store

    def test_unknown_transport_keeps_lock_and_position_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            transport = SpyTransport(error=kis.KISError("KIS HTTP 500", transport=True))
            code, _out, _store = self._send_with(transport, tmp)
            self.assertEqual(code, guards.EXIT_TRANSPORT_UNKNOWN)
            self.assertEqual(len(transport.calls), 1, "미확인이면 재전송하지 않고 멈춘다")
            rows = journal(tmp)
            self.assertEqual(rows[0]["state"], "unknown")
            lock_rows = locks(tmp, "*-send-*.lock")
            self.assertEqual(len(lock_rows), 1, "결과 미확인이면 락을 남긴다")
            self.assertEqual(lock_rows[0]["state"], "partial")
            self.assertIsNone(state_mod.Store(tmp).load_position("468530"))

    def test_rejected_order_releases_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            transport = SpyTransport(error=kis.OrderRejected("KIS 주문 거부 APBK0400"))
            code, _out, _store = self._send_with(transport, tmp)
            self.assertEqual(code, guards.EXIT_PLAN_INVALID)
            rows = journal(tmp)
            self.assertEqual(rows[0]["state"], "rejected")
            self.assertEqual(locks(tmp, "*-send-*.lock"), [], "확정 거부면 락을 푼다")
            self.assertIsNone(state_mod.Store(tmp).load_position("468530"))


def runner_plans():
    """밴드 통과 픽스처로 468530 진입 계획 1건을 만든다."""
    cfg = Config()
    cfg.entry.require_market_filter = False
    feed_obj = feed.SampleFeed([_support.ENTRY_FIXTURE, CURIOX], MARKET, as_of="2026-12-09")
    prices, market = feed_obj.load(cfg)
    from protina_curiox import plan as planner, signals
    decision = signals.evaluate_entry(prices["468530"], market, cfg, allow_breakout=False)
    decision.reasons.setdefault("symbol", "468530")
    entry_plan = planner.build_entry_plan(cfg, decision.snapshot, mode="ladder",
                                          symbol="468530", available_krw=400_000,
                                          reference_price=decision.signal_close)
    return [("468530", decision, entry_plan)]


# ---------------------------------------------------------------- [높음 7]
class FileCannotUnlockTest(unittest.TestCase):
    """config.json 의 dry_run=false 는 3중 잠금을 열지 못한다."""

    def _write(self, tmp, data) -> Path:
        path = Path(tmp) / "config.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_file_dry_run_false_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(tmp, {"dry_run": False})
            with self.assertRaises(ConfigError) as ctx:
                load_config(path, env={})
            self.assertIn("환경변수", str(ctx.exception))

    def test_file_dry_run_false_cannot_open_with_env_either(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(tmp, {"dry_run": False, "env": "live", "allow_live": True})
            with self.assertRaises(ConfigError):
                load_config(path, env={"KIS_ENV": "live", "DRY_RUN": "false",
                                       "ALLOW_LIVE": "true"})

    def test_file_dry_run_true_is_fine(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config(self._write(tmp, {"dry_run": True}), env={})
            self.assertTrue(cfg.dry_run)

    def test_file_env_and_allow_live_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config(self._write(tmp, {"env": "live", "allow_live": True}), env={})
            self.assertEqual(cfg.env, "paper")
            self.assertFalse(cfg.allow_live)
            self.assertFalse(cfg.is_live())


# ---------------------------------------------------------------- [중간 9]
class ExitLockIsolationTest(unittest.TestCase):
    """한 종목의 청산 락 점유 실패가 감시 전체를 멈추지 않는다."""

    def test_duplicate_exit_lock_does_not_stop_other_symbols(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg(tmp)
            store = state_mod.Store(tmp)
            hold(store, "468530", last_date="2026-12-10")
            hold(store, "445680", entry=44_000, qty=6, atr=5_000, last_date="2026-12-10")
            store.acquire_lock(TODAY, "exit-468530-stop")       # 이미 전송됨을 흉내 낸다
            transport = SpyTransport()
            feed_obj = FakeFeed({"468530": bars_until("2026-12-10"),
                                 "445680": bars_until("2026-12-10")},
                                {"468530": 40_000, "445680": 20_000})
            code, out = watch(cfg, client_for(cfg, transport), feed_obj)
            self.assertEqual(code, guards.EXIT_DUPLICATE, out)
            self.assertIn("건너뜀", out)
            self.assertEqual(len(transport.calls), 1, "다른 종목 청산은 계속 나가야 한다")
            self.assertEqual(transport.calls[0]["body"]["PDNO"], "445680")
            rows = journal(tmp)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["symbol"], "445680")

    def test_quote_failure_on_one_symbol_does_not_stop_other(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg(tmp)
            store = state_mod.Store(tmp)
            hold(store, "468530", last_date="2026-12-10")
            hold(store, "445680", entry=44_000, qty=6, atr=5_000, last_date="2026-12-10")
            transport = SpyTransport()
            feed_obj = FakeFeed({"468530": bars_until("2026-12-10"),
                                 "445680": bars_until("2026-12-10")},
                                {"445680": 20_000})      # 468530 시세 없음
            code, out = watch(cfg, client_for(cfg, transport), feed_obj)
            self.assertEqual(len(transport.calls), 1, out)
            self.assertEqual(transport.calls[0]["body"]["PDNO"], "445680")
            self.assertIn("시세 조회 실패", out)


if __name__ == "__main__":
    unittest.main()
