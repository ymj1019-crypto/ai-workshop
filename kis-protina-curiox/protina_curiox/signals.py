"""진입 신호 — 눌림 재돌파(기본)·20일 돌파(보조)·과열 필터·시장 필터.

판정 순서(중요)
  1) 시장 필터(코스닥 60일선) — B안이면 여기서 막히면 끝. 종목 조건을 계산할 필요가 없다.
  2) 종목 추세(C>MA20 & MA20>MA60)
  3) 진입 기하(눌림 재돌파 / 돌파)
  4) 과열·유동성 필터 — 신호를 만든 뒤 되돌린다(추격 금지).
각 단계 결과는 모두 남긴다. "왜 오늘 신호가 없는지"가 로그에 보여야 한다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

from .config import Config
from .indicators import (
    Bar,
    BarError,
    Snapshot,
    sma,
    snapshot,
    wilder_rsi,
)


@dataclass
class MarketState:
    ok: bool
    index_symbol: str
    close: float | None
    ma: float | None
    gap_pct: float | None
    note: str = ""

    def to_dict(self) -> dict:
        return {"ok": self.ok, "index_symbol": self.index_symbol, "close": self.close,
                "ma": self.ma, "gap_pct": self.gap_pct, "note": self.note}


def market_filter(market_bars: Sequence[Bar], cfg: Config) -> MarketState:
    """코스닥(^KQ11) 종가 > MA60 — B안 시장 필터."""
    need = cfg.entry.market_ma
    if not market_bars:
        return MarketState(False, cfg.market_symbol, None, None, None, "지수 데이터 없음")
    if len(market_bars) < need:
        return MarketState(False, cfg.market_symbol, market_bars[-1].close, None, None,
                           f"지수 봉 {len(market_bars)}개 < MA{need} 워밍업 부족")
    close = market_bars[-1].close
    ma = sma(market_bars, need)
    return MarketState(close > ma, cfg.market_symbol, close, ma,
                       (close / ma - 1.0) * 100.0,
                       f"{cfg.market_symbol} {close:.2f} vs MA{need} {ma:.2f}")


@dataclass
class EntryDecision:
    status: str                     # ENTER | NO_SIGNAL | BLOCKED_MARKET | BLOCKED_OVERHEAT | BLOCKED_LIQUIDITY
    kind: str | None                # pullback | breakout
    reasons: dict = field(default_factory=dict)
    snapshot: Snapshot | None = None
    market: MarketState | None = None
    signal_close: float | None = None

    @property
    def enter(self) -> bool:
        return self.status == "ENTER"

    def to_dict(self) -> dict:
        return {"status": self.status, "kind": self.kind, "reasons": self.reasons,
                "signal_close": self.signal_close, "snapshot": self.snapshot.to_dict() if self.snapshot else None,
                "market": self.market.to_dict() if self.market else None}


def _trend(bars: Sequence[Bar], cfg: Config) -> dict:
    ma20 = sma(bars, 20)
    ma60 = sma(bars, 60)
    close = bars[-1].close
    return {"close_above_ma20": close > ma20, "ma20_above_ma60": ma20 > ma60,
            "ma20": ma20, "ma60": ma60}


def _pullback(bars: Sequence[Bar], cfg: Config) -> dict:
    """C>MA5 이고 2일 내 5일선 아래로 눌린 뒤 회복 — mugeuk 명세 §2.2 [3]."""
    e = cfg.entry
    close = bars[-1].close
    ma5 = sma(bars, 5)
    ma10 = sma(bars, 10)
    ma20 = sma(bars, 20)
    change = (close / bars[-2].close - 1.0) * 100.0
    below = False
    for k in range(1, e.pullback_lookback_days + 1):
        if bars[-1 - k].close < sma(bars, 5, index=-1 - k):
            below = True
            break
    conditions = {
        "close_above_ma5": close > ma5,
        "pulled_below_ma5": below,
        "close_up": close > bars[-2].close,
        "change_in_band": e.min_change_pct <= change <= e.max_change_pct,
        "above_ma20_band": close >= 0.97 * ma20,
        "low_near_ma10": min(bars[-1].low, bars[-2].low) <= 1.04 * ma10,
    }
    passed = all(conditions.values())
    return {"passed": passed, "conditions": conditions, "change_pct": change,
            "ma5": ma5, "ma10": ma10, "ma20": ma20}


def _breakout(bars: Sequence[Bar], cfg: Config) -> dict:
    """20일 고가 돌파 + 거래량 1.3배 — 보조(기본 OFF 권고)."""
    prev = bars[-21:-1]
    high20 = max(b.high for b in prev)
    vol_avg = sum(b.volume for b in prev) / len(prev)
    change = (bars[-1].close / bars[-2].close - 1.0) * 100.0
    conditions = {
        "close_above_20d_high": bars[-1].close > high20,
        "volume_1_3x": bars[-1].volume >= 1.3 * vol_avg,
        "change_within_cap": change <= cfg.entry.max_change_pct,
    }
    return {"passed": all(conditions.values()), "conditions": conditions, "change_pct": change,
            "high20": high20, "vol_ratio": bars[-1].volume / vol_avg if vol_avg else None}


def overheat_checks(bars: Sequence[Bar], cfg: Config, snap: Snapshot) -> dict:
    """추격금지 — 하나라도 어긋나면 그날 신호를 버린다(가격 조건이 아니라 '금지')."""
    e = cfg.entry
    change = (bars[-1].close / bars[-2].close - 1.0) * 100.0
    change5 = (bars[-1].close / bars[-6].close - 1.0) * 100.0
    rsi = wilder_rsi(bars, 14)
    checks = {
        "change_le_cap": change <= e.overheat_max_change_pct,
        "change5_le_cap": change5 <= e.overheat_max_5d_pct,
        "ma20_gap_le_cap": snap.gap_ma20_pct <= e.overheat_max_ma20_gap_pct,
        "rsi_le_cap": rsi <= e.overheat_max_rsi,
    }
    return {"passed": all(checks.values()), "checks": checks,
            "change_pct": change, "change5_pct": change5, "rsi14": rsi}


def evaluate_entry(bars: Sequence[Bar], market_bars: Sequence[Bar], cfg: Config,
                   *, allow_breakout: bool = False) -> EntryDecision:
    """오늘 확정 종가 기준 진입 여부. 체결은 다음 거래일 시가(계획기가 만든다)."""
    try:
        snap = snapshot(bars)
    except BarError as exc:
        return EntryDecision("NO_SIGNAL", None, {"error": str(exc)}, None, None, None)

    market = market_filter(market_bars, cfg)
    if cfg.entry.require_market_filter and not market.ok:
        return EntryDecision("BLOCKED_MARKET", None,
                             {"market": market.to_dict()}, snap, market, None)

    trend = _trend(bars, cfg)
    if not (trend["close_above_ma20"] and trend["ma20_above_ma60"]):
        return EntryDecision("NO_SIGNAL", None, {"trend": trend}, snap, market, None)

    pull = _pullback(bars, cfg)
    brk = _breakout(bars, cfg) if allow_breakout else None
    if pull["passed"]:
        kind = "pullback"
    elif brk and brk["passed"]:
        kind = "breakout"
    else:
        return EntryDecision("NO_SIGNAL", None,
                             {"trend": trend, "pullback": pull, "breakout": brk}, snap, market, None)

    heat = overheat_checks(bars, cfg, snap)
    if not heat["passed"]:
        return EntryDecision("BLOCKED_OVERHEAT", kind,
                             {"trend": trend, "pullback": pull, "overheat": heat}, snap, market, None)

    if snap.avg_turnover_20 < cfg.entry.liquidity_min_eok * 1e8:
        return EntryDecision("BLOCKED_LIQUIDITY", kind,
                             {"trend": trend, "pullback": pull,
                              "avg_turnover_20": snap.avg_turnover_20}, snap, market, None)

    return EntryDecision("ENTER", kind,
                         {"trend": trend, "pullback": pull, "breakout": brk, "overheat": heat},
                         snap, market, bars[-1].close)


def exit_reasons_note() -> str:
    return "손절 → 절반익절 → 본절 → 추적 → 추세이탈 → 시간청산 순서로 평가한다(같은 봉이면 손절 먼저)."
