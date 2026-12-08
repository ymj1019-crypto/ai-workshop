"""Module 7 — 밸류에이션 계산: price + statement → multiples, with explicit gaps.

No method returns 0 or a made-up median when its input is missing. Each
multiple is either a number or ``None`` plus a reason in ``missing``. The score
layer does not fill a gap either — a sub-factor that cannot be measured stays
unmeasured and the block is reported as incomplete (D15, 2026-12-08).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from .statements import StatementView

MULTIPLES = ("per", "pbr", "psr", "ev_ebitda", "earnings_yield", "book_yield")


@dataclass(frozen=True)
class Valuation:
    ticker: str
    as_of: datetime
    marcap: Optional[float]
    per: Optional[float] = None
    pbr: Optional[float] = None
    psr: Optional[float] = None
    ev_ebitda: Optional[float] = None
    earnings_yield: Optional[float] = None
    book_yield: Optional[float] = None
    missing: Tuple[str, ...] = ()

    def payload(self) -> dict:
        return {
            "ticker": self.ticker,
            "as_of": self.as_of,
            "marcap": self.marcap,
            "per": self.per,
            "pbr": self.pbr,
            "psr": self.psr,
            "ev_ebitda": self.ev_ebitda,
            "earnings_yield": self.earnings_yield,
            "book_yield": self.book_yield,
            "missing": list(self.missing),
        }


def _ratio(num: Optional[float], den: Optional[float]) -> Optional[float]:
    if num is None or den is None or den <= 0:
        return None
    return num / den


def compute_valuation(
    ticker: str,
    as_of: datetime,
    marcap: Optional[float],
    view: Optional[StatementView],
) -> Valuation:
    missing: List[str] = []
    per = pbr = psr = ev_ebitda = ey = by = None
    if not marcap or marcap <= 0:
        missing.append("MARCAP")
    if view is None:
        missing.extend(MULTIPLES)
        return Valuation(ticker, as_of, marcap, None, None, None, None, None, None, tuple(missing))

    accounts = view.accounts
    net_income = accounts.get("net_income")
    equity = accounts.get("equity")
    revenue = accounts.get("revenue")
    op_income = accounts.get("operating_income")
    depreciation = accounts.get("depreciation")
    debt = accounts.get("interest_bearing_debt")
    cash = accounts.get("cash")

    if net_income is not None and net_income > 0:
        per = _ratio(marcap, net_income)
        ey = _ratio(net_income, marcap)
    else:
        missing.append("net_income<=0:PER")
    if equity is not None and equity > 0:
        pbr = _ratio(marcap, equity)
        by = _ratio(equity, marcap)
    else:
        missing.append("equity<=0:PBR")
    if revenue is not None and revenue > 0:
        psr = _ratio(marcap, revenue)
    else:
        missing.append("revenue<=0:PSR")
    if op_income is not None and depreciation is not None and op_income > 0 and depreciation >= 0:
        ebitda = op_income + depreciation
        ev = (marcap or 0) + (debt or 0) - (cash or 0)
        if ebitda > 0 and ev > 0:
            ev_ebitda = ev / ebitda
    if ev_ebitda is None:
        missing.append("ev_ebitda")

    return Valuation(
        ticker=ticker, as_of=as_of, marcap=marcap, per=per, pbr=pbr, psr=psr,
        ev_ebitda=ev_ebitda, earnings_yield=ey, book_yield=by,
        missing=tuple(missing),
    )


def sector_median(values: Sequence[Optional[float]]) -> Optional[float]:
    clean = sorted(v for v in values if v is not None and v > 0)
    if not clean:
        return None
    mid = len(clean) // 2
    if len(clean) % 2:
        return clean[mid]
    return (clean[mid - 1] + clean[mid]) / 2.0


def relative_to_sector(value: Optional[float], median: Optional[float]) -> Optional[float]:
    """1.0 = at the sector median; <1 cheaper. None if either side is missing."""
    if value is None or median is None or median <= 0 or value <= 0:
        return None
    return value / median
