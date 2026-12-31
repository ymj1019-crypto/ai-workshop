"""진입 판정 — C1~C9(조건)와 F1~F7(추격 방지). **순수 함수**라 네트워크·파일 없이 테스트된다.

두 종류의 실패를 구분한다.

* `miss` — 조건이 아직 안 됐다(C1~C9). 시간이 지나면 채워질 수 있다.
* `ban`  — 금지다(F1~F7). `F1`(당일 +10% 초과)만 **그날 영구**이고, 나머지는 다음 주기에 풀린다.

`ok` 는 `ban` 도 `miss` 도 없을 때만 참이다. 판정은 1분봉이 마감된 뒤 한 번만 한다
(같은 1분 안에서 재판정하지 않는다 — 휩소 방지, 설계 §2.4).
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .bars1m import Pullback
from .clock import fmt, in_window, to_hhmm
from .config import Config
from .ticks import round_to_tick, tick_size


@dataclass(frozen=True)
class Failure:
    code: str
    kind: str          # "ban" | "miss"
    detail: str

    def to_dict(self) -> dict:
        return {"code": self.code, "kind": self.kind, "detail": self.detail}


@dataclass(frozen=True)
class EntryContext:
    """판정에 필요한 값 묶음 — 호출부(feed/replay)가 채운다."""

    symbol: str
    hhmm: int
    price: float
    day_open: float
    day_high: float
    prev_close: float
    prev_high: float
    vwap: float
    vwap_slope: float
    minute_close: float
    high10: float
    rvol_value: float
    turnover_ratio: float
    spread_ticks: int
    ask1_qty: int
    want_qty: int
    ma5: float
    ask1: float = 0.0
    pullback: Pullback | None = None
    up_streak: int = 0
    vi_triggers: int = 0
    vi_last_hhmm: int | None = None
    halted: bool = False
    empty_streak: int = 0

    @property
    def day_change_pct(self) -> float:
        if self.prev_close <= 0:
            return 0.0
        return (self.price / self.prev_close - 1.0) * 100.0


@dataclass(frozen=True)
class EntryDecision:
    symbol: str
    hhmm: int
    price: float
    ok: bool
    failures: tuple[Failure, ...] = ()
    breakout_kind: str | None = None
    breakout_ref: float = 0.0
    limit_price: int = 0
    permanent_ban: bool = False
    checks: dict = field(default_factory=dict)

    @property
    def bans(self) -> tuple[Failure, ...]:
        return tuple(f for f in self.failures if f.kind == "ban")

    @property
    def misses(self) -> tuple[Failure, ...]:
        return tuple(f for f in self.failures if f.kind == "miss")

    def codes(self) -> tuple[str, ...]:
        return tuple(f.code for f in self.failures)

    def primary_reason(self) -> str:
        """로그·집계용 대표 사유 — 금지(ban)를 먼저, 없으면 첫 미충족."""
        if self.bans:
            return self.bans[0].code
        if self.misses:
            return self.misses[0].code
        return "OK"

    def to_dict(self) -> dict:
        return {"symbol": self.symbol, "hhmm": self.hhmm, "price": self.price, "ok": self.ok,
                "breakout_kind": self.breakout_kind, "breakout_ref": self.breakout_ref,
                "limit_price": self.limit_price, "permanent_ban": self.permanent_ban,
                "reason": self.primary_reason(),
                "failures": [f.to_dict() for f in self.failures]}


def _fail(code: str, kind: str, detail: str) -> Failure:
    return Failure(code=code, kind=kind, detail=detail)


def breakout_lines(ctx: EntryContext, entry: EntryConfig) -> list[tuple[str, float]]:
    """C4 세 가지 돌파선 중 **지금 참인 것**들. (종류, 기준선 가격)"""
    lines: list[tuple[str, float]] = []
    buffer = 1.0 + float(entry.breakout_buffer_pct) / 100.0
    if ctx.day_open > 0 and ctx.price > ctx.day_open * buffer:
        lines.append(("A", ctx.day_open * buffer))       # 시가 돌파
    if ctx.prev_high > 0 and ctx.price > ctx.prev_high:
        lines.append(("B", float(ctx.prev_high)))         # 전일 고가 돌파
    if ctx.high10 > 0 and ctx.price > ctx.high10:
        lines.append(("C", float(ctx.high10)))            # 장중 10분 고점 돌파
    return lines


def evaluate(ctx: EntryContext, cfg: Config) -> EntryDecision:
    entry, chase = cfg.entry, cfg.chase
    failures: list[Failure] = []
    checks: dict = {}

    change = ctx.day_change_pct
    checks["change_pct"] = round(change, 3)

    # ---------------------------------------------------------- F1 (당일 영구 금지)
    permanent = change > float(chase.max_change_pct) + 1e-9
    if permanent:
        failures.append(_fail("F1", "ban",
                              f"당일 등락 {change:+.2f}% > +{chase.max_change_pct:g}% — 당일 진입 영구 금지"))

    # ---------------------------------------------------------- F4 개장 직후
    guard_s, guard_e = to_hhmm(chase.open_guard_start), to_hhmm(chase.open_guard_end)
    if guard_s <= ctx.hhmm < guard_e:
        failures.append(_fail("F4", "ban", f"개장 직후 {fmt(ctx.hhmm)} — {chase.open_guard_start}~{chase.open_guard_end} 금지"))

    # ---------------------------------------------------------- F5 VI 쿨다운
    if ctx.vi_triggers >= int(chase.vi_max_per_day):
        failures.append(_fail("F5", "ban", f"당일 VI {ctx.vi_triggers}회 ≥ {chase.vi_max_per_day}회 — 종일 금지"))
    elif ctx.vi_last_hhmm is not None:
        from .clock import diff_minutes
        waited = diff_minutes(ctx.hhmm, int(ctx.vi_last_hhmm))
        if waited < int(chase.vi_cooldown_min):
            failures.append(_fail("F5", "ban",
                                  f"VI 발동 {waited}분 전 < 쿨다운 {chase.vi_cooldown_min}분"))

    # ---------------------------------------------------------- F6 거래정지·단일가
    if ctx.halted:
        failures.append(_fail("F6", "ban", "거래정지 또는 거래 상태 미확인"))
    elif ctx.empty_streak >= int(chase.halt_empty_bars):
        failures.append(_fail("F6", "ban",
                              f"1분봉 {ctx.empty_streak}개 연속 무체결 ≥ {chase.halt_empty_bars}"))

    # ---------------------------------------------------------- C6 등락 상한(조건)
    if change > float(entry.max_change_pct) + 1e-9:
        failures.append(_fail("C6", "miss",
                              f"당일 등락 {change:+.2f}% > +{entry.max_change_pct:g}%"))

    # ---------------------------------------------------------- C1 RVOL
    rvol_need = float(entry.rvol_min_open) if ctx.hhmm < to_hhmm(entry.open_rvol_until) \
        else float(entry.rvol_min)
    checks["rvol_need"] = rvol_need
    if ctx.rvol_value < rvol_need:
        failures.append(_fail("C1", "miss",
                              f"RVOL {ctx.rvol_value:.2f} < {rvol_need:g} "
                              f"({fmt(ctx.hhmm)} 기준)"))

    # ---------------------------------------------------------- C2 분당 거래대금
    if ctx.turnover_ratio < float(entry.turnover_ratio_min):
        failures.append(_fail("C2", "miss",
                              f"{entry.turnover_window_min}분 거래대금 {ctx.turnover_ratio:.2f}배 "
                              f"< {entry.turnover_ratio_min:g}배"))

    # ---------------------------------------------------------- C3 VWAP 위
    if not (ctx.price > ctx.vwap and ctx.minute_close > ctx.vwap and ctx.vwap_slope > 0):
        failures.append(_fail("C3", "miss",
                              f"VWAP 조건 미충족(P {ctx.price:,.0f} / C1 {ctx.minute_close:,.0f} / "
                              f"VWAP {ctx.vwap:,.2f} / 기울기 {ctx.vwap_slope:+.1f})"))

    # ---------------------------------------------------------- C4 돌파
    lines = breakout_lines(ctx, entry)
    breakout_kind = None
    breakout_ref = 0.0
    if lines:
        breakout_kind, breakout_ref = max(lines, key=lambda item: item[1])
    else:
        failures.append(_fail("C4", "miss",
                              f"돌파 실패(시가 {ctx.day_open:,.0f}·전일고가 {ctx.prev_high:,.0f}·"
                              f"10분고점 {ctx.high10:,.0f})"))
    checks["breakout_lines"] = [k for k, _ in lines]

    # ---------------------------------------------------------- C5 눌림 재돌파
    if ctx.pullback is None:
        failures.append(_fail("C5", "miss",
                              f"직전 {entry.pullback_lookback_min}분 내 {entry.pullback_min_pct:g}% "
                              "눌림 없음"))
    elif not ctx.pullback.rebreak(ctx.price):
        failures.append(_fail("C5", "miss",
                              f"눌림 전 고점 {ctx.pullback.peak:,.0f} 재돌파 전"
                              f"(눌림 {ctx.pullback.depth_pct:.2f}%)"))

    # ---------------------------------------------------------- C7 5일선
    if entry.require_above_ma5 and ctx.ma5 > 0 and ctx.price < ctx.ma5:
        failures.append(_fail("C7", "miss", f"현재가 {ctx.price:,.0f} < 5일선 {ctx.ma5:,.0f}"))

    # ---------------------------------------------------------- C8 스프레드
    if ctx.spread_ticks > int(entry.max_spread_ticks):
        failures.append(_fail("C8", "miss", f"스프레드 {ctx.spread_ticks}틱 > {entry.max_spread_ticks}틱"))

    # ---------------------------------------------------------- C9 시간창
    if not in_window(ctx.hhmm, to_hhmm(entry.session_start), to_hhmm(entry.last_entry)):
        failures.append(_fail("C9", "miss",
                              f"신규 진입 시간창 밖({fmt(ctx.hhmm)}) — "
                              f"{entry.session_start}~{entry.last_entry}"))

    # ---------------------------------------------------------- F2 고점 추격
    near_high = ctx.day_high > 0 and ctx.price >= ctx.day_high * (1.0 - float(chase.high_band_pct) / 100.0)
    if near_high and ctx.up_streak >= int(chase.up_streak_min):
        failures.append(_fail("F2", "ban",
                              f"고점 {ctx.day_high:,.0f} 부근에서 {ctx.up_streak}분 연속 상승 — 1분 대기"))

    # ---------------------------------------------------------- F3 눌림 없는 재돌파
    if ctx.pullback is None and ctx.day_high > 0:
        gap = (ctx.day_high - ctx.price) / ctx.day_high * 100.0
        if gap < float(chase.pullback_min_pct):
            failures.append(_fail("F3", "ban",
                                  f"고점 대비 {gap:.2f}% < {chase.pullback_min_pct:g}% — 눌림 없는 추격"))

    # ---------------------------------------------------------- F7 호가 잔량 부족
    # 스프레드는 C8(miss)이 본다 — 같은 사실을 두 사유로 세면 차단 분포가 부풀려진다.
    if ctx.ask1_qty > 0 and ctx.want_qty > 0 and ctx.ask1_qty < ctx.want_qty * float(chase.ask_qty_multiple):
        failures.append(_fail("F7", "ban",
                              f"매도1호가 잔량 {ctx.ask1_qty:,}주 < 주문 {ctx.want_qty}주×"
                              f"{chase.ask_qty_multiple:g}"))

    # ---------------------------------------------------------- 주문가
    # 매수 지정가 = min(최우선 매도호가, 1분 종가 × (1+0.3%)), 호가단위 내림(설계 §2.4·§3.5).
    # 현재가로 자르지 않는다 — 그러면 지정가가 신호가와 같아져 다음 분에 한 틱만 올라도
    # 영원히 미체결이 된다(2026-12-14 리허설에서 확인).
    limit_price = 0
    if ctx.minute_close > 0:
        cap_price = ctx.minute_close * (1.0 + float(entry.buy_buffer_pct) / 100.0)
        reference = cap_price if ctx.ask1 <= 0 else min(cap_price, float(ctx.ask1))
        limit_price = round_to_tick(reference, "down")

    ok = not failures
    return EntryDecision(symbol=ctx.symbol, hhmm=ctx.hhmm, price=ctx.price, ok=ok,
                         failures=tuple(failures), breakout_kind=breakout_kind,
                         breakout_ref=breakout_ref, limit_price=limit_price,
                         permanent_ban=permanent, checks=checks)


def want_qty(budget_krw: float, limit_price: float, min_qty: int = 1) -> int:
    """예산 ÷ 지정가 → 정수주(내림). 호가단위 안에서 1주 가격을 넘지 않게 한다."""
    if limit_price <= 0 or budget_krw <= 0:
        return 0
    qty = int(budget_krw // limit_price)
    return qty if qty >= min_qty else 0


def exit_limit_hint(price: float, ticks: int = 2, *, side: str = "sell") -> int:
    """청산 지정가 힌트 — 매도는 `P − 2틱`(내림), 매수는 밖으로(올림)."""
    tick = tick_size(price)
    if side == "sell":
        return max(tick, round_to_tick(price - ticks * tick, "down"))
    return round_to_tick(price + ticks * tick, "up")
