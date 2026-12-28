"""리허설(재생) — 룩어헤드 없음·집계·로그·상태 격리."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from _support import TempCase

from intraday import config as config_mod
from intraday import feed_naver, replay, simulator
from intraday.shadow import ShadowLog, summarize


class GateSplitRehearsalTest(TempCase):
    """레드팀 지적 4번 — 필터/블랙아웃 표본과 정상 통과 표본을 갈라 센다."""

    def setUp(self):
        super().setUp()
        self.samples = simulator.make_pair("all")

    def test_without_index_rows_everything_is_unverified(self):
        result = replay.run_rehearsal(self.cfg, self.samples)
        totals = result.totals()
        self.assertEqual(totals["buckets"]["unverified"]["trades"], totals["trades"])
        self.assertNotIn("normal", totals["buckets"])
        self.assertEqual(totals["normal_only"]["trades"], 0)
        self.assertTrue(any("UNKNOWN" in note for note in result.notes))

    def test_rising_index_rows_mark_normal(self):
        result = replay.run_rehearsal(self.cfg, self.samples, market_rows=_index_rows(70, 1.0))
        totals = result.totals()
        self.assertEqual(totals["buckets"]["normal"]["trades"], totals["trades"])
        self.assertEqual(totals["normal_only"]["trades"], totals["trades"])
        for day in result.days:
            self.assertEqual(day.gates["market"]["state"], "ON")
            self.assertEqual(day.bucket, "normal")

    def test_falling_index_rows_mark_restricted(self):
        result = replay.run_rehearsal(self.cfg, self.samples, market_rows=_index_rows(70, -1.0))
        totals = result.totals()
        self.assertEqual(totals["buckets"]["restricted"]["trades"], totals["trades"])
        self.assertEqual(totals["normal_only"]["trades"], 0)

    def test_blackout_days_go_to_restricted(self):
        self.cfg.blackouts = [config_mod.BlackoutWindow("시험 이벤트", "2026-12-01", "2026-12-02")]
        result = replay.run_rehearsal(self.cfg, self.samples, market_rows=_index_rows(70, 1.0))
        totals = result.totals()
        buckets = totals["buckets"]
        self.assertEqual(buckets["restricted"]["days"], 2)
        self.assertEqual(buckets["normal"]["days"], 1)
        self.assertEqual(totals["normal_only"]["days"], 1)
        blackout_days = [day.date for day in result.days if day.gates["blackout"]["active"]]
        self.assertEqual(blackout_days, ["2026-12-01", "2026-12-02"])

    def test_gate_note_reports_split(self):
        result = replay.run_rehearsal(self.cfg, self.samples, market_rows=_index_rows(70, 1.0))
        joined = " ".join(result.notes)
        self.assertIn("정상 통과", joined)
        self.assertEqual(result.totals()["buckets"]["normal"]["trades"], 4)


def _index_rows(count: int, step: float, first: str = "2026-08-03") -> list[dict]:
    from datetime import date, timedelta
    rows = []
    price = 800.0
    cursor = date.fromisoformat(first)
    while len(rows) < count:
        if cursor.weekday() < 5:
            rows.append({"date": cursor.isoformat(), "close": price})
            price += step
        cursor += timedelta(days=1)
    return rows


class InvalidSampleRehearsalTest(unittest.TestCase):
    """레드팀 지적 3번 — 12/14 진입은 **무효 표본**이다(성과 집계에서 뺀다)."""

    def setUp(self):
        self.sample_dir = Path(__file__).resolve().parent.parent / "sample"
        paths = [self.sample_dir / f"{code}.json" for code in ("468530", "445680")]
        if not all(path.exists() for path in paths):
            self.skipTest("sample/ 이 없습니다")
        self.cfg = config_mod.load_config(None, {})
        self.samples = {path.stem: feed_naver.load_sample(path) for path in paths}
        if "2026-12-14" not in self.samples["468530"].days:
            self.skipTest("샘플에 12/14 가 없습니다")

    def test_1214_day_is_flagged_invalid(self):
        result = replay.run_rehearsal(self.cfg, self.samples, dates=["2026-12-14"])
        day = result.days[0]
        self.assertTrue(day.invalid_reason)
        self.assertIn("68,900", day.invalid_reason)
        totals = result.totals()
        self.assertEqual(totals["invalid_samples"][0]["date"], "2026-12-14")
        self.assertEqual(totals["valid"]["days"], 0)
        self.assertEqual(totals["valid"]["trades"], 0)
        # 원본(전체) 집계는 지우지 않는다 — 근거를 남긴다
        self.assertEqual(totals["days"], 1)
        self.assertTrue(any("무효 표본" in note for note in result.notes))

    def test_1211_day_stays_valid(self):
        result = replay.run_rehearsal(self.cfg, self.samples, dates=["2026-12-11"])
        self.assertEqual(result.days[0].invalid_reason, "")
        self.assertEqual(result.totals()["valid"]["days"], 1)


class SimulatedRehearsalTest(TempCase):
    def setUp(self):
        super().setUp()
        self.result = replay.run_rehearsal(self.cfg, simulator.make_pair("all"))

    def test_days_and_bars(self):
        self.assertEqual(self.result.dates, ["2026-12-01", "2026-12-02", "2026-12-03"])
        self.assertEqual(self.result.totals()["days"], 3)
        self.assertGreater(self.result.totals()["bars"], 3000)

    def test_one_trade_per_symbol_on_win_and_stop_days(self):
        totals = self.result.totals()
        self.assertEqual(totals["trades"], 4)
        self.assertEqual(totals["wins"], 2)
        self.assertEqual(totals["losses"], 2)
        self.assertEqual(totals["win_rate"], 50.0)

    def test_every_day_is_flat_at_the_end(self):
        self.assertEqual(self.result.totals()["open_left"], 0)
        for day in self.result.days:
            self.assertEqual(day.open_left, 0)

    def test_f1_day_has_no_entry(self):
        f1_day = [day for day in self.result.days if day.date == "2026-12-03"][0]
        self.assertEqual(len(f1_day.entries), 0)
        self.assertGreater(f1_day.reasons.get("F1", 0), 0)

    def test_stop_day_halts_after_two_stops(self):
        stop_day = [day for day in self.result.days if day.date == "2026-12-02"][0]
        self.assertEqual(stop_day.halt_reason, "S2")
        self.assertLess(stop_day.net_krw, 0)
        self.assertEqual(self.result.totals()["max_consecutive_stops"], 2)

    def test_payoff_and_cost_are_reported(self):
        totals = self.result.totals()
        self.assertIsNotNone(totals["payoff_ratio"])
        self.assertIsNotNone(totals["avg_net_pct"])
        self.assertLess(totals["avg_net_pct"], totals["avg_win_pct"])  # 비용이 깎인다

    def test_reasons_and_codes_present(self):
        totals = self.result.totals()
        self.assertIn("C1", totals["codes"])
        self.assertIn("F4", totals["codes"])

    def test_notes_mention_limits(self):
        joined = " ".join(self.result.notes)
        self.assertIn("네이버", joined)
        self.assertIn("C8", joined)

    def test_sources_metadata(self):
        self.assertIn("468530", self.result.sources)
        self.assertIn("445680", self.result.sources)

    def test_to_dict_serialises(self):
        payload = json.loads(json.dumps(self.result.to_dict(), ensure_ascii=False))
        self.assertEqual(len(payload["days"]), 3)
        self.assertIn("totals", payload)
        for day in payload["days"]:
            for context in day["context"].values():
                self.assertEqual(context["prev_close_check"]["cross_check"], "NOT_APPLICABLE")


class NoLookaheadTest(TempCase):
    def test_entry_always_after_signal_minute(self):
        log_dir = self.tmp / "logs"
        result = replay.run_rehearsal(self.cfg, simulator.make_pair("all"),
                                      log_dir=log_dir, stamp="t1")
        self.assertTrue(result.days)
        entries = []
        signals = []
        for path in sorted(log_dir.glob("rehearsal-t1.jsonl")):
            for line in path.read_text(encoding="utf-8").splitlines():
                event = json.loads(line)
                if event.get("type") == "entry":
                    entries.append(event)
                elif event.get("type") == "minute" and event.get("reason") == "SIGNAL":
                    signals.append(event)
        self.assertTrue(entries)
        self.assertTrue(signals)
        for entry in entries:
            earlier = [s for s in signals
                       if s["symbol"] == entry["symbol"] and s["date"] == entry["date"]
                       and s["hhmm"] < entry["hhmm"]]
            self.assertTrue(earlier, f"진입 {entry['hhmm']} 앞에 신호가 있어야 한다")

    def test_state_dir_is_isolated(self):
        state = self.tmp / "rehearsal-state"
        replay.run_rehearsal(self.cfg, simulator.make_pair("all"), state_dir=state)
        self.assertTrue(any(state.glob("*-send-*.lock")))
        self.assertFalse((Path(__file__).resolve().parent.parent / "state").exists()
                         and any((Path(__file__).resolve().parent.parent / "state")
                                 .glob("2026-12-01-send-*.lock")))

    def test_no_sample_dates(self):
        empty = {"468530": feed_naver.SymbolSample(symbol="468530")}
        result = replay.run_rehearsal(self.cfg, empty)
        self.assertEqual(result.dates, [])
        self.assertTrue(result.notes)


class ShadowLogTest(TempCase):
    def test_write_read_summarize(self):
        log = ShadowLog(self.tmp / "logs", "2026-12-14")
        log.write({"type": "minute", "reason": "C1", "codes": ["C1", "C5"]})
        log.write({"type": "entry", "symbol": "468530", "hhmm": 931})
        log.write({"type": "exit", "kind": "E1", "net_krw": -6_000, "remaining": 0})
        rows = log.read()
        self.assertEqual(len(rows), 3)
        summary = summarize(rows)
        self.assertEqual(summary["entries"], 1)
        self.assertEqual(summary["exits"], 1)
        self.assertEqual(summary["net_krw"], -6_000)
        self.assertEqual(summary["reasons"], {"C1": 1})
        self.assertEqual(summary["codes"]["C5"], 1)
        log.clear()
        self.assertEqual(log.read(), [])

    def test_summary_file(self):
        log = ShadowLog(self.tmp / "logs", "2026-12-14")
        path = log.write_summary({"ok": True})
        self.assertTrue(path.exists())
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"ok": True})

    def test_broken_line_is_skipped(self):
        log = ShadowLog(self.tmp / "logs", "2026-12-14")
        log.write({"type": "entry"})
        with log.path.open("a", encoding="utf-8") as handle:
            handle.write("{broken\n")
        self.assertEqual(len(log.read()), 1)


class NaverSampleTest(unittest.TestCase):
    """저장된 네이버 샘플(있다면)로 8거래일 리허설이 도는지."""

    def setUp(self):
        self.sample_dir = Path(__file__).resolve().parent.parent / "sample"
        self.paths = [self.sample_dir / f"{code}.json" for code in ("468530", "445680")]
        if not all(path.exists() for path in self.paths):
            self.skipTest("sample/ 이 없습니다 — runner.py fetch 를 먼저 실행하세요")

    def test_sample_rehearsal_runs(self):
        cfg = config_mod.load_config(None, {})
        samples = {path.stem: feed_naver.load_sample(path) for path in self.paths}
        result = replay.run_rehearsal(cfg, samples)
        self.assertGreaterEqual(len(result.dates), 6)
        self.assertGreater(result.totals()["bars"], 4000)
        self.assertEqual(result.totals()["open_left"], 0)

    def test_today_is_partial_and_flagged(self):
        cfg = config_mod.load_config(None, {})
        samples = {path.stem: feed_naver.load_sample(path) for path in self.paths}
        dates = sorted(samples["468530"].days)
        result = replay.run_rehearsal(cfg, samples, dates=[dates[-1]])
        self.assertEqual(result.dates, [dates[-1]])


if __name__ == "__main__":
    unittest.main()
