"""Top-1 집중 vs Top-2 균등 vs Top-3 균등 — 배분 검증 모듈 테스트.

실데이터 스냅샷(`sample/topn-20261224/`)에 대한 수치 고정 테스트와, 합성(시뮬레이터)
시나리오로 슬롯 경합·순위·룩어헤드 차단을 검사하는 테스트를 나눠 둔다. 합성 표본은
**테스트 전용**이며 보고서 성과로 쓰지 않는다.
"""
from __future__ import annotations

import copy
import unittest
from pathlib import Path

from _support import TempCase

from intraday import config as config_mod
from intraday import simulator
from intraday import topn_validation as tv
from intraday.bars1m import Bar

TRACK_DIR = Path(__file__).resolve().parent.parent
SNAPSHOT_DIR = TRACK_DIR / "sample" / "topn-20261224"
SAMPLE_DIR = TRACK_DIR / "sample"
SNAPSHOT_READY = (SNAPSHOT_DIR / "snapshot.json").exists()


class CapitalBasisTest(unittest.TestCase):
    def test_reference_seed_allocations(self):
        basis = tv.BASES[0]
        self.assertEqual(basis.key, "reference_500k")
        self.assertEqual(basis.alloc_for(1), 500_000)
        self.assertEqual(basis.alloc_for(2), 250_000)
        self.assertEqual(basis.alloc_for(3), 166_666)
        self.assertLessEqual(basis.alloc_for(3) * 3, basis.seed_krw)

    def test_safety_line_allocations(self):
        basis = tv.BASES[1]
        self.assertEqual(basis.key, "safety_800k")
        self.assertEqual(basis.alloc_for(1), 400_000)       # 종목당 40만 상한
        self.assertEqual(basis.alloc_for(2), 400_000)
        self.assertEqual(basis.alloc_for(3), 266_666)       # 80만 / 3
        self.assertLessEqual(basis.alloc_for(3) * 3, 800_000)


@unittest.skipUnless(SNAPSHOT_READY, "공개 스냅샷 sample/topn-20261224/ 이 없습니다")
class SnapshotIntegrityTest(unittest.TestCase):
    def test_public_three_symbols_seven_days_snapshot(self):
        samples, index_rows, meta = tv.load_snapshot(SNAPSHOT_DIR)
        self.assertEqual(sorted(samples), ["034020", "445680", "468530"])
        self.assertEqual(meta["dates"], ["2026-12-16", "2026-12-17", "2026-12-18",
                                         "2026-12-21", "2026-12-22", "2026-12-23",
                                         "2026-12-24"])
        self.assertEqual(meta["kis_calls"], 0)
        self.assertGreater(len(index_rows), 60)
        for code, sample in samples.items():
            self.assertEqual(len(sample.days), 7)
            self.assertIn("yahoo", sample.source.lower())
            verification = meta["verification"]["by_symbol"][code]["close_1530_vs_yahoo"]
            self.assertEqual(verification["exact"], verification["checked"])
            self.assertEqual(verification["checked"], 7)
        # 네이버 일봉 종가(시간외 혼입)와 다른 날이 0.3% 초과로 여럿 있었다 — 기록돼 있어야 한다.
        self.assertGreaterEqual(meta["verification"]["naver_daily_vs_regular"]["over_0_3pct"], 1)


@unittest.skipUnless(SNAPSHOT_READY, "공개 스냅샷 sample/topn-20261224/ 이 없습니다")
class SnapshotRunTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = config_mod.load_config(None, {})
        cls.samples, cls.index_rows, cls.meta = tv.load_snapshot(SNAPSHOT_DIR)
        cls.result = tv.run_validation(
            cls.cfg, cls.samples, cls.index_rows,
            index_source=str(SNAPSHOT_DIR / "KQ11.json"))

    def _run(self, basis: str, policy: str, cost_pct: float) -> dict:
        for run in self.result["runs"]:
            if run["basis"] == basis and run["policy"] == policy \
                    and abs(run["cost_pct"] - cost_pct) < 1e-9:
                return run
        raise AssertionError(f"run 없음: {basis}/{policy}/{cost_pct}")

    def test_universe_and_coverage(self):
        self.assertEqual(self.result["days"], 7)
        self.assertEqual([item["symbol"] for item in self.result["symbols"]],
                         ["034020", "445680", "468530"])
        self.assertEqual(len(self.result["runs"]), 2 * 3 * 3)

    def test_six_trades_four_wins_and_no_slot_competition(self):
        run = self._run("reference_500k", "top1", 0.35)
        self.assertEqual(run["totals"]["trades"], 6)
        self.assertEqual(run["totals"]["wins"], 4)
        self.assertEqual(run["totals"]["win_rate_pct"], 66.7)
        self.assertEqual(run["counts"]["skipped_slot_full"], 0)   # 같은 분 경합 없음
        self.assertEqual(run["counts"]["open_left"], 0)
        # 세 정책 모두 같은 거래 집합(일자·종목·신호/진입 시각) — 배분 크기만 다르다.
        # (청산 시각·종류는 정수주 반올림 때문에 달라질 수 있다: 예 Top-3 1주는 E4 절반이 전량)
        signatures = []
        for policy in ("top1", "top2", "top3"):
            current = self._run("reference_500k", policy, 0.35)
            signatures.append([(t["date"], t["symbol"], t["signal_hhmm"], t["entry_hhmm"])
                               for t in current["trades"]])
        self.assertEqual(signatures[0], signatures[1])
        self.assertEqual(signatures[0], signatures[2])

    def test_trade_list_matches_production_rules(self):
        run = self._run("reference_500k", "top1", 0.35)
        rows = [(t["date"], t["symbol"], t["entry_hhmm"], t["exit_hhmm"], t["qty"])
                for t in run["trades"]]
        self.assertEqual(rows, [
            ("2026-12-18", "468530", 936, 1143, 6),
            ("2026-12-21", "445680", 916, 917, 10),
            ("2026-12-21", "468530", 1026, 1041, 5),
            ("2026-12-22", "445680", 1001, 1020, 8),
            ("2026-12-22", "445680", 1031, 1035, 8),
            ("2026-12-23", "034020", 923, 941, 9),
        ])
        for trade in run["trades"]:
            self.assertLess(trade["signal_hhmm"], trade["entry_hhmm"])  # 신호 다음 분 체결

    def test_cost_monotonic(self):
        for basis in ("reference_500k", "safety_800k"):
            for policy in ("top1", "top2", "top3"):
                nets = [self._run(basis, policy, cost)["totals"]["net_krw"]
                        for cost in (0.21, 0.35, 0.50)]
                self.assertGreaterEqual(nets[0], nets[1])
                self.assertGreaterEqual(nets[1], nets[2])

    def test_final_balance_and_return_consistency(self):
        for run in self.result["runs"]:
            totals = run["totals"]
            self.assertAlmostEqual(totals["final_balance_krw"],
                                   run["seed_krw"] + totals["net_krw"], delta=1.0)
            self.assertAlmostEqual(totals["return_pct"],
                                   totals["net_krw"] / run["seed_krw"] * 100.0, delta=0.01)
            self.assertGreaterEqual(totals["mdd_krw"], 0.0)
            self.assertGreaterEqual(totals["mdd_pct"], 0.0)

    def test_normal_only_is_single_day(self):
        run = self._run("reference_500k", "top1", 0.35)
        normal = run["totals"]["normal_only"]
        self.assertEqual(normal["trades"], 2)
        for trade in run["trades"]:
            if trade["day_bucket"] == "normal" and trade["sample_bucket"] == "normal":
                self.assertEqual(trade["date"], "2026-12-22")
                self.assertEqual(trade["symbol"], "445680")
        # KOSPI 034020 은 시장 필터 NOT_APPLICABLE → unverified 라 normal_only 에 안 들어간다
        self.assertEqual(run["totals"]["normal_only"]["trades"], 2)

    def test_sample_limitations_are_explicit(self):
        lim = self.result["limitations"]
        self.assertTrue(lim["under_20_days"])
        self.assertEqual(lim["symbol_count"], 3)
        self.assertTrue(lim["top3_is_all_symbols"])
        joined = " ".join(lim["notes"])
        self.assertIn("20거래일 미만", joined)
        self.assertIn("Top-3", joined)
        self.assertIn("기계적 배분", joined)

    def test_safety_top1_equals_top2_because_no_overlap(self):
        top1 = self._run("safety_800k", "top1", 0.35)["totals"]
        top2 = self._run("safety_800k", "top2", 0.35)["totals"]
        self.assertEqual(top1["trades"], top2["trades"])
        self.assertEqual(top1["net_krw"], top2["net_krw"])
        self.assertEqual(top1["mdd_krw"], top2["mdd_krw"])

    def test_gate_tags_per_day(self):
        run = self._run("reference_500k", "top1", 0.35)
        by_date = {day["date"]: day for day in run["daily"]}
        self.assertEqual(by_date["2026-12-22"]["sample_bucket"], "normal")
        self.assertEqual(by_date["2026-12-22"]["market_filter"], "ON")
        self.assertEqual(by_date["2026-12-16"]["sample_bucket"], "restricted")
        self.assertTrue(by_date["2026-12-16"]["blackout"])
        self.assertEqual(by_date["2026-12-21"]["market_filter"], "OFF")
        self.assertEqual(by_date["2026-12-21"]["symbol_buckets"]["034020"], "unverified")


@unittest.skipUnless(SNAPSHOT_READY, "공개 스냅샷 sample/topn-20261224/ 이 없습니다")
class LookaheadGuardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = config_mod.load_config(None, {})
        cls.samples, cls.index_rows, _meta = tv.load_snapshot(SNAPSHOT_DIR)

    def test_future_days_do_not_change_earlier_day(self):
        short = tv.simulate_policy(self.cfg, self.samples, self.index_rows,
                                   basis=tv.BASES[1], policy="top2", cost_pct=0.35,
                                   dates=["2026-12-18"])
        longer = tv.simulate_policy(self.cfg, self.samples, self.index_rows,
                                    basis=tv.BASES[1], policy="top2", cost_pct=0.35,
                                    dates=["2026-12-18", "2026-12-21"])
        keys = ("date", "symbol", "entry_hhmm", "exit_hhmm", "qty", "net_krw")
        self.assertEqual([tuple(t[k] for k in keys) for t in short["trades"]],
                         [tuple(t[k] for k in keys) for t in longer["trades"]
                          if t["date"] == "2026-12-18"])

    def test_mutating_bars_after_entry_does_not_change_entry_or_signal(self):
        """신호(09:35)와 체결(09:36) 이후의 봉을 1.5배로 바꿔도 그 신호·체결은 같아야 한다."""
        mutated = copy.deepcopy(self.samples)
        date = "2026-12-18"
        for code, sample in mutated.items():
            bars = sample.days.get(date) or []
            sample.days[date] = [
                Bar(hhmm=b.hhmm, open=b.open, high=b.high, low=b.low, close=b.close,
                    volume=b.volume, cum_volume=b.cum_volume)
                if int(b.hhmm) <= 936 else
                Bar(hhmm=b.hhmm, open=b.open * 1.5, high=b.high * 1.5, low=b.low * 1.5,
                    close=b.close * 1.5, volume=b.volume, cum_volume=b.cum_volume)
                for b in bars]
        base_run = tv.simulate_policy(self.cfg, self.samples, self.index_rows,
                                      basis=tv.BASES[1], policy="top2", cost_pct=0.35,
                                      dates=[date])
        mut_run = tv.simulate_policy(self.cfg, mutated, self.index_rows,
                                     basis=tv.BASES[1], policy="top2", cost_pct=0.35,
                                     dates=[date])
        base_signals = [s for s in base_run["daily"][0]["signals"] if s["hhmm"] <= 936]
        mut_signals = [s for s in mut_run["daily"][0]["signals"] if s["hhmm"] <= 936]
        self.assertEqual(base_signals, mut_signals)
        base_trade = base_run["trades"][0]
        mut_trade = mut_run["trades"][0]
        self.assertEqual((base_trade["entry_hhmm"], base_trade["entry_price"],
                          base_trade["qty"]), (mut_trade["entry_hhmm"],
                                               mut_trade["entry_price"], mut_trade["qty"]))

    def test_day_open_uses_daily_open_only(self):
        sample = copy.deepcopy(self.samples["468530"])
        date = "2026-12-18"
        for row in sample.daily:
            if row["date"] == date:
                row["open"] = 12_345.0
                row["close"] = 999_999.0
                row["high"] = 999_999.0
                row["low"] = 1.0
        bars = sample.bars(date)
        self.assertEqual(tv._day_open(sample, date, bars), 12_345.0)
        # 전일 통계(전일 종가·5일선 등)는 당일 행을 쓰지 않는다
        stats = tv.daily_stats(sample.daily, date)
        original = tv.daily_stats(self.samples["468530"].daily, date)
        self.assertEqual(stats.prev_close, original.prev_close)
        self.assertEqual(stats.ma5, original.ma5)


class SlotCompetitionSyntheticTest(TempCase):
    """합성 시나리오(시뮬레이터) — 슬롯 N개와 같은 분 순위 규칙만 검증한다(성과 아님)."""

    def _three_win_samples(self, boost: str | None = None):
        out = {}
        for code in ("034020", "445680", "468530"):
            sample = simulator.make_sample("win", symbol=code)
            if code == boost:
                for date, bars in sample.days.items():
                    sample.days[date] = [
                        Bar(hhmm=b.hhmm, open=b.open, high=b.high, low=b.low, close=b.close,
                            volume=b.volume * 2, cum_volume=b.cum_volume * 2) for b in bars]
            out[code] = sample
        return out

    def test_slots_cap_same_minute_signals(self):
        samples = self._three_win_samples()
        runs = {policy: tv.simulate_policy(self.cfg, samples, [], basis=tv.BASES[0],
                                           policy=policy, cost_pct=0.35)
                for policy in ("top1", "top2", "top3")}
        self.assertEqual([len(runs[p]["trades"]) for p in ("top1", "top2", "top3")],
                         [1, 2, 3])
        # 슬롯이 꽉 찬 동안 같은 신호가 매분 다시 나와 거절 횟수가 누적된다(top1 6 · top2 3 · top3 0).
        self.assertEqual([runs[p]["counts"]["skipped_slot_full"]
                          for p in ("top1", "top2", "top3")], [6, 3, 0])
        # 점수가 같으면 종목코드 오름차순
        self.assertEqual([t["symbol"] for t in runs["top1"]["trades"]], ["034020"])
        self.assertEqual([t["symbol"] for t in runs["top2"]["trades"]],
                         ["034020", "445680"])
        self.assertEqual(runs["top1"]["alloc_krw"], 500_000)
        self.assertEqual(runs["top2"]["alloc_krw"], 250_000)
        self.assertEqual(runs["top3"]["alloc_krw"], 166_666)

    def test_rank_prefers_higher_rvol_at_signal_bar(self):
        samples = self._three_win_samples(boost="468530")
        run = tv.simulate_policy(self.cfg, samples, [], basis=tv.BASES[0],
                                 policy="top1", cost_pct=0.35)
        self.assertEqual(len(run["trades"]), 1)
        self.assertEqual(run["trades"][0]["symbol"], "468530")
        top = run["daily"][0]["signals"][0]
        self.assertGreater(top["rvol"], 3.0)

    def test_cost_formula_gross_minus_cost(self):
        samples = self._three_win_samples()
        run = tv.simulate_policy(self.cfg, samples, [], basis=tv.BASES[0],
                                 policy="top1", cost_pct=0.35)
        trade = run["trades"][0]
        entry, qty = trade["entry_price"], trade["qty"]
        self.assertAlmostEqual(trade["net_krw"], trade["gross_krw"] - trade["cost_krw"],
                               delta=0.05)
        self.assertGreater(trade["cost_krw"], 0.0)
        # 왕복 비용 = (진입가 + 청산가) × 수량 × (비용률/2) 의 합 — 다리별 합과 일치해야 한다.
        round_trip = trade["cost_krw"] / ((entry + trade["avg_exit_price"]) * qty)
        self.assertAlmostEqual(round_trip, 0.35 / 100.0 / 2.0, delta=0.0005)
        self.assertAlmostEqual(trade["net_pct"],
                               trade["net_krw"] / (entry * qty) * 100.0, delta=0.01)
        self.assertGreaterEqual(run["totals"]["mdd_krw"], 0.0)
        self.assertTrue(trade["kinds"])


@unittest.skipUnless(SNAPSHOT_READY, "공개 스냅샷 sample/topn-20261224/ 이 없습니다")
class LegacySampleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = config_mod.load_config(None, {})
        snapshot, cls.index_rows, _ = tv.load_snapshot(SNAPSHOT_DIR)
        cls.legacy = tv.make_legacy_samples(snapshot, SAMPLE_DIR)

    def test_legacy_has_two_symbols(self):
        self.assertEqual(sorted(self.legacy), ["445680", "468530"])
        for sample in self.legacy.values():
            self.assertEqual(len(sample.days), 7)

    def test_1214_is_invalid_and_blocked_by_f1_with_verified_daily(self):
        run = tv.simulate_policy(self.cfg, self.legacy, self.index_rows,
                                 basis=tv.BASES[1], policy="top2", cost_pct=0.35,
                                 dates=["2026-12-14"])
        day = run["daily"][0]
        self.assertTrue(day["invalid_reason"])
        self.assertEqual(run["totals"]["trades"], 0)     # 실제 전일 종가 기준 F1(+11.85%)

    def test_1211_has_single_trade(self):
        run = tv.simulate_policy(self.cfg, self.legacy, self.index_rows,
                                 basis=tv.BASES[1], policy="top2", cost_pct=0.35,
                                 dates=["2026-12-11"])
        self.assertEqual(run["totals"]["trades"], 1)
        self.assertEqual(run["trades"][0]["symbol"], "468530")
        self.assertEqual(run["trades"][0]["entry_hhmm"], 932)

    def test_legacy_validation_without_top3(self):
        result = tv.run_validation(self.cfg, self.legacy, self.index_rows,
                                   cost_levels_pct=(0.35,), policies=("top1", "top2"),
                                   index_source="x")
        self.assertEqual(len(result["runs"]), 2 * 2)
        self.assertFalse(result["limitations"]["top3_comparable"])
        self.assertTrue(any("Top-3 비교 불가" in note for note in result["limitations"]["notes"]))


if __name__ == "__main__":
    unittest.main()
