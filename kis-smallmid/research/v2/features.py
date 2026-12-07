"""PIT-safe rolling features.

Every feature at session ``t`` uses rows up to ``t`` only. The engine asserts
this in ``tests/test_future_reference.py`` by mutating future prices and checking
that the feature row for an earlier session is bit-identical.

Prices are *adjusted* (``adj_close`` etc.) so a split does not look like a -50%
return; fills use raw prices from the bar itself. That split of responsibilities
is deliberate: signals want a continuous series, the book wants real ticks.

Feature list (columns written by ``build_features``)
    ma5 ma10 ma20 ma60 ma120 atr14 rsi14 adv20 adv60_median hh20 hh60 hh250
    vol20 vol_ratio ret1 ret5 dev20 atr_pct cum5_ratio traded_days badbasis20
"""

from __future__ import annotations

from typing import Iterable, List

import numpy as np
import pandas as pd

FEATURES: tuple[str, ...] = (
    "ma5", "ma10", "ma20", "ma60", "ma120", "atr14", "rsi14", "adv20",
    "adv60_median", "hh20", "hh60", "hh250", "vol20", "vol_ratio", "ret1",
    "ret5", "dev20", "atr_pct", "cum5_ratio", "traded_days", "badbasis20",
)

_GROUP = "code"


def _group_transform(df: pd.DataFrame, col: str, fn) -> pd.Series:
    return df.groupby(_GROUP, sort=False)[col].transform(fn)


def _wilder(series: pd.Series, n: int = 14) -> pd.Series:
    """Wilder smoothing seeded on the first ``n`` observations (v1-compatible)."""
    s = pd.Series(series.to_numpy(dtype="float64"), index=series.index)
    valid = s.dropna()
    if len(valid) < n:
        return pd.Series(np.nan, index=series.index)
    seed = valid.iloc[:n].mean()
    tail = valid.iloc[n - 1:].copy()
    tail.iloc[0] = seed
    out = tail.ewm(alpha=1.0 / n, adjust=False).mean()
    return out.reindex(series.index)


def _per_code(series: pd.Series, fn) -> pd.Series:
    return _group_transform(pd.DataFrame({"code": series.index.get_level_values(0),
                                          "v": series.to_numpy()}).set_index("v")
                            if False else series, fn)


def build_features(df: pd.DataFrame, *, ma_windows: Iterable[int] = (5, 10, 20, 60, 120),
                   atr_len: int = 14, rsi_len: int = 14, adv_len: int = 20,
                   have_adj: bool = True) -> pd.DataFrame:
    """Add the feature columns. Input must be sorted or is sorted here."""
    out = df.sort_values(["code", "session_date"], kind="mergesort").reset_index(drop=True)
    c = out["adj_close"] if have_adj else out["close"]
    p = out.groupby("code", sort=False)[c.name].shift(1)
    h = out["adj_high"] if have_adj else out["high"]
    lo = out["adj_low"] if have_adj else out["low"]
    out["_c"], out["_h"], out["_l"], out["_prev"] = c, h, lo, p

    for n in ma_windows:
        out[f"ma{n}"] = out.groupby("code", sort=False)["_c"].transform(lambda s, n=n: s.rolling(n).mean())

    # ATR14 (Wilder) on true range
    tr = pd.concat([(out["_h"] - out["_l"]).abs(), (out["_h"] - out["_prev"]).abs(),
                    (out["_l"] - out["_prev"]).abs()], axis=1).max(axis=1)
    out["_tr"] = tr
    out["atr14"] = out.groupby("code", sort=False)["_tr"].transform(lambda s: _wilder(s, atr_len))

    # RSI14 (Wilder)
    chg = out["_c"] - out["_prev"]
    out["_gain"] = chg.clip(lower=0)
    out["_loss"] = (-chg).clip(lower=0)
    gain = out.groupby("code", sort=False)["_gain"].transform(lambda s: _wilder(s, rsi_len))
    loss = out.groupby("code", sort=False)["_loss"].transform(lambda s: _wilder(s, rsi_len))
    with np.errstate(divide="ignore", invalid="ignore"):
        rsi = 100.0 - 100.0 / (1.0 + gain / loss)
    rsi = rsi.mask((gain == 0) & (loss == 0), 50.0)
    out["rsi14"] = rsi.where(loss.notna() & gain.notna())

    amt = out["amount"]
    out["adv20"] = out.groupby("code", sort=False)["amount"].transform(lambda s: s.rolling(adv_len).mean())
    out["adv60_median"] = out.groupby("code", sort=False)["amount"].transform(lambda s: s.rolling(60).median())
    for n in (20, 60, 250):
        out[f"hh{n}"] = out.groupby("code", sort=False)["_h"].transform(
            lambda s, n=n: s.shift(1).rolling(n).max())
    out["vol20"] = out.groupby("code", sort=False)["volume"].transform(lambda s: s.rolling(20).mean())
    with np.errstate(divide="ignore", invalid="ignore"):
        out["vol_ratio"] = out["volume"] / out["vol20"]
        out["ret1"] = out["_c"] / out["_prev"] - 1.0
        out["ret5"] = out["_c"] / out.groupby("code", sort=False)["_c"].shift(5) - 1.0
        out["dev20"] = out["_c"] / out["ma20"] - 1.0
        out["atr_pct"] = out["atr14"] / out["_c"]
        out["cum5_ratio"] = out["_c"] / out.groupby("code", sort=False)["_c"].shift(5)
    out["traded_days"] = out.groupby("code", sort=False).cumcount() + 1
    if "basis_break" in out.columns:
        out["badbasis20"] = out.groupby("code", sort=False)["basis_break"].transform(
            lambda s: s.astype(float).rolling(20).max())
    else:
        out["badbasis20"] = 0.0
    out = out.drop(columns=[c for c in ("_c", "_h", "_l", "_prev", "_tr", "_gain", "_loss")])
    return out


def feature_row(df: pd.DataFrame, code: str, session) -> dict:
    """Return one row's features as a dict (raises KeyError if absent)."""
    sel = df[(df["code"] == code) & (df["session_date"] == session)]
    if sel.empty:
        raise KeyError(f"{code}@{session} not in feature frame")
    return sel.iloc[0].to_dict()


def assert_no_future_leak(builder, base: pd.DataFrame, code: str, session, mutate) -> tuple[dict, dict]:
    """Helper for the invariance test: build twice, second time with future mutated."""
    a = builder(base)
    b = builder(mutate(base))
    return feature_row(a, code, session), feature_row(b, code, session)
