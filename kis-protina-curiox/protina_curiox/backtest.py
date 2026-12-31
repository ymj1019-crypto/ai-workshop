"""1년 재현 백테스트 — mugeuk 명세(B안: 코스닥 MA60 + 눌림 재돌파) 단일 종목 원장.

리포트 숫자를 만드는 계산기이자, 프로그램 규칙이 명세와 어긋나지 않았는지 확인하는 장치다.
룩어헤드 없음: **t일 확정 종가로 신호 → t+1 시가 체결**. 계좌는 100에서 시작하고,
비중은 명세 §2.5 의 `min(20%, 2.0%/D)` 를 쓴다(현금 수익률 0%).

비용(가정값): 위탁 0.015%/매수·매도, 증권거래세 0.15%/매도, 슬리피지 0.15%/매수·매도
→ 왕복 약 0.48%. 스트레스는 2배(0.030/0.30/0.30).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Sequence

from .config import Config
from .indicators import Bar, atr_series, ma_series, sma, wilder_atr
from .risk import evaluate_day, new_position
from .signals import blackout_reason, ma20_band_reason, market_filter as evaluate_market, surge_reason

UNITS = 100  # 포지션을 100단위로 두면 '절반 익절'이 정확히 50단위가 된다


@dataclass
class Trade:
    symbol: str
    signal_date: str
    entry_date: str
    entry_price: float
    exit_date: str
    exit_price: float
    weight: float
    return_pct: float
    r_multiple: float
    days_held: int
    exit_reason: str

    def to_dict(self) -> dict:
        return self.__dict__.copy()


@dataclass
class BacktestResult:
    symbol: str
    start: str
    end: str
    trades: list[Trade] = field(default_factory=list)
    signals: int = 0
    blocked_market: int = 0
    blocked_overheat: int = 0
    blocked_liquidity: int = 0
    total_return_pct: float = 0.0
    mdd_pct: float = 0.0
    win_rate: float = 0.0
    profit_factor: float | None = None
    avg_r: float = 0.0
    avg_days: float = 0.0
    exposure_pct: float = 0.0
    buy_and_hold_pct: float = 0.0
    equity: list[tuple[str, float]] = field(default_factory=list)
    blocked_blackout: int = 0
    blocked_surge: int = 0

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol, "start": self.start, "end": self.end,
            "trades": [t.to_dict() for t in self.trades],
            "signals": self.signals, "blocked_market": self.blocked_market,
            "blocked_overheat": self.blocked_overheat,
            "blocked_liquidity": self.blocked_liquidity,
            "blocked_blackout": self.blocked_blackout, "blocked_surge": self.blocked_surge,
            "total_return_pct": self.total_return_pct, "mdd_pct": self.mdd_pct,
            "win_rate": self.win_rate, "profit_factor": self.profit_factor,
            "avg_r": self.avg_r, "avg_days": self.avg_days,
            "exposure_pct": self.exposure_pct, "buy_and_hold_pct": self.buy_and_hold_pct,
        }


def _signal(bars: Sequence[Bar], i: int, cfg: Config, *, pullback_only: bool = True,
            day: str | None = None) -> tuple[bool, str]:
    """i번 봉 종가로 신호를, 다음 봉 날짜로 블랙아웃을 판정한다."""
    if day is None:
        day = bars[i + 1].date if i + 1 < len(bars) else bars[i].date
    if blackout_reason(cfg, day):
        return False, "blocked_blackout"
    e = cfg.entry
    close, prev = bars[i].close, bars[i - 1].close
    if surge_reason(close, prev, cfg):
        return False, "blocked_surge"
    ma5 = sma(bars[: i + 1], 5)
    ma10 = sma(bars[: i + 1], 10)
    ma20 = sma(bars[: i + 1], 20)
    ma60 = sma(bars[: i + 1], 60)
    if ma20_band_reason(close, ma20, cfg) or not (close > ma20 and ma20 > ma60):
        return False, "no_signal"
    change = (close / prev - 1) * 100
    below = any(bars[i - k].close < sma(bars[: i - k + 1], 5) for k in (1, 2))
    pull_ok = (close > ma5 and below and close > prev and e.min_change_pct <= change <= e.max_change_pct
               and close >= 0.97 * ma20
               and min(bars[i].low, bars[i - 1].low) <= 1.04 * ma10)
    if pullback_only and not pull_ok:
        return False, "no_signal"
    change5 = (close / bars[i - 5].close - 1) * 100
    if change > e.overheat_max_change_pct or change5 > e.overheat_max_5d_pct:
        return False, "blocked_overheat"
    if (close / ma20 - 1) * 100 > e.overheat_max_ma20_gap_pct:
        return False, "blocked_overheat"
    from .indicators import wilder_rsi
    if wilder_rsi(bars[: i + 1], 14) > e.overheat_max_rsi:
        return False, "blocked_overheat"
    turnover = sum(b.close * b.volume for b in bars[i - 19: i + 1]) / 20
    if turnover < e.liquidity_min_eok * 1e8:
        return False, "blocked_liquidity"
    return True, "pullback"


def run_backtest(bars: Sequence[Bar], market_bars: Sequence[Bar], cfg: Config,
                 *, symbol: str = "", start: str | None = None, end: str | None = None,
                 market_filter: bool = True, stress_costs: bool = False) -> BacktestResult:
    """1년 단일 종목 원장. 신호 t일 종가 → t+1 시가 체결, 비중 min(20%, 2%/D)."""
    if len(bars) < 61:
        raise ValueError("백테스트에는 최소 61봉이 필요합니다.")
    start = start or bars[0].date
    end = end or bars[-1].date
    commission = 0.00030 if stress_costs else 0.00015
    tax = 0.0030 if stress_costs else 0.0015
    slippage = 0.0030 if stress_costs else 0.0015
    sell_cost = commission + tax + slippage

    ma20_all = ma_series(bars, 20)
    atr_all = atr_series(bars, 14)
    result = BacktestResult(symbol=symbol, start=start, end=end)

    equity = 100.0
    position = None
    weight = 0.0
    entry_cost = 0.0
    pending = None
    days_in_market = 0

    def market_ok(date: str) -> bool:
        if not market_filter:
            return True
        return evaluate_market([b for b in market_bars if b.date <= date], cfg).ok

    def open_trade(bar: Bar, sig: dict) -> None:
        nonlocal position, weight, entry_cost
        fill = bar.open * (1 + slippage)
        position = new_position(symbol=symbol or "?", entry_date=bar.date, entry_price=fill,
                                qty=UNITS, atr14=sig["atr"], cfg=cfg)
        weight = min(0.20, 0.02 / position.initial_stop_pct)
        entry_cost = fill * (1 + commission)
        result.trades.append(Trade(symbol=symbol or "?", signal_date=sig["signal_date"],
                                   entry_date=bar.date, entry_price=fill, exit_date="",
                                   exit_price=0.0, weight=weight, return_pct=0.0,
                                   r_multiple=0.0, days_held=0, exit_reason=""))

    for i, bar in enumerate(bars):
        if bar.date < start or bar.date > end:
            continue

        # 1) 전날 신호 체결(시가) + 진입 당일 손절
        if pending is not None and position is None:
            gap = (bar.open / pending["signal_close"] - 1) * 100
            if gap > cfg.entry.gap_up_cancel_pct or gap < -cfg.entry.gap_down_cancel_pct:
                pending = None
            else:
                open_trade(bar, pending)
                pending = None
                trade = result.trades[-1]
                if bar.low <= position.stop_price:
                    px = min(bar.open, position.stop_price)
                    trade.exit_date = bar.date
                    trade.exit_price = px
                    trade.exit_reason = "gap_stop" if bar.open < position.stop_price else "stop"
                    trade.return_pct = px * (1 - sell_cost) / entry_cost - 1
                    trade.r_multiple = (px / position.avg_price - 1) / position.initial_stop_pct
                    trade.days_held = 0
                    equity *= (1 + weight * trade.return_pct)
                    position, weight = None, 0.0
                result.equity.append((bar.date, equity))
                continue

        # 2) 보유 평가
        if position is not None:
            days_in_market += 1
            actions, position = evaluate_day(position, bar, ma20=ma20_all[i],
                                             atr14=atr_all[i] or 1.0, cfg=cfg)
            trade = result.trades[-1]
            for action in actions:
                if (action.kind not in {"take_profit", "stop", "gap_stop", "trend_exit", "time_exit"}
                        or action.price is None or action.qty <= 0):
                    continue
                fraction = action.kind == "take_profit"
                fetch = action.price * (1 - sell_cost)
                if fraction:
                    trade.return_pct += (fetch / entry_cost - 1) * (action.qty / UNITS)
                else:
                    trade.exit_date = action.date
                    trade.exit_price = action.price
                    trade.exit_reason = action.kind
                    trade.return_pct += (fetch / entry_cost - 1) * (action.qty / UNITS)
                    trade.r_multiple = (action.price / position.avg_price - 1) / position.initial_stop_pct
            trade.days_held = position.days_held
            if position.qty <= 0:
                equity *= (1 + weight * trade.return_pct)
                position, weight = None, 0.0
            else:
                mark = bar.close * (1 - sell_cost)
                unreal = mark / entry_cost - 1
                result.equity.append((bar.date, equity * (1 + weight * max(unreal, -1.0))))
            continue

        # 3) 신규 신호
        result.equity.append((bar.date, equity))
        if i < 61 or i + 1 >= len(bars):
            continue
        ok, reason = _signal(bars, i, cfg, day=bars[i + 1].date)
        if ok and not market_ok(bar.date):
            ok, reason = False, "blocked_market"
        if not ok:
            if reason == "blocked_market":
                result.blocked_market += 1
            elif reason == "blocked_overheat":
                result.blocked_overheat += 1
            elif reason == "blocked_liquidity":
                result.blocked_liquidity += 1
            elif reason == "blocked_blackout":
                result.blocked_blackout += 1
            elif reason == "blocked_surge":
                result.blocked_surge += 1
            continue
        result.signals += 1
        pending = {"signal_date": bar.date, "signal_close": bar.close,
                   "atr": wilder_atr(bars[: i + 1], 14)}

    # 열린 포지션은 종가 평가만(청산 표본 제외)
    if position is not None and result.trades:
        last = bars[-1]
        trade = result.trades[-1]
        remaining = position.qty / UNITS
        trade.return_pct += (last.close * (1 - sell_cost) / entry_cost - 1) * remaining
        trade.exit_date = f"{last.date}(미청산)"
        trade.exit_price = last.close
        trade.r_multiple = position.r_multiple(last.close)
        trade.days_held = position.days_held

    closed = [t for t in result.trades if t.exit_date and "미청산" not in t.exit_date]
    if closed:
        wins = [t for t in closed if t.return_pct > 0]
        losses = [t for t in closed if t.return_pct <= 0]
        result.win_rate = len(wins) / len(closed) * 100
        result.avg_r = sum(t.r_multiple for t in closed) / len(closed)
        result.avg_days = sum(t.days_held for t in closed) / len(closed)
        gross_win = sum(t.weight * t.return_pct for t in wins)
        gross_loss = -sum(t.weight * t.return_pct for t in losses)
        result.profit_factor = (gross_win / gross_loss) if gross_loss > 0 else None
    result.total_return_pct = equity - 100.0
    result.exposure_pct = days_in_market / max(1, len(result.equity)) * 100
    if result.equity:
        peak, mdd = 100.0, 0.0
        for _date, value in result.equity:
            peak = max(peak, value)
            mdd = max(mdd, (peak - value) / peak * 100)
        result.mdd_pct = mdd
    window = [b for b in bars if start <= b.date <= end]
    if len(window) >= 2:
        result.buy_and_hold_pct = (window[-1].close / window[0].close - 1) * 100
    return result


def daily_returns(bars: Sequence[Bar]) -> dict[str, float]:
    out = {}
    for i in range(1, len(bars)):
        if bars[i - 1].close:
            out[bars[i].date] = bars[i].close / bars[i - 1].close - 1.0
    return out


def correlation(a: dict[str, float], b: dict[str, float]) -> float | None:
    common = sorted(set(a) & set(b))
    if len(common) < 20:
        return None
    xs = [a[d] for d in common]
    ys = [b[d] for d in common]
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    vx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    vy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if vx == 0 or vy == 0:
        return None
    return cov / (vx * vy)
