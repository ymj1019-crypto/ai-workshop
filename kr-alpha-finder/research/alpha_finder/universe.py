"""Module 1 — 기업 유니버스: which stocks may enter the pipeline at ``t``.

The thresholds below are a **research hypothesis**, not an optimised constant.
They are named ``HYPOTHESIS_V0`` and the report (§C.3) lists the sensitivity
grid that will be run against them. Nothing in this module may silently widen
a bound: a config is fingerprinted into every ranking snapshot so two rankings
with different universes cannot be compared by accident.

Missing data is handled the conservative way: a stock whose 관리·경고·정지
history or share count is unknown is excluded and counted, not assumed clean.
``missing_policy="flag"`` keeps it with a flag for sensitivity runs only.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .pit import PitStore
from .schema import FundamentalRecord, ListingRecord, PriceBar, sha256_hex

EXCLUSION_REASONS = (
    "SECURITY_TYPE", "DELISTED", "TRADING_HALT", "ADMIN_ISSUE", "ADMIN_UNKNOWN",
    "NOT_YET_LISTED", "MARCAP_LOW", "MARCAP_HIGH", "ADV_LOW", "SHORT_HISTORY",
    "DATA_MISSING", "NO_PRICE",
)

# Research hypothesis v0 — NOT a tuned optimum (report §C.3).
HYPOTHESIS_V0 = dict(
    marcap_min=50_000_000_000,      # 500억
    marcap_max=3_000_000_000_000,   # 3조
    adv20_min=3_000_000_000,        # 30억
    min_sessions=250,
    adv_window=20,
)

# Sensitivity grid to be run later; kept next to the hypothesis so a reader
# cannot mistake one value for a settled parameter.
SENSITIVITY_GRID: Tuple[Mapping[str, int], ...] = tuple(
    dict(marcap_min=m, adv20_min=a)
    for m in (30_000_000_000, 50_000_000_000, 100_000_000_000)
    for a in (1_000_000_000, 3_000_000_000, 5_000_000_000)
)


@dataclass(frozen=True)
class UniverseConfig:
    marcap_min: int = HYPOTHESIS_V0["marcap_min"]
    marcap_max: int = HYPOTHESIS_V0["marcap_max"]
    adv20_min: int = HYPOTHESIS_V0["adv20_min"]
    min_sessions: int = HYPOTHESIS_V0["min_sessions"]
    adv_window: int = HYPOTHESIS_V0["adv_window"]
    include_preferred: bool = False
    include_reit: bool = False
    include_spac: bool = False
    include_etf: bool = False
    missing_policy: str = "exclude"          # "exclude" (default) | "flag"
    min_members: int = 0                     # 이 값 미만이면 신규 선정 중단 (무극이 §2.3: 100)
    label: str = "hypothesis-v0"
    # 시점별 업종 태그를 사업보고서(연 1회)에서 얻는다는 전제를 켜고 끈다.
    # 2026-12-08 결정 ⑥: 이 전제를 결과 라벨에 `SECTOR_LOOKAHEAD`로 고정하는 조건으로
    # G0를 "조건부 통과"로 인정한다. 태그가 진짜 PIT 시계열이 되면 False로 내린다.
    sector_lookahead: bool = True

    def fingerprint(self) -> str:
        return sha256_hex(self.__dict__)[:12]

    def sensitivity_variants(self) -> Tuple["UniverseConfig", ...]:
        return tuple(
            replace(self, marcap_min=g["marcap_min"], adv20_min=g["adv20_min"],
                    label=f"sens-{g['marcap_min'] // 100_000_000}억-{g['adv20_min'] // 100_000_000}억")
            for g in SENSITIVITY_GRID
        )


@dataclass(frozen=True)
class UniverseMember:
    ticker: str
    name: str
    market: str
    marcap: int
    adv20: float
    last_close: float
    sessions: int
    sector: Optional[str]
    flags: Tuple[str, ...] = ()

    def payload(self) -> dict:
        return {
            "ticker": self.ticker,
            "name": self.name,
            "market": self.market,
            "marcap": self.marcap,
            "adv20": self.adv20,
            "last_close": self.last_close,
            "sessions": self.sessions,
            "sector": self.sector,
            "flags": list(self.flags),
        }


@dataclass(frozen=True)
class Exclusion:
    ticker: str
    name: str
    reason: str
    detail: str = ""


@dataclass(frozen=True)
class UniverseSnapshot:
    as_of: datetime
    config: UniverseConfig
    members: Tuple[UniverseMember, ...]
    excluded: Tuple[Exclusion, ...]
    notes: Tuple[str, ...] = ()
    selection_halted: bool = False

    @property
    def tickers(self) -> Tuple[str, ...]:
        return tuple(m.ticker for m in self.members)

    @property
    def config_fingerprint(self) -> str:
        return self.config.fingerprint()

    def payload(self) -> dict:
        return {
            "as_of": self.as_of,
            "config": {k: v for k, v in self.config.__dict__.items()},
            "config_fingerprint": self.config_fingerprint,
            "members": [m.payload() for m in self.members],
            "excluded": [e.__dict__ for e in self.excluded],
            "notes": list(self.notes),
            "selection_halted": self.selection_halted,
        }

    def funnel(self) -> Dict[str, int]:
        out: Dict[str, int] = {"universe": len(self.members)}
        for exc in self.excluded:
            out[exc.reason] = out.get(exc.reason, 0) + 1
        return out


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _latest_listings(store: PitStore, t: datetime) -> Dict[str, ListingRecord]:
    rows = [r for r in store.as_of(t, "listing") if isinstance(r, ListingRecord)]
    latest: Dict[str, ListingRecord] = {}
    for row in rows:
        current = latest.get(row.ticker)
        if current is None or row.data_date > current.data_date:
            latest[row.ticker] = row
    return latest


def _bars_by_ticker(store: PitStore, t: datetime) -> Dict[str, List[PriceBar]]:
    rows = [r for r in store.as_of(t, "price")
            if isinstance(r, PriceBar) and r.valid_bar]
    out: Dict[str, List[PriceBar]] = {}
    for row in rows:
        out.setdefault(row.ticker, []).append(row)
    for ticker in out:
        out[ticker].sort(key=lambda b: b.data_date)
    return out


def _shares_outstanding(store: PitStore, t: datetime) -> Dict[str, int]:
    rows = [r for r in store.as_of(t, "fundamental") if isinstance(r, FundamentalRecord)]
    latest: Dict[str, FundamentalRecord] = {}
    for row in rows:
        current = latest.get(row.ticker)
        # prefer consolidated, then the most recent fiscal end
        rank = (row.fiscal_basis == "CONSOLIDATED", row.data_date)
        if current is None or rank > (current.fiscal_basis == "CONSOLIDATED", current.data_date):
            latest[row.ticker] = row
    return {k: v.shares_outstanding for k, v in latest.items() if v.shares_outstanding}


# ---------------------------------------------------------------------------
# builder
# ---------------------------------------------------------------------------

def build_universe(store: PitStore, t: datetime, config: Optional[UniverseConfig] = None) -> UniverseSnapshot:
    cfg = config or UniverseConfig()
    listings = _latest_listings(store, t)
    bars = _bars_by_ticker(store, t)
    shares = _shares_outstanding(store, t)

    members: List[UniverseMember] = []
    excluded: List[Exclusion] = []
    notes: List[str] = []
    admin_unknown = sector_missing = 0

    def drop(ticker: str, name: str, reason: str, detail: str = "") -> None:
        excluded.append(Exclusion(ticker, name, reason, detail))

    for ticker in sorted(listings):
        listing = listings[ticker]
        name = listing.name or ticker
        series = bars.get(ticker, [])
        flags: List[str] = []

        # 1. security type
        sec = listing.security_type
        if sec == "PREFERRED" and not cfg.include_preferred:
            drop(ticker, name, "SECURITY_TYPE", "우선주"); continue
        if sec == "REIT" and not cfg.include_reit:
            drop(ticker, name, "SECURITY_TYPE", "리츠"); continue
        if sec == "SPAC" and not cfg.include_spac:
            drop(ticker, name, "SECURITY_TYPE", "스팩"); continue
        if sec in ("ETF", "ETN") and not cfg.include_etf:
            drop(ticker, name, "SECURITY_TYPE", sec); continue

        # 2. listing window
        if listing.listing_date and listing.listing_date > t.date():
            drop(ticker, name, "NOT_YET_LISTED"); continue
        if listing.delisting_date and listing.delisting_date <= t.date():
            drop(ticker, name, "DELISTED", listing.delisting_date.isoformat()); continue

        # 3. trading halt and admin issue
        if listing.trading_halt:
            drop(ticker, name, "TRADING_HALT"); continue
        if not listing.admin_known:
            if cfg.missing_policy == "exclude":
                drop(ticker, name, "ADMIN_UNKNOWN", "관리·경고 이력 없음 (G0 #1)"); continue
            flags.append("ADMIN_UNKNOWN")
            admin_unknown += 1
        elif listing.admin_flag:
            drop(ticker, name, "ADMIN_ISSUE"); continue

        # 4. price history
        if not series:
            drop(ticker, name, "NO_PRICE"); continue
        last = series[-1]
        if len(series) < cfg.min_sessions:
            drop(ticker, name, "SHORT_HISTORY", f"{len(series)} < {cfg.min_sessions}"); continue
        window = series[-cfg.adv_window:]
        adv20 = sum(b.amount for b in window) / len(window)

        # 5. size
        share_count = shares.get(ticker)
        if not share_count:
            drop(ticker, name, "DATA_MISSING", "상장주식수 없음"); continue
        marcap = int(round(last.close * share_count))
        if marcap < cfg.marcap_min:
            drop(ticker, name, "MARCAP_LOW", f"{marcap:,}"); continue
        if marcap > cfg.marcap_max:
            drop(ticker, name, "MARCAP_HIGH", f"{marcap:,}"); continue

        # 6. liquidity
        if adv20 < cfg.adv20_min:
            drop(ticker, name, "ADV_LOW", f"{adv20:,.0f}"); continue

        # 7. optional column gaps are flags, not exclusions
        if listing.sector is None:
            flags.append("SECTOR_UNKNOWN")
            sector_missing += 1

        members.append(UniverseMember(
            ticker=ticker, name=name, market=listing.market, marcap=marcap,
            adv20=adv20, last_close=last.close, sessions=len(series),
            sector=listing.sector, flags=tuple(flags),
        ))

    if admin_unknown:
        notes.append(f"관리 이력 결측 {admin_unknown}종목은 정책 '{cfg.missing_policy}'로 처리")
    if sector_missing:
        notes.append(f"섹터 태그 결측 {sector_missing}종목 — 섹터중립 점수는 시장중립으로 대체")
    if cfg.sector_lookahead:
        notes.append(
            "SECTOR_LOOKAHEAD: 업종 태그는 연 1회 사업보고서 기준(업종 변경 공시일로 갱신) — "
            "G0 조건부 통과(결정 ⑥). 중립화는 수축 추정 w_s = n_s/(n_s+10), 업종 쿼터·편중 검사 필수"
        )

    halted = bool(cfg.min_members and len(members) < cfg.min_members)
    if halted:
        notes.append(
            f"유니버스 {len(members)}종목 < 하한 {cfg.min_members}종목 — 신규 선정 중단(기존 추천 유지)"
        )
    return UniverseSnapshot(
        as_of=t, config=cfg, members=tuple(members),
        excluded=tuple(excluded), notes=tuple(notes), selection_halted=halted,
    )
