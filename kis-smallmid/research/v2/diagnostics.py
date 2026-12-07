"""Signal diagnostics: why a signal did or did not become a trade, and how it moved.

Two separate questions, two separate answers:
    * *decision* diagnostics — the reject code, its stage, and the universe/risk
      counters that explain a missing entry. Computed during the run.
    * *path* diagnostics — MFE/MAE, 1R/2R reach, forward return over a horizon.
      Computed after the run from later bars.

Path statistics use later bars by construction. That is safe only because this
module's output is never read by the engine; ``tests/test_future_reference.py``
checks that a signal's *decision* is unchanged when future bars change, and that
the *path* labels do change (they are supposed to).
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from typing import Dict, Iterable, List, Mapping, Optional, Sequence

from .ledger.signals import SignalRecord


def compute_paths(frame: pd.DataFrame, records: Sequence[SignalRecord], *,
                  horizon: int = 20, stop_pct: float = 0.07) -> Dict[str, dict]:
    """MFE/MAE/1R/2R/forward return per signal id, from adjusted bars."""
    if frame.empty or not records:
        return {}
    needed = ["code", "session_date", "adj_high", "adj_low", "adj_close"]
    if any(c not in frame.columns for c in needed):
        return {}
    sub = frame[needed].sort_values(["code", "session_date"], kind="mergesort")
    cache: Dict[str, dict] = {}
    for code, g in sub.groupby("code", sort=False):
        cache[code] = {
            "dates": list(g["session_date"]),
            "high": g["adj_high"].to_numpy(dtype=float),
            "low": g["adj_low"].to_numpy(dtype=float),
            "close": g["adj_close"].to_numpy(dtype=float),
        }
    out: Dict[str, dict] = {}
    for rec in records:
        g = cache.get(rec.code)
        if g is None:
            continue
        try:
            i = g["dates"].index(rec.session)
        except ValueError:
            continue
        base = g["close"][i]
        if not base > 0:
            continue
        j = min(i + horizon, len(g["close"]) - 1)
        if j <= i:
            continue
        highs = g["high"][i + 1:j + 1]
        lows = g["low"][i + 1:j + 1]
        mfe = float(highs.max() / base - 1.0) if highs.size else 0.0
        mae = float(lows.min() / base - 1.0) if lows.size else 0.0
        fwd = float(g["close"][j] / base - 1.0)
        # 1R and 2R are measured against the *signal* price, stop_pct below it
        hit_1r = bool(mfe >= stop_pct)
        hit_2r = bool(mfe >= 2 * stop_pct)
        out[rec.signal_id] = {"mfe_pct": mfe * 100, "mae_pct": mae * 100,
                              "hit_1r": hit_1r, "hit_2r": hit_2r,
                              "fwd_return_pct": fwd * 100, "horizon": horizon}
    return out


def reject_table(signals) -> List[dict]:
    """One row per reject code with count and share."""
    counts = signals.reject_counts()
    total = max(1, len(signals.rejected()))
    return [{"reject_code": k, "count": v, "share": round(v / total, 4)}
            for k, v in counts.items()]


def non_entry_reasons(signals) -> Dict[str, int]:
    """Aggregate rejects by stage (UNIVERSE / SIGNAL / RISK / EXEC / PIT)."""
    out: Dict[str, int] = {}
    for r in signals.rejected():
        out[r.reject_stage or "?"] = out.get(r.reject_stage or "?", 0) + 1
    return dict(sorted(out.items()))


def excursion_summary(signals) -> dict:
    """Path summary split by pattern and by entered/rejected."""
    out: Dict[str, dict] = {}
    for rec in signals.rows:
        key = f"{rec.pattern}:{'entered' if rec.entered else 'rejected'}"
        d = out.setdefault(key, {"n": 0, "mfe": [], "mae": [], "hit1": 0, "hit2": 0})
        if rec.mfe_pct is None:
            continue
        d["n"] += 1
        d["mfe"].append(rec.mfe_pct)
        d["mae"].append(rec.mae_pct or 0.0)
        d["hit1"] += 1 if rec.hit_1r else 0
        d["hit2"] += 1 if rec.hit_2r else 0
    for d in out.values():
        n = max(1, d["n"])
        d["mfe_median"] = float(np.median(d["mfe"])) if d["mfe"] else None
        d["mae_median"] = float(np.median(d["mae"])) if d["mae"] else None
        d["hit_1r_rate"] = d["hit1"] / n
        d["hit_2r_rate"] = d["hit2"] / n
        d.pop("mfe")
        d.pop("mae")
        d.pop("hit1")
        d.pop("hit2")
    return out


def fill_scenarios(results: Sequence[object]) -> Dict[str, int]:
    """Count how often each of the 13 scenarios occurred in a run."""
    out: Dict[str, int] = {}
    for r in results:
        key = getattr(r, "scenario", "") or "normal"
        out[key] = out.get(key, 0) + 1
    return dict(sorted(out.items()))
