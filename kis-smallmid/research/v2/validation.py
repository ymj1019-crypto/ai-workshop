"""Validation: gates, walk-forward, sensitivity, determinism.

The v1 report could not pass G0 (survivorship + missing dated risk history) and
read every later gate as "보류". This module keeps that honesty: a gate that
cannot be evaluated returns ``status="BLOCKED"`` with the missing input named,
never ``passed=True`` by default.

Gate set
    S0/S1/S2  signal-level gates (pool size, cost-after edge, tail retention)
    G0        data
    G1        five-year performance
    G2        cost stress
    G3        parameter sensitivity (>=60% of the grid above zero)
    G4        regime stability (>=4 of 5 yearly buckets positive)
    G5        walk-forward (train 3y -> test 1y)
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from .config import Config


@dataclass
class GateResult:
    name: str
    status: str          # PASS | FAIL | BLOCKED
    detail: str
    values: Dict[str, object]

    def as_dict(self) -> dict:
        return {"name": self.name, "status": self.status, "detail": self.detail, "values": self.values}


def _status(ok: bool) -> str:
    return "PASS" if ok else "FAIL"


def gate_s0(signal_count: int, fwd_mean_pct: Optional[float], *, min_n: int = 300) -> GateResult:
    if fwd_mean_pct is None:
        return GateResult("S0_signal_pool", "BLOCKED", "no forward path computed", {"n": signal_count})
    ok = signal_count >= min_n and fwd_mean_pct > 0
    return GateResult("S0_signal_pool", _status(ok),
                      f"n={signal_count} fwd_mean={fwd_mean_pct:.3f}%",
                      {"n": signal_count, "fwd_mean_pct": fwd_mean_pct, "min_n": min_n})


def gate_s1(fwd_mean_pct: Optional[float], round_trip_pct: float, *, edge: float = 0.2) -> GateResult:
    if fwd_mean_pct is None:
        return GateResult("S1_cost_after_edge", "BLOCKED", "no forward path", {})
    net = fwd_mean_pct - round_trip_pct * 100
    return GateResult("S1_cost_after_edge", _status(net > edge),
                      f"fwd_mean {fwd_mean_pct:.3f}% - cost {round_trip_pct*100:.2f}% = {net:.3f}%",
                      {"net_pct": net, "threshold": edge})


def gate_s2(expectancy_pct: Optional[float]) -> GateResult:
    if expectancy_pct is None:
        return GateResult("S2_tail_retention", "BLOCKED", "no closed trades", {})
    return GateResult("S2_tail_retention", _status(expectancy_pct > 0),
                      f"expectancy {expectancy_pct:.3f}%/trade", {"expectancy_pct": expectancy_pct})


def gate_g0(quality) -> GateResult:
    ok, reasons = quality.gate_g0_ok()
    return GateResult("G0_data", _status(ok), "; ".join(reasons) or "schema ok", quality.as_dict())


def gate_g1(metrics: Mapping[str, object], cfg: Config) -> GateResult:
    rows = []
    checks = [
        ("profit_factor", metrics.get("profit_factor"), ">=", 1.25),
        ("win_rate", metrics.get("win_rate"), ">=", 0.40),
        ("expectancy_pct", metrics.get("expectancy_pct"), ">=", 0.003),
        ("avg_R", metrics.get("avg_R"), ">=", 0.15),
        ("mdd", metrics.get("mdd"), ">=", -0.12),
        ("sharpe", metrics.get("sharpe"), ">=", 0.9),
        ("closed_trades", metrics.get("closed_trades"), ">=", cfg["B_MIN_TRADES"]),
        ("max_consecutive_losses", metrics.get("max_consecutive_losses"), "<=", 6),
    ]
    passed = 0
    for name, val, op, thr in checks:
        if val is None:
            rows.append(f"{name}=None FAIL")
            continue
        ok = val >= thr if op == ">=" else val <= thr
        passed += ok
        rows.append(f"{name}={val if isinstance(val, int) else round(float(val), 4)} "
                    f"{'PASS' if ok else 'FAIL'}({op}{thr})")
    ok = passed == len(checks)
    # A sample below the minimum is not a pass, whatever the ratios say.
    return GateResult("G1_performance", _status(ok), "; ".join(rows),
                      {"passed": passed, "total": len(checks)})


def gate_g3(sensitivity: Sequence[Mapping[str, object]], *,
            min_share: float = 0.6, min_median: float = 0.0015) -> GateResult:
    vals = [s.get("expectancy_pct") for s in sensitivity if s.get("expectancy_pct") is not None]
    if not vals:
        return GateResult("G3_sensitivity", "BLOCKED", "no grid results", {})
    share = sum(1 for v in vals if v > 0) / len(vals)
    med = float(np.median(vals))
    mdd_worst = min((s.get("mdd") for s in sensitivity if s.get("mdd") is not None), default=None)
    ok = share >= min_share and med > min_median and (mdd_worst is None or mdd_worst >= -0.18)
    return GateResult("G3_sensitivity", _status(ok),
                      f"{share:.0%} positive, median {med:.4%}, worst MDD {mdd_worst}",
                      {"positive_share": share, "median": med, "worst_mdd": mdd_worst, "n": len(vals)})


def gate_g4(year_returns: Mapping[str, float], *, need: int = 4) -> GateResult:
    positive = sum(1 for v in year_returns.values() if v > 0)
    ok = positive >= need and len(year_returns) >= need
    return GateResult("G4_regime_stability", _status(ok),
                      f"{positive}/{len(year_returns)} positive years",
                      {"year_returns": dict(year_returns), "need": need})


def gate_g5(walk: Sequence[Mapping[str, object]], *, min_pf: float = 1.1) -> GateResult:
    if not walk:
        return GateResult("G5_walk_forward", "BLOCKED", "not run", {})
    pfs = [w.get("test_pf") for w in walk if w.get("test_pf") is not None]
    if len(pfs) < len(walk):
        return GateResult("G5_walk_forward", "BLOCKED", "a test window had no closed trades",
                          {"windows": list(walk)})
    ok = all(p >= min_pf for p in pfs)
    return GateResult("G5_walk_forward", _status(ok), f"test PF {pfs}", {"test_pf": pfs})


# ---------------------------------------------------------------------------
# sensitivity grid / walk-forward
# ---------------------------------------------------------------------------
def sensitivity_grid(cfg: Config, runner: Callable[[Config], Mapping[str, object]],
                     *, sl=(0.05, 0.06, 0.07), tp=(0.07, 0.09, 0.10), tr=(0.03, 0.04, 0.05)
                     ) -> List[dict]:
    """27 combinations, declared before the run (no post-hoc selection)."""
    out: List[dict] = []
    for a, b, c in itertools.product(sl, tp, tr):
        trial = Config.overlay(cfg, X_SL_PCT=a, X_TP1_PCT=b, X_TRAIL_PCT=c)
        m = runner(trial)
        out.append({"sl": a, "tp": b, "tr": c,
                    "expectancy_pct": m.get("expectancy_pct"),
                    "mdd": m.get("mdd"),
                    "profit_factor": m.get("profit_factor"),
                    "closed_trades": m.get("closed_trades"),
                    "total_return": m.get("total_return")})
    return out


def walk_forward(cfg: Config, runner: Callable[[Config, str, str], Mapping[str, object]],
                 windows: Sequence[Tuple[str, str, str, str]], *,
                 grid: Optional[Sequence[Tuple[float, float, float]]] = None) -> List[dict]:
    """Train on a window, pick by expectancy, test on the next.

    ``runner(cfg, start, end)`` must run a backtest on that window. Selection is
    by *expectancy*, not total return, and requires at least 30 closed trades.
    """
    grid = grid or [(a, b, c) for a, b, c in itertools.product((0.05, 0.06, 0.07),
                                                               (0.07, 0.09, 0.10),
                                                               (0.03, 0.04, 0.05))]
    out: List[dict] = []
    for train_start, train_end, test_start, test_end in windows:
        best = None
        for a, b, c in grid:
            trial = Config.overlay(cfg, X_SL_PCT=a, X_TP1_PCT=b, X_TRAIL_PCT=c)
            m = runner(trial, train_start, train_end)
            if (m.get("closed_trades") or 0) < 30:
                continue
            score = m.get("expectancy_pct")
            if score is None:
                continue
            if best is None or score > best[0]:
                best = (score, (a, b, c), m)
        if best is None:
            out.append({"train": f"{train_start}~{train_end}", "test": f"{test_start}~{test_end}",
                        "choice": None, "trained": False, "test_pf": None})
            continue
        _, choice, train_m = best
        test_cfg = Config.overlay(cfg, X_SL_PCT=choice[0], X_TP1_PCT=choice[1], X_TRAIL_PCT=choice[2])
        test_m = runner(test_cfg, test_start, test_end)
        out.append({"train": f"{train_start}~{train_end}", "test": f"{test_start}~{test_end}",
                    "choice": list(choice), "trained": True,
                    "train_expectancy": train_m.get("expectancy_pct"),
                    "test_expectancy": test_m.get("expectancy_pct"),
                    "test_pf": test_m.get("profit_factor"),
                    "test_return": test_m.get("total_return")})
    return out


def year_buckets(nav: Sequence[Tuple[object, float]], *, start_month: int = 12) -> Dict[str, float]:
    """December->November fiscal years, matching the v1 report's yearly table.

    Buckets are chained: each year starts at the previous year's last NAV, so
    compounding the buckets reproduces the total return exactly.
    """
    if len(nav) < 2:
        return {}
    rows = sorted(nav, key=lambda t: t[0])
    bounds: Dict[str, list] = {}
    prev_close = rows[0][1]
    for d, v in rows:
        key = str(d.year if d.month >= start_month else d.year - 1)
        if key not in bounds:
            bounds[key] = [prev_close, v]
        bounds[key][1] = v
        prev_close = v
    return {k: (hi / lo - 1 if lo else 0.0) for k, (lo, hi) in sorted(bounds.items())}


def determinism_check(run_once: Callable[[], str], *, repeats: int = 2) -> dict:
    """Run the same thing twice and compare the digests the caller returns."""
    digests = [run_once() for _ in range(repeats)]
    return {"deterministic": len(set(digests)) == 1, "digests": digests}


def result_digest(result) -> str:
    """Stable digest of a backtest result (NAV path + trades + rejects)."""
    import hashlib
    h = hashlib.sha256()
    for d, v in result.nav:
        h.update(f"{d}:{v:.6f}\n".encode())
    for t in result.trades:
        h.update(f"{t['session']}|{t['code']}|{t['side']}|{t['qty']}|{t['price']:.6f}".encode())
        h.update(b"\n")
    for k, v in sorted(result.rejects.items()):
        h.update(f"{k}={v}\n".encode())
    return h.hexdigest()[:32]
