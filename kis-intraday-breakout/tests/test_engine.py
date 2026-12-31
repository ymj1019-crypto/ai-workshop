"""엔진 통합 — 신호→다음 분 체결, 청산, 락, 예산, 서킷 (인조 거래일 사용)."""
from __future__ import annotations

import dataclasses
import json
import unittest

from _support import TempCase

from intraday import simulator
from intraday.bars1m import Bar
from intraday.engine import DayContext, Engine, PendingEntry, SymbolRuntime
from intraday.entry import EntryDecision
from intraday.exit_rules import Position
from intraday.feed_naver import daily_stats
from intraday.gates import build_day_gates
from intraday.limits import CircuitBreaker
from intraday.sleeve import compute_budget, lock_key
from intraday.state import Store

DAY_WIN = "2026-12-01"
DAY_STOP = "2026-12-02"
DAY_F1 = "2026-12-03"


def context_for(sample, date: str) -> DayContext:
    stats = daily_stats(sample.daily, date)
    day_open = next((float(row["open"]) for row in sample.daily if row["date"] == date), 0.0)
    return DayContext(symbol=sample.symbol, date=date, prev_close=stats.prev_close,
                      prev_high=stats.prev_high, avg_volume_20=stats.avg_volume_20,
                      avg_turnover_20=stats.avg_turnover_20, ma5=stats.ma5, day_open=day_open)


def run_day(cfg, sample, date, store, *, bars=None, pre_locked=False):
    engine = Engine(cfg, store, circuit=CircuitBreaker(day=date), day=date, lock_dir=store.dir)
    engine.start_day(date, {sample.symbol: context_for(sample, date)})
    if pre_locked:
        store.acquire_lock(date, f"send-{sample.symbol}")
    events: list[dict] = []
    for bar in (bars if bars is not None else sample.bars(date)):
        events.extend(engine.on_bar(sample.symbol, bar))
    events.extend(engine.finish_day())
    return engine, events


def kinds(events, kind):
    return [event for event in events if event.get("type") == kind]


class EntryFlowTest(TempCase):
    def setUp(self):
        super().setUp()
        self.sample = simulator.make_sample("win")
        self.store = Store(self.cfg.state_path).ensure()

    def test_entry_fills_next_minute(self):
        engine, events = run_day(self.cfg, self.sample, DAY_WIN, self.store)
        entries = kinds(events, "entry")
        signals = [e for e in kinds(events, "minute") if e.get("reason") == "SIGNAL"]
        self.assertEqual(len(entries), 1)
        self.assertTrue(signals)
        self.assertGreater(entries[0]["hhmm"], signals[0]["hhmm"])
        self.assertEqual(entries[0]["symbol"], "468530")
        self.assertTrue(entries[0]["shadow"])

    def test_entry_writes_journal_and_lock(self):
        engine, events = run_day(self.cfg, self.sample, DAY_WIN, self.store)
        rows = self.store.read_orders(DAY_WIN)
        buys = [row for row in rows if row.get("side") == "buy"]
        self.assertEqual(len(buys), 1)
        self.assertEqual(buys[0]["state"], "filled")
        self.assertTrue(buys[0]["dry_run"])
        self.assertTrue((self.store.dir / f"{DAY_WIN}-send-468530.lock").exists())

    def test_full_lifecycle_closes_position(self):
        engine, events = run_day(self.cfg, self.sample, DAY_WIN, self.store)
        exits = kinds(events, "exit")
        self.assertGreaterEqual(len(exits), 2)
        self.assertEqual([e["kind"] for e in exits[:2]], ["E4", "E5"])
        self.assertEqual(engine.open_positions(), {})
        self.assertFalse(self.store.position_path("468530").exists())
        self.assertEqual(len(engine.trades), 1)
        self.assertGreater(engine.trades[0]["net_krw"], 0)
        self.assertGreater(engine.circuit.realized_krw, 0)

    def test_e4_sells_half(self):
        engine, events = run_day(self.cfg, self.sample, DAY_WIN, self.store)
        first_exit = kinds(events, "exit")[0]
        entry = kinds(events, "entry")[0]
        self.assertEqual(first_exit["qty"], entry["qty"] // 2)
        self.assertEqual(first_exit["kind"], "E4")


class SimultaneousSignalCapTest(TempCase):
    """같은 분에 여러 종목 신호가 나도 체결 직전 예산을 다시 봐 합산 캡을 지킨다."""

    SYMBOLS = ("468530", "445680", "034020")

    def _fill_all(self, qty=40, limit=10_000):
        store = Store(self.cfg.state_path).ensure()
        engine = Engine(self.cfg, store, circuit=CircuitBreaker(day=DAY_WIN), day=DAY_WIN,
                        lock_dir=store.dir)
        for symbol in self.SYMBOLS:       # 셋 다 체결 전이라 각자 40만 예산을 받는다
            budget = compute_budget(self.cfg, symbol, DAY_WIN, store)
            self.assertEqual(budget.budget_krw, 400_000)
            decision = EntryDecision(symbol=symbol, hhmm=1000, price=float(limit), ok=True,
                                     breakout_kind="B1", breakout_ref=float(limit),
                                     limit_price=limit)
            engine.pending[symbol] = PendingEntry(decision=decision, qty=qty, limit_price=limit,
                                                  budget=budget, lock_key_used=lock_key(symbol))
        events = []
        for symbol in self.SYMBOLS:
            bar = Bar(hhmm=1001, open=limit, high=limit, low=limit, close=limit, volume=1_000)
            engine._try_fill(symbol, SymbolRuntime(), bar, events)
        return store, engine, events

    def test_third_fill_is_blocked_at_total_cap(self):
        store, engine, events = self._fill_all()
        self.assertEqual(store.daily_totals(DAY_WIN).amount_krw, 800_000)
        self.assertEqual([e["symbol"] for e in kinds(events, "entry")], list(self.SYMBOLS[:2]))
        blocked = kinds(events, "cap_blocked")
        self.assertEqual([e["symbol"] for e in blocked], ["034020"])
        self.assertEqual(blocked[0]["budget"]["total_left"], 0)
        # 막힌 종목은 락·포지션·진입 횟수를 남기지 않는다
        self.assertFalse((store.dir / f"{DAY_WIN}-send-034020.lock").exists())
        self.assertNotIn("034020", engine.positions)
        self.assertEqual(engine.circuit.entries, 2)

    def test_all_fill_when_total_fits(self):
        store, _, events = self._fill_all(qty=20)
        self.assertEqual(len(kinds(events, "entry")), 3)
        self.assertEqual(kinds(events, "cap_blocked"), [])
        self.assertEqual(store.daily_totals(DAY_WIN).amount_krw, 600_000)


class StopFlowTest(TempCase):
    def setUp(self):
        super().setUp()
        self.sample = simulator.make_sample("stop")
        self.store = Store(self.cfg.state_path).ensure()

    def test_stop_closes_and_counts(self):
        engine, events = run_day(self.cfg, self.sample, DAY_STOP, self.store)
        self.assertEqual(len(kinds(events, "entry")), 1)
        exits = kinds(events, "exit")
        self.assertEqual(len(exits), 1)
        self.assertEqual(exits[0]["kind"], "E1")
        self.assertLess(exits[0]["pnl_pct"], -1.2)
        self.assertEqual(engine.circuit.stops, 1)
        self.assertEqual(engine.circuit.consecutive_stops, 1)
        self.assertLess(engine.circuit.realized_krw, 0)


class F1DayTest(TempCase):
    def setUp(self):
        super().setUp()
        self.sample = simulator.make_sample("f1")
        self.store = Store(self.cfg.state_path).ensure()

    def test_no_entry_when_change_over_ten_percent(self):
        engine, events = run_day(self.cfg, self.sample, DAY_F1, self.store)
        self.assertEqual(kinds(events, "entry"), [])
        minutes = kinds(events, "minute")
        self.assertTrue(minutes)
        self.assertTrue(all("F1" in (event.get("codes") or []) for event in minutes))


class F1PermanentBanTest(TempCase):
    """레드팀 지적 2번 — 한 번 +10% 를 넘으면 그 종목은 **그날 영구 금지**.

    예전에는 `_maybe_pend` 가 `runtime.permanent_ban = True` 만 세우고 아무도 읽지 않아서,
    가격이 내려와 등락률이 +10% 아래로 돌아오면 재진입이 열렸다.
    """

    def setUp(self):
        super().setUp()
        self.store = Store(self.cfg.state_path).ensure()
        self.f1_sample = simulator.make_sample("f1")
        self.win_sample = simulator.make_sample("win")

    def test_ban_is_recorded_once_and_persisted(self):
        engine, events = run_day(self.cfg, self.f1_sample, DAY_F1, self.store)
        self.assertEqual(kinds(events, "entry"), [])
        bans = [e for e in events if e.get("type") == "f1_ban"]
        self.assertEqual(len(bans), 1)                       # 첫 초과 시점 한 번만
        self.assertGreater(bans[0]["change_pct"], 10.0)
        self.assertEqual(engine.bans["468530"]["reason"], "F1")
        stored = json.loads(self.store.ban_path(DAY_F1).read_text(encoding="utf-8"))
        self.assertIn("468530", stored)

    def test_ban_survives_restart_and_blocks_later_setup(self):
        run_day(self.cfg, self.f1_sample, DAY_F1, self.store)      # 1회차: +10% 기록
        # 2회차(프로세스 재시작을 흉내): 같은 날, 이번에는 진입 조건이 서는 봉 흐름
        win_bars = self.win_sample.bars(DAY_WIN)
        engine, events = run_day(self.cfg, self.win_sample, DAY_F1, self.store, bars=win_bars)
        self.assertEqual(kinds(events, "entry"), [])
        self.assertTrue(engine.bans)
        minutes = kinds(events, "minute")
        self.assertTrue(minutes)
        self.assertTrue(all("F1" in (event.get("codes") or []) for event in minutes))
        # 같은 봉 흐름에서 금지 기록만 지우면 진입이 실제로 난다 = 막은 것은 F1
        self.store.ban_path(DAY_F1).unlink()
        engine2, events2 = run_day(self.cfg, self.win_sample, DAY_F1, self.store, bars=win_bars)
        self.assertEqual(len(kinds(events2, "entry")), 1)
        self.assertFalse(engine2.bans)

    def test_ban_recorded_while_position_is_open(self):
        """포지션 보유 중에도 감시한다 — 청산 후 재진입이 열리지 않게."""
        bars = [bar for bar in self.win_sample.bars(DAY_WIN) if bar.hhmm <= 936]
        engine = Engine(self.cfg, self.store, circuit=CircuitBreaker(day=DAY_WIN),
                        day=DAY_WIN, lock_dir=self.store.dir)
        engine.start_day(DAY_WIN, {"468530": context_for(self.win_sample, DAY_WIN)})
        events: list[dict] = []
        for bar in bars:
            events.extend(engine.on_bar("468530", bar))
        self.assertTrue(engine.open_positions(), "09:36 까지는 보유 중이어야 한다")
        spike = Bar(hhmm=937, open=75_600.0, high=78_500.0, low=75_600.0, close=76_500.0,
                    volume=500, cum_volume=bars[-1].cum_volume + 500)
        events.extend(engine.on_bar("468530", spike))
        self.assertIn("468530", engine.bans)
        self.assertEqual([e for e in events if e.get("type") == "f1_ban"][0]["hhmm"], 937)
        self.assertTrue(self.store.ban_path(DAY_WIN).exists())


class PrevCloseConflictTest(TempCase):
    """레드팀 지적 3번 — 전일 종가 소스 불일치는 보수 판정으로 진입을 막는다(`D1`)."""

    def setUp(self):
        super().setUp()
        self.store = Store(self.cfg.state_path).ensure()
        self.sample = simulator.make_sample("win")

    def test_conflict_blocks_entry(self):
        context = dataclasses.replace(context_for(self.sample, DAY_WIN),
                                      prev_close_conflict=True,
                                      prev_close_agreement="mismatch",
                                      prev_close_alt=71_800.0)
        engine = Engine(self.cfg, self.store, circuit=CircuitBreaker(day=DAY_WIN),
                        day=DAY_WIN, lock_dir=self.store.dir)
        engine.start_day(DAY_WIN, {"468530": context})
        events: list[dict] = []
        for bar in self.sample.bars(DAY_WIN):
            events.extend(engine.on_bar("468530", bar))
        self.assertEqual(kinds(events, "entry"), [])
        minutes = kinds(events, "minute")
        self.assertTrue(any("D1" in (event.get("codes") or []) for event in minutes))
        self.assertTrue(all("D1" in (event.get("codes") or []) for event in minutes))

    def test_no_conflict_enters_normally(self):
        context = dataclasses.replace(context_for(self.sample, DAY_WIN),
                                      prev_close_agreement="ok", prev_close_source="kis")
        engine = Engine(self.cfg, self.store, circuit=CircuitBreaker(day=DAY_WIN),
                        day=DAY_WIN, lock_dir=self.store.dir)
        engine.start_day(DAY_WIN, {"468530": context})
        events: list[dict] = []
        for bar in self.sample.bars(DAY_WIN):
            events.extend(engine.on_bar("468530", bar))
        self.assertEqual(len(kinds(events, "entry")), 1)


class GateTagTest(TempCase):
    '''레드팀 지적 4번 — 진입·섀도 이벤트에 게이트 상태가 명시적 필드로 붙는다.'''

    def setUp(self):
        super().setUp()
        self.store = Store(self.cfg.state_path).ensure()
        self.sample = simulator.make_sample("win")

    def test_events_carry_gate_tags(self):
        gates = build_day_gates(DAY_WIN, [], windows=[])
        context = dataclasses.replace(context_for(self.sample, DAY_WIN), gates=gates)
        engine = Engine(self.cfg, self.store, circuit=CircuitBreaker(day=DAY_WIN),
                        day=DAY_WIN, lock_dir=self.store.dir)
        engine.start_day(DAY_WIN, {"468530": context})
        events: list[dict] = []
        for bar in self.sample.bars(DAY_WIN):
            events.extend(engine.on_bar("468530", bar))
        for kind in ("minute", "entry", "exit"):
            tagged = kinds(events, kind)
            self.assertTrue(tagged, kind)
            for event in tagged:
                self.assertEqual(event["market_filter"], "UNKNOWN")
                self.assertFalse(event["blackout"])
                self.assertEqual(event["sample_bucket"], "unverified")


class FillAndLockTest(TempCase):
    def setUp(self):
        super().setUp()
        self.sample = simulator.make_sample("win")
        self.store = Store(self.cfg.state_path).ensure()

    def test_no_fill_when_price_jumps_above_limit(self):
        bars = [bar for bar in self.sample.bars(DAY_WIN) if bar.hhmm <= 923]
        index = next(i for i, bar in enumerate(bars) if bar.hhmm == 923)
        bars[index] = type(bars[index])(hhmm=923, open=bars[index].open, high=74_500.0,
                                       low=74_500.0, close=74_500.0,
                                       volume=bars[index].volume)
        engine, events = run_day(self.cfg, self.sample, DAY_WIN, self.store, bars=bars)
        self.assertEqual(kinds(events, "entry"), [])
        no_fill = kinds(events, "no_fill")
        self.assertTrue(no_fill)
        self.assertLessEqual(no_fill[0]["limit_price"], 74_500)

    def test_preexisting_lock_blocks_entry(self):
        engine, events = run_day(self.cfg, self.sample, DAY_WIN, self.store, pre_locked=True)
        self.assertEqual(kinds(events, "entry"), [])
        self.assertTrue(kinds(events, "lock_blocked"))
        self.assertEqual(engine.circuit.lock_blocks, 1)
        self.assertEqual(engine.circuit.entries, 0)

    def test_strict_unknown_swing_exposure_blocks_entry(self):
        # swing-state 디렉터리가 없는 상태(노출 불명)에서 기본값(strict=True)이면 진입이 보류된다
        self.cfg.swing_state_path.rmdir()
        self.assertTrue(self.cfg.swing_exposure_strict)
        self.assertFalse(self.cfg.swing_state_path.exists())
        engine, events = run_day(self.cfg, self.sample, DAY_WIN, self.store)
        self.assertEqual(kinds(events, "entry"), [])
        minute = [event for event in kinds(events, "minute") if event.get("reason") == "CAP"]
        self.assertTrue(minute)
        self.assertTrue(minute[0]["budget"]["blocked"])
        self.assertEqual(minute[0]["budget"]["blocked_reason"], "swing_exposure_unknown")
        self.assertFalse(engine.exposure.ok)

    def test_budget_consumed_by_swing_blocks_entry(self):
        swing = self.cfg.swing_state_path
        swing.mkdir(parents=True, exist_ok=True)
        (swing / "position-468530.json").write_text(json.dumps({
            "symbol": "468530", "qty": 6, "avg_price": 69_000}), encoding="utf-8")
        engine, events = run_day(self.cfg, self.sample, DAY_WIN, self.store)
        self.assertEqual(kinds(events, "entry"), [])
        self.assertTrue(any(event.get("reason") == "CAP" for event in kinds(events, "minute")))

    def test_resume_skips_processed_bars(self):
        # 진행 파일을 쓰는 watch 경로가 아니라 엔진 단독이므로, 중복 봉만 거부되는지 본다
        engine = Engine(self.cfg, self.store, circuit=CircuitBreaker(day=DAY_WIN),
                        day=DAY_WIN, lock_dir=self.store.dir)
        engine.start_day(DAY_WIN, {"468530": context_for(self.sample, DAY_WIN)})
        bar = self.sample.bars(DAY_WIN)[0]
        engine.on_bar("468530", bar)
        with self.assertRaises(ValueError):
            engine.on_bar("468530", bar)

    def test_position_file_is_readable_as_intraday_position(self):
        run_day(self.cfg, self.sample, DAY_WIN, self.store)
        # 청산 뒤에는 남지 않는다. 중간 상태를 직접 만들어 형식을 확인한다.
        payload = {"symbol": "468530", "entry_date": DAY_WIN, "qty": 5, "remaining_qty": 3,
                   "entry_price": 73_000, "entry_hhmm": 930, "avg_price": 73_000,
                   "breakout_ref": 72_800, "stop_price": 72_124, "highest_close": 73_000}
        self.store.position_path("468530").write_text(json.dumps(payload), encoding="utf-8")
        loaded = self.store.load_position("468530")
        self.assertIsInstance(loaded, Position)
        self.assertEqual(loaded.remaining_qty, 3)

    def test_duplicate_entry_prevented_same_symbol(self):
        engine, events = run_day(self.cfg, self.sample, DAY_WIN, self.store)
        self.assertEqual(len(kinds(events, "entry")), 1)


if __name__ == "__main__":
    unittest.main()
