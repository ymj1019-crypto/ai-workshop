"""Cost model: fee, securities transaction tax by market-year, slippage, impact.

v1 put one tax table on both markets and then overrode it with a "spec" switch
inside the sell function, so the KOSPI 농특세 and the KOSDAQ rate were easy to
confuse and impossible to test apart. Here each component is a function with a
published source in the audit report, and every run records the exact rates it
used in the manifest.

Tax (securities transaction tax, sell side only)
    2021-2022  KOSPI 0.08% + 농특세 0.15% = 0.23% | KOSDAQ 0.23%
    2023       KOSPI 0.05% + 0.15% = 0.20%      | KOSDAQ 0.20%
    2024       KOSPI 0.03% + 0.15% = 0.18%      | KOSDAQ 0.18%
    2025       KOSPI 0.00% + 0.15% = 0.15%      | KOSDAQ 0.15%
    2025-12-29 onwards  0.20% on both (2026 개정, as used by the v1 report)
    2026       0.20%
The 2026 rate is marked UNVERIFIED in the audit (design doc §11 #6).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import Dict, Optional, Tuple

from .config import Config

# year -> (kospi, kosdaq)
TAX_BY_YEAR: Dict[int, Tuple[float, float]] = {
    2021: (0.0023, 0.0023),
    2022: (0.0023, 0.0023),
    2023: (0.0020, 0.0020),
    2024: (0.0018, 0.0018),
    2025: (0.0015, 0.0015),
    2026: (0.0020, 0.0020),
}
TAX_2026_CHANGE = date(2025, 12, 29)
SPEC_TAX = {"KOSPI": 0.0, "KOSDAQ": 0.0015}   # the design doc's fixed comparison
MARKET_ALIAS = {"STK": "KOSPI", "KSQ": "KOSDAQ"}

UNVERIFIED = ("2026 tax rate (0.20%) is UNVERIFIED against the current law; "
              "override with B_TAX_MODE=spec or B_TAX_BUMP for sensitivity.")


def _market_key(market: str) -> str:
    return MARKET_ALIAS.get(market, market)


def tax_rate(market: str, session: date, *, mode: str = "yearly") -> float:
    key = _market_key(market)
    if key not in ("KOSPI", "KOSDAQ"):
        raise ValueError(f"unknown market {market!r}")
    if mode == "spec":
        return SPEC_TAX[key]
    if session >= TAX_2026_CHANGE:
        return TAX_BY_YEAR[2026][0]
    year = session.year
    if year not in TAX_BY_YEAR:
        raise ValueError(f"no tax rate for {year}: extend TAX_BY_YEAR with a source")
    return TAX_BY_YEAR[year][0 if key == "KOSPI" else 1]


def tick_size(price: float) -> int:
    """KRX tick table (2023 reform). Used for limit prices and book modes."""
    if price < 2_000:
        return 1
    if price < 5_000:
        return 5
    if price < 20_000:
        return 10
    if price < 50_000:
        return 50
    if price < 200_000:
        return 100
    if price < 500_000:
        return 500
    return 1_000


def round_to_tick(price: float, side: str = "down") -> float:
    t = tick_size(price)
    if side == "down":
        return math.floor(price / t) * t
    if side == "up":
        return math.ceil(price / t) * t
    return round(price / t) * t


def price_limit(prev_close: float, direction: str = "up") -> float:
    """±30% daily price limit, rounded to the tick grid."""
    if prev_close <= 0:
        return 0.0
    raw = prev_close * (1.3 if direction == "up" else 0.7)
    return float(round_to_tick(raw, "down" if direction == "up" else "up"))


@dataclass(frozen=True)
class TradeCost:
    notional: float
    fee: float
    tax: float
    slippage: float
    impact: float

    @property
    def total(self) -> float:
        return self.fee + self.tax + self.slippage + self.impact

    @property
    def effective_price(self) -> float:
        return self.notional + self.total


class CostModel:
    """Deterministic per-trade costs. No randomness, so replay is exact."""

    def __init__(self, cfg: Config, *, impact_coef: float = 0.001, impact_cap: float = 0.01):
        self.cfg = cfg
        self.impact_coef = impact_coef
        self.impact_cap = impact_cap

    # -- components ------------------------------------------------------
    def fee(self, notional: float) -> float:
        return notional * self.cfg["B_FEE"]

    def tax(self, market: str, session: date, notional: float) -> float:
        return notional * (tax_rate(market, session, mode=self.cfg["B_TAX_MODE"])
                           + self.cfg["B_TAX_BUMP"])

    def slippage(self, notional: float) -> float:
        return notional * self.cfg["B_SLIP"]

    def impact(self, notional: float, adv20: float) -> float:
        """Square-root market impact, 0 when ADV is unknown."""
        if adv20 is None or adv20 <= 0 or notional <= 0:
            return 0.0
        participation = notional / adv20
        frac = min(self.impact_cap, self.impact_coef * math.sqrt(max(participation, 0.0)))
        return notional * frac

    # -- sides -----------------------------------------------------------
    def buy(self, price: float, qty: int, adv20: float = 0.0) -> TradeCost:
        notional = price * qty
        return TradeCost(notional, self.fee(notional), 0.0, self.slippage(notional),
                         self.impact(notional, adv20))

    def sell(self, price: float, qty: int, market: str, session: date, adv20: float = 0.0) -> TradeCost:
        notional = price * qty
        return TradeCost(notional, self.fee(notional), self.tax(market, session, notional),
                         self.slippage(notional), self.impact(notional, adv20))

    # -- helpers for fills ------------------------------------------------
    def buy_fill_price(self, ref_price: float, adv20: float = 0.0, notional_hint: float = 0.0) -> float:
        """Price a buyer actually pays: reference + slippage + half the impact."""
        if ref_price <= 0:
            return 0.0
        slip = self.cfg["B_SLIP"]
        imp = 0.0
        if adv20 and notional_hint:
            imp = min(self.impact_cap, self.impact_coef * math.sqrt(notional_hint / adv20)) / 2
        return ref_price * (1 + slip + imp)

    def sell_fill_price(self, ref_price: float, adv20: float = 0.0, notional_hint: float = 0.0) -> float:
        if ref_price <= 0:
            return 0.0
        slip = self.cfg["B_SLIP"]
        imp = 0.0
        if adv20 and notional_hint:
            imp = min(self.impact_cap, self.impact_coef * math.sqrt(notional_hint / adv20)) / 2
        return ref_price * (1 - slip - imp)

    def round_trip_pct(self, market: str, session: date) -> float:
        """Nominal round-trip cost as a fraction (for the report, not the book)."""
        return 2 * self.cfg["B_FEE"] + 2 * self.cfg["B_SLIP"] + tax_rate(
            market, session, mode=self.cfg["B_TAX_MODE"]) + self.cfg["B_TAX_BUMP"]
