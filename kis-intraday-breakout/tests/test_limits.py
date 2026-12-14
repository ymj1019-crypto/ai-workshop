"""서킷브레이커 S1~S5 테스트."""
from __future__ import annotations

import unittest

from _support import TempCase

from intraday.limits import CircuitBreaker


class CircuitTest(TempCase):
    def test_fresh_day_allows(self):
        circuit = CircuitBreaker(day="2026-12-14")
        self.assertEqual(circuit.check_new_entry("468530", 930, self.cfg), (True, "OK"))

    def test_s1_daily_entry_count(self):
        circuit = CircuitBreaker(day="2026-12-14")
        for _ in range(3):
            circuit.record_entry("468530")
        self.assertEqual(circuit.check_new_entry("468530", 1000, self.cfg), (False, "S1"))

    def test_s1_per_symbol(self):
        circuit = CircuitBreaker(day="2026-12-14")
        circuit.record_entry("468530")
        circuit.record_entry("468530")
        allowed, reason = circuit.check_new_entry("468530", 1000, self.cfg)
        self.assertEqual((allowed, reason), (False, "S1"))
        self.assertEqual(circuit.check_new_entry("445680", 1000, self.cfg), (True, "OK"))

    def test_s2_consecutive_stops(self):
        circuit = CircuitBreaker(day="2026-12-14")
        circuit.record_exit("E1", -5_000)
        circuit.record_exit("E1", -5_000)
        self.assertEqual(circuit.check_new_entry("468530", 1000, self.cfg), (False, "S2"))
        self.assertEqual(circuit.consecutive_stops, 2)

    def test_s2_reset_by_win(self):
        circuit = CircuitBreaker(day="2026-12-14")
        circuit.record_exit("E1", -5_000)
        circuit.record_exit("E4", 3_000)
        self.assertEqual(circuit.consecutive_stops, 0)
        self.assertEqual(circuit.check_new_entry("468530", 1000, self.cfg), (True, "OK"))

    def test_s3_daily_loss(self):
        circuit = CircuitBreaker(day="2026-12-14")
        circuit.record_exit("E1", -16_000)
        allowed, reason = circuit.check_new_entry("468530", 1000, self.cfg)
        self.assertEqual((allowed, reason), (False, "S3"))

    def test_s3_below_limit_still_allowed(self):
        circuit = CircuitBreaker(day="2026-12-14")
        circuit.record_exit("E1", -15_000)
        self.assertEqual(circuit.check_new_entry("468530", 1000, self.cfg), (True, "OK"))

    def test_s4_flat_time(self):
        circuit = CircuitBreaker(day="2026-12-14")
        self.assertEqual(circuit.check_new_entry("468530", 1515, self.cfg), (False, "S4"))
        self.assertEqual(circuit.check_new_entry("468530", 1514, self.cfg), (True, "OK"))

    def test_s5_stall_blocks(self):
        circuit = CircuitBreaker(day="2026-12-14")
        circuit.mark_stall()
        self.assertEqual(circuit.check_new_entry("468530", 1000, self.cfg), (False, "S5"))

    def test_s5_quote_failures(self):
        circuit = CircuitBreaker(day="2026-12-14")
        circuit.record_quote_failure(self.cfg)
        circuit.record_quote_failure(self.cfg)
        self.assertEqual(circuit.check_new_entry("468530", 1000, self.cfg), (True, "OK"))
        circuit.record_quote_failure(self.cfg)
        self.assertEqual(circuit.check_new_entry("468530", 1000, self.cfg), (False, "S5"))
        circuit.record_quote_success()
        self.assertTrue(circuit.data_stalled)   # S5 는 당일 유지(fail-closed) — 창구 실패 카운터만 초기화
        self.assertEqual(circuit.quote_failures, 0)

    def test_day_pnl_pct_uses_total_cap(self):
        circuit = CircuitBreaker(day="2026-12-14")
        circuit.record_exit("E1", -8_000)
        self.assertAlmostEqual(circuit.day_pnl_pct(self.cfg.effective_total_cap), -1.0)

    def test_roundtrip(self):
        circuit = CircuitBreaker(day="2026-12-14")
        circuit.record_entry("468530")
        circuit.record_exit("E4", 2_000)
        revived = CircuitBreaker.from_dict(circuit.to_dict())
        self.assertEqual(revived.entries, 1)
        self.assertEqual(revived.entries_by_symbol, {"468530": 1})
        self.assertAlmostEqual(revived.realized_krw, 2_000)

    def test_lock_blocks_counted_separately(self):
        circuit = CircuitBreaker(day="2026-12-14")
        circuit.record_lock_block()
        self.assertEqual(circuit.lock_blocks, 1)
        self.assertEqual(circuit.entries, 0)          # 주문이 안 나갔으므로 상한을 먹지 않는다

    def test_summary(self):
        circuit = CircuitBreaker(day="2026-12-14")
        circuit.record_entry("445680")
        summary = circuit.summary(self.cfg)
        self.assertEqual(summary["day"], "2026-12-14")
        self.assertEqual(summary["entries"], 1)
        self.assertEqual(summary["flat_at"], "15:15")


if __name__ == "__main__":
    unittest.main()
