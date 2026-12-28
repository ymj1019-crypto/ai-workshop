"""상태 파일·공유 락·합산 캡 공유 테스트."""
from __future__ import annotations

import json
import unittest

from _support import TempCase

from intraday.errors import DuplicateBlocked
from intraday.exit_rules import Position, new_position
from intraday.limits import CircuitBreaker
from intraday.sleeve import (SWING_LOCK_STATE, acquire_shared_lock, compute_budget, lock_key,
                             read_swing_exposure, shared_lock_exists, swing_lock_exists)
from intraday.state import Store

DAY = "2026-12-14"


class StoreTest(TempCase):
    def setUp(self):
        super().setUp()
        self.store = Store(self.cfg.state_path).ensure()

    def test_lock_is_exclusive(self):
        path = self.store.acquire_lock(DAY, "send-468530")
        self.assertTrue(path.exists())
        with self.assertRaises(DuplicateBlocked):
            self.store.acquire_lock(DAY, "send-468530")

    def test_lock_name_format_matches_swing(self):
        path = self.store.acquire_lock(DAY, "send-468530")
        self.assertEqual(path.name, f"{DAY}-send-468530.lock")
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(payload["state"], "sent")
        self.assertEqual(payload["key"], "send-468530")

    def test_other_symbol_is_separate(self):
        self.store.acquire_lock(DAY, "send-468530")
        path = self.store.acquire_lock(DAY, "send-445680")
        self.assertTrue(path.exists())

    def test_release_then_reacquire(self):
        path = self.store.acquire_lock(DAY, "send-468530")
        self.store.release_lock(path)
        self.assertFalse(path.exists())
        self.store.acquire_lock(DAY, "send-468530")
        self.store.release_lock(self.tmp / "nothing.lock")   # 없는 파일도 조용히

    def test_mark_lock(self):
        path = self.store.acquire_lock(DAY, "send-468530")
        self.store.mark_lock(path, "filled", "5주")
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(payload["state"], "filled")

    def test_journal_counts_only_sent(self):
        self.store.record_order(DAY, {"symbol": "468530", "state": "blocked", "amount_krw": 999})
        self.store.record_order(DAY, {"symbol": "468530", "state": "sent", "amount_krw": 100_000})
        self.store.record_order(DAY, {"symbol": "445680", "state": "filled", "amount_krw": 50_000})
        self.assertEqual(self.store.daily_totals(DAY).amount_krw, 150_000)
        self.assertEqual(self.store.symbol_totals(DAY, "468530").amount_krw, 100_000)
        self.assertEqual(self.store.daily_totals(DAY).count, 2)

    def test_journal_treats_missing_or_empty_side_as_buy(self):
        self.store.record_order(DAY, {"symbol": "468530", "state": "sent", "amount_krw": 100_000})
        self.store.record_order(DAY, {"symbol": "445680", "state": "sent", "side": "",
                                      "amount_krw": 50_000})
        self.assertEqual(self.store.daily_totals(DAY).amount_krw, 150_000)

    def test_journal_only_clear_sell_is_excluded(self):
        for side in (" SELL ", "Sell", "sell"):
            self.store.record_order(DAY, {"symbol": "468530", "state": "filled", "side": side,
                                          "amount_krw": 100_000})
        self.assertEqual(self.store.daily_totals(DAY).amount_krw, 0)
        for side in ("BUY", " buy ", "매수", None):
            self.store.record_order(DAY, {"symbol": "468530", "state": "filled", "side": side,
                                          "amount_krw": 100_000})
        self.assertEqual(self.store.daily_totals(DAY).amount_krw, 400_000)

    def test_journal_missing_day(self):
        self.assertEqual(self.store.read_orders("2026-01-01"), [])

    def test_position_roundtrip(self):
        pos = new_position("468530", DAY, qty=5, entry_price=70_000, entry_hhmm=930,
                           breakout_kind="C", breakout_ref=69_500, cfg=self.cfg)
        self.store.save_position(pos)
        loaded = self.store.load_position("468530")
        self.assertEqual(loaded.qty, 5)
        self.assertEqual(loaded.remaining_qty, 5)
        self.store.clear_position("468530")
        self.assertIsNone(self.store.load_position("468530"))

    def test_position_symbol_mismatch(self):
        pos = new_position("468530", DAY, qty=1, entry_price=70_000, entry_hhmm=930,
                           breakout_kind="C", breakout_ref=69_500, cfg=self.cfg)
        self.store.save_position(pos)
        path = self.store.position_path("445680")
        path.write_text(self.store.position_path("468530").read_text(encoding="utf-8"),
                        encoding="utf-8")
        with self.assertRaises(ValueError):
            self.store.load_position("445680")

    def test_circuit_roundtrip(self):
        circuit = CircuitBreaker(day=DAY)
        circuit.record_entry("468530")
        self.store.save_circuit(circuit)
        self.assertEqual(self.store.load_circuit(DAY).entries, 1)
        self.assertEqual(self.store.load_circuit("2026-01-01").entries, 0)

    def test_progress(self):
        self.assertEqual(self.store.load_progress(DAY), {})
        self.store.save_progress(DAY, {"468530": 931})
        self.assertEqual(self.store.load_progress(DAY), {"468530": 931})

    def test_summary(self):
        self.assertIsNone(self.store.read_summary(DAY))
        path = self.store.write_summary(DAY, {"ok": True})
        self.assertTrue(path.exists())
        self.assertEqual(self.store.read_summary(DAY), {"ok": True})

    def test_bans_roundtrip(self):
        self.assertEqual(self.store.load_bans(DAY), {})
        self.store.save_bans(DAY, {"468530": {"reason": "F1", "hhmm": 931,
                                               "change_pct": 10.42}})
        self.assertEqual(self.store.ban_path(DAY).name, f"bans-{DAY}.json")
        self.assertEqual(self.store.load_bans(DAY)["468530"]["change_pct"], 10.42)

    def test_bans_corrupt_file_is_empty(self):
        self.store.ban_path(DAY).write_text("{broken", encoding="utf-8")
        self.assertEqual(self.store.load_bans(DAY), {})


class SharedLockTest(TempCase):
    def test_lock_key_names(self):
        self.assertEqual(lock_key("468530"), "send-468530")
        self.assertEqual(lock_key("468530", 1), "send-468530")
        self.assertEqual(lock_key("468530", 2), "send-468530-i2")

    def test_shared_lock_uses_intraday_state(self):
        path = acquire_shared_lock(self.cfg.shared_lock_path, DAY, "468530")
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(payload["state"], SWING_LOCK_STATE)
        self.assertTrue(shared_lock_exists(self.cfg.shared_lock_path, DAY, "468530"))
        with self.assertRaises(DuplicateBlocked):
            acquire_shared_lock(self.cfg.shared_lock_path, DAY, "468530")

    def test_second_attempt_has_own_lock(self):
        acquire_shared_lock(self.cfg.shared_lock_path, DAY, "468530", attempt=2)
        self.assertTrue(shared_lock_exists(self.cfg.shared_lock_path, DAY, "468530", attempt=2))
        self.assertFalse(shared_lock_exists(self.cfg.shared_lock_path, DAY, "468530"))

    def test_swing_lock_visible_read_only(self):
        self.assertFalse(swing_lock_exists(self.cfg, DAY, "468530"))
        self.cfg.swing_state_path.mkdir(parents=True, exist_ok=True)
        (self.cfg.swing_state_path / f"{DAY}-send-468530.lock").write_text("{}", encoding="utf-8")
        self.assertTrue(swing_lock_exists(self.cfg, DAY, "468530"))


class ExposureTest(TempCase):
    def setUp(self):
        super().setUp()
        self.swing = self.cfg.swing_state_path
        self.swing.mkdir(parents=True, exist_ok=True)
        self.store = Store(self.cfg.state_path).ensure()

    def _position(self, symbol: str, qty: int, price: float) -> None:
        payload = {"symbol": symbol, "entry_date": "2026-12-10", "qty": qty,
                   "avg_price": price, "initial_stop_pct": 0.1, "stop_price": price * 0.9,
                   "r_unit": price * 0.1, "highest_close": price}
        (self.swing / f"position-{symbol}.json").write_text(json.dumps(payload), encoding="utf-8")

    def test_missing_dir_is_zero_with_warning(self):
        exposure = read_swing_exposure(self.tmp / "nope", ("468530", "445680"), DAY)
        self.assertEqual(exposure.total, 0.0)
        self.assertTrue(exposure.warnings)

    def test_reads_position_amount(self):
        self._position("468530", 5, 68_000)
        exposure = read_swing_exposure(self.swing, ("468530", "445680"), DAY)
        self.assertEqual(exposure.get("468530"), 340_000)
        self.assertEqual(exposure.total, 340_000)

    def test_reads_today_journal_buy_only(self):
        (self.swing / f"orders-{DAY}.jsonl").write_text("\n".join([
            json.dumps({"symbol": "445680", "side": "buy", "state": "sent", "amount_krw": 200_000}),
            json.dumps({"symbol": "445680", "side": "sell", "state": "sent", "amount_krw": 200_000}),
            json.dumps({"symbol": "468530", "side": "buy", "state": "blocked_no_transport",
                        "amount_krw": 400_000}),
        ]) + "\n", encoding="utf-8")
        exposure = read_swing_exposure(self.swing, ("468530", "445680"), DAY)
        self.assertEqual(exposure.get("445680"), 200_000)
        self.assertEqual(exposure.get("468530"), 0)

    def test_max_of_position_and_journal(self):
        self._position("468530", 5, 68_000)     # 340,000
        (self.swing / f"orders-{DAY}.jsonl").write_text(
            json.dumps({"symbol": "468530", "side": "buy", "state": "sent",
                        "amount_krw": 380_000}) + "\n", encoding="utf-8")
        exposure = read_swing_exposure(self.swing, ("468530",), DAY)
        self.assertEqual(exposure.get("468530"), 380_000)   # 이중 계산하지 않는다

    def test_budget_shared_with_swing(self):
        self._position("468530", 5, 68_000)                  # 스윙이 34만 사용
        budget = compute_budget(self.cfg, "468530", DAY, self.store)
        self.assertAlmostEqual(budget.per_symbol_left, 60_000)
        self.assertAlmostEqual(budget.budget_krw, 60_000)

    def test_budget_shared_total(self):
        self._position("468530", 5, 68_000)                  # 34만
        self._position("445680", 9, 44_000)                  # 39.6만 → 합산 73.6만
        budget = compute_budget(self.cfg, "468530", DAY, self.store)
        self.assertAlmostEqual(budget.swing_total_krw, 736_000)
        self.assertAlmostEqual(budget.budget_krw, 60_000)    # 종목당이 더 빡빡

    def test_budget_never_negative(self):
        self._position("468530", 10, 68_000)                 # 68만 > 종목당 40만
        budget = compute_budget(self.cfg, "468530", DAY, self.store)
        self.assertEqual(budget.budget_krw, 0.0)

    def test_budget_includes_own_usage(self):
        self.store.record_order(DAY, {"symbol": "468530", "state": "filled",
                                      "amount_krw": 300_000})
        budget = compute_budget(self.cfg, "468530", DAY, self.store)
        self.assertAlmostEqual(budget.own_symbol_krw, 300_000)
        self.assertAlmostEqual(budget.budget_krw, 100_000)

    def test_sale_does_not_consume_daily_buy_budget(self):
        self.store.record_order(DAY, {"symbol": "468530", "state": "filled", "side": "buy",
                                      "amount_krw": 400_000, "label": "entry"})
        self.store.record_order(DAY, {"symbol": "468530", "state": "filled", "side": "sell",
                                      "amount_krw": 400_000, "label": "exit"})

        totals = self.store.daily_totals(DAY)
        self.assertEqual(totals.amount_krw, 400_000)
        self.assertEqual(totals.count, 2)
        self.assertEqual(totals.labels, ["entry", "exit"])
        budget = compute_budget(self.cfg, "445680", DAY, self.store)
        self.assertFalse(budget.blocked)
        self.assertEqual(budget.total_left, 400_000)
        self.assertEqual(budget.budget_krw, 400_000)

    def test_symbol_cap_uses_daily_buy_total(self):
        def record(side, amount):
            self.store.record_order(DAY, {"symbol": "468530", "state": "filled", "side": side,
                                          "amount_krw": amount})

        record("buy", 150_000)
        record("sell", 160_000)
        self.assertEqual(self.store.symbol_totals(DAY, "468530").amount_krw, 150_000)
        self.assertEqual(compute_budget(self.cfg, "468530", DAY, self.store).budget_krw, 250_000)
        # 종목 한도를 다 쓰면 전량 청산해도 그날 같은 종목은 다시 살 수 없다
        record("buy", 250_000)
        record("sell", 260_000)
        budget = compute_budget(self.cfg, "468530", DAY, self.store)
        self.assertEqual(budget.per_symbol_left, 0)
        self.assertEqual(budget.budget_krw, 0)

    def test_reentry_closed_from_ninety_percent_of_symbol_cap(self):
        for bought, closed in ((359_999, False), (360_000, True), (372_400, True)):
            with self.subTest(bought=bought):
                store = Store(self.tmp / f"own-{bought}").ensure()
                for side in ("buy", "sell"):
                    store.record_order(DAY, {"symbol": "468530", "state": "filled", "side": side,
                                             "amount_krw": bought})
                budget = compute_budget(self.cfg, "468530", DAY, store)
                self.assertEqual(budget.blocked, closed)
                self.assertEqual(budget.blocked_reason, "symbol_reentry_closed" if closed else "")
                self.assertEqual(budget.budget_krw, 0 if closed else 400_000 - bought)
                # 다른 종목은 합산 잔여 안에서 그대로 살 수 있다
                other = compute_budget(self.cfg, "445680", DAY, store)
                self.assertFalse(other.blocked)
                self.assertEqual(other.budget_krw, 400_000)

    def test_sale_does_not_restore_exhausted_daily_buy_budget(self):
        for symbol in ("468530", "445680"):
            self.store.record_order(DAY, {"symbol": symbol, "state": "filled", "side": "buy",
                                          "amount_krw": 400_000})
        self.store.record_order(DAY, {"symbol": "468530", "state": "filled", "side": "sell",
                                      "amount_krw": 400_000})

        self.assertEqual(self.store.daily_totals(DAY).amount_krw, 800_000)
        budget = compute_budget(self.cfg, "034020", DAY, self.store)
        self.assertFalse(budget.blocked)
        self.assertEqual(budget.per_symbol_left, 400_000)
        self.assertEqual(budget.total_left, 0)
        self.assertEqual(budget.budget_krw, 0)

    def test_invalid_own_amount_blocks_new_entry(self):
        for index, (side, amount) in enumerate((
                ("buy", -400_000), ("sell", -400_000), ("buy", float("nan")),
                ("buy", float("inf")), ("buy", "abc"))):
            with self.subTest(side=side, amount=amount):
                store = Store(self.tmp / f"own-{index}").ensure()
                store.record_order(DAY, {"symbol": "468530", "state": "filled", "side": side,
                                         "amount_krw": amount})
                with self.assertRaises(ValueError):
                    store.daily_totals(DAY)
                budget = compute_budget(self.cfg, "468530", DAY, store)
                self.assertTrue(budget.blocked)
                self.assertEqual(budget.blocked_reason, "own_journal_invalid")
                self.assertEqual(budget.budget_krw, 0)

    def test_swing_journal_side_is_normalized(self):
        rows = [{"symbol": "468530", "state": "filled", "side": side, "amount_krw": 100_000}
                for side in ("BUY", " buy ", "SELL")]
        (self.swing / f"orders-{DAY}.jsonl").write_text(
            "\n".join(json.dumps(row) for row in rows), encoding="utf-8")
        self.assertEqual(read_swing_exposure(self.swing, ("468530",), DAY).total, 200_000)

    def test_corrupt_position_is_warning(self):
        (self.swing / "position-468530.json").write_text("{bad json", encoding="utf-8")
        exposure = read_swing_exposure(self.swing, ("468530",), DAY)
        self.assertEqual(exposure.total, 0.0)
        self.assertTrue(exposure.warnings)


class StrictExposureTest(TempCase):
    """swing_exposure_strict=True — 스윙 노출 불명이면 합산 캡 fail-closed."""

    def setUp(self):
        super().setUp()
        self.swing = self.cfg.swing_state_path
        self.swing.mkdir(parents=True, exist_ok=True)
        self.store = Store(self.cfg.state_path).ensure()
        self.cfg.swing_exposure_strict = True

    def test_healthy_exposure_is_ok(self):
        (self.swing / "position-468530.json").write_text(
            json.dumps({"symbol": "468530", "qty": 2, "avg_price": 70_000}), encoding="utf-8")
        exposure = read_swing_exposure(self.swing, ("468530",), DAY)
        self.assertTrue(exposure.ok)
        budget = compute_budget(self.cfg, "468530", DAY, self.store, exposure)
        self.assertFalse(budget.blocked)
        self.assertAlmostEqual(budget.budget_krw, 260_000)

    def test_strict_blocks_when_dir_missing(self):
        missing = self.tmp / "nope"
        exposure = read_swing_exposure(missing, ("468530",), DAY)
        self.assertFalse(exposure.ok)
        budget = compute_budget(self.cfg, "468530", DAY, self.store, exposure)
        self.assertTrue(budget.blocked)
        self.assertEqual(budget.blocked_reason, "swing_exposure_unknown")
        self.assertEqual(budget.budget_krw, 0.0)

    def test_strict_blocks_when_position_corrupt(self):
        (self.swing / "position-468530.json").write_text("{bad json", encoding="utf-8")
        exposure = read_swing_exposure(self.swing, ("468530",), DAY)
        self.assertFalse(exposure.ok)
        budget = compute_budget(self.cfg, "468530", DAY, self.store)
        self.assertTrue(budget.blocked)
        self.assertEqual(budget.budget_krw, 0.0)

    def test_strict_blocks_when_path_not_dir(self):
        file_path = self.tmp / "not-a-dir"
        file_path.write_text("x", encoding="utf-8")
        exposure = read_swing_exposure(file_path, ("468530",), DAY)
        self.assertFalse(exposure.ok)
        budget = compute_budget(self.cfg, "468530", DAY, self.store, exposure)
        self.assertTrue(budget.blocked)

    def test_strict_blocks_on_negative_qty(self):
        (self.swing / "position-468530.json").write_text(
            json.dumps({"symbol": "468530", "qty": -5, "avg_price": 70_000}), encoding="utf-8")
        exposure = read_swing_exposure(self.swing, ("468530",), DAY)
        self.assertFalse(exposure.ok)
        self.assertTrue(any("비정상 값" in w for w in exposure.warnings))
        budget = compute_budget(self.cfg, "468530", DAY, self.store)
        self.assertTrue(budget.blocked)

    def test_strict_blocks_on_non_numeric_amount(self):
        (self.swing / f"orders-{DAY}.jsonl").write_text(
            json.dumps({"symbol": "445680", "side": "buy", "state": "sent",
                        "amount_krw": "nan?"}) + "\n", encoding="utf-8")
        exposure = read_swing_exposure(self.swing, ("445680",), DAY)
        self.assertFalse(exposure.ok)
        budget = compute_budget(self.cfg, "445680", DAY, self.store)
        self.assertTrue(budget.blocked)

    def test_strict_blocks_on_infinite_price(self):
        (self.swing / "position-468530.json").write_text(
            json.dumps({"symbol": "468530", "qty": 1, "avg_price": "Infinity"}),
            encoding="utf-8")
        exposure = read_swing_exposure(self.swing, ("468530",), DAY)
        self.assertFalse(exposure.ok)
        budget = compute_budget(self.cfg, "468530", DAY, self.store)
        self.assertTrue(budget.blocked)

    def test_strict_blocks_on_unreadable_journal(self):
        (self.swing / f"orders-{DAY}.jsonl").mkdir()
        exposure = read_swing_exposure(self.swing, ("468530",), DAY)
        self.assertFalse(exposure.ok)
        budget = compute_budget(self.cfg, "468530", DAY, self.store)
        self.assertTrue(budget.blocked)

    def test_strict_blocks_on_malformed_journal_row(self):
        (self.swing / f"orders-{DAY}.jsonl").write_text("not-json\n", encoding="utf-8")
        exposure = read_swing_exposure(self.swing, ("468530",), DAY)
        self.assertFalse(exposure.ok)
        budget = compute_budget(self.cfg, "468530", DAY, self.store)
        self.assertTrue(budget.blocked)

    def test_strict_flag_off_keeps_legacy(self):
        self.cfg.swing_exposure_strict = False
        missing = self.tmp / "nope"
        budget = compute_budget(self.cfg, "468530", DAY, self.store,
                                read_swing_exposure(missing, ("468530",), DAY))
        self.assertFalse(budget.blocked)
        self.assertAlmostEqual(budget.budget_krw, 400_000)

    def test_strict_with_existing_own_usage_also_blocked(self):
        self.store.record_order(DAY, {"symbol": "468530", "state": "filled",
                                      "amount_krw": 100_000})
        missing = self.tmp / "nope"
        budget = compute_budget(self.cfg, "468530", DAY, self.store,
                                read_swing_exposure(missing, ("468530",), DAY))
        self.assertTrue(budget.blocked)
        self.assertEqual(budget.budget_krw, 0.0)


if __name__ == "__main__":
    unittest.main()
