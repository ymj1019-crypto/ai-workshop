"""Signal patterns.

Each strategy annotates the feature frame once per data window (``prepare``) and
then returns the signals of one session (``generate``). All annotations use rows
up to and including the signal session only; the engine passes ``frame`` sliced
by the caller but the shift/rolling calls here are themselves backward-looking,
and ``tests/test_future_reference.py`` mutates future prices to prove it.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from ..config import Config
from ..strategy_base import Signal, StrategyContext, register


class _PatternBase:
    name = "base"

    def __init__(self, cfg: Config, **kwargs):
        self.cfg = cfg
        self.opts = kwargs

    # -- shared helpers --------------------------------------------------
    @staticmethod
    def _shift(frame: pd.DataFrame, col: str, n: int = 1) -> pd.Series:
        return frame.groupby("code", sort=False)[col].shift(n)

    @staticmethod
    def _roll_max(frame: pd.DataFrame, col: str, n: int) -> pd.Series:
        return frame.groupby("code", sort=False)[col].transform(
            lambda s: s.shift(1).rolling(n).max())

    def prepare(self, frame: pd.DataFrame, cfg: Config | None = None) -> pd.DataFrame:
        cfg = cfg or self.cfg
        f = frame.sort_values(["code", "session_date"], kind="mergesort").reset_index(drop=True).copy()
        c = f["adj_close"]
        prev = self._shift(f, "adj_close", 1)
        ma5, ma10, ma20, ma60 = f["ma5"], f["ma10"], f["ma20"], f["ma60"]
        lo = f["adj_low"]
        prev_lo = self._shift(f, "adj_low", 1)
        vol, v20, ret1 = f["volume"], f["vol20"], f["ret1"]

        f["_below"] = (c < ma5).astype(float)
        below1 = f.groupby("code", sort=False)["_below"].shift(1).fillna(0.0) > 0
        below2 = f.groupby("code", sort=False)["_below"].shift(2).fillna(0.0) > 0

        hot = (
            (ret1 * 100 <= cfg["S_DAY_CHG_MAX"])
            & (f["cum5_ratio"] <= 1 + cfg["S_CUM5_MAX"] / 100.0)
            & (c <= (1 + cfg["S_DEV20_MAX"] / 100.0) * ma20)
            & (f["rsi14"] <= cfg["S_RSI_MAX"])
            & (f["vol_ratio"] <= cfg["S_VOL_SPIKE_MAX"])
        )
        basis_ok = (f["badbasis20"].fillna(0) == 0) if "badbasis20" in f.columns else True
        trend = (c > ma60) & (ma20 > ma60) & (f["adv20"] >= cfg["S_LIQ_RATIO_MIN"] * f["adv60_median"]) & basis_ok

        p1 = (
            (c > ma5) & (below1 | below2) & (c > prev)
            & (ret1 >= -0.03) & (ret1 <= 0.08)
            & (c >= 0.97 * ma20)
            & (pd.concat([lo, prev_lo], axis=1).min(axis=1) <= 1.04 * ma10)
            & (vol >= v20)
        )
        p2 = (c > f["hh20"]) & (c > prev * 1.01) & (vol >= cfg["S_VOL_MULT"] * v20) & (c >= 0.98 * ma20)
        p3 = (c > f["hh60"]) & (vol >= cfg["S_P3_VOL_MULT"] * v20)

        on = tuple(cfg["S_PATTERNS_ON"])
        pattern = np.select(
            [(p1 & hot & trend) & ("P1" in on),
             (p2 & hot & trend) & ("P2" in on),
             (p3 & hot & trend) & ("P3" in on)],
            ["P1", "P2", "P3"], default="",
        )
        f["sig_pattern"] = pattern
        f["sig_ok"] = f["sig_pattern"] != ""
        f["sig_reject"] = np.select(
            [f["valid_bar"].eq(False), ~trend, ~hot, f["sig_pattern"].eq("")],
            ["F_INVALID_BAR", "F_TREND", "F_OVERHEAT", "F_PATTERN"], default="",
        )
        return f.drop(columns=["_below"])

    def generate(self, ctx: StrategyContext) -> list[Signal]:
        f = ctx.frame
        if f.empty:
            return []
        sub = f[(f["session_date"] == ctx.session) & f["sig_ok"]]
        out: list[Signal] = []
        for r in sub.itertuples(index=False):
            row = ctx.universe.get(r.code)
            if row is None:
                continue
            out.append(Signal(code=r.code, session=ctx.session, pattern=r.sig_pattern,
                              sector=row.sector, ref_close=float(r.close), adv20=float(r.adv20),
                              score=float(r.adv20),
                              features={"rsi14": float(r.rsi14), "dev20": float(r.dev20),
                                        "vol_ratio": float(r.vol_ratio)}))
        out.sort(key=lambda s: (s.pattern, -s.score, s.code))
        return out


@register("p1_pullback")
class P1Pullback(_PatternBase):
    """v1 P1: pullback under MA5 within 2 sessions, reclaim with volume."""


@register("p2_breakout")
class P2Breakout(_PatternBase):
    """v1 P2/P3: 20-day and 60-day breakout with volume confirmation."""


@register("vsum_breakout")
class VolatilitySumBreakout(_PatternBase):
    """v2 candidate A: volatility contraction + turnover explosion + breakout.

    ``S_AMOUNT_MULT`` / ``S_AMOUNT_MIN`` / ``S_ATR_MAX`` / ``S_BREAKOUT_WINDOW``
    are the four dials the v2 re-design identified as decisive (the 300억 gate
    flipped the sign of expectancy in the prior study; here they are range
    checked instead of hand-tuned after the fact).
    """

    def prepare(self, frame: pd.DataFrame, cfg: Config | None = None) -> pd.DataFrame:
        cfg = cfg or self.cfg
        f = super().prepare(frame, cfg)
        window = int(cfg["S_BREAKOUT_WINDOW"])
        hh = self._roll_max(f, "adj_high", window)
        atr_pct = f["atr_pct"]
        trend = (f["adj_close"] > f["ma60"]) & (f["ma20"] > f["ma60"])
        brk = (
            (f["adj_close"] > hh)
            & (f["amount"] >= cfg["S_AMOUNT_MULT"] * f["adv20"])
            & (f["amount"] >= cfg["S_AMOUNT_MIN"])
            & (atr_pct <= cfg["S_ATR_MAX"])
            & trend
            & (f["ret1"] * 100 <= cfg["S_DAY_CHG_MAX"])
            & (f["dev20"] * 100 <= 25.0)
            & ((f["badbasis20"].fillna(0) == 0) if "badbasis20" in f.columns else True)
        )
        f["sig_pattern"] = np.where(brk, "P2", "")
        f["sig_ok"] = brk
        f["sig_reject"] = np.select(
            [f["valid_bar"].eq(False), ~trend, atr_pct > cfg["S_ATR_MAX"],
             f["amount"] < cfg["S_AMOUNT_MIN"],
             f["amount"] < cfg["S_AMOUNT_MULT"] * f["adv20"], f["adj_close"] <= hh],
            ["F_INVALID_BAR", "F_TREND", "F_VOLATILITY", "F_AMOUNT_MIN",
             "F_AMOUNT_RATIO", "F_PATTERN"], default="")
        return f


@register("baseline_v1")
class BaselineV1(_PatternBase):
    """The exact v1 rule set, re-expressed on the v2 frame, for audit replay.

    Differences from ``replay.py`` are deliberate and listed in the audit report
    (PIT knowability of the locked-bar test, previous-session v3 proxy, tag
    look-ahead made explicit). It exists so the reported -6.81%/PF 0.55/27 trades
    can be compared on the same data instead of being trusted.
    """
