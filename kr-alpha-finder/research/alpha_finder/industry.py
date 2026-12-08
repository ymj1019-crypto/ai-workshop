"""Module 6 — 산업 데이터 연계: sector series → a signed "tailwind" signal.

The point is the *contract with missing data*: industry series are the least
complete input (관세청·협회 통계 lag by a month or more). A missing series is
propagated as ``unavailable=True`` and a ``SIGNAL_UNAVAILABLE`` flag, never as
0.0 — a zero would quietly become "neutral" and hide the gap in every score.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from .pit import PitStore
from .schema import IndustryRecord

# Which public series is a leading indicator for which sector. Extend with
# 이조이's data research; unmapped sectors get an explicit unavailable signal.
SECTOR_INDICATORS: Mapping[str, Tuple[str, ...]] = {
    "SEMI": ("IND:SEMI_EXPORT", "IND:SEMI_INVENTORY"),
    "PWR": ("IND:GRID_ORDER", "IND:COPPER_PRICE"),
    "ROBOT": ("IND:ROBOT_ORDER",),
    "DEFENSE": ("IND:DEFENSE_EXPORT",),
    "SHIP": ("IND:SHIPBUILD_ORDER", "IND:STEEL_PRICE"),
    "BIO": ("IND:CDMO_ORDER",),
    "AUTO": ("IND:AUTO_EXPORT",),
    "BATTERY": ("IND:LITHIUM_PRICE", "IND:EV_REG"),
}


@dataclass(frozen=True)
class IndustrySignal:
    sector: Optional[str]
    indicators: Tuple[str, ...]
    value: Optional[float]          # latest normalised level (z-ish, 0 = 평균)
    trend: Optional[float]          # latest minus 3-period mean
    unavailable: bool
    flags: Tuple[str, ...] = ()

    def payload(self) -> dict:
        return {
            "sector": self.sector,
            "indicators": list(self.indicators),
            "value": self.value,
            "trend": self.trend,
            "unavailable": self.unavailable,
            "flags": list(self.flags),
        }


def _series(store: PitStore, t: datetime, name: str) -> List[IndustryRecord]:
    rows = [r for r in store.as_of(t, "industry") if isinstance(r, IndustryRecord)]
    return sorted((r for r in rows if r.ticker == name), key=lambda r: r.data_date)


def load_signal(store: PitStore, t: datetime, sector: Optional[str]) -> IndustrySignal:
    indicators = SECTOR_INDICATORS.get(sector or "", ())
    if not indicators:
        return IndustrySignal(sector, (), None, None, True, ("SECTOR_UNMAPPED",))
    values: List[Tuple[datetime, float]] = []
    missing: List[str] = []
    for name in indicators:
        series = _series(store, t, name)
        if not series or series[-1].unavailable or series[-1].value is None:
            missing.append(name)
            continue
        for row in series[-6:]:
            if row.value is not None and not row.unavailable:
                values.append((row.as_of, float(row.value)))
    if not values:
        return IndustrySignal(sector, indicators, None, None, True, ("SIGNAL_UNAVAILABLE",))
    values.sort(key=lambda v: v[0])
    latest = values[-1][1]
    window = [v for _, v in values[-6:]]
    trend = latest - (sum(window) / len(window))
    flags = tuple(f"MISSING:{m}" for m in missing)
    return IndustrySignal(sector, indicators, latest, trend, False, flags)


def tailwind(store: PitStore, t: datetime, sector: Optional[str]) -> Tuple[float, IndustrySignal]:
    """0.5 = neutral, 1.0 = strong tailwind, 0.0 = strong headwind.

    Missing data returns 0.5 *and* ``unavailable=True`` so the score does not
    move but the evidence table records that nothing supported it.
    """
    signal = load_signal(store, t, sector)
    if signal.unavailable or signal.trend is None:
        return 0.5, signal
    # ±2.0 of normalised trend saturates the signal.
    scaled = max(-1.0, min(1.0, signal.trend / 2.0))
    return 0.5 + 0.5 * scaled, signal
