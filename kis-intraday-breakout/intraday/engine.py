"""장중 판정 엔진 — 봉 하나가 들어올 때마다 ① 보유 청산 ② 신규 진입을 차례로 본다.

리허설(`replay.py`)과 실시간 섀도(`runner.py watch`)가 **같은 엔진**을 쓴다. 그래야 "리허설에서
돈 규칙"과 "오늘 도는 규칙"이 갈라지지 않는다.

룩어헤드 방지(설계 §4.2)
  * 신호는 **t분 봉이 마감된 뒤** 판정하고, 체결은 **t+1분**에서만 시도한다(`pending`).
  * t+1분 시가(없으면 종가)가 지정가를 넘어서면 **못 산 것으로 처리**한다(미체결 = 신호 소멸).
  * 당일 고가·저가·VWAP 은 그 시점까지의 봉만으로 계산한다.

v0 는 섀도이므로 `state="filled"` 는 **모의 체결**이다. 주문을 보내는 함수는 이 파일에 없다.

그날 단위 금지(레드팀 지적 2·3번)
  * `F1` — 봉 하나라도 당일 등락이 +10%를 넘으면 **그 종목은 그날 영구 금지**다. 기록은
    `state/bans-{day}.json` 에 남아 재시작해도 이어지고, 나중에 가격이 내려와 등락률이
    상한 아래로 돌아와도 풀리지 않는다(고점 이탈 후 재진입 차단).
  * `D1` — 전일 종가 소스 불일치(KIS vs 네이버)는 보수 판정으로 그날 진입을 막는다.
  * 게이트 태그 — 모든 사건에 `market_filter`·`blackout`·`sample_bucket` 필드를 붙인다(지적 4).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from math import isfinite
from pathlib import Path

from .bars1m import Bar, MinuteState, avg_minute_turnover, rvol, turnover_ratio
from .clock import fmt, to_hhmm
from .config import Config
from .entry import EntryContext, EntryDecision, Failure, evaluate as evaluate_entry, want_qty
from .errors import DuplicateBlocked
from .exit_rules import (ExitDecision, ExitMarket, Position, advance, apply_exit,
                         evaluate_exit, new_position)
from .gates import BUCKET_NORMAL, BUCKET_UNVERIFIED, DayGates
from .limits import CircuitBreaker
from .sleeve import Budget, acquire_shared_lock, compute_budget, read_swing_exposure, lock_key
from .state import Store
from .ticks import tick_size

SHADOW_STATE = "filled"       # 모의 체결 표시(실주문 아님)
BAN_CODE = "F1"              # 당일 +10% 초과 — 그날 영구 금지
SOURCE_CONFLICT_CODE = "D1"  # 전일 종가 불일치 또는 실전 설정에서 대조 생략


@dataclass(frozen=True)
class DayContext:
    """그날 그 종목의 **전일 확정** 값과 당일 시가(09:00에 고정)."""

    symbol: str
    date: str
    prev_close: float = 0.0
    prev_high: float = 0.0
    avg_volume_20: float = 0.0
    avg_turnover_20: float = 0.0
    ma5: float = 0.0
    day_open: float = 0.0
    vi_triggers: int = 0
    vi_last_hhmm: int | None = None
    halted: bool = False
    gates: DayGates | None = None          # 그날의 시장 필터·블랙아웃 상태(사건 태그)
    prev_close_source: str = ""            # kis | naver | ""
    prev_close_alt: float = 0.0            # 대조 소스의 전일 종가
    prev_close_agreement: str = ""         # ok | mismatch | single_source | missing
    prev_close_conflict: bool = False      # 불일치 → 진입 차단(D1)
    cross_check: str = "NOT_APPLICABLE"
    prev_close_alt_date: str = ""

    def cross_check_tags(self) -> dict:
        """대조 상태와 부 소스 값. 대조하지 못한 표본은 정상 표본에서 분리한다."""
        tags = {"cross_check": self.cross_check, "prev_close_alt": self.prev_close_alt,
                "prev_close_alt_date": self.prev_close_alt_date}
        if (self.cross_check.startswith(("SKIPPED_", "PRIMARY_")) and self.gates is not None
                and self.gates.sample_bucket == BUCKET_NORMAL):
            tags["sample_bucket"] = BUCKET_UNVERIFIED
        return tags

    def to_dict(self) -> dict:
        payload = {"symbol": self.symbol, "date": self.date, "prev_close": self.prev_close,
                   "prev_high": self.prev_high, "avg_volume_20": round(self.avg_volume_20),
                   "avg_turnover_20": round(self.avg_turnover_20), "ma5": round(self.ma5, 2),
                   "day_open": self.day_open,
                   "prev_close_source": self.prev_close_source,
                   "prev_close_agreement": self.prev_close_agreement,
                   **self.cross_check_tags()}
        payload.update(self.gates.tags() if self.gates is not None else {})
        payload.update(self.cross_check_tags())
        return payload


@dataclass
class PendingEntry:
    decision: EntryDecision
    qty: int
    limit_price: int
    budget: Budget
    lock_key_used: str = ""

    def to_dict(self) -> dict:
        return {"limit_price": self.limit_price, "qty": self.qty,
                "breakout_kind": self.decision.breakout_kind,
                "breakout_ref": self.decision.breakout_ref}

    def to_loop_dict(self) -> dict:
        """재시작 때 필요한 대기 신호 전체를 저장한다."""
        data = asdict(self)
        data["decision"]["failures"] = list(data["decision"]["failures"])
        return data

    @classmethod
    def from_loop_dict(cls, data: dict) -> PendingEntry | None:
        """형식이 잘못된 대기 신호는 복원하지 않는다."""
        if not isinstance(data, dict) or not isinstance(data.get("decision"), dict):
            return None
        try:
            decision = data["decision"].copy()
            failures = decision.pop("failures")
            budget = data["budget"]
            symbol = decision["symbol"]
            qty = data["qty"]
            limit_price = data["limit_price"]
            lock_key_used = data["lock_key_used"]
            hhmm = decision["hhmm"]
            if (type(qty) is not int or qty <= 0
                    or type(limit_price) is not int or limit_price <= 0
                    or not isinstance(lock_key_used, str) or not lock_key_used
                    or not isinstance(symbol, str) or not symbol
                    or type(hhmm) is not int or not 900 <= hhmm <= 1530 or hhmm % 100 >= 60
                    or type(decision["limit_price"]) is not int
                    or decision["limit_price"] != limit_price
                    or decision["ok"] is not True or decision["permanent_ban"] is not False
                    or failures != []
                    or not isinstance(decision["breakout_kind"], str)
                    or not isinstance(decision["checks"], dict)
                    or any(type(decision[key]) not in (int, float) or not isfinite(decision[key])
                           for key in ("price", "breakout_ref"))
                    or not isinstance(budget, dict)):
                return None
            for key, default in asdict(Budget(symbol)).items():
                value = budget[key]
                if isinstance(default, float):
                    if type(value) not in (int, float) or not isfinite(value):
                        return None
                elif type(value) is not type(default):
                    return None
            if budget["symbol"] != symbol or budget["blocked"] or budget["budget_krw"] <= 0:
                return None
            return cls(decision=EntryDecision(**decision), qty=qty, limit_price=limit_price,
                       budget=Budget(**budget), lock_key_used=lock_key_used)
        except (KeyError, TypeError, ValueError, OverflowError):
            return None


@dataclass
class SymbolRuntime:
    state: MinuteState = field(default_factory=MinuteState)
    context: DayContext | None = None
    day_open: float = 0.0
    vi_triggers: int = 0
    vi_last_hhmm: int | None = None
    halted: bool = False
    permanent_ban: bool = False


class Engine:
    """한 프로세스 = 하루. 종목별 런타임과 서킷·장부·포지션을 들고 돈다."""

    def __init__(self, cfg: Config, store: Store, *, circuit: CircuitBreaker | None = None,
                 day: str = "", shadow: bool = True, lock_dir: str | None = None):
        self.cfg = cfg
        self.store = store.ensure()
        self.day = day
        self.circuit = circuit or CircuitBreaker(day=day)
        self.shadow = bool(shadow)
        self.lock_dir = Path(lock_dir) if lock_dir else cfg.shared_lock_path
        self.runtimes: dict[str, SymbolRuntime] = {}
        self.pending: dict[str, PendingEntry] = {}
        self.positions: dict[str, Position] = {}
        self.trades: list[dict] = []
        self.exposure = None
        self.bans: dict[str, dict] = {}     # 당일 F1 영구 금지 기록(파일로 이어짐)

    # ------------------------------------------------------------ 준비
    def start_day(self, day: str, contexts: dict[str, DayContext]) -> None:
        self.day = str(day)
        self.circuit.day = self.day
        self.exposure = read_swing_exposure(self.cfg.swing_state_path, self.cfg.symbols, self.day)
        self.bans = self.store.load_bans(self.day)
        for symbol, ctx in contexts.items():
            runtime = self.runtimes.setdefault(symbol, SymbolRuntime())
            runtime.context = ctx
            runtime.day_open = float(ctx.day_open)
            runtime.vi_triggers = int(ctx.vi_triggers)
            runtime.vi_last_hhmm = ctx.vi_last_hhmm
            runtime.halted = bool(ctx.halted)
            runtime.permanent_ban = symbol in self.bans
            position = self.store.load_position(symbol)
            if position is not None and position.entry_date == self.day:
                self.positions[symbol] = position

    # ------------------------------------------------------------ 봉 하나
    def warm(self, symbol: str, bar: Bar) -> None:
        """처리한 봉으로 분봉 누적값만 복원한다."""
        self.runtimes[symbol].state.add(bar)

    def on_bar(self, symbol: str, bar: Bar, *, spread_ticks: int = 1,
               ask1_qty: int = 0, quote_price: float | None = None,
               ask1: float = 0.0) -> list[dict]:
        runtime = self.runtimes.setdefault(symbol, SymbolRuntime())
        runtime.state.add(bar)
        events: list[dict] = []

        # 0) 당일 +10% 초과(F1) 감시 — 포지션·대기 신호와 무관하게 매 봉 본다.
        #    한 번 넘으면 그 종목은 그날 영구 금지다(레드팀 지적 2번: 예전에는 기록만 되고
        #    집행되지 않아 고점 이탈 뒤 재진입이 열렸다).
        self._watch_f1(symbol, runtime, bar, events, quote_price=quote_price)

        # 1) 전 봉에서 낸 신호의 체결 시도
        filled = self._try_fill(symbol, runtime, bar, events)

        # 2) 보유 청산
        position = self.positions.get(symbol)
        if position is not None:
            events.extend(self._check_exit(symbol, runtime, bar))

        # 3) 신규 진입 판정(같은 종목에 포지션·대기 신호가 없고, 이번 봉에 청산하지 않았을 때만)
        exited_now = any(e.get("type") == "exit" and not e.get("remaining") for e in events)
        position = self.positions.get(symbol)
        if position is None and symbol not in self.pending and not filled and not exited_now:
            decision = self._evaluate(symbol, runtime, bar, spread_ticks=spread_ticks,
                                      ask1_qty=ask1_qty, quote_price=quote_price, ask1=ask1)
            events.extend(self._maybe_pend(symbol, runtime, bar, decision))

        # 4) 15:15 정리 — 봉이 더 안 와도 잔량을 남기지 않는다
        position = self.positions.get(symbol)
        if position is not None and int(bar.hhmm) >= to_hhmm(self.cfg.exit.flat_start):
            if not any(e.get("type") == "exit" for e in events):
                events.extend(self._check_exit(symbol, runtime, bar, force_flat=True))
        return events

    def finish_day(self) -> list[dict]:
        """봉이 끝난 뒤 남은 대기 신호를 버린다(다음 날로 넘기지 않는다)."""
        events = [self.pending_drop_event(symbol, entry.decision.hhmm, "SESSION_CLOSED")
                  for symbol, entry in self.pending.items()]
        self.pending.clear()
        return events

    def pending_drop_event(self, symbol: str, hhmm: int | None, reason: str) -> dict:
        return {"type": "pending_dropped", "date": self.day, "symbol": symbol,
                "hhmm": hhmm, "reason": reason, **self._tags(symbol)}

    # ------------------------------------------------------------ 게이트·금지 기록
    def _tags(self, symbol: str) -> dict:
        """그 종목·그날의 게이트와 전일 종가 대조 태그."""
        runtime = self.runtimes.get(str(symbol))
        if runtime is None or runtime.context is None:
            return {}
        ctx = runtime.context
        tags = ctx.gates.tags() if ctx.gates is not None else {}
        tags.update(ctx.cross_check_tags())
        return tags

    def _record_ban(self, symbol: str, *, hhmm: int, price: float, prev_close: float,
                    change_pct: float, source: str) -> dict:
        """F1 영구 금지 기록 — 이미 있으면 그대로 둔다(첫 초과 시점을 남긴다)."""
        symbol = str(symbol)
        if symbol in self.bans:
            return self.bans[symbol]
        record = {"reason": BAN_CODE, "hhmm": int(hhmm), "price": round(float(price), 2),
                  "prev_close": float(prev_close), "change_pct": round(float(change_pct), 3),
                  "source": str(source),
                  "detail": (f"당일 등락 {float(change_pct):+.2f}% > "
                             f"+{self.cfg.chase.max_change_pct:g}% — 당일 재진입 금지(해제 없음)")}
        self.bans[symbol] = record
        self.store.save_bans(self.day, self.bans)
        runtime = self.runtimes.get(symbol)
        if runtime is not None:
            runtime.permanent_ban = True
        return record

    def _watch_f1(self, symbol: str, runtime: SymbolRuntime, bar: Bar, events: list[dict],
                  *, quote_price: float | None = None) -> bool:
        """당일 등락이 +10%를 넘은 봉을 잡아 그날 영구 금지로 기록한다."""
        ctx = runtime.context
        if ctx is None or float(ctx.prev_close) <= 0:
            return False
        # 봉 안에서 한 번이라도 넘었으면 금지다 — 고가까지 본다(보수).
        price = max(float(quote_price or 0.0), float(bar.high or 0.0), float(bar.close or 0.0))
        change = (price / float(ctx.prev_close) - 1.0) * 100.0
        if change <= float(self.cfg.chase.max_change_pct) + 1e-9:
            return False
        already = str(symbol) in self.bans
        record = self._record_ban(symbol, hhmm=int(bar.hhmm), price=price,
                                  prev_close=float(ctx.prev_close), change_pct=change,
                                  source=str(ctx.prev_close_source or ""))
        if not already:
            events.append({"type": "f1_ban", "date": self.day, "symbol": str(symbol),
                           "hhmm": int(bar.hhmm), **record, **self._tags(symbol)})
        return True

    # ------------------------------------------------------------ 내부
    def _evaluate(self, symbol: str, runtime: SymbolRuntime, bar: Bar, *,
                  spread_ticks: int, ask1_qty: int, quote_price: float | None,
                  ask1: float = 0.0) -> EntryDecision:
        ctx = runtime.context or DayContext(symbol=symbol, date=self.day)
        state = runtime.state
        price = float(quote_price or bar.close)
        day_open = runtime.day_open or ctx.day_open or state.day_open
        avg_minute = avg_minute_turnover(ctx.avg_turnover_20)
        change_ok = ctx.prev_close > 0

        budget = compute_budget(self.cfg, symbol, self.day, self.store, self.exposure)
        limit_guess = price
        qty_guess = want_qty(budget.budget_krw, limit_guess, self.cfg.orders.min_order_qty)

        entry_ctx = EntryContext(
            symbol=symbol, hhmm=int(bar.hhmm), price=price, day_open=float(day_open),
            day_high=state.day_high, prev_close=float(ctx.prev_close),
            prev_high=float(ctx.prev_high), vwap=state.vwap(), vwap_slope=state.vwap_slope(5),
            minute_close=float(bar.close), high10=state.high_last(10),
            rvol_value=rvol(state.day_volume, ctx.avg_volume_20, bar.hhmm),
            turnover_ratio=turnover_ratio(state, avg_minute, self.cfg.entry.turnover_window_min),
            spread_ticks=int(spread_ticks), ask1_qty=int(ask1_qty), want_qty=int(qty_guess),
            ma5=float(ctx.ma5), pullback=state.pullback(self.cfg.entry.pullback_lookback_min,
                                                       self.cfg.entry.pullback_min_pct),
            up_streak=state.up_streak(), vi_triggers=runtime.vi_triggers,
            vi_last_hhmm=runtime.vi_last_hhmm, halted=runtime.halted,
            empty_streak=state.empty_streak(), ask1=float(ask1 or 0.0),
        )
        if not change_ok:
            # 전일 종가가 없으면 등락률을 계산할 수 없다 — fail-closed 로 진입하지 않는다.
            decision = evaluate_entry(entry_ctx, self.cfg)
            return self._blocked(decision, Failure(code="C6", kind="miss",
                                                   detail="전일 종가 없음 — 등락률 계산 불가"))
        decision = evaluate_entry(entry_ctx, self.cfg)
        return self._apply_day_blocks(symbol, ctx, decision)

    def _apply_day_blocks(self, symbol: str, ctx: DayContext,
                          decision: EntryDecision) -> EntryDecision:
        """**그날 단위 금지**를 진입 게이트에서 실제로 집행한다(레드팀 지적 2·3번).

        * `F1` — 한 번 +10% 를 넘으면 그 종목은 그날 영구 금지. 나중에 가격이 내려와
          등락률이 다시 +10% 아래가 되어도 풀리지 않는다(파일에 남아 재시작해도 이어진다).
        * `D1` — 전일 종가 소스 불일치, KIS 종가 누락·지연, 실전 설정의 대조 생략 시 진입 차단.
        """
        extra: list[Failure] = []
        ban = self.bans.get(str(symbol))
        if ban is not None:
            extra.append(Failure(
                code=BAN_CODE, kind="ban",
                detail=(f"당일 {float(ban.get('change_pct') or 0):+.2f}% 초과 기록"
                        f"({fmt(int(ban.get('hhmm') or 0))}) — 당일 영구 금지(해제 없음)")))
        if ctx.prev_close_conflict:
            extra.append(Failure(
                code=SOURCE_CONFLICT_CODE, kind="ban",
                detail=(f"전일 종가 소스 불일치({ctx.prev_close_source} {ctx.prev_close:,.0f} vs "
                        f"{ctx.prev_close_alt:,.0f}) — 보수 판정으로 진입 차단")))
        elif ctx.cross_check.startswith("PRIMARY_"):
            extra.append(Failure(code=SOURCE_CONFLICT_CODE, kind="ban",
                                 detail=f"KIS 전일 종가 누락 또는 지연({ctx.cross_check}) — 진입 차단"))
        elif ctx.cross_check.startswith("SKIPPED_") and (not self.cfg.dry_run or self.cfg.allow_live):
            extra.append(Failure(code=SOURCE_CONFLICT_CODE, kind="ban",
                                 detail=f"전일 종가 대조 생략({ctx.cross_check}) — 실전 설정 진입 차단"))
        if not extra:
            return decision
        known = set(decision.codes())
        failures = tuple(decision.failures) + tuple(f for f in extra if f.code not in known)
        permanent = decision.permanent_ban or any(f.code == BAN_CODE for f in failures)
        return EntryDecision(symbol=decision.symbol, hhmm=decision.hhmm, price=decision.price,
                             ok=False, failures=failures,
                             breakout_kind=decision.breakout_kind,
                             breakout_ref=decision.breakout_ref,
                             limit_price=decision.limit_price, permanent_ban=permanent,
                             checks=decision.checks)

    @staticmethod
    def _blocked(decision: EntryDecision, failure: Failure) -> EntryDecision:
        failures = tuple(decision.failures) + (failure,)
        return EntryDecision(symbol=decision.symbol, hhmm=decision.hhmm, price=decision.price,
                             ok=False, failures=failures,
                             breakout_kind=decision.breakout_kind,
                             breakout_ref=decision.breakout_ref,
                             limit_price=decision.limit_price, permanent_ban=decision.permanent_ban,
                             checks=decision.checks)

    def _maybe_pend(self, symbol: str, runtime: SymbolRuntime, bar: Bar,
                    decision: EntryDecision) -> list[dict]:
        events: list[dict] = []
        allowed, reason = self.circuit.check_new_entry(symbol, bar.hhmm, self.cfg)
        minute_event = {"type": "minute", "date": self.day, "hhmm": bar.hhmm, "symbol": symbol,
                        "price": bar.close, "vwap": round(runtime.state.vwap(), 2),
                        "day_high": runtime.state.day_high,
                        "reason": "OK" if (decision.ok and allowed) else (reason if not allowed
                                                                         else decision.primary_reason()),
                        "codes": list(decision.codes()),
                        "circuit": reason}
        minute_event.update(self._tags(symbol))
        events.append(minute_event)

        if decision.permanent_ban:
            runtime.permanent_ban = True
            ctx = runtime.context
            self._record_ban(
                symbol, hhmm=int(bar.hhmm), price=float(bar.close),
                prev_close=float(ctx.prev_close) if ctx is not None else 0.0,
                change_pct=((float(bar.close) / float(ctx.prev_close) - 1.0) * 100.0
                            if ctx is not None and ctx.prev_close > 0 else 0.0),
                source=str(ctx.prev_close_source or "") if ctx is not None else "")
        if not allowed:
            return events
        if not decision.ok:
            return events
        if decision.limit_price <= 0:
            return events

        budget = compute_budget(self.cfg, symbol, self.day, self.store, self.exposure)
        qty = want_qty(budget.budget_krw, decision.limit_price, self.cfg.orders.min_order_qty)
        if qty <= 0:
            minute_event["reason"] = "CAP"
            minute_event["budget"] = budget.to_dict()
            return events
        attempt = self.circuit.symbol_entries(symbol) + 1
        self.pending[symbol] = PendingEntry(decision=decision, qty=qty,
                                            limit_price=int(decision.limit_price),
                                            budget=budget, lock_key_used=lock_key(symbol, attempt))
        minute_event["reason"] = "SIGNAL"
        return events

    def _try_fill(self, symbol: str, runtime: SymbolRuntime, bar: Bar,
                  events: list[dict]) -> bool:
        entry = self.pending.pop(symbol, None)
        if entry is None:
            return False
        limit = float(entry.limit_price)
        tick = tick_size(bar.open or bar.close)
        reference = float(bar.open or bar.close)
        if bar.low > limit or reference <= 0:
            events.append({"type": "no_fill", "date": self.day, "hhmm": bar.hhmm,
                           "symbol": symbol, "limit_price": entry.limit_price,
                           "bar_open": reference, "reason": "지정가 위로 벗어나 미체결",
                           **self._tags(symbol)})
            return False
        fill_price = min(limit, reference + tick)
        # 신호 때 받은 예산은 같은 분의 다른 종목 체결로 줄었을 수 있다 → 체결 직전에 다시 본다.
        budget = compute_budget(self.cfg, symbol, self.day, self.store, self.exposure)
        if entry.qty * limit > budget.budget_krw:
            events.append({"type": "cap_blocked", "date": self.day, "hhmm": bar.hhmm,
                           "symbol": symbol, "limit_price": entry.limit_price, "qty": entry.qty,
                           "budget": budget.to_dict(),
                           "reason": "체결 직전 예산 재확인에서 한도 초과 — 진입하지 않음",
                           **self._tags(symbol)})
            return False
        # 공유 락 점유 — 이미 있으면 그 종목은 오늘 진입 불가(동시 보유 구조적 차단)
        try:
            lock_path = acquire_shared_lock(self.lock_dir, self.day, symbol,
                                            attempt=self.circuit.symbol_entries(symbol) + 1,
                                            note=f"{fmt(bar.hhmm)} {entry.qty}주 @{entry.limit_price:,}")
        except DuplicateBlocked as exc:
            events.append({"type": "lock_blocked", "date": self.day, "hhmm": bar.hhmm,
                           "symbol": symbol, "reason": exc.message, **self._tags(symbol)})
            self.circuit.record_lock_block()
            return False

        position = new_position(symbol, self.day, qty=entry.qty, entry_price=fill_price,
                                entry_hhmm=int(bar.hhmm),
                                breakout_kind=entry.decision.breakout_kind or "",
                                breakout_ref=entry.decision.breakout_ref, cfg=self.cfg)
        self.positions[symbol] = position
        self.store.save_position(position)
        self.circuit.record_entry(symbol)
        amount = int(entry.qty * fill_price)
        self.store.record_order(self.day, {
            "key": entry.lock_key_used, "symbol": symbol, "side": "buy", "label": "intraday",
            "qty": entry.qty, "price_krw": fill_price, "amount_krw": amount,
            "limit_price": entry.limit_price, "breakout_kind": position.breakout_kind,
            "breakout_ref": position.breakout_ref, "state": SHADOW_STATE,
            "shadow": self.shadow, "dry_run": True, "lock": lock_path.name,
            "budget": entry.budget.to_dict(),
        })
        events.append({"type": "entry", "date": self.day, "hhmm": bar.hhmm, "symbol": symbol,
                       "qty": entry.qty, "price": round(fill_price, 2),
                       "limit_price": entry.limit_price, "amount_krw": amount,
                       "breakout_kind": position.breakout_kind,
                       "breakout_ref": round(position.breakout_ref),
                       "stop": round(position.stop_price),
                       "shadow": self.shadow, **self._tags(symbol)})
        return True

    def _check_exit(self, symbol: str, runtime: SymbolRuntime, bar: Bar,
                    *, force_flat: bool = False) -> list[dict]:
        position = self.positions.get(symbol)
        if position is None or position.remaining_qty <= 0:
            return []
        state = runtime.state
        market = ExitMarket(hhmm=int(bar.hhmm), price=float(bar.close), vwap=state.vwap(),
                            vwap_below_streak=state.vwap_below_streak())
        position = advance(position, market, self.cfg)
        decision = evaluate_exit(position, market, self.cfg)
        if decision is None and force_flat:
            decision = ExitDecision("E7", position.remaining_qty, "강제 정리(봉 종료)", priority=7)
        if decision is None:
            self.positions[symbol] = position
            self.store.save_position(position)
            return []

        price = float(decision.price_hint or market.price)
        price = min(price, market.price)  # 지정가가 현재가보다 비싸게 잡히지 않게
        gross = (price - position.entry_price) * decision.qty
        fees = (price * decision.qty + position.entry_price * decision.qty) \
            * self.cfg.costs.commission_pct / 100.0
        tax = price * decision.qty * self.cfg.costs.tax_pct / 100.0
        net = gross - fees - tax
        pnl_pct = (price / position.entry_price - 1.0) * 100.0

        position = apply_exit(position, decision, price, bar.hhmm)
        position.net_krw += net
        self.circuit.record_exit(decision.kind, net)
        amount = int(price * decision.qty)
        self.store.record_order(self.day, {
            "key": f"exit-{symbol}-{decision.kind}", "symbol": symbol, "side": "sell",
            "label": decision.kind, "qty": decision.qty, "price_krw": round(price, 2),
            "amount_krw": amount, "net_krw": round(net), "state": SHADOW_STATE,
            "shadow": self.shadow, "dry_run": True, "reason": decision.reason,
        })
        if position.remaining_qty <= 0:
            self.positions.pop(symbol, None)
            self.store.clear_position(symbol)
            self.trades.append({"symbol": symbol, "entry_hhmm": position.entry_hhmm,
                                "exit_hhmm": int(bar.hhmm), "entry_price": position.entry_price,
                                "exit_price": price, "qty": position.qty,
                                "pnl_pct": round(pnl_pct, 3), "kind": decision.kind,
                                "net_krw": round(position.net_krw, 1),
                                "net_pct": round(position.net_krw /
                                                 (position.entry_price * position.qty) * 100.0, 3),
                                "actions": list(position.actions)})
        else:
            self.positions[symbol] = position
            self.store.save_position(position)
        return [{"type": "exit", "date": self.day, "hhmm": bar.hhmm, "symbol": symbol,
                 "kind": decision.kind, "qty": decision.qty, "price": round(price, 2),
                 "pnl_pct": round(pnl_pct, 3), "net_krw": round(net),
                 "remaining": position.remaining_qty, "reason": decision.reason,
                 "shadow": self.shadow, **self._tags(symbol)}]

    # ------------------------------------------------------------ 결과
    def open_positions(self) -> dict[str, Position]:
        return dict(self.positions)

    def summary(self) -> dict:
        gates = {symbol: {**runtime.context.gates.to_dict(), **runtime.context.cross_check_tags()}
                 for symbol, runtime in self.runtimes.items()
                 if runtime.context is not None and runtime.context.gates is not None}
        return {"day": self.day, "circuit": self.circuit.summary(self.cfg),
                "trades": self.trades,
                "open": {s: p.to_dict() for s, p in self.positions.items()},
                "bans": {symbol: dict(record) for symbol, record in self.bans.items()},
                "gates": gates,
                "exposure": self.exposure.to_dict() if self.exposure else None}
