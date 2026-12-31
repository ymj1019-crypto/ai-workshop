"""게이트·표본 분류 — 시장 필터 · 블랙아웃 · 전일 종가 소스 보수 판정(레드팀 지적 3·4번)."""
from __future__ import annotations

import unittest
from datetime import date, timedelta

from _support import TempCase

from intraday import config as config_mod
from intraday.gates import (BUCKET_NORMAL, BUCKET_RESTRICTED, BUCKET_UNVERIFIED, BlackoutWindow,
                            DayGates, INVALID_SAMPLE_DATES, MARKET_FILTER_OFF,
                            MARKET_FILTER_ON, MARKET_FILTER_UNKNOWN, build_day_gates,
                            blackout_state, invalid_sample_reason, market_filter_state,
                            normalized_rows, resolve_prev_close)


def sessions(count: int, *, start: float, step: float, first: date = date(2026, 9, 1)) -> list[dict]:
    """연속 거래일 일봉(종가만) — 필터 계산 입력."""
    rows = []
    price = start
    cursor = first
    while len(rows) < count:
        if cursor.weekday() < 5:
            rows.append({"date": cursor.isoformat(), "close": price})
            price += step
        cursor += timedelta(days=1)
    return rows


def last_day(rows: list[dict]) -> date:
    return date.fromisoformat(rows[-1]["date"]) + timedelta(days=1)


class MarketFilterTest(unittest.TestCase):
    def test_not_enough_sessions_is_unknown(self):
        rows = sessions(59, start=100.0, step=1.0)
        state = market_filter_state(rows, last_day(rows).isoformat())
        self.assertEqual(state.state, MARKET_FILTER_UNKNOWN)
        self.assertEqual(state.sessions, 59)
        self.assertFalse(state.known)

    def test_rising_market_is_on(self):
        rows = sessions(60, start=100.0, step=1.0)
        state = market_filter_state(rows, last_day(rows).isoformat())
        self.assertEqual(state.state, MARKET_FILTER_ON)
        self.assertAlmostEqual(state.ma60, sum(r["close"] for r in rows) / 60)
        self.assertGreater(state.close, state.ma60)

    def test_falling_market_is_off(self):
        rows = sessions(60, start=200.0, step=-1.0)
        state = market_filter_state(rows, last_day(rows).isoformat())
        self.assertEqual(state.state, MARKET_FILTER_OFF)
        self.assertTrue(state.closed)
        self.assertLess(state.close, state.ma60)

    def test_target_day_rows_are_not_used(self):
        """당일 봉은 쓰지 않는다 — 당일 종가를 넣어도 판정이 달라지지 않아야 한다."""
        rows = sessions(60, start=100.0, step=1.0)
        day = last_day(rows).isoformat()
        with_today = rows + [{"date": day, "close": 1.0}]
        self.assertEqual(market_filter_state(rows, day).state,
                         market_filter_state(with_today, day).state)
        self.assertEqual(market_filter_state(with_today, day).close, rows[-1]["close"])

    def test_compact_dates_are_understood(self):
        rows = [{"date": "2026-09-01", "close": 100.0 + i} for i in range(60)]
        compact = [{"stck_bsop_date": r["date"].replace("-", ""), "bstp_nmix_prpr": r["close"]}
                   for r in rows]
        self.assertEqual(market_filter_state(compact, "2026-12-14").state,
                         market_filter_state(rows, "2026-12-14").state)

    def test_zero_close_row_makes_it_unknown(self):
        rows = sessions(60, start=100.0, step=1.0)
        rows[-1]["close"] = 0.0
        self.assertEqual(market_filter_state(rows, last_day(rows).isoformat()).state,
                         MARKET_FILTER_UNKNOWN)

    def test_empty_input_is_unknown(self):
        self.assertEqual(market_filter_state([], "2026-12-14").state, MARKET_FILTER_UNKNOWN)

    def test_normalized_rows_sorted_and_deduped(self):
        rows = normalized_rows([{"date": "2026-12-11", "close": 707.88},
                               {"date": "2026-12-10", "close": 733.78},
                               {"date": "2026-12-11", "close": 707.88}])
        self.assertEqual([r["date"] for r in rows], ["2026-12-10", "2026-12-11"])


class BlackoutTest(unittest.TestCase):
    WINDOW = BlackoutWindow(name="AET 2026", start="2026-12-07", end="2026-12-18")

    def test_window_covers_edges(self):
        self.assertTrue(self.WINDOW.covers("2026-12-07"))
        self.assertTrue(self.WINDOW.covers("2026-12-16"))
        self.assertTrue(self.WINDOW.covers("2026-12-18"))

    def test_outside_window(self):
        self.assertFalse(self.WINDOW.covers("2026-12-04"))
        self.assertFalse(self.WINDOW.covers("2026-12-19"))

    def test_state_reports_window(self):
        state = blackout_state("2026-12-14", [self.WINDOW])
        self.assertTrue(state.active)
        self.assertEqual(state.name, "AET 2026")
        self.assertEqual(state.window, "2026-12-07~2026-12-18")

    def test_no_windows_means_inactive(self):
        self.assertFalse(blackout_state("2026-12-14", []).active)

    def test_compact_date_input(self):
        self.assertTrue(self.WINDOW.covers("20261214"))


class SampleBucketTest(unittest.TestCase):
    def _rows(self, rising: bool) -> list[dict]:
        return sessions(60, start=100.0 if rising else 300.0, step=1.0 if rising else -1.0)

    def test_normal_when_filter_on_and_no_blackout(self):
        rows = self._rows(True)
        gates = build_day_gates(last_day(rows).isoformat(), rows,
                                windows=[BlackoutWindow("AET", "2026-12-07", "2026-12-18")])
        self.assertEqual(gates.market.state, MARKET_FILTER_ON)
        self.assertEqual(gates.sample_bucket, BUCKET_NORMAL)

    def test_restricted_when_filter_off(self):
        rows = self._rows(False)
        gates = build_day_gates(last_day(rows).isoformat(), rows)
        self.assertEqual(gates.sample_bucket, BUCKET_RESTRICTED)
        self.assertTrue(gates.restricted)

    def test_restricted_when_blackout_even_if_filter_unknown(self):
        gates = build_day_gates("2026-12-14", [],
                                windows=[BlackoutWindow("AET", "2026-12-07", "2026-12-18")])
        self.assertEqual(gates.market.state, MARKET_FILTER_UNKNOWN)
        self.assertEqual(gates.sample_bucket, BUCKET_RESTRICTED)

    def test_unverified_when_filter_unknown_and_no_blackout(self):
        gates = build_day_gates("2026-12-03", [])
        self.assertEqual(gates.sample_bucket, BUCKET_UNVERIFIED)

    def test_tags_are_flat_fields(self):
        rows = self._rows(True)
        tags = build_day_gates(last_day(rows).isoformat(), rows).tags()
        for key in ("market_filter", "market_close", "market_ma60", "market_sessions",
                    "blackout", "blackout_name", "blackout_window", "invalid_sample",
                    "sample_bucket"):
            self.assertIn(key, tags)
        self.assertEqual(tags["market_filter"], MARKET_FILTER_ON)
        self.assertFalse(tags["blackout"])

    def test_invalid_sample_tag(self):
        self.assertTrue(build_day_gates("2026-12-14", []).tags()["invalid_sample"])
        self.assertFalse(build_day_gates("2026-12-11", []).tags()["invalid_sample"])

    def test_daygates_defaults_are_unknown(self):
        gates = DayGates()
        self.assertEqual(gates.market.state, MARKET_FILTER_UNKNOWN)
        self.assertFalse(gates.blackout.active)


class PrevCloseSourceTest(unittest.TestCase):
    PRIMARY = [{"date": "2026-12-10", "close": 72_300},
               {"date": "2026-12-11", "close": 67_500}]     # KIS 실값
    SECONDARY = [{"date": "2026-12-10", "close": 72_300},
                 {"date": "2026-12-11", "close": 68_900}]   # 네이버

    def test_agreement_within_tolerance(self):
        check = resolve_prev_close(self.PRIMARY,
                                   [{"date": "2026-12-11", "close": 67_600}], "2026-12-14")
        self.assertEqual(check.agreement, "ok")
        self.assertEqual(check.prev_close, 67_500.0)       # 주 소스(KIS) 값
        self.assertFalse(check.conflict)
        self.assertEqual(check.cross_check, "OK")

    def test_mismatch_uses_lower_value_and_flags_conflict(self):
        """12/14 리허설 사례 — 네이버 68,900 vs 실제 67,500(2.1% 차)."""
        check = resolve_prev_close(self.PRIMARY, self.SECONDARY, "2026-12-14")
        self.assertEqual(check.agreement, "mismatch")
        self.assertTrue(check.conflict)
        self.assertTrue(check.conservative)
        self.assertEqual(check.cross_check, "MISMATCH")
        self.assertEqual(check.prev_close, 67_500.0)       # 낮은 값 = 등락률을 크게 본다
        self.assertGreater(check.diff_pct, 2.0)

    def test_mismatch_changes_the_limit_band(self):
        """보수 판정이 실제로 +10% 상한을 조여야 한다(75,500진입: 통과→차단)."""
        lenient = resolve_prev_close(self.SECONDARY, None, "2026-12-14").prev_close
        strict = resolve_prev_close(self.PRIMARY, self.SECONDARY, "2026-12-14").prev_close
        self.assertLessEqual(75_500 / lenient - 1.0, 0.10 + 1e-9)   # 네이버 기준 +9.58%
        self.assertGreater(75_500 / strict - 1.0, 0.10)             # KIS 기준 +11.85%

    def test_single_source(self):
        check = resolve_prev_close(self.PRIMARY, [], "2026-12-14")
        self.assertEqual(check.agreement, "single_source")
        self.assertEqual(check.prev_close, 67_500.0)
        self.assertFalse(check.conflict)
        self.assertEqual(check.cross_check, "SKIPPED_MISSING")

    def test_older_secondary_is_ignored_even_with_a_today_row(self):
        cross = [{"date": "20261210", "close": 72_300},
                 {"date": "20261214", "close": 67_500}]
        check = resolve_prev_close(self.PRIMARY, cross, "20261214")
        self.assertEqual(check.agreement, "single_source")
        self.assertEqual(check.prev_close, 67_500)
        record = check.to_dict()
        self.assertEqual(record["cross_check"], "SKIPPED_STALE")
        self.assertEqual(record["secondary_date"], "2026-12-10")
        self.assertEqual(record["secondary_close"], 72_300)
        self.assertFalse(check.conflict)

    def test_single_source_without_cross_check(self):
        check = resolve_prev_close(self.SECONDARY, None, "2026-12-14",
                                   primary_source="naver")
        self.assertEqual(check.agreement, "single_source")
        self.assertEqual(check.cross_check, "NOT_APPLICABLE")

    def test_newer_secondary_is_still_compared(self):
        cross = [{"date": "2026-12-12", "close": 68_900}]
        check = resolve_prev_close(self.PRIMARY, cross, "2026-12-14")
        self.assertEqual(check.agreement, "mismatch")
        self.assertEqual(check.secondary_close, 68_900)
        self.assertTrue(check.conflict)

    def test_newer_secondary_with_same_price_marks_primary_stale(self):
        cross = [{"date": "2026-12-12", "close": 67_500}]
        check = resolve_prev_close(self.PRIMARY, cross, "2026-12-14")
        self.assertEqual(check.cross_check, "PRIMARY_STALE")

    def test_secondary_only(self):
        check = resolve_prev_close([], self.SECONDARY, "2026-12-14",
                                   primary_source="kis", secondary_source="naver")
        self.assertEqual(check.agreement, "single_source")
        self.assertEqual(check.source, "naver")
        self.assertEqual(check.cross_check, "PRIMARY_MISSING")
        self.assertEqual(check.prev_close, 68_900.0)

    def test_missing_both(self):
        check = resolve_prev_close([], [], "2026-12-14")
        self.assertEqual(check.agreement, "missing")
        self.assertEqual(check.cross_check, "PRIMARY_MISSING")
        self.assertEqual(check.prev_close, 0.0)

    def test_tolerance_is_configurable(self):
        check = resolve_prev_close(self.PRIMARY, self.SECONDARY, "2026-12-14", tolerance_pct=3.0)
        self.assertEqual(check.agreement, "ok")
        self.assertEqual(check.prev_close, 67_500.0)


class InvalidSampleTest(unittest.TestCase):
    def test_20261214_is_marked_invalid_with_reason(self):
        reason = invalid_sample_reason("2026-12-14")
        self.assertTrue(reason)
        self.assertIn("68,900", reason)
        self.assertIn("67,500", reason)
        self.assertIn("68,900", INVALID_SAMPLE_DATES["2026-12-14"])

    def test_other_dates_are_valid(self):
        self.assertEqual(invalid_sample_reason("2026-12-11"), "")


class GateConfigTest(TempCase):
    def test_default_blackout_window(self):
        cfg = config_mod.load_config(None, {})
        self.assertEqual(len(cfg.blackouts), 1)
        self.assertEqual(cfg.blackouts[0].start, "2026-12-07")
        self.assertEqual(cfg.blackouts[0].end, "2026-12-18")
        self.assertEqual(cfg.gates.market_filter_window, 60)
        self.assertEqual(cfg.gates.prev_close_tolerance_pct, 0.3)

    def test_blackouts_from_file(self):
        path = self.write("c.json", '{"blackouts": [{"name": "임상", "start": "2027-01-04", '
                                    '"end": "2027-01-08", "note": "1상 결과"}]}')
        cfg = config_mod.load_config(path, {})
        self.assertEqual(len(cfg.blackouts), 1)
        self.assertEqual(cfg.blackouts[0].name, "임상")
        self.assertTrue(cfg.blackouts[0].covers("2027-01-05"))

    def test_bad_blackout_dates_rejected(self):
        for payload in ('{"blackouts": [{"name": "x", "start": "2027-1-4", "end": "2027-01-08"}]}',
                        '{"blackouts": [{"name": "x", "start": "2027-01-09", "end": "2027-01-08"}]}',
                        '{"blackouts": [{"name": "x", "start": "2027-01-04", "end": "2027-01-08",'
                        ' "color": "red"}]}',
                        '{"blackouts": {}}'):
            path = self.write("bad.json", payload)
            with self.assertRaises(config_mod.ConfigError):
                config_mod.load_config(path, {})

    def test_gate_ranges_validated(self):
        for payload in ('{"gates": {"market_filter_window": 5}}',
                        '{"gates": {"prev_close_tolerance_pct": 9}}',
                        '{"gates": {"unknown": 1}}'):
            path = self.write("bad-gate.json", payload)
            with self.assertRaises(config_mod.ConfigError):
                config_mod.load_config(path, {})


if __name__ == "__main__":
    unittest.main()
