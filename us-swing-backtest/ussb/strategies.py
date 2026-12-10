"""비교 대상 전략 4계열 + 참고 벤치마크.

① 코어 A 65/35            — QQQM/SPYM 65% + SGOV 35%, 위험자산은 M12 선택, 밴드 5%p
② 무극이 C1               — 월간 6·12개월 모멘텀 + SMA200 게이트, ATR 트레일(k)
③ A + 2배 레버리지 위성    — A 80~90% + SSO/QLD/TQQQ 10~20% (월간 레짐)
④ 저단가($10~$60) ETF 스윙 — Donchian20 돌파 + ATR 트레일, 주 1회 후보 스캔

모든 전략은 ``on_close(ctx)``에서 목표 비중을 돌려준다. ``None``은 '변경 없음',
``{}``는 '전액 현금'이다. 신호는 종가, 체결은 다음 날 시가(엔진 담당).
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .engine import Context
from .indicators import atr, donchian_high, pct_return, sma


# ────────────────────────────────────────────────────────────────
# 공통 보조
# ────────────────────────────────────────────────────────────────
def _apply_band(targets: dict[str, float], current: dict[str, float], band: float) -> dict[str, float]:
    """월말 밴드. 밴드 안인 다리는 현재 비중을 유지하고, 거래하는 다리에 남는 몫을 배분한다.

    `usdm/strategy.py:apply_band`와 같은 규칙(합계 1 유지, 목표에 없는 보유는 0으로 청산).
    """
    out = dict(targets)
    kept = [tk for tk in targets if abs(targets[tk] - current.get(tk, 0.0)) <= band]
    trading = [tk for tk in targets if tk not in kept]
    for tk in kept:
        out[tk] = current.get(tk, 0.0)
    for tk, w in current.items():
        if tk not in out and w > 1e-9:
            out[tk] = 0.0
    if not trading:
        return out
    remainder = sum(targets.values()) - sum(out[tk] for tk in kept)
    tsum = sum(targets[tk] for tk in trading)
    for tk in trading:
        out[tk] = round(remainder * (targets[tk] / tsum), 6) if tsum else 0.0
    return {k: v for k, v in out.items() if v > 1e-9}


# ────────────────────────────────────────────────────────────────
# ① 코어 A 65/35
# ────────────────────────────────────────────────────────────────
@dataclass
class CoreA65:
    """미국 듀얼모멘텀 + 단기국채 완충.

    - 신호월말 t: M12(QQQ)·M12(SPY) 중 큰 쪽이 양수면 그 자산(실행 QQQM/SPYM),
      둘 다 음수면 M12(IEF) > 0일 때 IEF, 그것도 아니면 현금(완충 100% = SGOV).
    - 위험 65% / 완충 35%, 밴드 5%p.
    """

    name: str = "A 65/35"
    risk_ratio: float = 0.65
    band: float = 0.05
    lookback: int = 252
    risk_universe: tuple[tuple[str, str], ...] = (("QQQ", "QQQM"), ("SPY", "SPYM"))
    defensive: str = "IEF"
    buffer: str = "SGOV"

    def warmup_days(self) -> int:
        return self.lookback + 10

    # 신호 -------------------------------------------------------
    def _pick(self, ctx: Context) -> tuple[str, str]:
        """(위험자산 실행티커, 사유) — 'CASH'면 (buffer, ...)."""
        m12: dict[str, float | None] = {}
        for sig, _ in self.risk_universe:
            closes = ctx.closes(sig, self.lookback + 1)
            m12[sig] = pct_return(closes, self.lookback) if closes else None
        def_closes = ctx.closes(self.defensive, self.lookback + 1)
        m12[self.defensive] = pct_return(def_closes, self.lookback) if def_closes else None

        avail = [(sig, v) for sig, v in m12.items() if sig in {"QQQ", "SPY"} and v is not None]
        if not avail:
            return self.buffer, "no_data"
        best_sig, best_v = max(avail, key=lambda kv: kv[1])
        if best_v > 0:
            return dict(self.risk_universe)[best_sig], f"{best_sig} M12 양수·최고"
        if m12.get(self.defensive) is not None and m12[self.defensive] > 0:
            return self.defensive, f"위험자산 음수 → {self.defensive}"
        return self.buffer, "위험·방어 모두 음수 → 현금"

    def _targets(self, ctx: Context) -> dict[str, float]:
        risk, _reason = self._pick(ctx)
        if risk == self.defensive:
            return {self.defensive: self.risk_ratio, self.buffer: 1.0 - self.risk_ratio}
        if risk == self.buffer:
            return {self.buffer: 1.0}
        return {risk: self.risk_ratio, self.buffer: 1.0 - self.risk_ratio}

    def on_close(self, ctx: Context) -> dict[str, float] | None:
        if not ctx.is_month_end():
            return None
        targets = self._targets(ctx)
        cur = ctx.current_weights()
        trading = [tk for tk in targets if abs(targets[tk] - cur.get(tk, 0.0)) > self.band]
        stray = [tk for tk, w in cur.items() if tk not in targets and w > 1e-6]
        if not trading and not stray:
            return None
        if self.band <= 0:
            return targets
        return _apply_band(targets, cur, self.band)


# ────────────────────────────────────────────────────────────────
# ② 무극이 C1 — 월간 모멘텀 + SMA200 게이트 (+ ATR 트레일)
# ────────────────────────────────────────────────────────────────
@dataclass
class MomentumC1:
    """월말에 6·12개월 등가중 모멘텀이 가장 큰 ETF 하나를 100% 보유.

    - 게이트: P_t > SMA200 그리고 score > 0. 통과 0개면 현금(BIL 스윕).
    - 매일: (k>0) 샹들리에 트레일 ``stop = max(stop_prev, 최고종가 − k×ATR14)``,
      ``P_t ≤ stop`` 또는 ``P_t < SMA200``이면 다음 시가 전량 청산.
    - 청산 후 다음 월말까지 재진입 금지(월말 판정에서만 진입).
    """

    name: str = "C1 k=없음"
    trail_atr: float = 0.0
    lookbacks: tuple[int, int] = (126, 252)
    ma: int = 200
    universe: tuple[tuple[str, str], ...] = (("QQQ", "QQQM"), ("SPY", "SPYM"))

    _target: str | None = field(default=None, init=False, repr=False)
    _high: float | None = field(default=None, init=False, repr=False)
    _stop: float | None = field(default=None, init=False, repr=False)
    _locked_month: str | None = field(default=None, init=False, repr=False)
    _entry: float | None = field(default=None, init=False, repr=False)

    def warmup_days(self) -> int:
        return max(self.lookbacks) + 10

    def _pick(self, ctx: Context) -> str | None:
        best: tuple[float, str] | None = None
        for sig, exe in self.universe:
            closes = ctx.closes(sig, self.lookbacks[1] + 1)
            if not closes:
                continue
            score = 0.5 * (pct_return(closes, self.lookbacks[0]) or 0.0) + 0.5 * (
                pct_return(closes, self.lookbacks[1]) or 0.0
            )
            ma = sma(closes, self.ma)
            if ma is None or closes[-1] <= ma or score <= 0:
                continue
            if best is None or score > best[0]:
                best = (score, exe)
        return best[1] if best else None

    def on_close(self, ctx: Context) -> dict[str, float] | None:
        # 1) 월말 판정
        if ctx.is_month_end():
            pick = self._pick(ctx)
            self._target = pick
            self._high = None
            self._stop = None
            self._entry = None
            self._locked_month = None
            return {pick: 1.0} if pick else {}

        # 2) 일간 청산 판정
        tk = self._target
        if not tk or ctx.qty(tk) <= 0:
            return None
        bars = ctx.bars(tk, max(self.ma, 30) + 1)
        if len(bars) < self.ma + 1:
            return None
        close = bars[-1].close
        ma = sma([b.close for b in bars], self.ma)
        if self._entry is None:
            self._entry = ctx.avg_cost(tk) or close
            self._high = max(self._entry, close)
        self._high = max(self._high or close, close)

        a = atr(bars, 14)
        if self.trail_atr > 0 and a:
            if self._stop is None:
                self._stop = self._entry - self.trail_atr * a
            self._stop = max(self._stop, self._high - self.trail_atr * a)

        hit_stop = self._stop is not None and close <= self._stop
        hit_regime = ma is not None and close < ma
        if hit_stop or hit_regime:
            self._target = None
            self._locked_month = ctx.date[:7]
            return {}
        return None


# ────────────────────────────────────────────────────────────────
# ③ 위성 C4 — 월간 레짐 + 레버리지 ETF
# ────────────────────────────────────────────────────────────────
@dataclass
class RegimeSatellite:
    """월말 레짐: QQQ > SMA200 그리고 0.5×M6 + 0.5×M12 > 0 → 레버리지 100%, 아니면 현금."""

    ticker: str = "SSO"
    name: str = "C4 SSO"
    signal: str = "QQQ"
    ma: int = 200

    def warmup_days(self) -> int:
        return 262

    def on_close(self, ctx: Context) -> dict[str, float] | None:
        if not ctx.is_month_end():
            return None
        closes = ctx.closes(self.signal, 253)
        if len(closes) < 253:
            return {}
        ma = sma(closes, self.ma)
        score = 0.5 * (pct_return(closes, 126) or 0.0) + 0.5 * (pct_return(closes, 252) or 0.0)
        if ma is not None and closes[-1] > ma and score > 0:
            return {self.ticker: 1.0}
        return {}


# ────────────────────────────────────────────────────────────────
# 조합 — 코어 + 위성
# ────────────────────────────────────────────────────────────────
@dataclass
class Blend:
    """두 전략의 목표 비중을 고정 비율로 합친다(월 1회 리밸런스).

    하위 전략이 ``None``(변경 없음)을 돌려주면 직전 목표를 유지한다.
    """

    name: str
    parts: list[tuple[float, object]]
    _last: list[dict[str, float] | None] = field(default_factory=list, init=False, repr=False)

    def __post_init__(self) -> None:
        self._last = [None] * len(self.parts)

    def warmup_days(self) -> int:
        return max(int(p.warmup_days()) for _, p in self.parts)

    def on_close(self, ctx: Context) -> dict[str, float] | None:
        updated = False
        for i, (_w, sub) in enumerate(self.parts):
            t = sub.on_close(ctx)
            if t is not None:
                self._last[i] = t
                updated = True
        if not updated:
            return None
        out: dict[str, float] = {}
        for (w, _sub), t in zip(self.parts, self._last):
            if not t:
                continue
            for tk, v in t.items():
                out[tk] = out.get(tk, 0.0) + w * v
        return {tk: v for tk, v in out.items() if v > 1e-9}


# ────────────────────────────────────────────────────────────────
# ④ 저단가($10~$60) ETF 스윙
# ────────────────────────────────────────────────────────────────
LOW_PRICE_UNIVERSE: tuple[str, ...] = (
    "XLF", "GDX", "SLV", "EWZ", "FXI", "EEM", "INDA", "KWEB", "ASHR", "EWG",
    "ARKK", "TNA", "SOXL", "UWM", "JEPI", "JEPQ", "SSO", "QLD",
)


@dataclass
class LowPriceSwing:
    """$10~$60 저단가 ETF를 주 1회 스캔해 Donchian20 돌파 1종목을 보유하는 스윙.

    - 진입: 주간 첫 거래일, P > SMA200, P > 직전 20일 고가, 10 ≤ P ≤ 60.
      후보 중 63일 수익률 1위 하나를 100% 매수(다음 시가).
    - 청산: 샹들리에 트레일(4.0×ATR14) 또는 P < SMA200 → 다음 시가 전량.
      청산 후 5거래일 쿨다운.
    """

    name: str = "저단가 ETF 스윙"
    universe: tuple[str, ...] = LOW_PRICE_UNIVERSE
    lookback_donchian: int = 20
    ma: int = 200
    trail_atr: float = 4.0
    min_price: float = 10.0
    max_price: float = 60.0
    cooldown_days: int = 5
    rank_lookback: int = 63

    _target: str | None = field(default=None, init=False, repr=False)
    _high: float | None = field(default=None, init=False, repr=False)
    _stop: float | None = field(default=None, init=False, repr=False)
    _entry: float | None = field(default=None, init=False, repr=False)
    _cooldown_until: int = field(default=-1, init=False, repr=False)
    _last_week: str | None = field(default=None, init=False, repr=False)

    def warmup_days(self) -> int:
        return self.ma + 15

    def _week_start(self, ctx: Context) -> bool:
        if ctx.index == 0:
            return True
        prev = ctx._cal[ctx.index - 1]
        import datetime as dt

        w_now = dt.date.fromisoformat(ctx.date).isocalendar()[:2]
        w_prev = dt.date.fromisoformat(prev).isocalendar()[:2]
        return w_now != w_prev

    def _scan(self, ctx: Context) -> str | None:
        best: tuple[float, str] | None = None
        for tk in self.universe:
            if tk not in ctx.book.series:
                continue
            bars = ctx.bars(tk, self.ma + 1)
            if len(bars) < self.ma + 1:
                continue
            close = bars[-1].close
            if not (self.min_price <= close <= self.max_price):
                continue
            ma = sma([b.close for b in bars], self.ma)
            hi = donchian_high(bars, self.lookback_donchian)
            if ma is None or hi is None or close <= ma or close <= hi:
                continue
            closes = [b.close for b in bars]
            r = pct_return(closes, min(self.rank_lookback, len(closes) - 1))
            if r is None:
                continue
            if best is None or r > best[0]:
                best = (r, tk)
        return best[1] if best else None

    def on_close(self, ctx: Context) -> dict[str, float] | None:
        # 보유 중 청산 판정(매일)
        if self._target and ctx.qty(self._target) > 0:
            tk = self._target
            bars = ctx.bars(tk, self.ma + 1)
            if len(bars) < 30:
                return None
            close = bars[-1].close
            if self._entry is None:
                self._entry = ctx.avg_cost(tk) or close
                self._high = max(self._entry, close)
            self._high = max(self._high or close, close)
            a = atr(bars, 14)
            if a:
                if self._stop is None:
                    self._stop = self._entry - self.trail_atr * a
                self._stop = max(self._stop, self._high - self.trail_atr * a)
            ma = sma([b.close for b in bars], self.ma)
            if (self._stop is not None and close <= self._stop) or (ma is not None and close < ma):
                self._target = None
                self._entry = None
                self._high = None
                self._stop = None
                self._cooldown_until = ctx.index + self.cooldown_days
                return {}
            return None

        # 진입 스캔(주 1회)
        if not self._week_start(ctx):
            return None
        if ctx.index < self._cooldown_until:
            return None
        pick = self._scan(ctx)
        if not pick:
            return None
        self._target = pick
        self._entry = None
        self._high = None
        self._stop = None
        return {pick: 1.0}


# ────────────────────────────────────────────────────────────────
# 참고 벤치마크
# ────────────────────────────────────────────────────────────────
@dataclass
class BuyHold:
    ticker: str = "SPY"

    @property
    def name(self) -> str:  # type: ignore[override]
        return f"매수보유 {self.ticker}"

    def warmup_days(self) -> int:
        return 0

    def on_close(self, ctx: Context) -> dict[str, float] | None:
        if ctx.index == 0 or (ctx.is_month_end() and ctx.qty(self.ticker) <= 0):
            return {self.ticker: 1.0}
        return None
