"""Corporate actions: detection, adjustment factor, position events.

v1 estimated a forward factor from ``Close - Changes`` and share-count jumps and
applied it to *prices for signals only*. A split therefore moved the raw price
series without moving the position, so the book and the signal saw different
worlds. Here the event is a first-class object used twice: to build
``adj_factor`` (signal side) and to adjust the open position (book side), from
one detection pass, so the two can never disagree.

Classification (per code, chronological)
    SPLIT_LIKE   shares_outstanding ratio changed by > 2%  -> ratio = shares_t/shares_{t-1}
    BASIS_BREAK  reference gap |ref/prev - 1| > threshold without a share change
                 -> factor = prev/ref  (dividend/bonus/merge style event)
    UNKNOWN      gap so large it cannot come from a price limit -> flagged, not used
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd

SPLIT_SHARE_TOL = 0.02
BASIS_GAP_TOL = 0.035
UNKNOWN_GAP_TOL = 0.60


@dataclass(frozen=True)
class ActionEvent:
    code: str
    session: date
    kind: str                 # SPLIT_LIKE | BASIS_BREAK | UNKNOWN
    ratio: float              # price factor applied to prices (adj) or shares (book)
    prev_close: float
    ref_close: float
    share_ratio: float

    @property
    def price_factor(self) -> float:
        return self.ratio


def detect_actions(pit: pd.DataFrame, *,
                   split_tol: float = SPLIT_SHARE_TOL,
                   gap_tol: float = BASIS_GAP_TOL) -> pd.DataFrame:
    """Return one row per detected event with a per-row flag column joined back.

    The input must carry ``changes`` (``Close - Changes`` reference) as the
    column ``ref_close``. If it does not, ``ref_close`` falls back to the
    previous raw close and split-like events are still caught by share count.
    """
    need = {"code", "session_date", "close", "shares_outstanding"}
    missing = need - set(pit.columns)
    if missing:
        raise ValueError(f"detect_actions missing columns: {sorted(missing)}")

    df = pit[["code", "session_date", "close", "shares_outstanding"]].copy()
    if "ref_close" in pit.columns:
        df["ref_close"] = pit["ref_close"].to_numpy()
    else:
        df["ref_close"] = np.nan
    df = df.sort_values(["code", "session_date"], kind="mergesort").reset_index(drop=True)
    g = df.groupby("code", sort=False)
    df["prev_close"] = g["close"].shift()
    df["prev_shares"] = g["shares_outstanding"].shift()
    df["ref_close"] = df["ref_close"].fillna(df["prev_close"])

    with np.errstate(divide="ignore", invalid="ignore"):
        df["share_ratio"] = df["shares_outstanding"] / df["prev_shares"]
        df["basis_gap"] = df["ref_close"] / df["prev_close"] - 1.0
    df["basis_gap"] = df["basis_gap"].replace([np.inf, -np.inf], np.nan)

    share_move = (df["share_ratio"] - 1.0).abs() > split_tol
    gap = df["basis_gap"].abs() > gap_tol
    ref_ok = (df["ref_close"] > 0) & (df["prev_close"] > 0)

    kind = np.select(
        [share_move & ref_ok, gap & ref_ok & (df["basis_gap"].abs() <= UNKNOWN_GAP_TOL)],
        ["SPLIT_LIKE", "BASIS_BREAK"], default="",
    )
    kind = np.where(gap & ~ref_ok, "UNKNOWN", kind)
    df["action_kind"] = kind
    df["price_factor"] = 1.0
    split = df["action_kind"].eq("SPLIT_LIKE")
    brk = df["action_kind"].eq("BASIS_BREAK")
    df.loc[split, "price_factor"] = (df.loc[split, "prev_close"] / df.loc[split, "ref_close"]).astype(float)
    df.loc[brk, "price_factor"] = (df.loc[brk, "prev_close"] / df.loc[brk, "ref_close"]).astype(float)
    return df


def build_factor(pit: pd.DataFrame, events: Optional[pd.DataFrame] = None) -> pd.DataFrame:
    """Add ``adj_factor`` (cumulative, forward-linked) and ``basis_break`` to PIT.

    ``adj_factor`` is the running product of every detected price factor up to
    that session, so ``close * adj_factor`` puts the whole history on the basis
    of the first observation (a 2:1 split on day t multiplies later rows by 2).
    The book applies the *same* event to the position (see ``apply_to_position``),
    which is what keeps the signal price series and the holding consistent.

    Implemented as a merge, not a per-row dict: a six-year KRX frame has 1.5M
    rows and a tuple-keyed lookup for each of them is what killed memory in the
    first draft of this module (and, in spirit, in v1).
    """
    ev = detect_actions(pit) if events is None else events
    if len(pit) == 0:
        out = pit.copy()
        for col in ("adj_factor", "action_kind", "action_share_ratio", "basis_break",
                    "adj_close", "adj_open", "adj_high", "adj_low", "adj_volume"):
            out[col] = []
        return out

    keys = ev.loc[ev["action_kind"] != "", ["code", "session_date", "price_factor",
                                            "action_kind", "share_ratio"]].copy()
    keys = keys.rename(columns={"price_factor": "step", "action_kind": "kind",
                                "share_ratio": "share"})
    out = pit.drop(columns=[c for c in ("adj_factor", "action_kind", "action_share_ratio",
                                        "basis_break", "adj_close", "adj_open", "adj_high",
                                        "adj_low", "adj_volume")
                            if c in pit.columns])
    out = out.merge(keys, on=["code", "session_date"], how="left")
    out["step"] = out["step"].fillna(1.0).astype("float64")
    out["action_kind"] = out["kind"].fillna("")
    out["action_share_ratio"] = out["share"].fillna(1.0).astype("float64")
    out = out.drop(columns=["kind", "share"])
    out = out.sort_values(["code", "session_date"], kind="mergesort")
    out["adj_factor"] = out.groupby("code", sort=False)["step"].cumprod()
    out["basis_break"] = out["action_kind"].eq("UNKNOWN")
    for col in ("open", "high", "low", "close"):
        out[f"adj_{col}"] = out[col] * out["adj_factor"]
    out["adj_volume"] = out["volume"] / out["adj_factor"].replace(0, np.nan)
    return out.drop(columns=["step"]).reset_index(drop=True)


def events_only(pit: pd.DataFrame) -> List[ActionEvent]:
    ev = detect_actions(pit)
    out: List[ActionEvent] = []
    for r in ev[ev["action_kind"] != ""].itertuples(index=False):
        out.append(ActionEvent(code=r.code, session=r.session_date, kind=r.action_kind,
                               ratio=float(r.price_factor), prev_close=float(r.prev_close),
                               ref_close=float(r.ref_close), share_ratio=float(r.share_ratio)))
    return out


# ---------------------------------------------------------------------------
# book side: the same event must move the position
# ---------------------------------------------------------------------------
@dataclass
class PositionEventResult:
    applied: bool
    old_qty: int
    new_qty: int
    old_avg: float
    new_avg: float
    residual_cash: float        # fractional-share compensation, KRW


def apply_to_position(qty: int, avg_price: float, ratio: float, *, price_for_cash: float = 0.0) -> PositionEventResult:
    """Apply a share ratio (e.g. 2.0 for a 2:1 split) to an open position.

    Fractional shares from a ratio that does not divide evenly are settled at
    ``price_for_cash`` (never silently dropped). ``qty`` stays an integer,
    ``avg_price`` is scaled so that ``qty*avg_price`` is unchanged.
    """
    if ratio <= 0:
        raise ValueError("ratio must be positive")
    if qty <= 0:
        return PositionEventResult(False, qty, qty, avg_price, avg_price, 0.0)
    raw = qty * ratio
    new_qty = int(np.floor(raw + 1e-9))
    if new_qty <= 0:
        # ratio so small that the position vanishes: settle everything in cash
        return PositionEventResult(True, qty, 0, avg_price, 0.0, float(qty * avg_price))
    value = qty * avg_price
    new_price = value / raw            # value per share after the event
    frac = raw - new_qty
    residual = frac * new_price        # value of the dropped fraction, returned as cash
    new_avg = (value - residual) / new_qty
    return PositionEventResult(True, qty, new_qty, avg_price, float(new_avg), float(residual))


def split_ratio_from_shares(prev_shares: float, shares: float) -> float:
    """Best estimate of a share ratio from listed share counts."""
    if not prev_shares or prev_shares <= 0:
        return 1.0
    return float(shares) / float(prev_shares)
