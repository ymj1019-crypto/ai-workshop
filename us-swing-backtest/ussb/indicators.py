"""지표 — 순수 함수. 설계 §8.2 재현 명세의 정의를 따른다.

    SMA200  : 단순이동평균
    ATR(14) : 최근 14개 TR의 단순평균(TR = max(h-l, |h-c_prev|, |l-c_prev|))
    RSI(2)  : Wilder
    Donchian(20) : max(high[t-20..t-1]) — 당일 봉 제외(미래참조 방지)
"""
from __future__ import annotations

from .data import Bar


def sma(values: list[float], n: int) -> float | None:
    if len(values) < n or n <= 0:
        return None
    return sum(values[-n:]) / n


def true_ranges(bars: list[Bar]) -> list[float]:
    out: list[float] = []
    for i, b in enumerate(bars):
        if i == 0:
            out.append(b.high - b.low)
            continue
        prev_close = bars[i - 1].close
        out.append(max(b.high - b.low, abs(b.high - prev_close), abs(b.low - prev_close)))
    return out


def atr(bars: list[Bar], n: int = 14) -> float | None:
    """최근 n개 TR 단순평균. bars는 최소 n+1개(전일 종가 필요) 필요."""
    if len(bars) < n + 1:
        return None
    trs = true_ranges(bars)
    window = trs[-n:]
    return sum(window) / len(window)


def rsi(closes: list[float], n: int = 2) -> float | None:
    """Wilder RSI."""
    if len(closes) < n + 1:
        return None
    gains = 0.0
    losses = 0.0
    for i in range(1, n + 1):
        ch = closes[i] - closes[i - 1]
        if ch >= 0:
            gains += ch
        else:
            losses -= ch
    avg_gain = gains / n
    avg_loss = losses / n
    # 이후 구간 Wilder 평활
    for i in range(n + 1, len(closes)):
        ch = closes[i] - closes[i - 1]
        gain = max(ch, 0.0)
        loss = max(-ch, 0.0)
        avg_gain = (avg_gain * (n - 1) + gain) / n
        avg_loss = (avg_loss * (n - 1) + loss) / n
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def donchian_high(bars: list[Bar], n: int = 20) -> float | None:
    """bars의 **마지막 봉을 제외한** 직전 n개 고가의 최댓값."""
    if len(bars) < n + 1:
        return None
    return max(b.high for b in bars[-n - 1:-1])


def donchian_low(bars: list[Bar], n: int = 20) -> float | None:
    if len(bars) < n + 1:
        return None
    return min(b.low for b in bars[-n - 1:-1])


def pct_return(closes: list[float], lookback: int) -> float | None:
    """closes[-1] / closes[-1-lookback] - 1."""
    if len(closes) < lookback + 1:
        return None
    base = closes[-1 - lookback]
    if not base:
        return None
    return closes[-1] / base - 1.0
