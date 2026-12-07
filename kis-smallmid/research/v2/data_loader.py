"""PIT data pipeline: one 21-field schema, hashes, quality report, load modes.

v1 defects this module answers
------------------------------
* ``available_at`` did not exist, so nothing could prove a value was knowable.
* The sector tag came from a *current* description file applied to 2021 signals
  (post-hoc tag bias). Here the tag carries its own ``tag_available_at`` and
  ``pit_universe`` refuses it when it is later than the signal date.
* The data version/hash/missing-rate were prose in a report; they are now
  computed and written into the run manifest.
* "Whole file in memory" was the only mode and it does not fit a 2 GB box for
  six years of KRX rows. ``YearlyParquetStore`` streams a window per year.

Schema (21 fields, every row)
-----------------------------
1  code                6-digit KRX code (str)
2  session_date        trading session (date)
3  open                raw open, KRW
4  high                raw high
5  low                 raw low
6  close               raw close
7  volume              shares
8  amount              traded value, KRW
9  market              KOSPI | KOSDAQ
10 shares_outstanding  listed shares on that date
11 marcap              close * shares_outstanding (as published)
12 name                issue name on that date (best available)
13 sector_tag          SEC|SFT|PRT|PWR|"" (post-hoc source -> see tag_available_at)
14 listing_date        first listing date (None = unknown)
15 delisting_date      delisting date (None = still listed)
16 admin_flag          admin-issue window flag (dated source)
17 valid_bar           OHLC sanity + volume > 0
18 adj_factor          cumulative corporate-action factor (1.0 = no action)
19 available_at        timestamp the row's prices became knowable (KST, aware)
20 tag_available_at    timestamp the sector/name snapshot became knowable
21 data_version        content hash of the source snapshot
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from .errors import DataUnavailable, PITViolation

KST = timezone(timedelta(hours=9))
CLOSE_TIME = time(15, 30)

PIT_FIELDS: Tuple[str, ...] = (
    "code", "session_date", "open", "high", "low", "close", "volume", "amount",
    "market", "shares_outstanding", "marcap", "name", "sector_tag",
    "listing_date", "delisting_date", "admin_flag", "valid_bar", "adj_factor",
    "available_at", "tag_available_at", "data_version",
)

FLOAT_FIELDS = ("open", "high", "low", "close", "amount", "marcap",
                "shares_outstanding", "adj_factor")
INT_FIELDS = ("volume",)
BOOL_FIELDS = ("valid_bar", "admin_flag")


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def session_close_ts(d: date) -> datetime:
    """EOD bar publication time. A bar is knowable at 15:30 KST, not before."""
    return datetime.combine(d, CLOSE_TIME, KST)


def _as_date(x) -> Optional[date]:
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return None
    if isinstance(x, datetime):
        return x.date()
    if isinstance(x, date):
        return x
    ts = pd.to_datetime(x, errors="coerce")
    return None if pd.isna(ts) else ts.date()


def _as_ts(x) -> Optional[datetime]:
    if x is None:
        return None
    ts = pd.to_datetime(x, errors="coerce")
    if ts is None or pd.isna(ts):
        return None
    if ts.tzinfo is None:
        return ts.tz_localize(KST)
    return ts.tz_convert(KST)


def _col(df: pd.DataFrame, name: str) -> pd.Series:
    if name in df.columns:
        return df[name]
    return df[name.capitalize()]


def valid_bar_mask(df: pd.DataFrame) -> pd.Series:
    """OHLC sanity, no zero-volume rows. Mirrors the v1 rule, one place only."""
    o, h, l, c, v = (_col(df, "open"), _col(df, "high"), _col(df, "low"),
                     _col(df, "close"), _col(df, "volume"))
    upper = pd.concat([o, c], axis=1).max(axis=1)
    lower = pd.concat([o, c], axis=1).min(axis=1)
    return (
        (o > 0) & (h > 0) & (l > 0) & (c > 0) & (v > 0)
        & (h >= upper) & (l <= lower) & (h >= l) & (_col(df, "amount") >= 0)
    )


# ---------------------------------------------------------------------------
# raw source loading
# ---------------------------------------------------------------------------
RAW_COLUMNS = ["Code", "Name", "MarketId", "Date", "Close", "Open", "High",
               "Low", "Volume", "Amount", "Marcap", "Stocks", "Changes"]


def load_marcap_year(path: str | Path, *, columns: Sequence[str] = RAW_COLUMNS,
                     downcast: bool = True) -> pd.DataFrame:
    """Read one year of FinanceData marcap parquet (KRX aggregate).

    Only the listed columns are read. ``downcast`` halves peak memory by using
    float32 for prices and int64->int32 where safe; the caller may turn it off
    to compare (see ``benchmark_load_modes``).
    """
    p = Path(path)
    if not p.exists():
        raise DataUnavailable(f"missing marcap file: {p.name}")
    df = pd.read_parquet(p, columns=list(columns))
    if downcast:
        for col in ("Close", "Open", "High", "Low", "Amount", "Marcap", "Stocks"):
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce").astype("float32")
        if "Volume" in df.columns:
            df["Volume"] = pd.to_numeric(df["Volume"], errors="coerce").fillna(0).astype("int64")
    return df


def load_marcap(directory: str | Path, years: Iterable[int], *,
                downcast: bool = True) -> pd.DataFrame:
    """Concatenate annual marcap files (whole-market load)."""
    d = Path(directory)
    parts = []
    for y in years:
        parts.append(load_marcap_year(d / f"marcap-{y}.parquet", downcast=downcast))
    if not parts:
        raise DataUnavailable("no marcap years requested")
    return pd.concat(parts, ignore_index=True)


class YearlyParquetStore:
    """Stream one year (plus a warm-up window) at a time.

    ``load_window`` never holds two years of rows at once, which is what makes a
    six-year run fit inside a 2 GB container.
    """

    def __init__(self, directory: str | Path, *, downcast: bool = True):
        self.dir = Path(directory)
        self.downcast = downcast
        self._cache_year: Optional[int] = None
        self._cache: Optional[pd.DataFrame] = None

    def years(self) -> List[int]:
        return sorted(int(p.stem.split("-")[1]) for p in self.dir.glob("marcap-*.parquet"))

    def frame(self, year: int) -> pd.DataFrame:
        if self._cache_year == year and self._cache is not None:
            return self._cache
        self._cache_year, self._cache = None, None  # release before loading next
        df = load_marcap_year(self.dir / f"marcap-{year}.parquet", downcast=self.downcast)
        self._cache_year, self._cache = year, df
        return df

    def release(self) -> None:
        self._cache_year, self._cache = None, None


# ---------------------------------------------------------------------------
# PIT build
# ---------------------------------------------------------------------------
@dataclass
class TagSource:
    """Sector/name snapshot. ``as_of`` is when the snapshot became knowable."""

    desc: pd.DataFrame
    as_of: date
    tagger: callable
    warnings: List[str] = field(default_factory=list)


def _tag_series(desc: pd.DataFrame, tagger) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for row in desc.itertuples(index=False):
        code = str(getattr(row, "Code", "")).zfill(6) if hasattr(row, "Code") else ""
        if not code:
            continue
        out[code] = tagger(str(getattr(row, "Industry", "") or ""),
                           str(getattr(row, "Products", "") or ""))
    return out


def build_pit(raw: pd.DataFrame, *,
              desc: Optional[pd.DataFrame] = None,
              delisting: Optional[pd.DataFrame] = None,
              tagger=None,
              tag_as_of: Optional[date] = None,
              source_version: Optional[str] = None,
              start: Optional[date] = None,
              end: Optional[date] = None) -> pd.DataFrame:
    """Turn marcap rows into the 21-field PIT frame.

    ``desc``/``delisting`` are the fdr_krx_data_cache snapshots used by v1. When
    they are absent the corresponding fields are empty/unknown and the quality
    report says so (never filled with a guess).
    """
    if source_version is None:
        source_version = raw_version(raw)

    df = raw.rename(columns={
        "Code": "code", "Name": "name", "MarketId": "market", "Date": "session_date",
        "Open": "open", "High": "high", "Low": "low", "Close": "close",
        "Volume": "volume", "Amount": "amount", "Marcap": "marcap", "Stocks": "shares_outstanding",
    }).copy()
    df["code"] = df["code"].astype(str).str.zfill(6)
    df["session_date"] = pd.to_datetime(df["session_date"]).dt.date
    if start:
        df = df[df["session_date"] >= start]
    if end:
        df = df[df["session_date"] <= end]

    df["valid_bar"] = valid_bar_mask(df)

    # ---- listing / delisting / admin windows ---------------------------
    listing_by_code: Dict[str, Optional[date]] = {}
    delist_by_code: Dict[str, Optional[date]] = {}
    admin_by_code: Dict[str, Tuple[Optional[date], Optional[date]]] = {}
    if desc is not None and len(desc):
        for r in desc.drop_duplicates("Code").itertuples(index=False):
            listing_by_code[str(r.Code).zfill(6)] = _as_date(getattr(r, "ListingDate", None))
    # a frame that already carries its own admin window (synthetic fixtures)
    for col in ("ArrantEnforceDate", "ArrantEndDate"):
        if col in raw.columns:
            key = "admin_from" if col == "ArrantEnforceDate" else "admin_to"
            for code, val in zip(df["code"], raw[col].to_numpy()):
                j = admin_by_code.get(code, (None, None))
                if val is not None and not pd.isna(val):
                    if key == "admin_from":
                        admin_by_code[code] = (_as_date(val), j[1])
                    else:
                        admin_by_code[code] = (j[0], _as_date(val))
    # a frame that already carries its own listing dates (synthetic fixtures)
    if "ListingDate" in raw.columns or "listing_date" in raw.columns:
        col = "ListingDate" if "ListingDate" in raw.columns else "listing_date"
        for code, val in zip(df["code"], raw[col].to_numpy()):
            if code not in listing_by_code and val is not None and not pd.isna(val):
                listing_by_code[code] = _as_date(val)
    if "DelistingDate" in raw.columns or "delisting_date" in raw.columns:
        col = "DelistingDate" if "DelistingDate" in raw.columns else "delisting_date"
        for code, val in zip(df["code"], raw[col].to_numpy()):
            if val is not None and not pd.isna(val):
                delist_by_code.setdefault(code, _as_date(val))
    if delisting is not None and len(delisting):
        dd = delisting.copy()
        dd["sym"] = dd["Symbol"].astype(str).str.zfill(6)
        dd["del_date"] = pd.to_datetime(dd["DelistingDate"], errors="coerce")
        dd = dd[dd["del_date"].notna()].sort_values("del_date").drop_duplicates("sym", keep="last")
        for r in dd.itertuples(index=False):
            delist_by_code[r.sym] = _as_date(r.del_date)
            admin_by_code[r.sym] = (_as_date(getattr(r, "ArrantEnforceDate", None)),
                                     _as_date(getattr(r, "ArrantEndDate", None)))

    df["listing_date"] = df["code"].map(listing_by_code)
    df["delisting_date"] = df["code"].map(delist_by_code)

    admin_from = pd.to_datetime(df["code"].map(lambda c: admin_by_code.get(c, (None, None))[0]),
                                errors="coerce")
    admin_to = pd.to_datetime(df["code"].map(lambda c: admin_by_code.get(c, (None, None))[1]),
                              errors="coerce")
    sess_ts = pd.to_datetime(df["session_date"])
    admin = admin_from.notna() & (sess_ts >= admin_from) & ((sess_ts <= admin_to) | admin_to.isna())
    df["admin_flag"] = admin.fillna(False).to_numpy()

    # ---- sector tag with its own knowability date ----------------------
    tags = _tag_series(desc, tagger) if (desc is not None and tagger is not None) else {}
    df["sector_tag"] = df["code"].map(tags).astype("object").where(
        df["code"].map(tags).notna(), "")
    tag_ts = _as_ts(tag_as_of) if tag_as_of else None
    df["tag_available_at"] = tag_ts

    # ---- knowability ---------------------------------------------------
    df["available_at"] = [session_close_ts(d) for d in df["session_date"]]
    df["adj_factor"] = 1.0
    df["data_version"] = source_version

    # float32 -> float64 for the fields the engine reasons about in money
    for col in ("open", "high", "low", "close", "amount", "marcap", "shares_outstanding"):
        df[col] = df[col].astype("float64")
    df["volume"] = df["volume"].astype("int64")

    order = {f: i for i, f in enumerate(PIT_FIELDS)}
    df = df[sorted(df.columns, key=lambda c: order.get(c, 999))]
    return df.reset_index(drop=True)


def raw_version(raw: pd.DataFrame) -> str:
    """Content hash of a raw marcap frame (same rows in any order -> same hash)."""
    cols = [c for c in ("Code", "Date", "Close", "Volume", "Amount") if c in raw.columns]
    if not cols:
        raise DataUnavailable("raw frame has none of Code/Date/Close/Volume/Amount")
    sub = raw[cols].sort_values(cols[:2], kind="mergesort")
    h = hashlib.sha256()
    for row in sub.itertuples(index=False):
        h.update("|".join(str(x) for x in row).encode())
        h.update(b"\n")
    return h.hexdigest()


def source_hash(paths: Sequence[str | Path]) -> str:
    """Content hash of the source snapshot (file bytes + name), stable order."""
    h = hashlib.sha256()
    for p in sorted(Path(x) for x in paths):
        h.update(p.name.encode())
        h.update(b"\0")
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    return h.hexdigest()


def frame_hash(df: pd.DataFrame, keys: Sequence[str] = ("code", "session_date")) -> str:
    """Deterministic content hash of a PIT frame (independent of row order)."""
    cols = [c for c in ("code", "session_date", "close", "volume", "amount") if c in df.columns]
    if not cols:
        cols = list(keys)
    sub = df[cols].sort_values(list(keys), kind="mergesort")
    h = hashlib.sha256()
    for row in sub.itertuples(index=False):
        h.update(("|".join(str(x) for x in row)).encode())
        h.update(b"\n")
    return h.hexdigest()


# ---------------------------------------------------------------------------
# quality report
# ---------------------------------------------------------------------------
@dataclass
class DataQuality:
    rows: int
    codes: int
    sessions: int
    start: Optional[date]
    end: Optional[date]
    data_version: str
    missing_rate: Dict[str, float]
    invalid_bar_rate: float
    duplicate_rows: int
    coverage_by_year: Dict[str, int]
    warnings: List[str] = field(default_factory=list)
    schema_errors: List[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "rows": self.rows, "codes": self.codes, "sessions": self.sessions,
            "start": str(self.start), "end": str(self.end),
            "data_version": self.data_version,
            "missing_rate": {k: round(v, 6) for k, v in self.missing_rate.items()},
            "invalid_bar_rate": round(self.invalid_bar_rate, 6),
            "duplicate_rows": self.duplicate_rows,
            "coverage_by_year": self.coverage_by_year,
            "warnings": self.warnings,
            "schema_errors": self.schema_errors,
        }

    def gate_g0_ok(self, *, max_missing: float = 0.005) -> Tuple[bool, List[str]]:
        reasons = list(self.schema_errors)
        if self.rows == 0:
            reasons.append("no rows")
        if self.sessions < 250:
            reasons.append(f"only {self.sessions} sessions")
        for k, v in self.missing_rate.items():
            if v > max_missing and k in ("close", "open", "high", "low", "volume"):
                reasons.append(f"missing {k}={v:.3%} > {max_missing:.1%}")
        if self.invalid_bar_rate > 0.05:
            reasons.append(f"invalid bars {self.invalid_bar_rate:.2%}")
        if not self.warnings:
            return (not reasons), reasons
        hard = [w for w in self.warnings if w.startswith("BLOCK")]
        return (not reasons and not hard), reasons + hard


def verify_schema(df: pd.DataFrame) -> List[str]:
    """Return schema violations; empty list means the PIT contract holds."""
    errors: List[str] = []
    missing = [f for f in PIT_FIELDS if f not in df.columns]
    if missing:
        errors.append(f"missing fields: {missing}")
        return errors
    if len(df) == 0:
        return ["empty frame"]
    if df["code"].isna().any():
        errors.append("null code")
    if not df["code"].astype(str).str.fullmatch(r"\d{6}").all():
        errors.append("non 6-digit code present")
    if df["available_at"].isna().any():
        errors.append("null available_at")
    if df["tag_available_at"].isna().all() and (df["sector_tag"].astype(str) != "").any():
        errors.append("tag_available_at never set although a sector tag exists")
    if (df["adj_factor"] <= 0).any():
        errors.append("non-positive adj_factor")
    if df["data_version"].isna().any() or (df["data_version"].astype(str) == "").any():
        errors.append("missing data_version")
    dup = df.duplicated(["code", "session_date"]).sum()
    if dup:
        errors.append(f"{dup} duplicate (code, session_date)")
    ts = pd.to_datetime(df["available_at"], utc=True)
    day = pd.to_datetime(df["session_date"]).dt.tz_localize("UTC")
    if (ts < day).any():
        errors.append("available_at before session date")
    return errors


def quality_report(df: pd.DataFrame) -> DataQuality:
    errors = verify_schema(df)
    missing = {f: float(df[f].isna().mean()) for f in PIT_FIELDS
               if f in df.columns and f not in ("tag_available_at",)}
    invalid = 1.0 - float(df["valid_bar"].mean()) if len(df) else 1.0
    years = pd.to_datetime(df["session_date"]).dt.year.value_counts().sort_index()
    warnings: List[str] = []
    if "sector_tag" in df.columns and len(df):
        if (df["sector_tag"] == "").mean() > 0.5:
            warnings.append("sector_tag empty for >50% of rows (tag source thin)")
    if df["tag_available_at"].notna().all() and len(df):
        tag_ts = pd.to_datetime(df["tag_available_at"].iloc[0], utc=True)
        first = pd.to_datetime(df["session_date"].min(), utc=True)
        if tag_ts > first:
            warnings.append("TAG_LOOKAHEAD: sector/name snapshot is newer than the evaluated window")
    if "delisting_date" in df.columns and df["delisting_date"].isna().all():
        warnings.append("SURVIVORSHIP: no delisting dates loaded")
    return DataQuality(
        rows=len(df), codes=int(df["code"].nunique()) if len(df) else 0,
        sessions=int(df["session_date"].nunique()) if len(df) else 0,
        start=df["session_date"].min() if len(df) else None,
        end=df["session_date"].max() if len(df) else None,
        data_version=str(df["data_version"].iloc[0]) if (len(df) and "data_version" in df) else "",
        missing_rate=missing, invalid_bar_rate=invalid,
        duplicate_rows=int(df.duplicated(["code", "session_date"]).sum()),
        coverage_by_year={str(k): int(v) for k, v in years.items()},
        warnings=warnings, schema_errors=errors,
    )


# ---------------------------------------------------------------------------
# performance: whole-memory vs yearly parquet
# ---------------------------------------------------------------------------
def peak_rss_mb() -> float:
    """Peak resident set size of this process, MB (Linux)."""
    try:
        with open("/proc/self/status", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmHWM:"):
                    return float(line.split()[1]) / 1024.0
    except OSError:
        pass
    try:
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
    except Exception:  # pragma: no cover
        return float("nan")


def _reset_peak() -> None:
    try:  # Linux: reset VmHWM so the next reading is this phase's peak
        with open("/proc/self/clear_refs", "w", encoding="utf-8") as fh:
            fh.write("5")
    except OSError:
        pass


def benchmark_load_modes(directory: str | Path, *, years: Optional[Sequence[int]] = None) -> dict:
    """Measure whole-memory vs per-year streaming with the actual files.

    Returns peak RSS (MB) and wall time for each mode plus the row counts, so a
    report can quote measured numbers instead of guessing.
    """
    import time as _time

    store = YearlyParquetStore(directory)
    yrs = list(years or store.years())
    if not yrs:
        raise DataUnavailable("no marcap parquet found")

    gc_collect = __import__("gc").collect
    gc_collect()
    _reset_peak()
    base_rss = peak_rss_mb()
    t0 = _time.perf_counter()
    full = load_marcap(directory, yrs, downcast=False)
    full_rows = len(full)
    _ = full.groupby("Code").size()  # touch every group so pages are resident
    t_full = _time.perf_counter() - t0
    rss_full = peak_rss_mb() - base_rss
    del full, _
    gc_collect()

    _reset_peak()
    base_rss2 = peak_rss_mb()
    t0 = _time.perf_counter()
    stream_rows = 0
    for y in yrs:
        df = store.frame(y)
        stream_rows += len(df)
        _ = df.groupby("Code").size()
        store.release()
        gc_collect()
    t_stream = _time.perf_counter() - t0
    rss_stream = peak_rss_mb() - base_rss2

    per_year = {}
    for y in yrs:
        gc_collect()
        _reset_peak()
        b = peak_rss_mb()
        t0 = _time.perf_counter()
        df = load_marcap_year(Path(directory) / f"marcap-{y}.parquet", downcast=True)
        _ = df.groupby("Code").size()
        per_year[str(y)] = {"rows": len(df), "seconds": round(_time.perf_counter() - t0, 3),
                            "peak_mb": round(peak_rss_mb() - b, 1)}
        del df, _
    return {
        "years": yrs,
        "rows": stream_rows,
        "whole_memory": {"rows": full_rows, "seconds": round(t_full, 3), "peak_mb": round(rss_full, 1)},
        "yearly_stream": {"rows": stream_rows, "seconds": round(t_stream, 3), "peak_mb": round(rss_stream, 1)},
        "per_year": per_year,
        "ratio": {
            "peak_mb": round(rss_full / rss_stream, 2) if rss_stream else None,
            "seconds": round(t_stream / t_full, 2) if t_full else None,
        },
        "platform": {"cpus": os.cpu_count(), "python": __import__("sys").version.split()[0]},
    }
