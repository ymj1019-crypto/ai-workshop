"""1분봉 버퍼 — VWAP·10분 고점·RVOL·눌림 패턴 (설계 §2.4, 부록 A).

계산 규칙(§4.2 룩어헤드 방지와 함께 읽을 것)
  * 모든 값은 **지금까지 들어온 봉**만으로 계산한다(L1). 당일 고가·저가도 진행값이다.
  * `VWAP = Σ(봉 종가 × 그 분 거래량) / Σ(그 분 거래량)`. 1분봉 OHLC 가 없는 소스(네이버)는
    종가를 그 분 대표가로 쓴다 — 실제 체결단가 분포와의 차이는 README §한계에 적었다.
  * `RVOL = (당일 누적거래량 / 20일 평균 일거래량) / max(경과분/390, 0.05)`.
  * 누적 거래량·거래대금·당일 고가는 봉을 넣을 때 갱신한다(봉마다 다시 더하지 않는다 —
    4,500봉 리허설에서 O(n²) 가 되면 판정을 390번 할 수 없다).
"""
from __future__ import annotations

from dataclasses import dataclass

from .clock import elapsed_fraction

SESSIONS_PER_DAY = 390


@dataclass(frozen=True)
class Bar:
    hhmm: int
    open: float
    high: float
    low: float
    close: float
    volume: int = 0
    cum_volume: int = 0
    cum_turnover: float = 0.0

    @property
    def turnover(self) -> float:
        return float(self.close) * float(max(0, self.volume))

    @property
    def filled(self) -> bool:
        return self.volume > 0 or self.cum_volume > 0

    def to_dict(self) -> dict:
        return {"t": self.hhmm, "o": self.open, "h": self.high, "l": self.low,
                "c": self.close, "v": self.volume, "cv": self.cum_volume}


def bar_from_close(hhmm: int, close: float, volume: int, *, prev_close: float | None = None,
                   cum_volume: int = 0) -> Bar:
    """종가·분당 거래량만 있는 소스 → 봉. 시가는 직전 종가(첫 봉은 종가)로 둔다.

    고가·저가를 종가로 두면 장중 터치 판정이 **늦어지는 쪽**(보수적)으로 기운다.
    """
    open_price = float(prev_close) if prev_close else float(close)
    return Bar(hhmm=int(hhmm), open=open_price, high=float(close), low=float(close),
               close=float(close), volume=int(max(0, volume)), cum_volume=int(max(0, cum_volume)))


@dataclass(frozen=True)
class Pullback:
    """최근 창에서 고점 → 눌림 → 재돌파 후보(설계 §2.4 C5, §2.5 F3)."""

    peak: float
    peak_hhmm: int
    trough: float
    depth_pct: float
    bars_since_peak: int

    def rebreak(self, price: float) -> bool:
        return float(price) > self.peak


class MinuteState:
    """한 종목의 당일 누적 상태. 봉을 하나씩 넣으며 진행값을 낸다."""

    def __init__(self) -> None:
        self.bars: list[Bar] = []
        self._cum_volume: list[int] = [0]
        self._cum_turnover: list[float] = [0.0]
        self._high = 0.0

    # ------------------------------------------------------------ 넣기
    def add(self, bar: Bar) -> Bar:
        if self.bars and bar.hhmm <= self.bars[-1].hhmm:
            raise ValueError(f"봉 시각이 뒤로 갑니다: {bar.hhmm} ≤ {self.bars[-1].hhmm}")
        self.bars.append(bar)
        self._cum_volume.append(self._cum_volume[-1] + max(0, int(bar.volume)))
        self._cum_turnover.append(self._cum_turnover[-1] + bar.turnover)
        self._high = max(self._high, float(bar.high))
        return bar

    def extend_close(self, hhmm: int, close: float, volume: int, *, cum_volume: int = 0) -> Bar:
        prev = self.bars[-1].close if self.bars else None
        return self.add(bar_from_close(hhmm, close, volume, prev_close=prev, cum_volume=cum_volume))

    # ------------------------------------------------------------ 진행값
    def __len__(self) -> int:
        return len(self.bars)

    @property
    def last(self) -> Bar | None:
        return self.bars[-1] if self.bars else None

    @property
    def price(self) -> float:
        return float(self.bars[-1].close) if self.bars else 0.0

    @property
    def hhmm(self) -> int:
        return self.bars[-1].hhmm if self.bars else 0

    @property
    def day_open(self) -> float:
        return float(self.bars[0].open) if self.bars else 0.0

    @property
    def day_high(self) -> float:
        return self._high

    @property
    def day_low(self) -> float:
        return min((b.low for b in self.bars), default=0.0)

    @property
    def day_volume(self) -> int:
        return int(self._cum_volume[-1])

    @property
    def day_turnover(self) -> float:
        return float(self._cum_turnover[-1])

    def vwap(self) -> float:
        volume = self._cum_volume[-1]
        if volume <= 0:
            return self.price
        return self._cum_turnover[-1] / volume

    def vwap_at(self, index_from_end: int) -> float:
        """`index_from_end` 봉 전 시점까지의 VWAP(기울기 계산용)."""
        keep = len(self.bars) - int(index_from_end)
        if keep <= 0:
            return self.price
        volume = self._cum_volume[keep]
        if volume <= 0:
            return float(self.bars[keep - 1].close)
        return self._cum_turnover[keep] / volume

    def vwap_slope(self, window: int = 5) -> float:
        """VWAP 5분 기울기(현재 − window분 전). 창이 모자라면 있는 만큼."""
        if len(self.bars) < 2:
            return 0.0
        span = min(int(window), len(self.bars) - 1)
        return self.vwap() - self.vwap_at(span)

    def high_last(self, count: int) -> float:
        subset = self.bars[-int(count):] if count > 0 else self.bars
        return max((b.high for b in subset), default=0.0)

    def turnover_last(self, count: int) -> float:
        subset = self.bars[-int(count):] if count > 0 else self.bars
        return float(sum(b.turnover for b in subset))

    def vwap_below_streak(self) -> int:
        """1분봉 종가가 VWAP 아래였던 **연속** 봉 수(E3).

        봉마다 "그 시점까지의 VWAP"이 필요하므로 접두합을 뒤에서부터 훑는다.
        """
        streak = 0
        for index in range(len(self.bars) - 1, -1, -1):
            total = self._cum_volume[index + 1]
            vwap = (self._cum_turnover[index + 1] / total) if total > 0 \
                else float(self.bars[index].close)
            if self.bars[index].close < vwap:
                streak += 1
            else:
                break
        return streak

    def empty_streak(self) -> int:
        """거래량 0인 봉이 연속 몇 개인가(F6 거래정지·단일가 대체 판정)."""
        streak = 0
        for bar in reversed(self.bars):
            if bar.volume > 0:
                break
            streak += 1
        return streak

    def up_streak(self) -> int:
        """직전 봉 대비 상승 마감이 몇 번 연속인가(F2 추격 판정)."""
        streak = 0
        for i in range(len(self.bars) - 1, 0, -1):
            if self.bars[i].close > self.bars[i - 1].close:
                streak += 1
            else:
                break
        return streak

    # ------------------------------------------------------------ 눌림
    def pullback(self, lookback_min: int, min_pct: float) -> Pullback | None:
        """직전 `lookback_min`분에서 **고점 → −min_pct 이상 눌림**이 있었는가(C5/F3).

        현재 봉을 창에서 빼는 이유: 현재 봉은 `P > 고점`(재돌파)을 판정하는 봉이라 창에 넣으면
        `고점 ≥ P` 가 항상 참이 되어 재돌파가 영원히 성립하지 않는다.
        고점은 **창의 최고점**이 먼저고, 그 뒤에 눌림이 없으면(방금 신고가) 그 앞의 국소 고점
        중 가장 최근 것을 쓴다 — 2026-12-14 09:22 처럼 신고가 직후 한 칸 쉬는 자리를 잡기 위해서다.
        """
        if len(self.bars) < 3:
            return None
        window = self.bars[-(int(lookback_min) + 1):-1]
        if len(window) < 2:
            return None

        def make(index: int) -> Pullback | None:
            peak = float(window[index].high)
            after = window[index + 1:]
            if not after or peak <= 0:
                return None
            trough = min(float(b.low) for b in after)
            depth = (peak - trough) / peak * 100.0
            if depth < float(min_pct):
                return None
            return Pullback(peak=peak, peak_hhmm=window[index].hhmm, trough=trough,
                            depth_pct=depth, bars_since_peak=len(after))

        top = max(range(len(window)), key=lambda i: window[i].high)
        if top < len(window) - 1:
            found = make(top)
            if found is not None:
                return found
        for index in range(len(window) - 2, 0, -1):
            bar = window[index]
            if bar.high >= window[index - 1].high and bar.high >= window[index + 1].high:
                found = make(index)
                if found is not None:
                    return found
        return None

    def day_high_age(self) -> int:
        """당일 고가가 형성된 뒤 지난 봉 수(현재 봉 포함)."""
        if not self.bars:
            return 0
        peak_idx = max(range(len(self.bars)), key=lambda i: self.bars[i].high)
        return len(self.bars) - 1 - peak_idx

    def snapshot(self) -> dict:
        return {"hhmm": self.hhmm, "price": self.price, "open": self.day_open,
                "high": self.day_high, "low": self.day_low, "volume": self.day_volume,
                "turnover": round(self.day_turnover), "vwap": round(self.vwap(), 2),
                "bars": len(self.bars)}


def rvol(day_volume: float, avg_daily_volume: float, hhmm: int) -> float:
    """시간가중 상대거래량(설계 §2.4 C1). 평균이 0이면 0(진입 불가로 이어진다)."""
    if avg_daily_volume <= 0:
        return 0.0
    return (float(day_volume) / float(avg_daily_volume)) / elapsed_fraction(hhmm)


def avg_minute_turnover(avg_daily_turnover: float, sessions: int = SESSIONS_PER_DAY) -> float:
    if avg_daily_turnover <= 0:
        return 0.0
    return float(avg_daily_turnover) / float(sessions)


def turnover_ratio(state: MinuteState, avg_minute: float, window: int) -> float:
    """최근 `window`분 거래대금 / 20일 평균 분당 거래대금(설계 §2.4 C2)."""
    if avg_minute <= 0:
        return 0.0
    return state.turnover_last(window) / avg_minute
