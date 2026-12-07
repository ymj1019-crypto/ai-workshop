"""Module 2 — DART 데이터 수집 (offline stub).

The design stage is explicitly not allowed to call OpenDART in bulk, so this
module fixes the interface and the record conversion and raises
``NetworkDisabled`` if anything tries to go out. A later task swaps the fetch
functions for real ones; the conversion into ``DisclosureRecord`` /
``FundamentalRecord`` (which carry the 8 fields) does not change.

``as_of`` is an argument, never a guess. DART publishes 정정 filings after the
market close; the caller decides what time a filing became usable and records
it. Defaulting to midnight would make a same-day backtest look clairvoyant.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .disclosures import apply_classification
from .schema import DisclosureRecord, FundamentalRecord, KST  # noqa: F401  (KST re-exported)


class NetworkDisabled(RuntimeError):
    """Raised by every stub fetch: the design stage makes no network calls."""


DART_CLOSE = time(18, 0)


def filing_as_of(published_at: date, at: time = DART_CLOSE) -> datetime:
    """Default availability instant for a filing published on ``published_at``."""
    return datetime.combine(published_at, at, timezone(timedelta(hours=9)))


def conservative_as_of(published_at: date) -> datetime:
    """무극이 §2.1 규칙: 시각 미상이면 **다음 거래일 00:00 KST**으로 보수 처리.

    Being late is safe; being early is look-ahead. Used when the source gives a
    date but no receipt time.
    """
    day = published_at + timedelta(days=1)
    return datetime.combine(day, time(0, 0), timezone(timedelta(hours=9)))


@dataclass(frozen=True)
class RawFiling:
    """Shape of one OpenDART ``list.json`` row, trimmed to what we use."""

    corp_code: str
    ticker: str
    report_nm: str
    rcept_no: str
    rcept_dt: date
    url: str = ""
    body: str = ""
    contract_amount: Optional[float] = None


class DartCollector:
    """Interface only. Every method raises until a real client is wired in."""

    def __init__(self, api_key_present: bool = False) -> None:
        self.api_key_present = api_key_present

    def fetch_filings(self, ticker: str, start: date, end: date) -> Tuple[RawFiling, ...]:
        raise NetworkDisabled("DART fetch disabled in the design stage (no network calls)")

    def fetch_statements(self, ticker: str, fiscal_end: date, basis: str) -> Mapping[str, Optional[float]]:
        raise NetworkDisabled("DART fetch disabled in the design stage (no network calls)")

    def fetch_corp_codes(self) -> Mapping[str, str]:
        raise NetworkDisabled("DART fetch disabled in the design stage (no network calls)")


def filing_to_record(
    raw: RawFiling,
    *,
    as_of: datetime,
    model_version: str = "dart-collect-v1",
    marcap: Optional[float] = None,
) -> DisclosureRecord:
    """Convert a raw filing into a validated, classified record."""
    record = DisclosureRecord(
        ticker=raw.ticker,
        data_date=raw.rcept_dt,
        published_at=raw.rcept_dt,
        as_of=as_of,
        source=f"DART:{raw.rcept_no}",
        first_collected_at=as_of,
        revisions=(),
        model_version=model_version,
        doc_id=raw.rcept_no,
        title=raw.report_nm,
        url=raw.url,
    )
    record = apply_classification(
        record, raw.body,
        contract_amount=raw.contract_amount, marcap=marcap,
    )
    problems = record.violations()
    if problems:
        raise ValueError("; ".join(str(p) for p in problems))
    return record


def statements_to_record(
    ticker: str,
    fiscal_end: date,
    basis: str,
    accounts: Mapping[str, Optional[float]],
    *,
    published_at: date,
    as_of: datetime,
    shares_outstanding: Optional[int] = None,
    model_version: str = "dart-normalise-v1",
) -> FundamentalRecord:
    record = FundamentalRecord(
        ticker=ticker,
        data_date=fiscal_end,
        published_at=published_at,
        as_of=as_of,
        source=f"DART:{ticker}:{fiscal_end.isoformat()}:{basis}",
        first_collected_at=as_of,
        revisions=(),
        model_version=model_version,
        fiscal_basis=basis,
        shares_outstanding=shares_outstanding,
        accounts=dict(accounts),
    )
    problems = record.violations()
    if problems:
        raise ValueError("; ".join(str(p) for p in problems))
    return record
