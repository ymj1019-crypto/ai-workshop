"""Synthetic fixtures — no network, no real company names, deterministic.

Every code here is fabricated ("합성소재", 100001 …). The numbers are chosen so
that the universe funnel has one stock per exclusion reason, which is what the
tests assert. Rebuilding the fixture twice must give identical hashes;
``test_fixtures`` checks that.

``include_shares=False`` builds the same history without 상장주식수, which is
how the "DATA_MISSING makes the universe smaller" path is tested.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Dict, List, Optional, Sequence, Tuple

from .dart import statements_to_record
from .pit import PitStore
from .schema import (
    KST,
    AiAssessment,
    DisclosureRecord,
    FlowRecord,
    FundamentalRecord,
    IndustryRecord,
    ListingRecord,
    PriceBar,
)
from .statements import normalize_accounts

T0 = datetime(2026, 11, 30, 18, 0, tzinfo=KST)          # default evaluation instant
SESSIONS = 300
CLOSE = time(15, 30)


@dataclass(frozen=True)
class CompanySpec:
    ticker: str
    name: str
    marcap: float                 # target market cap, KRW
    adv: float                    # target 20-day average traded value, KRW
    sector: Optional[str]
    base_price: float
    growth: float                 # YoY revenue growth
    op_margin: float
    roe: float
    debt_ratio: float
    security_type: str = "COMMON"
    market: str = "KOSPI"
    admin_flag: bool = False
    admin_known: bool = True
    trading_halt: bool = False
    delisting: Optional[date] = None
    listing: Optional[date] = None


SPECS: Tuple[CompanySpec, ...] = (
    CompanySpec("100001", "합성소재", 800_000_000_000, 12_000_000_000, "SEMI", 12_000, 0.28, 0.11, 0.14, 0.55),
    CompanySpec("100002", "합성전기", 1_200_000_000_000, 6_000_000_000, "PWR", 30_000, 0.35, 0.13, 0.17, 0.40),
    CompanySpec("100003", "합성바이오", 300_000_000_000, 5_000_000_000, "BIO", 18_000, 0.12, 0.18, 0.09, 0.20),
    CompanySpec("100004", "합성기계", 450_000_000_000, 4_000_000_000, "ROBOT", 9_000, 0.08, 0.07, 0.08, 0.65),
    CompanySpec("100005", "합성반도체", 2_400_000_000_000, 9_000_000_000, "SEMI", 45_000, 0.42, 0.22, 0.21, 0.30),
    CompanySpec("100006", "합성화학", 700_000_000_000, 3_500_000_000, "BATTERY", 21_000, -0.05, 0.04, 0.05, 0.95),
    # exclusion cases — one per reason
    CompanySpec("100007", "합성리츠", 600_000_000_000, 5_000_000_000, None, 5_000, 0.02, 0.30, 0.06, 0.80, security_type="REIT"),
    CompanySpec("100008", "합성스팩", 200_000_000_000, 2_000_000_000, None, 2_000, 0.0, 0.0, 0.01, 0.10, security_type="SPAC"),
    CompanySpec("100009", "합성우", 350_000_000_000, 3_000_000_000, "SEMI", 6_000, 0.10, 0.10, 0.10, 0.50, security_type="PREFERRED"),
    CompanySpec("100010", "합성저유동", 300_000_000_000, 500_000_000, "SEMI", 4_000, 0.15, 0.09, 0.10, 0.45),
    CompanySpec("100011", "합성대형", 5_000_000_000_000, 30_000_000_000, "SEMI", 90_000, 0.10, 0.15, 0.12, 0.35),
    CompanySpec("100012", "합성소형", 20_000_000_000, 2_000_000_000, "SEMI", 3_000, 0.20, 0.08, 0.09, 0.40),
    CompanySpec("100013", "합성관리", 400_000_000_000, 4_000_000_000, "SEMI", 7_000, 0.05, 0.06, 0.07, 0.60, admin_flag=True),
    CompanySpec("100014", "합성정지", 400_000_000_000, 4_000_000_000, "SEMI", 7_500, 0.05, 0.06, 0.07, 0.60, trading_halt=True),
    CompanySpec("100015", "합성폐지", 400_000_000_000, 4_000_000_000, "SEMI", 8_000, 0.05, 0.06, 0.07, 0.60,
                delisting=date(2026, 11, 20)),
    CompanySpec("100016", "합성결측", 400_000_000_000, 4_000_000_000, "SEMI", 8_500, 0.05, 0.06, 0.07, 0.60,
                admin_known=False),
)

EXPECTED_MEMBERS_AT_T0 = ("100001", "100002", "100003", "100004", "100005", "100006")


# ---------------------------------------------------------------------------
# calendars and deterministic series
# ---------------------------------------------------------------------------

def sessions_back(end: date, n: int) -> List[date]:
    out: List[date] = []
    d = end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return list(reversed(out))


def trading_days(end: date = date(2026, 11, 30), n: int = SESSIONS) -> List[date]:
    return sessions_back(end, n)


def _price(spec: CompanySpec, i: int) -> float:
    drift = 1.0 + 0.0004 * i
    wave = 1.0 + 0.06 * math.sin(i / 9.0 + (int(spec.ticker) % 7))
    return round(spec.base_price * drift * wave, 2)


def _amount(spec: CompanySpec, i: int) -> float:
    return spec.adv * (1.0 + 0.15 * math.sin(i / 3.0 + (int(spec.ticker) % 5)))


def _live_days(spec: CompanySpec, days: Sequence[date]) -> List[date]:
    if spec.delisting is None:
        return list(days)
    return [d for d in days if d < spec.delisting]


def _last_close(spec: CompanySpec, days: Sequence[date]) -> float:
    live = _live_days(spec, days)
    return _price(spec, len(live) - 1)


def company_specs() -> Tuple[CompanySpec, ...]:
    return SPECS


# ---------------------------------------------------------------------------
# record builders
# ---------------------------------------------------------------------------

def _listing_record(spec: CompanySpec, snapshot_date: date, as_of: datetime) -> ListingRecord:
    return ListingRecord(
        ticker=spec.ticker,
        data_date=snapshot_date,
        published_at=snapshot_date,
        as_of=as_of,
        source=f"KIND:listing:{snapshot_date.isoformat()}",
        first_collected_at=as_of,
        revisions=(),
        model_version="fixture-v1",
        name=spec.name,
        market=spec.market,
        listing_date=spec.listing or date(2016, 5, 2),
        delisting_date=spec.delisting,
        admin_flag=spec.admin_flag,
        admin_known=spec.admin_known,
        trading_halt=spec.trading_halt,
        security_type=spec.security_type,
        sector=spec.sector,
    )


def _fundamentals(spec: CompanySpec, fiscal_end: date, published_at: date,
                  as_of: datetime, growth: float,
                  shares: Optional[int]) -> FundamentalRecord:
    # Scale the statement off the target market cap so multiples are realistic.
    revenue = spec.marcap * 1.15 * (1.0 + growth)
    op = revenue * spec.op_margin
    net = op * 0.72
    equity = spec.marcap / (1.0 + spec.roe)
    liabilities = equity * spec.debt_ratio
    raw = {
        "매출액": revenue / 1e6,
        "영업이익": op / 1e6,
        "당기순이익": net / 1e6,
        "자본총계": equity / 1e6,
        "자산총계": (equity + liabilities) / 1e6,
        "부채총계": liabilities / 1e6,
        "영업활동현금흐름": (net * 1.1) / 1e6,
        "감가상각비": (revenue * 0.05) / 1e6,
        "이자발생부채": (equity * 0.4) / 1e6,
        "현금및현금성자산": (equity * 0.25) / 1e6,
    }
    accounts = normalize_accounts(raw, scale=1e6, strict=False)
    return statements_to_record(
        spec.ticker, fiscal_end, "CONSOLIDATED", accounts,
        published_at=published_at, as_of=as_of,
        shares_outstanding=shares, model_version="fixture-v1",
    )


def _month_end_snapshots(days: Sequence[date]) -> List[date]:
    """Last trading day of each month — the cadence the listing master arrives in."""
    buckets: Dict[Tuple[int, int], date] = {}
    for day in days:
        key = (day.year, day.month)
        if key not in buckets or day > buckets[key]:
            buckets[key] = day
    return sorted(buckets.values())


def build_fixture_store(name: str = "fixture", *, include_shares: bool = True) -> PitStore:
    """Full synthetic history: 300 sessions, three fiscal periods, flows, listings."""
    store = PitStore(name=name)
    days = trading_days()
    snapshot_date = days[-1]

    for spec in SPECS:
        for i, day in enumerate(days):
            if spec.delisting and day >= spec.delisting:
                break
            close = _price(spec, i)
            amount = _amount(spec, i)
            session_as_of = datetime.combine(day, CLOSE, KST)
            store.append(PriceBar(
                ticker=spec.ticker, data_date=day, published_at=day, as_of=session_as_of,
                source=f"KRX:bar:{spec.ticker}:{day.isoformat()}",
                first_collected_at=session_as_of, revisions=(), model_version="fixture-v1",
                close=close, volume=int(amount / close), amount=amount, market=spec.market,
            ))
            net = amount * 0.02 * math.sin(i / 5.0 + (int(spec.ticker) % 3))
            store.append(FlowRecord(
                ticker=spec.ticker, data_date=day, published_at=day, as_of=session_as_of,
                source=f"KRX:flow:{spec.ticker}:{day.isoformat()}",
                first_collected_at=session_as_of, revisions=(), model_version="fixture-v1",
                foreign_net=net, institution_net=net * 0.6, retail_net=-net * 1.6,
                adv20_amount=None,
            ))

    listing_days = _month_end_snapshots(days)
    for snapshot in listing_days:
        listing_as_of = datetime.combine(snapshot, time(8, 0), KST)
        for spec in SPECS:
            store.append(_listing_record(spec, snapshot, listing_as_of))

    for spec in SPECS:
        close = _last_close(spec, days)
        shares = int(round(spec.marcap / close)) if include_shares else None
        fy = _fundamentals(spec, date(2025, 12, 31), date(2026, 3, 16),
                           datetime(2026, 3, 16, 18, 0, tzinfo=KST), spec.growth * 0.8, shares)
        q3_prev = _fundamentals(spec, date(2025, 9, 30), date(2025, 11, 14),
                                datetime(2025, 11, 14, 18, 0, tzinfo=KST), 0.0, shares)
        q3 = _fundamentals(spec, date(2026, 9, 30), date(2026, 11, 14),
                           datetime(2026, 11, 14, 18, 0, tzinfo=KST), 0.0, shares)
        store.extend([fy, q3_prev, q3])
    return store


def add_disclosures(store: PitStore) -> None:
    """Positive/negative filings that the catalyst module can find."""
    from .disclosures import apply_classification

    def add(ticker: str, doc_id: str, day: date, title: str, body: str = "",
            contract: Optional[float] = None, marcap: Optional[float] = None) -> None:
        as_of = datetime.combine(day, time(18, 0), KST)
        record = DisclosureRecord(
            ticker=ticker, data_date=day, published_at=day, as_of=as_of,
            source=f"FIXTURE:{doc_id}", first_collected_at=as_of, revisions=(),
            model_version="fixture-v1", doc_id=doc_id, title=title, url="",
        )
        store.append(apply_classification(record, body, contract_amount=contract, marcap=marcap))

    add("100001", "FIX-2026-1101", date(2026, 11, 20), "단일판매·공급계약 체결",
        "대규모 수주 계약", contract=180_000_000_000, marcap=800_000_000_000)
    add("100002", "FIX-2026-1102", date(2026, 11, 18), "잠정실적 공시", "영업이익 증가, 흑자전환")
    add("100005", "FIX-2026-1103", date(2026, 11, 12), "생산능력 증설 투자", "증설")
    add("100003", "FIX-2026-1104", date(2026, 11, 25), "유상증자 결정", "제3자배정")
    add("100006", "FIX-2026-1105", date(2026, 11, 22), "정기보고서 제출", "")


def add_industry(store: PitStore) -> None:
    """Two monthly points per series so a trend exists."""
    series = {
        "IND:SEMI_EXPORT": (1.2, 1.9),
        "IND:GRID_ORDER": (0.4, 1.1),
        "IND:CDMO_ORDER": (0.2, 0.5),
        "IND:ROBOT_ORDER": (0.1, 0.2),
        "IND:LITHIUM_PRICE": (0.8, -0.4),
    }
    points = [date(2026, 9, 30), date(2026, 10, 31)]
    for ticker, values in series.items():
        for day, value in zip(points, values):
            as_of = datetime.combine(day, time(9, 0), KST)
            store.append(IndustryRecord(
                ticker=ticker, data_date=day, published_at=day, as_of=as_of,
                source=f"FIXTURE:{ticker}", first_collected_at=as_of, revisions=(),
                model_version="fixture-v1", indicator=ticker, value=value, unit="z",
            ))


def add_ai_assessments(store: PitStore) -> None:
    scores = {"100001": 78.0, "100002": 82.0, "100004": 45.0, "100005": 70.0}
    day = date(2026, 11, 28)
    as_of = datetime(2026, 11, 28, 20, 0, tzinfo=KST)
    docs = {"100001": ("FIX-2026-1101",), "100002": ("FIX-2026-1102",),
            "100005": ("FIX-2026-1103",), "100004": ("FIX-2026-1105",)}
    for ticker, score in scores.items():
        store.append(AiAssessment(
            ticker=ticker, data_date=day, published_at=day, as_of=as_of,
            source="AI:fixture-ai-v1", first_collected_at=as_of, revisions=(),
            model_version="fixture-ai-v1", score_ai=score,
            evidence_doc_ids=docs[ticker], rationale="합성 근거", human_reviewed=False,
        ))


def build_full_fixture(name: str = "fixture-full", *, include_shares: bool = True) -> PitStore:
    store = build_fixture_store(name, include_shares=include_shares)
    add_disclosures(store)
    add_industry(store)
    add_ai_assessments(store)
    return store


# ---------------------------------------------------------------------------
# future mutations for the invariance test
# ---------------------------------------------------------------------------

def add_future_data(store: PitStore, t: datetime = T0) -> int:
    """Append everything a *later* run would know. Must not change ``as_of(t)``.

    Includes the nastiest case: a restatement of a figure that was already used
    at ``t``. Because the correction gets a later ``as_of``, the version
    selected at ``t`` stays the original one.
    """
    from .disclosures import apply_classification

    added = 0
    last_day = trading_days()[-1]

    # 1. new price bars after t
    for offset in range(1, 11):
        day = last_day + timedelta(days=offset)
        if day.weekday() >= 5:
            continue
        session_as_of = datetime.combine(day, CLOSE, KST)
        for spec in SPECS:
            if spec.delisting:
                continue
            close = _price(spec, SESSIONS + offset) * (1.0 + 0.02 * offset)
            store.append(PriceBar(
                ticker=spec.ticker, data_date=day, published_at=day, as_of=session_as_of,
                source=f"KRX:bar:{spec.ticker}:{day.isoformat()}",
                first_collected_at=session_as_of, revisions=(), model_version="fixture-v1",
                close=close, volume=1000, amount=spec.adv, market=spec.market,
            ))
            added += 1

    # 2. a restatement of 100001's latest quarter (as_of after t)
    targets = [r for r in store.records if isinstance(r, FundamentalRecord)
               and r.ticker == "100001" and r.data_date == date(2026, 9, 30)]
    if targets:
        base = max(targets, key=lambda r: r.revision_seq)
        accounts = dict(base.accounts)
        old_revenue = accounts.get("revenue")
        accounts["revenue"] = (old_revenue or 0) * 1.4
        store.append(base.corrected(
            published_at=date(2026, 12, 4), as_of=datetime(2026, 12, 4, 18, 0, tzinfo=KST),
            source="DART:FIX-FUTURE-1", reason="정정: 매출액 수정",
            changes=(("accounts.revenue", old_revenue, accounts["revenue"]),),
            accounts=accounts,
        ))
        added += 1

    # 3. new disclosure, industry print, AI assessment
    day = date(2026, 12, 3)
    as_of = datetime(2026, 12, 3, 18, 0, tzinfo=KST)
    store.append(apply_classification(DisclosureRecord(
        ticker="100002", data_date=day, published_at=day, as_of=as_of,
        source="DART:FIX-FUTURE-2", first_collected_at=as_of, revisions=(),
        model_version="fixture-v1", doc_id="FIX-FUTURE-2", title="단일판매·공급계약 체결",
    ), "수주", contract_amount=400_000_000_000, marcap=1_200_000_000_000))
    added += 1

    store.append(IndustryRecord(
        ticker="IND:SEMI_EXPORT", data_date=date(2026, 11, 30),
        published_at=date(2026, 11, 30), as_of=datetime(2026, 12, 5, 9, 0, tzinfo=KST),
        source="FIXTURE:IND:SEMI_EXPORT",
        first_collected_at=datetime(2026, 12, 5, 9, 0, tzinfo=KST),
        revisions=(), model_version="fixture-v1", indicator="IND:SEMI_EXPORT", value=3.4, unit="z",
    ))
    added += 1

    store.append(AiAssessment(
        ticker="100005", data_date=date(2026, 12, 5), published_at=date(2026, 12, 5),
        as_of=datetime(2026, 12, 5, 20, 0, tzinfo=KST),
        source="AI:fixture-ai-v2", first_collected_at=datetime(2026, 12, 5, 20, 0, tzinfo=KST),
        revisions=(), model_version="fixture-ai-v2", score_ai=95.0,
        evidence_doc_ids=("FIX-2026-1103",), rationale="미래 평가", human_reviewed=False,
    ))
    added += 1
    return added
