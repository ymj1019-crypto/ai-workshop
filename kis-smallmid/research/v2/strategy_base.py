"""Strategy plugin interface + registry.

A strategy only ever sees a ``StrategyContext`` for one signal session, which
contains PIT features up to that session's close and the universe rows. It cannot
reach the execution engine, the ledger, or any later row: the engine passes a
dataframe slice that ends at the signal session.

That is the structural answer to the v1 defect where signal masks and execution
shared one namespace and a bar-shaped "is it locked today" check leaked the
day's high/low into a decision taken at the open.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Dict, Iterable, List, Mapping, Optional, Protocol, Sequence, Type

import pandas as pd

from .config import Config
from .pit_universe import UniverseRow


@dataclass(frozen=True)
class Signal:
    code: str
    session: date                 # signal session (features end here)
    pattern: str
    sector: str
    ref_close: float              # raw close of the signal session
    adv20: float
    score: float
    features: Mapping[str, float] = field(default_factory=dict)

    @property
    def signal_id(self) -> str:
        return f"{self.session:%Y%m%d}_{self.code}_{self.pattern}"


@dataclass
class StrategyContext:
    session: date
    universe: Dict[str, UniverseRow]
    frame: pd.DataFrame            # features, sliced to <= session
    cfg: Config
    gate_open: bool = True

    def rows(self) -> Iterable[tuple[str, UniverseRow, Mapping[str, float]]]:
        if self.frame.empty:
            return
        sub = self.frame[self.frame["session_date"] == self.session]
        for r in sub.itertuples(index=False):
            row = self.universe.get(r.code)
            if row is None:
                continue
            yield r.code, row, r._asdict()


class Strategy(Protocol):
    name: str

    def generate(self, ctx: StrategyContext) -> List[Signal]:  # pragma: no cover
        ...


_REGISTRY: Dict[str, Type] = {}


def register(name: str):
    def deco(cls):
        if name in _REGISTRY:
            raise ValueError(f"strategy {name} already registered")
        cls.name = name
        _REGISTRY[name] = cls
        return cls
    return deco


def _load_default_strategies() -> None:
    # imported lazily: strategies/ imports this module for the registry
    if not _REGISTRY:
        from . import strategies  # noqa: F401


def available() -> List[str]:
    _load_default_strategies()
    return sorted(_REGISTRY)


def build(name: str, cfg: Config, **kwargs) -> Strategy:
    _load_default_strategies()
    if name not in _REGISTRY:
        raise KeyError(f"unknown strategy {name!r}; have {available()}")
    return _REGISTRY[name](cfg, **kwargs)


def _f(row: Mapping[str, float], key: str, default: float = float("nan")) -> float:
    v = row.get(key, default)
    try:
        return float(v)
    except (TypeError, ValueError):
        return float("nan")


def common_filters(row: Mapping[str, float], cfg: Config) -> Optional[str]:
    """Overheat / trend / liquidity-drop filters shared by the pattern strategies."""
    c = _f(row, "adj_close")
    ma20, ma60 = _f(row, "ma20"), _f(row, "ma60")
    if not (c > ma60):
        return "F_TREND"
    if not (ma20 > ma60):
        return "F_TREND"
    adv, med = _f(row, "adv20"), _f(row, "adv60_median")
    if pd.notna(med) and med > 0 and adv / med < cfg["S_LIQ_RATIO_MIN"]:
        return "F_LIQUIDITY_DROP"
    if _f(row, "ret1") * 100 > cfg["S_DAY_CHG_MAX"]:
        return "F_OVERHEAT"
    if pd.notna(_f(row, "cum5_ratio")) and (row["cum5_ratio"] - 1) * 100 > cfg["S_CUM5_MAX"]:
        return "F_OVERHEAT"
    if _f(row, "dev20") * 100 > cfg["S_DEV20_MAX"]:
        return "F_OVERHEAT"
    if _f(row, "rsi14") > cfg["S_RSI_MAX"]:
        return "F_OVERHEAT"
    if _f(row, "vol_ratio") > cfg["S_VOL_SPIKE_MAX"]:
        return "F_VOLUME"
    return None
