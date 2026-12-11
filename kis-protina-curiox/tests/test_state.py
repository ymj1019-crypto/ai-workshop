"""상태 파일 테스트 — 원자적 락·주문 장부·포지션 저장."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import _support

from protina_curiox import risk, state as state_mod
from protina_curiox.config import Config
from protina_curiox.guards import DuplicateBlocked


class LockTest(unittest.TestCase):
    def test_duplicate_lock_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = state_mod.Store(tmp)
            path = store.acquire_lock("2026-12-11")
            self.assertTrue(path.exists())
            with self.assertRaises(DuplicateBlocked) as ctx:
                store.acquire_lock("2026-12-11")
            self.assertEqual(ctx.exception.code, 12)
            store.release_lock(path)
            store.acquire_lock("2026-12-11")  # 해제 뒤에는 다시 잡힌다

    def test_lock_records_pid_and_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = state_mod.Store(tmp)
            path = store.acquire_lock("2026-12-11", note="test")
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["state"], "sending")
            self.assertEqual(data["day"], "2026-12-11")

    def test_release_missing_lock_is_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = state_mod.Store(tmp)
            store.release_lock(Path(tmp) / "nope.lock")


class JournalTest(unittest.TestCase):
    def test_totals_ignore_dry_run_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = state_mod.Store(tmp)
            store.record_order("2026-12-11", {"key": "a", "amount_krw": 1000,
                                             "state": "blocked_no_transport"})
            store.record_order("2026-12-11", {"key": "b", "amount_krw": 500, "state": "sent"})
            totals = store.daily_totals("2026-12-11")
            self.assertEqual(totals.amount_krw, 500)
            self.assertEqual(totals.count, 1)

    def test_has_order_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = state_mod.Store(tmp)
            store.record_order("2026-12-11", {"key": "468530-64100", "amount_krw": 100,
                                             "state": "sent"})
            self.assertTrue(store.has_order_key("2026-12-11", "468530-64100"))
            self.assertFalse(store.has_order_key("2026-12-11", "468530-62500"))
            self.assertFalse(store.has_order_key("2026-12-12", "468530-64100"))

    def test_empty_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = state_mod.Store(tmp)
            totals = store.daily_totals("2026-12-11")
            self.assertEqual(totals.count, 0)
            self.assertEqual(store.read_orders("2026-12-11"), [])


class PositionStoreTest(unittest.TestCase):
    def test_save_and_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = state_mod.Store(tmp)
            self.assertIsNone(store.load_position("468530"))
            cfg = Config()
            pos = risk.new_position(symbol="468530", entry_date="2026-12-09",
                                    entry_price=63_460, qty=30, atr14=6_880, cfg=cfg)
            store.save_position(pos)
            loaded = store.load_position("468530")
            self.assertEqual(loaded.to_dict(), pos.to_dict())

    def test_save_is_atomic_leaves_no_tmp(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = state_mod.Store(tmp)
            cfg = Config()
            pos = risk.new_position(symbol="468530", entry_date="2026-12-09",
                                    entry_price=63_460, qty=30, atr14=6_880, cfg=cfg)
            store.save_position(pos)
            self.assertTrue(store.position_path("468530").exists())
            leftovers = [p.name for p in Path(tmp).iterdir() if p.suffix == ".tmp"]
            self.assertEqual(leftovers, [])


class TwoSymbolStateTest(unittest.TestCase):
    def test_positions_are_independent(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = state_mod.Store(tmp)
            cfg = Config()
            a = risk.new_position(symbol="468530", entry_date="2026-12-09", entry_price=63_460,
                                  qty=30, atr14=6_880, cfg=cfg)
            b = risk.new_position(symbol="445680", entry_date="2026-12-09", entry_price=44_000,
                                  qty=40, atr14=5_200, cfg=cfg)
            store.save_position(a)
            store.save_position(b)
            loaded = store.load_positions()
            self.assertEqual(set(loaded), {"468530", "445680"})
            self.assertEqual(loaded["445680"].avg_price, 44_000)
            store.clear_position("445680")
            self.assertIsNone(store.load_position("445680"))
            self.assertIsNotNone(store.load_position("468530"))

    def test_locks_are_per_symbol(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = state_mod.Store(tmp)
            lock_a = store.acquire_lock("2026-12-11", "send-468530")
            store.acquire_lock("2026-12-11", "send-445680")   # 다른 종목은 따로 잡힌다
            with self.assertRaises(DuplicateBlocked):
                store.acquire_lock("2026-12-11", "send-468530")
            store.release_lock(lock_a)

    def test_symbol_totals_split_by_symbol(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = state_mod.Store(tmp)
            store.record_order("2026-12-11", {"key": "a", "symbol": "468530",
                                             "amount_krw": 1000, "state": "sent"})
            store.record_order("2026-12-11", {"key": "b", "symbol": "445680",
                                             "amount_krw": 500, "state": "sent"})
            self.assertEqual(store.daily_totals("2026-12-11").amount_krw, 1500)
            self.assertEqual(store.symbol_totals("2026-12-11", "445680").amount_krw, 500)

    def test_position_file_symbol_mismatch_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = state_mod.Store(tmp)
            cfg = Config()
            pos = risk.new_position(symbol="468530", entry_date="2026-12-09",
                                    entry_price=63_460, qty=30, atr14=6_880, cfg=cfg)
            store.save_position(pos)
            (Path(tmp) / "position-445680.json").write_text(
                (Path(tmp) / "position-468530.json").read_text(encoding="utf-8"),
                encoding="utf-8")
            with self.assertRaises(ValueError):
                store.load_position("445680")


class DateTest(unittest.TestCase):
    def test_today_is_iso(self):
        value = state_mod.today_kst()
        self.assertRegex(value, r"^\d{4}-\d{2}-\d{2}$")


if __name__ == "__main__":
    unittest.main()
