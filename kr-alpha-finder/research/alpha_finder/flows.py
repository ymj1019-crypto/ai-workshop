"""Module 8 — 수급 데이터 분석: investor flows and the liquidity numbers the
execution assumptions need.

``adv20`` here is recomputed from price bars, not read from a vendor field, so
the liquidity cap and the universe filter cannot disagree about what ADV means.
Flow records supply the investor-type nets; if they are missing the summary
says so and the flow score falls back to neutral with a flag.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .schema import FlowRecord, PriceBar


@dataclass(frozen=True)
class FlowSummary:
    ticker: str
    as_of: datetime
    adv20: Optional[float]
    net_buy_20d: Optional[float]
    net_buy_ratio: Optional[float]        # net buy / (adv20 * 20)
    foreign_net_5d: Optional[float]
    institution_net_5d: Optional[float]
    spike: bool
    flags: Tuple[str, ...] = ()

    def payload(self) -> dict:
        return {
            "ticker": self.ticker,
            "as_of": self.as_of,
            "adv20": self.adv20,
            "net_buy_20d": self.net_buy_20d,
            "net_buy_ratio": self.net_buy_ratio,
            "foreign_net_5d": self.foreign_net_5d,
            "institution_net_5d": self.institution_net_5d,
            "spike": self.spike,
            "flags": list(self.flags),
        }


def adv20(bars: Sequence[PriceBar], window: int = 20) -> Optional[float]:
    tail = list(bars)[-window:]
    if len(tail) < window:
        return None
    return sum(b.amount for b in tail) / window


def summarize(
    ticker: str,
    as_of: datetime,
    bars: Sequence[PriceBar],
    flows: Sequence[FlowRecord],
    window: int = 20,
) -> FlowSummary:
    liquidity = adv20(bars, window)
    flags: List[str] = []
    ordered = sorted(flows, key=lambda f: f.data_date)[-window:]
    if len(ordered) < 5:
        return FlowSummary(ticker, as_of, liquidity, None, None, None, None, False,
                           ("FLOW_MISSING",) if not ordered else ("FLOW_SHORT",))
    net = sum(f.foreign_net + f.institution_net for f in ordered)
    foreign5 = sum(f.foreign_net for f in ordered[-5:])
    inst5 = sum(f.institution_net for f in ordered[-5:])
    ratio = None
    if liquidity and liquidity > 0:
        ratio = net / (liquidity * len(ordered))
    recent5 = sum(f.foreign_net + f.institution_net for f in ordered[-5:])
    prev5 = sum(f.foreign_net + f.institution_net for f in ordered[-10:-5])
    spike = bool(prev5 != 0 and abs(recent5) > 3 * abs(prev5))
    if spike:
        flags.append("FLOW_SPIKE")
    return FlowSummary(ticker, as_of, liquidity, net, ratio, foreign5, inst5, spike, tuple(flags))


def collect_summaries(
    t: datetime,
    bars_by_ticker: Dict[str, Sequence[PriceBar]],
    flows: Iterable[FlowRecord],
    window: int = 20,
) -> Dict[str, FlowSummary]:
    grouped: Dict[str, List[FlowRecord]] = {}
    for rec in flows:
        grouped.setdefault(rec.ticker, []).append(rec)
    out: Dict[str, FlowSummary] = {}
    for ticker, bars in bars_by_ticker.items():
        out[ticker] = summarize(ticker, t, bars, grouped.get(ticker, ()), window)
    return out
