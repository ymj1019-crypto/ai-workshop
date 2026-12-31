"""CLI 테스트 — 2종목 명령, 종료코드, '기본 실행은 KIS 를 부르지 않는다'."""
from __future__ import annotations

import contextlib
import datetime
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import _support

import runner
from protina_curiox import guards

SAMPLE = Path(__file__).resolve().parents[1] / "sample"
CURIOX = str(SAMPLE / "445680_20261210.json")
MARKET = str(SAMPLE / "kosdaq_20261210.json")


def run(argv, env=None):
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.dict(os.environ, env or {}, clear=True):
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = runner.main(argv)
    return code, out.getvalue(), err.getvalue()


def live_cfg(state_dir):
    """실전 설정 — 환경변수 경로로만 잠금을 연다(테스트는 main 의 CLI 가드를 거치지 않는 본체를 직접 부른다)."""
    from protina_curiox.config import load_config
    cfg = load_config(None, env={"KIS_ENV": "live", "DRY_RUN": "false", "ALLOW_LIVE": "true"})
    cfg.state_dir = state_dir
    return cfg


def run_cmd(cfg, argv):
    """`main` 대신 명령 본체를 직접 실행(인자 가드 없이 동작만 확인)."""
    args = runner.build_parser().parse_args(argv)
    if getattr(args, "prices", None) is None:
        args.prices = list(runner.DEFAULT_PRICES)
    if getattr(args, "no_market_filter", False):
        cfg.entry.require_market_filter = False
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = args.func(cfg, args)
        except runner.SetupError as exc:
            print(f"[오류] {exc.message}", file=sys.stderr)
            code = exc.code
    return code, out.getvalue(), err.getvalue()


class PortfolioCliTest(unittest.TestCase):
    def test_default_shows_both_symbols_and_caps(self):
        code, out, _err = run([])
        self.assertEqual(code, 0)
        self.assertIn("프로티나(468530)", out)
        self.assertIn("큐리옥스바이오시스템즈(445680)", out)
        self.assertIn("종목당 상한 400,000원", out)
        self.assertIn("합산 상한 800,000원", out)
        self.assertIn("여유 800,000원", out)

    def test_output_is_marked_shadow_plan_only(self):
        """모든 주요 출력 첫 줄에 섀도/계획 전용 문구가 있어야 한다."""
        _code, out, _err = run([])
        self.assertIn("[모드] 섀도/계획 전용 (주문 전송 미연결, DRY_RUN=true)", out)

    def test_default_lists_all_five_symbols_and_keeps_caps(self):
        code, out, _err = run([])
        self.assertEqual(code, 0)
        for name, symbol in (("에이프릴바이오", "397030"), ("오름테라퓨틱", "475830"),
                             ("리가켐바이오", "141080")):
            self.assertIn(f"{name}({symbol})", out)
        # 기존 샘플이 없는 새 3종목은 NO_DATA 로 표시(가짜 샘플을 만들지 않는다)
        self.assertEqual(out.count("신호 NO_DATA"), 3)
        self.assertIn("종목당 상한 400,000원", out)
        self.assertIn("합산 상한 800,000원", out)


class PlanCliTest(unittest.TestCase):
    def test_market_filter_blocks_both_on_december_10(self):
        code, out, _err = run(["plan"])
        self.assertEqual(code, 0)
        self.assertEqual(out.count("BLOCKED_MARKET"), 2)

    def test_curiox_is_no_signal_even_without_market_filter(self):
        code, out, _err = run(["plan", "--symbol", "445680", "--no-market-filter"])
        self.assertEqual(code, 0)
        self.assertIn("큐리옥스바이오시스템즈(445680)", out)
        self.assertIn("NO_SIGNAL", out, "MA20(43,990) < MA60(51,091) 이므로 추세 조건 미충족")

    def test_protina_signal_date_prints_two_tranches(self):
        code, out, _err = run(["plan", "--symbol", "468530", "--prices", _support.ENTRY_FIXTURE,
                               "--no-market-filter"])
        self.assertEqual(code, 0)
        self.assertIn("1차 눌림", out)
        self.assertIn("2차", out)
        self.assertIn("합계", out)

    def test_plan_json_contains_budget_and_mode(self):
        code, out, _err = run(["plan", "--symbol", "468530", "--prices", _support.ENTRY_FIXTURE,
                               "--no-market-filter", "--json"])
        self.assertEqual(code, 0)
        data = json.loads(out[out.index("{"):])
        self.assertEqual(data["decision"]["status"], "ENTER")
        self.assertLessEqual(data["plan"]["total_amount"], data["budget_krw"])
        self.assertLessEqual(data["budget_krw"], 400_000)
        self.assertEqual(data["mode"], "shadow")
        self.assertEqual(data["notice"], "섀도/계획 전용 (주문 전송 미연결, DRY_RUN=true)")

    def test_strict_mode_returns_market_code(self):
        code, _out, _err = run(["plan", "--strict"])
        self.assertEqual(code, guards.EXIT_MARKET_FILTER)

    def test_unknown_symbol_rejected(self):
        code, _out, err = run(["plan", "--symbol", "005930"])
        self.assertEqual(code, guards.EXIT_SYMBOL_GUARD)
        self.assertIn("종목 가드", err)


class QuoteGuardsTest(unittest.TestCase):
    def check_quote(self, *, ask1, bid1):
        decision = SimpleNamespace(signal_close=10_000)
        plan = SimpleNamespace(tranches=[SimpleNamespace(limit_price=10_000)])
        quote = runner.kis.Quote(symbol="468530", last=10_000, ask1=ask1, bid1=bid1, volume=100)
        runner._quote_guards(runner.Config(), decision, plan, quote)

    def test_zero_ask_blocks_entry(self):
        with self.assertRaises(guards.PlanInvalid):
            self.check_quote(ask1=0, bid1=10_000)

    def test_zero_bid_blocks_entry(self):
        with self.assertRaises(guards.PlanInvalid):
            # Keep the apparent spread within the limit so it cannot mask the missing bid.
            self.check_quote(ask1=1, bid1=0)

    def test_both_quotes_zero_block_entry(self):
        with self.assertRaises(guards.PlanInvalid):
            self.check_quote(ask1=0, bid1=0)

    def test_crossed_book_blocks_entry(self):
        with self.assertRaises(guards.PlanInvalid):
            self.check_quote(ask1=10_000, bid1=10_010)

    def test_normal_book_passes(self):
        self.check_quote(ask1=10_010, bid1=10_000)

    def test_zero_quote_does_not_block_exit(self):
        for ask1, bid1, expected_price in ((0, 9_990, 9_990), (10_010, 0, 10_000), (0, 0, 10_000)):
            with self.subTest(ask1=ask1, bid1=bid1):
                quote = runner.kis.Quote(symbol="468530", last=10_000, ask1=ask1,
                                         bid1=bid1, volume=100)
                store = mock.Mock(has_order_key=mock.Mock(return_value=False))
                client = mock.Mock(place_order=mock.Mock(return_value={}))
                position = SimpleNamespace(pending_exit=None)
                with contextlib.redirect_stdout(io.StringIO()):
                    result = runner._send_exit(runner.Config(), store, "2026-12-10", client,
                                               quote.symbol, position, qty=1, reason="stop", quote=quote)
                self.assertEqual(result, guards.EXIT_OK)
                client.place_order.assert_called_once_with(symbol=quote.symbol, side="sell", qty=1,
                                                           price=expected_price, dry_run=False)


class SendCliTest(unittest.TestCase):
    def _config(self, tmp):
        path = Path(tmp) / "config.json"
        path.write_text(json.dumps({"state_dir": tmp}), encoding="utf-8")
        return str(path)

    def test_send_without_locks_exits_nine_and_sends_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, _err = run(["--config", self._config(tmp), "send", "--symbol", "468530",
                                   "--prices", _support.ENTRY_FIXTURE, "--no-market-filter"], env={})
            self.assertEqual(code, guards.EXIT_LIVE_BLOCKED)
            self.assertIn("payload", out)
            self.assertIn("주문 0건", out)
            self.assertIn("섀도/계획 전용 (주문 전송 미연결, DRY_RUN=true)", out)
            self.assertEqual(list(Path(tmp).glob("orders-*.jsonl")), [])

    def test_send_with_open_gate_and_sample_data_never_sends(self):
        """잠금이 열려도 샘플 데이터로는 주문하지 않는다 — 실시간 데이터가 필수다."""
        with tempfile.TemporaryDirectory() as tmp:
            code, out, _err = run_cmd(
                live_cfg(tmp),
                ["send", "--symbol", "468530", "--prices", _support.ENTRY_FIXTURE, "--no-market-filter"])
            self.assertEqual(code, guards.EXIT_QUOTE_FAILED)
            self.assertIn("--source live", out)
            self.assertIn("주문 0건", out)
            self.assertEqual(list(Path(tmp).glob("orders-*.jsonl")), [])
            self.assertEqual(list(Path(tmp).glob("*.lock")), [])

    def test_send_with_live_source_requires_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 섀도(잠금 닫힘)에서도 실시간 조회는 자격증명을 요구한다 — 네트워크로 나가기 전에 멈춘다.
            code, _out, err = run(["--config", self._config(tmp), "send", "--source", "live",
                                   "--symbol", "468530"], env={})
            self.assertEqual(code, guards.EXIT_CONFIG)
            self.assertIn("KIS_APP_KEY", err)
            self.assertEqual(list(Path(tmp).glob("orders-*.jsonl")), [])

    def test_live_send_reaches_transport_only_with_all_locks(self):
        """게이트 3조건 + 자격증명 + 실시간 데이터가 모두 갖춰졌을 때만 전송된다(mock)."""
        class Spy:
            def __init__(self):
                self.calls = []

            def __call__(self, base_url, path, tr_id, params, body):
                self.calls.append((path, tr_id, dict(body or {})))
                return {"rt_cd": "0", "output": {"ODNO": "0001"}}

        spy = Spy()
        with tempfile.TemporaryDirectory() as tmp:
            cfg = live_cfg(tmp)
            sample = lambda cfg, args, client=None: _sample_feed()   # noqa: E731
            argv = ["send", "--source", "live", "--symbol", "468530",
                    "--as-of", "2026-12-09", "--no-market-filter"]
            creds_env = {"KIS_APP_KEY": "k", "KIS_APP_SECRET": "s", "KIS_CANO": "1"}
            in_session = datetime.datetime(2026, 12, 10, 10, 0, tzinfo=runner.kis.KST)
            with mock.patch.dict(os.environ, creds_env, clear=True), \
                    mock.patch.object(runner, "build_feed", sample), \
                    mock.patch.object(runner.kis, "now_kst", lambda: in_session), \
                    mock.patch.object(runner, "_live_transport", lambda cfg, creds: spy):
                code, out, _err = run_cmd(cfg, argv)
                self.assertEqual(code, 0, out)
                self.assertEqual(len(spy.calls), 2)
                self.assertEqual(spy.calls[0][1], "TTTC0802U")
                rows = [json.loads(line) for line in
                        (Path(tmp) / f"orders-{runner.state_mod.today_kst()}.jsonl")
                        .read_text(encoding="utf-8").splitlines() if line]
                self.assertEqual(len(rows), 2)
                self.assertTrue(all(r["state"] == "sent" for r in rows))
                self.assertLessEqual(sum(r["amount_krw"] for r in rows), 400_000)

            # 같은 조건으로 다시 돌려도 당일 락·장부 때문에 두 번 나가지 않는다
            with mock.patch.dict(os.environ, creds_env, clear=True), \
                    mock.patch.object(runner, "build_feed", sample), \
                    mock.patch.object(runner.kis, "now_kst", lambda: in_session), \
                    mock.patch.object(runner, "_live_transport", lambda cfg, creds: spy):
                code, out, _err = run_cmd(cfg, argv)
                self.assertEqual(code, guards.EXIT_OK)
                self.assertEqual(len(spy.calls), 2, "재실행에서 중복 주문 없음")

    def test_send_blocked_by_market_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _out, _err = run(["--config", self._config(tmp), "send"], env={})
        self.assertEqual(code, guards.EXIT_OK, "오늘은 두 종목 다 신호가 없어 주문 0건으로 정상 종료")

    def test_portfolio_counts_existing_position_against_total_cap(self):
        """보유 4주(286,800원)를 합산 80만 원에서 빼고 여유를 보여준다."""
        with tempfile.TemporaryDirectory() as tmp:
            from protina_curiox import risk, state as state_mod
            from protina_curiox.config import Config
            store = state_mod.Store(tmp)
            pos = risk.new_position(symbol="468530", entry_date="2026-12-01", entry_price=70_000,
                                    qty=4, atr14=6_000, cfg=Config())   # 4 × 71,700 = 286,800
            store.save_position(pos)
            code, out, _err = run(["--config", self._config(tmp), "portfolio"], env={})
            self.assertEqual(code, 0)
            self.assertIn("합산 노출 286,800원", out)
            self.assertIn("여유 513,200원", out)

    def test_portfolio_total_cap_can_be_lowered_to_300k(self):
        """합산 30만 원 모드(per 40만·total 30만) — 보유 286,800원이면 여유 13,200원."""
        with tempfile.TemporaryDirectory() as tmp:
            from protina_curiox import risk, state as state_mod
            from protina_curiox.config import Config
            store = state_mod.Store(tmp)
            pos = risk.new_position(symbol="468530", entry_date="2026-12-01", entry_price=70_000,
                                    qty=4, atr14=6_000, cfg=Config())
            store.save_position(pos)
            code, out, _err = run(["--config", self._config(tmp), "portfolio"],
                                  env={"MAX_TOTAL_KRW": "300000"})
            self.assertEqual(code, 0)
            self.assertIn("합산 상한 300,000원", out)
            self.assertIn("여유 13,200원", out)


class StatusEvalCliTest(unittest.TestCase):
    def _config(self, tmp):
        path = Path(tmp) / "config.json"
        path.write_text(json.dumps({"state_dir": tmp}), encoding="utf-8")
        return str(path)

    def test_status_without_position(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, _err = run(["--config", self._config(tmp), "status"])
            self.assertEqual(code, 0)
            self.assertIn("보유 포지션 없음", out)

    def test_status_lists_two_positions(self):
        with tempfile.TemporaryDirectory() as tmp:
            from protina_curiox import risk, state as state_mod
            from protina_curiox.config import Config
            store = state_mod.Store(tmp)
            cfg = Config()
            store.save_position(risk.new_position(symbol="468530", entry_date="2026-12-01",
                                                  entry_price=70_000, qty=10, atr14=6_000, cfg=cfg))
            store.save_position(risk.new_position(symbol="445680", entry_date="2026-12-01",
                                                  entry_price=44_000, qty=20, atr14=5_000, cfg=cfg))
            code, out, _err = run(["--config", self._config(tmp), "status"])
            self.assertEqual(code, 0)
            self.assertIn("프로티나(468530)", out)
            self.assertIn("큐리옥스바이오시스템즈(445680)", out)
            self.assertIn("합산 노출", out)

    def test_eval_dry_run_does_not_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            from protina_curiox import risk, state as state_mod
            from protina_curiox.config import Config
            store = state_mod.Store(tmp)
            cfg = Config()
            pos = risk.new_position(symbol="468530", entry_date="2026-11-09", entry_price=57_186,
                                    qty=27, atr14=6_000, cfg=cfg)
            store.save_position(pos)
            code, out, _err = run(["--config", self._config(tmp), "eval"])
            self.assertEqual(code, 0)
            self.assertIn("드라이런", out)
            self.assertEqual(store.load_position("468530").to_dict(), pos.to_dict())

    def test_eval_save_clears_closed_position(self):
        with tempfile.TemporaryDirectory() as tmp:
            from protina_curiox import risk, state as state_mod
            from protina_curiox.config import Config
            store = state_mod.Store(tmp)
            cfg = Config()
            pos = risk.new_position(symbol="468530", entry_date="2026-11-09", entry_price=57_186,
                                    qty=27, atr14=6_000, cfg=cfg)
            store.save_position(pos)
            code, out, _err = run(["--config", self._config(tmp), "eval", "--save"])
            self.assertEqual(code, 0)
            self.assertIn("[저장]", out)
            # 12/8 시간청산으로 청산 완료 → 파일 삭제
            self.assertIsNone(store.load_position("468530"))


class NoNetworkGuaranteeTest(unittest.TestCase):
    def test_default_run_never_builds_http_transport(self):
        """기본(잠금 닫힘) 실행은 HttpTransport 를 **만들지도 않는다**."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"state_dir": tmp}), encoding="utf-8")
            with mock.patch.object(runner.kis, "build_transport") as builder:
                code, _out, _err = run(["--config", str(path), "send", "--symbol", "468530",
                                       "--prices", _support.ENTRY_FIXTURE, "--no-market-filter"], env={})
            self.assertEqual(code, guards.EXIT_LIVE_BLOCKED)
            builder.assert_not_called()

    def test_kis_module_has_no_top_level_network_import(self):
        import protina_curiox.kis as kis_module
        source = Path(kis_module.__file__).read_text(encoding="utf-8")
        for line in source.splitlines():
            if line.startswith(("import urllib", "from urllib", "import socket", "import http")):
                self.fail(f"모듈 최상위에서 네트워크 라이브러리를 import 합니다: {line!r}")


def _sample_feed():
    from protina_curiox import feed as feed_mod
    return feed_mod.SampleFeed([_support.ENTRY_FIXTURE, CURIOX], MARKET, as_of="2026-12-09")


if __name__ == "__main__":
    unittest.main()
