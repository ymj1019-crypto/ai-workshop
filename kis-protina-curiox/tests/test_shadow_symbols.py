"""섀도 관찰 종목의 진입 판정, 예산 및 주문 가드를 검증한다."""
from contextlib import redirect_stdout
from io import StringIO
import json
import unittest
from unittest import mock

from test_pr41_gates import configured, signal_bars

from protina_curiox import guards, kis, signals
from protina_curiox.config import Config, SYMBOLS
import runner


ENTRY_CODES = ("468530", "445680")
SHADOW_CODES = ("397030", "475830", "141080")
COMMANDS = ("plan", "portfolio", "send", "watch")
MARKER = "[섀도 관찰 전용]"
DAY = "2026-03-06"


class ShadowCommandTest(unittest.TestCase):
    def run_command(self, command, prices, positions=None):
        """합성 봉과 메모리 장부로 CLI를 실행하고 전송 경계는 대체한다."""
        cfg = Config(max_total_krw=400_000)
        argv = [command, "--no-market-filter", "--allow-breakout", "--day", DAY]
        if command == "plan":
            argv += ["--strict", "--json"]
        if command == "watch":
            argv += ["--once", "--force"]
        feed = mock.Mock()
        feed.load.return_value = (prices, [])
        output = StringIO()
        positions = positions or {}
        with redirect_stdout(output), \
                mock.patch.object(runner, "load_config", return_value=cfg), \
                mock.patch.object(runner, "build_feed", return_value=feed), \
                mock.patch.object(runner.state_mod, "Store") as store, \
                mock.patch.object(runner.planner, "build_entry_plan",
                                  wraps=runner.planner.build_entry_plan) as planner, \
                mock.patch.object(kis.KisClient, "place_order", return_value={
                    "tr_id": "fixture", "body": {}}) as order:
            store.return_value.load_positions.return_value = positions
            store.return_value.load_position.side_effect = positions.get
            result = runner.main(argv)
        return result, output.getvalue(), planner, order

    def test_each_shadow_signal_has_no_plan_in_all_commands(self):
        bars = signal_bars()
        cfg = Config()
        cfg.entry.require_market_filter = False
        original = signals.evaluate_entry(bars, [], cfg, allow_breakout=True, day=DAY)
        self.assertEqual(original.status, "ENTER")
        for code in SHADOW_CODES:
            for command in COMMANDS:
                with self.subTest(code=code, command=command):
                    result, output, planner, order = self.run_command(command, {code: bars})
                    planner.assert_not_called()
                    order.assert_not_called()
                    self.assertEqual(result, guards.EXIT_OK)
                    self.assertIn(f"{SYMBOLS[code]}({code}) {MARKER}", output)
                    self.assertIn("OBSERVE_ONLY", output)
                    self.assertIn(original.kind, output)
                    if command == "plan":
                        start = output.index('{\n  "mode"')
                        payload, _ = json.JSONDecoder().raw_decode(output, start)
                        self.assertIsNone(payload["plan"])
                        self.assertEqual(payload["budget_krw"], 0)
                        reasons = payload["decision"]["reasons"]
                        self.assertEqual(reasons["original_kind"], original.kind)
                        self.assertEqual(reasons["original_status"], "ENTER")
                        for key, reason in original.reasons.items():
                            self.assertEqual(reasons[key], reason)
                    elif command == "portfolio":
                        self.assertIn("여유 400,000원", output)

    def test_shadow_non_entry_statuses_are_kept(self):
        surge = signal_bars(close=10_999)
        for bars, status in ((signal_bars(close=10_501, balance=9_599), "NO_SIGNAL"),
                             (surge, "BLOCKED_SURGE")):
            for command in COMMANDS:
                with self.subTest(command=command, status=status):
                    _, output, planner, order = self.run_command(command, {SHADOW_CODES[0]: bars})
                    planner.assert_not_called()
                    order.assert_not_called()
                    self.assertIn(MARKER, output)
                    self.assertIn(status, output)
                    self.assertNotIn("OBSERVE_ONLY", output)

    def test_shadow_signals_do_not_spend_entry_budget(self):
        bars = signal_bars()
        for entry_code in ENTRY_CODES:
            for command in COMMANDS:
                with self.subTest(code=entry_code, command=command):
                    baseline = self.run_command(command, {entry_code: bars})
                    result, output, planner, order = self.run_command(
                        command, dict.fromkeys((*SHADOW_CODES, entry_code), bars))
                    self.assertEqual(result, baseline[0])
                    self.assertEqual(planner.call_args_list, baseline[2].call_args_list)
                    self.assertEqual(order.call_args_list, baseline[3].call_args_list)
                    if command == "portfolio":
                        self.assertIn("여유 400,000원", output)
                        self.assertIn("신호 ENTER", output)
                    else:
                        planner.assert_called_once()
                        self.assertEqual(planner.call_args.kwargs["symbol"], entry_code)
                        self.assertEqual(planner.call_args.kwargs["available_krw"], 400_000)

    def test_real_shadow_holding_still_counts_toward_total_cap(self):
        """관찰 전용이어도 실제 보유분은 합산 상한에서 빠지면 안 된다."""
        bars = signal_bars()
        room = 400_000 - bars[-1].close
        for command in COMMANDS:
            with self.subTest(command=command):
                held = mock.Mock(qty=1, pending_exit="watch_stop", entry_date=DAY,
                                 avg_price=10_500, stop_price=9_500, stop_distance_pct=-9.5,
                                 days_held=1)
                held.r_multiple.return_value = 0.0
                _, output, planner, _ = self.run_command(
                    command, dict.fromkeys((SHADOW_CODES[0], ENTRY_CODES[0]), bars),
                    {SHADOW_CODES[0]: held})
                if command == "portfolio":
                    self.assertIn(f"여유 {room:,.0f}원", output)
                else:
                    planner.assert_called_once()
                    self.assertEqual(planner.call_args.kwargs["available_krw"], room)


class ShadowOrderTest(unittest.TestCase):
    def test_fixed_symbol_groups(self):
        from protina_curiox.config import ENTRY_SYMBOLS, OBSERVE_ONLY_SYMBOLS

        self.assertEqual(set(ENTRY_SYMBOLS), set(ENTRY_CODES))
        self.assertEqual(set(OBSERVE_ONLY_SYMBOLS), set(SHADOW_CODES))
        cfg = configured({"entry_symbols": SHADOW_CODES, "observe_only_symbols": []})
        self.assertEqual(set(cfg.symbols), set(ENTRY_CODES + SHADOW_CODES))

    def test_shadow_buys_blocked_before_payload_or_transport(self):
        cfg = Config(env="live", dry_run=False, allow_live=True)
        transport = mock.Mock(return_value={"rt_cd": "0"})
        client = kis.KisClient(cfg, transport=transport)
        for code in SHADOW_CODES:
            for dry_run in (True, False):
                with self.subTest(code=code, dry_run=dry_run):
                    with self.assertRaises(guards.SymbolGuardBlocked) as blocked:
                        client.place_order(symbol=code, side="buy", qty=1, price=10_000,
                                           dry_run=dry_run)
                    self.assertEqual(blocked.exception.code, 4)
        transport.assert_not_called()

    def test_shadow_sell_and_quote_and_existing_buys_are_allowed(self):
        responses = {
            kis.PATH_PRICE: {"rt_cd": "0", "output": {"stck_prpr": "10000", "acml_vol": "1"}},
            kis.PATH_BOOK: {"rt_cd": "0", "output1": {"askp1": "10010", "bidp1": "9990"}},
        }
        transport = mock.Mock(side_effect=lambda base, path, tr_id, params, body: responses[path])
        client = kis.KisClient(Config(), transport=transport)
        for code in SHADOW_CODES:
            with self.subTest(sell_and_quote=code):
                sell = client.place_order(symbol=code, side="sell", qty=1, price=10_000)
                self.assertTrue(sell["dry_run"])
                self.assertEqual(sell["tr_id"], kis.TR_ORDER_SELL_PAPER)
                transport.assert_not_called()
                self.assertEqual(client.quote(code).last, 10_000)
                self.assertEqual(transport.call_args_list, [
                    mock.call(client.base_url, kis.PATH_PRICE, kis.TR_PRICE,
                              kis.price_params(code), None),
                    mock.call(client.base_url, kis.PATH_BOOK, kis.TR_BOOK,
                              kis.price_params(code), None),
                ])
                transport.reset_mock()
        for code in ENTRY_CODES:
            with self.subTest(buy=code):
                buy = client.place_order(symbol=code, side="buy", qty=1, price=10_000)
                self.assertTrue(buy["dry_run"])
                self.assertEqual(buy["tr_id"], kis.TR_ORDER_BUY_PAPER)
        transport.assert_not_called()
