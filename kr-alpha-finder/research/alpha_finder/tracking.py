"""Module 12 — 미래 수익률 추적: label a recommendation with what happened next.

This is the only module allowed to read bars after ``t``. It is fenced off on
purpose: its output is a *label* for evaluation, never an input to a ranking or
a score. ``tests/test_ranking_invariance.py`` asserts both halves of that: the
labels move when future data is added, the ranking hash does not.

Entry is the close of the signal session (15:30 KST). That is the convention the
report quotes; a different entry (next open) would be a different experiment and
must be registered as such.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .pit import PitStore
from .schema import IndustryRecord, PriceBar


@dataclass(frozen=True)
class TrackingResult:
    ticker: str
    as_of: datetime
    entry_date: Optional[date]
    entry_close: Optional[float]
    horizons: Mapping[int, Optional[float]]       # sessions -> return
    excess: Mapping[int, Optional[float]]
    mae: Optional[float]                          # worst drawdown within 20 sessions
    mfe: Optional[float]                          # best run-up within 20 sessions
    flags: Tuple[str, ...] = ()

    def payload(self) -> dict:
        return {
            "ticker": self.ticker,
            "as_of": self.as_of,
            "entry_date": self.entry_date,
            "entry_close": self.entry_close,
            "horizons": {str(k): v for k, v in self.horizons.items()},
            "excess": {str(k): v for k, v in self.excess.items()},
            "mae": self.mae,
            "mfe": self.mfe,
            "flags": list(self.flags),
        }


def _bars(store: PitStore, ticker: str) -> List[PriceBar]:
    """All bars ever stored (including after ``as_of`` — labels only)."""
    rows = [r for r in store.records if isinstance(r, PriceBar) and r.ticker == ticker]
    return sorted(rows, key=lambda b: b.data_date)


def _benchmark_series(store: PitStore, name: str = "IND:KOSPI") -> Dict[date, float]:
    rows = [r for r in store.records if isinstance(r, IndustryRecord) and r.ticker == name]
    out: Dict[date, float] = {}
    for row in sorted(rows, key=lambda r: r.data_date):
        if row.value is not None and not row.unavailable:
            out[row.data_date] = float(row.value)
    return out


def track(
    store: PitStore,
    ticker: str,
    as_of: datetime,
    horizons: Sequence[int] = (5, 20, 60),
    *,
    benchmark: str = "IND:KOSPI",
    accrued_adj: bool = True,
) -> TrackingResult:
    bars = _bars(store, ticker)
    after = [b for b in bars if b.data_date > as_of.date()]
    entry_candidates = [b for b in bars if b.data_date <= as_of.date()]
    if not entry_candidates:
        return TrackingResult(ticker, as_of, None, None, {h: None for h in horizons},
                              {h: None for h in horizons}, None, None, ("NO_ENTRY",))
    entry = entry_candidates[-1]
    base = entry.adj_close if accrued_adj else entry.close
    bench = _benchmark_series(store, benchmark)
    bench_base = None
    for d in sorted(bench):
        if d <= entry.data_date:
            bench_base = bench[d]
    returns: Dict[int, Optional[float]] = {}
    excess: Dict[int, Optional[float]] = {}
    flags: List[str] = []
    for h in horizons:
        if len(after) < h:
            returns[h] = None
            excess[h] = None
            flags.append(f"INSUFFICIENT_HISTORY:{h}")
            continue
        exit_bar = after[h - 1]
        exit_price = exit_bar.adj_close if accrued_adj else exit_bar.close
        r = exit_price / base - 1.0 if base > 0 else None
        returns[h] = None if r is None else round(r, 6)
        b0, b1 = bench_base, bench.get(exit_bar.data_date)
        if r is not None and b0 and b1:
            excess[h] = round(r - (b1 / b0 - 1.0), 6)
        else:
            excess[h] = None
    window = after[:20]
    mae = mfe = None
    if window:
        lows = [b.adj_close for b in window]
        mae = round(min(lows) / base - 1.0, 6) if base > 0 else None
        mfe = round(max(lows) / base - 1.0, 6) if base > 0 else None
    return TrackingResult(ticker, as_of, entry.data_date, round(base, 6),
                          returns, excess, mae, mfe, tuple(flags))


def track_snapshot(store: PitStore, snapshot, horizons: Sequence[int] = (5, 20, 60)) -> List[TrackingResult]:
    return [track(store, row.ticker, snapshot.as_of, horizons) for row in snapshot.rows]


def hypothesis_status(result: TrackingResult, *, horizon: int = 20, threshold: float = -0.05) -> str:
    """``INTACT`` / ``WEAK`` / ``BROKEN`` from the tracked return (label only)."""
    r = result.horizons.get(horizon) if isinstance(result.horizons, Mapping) else None
    if r is None:
        return "PENDING"
    if r >= 0:
        return "INTACT"
    if r > threshold:
        return "WEAK"
    return "BROKEN"
