"""Deterministic synthetic market — for code-path tests only.

Everything produced here is tagged ``SYNTHETIC``: the PIT frame's
``data_version`` starts with ``SYNTHETIC-``, intraday bars carry
``Provenance.SYNTHETIC``, and order-book snapshots do too. Nothing from this
module may be quoted as a market result; the test report says so explicitly.

Why it exists
    The real 6-year marcap snapshot cannot produce a 1-minute bar or an order
    book, and it cannot produce a limit-locked day on demand. Those code paths
    still need tests, so they are exercised on a seed-fixed synthetic market with
    the same 21-field schema, and every artefact records the provenance.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from .corporate_actions import build_factor
from .data_loader import KST, build_pit, session_close_ts
from .execution import BookSnapshot, Intrabar, Provenance

SECTORS = ("SEC", "SFT", "PRT", "PWR")


def trading_days(start: date, n: int) -> List[date]:
    out: List[date] = []
    d = start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


@dataclass
class SyntheticMarket:
    frame: pd.DataFrame                  # PIT + features, ready for the engine
    index: Dict[date, float]
    intraday: Dict[str, List[Intrabar]] = field(default_factory=dict)
    books: Dict[str, List[BookSnapshot]] = field(default_factory=dict)
    meta: dict = field(default_factory=dict)

    @property
    def provenance(self) -> str:
        return Provenance.SYNTHETIC.value


def make_market(*, n_codes: int = 45, n_sessions: int = 420, seed: int = 7,
                start: date = date(2022, 1, 3), price_lo: float = 3_000,
                price_hi: float = 60_000, with_intraday: int = 0,
                with_books: int = 0, delist_one: bool = True,
                split_one: bool = True) -> SyntheticMarket:
    rng = np.random.default_rng(seed)
    sessions = trading_days(start, n_sessions)
    codes = [f"{900001 + i:06d}" for i in range(n_codes)]
    tagger = lambda industry, products: ""  # noqa: E731  (tags assigned below)

    rows: List[dict] = []
    index_level = 800.0
    index: Dict[date, float] = {}
    for si, d in enumerate(sessions):
        index_level *= float(np.exp(rng.normal(0.0002, 0.011)))
        index[d] = round(index_level, 2)

    for ci, code in enumerate(codes):
        p = float(rng.uniform(price_lo, price_hi))
        shares = float(rng.integers(3_000_000, 40_000_000))
        drift = float(rng.normal(0.0004, 0.0006))
        vol = float(rng.uniform(0.012, 0.032))
        sector = SECTORS[ci % len(SECTORS)]
        list_date = start - timedelta(days=int(rng.integers(200, 2000)))
        split_at = int(rng.integers(n_sessions // 3, n_sessions - 30)) if (split_one and ci == 0) else -1
        delist_at = n_sessions - 5 if (delist_one and ci == 1) else None
        halt_days = set(rng.choice(np.arange(20, n_sessions - 2), size=3, replace=False).tolist()) if ci == 2 else set()
        lock_up = int(rng.integers(30, n_sessions - 2)) if ci == 3 else -1
        lock_down = int(rng.integers(30, n_sessions - 2)) if ci == 4 else -1
        for si, d in enumerate(sessions):
            if delist_at is not None and si >= delist_at:
                break
            prev = p
            ret = float(rng.normal(drift, vol))
            p = max(100.0, prev * (1 + ret))
            if si == split_at:
                p = p / 2.0
                shares *= 2
            o = p * (1 + float(rng.normal(0, vol / 3)))
            h = max(o, p) * (1 + abs(float(rng.normal(0, vol / 4))))
            l = min(o, p) * (1 - abs(float(rng.normal(0, vol / 4))))
            volume = int(max(0, rng.lognormal(mean=13.0, sigma=0.5)))
            if si in halt_days:
                volume = 0
            if si == lock_up:
                o = h = l = p = min(prev * 1.3, prev * 1.3)
                volume = max(volume, 1000)
            if si == lock_down:
                o = h = l = p = prev * 0.7
                volume = max(volume, 1000)
            amount = float(volume * (o + h + l + p) / 4)
            rows.append({
                "Code": code, "Name": f"SYN{ci:03d}", "MarketId": "KSQ", "Date": d,
                "Open": round(o, 1), "High": round(h, 1), "Low": round(l, 1),
                "Close": round(p, 1), "Volume": int(volume), "Amount": amount,
                "Marcap": p * shares, "Stocks": shares,
                "Changes": round(p - prev, 2),
                "Sector_tag": sector, "ListingDate": list_date,
                "DelistingDate": sessions[delist_at] if delist_at is not None else None,
                "tag_available_at": start,
                "source_version": f"SYNTHETIC-seed{seed}",
            })

    raw = pd.DataFrame(rows)
    pit = build_pit(raw, source_version=f"SYNTHETIC-seed{seed}")
    # the synthetic tagger is per-code, so apply it after build_pit
    tag_map = {r["Code"]: r["Sector_tag"] for r in rows}
    pit["sector_tag"] = pit["code"].map(tag_map).fillna("")
    pit["tag_available_at"] = pd.Timestamp(start)
    # ref close (Close - Changes) drives corporate-action detection exactly as in v1
    pit["ref_close"] = pit["close"] - raw["Changes"].to_numpy()

    featured = build_factor(pit)
    from .features import build_features
    featured = build_features(featured)
    featured["atr_pct"] = featured["atr14"] / featured["adj_close"]

    intraday: Dict[str, List[Intrabar]] = {}
    books: Dict[str, List[BookSnapshot]] = {}
    for code in codes[:with_intraday]:
        intraday[code] = _intraday_for(featured, code, sessions, rng)
    for code in codes[:with_books]:
        books[code] = _books_for(featured, code, sessions, rng)

    return SyntheticMarket(frame=featured, index=index, intraday=intraday, books=books,
                           meta={"seed": seed, "codes": n_codes, "sessions": n_sessions,
                                 "start": start.isoformat(), "provenance": "SYNTHETIC"})


def _bars_of(frame: pd.DataFrame, code: str) -> pd.DataFrame:
    g = frame[frame["code"] == code].sort_values("session_date")
    return g


def _intraday_for(frame: pd.DataFrame, code: str, sessions: Sequence[date], rng) -> List[Intrabar]:
    out: List[Intrabar] = []
    g = _bars_of(frame, code)
    for r in g.itertuples(index=False):
        # split the daily range into 6 five-minute bars (09:00..09:30 + rest)
        lo, hi, o, c = float(r.low), float(r.high), float(r.open), float(r.close)
        n = 6
        grid = np.linspace(o, c, n + 1)
        for k in range(n):
            ts = datetime.combine(r.session_date, time(9, 0), KST) + timedelta(minutes=5 * k)
            bo = float(grid[k])
            bc = float(grid[k + 1])
            bh = min(hi, max(bo, bc) * 1.001)
            bl = max(lo, min(bo, bc) * 0.999)
            out.append(Intrabar(ts=ts, open=bo, high=bh, low=bl, close=bc,
                                volume=max(1, int(r.volume // n)),
                                provenance=Provenance.SYNTHETIC))
    return out


def _books_for(frame: pd.DataFrame, code: str, sessions: Sequence[date], rng) -> List[BookSnapshot]:
    out: List[BookSnapshot] = []
    g = _bars_of(frame, code)
    for r in g.itertuples(index=False):
        px = float(r.close)
        tick = 1 if px < 2000 else 5 if px < 5000 else 10 if px < 20000 else 50 if px < 50000 else 100
        bid = px - tick
        ask = px + tick
        ts = datetime.combine(r.session_date, time(9, 16), KST)
        out.append(BookSnapshot(ts=ts, bid1=bid, ask1=ask,
                                bid_qty=(500, 400, 300), ask_qty=(500, 400, 300),
                                provenance=Provenance.SYNTHETIC))
    return out


def synthetic_book(price: float, *, qty: Tuple[int, int, int] = (500, 400, 300),
                   spread_ticks: int = 1, ts: Optional[datetime] = None,
                   provenance: Provenance = Provenance.SYNTHETIC) -> BookSnapshot:
    tick = 1 if price < 2000 else 5 if price < 5000 else 10 if price < 20000 else 50 if price < 50000 else 100
    bid = price - tick * spread_ticks
    ask = price + tick
    return BookSnapshot(ts=ts or datetime(2026, 1, 5, 9, 16, tzinfo=KST), bid1=bid, ask1=ask,
                        bid_qty=qty, ask_qty=qty, provenance=provenance)
