"""리스크 상태머신 — 초기 손절 → 본절 → 추적 → 절반 익절 → 추세이탈 → 시간청산.

mugeuk-protina-1y-watchlist-20261207.md §2.4 표를 그대로 옮기되, 일봉만으로 판정한다.

같은 봉에서 손절과 목표가 겹치면 **손절 먼저** 체결한다(보수적 가정). 일봉으로는 어느 쪽이
먼저 닿았는지 알 수 없기 때문에, 좋은 쪽을 골라 잡으면 백테스트가 낙관적으로 기운다.

상태는 파일(JSON)로 남기고 `state.py` 가 원자적으로 쓴다. 이 모듈은 저장을 모른다.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Sequence

from .config import Config
from .indicators import Bar


@dataclass(frozen=True)
class Action:
    date: str
    kind: str            # stop | gap_stop | take_profit | breakeven | trail | trend_exit | time_exit | pending
    qty: int
    price: float | None
    note: str = ""

    def to_dict(self) -> dict:
        return {"date": self.date, "kind": self.kind, "qty": self.qty,
                "price": self.price, "note": self.note}


@dataclass
class Position:
    symbol: str
    entry_date: str
    qty: int
    avg_price: float
    initial_stop_pct: float        # D (0.08~0.22)
    stop_price: float
    r_unit: float                  # 1R = avg_price × D
    highest_close: float
    tranches: list[dict] = field(default_factory=list)
    half_sold: bool = False
    days_held: int = 0
    last_date: str = ""
    below_ma_days: int = 0
    pending_exit: str | None = None
    actions: list[dict] = field(default_factory=list)

    # ------------------------------------------------------------ 파생값
    @property
    def stop_distance_pct(self) -> float:
        return (self.stop_price / self.avg_price - 1.0) * 100.0

    def r_multiple(self, price: float) -> float:
        if self.r_unit <= 0:
            return 0.0
        return (price - self.avg_price) / self.r_unit

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol, "entry_date": self.entry_date, "qty": self.qty,
            "avg_price": self.avg_price, "initial_stop_pct": self.initial_stop_pct,
            "stop_price": self.stop_price, "r_unit": self.r_unit,
            "highest_close": self.highest_close, "tranches": self.tranches,
            "half_sold": self.half_sold, "days_held": self.days_held,
            "last_date": self.last_date, "below_ma_days": self.below_ma_days,
            "pending_exit": self.pending_exit, "actions": self.actions,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Position":
        return cls(
            symbol=str(data["symbol"]), entry_date=str(data["entry_date"]),
            qty=int(data["qty"]), avg_price=float(data["avg_price"]),
            initial_stop_pct=float(data["initial_stop_pct"]),
            stop_price=float(data["stop_price"]), r_unit=float(data["r_unit"]),
            highest_close=float(data["highest_close"]),
            tranches=list(data.get("tranches", [])),
            half_sold=bool(data.get("half_sold", False)),
            days_held=int(data.get("days_held", 0)),
            last_date=str(data.get("last_date", "")),
            below_ma_days=int(data.get("below_ma_days", 0)),
            pending_exit=data.get("pending_exit"),
            actions=list(data.get("actions", [])),
        )


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def initial_stop(entry_price: float, atr14: float, cfg: Config) -> tuple[float, float]:
    """D = clip(2.0 × ATR14 / 진입가, 8%, 22%) → (D, 손절가)."""
    if entry_price <= 0:
        raise ValueError("진입가가 0 이하입니다.")
    if atr14 <= 0:
        raise ValueError("ATR 이 0 이하입니다 — 손절폭을 만들 수 없습니다.")
    risk = cfg.risk
    d = clamp(risk.stop_atr_mult * atr14 / entry_price, risk.stop_min_pct, risk.stop_max_pct)
    return d, round(entry_price * (1.0 - d))


def new_position(*, symbol: str, entry_date: str, entry_price: float, qty: int,
                 atr14: float, cfg: Config, tranches: Sequence[dict] | None = None) -> Position:
    d, stop = initial_stop(entry_price, atr14, cfg)
    return Position(
        symbol=symbol, entry_date=entry_date, qty=int(qty), avg_price=float(entry_price),
        initial_stop_pct=d, stop_price=float(stop), r_unit=entry_price * d,
        highest_close=float(entry_price), tranches=list(tranches or []),
        last_date=entry_date,
    )


def evaluate_day(position: Position, bar: Bar, *, ma20: float | None, atr14: float,
                 cfg: Config) -> tuple[list[Action], Position]:
    """하루 봉을 받아 (액션 목록, 갱신된 포지션)을 돌려준다.

    순서
      0) 어제 남긴 '다음 날 시가 청산'(추세이탈·시간청산)을 **시가**에 체결.
      1) 손절(장중 저가). 시가가 손절가 아래면 시가 체결(갭 손절).
      2) 절반 익절(+2R, 장중 고가).
      3) 본절 이동(+1R 종가) → 4) 추적 손절(+1.5R 이후, 고점 종가 − 2.5×ATR).
      5) MA20 2일 연속 이탈 → 다음 날 시가 청산 예약.
      6) 20거래일 → 다음 날 시가 청산 예약.
    """
    if bar.date <= position.last_date:
        raise ValueError(f"봉 날짜가 포지션 기준일보다 앞섭니다: {bar.date} <= {position.last_date}")
    risk = cfg.risk
    actions: list[Action] = []
    pos = replace(position, actions=list(position.actions))

    # 0) 예약 청산은 시가 체결
    if pos.pending_exit:
        reason = pos.pending_exit
        actions.append(Action(bar.date, reason, pos.qty, bar.open,
                              f"{reason} 예약 청산 — 시가 체결"))
        pos.qty = 0
        pos.pending_exit = None
        pos.last_date = bar.date
        pos.actions.extend(a.to_dict() for a in actions)
        return actions, pos

    pos.days_held += 1
    pos.last_date = bar.date

    # 1) 손절 — 같은 봉 목표가보다 먼저 본다
    if bar.low <= pos.stop_price:
        fill = min(bar.open, pos.stop_price)
        kind = "gap_stop" if bar.open < pos.stop_price else "stop"
        actions.append(Action(bar.date, kind, pos.qty, fill,
                              f"손절가 {pos.stop_price:,.0f} 이탈 — {'시가' if kind == 'gap_stop' else '손절가'} 체결"))
        pos.qty = 0
        pos.actions.extend(a.to_dict() for a in actions)
        return actions, pos

    # 2) 1차 익절 (+2R, 절반)
    target = pos.avg_price * (1.0 + risk.take_profit_r * pos.initial_stop_pct)
    if not pos.half_sold and bar.high >= target and pos.qty >= 2:
        sell_qty = max(1, int(pos.qty * risk.take_profit_fraction))
        actions.append(Action(bar.date, "take_profit", sell_qty, round(target),
                              f"+{risk.take_profit_r:.1f}R 목표 {target:,.0f} — {sell_qty}주 절반 익절"))
        pos.qty -= sell_qty
        pos.half_sold = True

    # 3) 본절 이동 (+1R 종가)
    be_trigger = pos.avg_price * (1.0 + risk.breakeven_r * pos.initial_stop_pct)
    if bar.close >= be_trigger and pos.stop_price < pos.avg_price:
        actions.append(Action(bar.date, "breakeven", pos.qty, pos.avg_price,
                              f"+{risk.breakeven_r:.1f}R 도달 — 손절가를 진입가로 올림"))
        pos.stop_price = pos.avg_price

    # 4) 추적 손절 (+1.5R 이후, 고점 종가 − 2.5×ATR)
    pos.highest_close = max(pos.highest_close, bar.close)
    if pos.highest_close >= pos.avg_price * (1.0 + risk.trail_start_r * pos.initial_stop_pct):
        trailed = pos.highest_close - risk.trail_atr_mult * atr14
        if trailed > pos.stop_price:
            actions.append(Action(bar.date, "trail", pos.qty, round(trailed),
                                  f"추적 손절 {trailed:,.0f} (고점 {pos.highest_close:,.0f} − {risk.trail_atr_mult}×ATR)"))
            pos.stop_price = round(trailed)

    # 5) MA20 2일 연속 이탈
    if ma20 is not None:
        pos.below_ma_days = pos.below_ma_days + 1 if bar.close < ma20 else 0
        if pos.below_ma_days >= risk.trend_exit_days:
            actions.append(Action(bar.date, "trend_exit", pos.qty, None,
                                  f"MA{risk.trend_exit_ma} {risk.trend_exit_days}일 연속 이탈 — 다음 날 시가 전량 청산 예약"))
            pos.pending_exit = "trend_exit"

    # 6) 시간 청산
    if pos.days_held >= risk.time_exit_days and pos.qty > 0:
        actions.append(Action(bar.date, "time_exit", pos.qty, None,
                              f"{risk.time_exit_days}거래일 경과 — 다음 날 시가 전량 청산 예약"))
        pos.pending_exit = "time_exit"

    pos.actions.extend(a.to_dict() for a in actions)
    return actions, pos


def evaluate_series(position: Position, bars: Sequence[Bar], ma20_series: Sequence[float | None],
                    atr_series: Sequence[float | None], cfg: Config) -> tuple[list[Action], Position]:
    """여러 봉을 순서대로 평가한다(백테스트·재현용). 날짜는 position.entry_date 이후만."""
    actions: list[Action] = []
    pos = position
    for i, bar in enumerate(bars):
        if bar.date <= pos.last_date or pos.qty <= 0:
            continue
        atr = atr_series[i] or atr_series[-1] or 0.0
        if atr <= 0:
            continue
        step, pos = evaluate_day(pos, bar, ma20=ma20_series[i], atr14=atr, cfg=cfg)
        actions.extend(step)
    return actions, pos
