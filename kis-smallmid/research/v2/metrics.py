"""The 26 required performance metrics.

Contract (from the v2 brief):
    * idle periods are counted, not skipped (``no_trade_sessions``,
      ``longest_no_trade_streak``),
    * unrealized P&L of open positions is reported separately from realized P&L
      and never folded into the trade statistics,
    * a run with no closed trades still produces a full row of metrics with
      ``None`` where a ratio is undefined (never 0.0 pretending to be measured).

``METRIC_NAMES`` is the registry the report and the tests iterate, so a missing
metric is a test failure rather than a quiet omission.
"""

from __future__ import annotations

import math
import statistics as st
from datetime import date
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from .config import Config

METRIC_NAMES: Tuple[str, ...] = (
    "total_return",             # 1
    "cagr",                     # 2
    "mdd",                      # 3
    "volatility_annual",        # 4
    "sharpe",                   # 5
    "sortino",                  # 6
    "profit_factor",            # 7
    "win_rate",                 # 8
    "avg_win_pct",              # 9
    "avg_loss_pct",             # 10
    "payoff_ratio",             # 11
    "expectancy_pct",           # 12
    "avg_R",                    # 13
    "median_R",                 # 14
    "closed_trades",            # 15
    "entries",                  # 16
    "exposure_avg",             # 17
    "turnover_annual",          # 18
    "realized_pnl_pct",         # 19
    "unrealized_pnl_pct",       # 20
    "open_positions",           # 21
    "no_trade_sessions",        # 22
    "longest_no_trade_streak",  # 23
    "max_consecutive_losses",   # 24
    "positive_months_ratio",    # 25
    "calmar",                   # 26
)

TRADING_DAYS = 252


def _closures(trades: Sequence[Mapping]) -> List[dict]:
    """Round-trip trades: a BUY followed by the SELLs of that position."""
    open_buys: Dict[str, dict] = {}
    out: List[dict] = []
    for t in trades:
        if t["side"] == "BUY":
            open_buys[t["code"]] = dict(t, sells=[])
        else:
            b = open_buys.get(t["code"])
            if b is None:
                continue
            b["sells"].append(t)
            if sum(s["qty"] for s in b["sells"]) >= b["qty"]:
                qty = b["qty"]
                proceeds = sum(s["qty"] * s["price"] for s in b["sells"])
                cost = qty * b["price"]
                pnl = sum(s["realized"] for s in b["sells"])
                out.append({"code": t["code"], "pattern": b.get("pattern", ""),
                            "entry": b["session"], "exit": t["session"],
                            "ret_pct": (proceeds / cost - 1) if cost else 0.0,
                            "pnl": pnl, "qty": qty, "reasons": [s["reason"] for s in b["sells"]]})
                open_buys.pop(t["code"], None)
    return out


def _daily_returns(nav: Sequence[Tuple[date, float]]) -> np.ndarray:
    if len(nav) < 2:
        return np.zeros(0)
    vals = np.array([v for _, v in nav], dtype=float)
    return np.diff(vals) / vals[:-1]


def _mdd(nav: Sequence[Tuple[date, float]]) -> Optional[float]:
    if not nav:
        return None
    vals = np.array([v for _, v in nav], dtype=float)
    peak = np.maximum.accumulate(vals)
    dd = vals / peak - 1.0
    return float(dd.min())


def _sharpe(rets: np.ndarray, ann: int = TRADING_DAYS) -> Optional[float]:
    if rets.size < 2 or rets.std(ddof=1) == 0:
        return None
    return float(rets.mean() / rets.std(ddof=1) * math.sqrt(ann))


def _sortino(rets: np.ndarray, ann: int = TRADING_DAYS) -> Optional[float]:
    if rets.size < 2:
        return None
    downside = rets[rets < 0]
    if downside.size == 0:
        return None
    dd = math.sqrt(float((downside ** 2).mean()))
    if dd == 0:
        return None
    return float(rets.mean() / dd * math.sqrt(ann))


def _profit_factor(pnls: Sequence[float]) -> Optional[float]:
    gains = sum(p for p in pnls if p > 0)
    losses = -sum(p for p in pnls if p < 0)
    if losses == 0:
        return None
    return float(gains / losses)


def _months(nav: Sequence[Tuple[date, float]]) -> Dict[str, float]:
    if not nav:
        return {}
    out: Dict[str, float] = {}
    first: Dict[str, float] = {}
    last: Dict[str, float] = {}
    for d, v in nav:
        key = f"{d.year}-{d.month:02d}"
        first.setdefault(key, v)
        last[key] = v
    prev = None
    for key in sorted(last):
        start = prev if prev is not None else first[key]
        out[key] = last[key] / start - 1 if start else 0.0
        prev = last[key]
    return out


def compute_metrics(*, nav: Sequence[Tuple[date, float]], ledger, trades: Sequence[Mapping],
                    signals, cfg: Config, marks: Mapping[str, float],
                    base_cash: float) -> dict:
    closes = _closures(trades)
    pnls = [c["pnl"] for c in closes]
    rets = [c["ret_pct"] for c in closes]
    R = [r / cfg["X_SL_PCT"] for r in rets]
    rets_d = _daily_returns(nav)
    total = nav[-1][1] / base_cash - 1 if nav else None
    years = ((nav[-1][0] - nav[0][0]).days / 365.2425) if len(nav) > 1 else 0
    cagr = ((nav[-1][1] / base_cash) ** (1 / years) - 1) if (nav and years > 0 and nav[-1][1] > 0) else None
    mdd = _mdd(nav)
    vols = float(rets_d.std(ddof=1) * math.sqrt(TRADING_DAYS)) if rets_d.size > 2 else None

    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    realized = sum(pnls)
    unrealized = sum(p.unrealized(marks.get(c, p.avg_price)) for c, p in ledger.positions.items())
    nav_end = nav[-1][1] if nav else base_cash

    entries = sum(1 for t in trades if t["side"] == "BUY")
    buy_days = {t["session"] for t in trades if t["side"] == "BUY"}
    sessions = [d for d, _ in nav]
    no_trade = sum(1 for d in sessions if d.isoformat() not in buy_days)
    streak = longest = 0
    for d in sessions:
        if d.isoformat() in buy_days:
            streak = 0
        else:
            streak += 1
            longest = max(longest, streak)
    # consecutive losing round trips
    max_loss_streak = 0
    cur = 0
    for c in closes:
        if c["pnl"] < 0:
            cur += 1
            max_loss_streak = max(max_loss_streak, cur)
        else:
            cur = 0
    months = _months(nav)
    pos_months = sum(1 for v in months.values() if v > 0) / len(months) if months else None

    # exposure: average of the daily stock weight recorded with each NAV mark.
    series = getattr(ledger, "exposure_series", None) or []
    exposure_avg = st.fmean([e for _, e in series]) if series else None
    turnover = (entries / years) if years else None

    m = {
        "total_return": total,
        "cagr": cagr,
        "mdd": mdd,
        "volatility_annual": vols,
        "sharpe": _sharpe(rets_d),
        "sortino": _sortino(rets_d),
        "profit_factor": _profit_factor(pnls),
        "win_rate": (len(wins) / len(closes)) if closes else None,
        "avg_win_pct": (st.fmean([c["ret_pct"] for c in closes if c["pnl"] > 0]) if wins else None),
        "avg_loss_pct": (st.fmean([c["ret_pct"] for c in closes if c["pnl"] < 0]) if losses else None),
        "payoff_ratio": (abs(st.fmean([c['ret_pct'] for c in closes if c['pnl'] > 0]) /
                             st.fmean([c['ret_pct'] for c in closes if c['pnl'] < 0]))
                         if wins and losses else None),
        "expectancy_pct": (st.fmean(rets) if rets else None),
        "avg_R": (st.fmean(R) if R else None),
        "median_R": (st.median(R) if R else None),
        "closed_trades": len(closes),
        "entries": entries,
        "exposure_avg": exposure_avg,
        "turnover_annual": turnover,
        "realized_pnl_pct": realized / base_cash,
        "unrealized_pnl_pct": unrealized / base_cash,
        "open_positions": len(ledger.positions),
        "no_trade_sessions": no_trade,
        "longest_no_trade_streak": longest,
        "max_consecutive_losses": max_loss_streak,
        "positive_months_ratio": pos_months,
        "calmar": (cagr / abs(mdd)) if (cagr is not None and mdd not in (None, 0)) else None,
    }
    extras = {
        "signal_count": len(signals),
        "signal_reject_rate": signals.reject_rate(),
        "reject_counts": signals.reject_counts(),
        "pattern_stats": _pattern_stats(closes),
        "nav_start": base_cash,
        "nav_end": nav_end,
        "months": months,
        "exposure_series_available": bool(series),
    }
    return {"metrics": m, "extras": extras}


def _pattern_stats(closes: Sequence[Mapping]) -> Dict[str, dict]:
    out: Dict[str, dict] = {}
    for c in closes:
        d = out.setdefault(c["pattern"] or "?", {"n": 0, "pnl": 0.0, "wins": 0})
        d["n"] += 1
        d["pnl"] += c["pnl"]
        d["wins"] += 1 if c["pnl"] > 0 else 0
    for d in out.values():
        d["win_rate"] = d["wins"] / d["n"] if d["n"] else None
    return out


def gate_table(m: Mapping[str, object], cfg: Config) -> List[dict]:
    """G1 checks as rows (name, value, threshold, passed)."""
    def chk(name, value, op, threshold):
        if value is None:
            return {"name": name, "value": None, "threshold": f"{op} {threshold}", "passed": False}
        ok = {">=": value >= threshold, "<=": value <= threshold, ">": value > threshold}[op]
        return {"name": name, "value": value, "threshold": f"{op} {threshold}", "passed": bool(ok)}

    return [
        chk("profit_factor", m.get("profit_factor"), ">=", 1.25),
        chk("win_rate", m.get("win_rate"), ">=", 0.40),
        chk("expectancy_pct", m.get("expectancy_pct"), ">=", 0.003),
        chk("avg_R", m.get("avg_R"), ">=", 0.15),
        chk("mdd", m.get("mdd"), ">=", -0.12),
        chk("sharpe", m.get("sharpe"), ">=", 0.9),
        chk("closed_trades", m.get("closed_trades"), ">=", cfg["B_MIN_TRADES"]),
        chk("max_consecutive_losses", m.get("max_consecutive_losses"), "<=", 6),
    ]
