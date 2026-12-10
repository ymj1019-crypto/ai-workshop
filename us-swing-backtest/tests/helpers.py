"""공통 테스트 픽스처 — 네트워크 없이 합성 일봉을 만든다."""
from __future__ import annotations

import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ussb.data import Bar, PriceBook  # noqa: E402


def business_days(n: int, start_year: int = 2019) -> list[str]:
    import datetime as dt

    d = dt.date(start_year, 1, 1)
    out = []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += dt.timedelta(days=1)
    return out


def make_bar(date: str, price: float, drift: float = 0.0) -> Bar:
    o = price * (1 + drift * 0.2)
    c = price * (1 + drift)
    h = max(o, c) * 1.004
    l = min(o, c) * 0.996
    return Bar(date=date, open=o, high=h, low=l, close=c, adj_close=c, volume=1_000_000.0)


def make_book(
    n: int = 420,
    tickers: dict[str, tuple[float, float]] | None = None,
    start_year: int = 2019,
) -> PriceBook:
    """tickers = {티커: (시작가, 일간 수익률)}."""
    tickers = tickers or {
        "SPY": (300.0, 0.0004),
        "QQQ": (200.0, 0.0006),
        "QQQM": (100.0, 0.0006),
        "SPYM": (30.0, 0.0004),
        "SGOV": (100.0, 0.0001),
        "BIL": (91.0, 0.0001),
        "IEF": (90.0, 0.00005),
    }
    dates = business_days(n, start_year)
    series: dict[str, list[Bar]] = {}
    for tk, (p0, drift) in tickers.items():
        price = p0
        bars = []
        for d in dates:
            # 결정론적 잔물결(추세는 유지)
            wobble = 0.002 * math.sin(len(bars) / 7.0)
            price = price * (1 + drift + wobble)
            bars.append(make_bar(d, price, drift))
        series[tk] = bars
    return PriceBook(series)
