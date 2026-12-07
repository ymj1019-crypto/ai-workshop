"""Point-in-time universe construction.

Every field used for membership is the value that was knowable on the signal
session: previous session's close, ADV20 up to that session, listed shares on
that session, the listing date, the delisting/admin window, and the tag *only*
if its snapshot predates the session (``allow_tag_lookahead`` otherwise, and the
result records that the bias is present).

v1 defect reproduced here: the universe used *today's* tag for a 2021 signal.
``tag_lookahead_used`` makes that visible per session and in the manifest.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

import pandas as pd

from .config import Config
from .errors import PITViolation

SECTOR_BUCKETS = ("SEC", "SFT", "PRT", "PWR")


@dataclass(frozen=True)
class UniverseRow:
    code: str
    session: date
    sector: str
    close: float
    adj_close: float
    marcap: float
    adv20: float
    listed_days: int
    market: str


@dataclass
class UniverseResult:
    session: date
    rows: Dict[str, UniverseRow]
    rejects: Counter
    overlap_ratio: float
    ok: bool
    fail_reason: str = ""
    tag_lookahead_used: bool = False

    def codes(self) -> Set[str]:
        return set(self.rows)


def _listed_days(listing_date: Optional[date], session: date,
                 first_seen: Optional[date], session_index: Mapping[date, int]) -> int:
    """Trading sessions since listing. Falls back to first observed session."""
    anchor = listing_date or first_seen
    if anchor is None:
        return 0
    if anchor not in session_index:
        # listing before the data window: count from the window start
        known = [d for d in session_index if d >= anchor]
        if not known:
            return 0
        anchor = min(known)
        if listing_date is not None and listing_date < anchor:
            return len(session_index)  # listed before window: treat as seasoned
    return session_index.get(session, 0) - session_index.get(anchor, 0) + 1


def build_universe(day: pd.DataFrame, cfg: Config, *,
                   session: date,
                   session_index: Mapping[date, int],
                   first_seen: Mapping[str, date],
                   exclude: Optional[Set[str]] = None,
                   v3_reference: Optional[Set[str]] = None,
                   allow_tag_lookahead: bool = False,
                   require_valid_bar: bool = True) -> UniverseResult:
    """Filter one session's rows into the smallmid universe."""
    rejects: Counter = Counter()
    rows: Dict[str, UniverseRow] = {}
    exclude = exclude or set()
    buckets = tuple(cfg["U_SECTOR_BUCKETS"])
    tag_lookahead_used = False

    total = 0
    for r in day.itertuples(index=False):
        total += 1
        code = r.code
        if code in exclude:
            rejects["F_DUP_PROTINA_OR_V3"] += 1
            continue
        if require_valid_bar and not bool(r.valid_bar):
            rejects["F_INVALID_BAR"] += 1
            continue
        if not str(code).isdigit() or len(str(code)) != 6:
            rejects["F_CODE"] += 1
            continue
        market = str(r.market)
        if market not in ("KOSPI", "KOSDAQ", "STK", "KSQ"):
            rejects["F_MARKET_SCOPE"] += 1
            continue
        if bool(r.admin_flag):
            rejects["F_ADMIN"] += 1
            continue
        close = float(r.close)
        if not (cfg["U_PRICE_MIN"] <= close <= cfg["U_PRICE_MAX"]):
            rejects["F_PRICE"] += 1
            continue
        mcap = float(r.marcap)
        if not (cfg["U_MCAP_MIN"] <= mcap <= cfg["U_MCAP_MAX"]):
            rejects["F_MCAP"] += 1
            continue
        adv = float(r.adv20) if pd.notna(r.adv20) else float("nan")
        if pd.isna(adv) or not (cfg["U_ADV20_MIN"] <= adv <= cfg["U_ADV20_MAX"]):
            rejects["F_ADV"] += 1
            continue
        ld = _listed_days(r.listing_date if pd.notna(r.listing_date) else None,
                          session,
                          first_seen.get(code),
                          session_index)
        if ld < cfg["U_LISTED_DAYS_MIN"]:
            rejects["F_LISTED"] += 1
            continue
        sector = str(r.sector_tag or "")
        tag_ts = getattr(r, "tag_available_at", None)
        if sector == "":
            rejects["F_SECTOR"] += 1
            continue
        if sector not in buckets:
            rejects["F_SECTOR"] += 1
            continue
        if tag_ts is not None and pd.notna(tag_ts):
            if pd.Timestamp(tag_ts).date() > session:
                if not allow_tag_lookahead:
                    rejects["F_TAG_NOT_PIT"] += 1
                    continue
                tag_lookahead_used = True
        rows[code] = UniverseRow(code=code, session=session, sector=sector, close=close,
                                 adj_close=float(r.adj_close), marcap=mcap, adv20=adv,
                                 listed_days=int(ld), market=market)

    overlap = 0.0
    if v3_reference and rows:
        overlap = len(set(rows) & set(v3_reference)) / len(rows)
    fail = ""
    if not rows:
        fail = "EMPTY"
    elif len(rows) < cfg["U_MIN_UNIVERSE"]:
        fail = "THIN"
    elif overlap > cfg["U_V3_OVERLAP_MAX"]:
        fail = "V3_OVERLAP"
        rejects["F_V3_OVERLAP"] += 1
    return UniverseResult(session=session, rows=rows, rejects=rejects, overlap_ratio=overlap,
                          ok=fail == "", fail_reason=fail, tag_lookahead_used=tag_lookahead_used)


def v3_top60_proxy(day: pd.DataFrame, n: int = 60) -> Set[str]:
    """Previous-session turnover top-N, the v1 proxy for the v3 watch list.

    The proxy is computed from the *same session's* turnover only when the caller
    passes that session's frame; the engine passes the previous session so the
    exclusion is knowable before the open. v1 built the set from the entry day's
    full-day turnover, which is future information at the open.
    """
    if day is None or len(day) == 0:
        return set()
    d = day[day["valid_bar"]]
    top = d.sort_values(["amount", "code"], ascending=[False, True]).head(n)
    return set(top["code"])


def apply_exclusions(rows: Dict[str, UniverseRow], *, v3: Set[str],
                     protina: Set[str]) -> Tuple[Dict[str, UniverseRow], Counter]:
    """Set difference only. No score penalties: a deduction leaves a path in."""
    rejects: Counter = Counter()
    keep: Dict[str, UniverseRow] = {}
    for code, row in rows.items():
        if code in protina:
            rejects["F_DUP_PROTINA"] += 1
            continue
        if code in v3:
            rejects["F_DUP_V3"] += 1
            continue
        keep[code] = row
    return keep, rejects
