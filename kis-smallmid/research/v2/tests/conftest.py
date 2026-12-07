"""Shared fixtures. No network, no broker, no wall clock.

The synthetic market is the base fixture for everything that needs bars; it is
built once per session (``scope="session"``) because the feature pass is the
slowest part of the suite.
"""

from __future__ import annotations

import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]      # kis-smallmid/research
sys.path.insert(0, str(ROOT))

from v2.config import Config, DEFAULT                    # noqa: E402
from v2.data_loader import KST, build_pit, session_close_ts  # noqa: E402
from v2.synthetic import make_market                     # noqa: E402


@pytest.fixture(scope="session")
def market():
    return make_market(n_codes=45, n_sessions=330, seed=11, with_intraday=3, with_books=3)


@pytest.fixture(scope="session")
def frame(market):
    return market.frame


@pytest.fixture()
def cfg() -> Config:
    return Config.overlay(DEFAULT, B_START="2022-03-01", B_END="2023-02-28")


@pytest.fixture()
def small_cfg() -> Config:
    return Config.overlay(DEFAULT, B_START="2022-03-01", B_END="2022-08-31")


def make_rows(*specs, start=date(2024, 1, 2), **kw):
    """Tiny raw marcap-shaped frame: make_rows(dicts...)."""
    if not specs:
        specs = ({},)
    rows = []
    for i, spec in enumerate(specs):
        base = dict(Code="000001", Name="TEST", MarketId="KSQ", Date=start,
                    Open=10_000, High=10_100, Low=9_900, Close=10_000, Volume=100_000,
                    Amount=1_000_000_000, Marcap=500_000_000_000, Stocks=50_000_000,
                    Changes=0)
        base.update(spec)
        rows.append(base)
    return pd.DataFrame(rows)


@pytest.fixture()
def universe_frame(frame):
    day = frame[frame["session_date"] == sorted(frame["session_date"].unique())[80]].copy()
    return day


@pytest.fixture()
def first_seen(frame):
    return frame.groupby("code")["session_date"].min().to_dict()


@pytest.fixture()
def session_index(frame):
    return {d: i for i, d in enumerate(sorted(frame["session_date"].unique()))}


@pytest.fixture()
def pit_one():
    return build_pit(make_rows({}, start=date(2024, 1, 2)), source_version="TEST-1")


def bar_frame(closes, *, code="000001", start=date(2024, 1, 2), volume=100_000,
              amount=None, high_pct=0.01, low_pct=0.01, shares=50_000_000):
    rows = []
    prev = closes[0]
    d = start
    for c in closes:
        rows.append(dict(Code=code, Name="TEST", MarketId="KSQ", Date=d,
                         Open=prev, High=max(prev, c) * (1 + high_pct),
                         Low=min(prev, c) * (1 - low_pct), Close=c, Volume=volume,
                         Amount=(amount if amount is not None else c * volume),
                         Marcap=c * shares, Stocks=shares, Changes=c - prev))
        prev = c
        d = d + timedelta(days=1)
        while d.weekday() >= 5:
            d = d + timedelta(days=1)
    return pd.DataFrame(rows)
