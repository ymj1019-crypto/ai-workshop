"""지표 — 일봉에서 MA·Wilder ATR14·RSI14·거래대금을 계산한다.

mugeuk-protina-1y-watchlist-20261207.md 부록 A 계산식을 그대로 옮겼다.
여기 함수는 순수 함수이고, 봉 목록은 **날짜 오름차순**으로 들어온다고 가정한다
(내림차순·중복 날짜는 `validate_bars` 가 거부한다).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Sequence


@dataclass(frozen=True)
class Bar:
    date: str          # YYYY-MM-DD
    open: float
    high: float
    low: float
    close: float
    volume: float

    @property
    def turnover(self) -> float:
        return self.close * self.volume


class BarError(ValueError):
    """봉 데이터가 지표 전제를 만족하지 못한다."""


def validate_bars(bars: Sequence[Bar], *, need: int) -> None:
    if len(bars) < need:
        raise BarError(f"봉 {len(bars)}개 — 최소 {need}개가 필요합니다(지표 워밍업).")
    prev = ""
    for bar in bars:
        if len(bar.date) != 10 or bar.date[4] != "-" or bar.date[7] != "-":
            raise BarError(f"날짜 형식이 YYYY-MM-DD 가 아닙니다: {bar.date!r}")
        if bar.date <= prev:
            raise BarError(f"봉 날짜가 오름차순이 아니거나 중복입니다: {bar.date!r}")
        prev = bar.date
        if not all(math.isfinite(v) for v in (bar.open, bar.high, bar.low, bar.close, bar.volume)):
            raise BarError(f"{bar.date} 봉에 유한수가 아닌 값이 있습니다.")
        if bar.high < bar.low or bar.close <= 0 or bar.high <= 0 or bar.low <= 0:
            raise BarError(f"{bar.date} 봉의 고저·종가가 올바르지 않습니다.")


def sma(bars: Sequence[Bar], n: int, *, index: int = -1) -> float:
    """단순이동평균. index=-1 이면 마지막 봉."""
    if n < 1:
        raise BarError("이동평균 기간은 1 이상입니다.")
    end = len(bars) + index + 1 if index < 0 else index + 1
    if end - n < 0:
        raise BarError(f"MA{n} 계산에 봉이 부족합니다.")
    segment = bars[end - n:end]
    return sum(b.close for b in segment) / n


def true_ranges(bars: Sequence[Bar]) -> list[float]:
    out = []
    for i in range(1, len(bars)):
        h, l, prev_close = bars[i].high, bars[i].low, bars[i - 1].close
        out.append(max(h - l, abs(h - prev_close), abs(l - prev_close)))
    return out


def wilder_atr(bars: Sequence[Bar], n: int = 14) -> float:
    trs = true_ranges(bars)
    if len(trs) < n:
        raise BarError(f"ATR{n} 계산에 봉이 부족합니다.")
    atr = sum(trs[:n]) / n
    for tr in trs[n:]:
        atr = (atr * (n - 1) + tr) / n
    return atr


def wilder_rsi(bars: Sequence[Bar], n: int = 14) -> float:
    if len(bars) <= n:
        raise BarError(f"RSI{n} 계산에 봉이 부족합니다.")
    gains, losses = [], []
    for i in range(1, len(bars)):
        change = bars[i].close - bars[i - 1].close
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    avg_gain = sum(gains[:n]) / n
    avg_loss = sum(losses[:n]) / n
    for g, l in zip(gains[n:], losses[n:]):
        avg_gain = (avg_gain * (n - 1) + g) / n
        avg_loss = (avg_loss * (n - 1) + l) / n
    if avg_gain + avg_loss == 0:
        return 50.0
    return 100.0 * avg_gain / (avg_gain + avg_loss)


def avg_turnover(bars: Sequence[Bar], n: int = 20) -> float:
    if len(bars) < n:
        raise BarError(f"거래대금 {n}일 평균에 봉이 부족합니다.")
    return sum(b.turnover for b in bars[-n:]) / n


def avg_volume(bars: Sequence[Bar], n: int = 20) -> float:
    if len(bars) < n:
        raise BarError(f"거래량 {n}일 평균에 봉이 부족합니다.")
    return sum(b.volume for b in bars[-n:]) / n


@dataclass(frozen=True)
class Snapshot:
    """한 시점의 지표 묶음. 리포트·계획·로그가 같은 값을 쓰도록 한 곳에서 만든다."""

    date: str
    close: float
    ma5: float
    ma10: float
    ma20: float
    ma60: float
    gap_ma5_pct: float
    gap_ma20_pct: float
    gap_ma60_pct: float
    atr14: float
    atr14_pct: float
    rsi14: float
    avg_turnover_20: float
    avg_volume_20: float
    high20: float
    low20: float

    def to_dict(self) -> dict:
        return {
            "date": self.date, "close": self.close,
            "ma5": self.ma5, "ma10": self.ma10, "ma20": self.ma20, "ma60": self.ma60,
            "gap_ma5_pct": self.gap_ma5_pct, "gap_ma20_pct": self.gap_ma20_pct,
            "gap_ma60_pct": self.gap_ma60_pct,
            "atr14": self.atr14, "atr14_pct": self.atr14_pct, "rsi14": self.rsi14,
            "avg_turnover_20": self.avg_turnover_20, "avg_volume_20": self.avg_volume_20,
            "high20": self.high20, "low20": self.low20,
        }


def snapshot(bars: Sequence[Bar]) -> Snapshot:
    validate_bars(bars, need=61)
    last = bars[-1]
    ma5 = sma(bars, 5)
    ma10 = sma(bars, 10)
    ma20 = sma(bars, 20)
    ma60 = sma(bars, 60)
    atr = wilder_atr(bars, 14)
    window = bars[-20:]
    return Snapshot(
        date=last.date,
        close=last.close,
        ma5=ma5, ma10=ma10, ma20=ma20, ma60=ma60,
        gap_ma5_pct=(last.close / ma5 - 1.0) * 100.0,
        gap_ma20_pct=(last.close / ma20 - 1.0) * 100.0,
        gap_ma60_pct=(last.close / ma60 - 1.0) * 100.0,
        atr14=atr,
        atr14_pct=atr / last.close * 100.0,
        rsi14=wilder_rsi(bars, 14),
        avg_turnover_20=avg_turnover(bars, 20),
        avg_volume_20=avg_volume(bars, 20),
        high20=max(b.high for b in window),
        low20=min(b.low for b in window),
    )


def ma_series(bars: Sequence[Bar], n: int) -> list[float | None]:
    """각 봉 시점의 MA — 상태 머신이 'MA20 아래 2일 연속'을 볼 때 쓴다."""
    out: list[float | None] = []
    running = 0.0
    for i, bar in enumerate(bars):
        running += bar.close
        if i >= n:
            running -= bars[i - n].close
        out.append(running / n if i >= n - 1 else None)
    return out


def atr_series(bars: Sequence[Bar], n: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(bars)
    trs = true_ranges(bars)
    if len(trs) < n:
        return out
    atr = sum(trs[:n]) / n
    out[n] = atr
    for i in range(n + 1, len(bars)):
        atr = (atr * (n - 1) + trs[i - 1]) / n
        out[i] = atr
    return out
