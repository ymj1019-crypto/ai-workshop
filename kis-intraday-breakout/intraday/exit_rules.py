"""청산 판정 — E1~E7 (설계 §3.1). 위(우선순위)에서 먼저 닿는 것이 이긴다.

* E1 손절은 **시장가가 아니라 지정가**다. 호출부가 `P − 2틱`으로 내고, 30초마다 폭을 넓힌다.
* E1과 E4가 같은 1분에 겹치면 **E1 먼저**(스윙 트랙 `risk.evaluate_day`의 "같은 봉이면 손절 우선").
* E4는 **한 번만** 절반(5주 → 2주). 남은 수량은 E5 트레일 또는 E7까지 간다.
* 이월은 없다. 15:15(E7)에 잔량 전량을 정리한다 — 오버나잇 갭이 이 트랙의 손익비를 깬다.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace

from .clock import add_minutes, diff_minutes, fmt, to_hhmm
from .config import Config, ExitConfig
from .ticks import round_to_tick, tick_size


@dataclass
class Position:
    """장중 트랙의 포지션. `state/position-{종목}.json` 에 남는다(스윙 포맷과 키를 맞춘다)."""

    symbol: str
    entry_date: str
    qty: int
    entry_price: float
    entry_hhmm: int
    breakout_kind: str = ""
    breakout_ref: float = 0.0
    stop_price: float = 0.0
    initial_stop_pct: float = 0.0
    r_unit: float = 0.0
    highest_price: float = 0.0
    remaining_qty: int = -1          # -1 = 아직 지정 전(생성 시 qty 로 채운다). 0 은 '전량 청산'
    tp1_done: bool = False
    trail_active: bool = False
    vwap_below: int = 0
    minutes_held: int = 0
    pending_exit: str | None = None
    actions: list[dict] = field(default_factory=list)
    net_krw: float = 0.0
    source: str = "intraday"

    def __post_init__(self) -> None:
        # 0 은 "전량 청산"이라는 뜻이므로 기본값(-1)과 구분한다. 0 을 기본값으로 쓰면
        # 청산 뒤 remaining_qty 가 다시 qty 로 되살아나 같은 청산이 매분 반복된다.
        if self.remaining_qty is None or int(self.remaining_qty) < 0:
            self.remaining_qty = int(self.qty)
        if not self.highest_price:
            self.highest_price = float(self.entry_price)

    # ------------------------------------------------------------ 파생값
    @property
    def avg_price(self) -> float:
        """스윙 포맷 호환 키."""
        return float(self.entry_price)

    @property
    def highest_close(self) -> float:
        """스윙 포맷 호환 키."""
        return float(self.highest_price)

    def profit_pct(self, price: float) -> float:
        if self.entry_price <= 0:
            return 0.0
        return (float(price) / self.entry_price - 1.0) * 100.0

    def to_dict(self) -> dict:
        data = asdict(self)
        data["avg_price"] = round(self.entry_price, 4)
        data["highest_close"] = round(self.highest_price, 4)
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "Position":
        entry_price = float(data.get("entry_price", data.get("avg_price", 0.0)))
        return cls(
            symbol=str(data["symbol"]), entry_date=str(data.get("entry_date", "")),
            qty=int(data.get("qty", 0)), entry_price=entry_price,
            entry_hhmm=int(data.get("entry_hhmm", 0)),
            breakout_kind=str(data.get("breakout_kind", "")),
            breakout_ref=float(data.get("breakout_ref", 0.0)),
            stop_price=float(data.get("stop_price", entry_price * 0.988)),
            initial_stop_pct=float(data.get("initial_stop_pct", 0.0)),
            r_unit=float(data.get("r_unit", 0.0)),
            highest_price=float(data.get("highest_price", data.get("highest_close", entry_price))),
            remaining_qty=int(data.get("remaining_qty", -1)),
            tp1_done=bool(data.get("tp1_done", data.get("half_sold", False))),
            trail_active=bool(data.get("trail_active", False)),
            vwap_below=int(data.get("vwap_below", 0)),
            minutes_held=int(data.get("minutes_held", 0)),
            pending_exit=data.get("pending_exit"),
            actions=list(data.get("actions", [])),
            net_krw=float(data.get("net_krw", 0.0)),
            source=str(data.get("source", "intraday")),
        )


@dataclass(frozen=True)
class ExitMarket:
    """청산 판정에 필요한 그 시점의 시장 값."""

    hhmm: int
    price: float
    vwap: float = 0.0
    vwap_below_streak: int = 0

    def to_dict(self) -> dict:
        return {"hhmm": self.hhmm, "price": self.price, "vwap": self.vwap,
                "vwap_below": self.vwap_below_streak}


@dataclass(frozen=True)
class ExitDecision:
    kind: str
    qty: int
    reason: str
    priority: int
    price_hint: int = 0
    fraction: float = 1.0

    def to_dict(self) -> dict:
        return {"kind": self.kind, "qty": self.qty, "reason": self.reason,
                "priority": self.priority, "price_hint": self.price_hint}


def new_position(symbol: str, entry_date: str, *, qty: int, entry_price: float, entry_hhmm: int,
                 breakout_kind: str, breakout_ref: float, cfg: Config) -> Position:
    exit_cfg = cfg.exit
    stop_price = entry_price * (1.0 - exit_cfg.stop_pct / 100.0)
    return Position(
        symbol=str(symbol), entry_date=str(entry_date), qty=int(qty),
        entry_price=float(entry_price), entry_hhmm=int(entry_hhmm),
        breakout_kind=str(breakout_kind), breakout_ref=float(breakout_ref),
        stop_price=float(stop_price), initial_stop_pct=float(exit_cfg.stop_pct),
        r_unit=float(entry_price * exit_cfg.stop_pct / 100.0),
        highest_price=float(entry_price), remaining_qty=int(qty),
    )


def advance(pos: Position, market: ExitMarket, cfg: Config) -> Position:
    """봉 하나가 지날 때 포지션 상태를 굴린다(고점·VWAP 이탈 연속·경과분·트레일 무장)."""
    highest = max(float(pos.highest_price), float(market.price))
    # VWAP 이탈 연속은 봉 버퍼(bars1m.MinuteState.vwap_below_streak)가 센 값을 그대로 쓴다.
    # VWAP 을 모르는 피드(호가만 있는 경우)면 직전 값을 유지한다.
    below = int(market.vwap_below_streak) if market.vwap > 0 else int(pos.vwap_below)
    trail_active = pos.trail_active or \
        pos.profit_pct(highest) >= float(cfg.exit.trail_start_pct) - 1e-9
    held = max(int(pos.minutes_held), diff_minutes(market.hhmm, pos.entry_hhmm))
    return replace(pos, highest_price=highest, vwap_below=below, trail_active=trail_active,
                   minutes_held=held)


def evaluate_exit(pos: Position, market: ExitMarket, cfg: Config) -> ExitDecision | None:
    """우선순위 순서대로 E1~E7 을 본다. 닿는 것이 없으면 None(보유 지속)."""
    exit_cfg: ExitConfig = cfg.exit
    price = float(market.price)
    if price <= 0 or pos.remaining_qty <= 0:
        return None
    tick = tick_size(price)

    # E1 손절 −1.2%
    if price <= float(pos.stop_price):
        return ExitDecision("E1", pos.remaining_qty,
                            f"손절 {pos.profit_pct(price):+.2f}% ≤ −{exit_cfg.stop_pct:g}%",
                            priority=1, price_hint=max(tick, round_to_tick(price - 2 * tick, "down")))

    # E2 돌파 기준선 이탈 −0.3%
    if pos.breakout_ref > 0:
        ref_stop = float(pos.breakout_ref) * (1.0 - exit_cfg.ref_break_pct / 100.0)
        if price <= ref_stop:
            return ExitDecision("E2", pos.remaining_qty,
                                f"돌파선 {pos.breakout_ref:,.0f} 이탈({ref_stop:,.0f} 아래)",
                                priority=2,
                                price_hint=max(tick, round_to_tick(price - 2 * tick, "down")))

    # E3 VWAP 1분봉 2개 연속 이탈
    streak = int(market.vwap_below_streak) if market.vwap > 0 else int(pos.vwap_below)
    if streak >= int(exit_cfg.vwap_break_bars):
        return ExitDecision("E3", pos.remaining_qty,
                            f"VWAP 아래 {streak}봉 연속", priority=3,
                            price_hint=max(tick, round_to_tick(price - 2 * tick, "down")))

    # E4 +1.8% 절반 익절
    if not pos.tp1_done and pos.profit_pct(price) >= float(exit_cfg.tp1_pct) - 1e-9:
        half = max(1, int(pos.qty * float(exit_cfg.tp1_fraction)))
        half = min(half, pos.remaining_qty)
        return ExitDecision("E4", half,
                            f"1차 목표 +{exit_cfg.tp1_pct:g}% ({pos.profit_pct(price):+.2f}%)",
                            priority=4,
                            price_hint=round_to_tick(price - tick, "down"))

    # E5 +2.5% 이후 고점 −0.8% 트레일
    if pos.trail_active:
        trail = float(pos.highest_price) * (1.0 - exit_cfg.trail_gap_pct / 100.0)
        if price <= trail:
            return ExitDecision("E5", pos.remaining_qty,
                                f"트레일 이탈(고점 {pos.highest_price:,.0f} → {trail:,.0f})",
                                priority=5,
                                price_hint=max(tick, round_to_tick(price - 2 * tick, "down")))

    # E6 20분 타임아웃(최고 +0.5% 미달)
    if pos.minutes_held >= int(exit_cfg.momentum_timeout_min) and \
            pos.profit_pct(pos.highest_price) < float(exit_cfg.momentum_min_pct):
        return ExitDecision("E6", pos.remaining_qty,
                            f"{pos.minutes_held}분 경과·최고 {pos.profit_pct(pos.highest_price):+.2f}%",
                            priority=6,
                            price_hint=max(tick, round_to_tick(price - 2 * tick, "down")))

    # E7 15:15 전량 정리
    if int(market.hhmm) >= to_hhmm(exit_cfg.flat_start):
        return ExitDecision("E7", pos.remaining_qty,
                            f"{fmt(market.hhmm)} 정리 시각(≥{exit_cfg.flat_start})", priority=7,
                            price_hint=max(tick, round_to_tick(price - 2 * tick, "down")))

    return None


def apply_exit(pos: Position, decision: ExitDecision, price: float, hhmm: int) -> Position:
    """체결을 포지션에 반영한다(부분 청산이면 remaining 만 줄인다)."""
    qty = max(0, min(int(decision.qty), int(pos.remaining_qty)))
    remaining = int(pos.remaining_qty) - qty
    actions = list(pos.actions)
    actions.append({"hhmm": int(hhmm), "kind": decision.kind, "qty": qty,
                    "price": float(price), "reason": decision.reason})
    return replace(pos, remaining_qty=remaining,
                   tp1_done=pos.tp1_done or decision.kind == "E4",
                   actions=actions)


def exit_plan(pos: Position, cfg: Config) -> dict:
    """사람이 읽을 청산 계획(로그·보고용)."""
    exit_cfg = cfg.exit
    return {
        "stop": round(float(pos.stop_price)),
        "tp1": round(float(pos.entry_price) * (1 + exit_cfg.tp1_pct / 100.0)),
        "trail_start": round(float(pos.entry_price) * (1 + exit_cfg.trail_start_pct / 100.0)),
        "ref": round(float(pos.breakout_ref)),
        "timeout_at": fmt(add_minutes(int(pos.entry_hhmm), int(exit_cfg.momentum_timeout_min))),
        "flat_at": exit_cfg.flat_start,
    }
