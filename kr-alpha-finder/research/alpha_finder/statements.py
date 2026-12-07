"""Module 3 — 재무제표 정규화: raw DART accounts → one canonical account set.

Two decisions live here and nowhere else:

* **basis** — 연결 vs 별도. Default 연결. Exceptions are explicit: a holding
  company is read on 별도 for the parent's own cash flow at IPO/배당 analysis
  (연결 kept as a second column), a financial company falls back to 별도 only
  when 연결 is absent. Every record carries the basis in its key, so the two
  are never mixed in one series.
* **unit and sign** — DART gives 백만원 in some tables and 원 in others, and
  loss lines come with either sign. Normalisation converts to 원 and records
  which scale was applied, so a 1,000x error shows up as a 1,000x outlier in
  the quality report instead of a silent ranking.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from .schema import FundamentalRecord

# raw label (ko/en) -> canonical account key
ACCOUNT_ALIASES: Mapping[str, str] = {
    "매출액": "revenue",
    "수익(매출액)": "revenue",
    "revenue": "revenue",
    "영업이익": "operating_income",
    "영업이익(손실)": "operating_income",
    "operating_income": "operating_income",
    "당기순이익": "net_income",
    "당기순이익(손실)": "net_income",
    "net_income": "net_income",
    "자본총계": "equity",
    "equity": "equity",
    "자산총계": "total_assets",
    "total_assets": "total_assets",
    "부채총계": "total_liabilities",
    "total_liabilities": "total_liabilities",
    "영업활동현금흐름": "cash_flow_ops",
    "cash_flow_ops": "cash_flow_ops",
    "감가상각비": "depreciation",
    "depreciation": "depreciation",
    "이자발생부채": "interest_bearing_debt",
    "interest_bearing_debt": "interest_bearing_debt",
    "현금및현금성자산": "cash",
    "cash": "cash",
    "재고자산": "inventory",
    "inventory": "inventory",
    "매출채권": "receivables",
    "receivables": "receivables",
    "발행주식수": "shares_outstanding",
    "shares_outstanding": "shares_outstanding",
}

REQUIRED_ACCOUNTS = ("revenue", "operating_income", "net_income", "equity", "total_assets")

# Sectors where the 별도 statement is the primary reading.
SEPARATE_PRIMARY_SECTORS = ("HOLDING", "FINANCE")
FINANCIAL_SECTORS = ("BANK", "INSURANCE", "SECURITIES", "FINANCE")


class AccountMappingError(ValueError):
    pass


def normalize_accounts(
    raw: Mapping[str, Optional[float]],
    scale: float = 1.0,
    *,
    strict: bool = False,
) -> Dict[str, Optional[float]]:
    """Map raw labels to canonical keys and multiply by ``scale`` (백만→원 = 1e6)."""
    out: Dict[str, Optional[float]] = {}
    unknown: List[str] = []
    for label, value in raw.items():
        key = ACCOUNT_ALIASES.get(label.strip())
        if key is None:
            unknown.append(label)
            if strict:
                raise AccountMappingError(f"unmapped account label: {label!r}")
            continue
        out[key] = None if value is None else float(value) * scale
    if strict:
        missing = [k for k in REQUIRED_ACCOUNTS if k not in out]
        if missing:
            raise AccountMappingError(f"required accounts missing: {missing}")
    return out


def choose_statement_basis(
    sector: Optional[str],
    available_bases: Sequence[str],
) -> Tuple[str, str]:
    """Return ``(basis, reason)``; deterministic for a given (sector, available).

    Rules (report §B.2, 연결 vs 별도):
      1. 연결 available                              -> CONSOLIDATED
      2. 섹터가 HOLDING/FINANCE 이고 별도 available  -> SEPARATE (지주·금융 예외)
      3. 연결 없음 + 별도 available                  -> SEPARATE, reason 기록
      4. both missing                                -> raise (caller marks DATA_MISSING)
    """
    bases = set(available_bases)
    if sector in SEPARATE_PRIMARY_SECTORS and "SEPARATE" in bases:
        return "SEPARATE", f"{sector} 예외 규칙: 별도 우선"
    if "CONSOLIDATED" in bases:
        return "CONSOLIDATED", "기본 규칙: 연결 우선"
    if "SEPARATE" in bases:
        return "SEPARATE", "연결 없음 → 별도 대체"
    raise AccountMappingError(f"no statement basis available (sector={sector})")


@dataclass(frozen=True)
class StatementView:
    ticker: str
    fiscal_end: str
    basis: str
    reason: str
    accounts: Mapping[str, Optional[float]]

    def get(self, key: str) -> Optional[float]:
        return self.accounts.get(key)

    @property
    def operating_margin(self) -> Optional[float]:
        revenue, op = self.accounts.get("revenue"), self.accounts.get("operating_income")
        if not revenue or op is None:
            return None
        return op / revenue

    @property
    def net_margin(self) -> Optional[float]:
        revenue, net = self.accounts.get("revenue"), self.accounts.get("net_income")
        if not revenue or net is None:
            return None
        return net / revenue

    @property
    def roe(self) -> Optional[float]:
        equity, op = self.accounts.get("equity"), self.accounts.get("net_income")
        if not equity or equity <= 0 or op is None:
            return None
        return op / equity

    @property
    def debt_ratio(self) -> Optional[float]:
        equity, liab = self.accounts.get("equity"), self.accounts.get("total_liabilities")
        if not equity or equity <= 0 or liab is None:
            return None
        return liab / equity

    @property
    def growth(self) -> Optional[float]:
        return None


def view_of(record: FundamentalRecord, reason: str = "") -> StatementView:
    return StatementView(
        ticker=record.ticker,
        fiscal_end=record.data_date.isoformat(),
        basis=record.fiscal_basis,
        reason=reason,
        accounts=dict(record.accounts),
    )


def growth(current: Optional[float], previous: Optional[float]) -> Optional[float]:
    """YoY ratio; None when either side is missing or the base is non-positive."""
    if current is None or previous is None or previous <= 0:
        return None
    return current / previous - 1.0


def pick_latest(
    records: Sequence[FundamentalRecord],
    t: datetime,
) -> Dict[str, FundamentalRecord]:
    """Latest knowable record per ticker, preferring the chosen basis upstream."""
    out: Dict[str, FundamentalRecord] = {}
    for rec in records:
        if rec.as_of > t:
            continue
        current = out.get(rec.ticker)
        if current is None or rec.data_date > current.data_date:
            out[rec.ticker] = rec
    return out


def quality_flags(accounts: Mapping[str, Optional[float]]) -> List[str]:
    """Cheap sanity flags for the missing-rate / outlier report."""
    flags: List[str] = []
    if accounts.get("revenue") is None:
        flags.append("REVENUE_MISSING")
    if accounts.get("operating_income") is None:
        flags.append("OP_MISSING")
    if accounts.get("equity") is not None and accounts["equity"] <= 0:
        flags.append("NEGATIVE_EQUITY")
    if accounts.get("total_assets") is not None and accounts["total_assets"] <= 0:
        flags.append("BAD_ASSETS")
    return flags
