#!/usr/bin/env python3
"""CLI: build a PIT frame (real marcap or synthetic) and run the 14 stages.

    # synthetic smoke run (no market data needed)
    python run.py --mode synthetic --out runs/synth

    # real KRX data (marcap parquet + KOSDAQ index + 2026-11-30 desc/delisting)
    python run.py --mode real --data-dir /path/to/marcap --out runs/real \
                  --start 2021-12-01 --end 2026-11-30 --strategy baseline_v1

Nothing here calls a broker, and no order API exists anywhere in this package.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from v2.config import Config, DEFAULT                        # noqa: E402
from v2.corporate_actions import build_factor                 # noqa: E402
from v2.data_loader import (YearlyParquetStore, build_pit, load_marcap,  # noqa: E402
                            quality_report, frame_hash)
from v2.features import build_features                        # noqa: E402
from v2.experiment import ExperimentRunner                    # noqa: E402
from v2.tags import is_common_stock, v1_tagger                # noqa: E402


def load_index(paths: List[Path]) -> Dict[date, float]:
    out: Dict[date, float] = {}
    for p in paths:
        if not p.exists():
            continue
        df = pd.read_csv(p, encoding="utf-8-sig")
        col = "Date" if "Date" in df.columns else df.columns[0]
        val = "Close" if "Close" in df.columns else df.columns[1]
        for d, v in zip(pd.to_datetime(df[col]), pd.to_numeric(df[val], errors="coerce")):
            if pd.notna(v):
                out[d.date()] = float(v)
    return dict(sorted(out.items()))


def build_real_frame(data_dir: Path, cfg: Config, *, mcap_band=(1e11, 2.5e12),
                     start: Optional[str] = None, end: Optional[str] = None,
                     verbose: bool = True) -> tuple[pd.DataFrame, Dict[date, float], dict]:
    years = sorted(int(p.stem.split("-")[1]) for p in data_dir.glob("marcap-*.parquet"))
    if not years:
        raise SystemExit(f"no marcap-*.parquet in {data_dir}")
    t0 = time.perf_counter()
    raw = load_marcap(data_dir, years, downcast=True)
    if verbose:
        print(f"[data] loaded {len(raw):,} rows in {time.perf_counter()-t0:.1f}s", flush=True)

    raw = raw[raw["MarketId"].isin(["STK", "KSQ"])]
    raw = raw[raw["Code"].astype(str).str.fullmatch(r"\d{6}")]
    raw = raw[[is_common_stock(c, n) for c, n in zip(raw["Code"], raw["Name"])]]
    # candidate pre-filter by code, before any copy: a code whose market cap never
    # reaches 600억~3조 in the whole window can never enter the universe. Keeping
    # whole codes (not rows) preserves corporate-action detection.
    lo, hi = mcap_band
    mc = raw.groupby("Code")["Marcap"].max()
    keep = set(mc[(mc >= lo) & (mc <= hi)].index)
    raw = raw[raw["Code"].isin(keep)]
    if verbose:
        print(f"[filter] {len(raw):,} rows, {raw['Code'].nunique():,} candidate codes", flush=True)

    desc_path = data_dir / "desc-2026-11-30.csv"
    delist_path = data_dir / "delisting-2026-11-30.csv"
    desc = pd.read_csv(desc_path, dtype={"Code": str}) if desc_path.exists() else None
    delist = pd.read_csv(delist_path, dtype={"Symbol": str}) if delist_path.exists() else None

    # A code with no sector tag can never enter the universe (U_ALLOW_ETC=False),
    # so it is dropped before the PIT build. Same rule as v1's eligible_codes,
    # applied earlier — it changes no membership decision, only peak memory.
    tagged = set()
    if desc is not None:
        for r in desc.drop_duplicates("Code").itertuples(index=False):
            if v1_tagger(str(getattr(r, "Industry", "") or ""), str(getattr(r, "Products", "") or "")):
                tagged.add(str(r.Code).zfill(6))
        raw = raw[raw["Code"].isin(tagged)]
        if verbose:
            print(f"[tag] {raw['Code'].nunique():,} tagged codes, {len(raw):,} rows", flush=True)

    raw["ref_close"] = raw["Close"] - raw["Changes"]
    pit = build_pit(raw, desc=desc, delisting=delist, tagger=v1_tagger,
                    tag_as_of=date(2026, 11, 30), start=None, end=None)
    meta_version = str(pit["data_version"].iloc[0])
    from v2.data_loader import verify_schema
    schema_errors = verify_schema(pit)
    if verbose:
        print(f"[schema] 21-field PIT check: {'OK' if not schema_errors else schema_errors}", flush=True)
    if verbose:
        print(f"[pit] {len(pit):,} rows, {pit['code'].nunique():,} codes", flush=True)

    pit = pit.sort_values(["code", "session_date"], kind="mergesort").reset_index(drop=True)
    pit = build_factor(pit)
    # keep only what the engine reads, in 4-byte dtypes: the six-year frame has to
    # live inside a 2 GB container together with its feature columns
    keep = ["code", "session_date", "open", "high", "low", "close", "volume", "amount",
            "market", "shares_outstanding", "marcap", "sector_tag", "listing_date",
            "delisting_date", "admin_flag", "valid_bar", "adj_factor", "adj_close",
            "adj_high", "adj_low", "action_kind", "action_share_ratio", "basis_break",
            "tag_available_at"]
    pit = pit[[c for c in keep if c in pit.columns]]
    for c in ("open", "high", "low", "close", "amount", "marcap", "shares_outstanding",
              "adj_factor", "adj_close", "adj_high", "adj_low", "action_share_ratio"):
        pit[c] = pit[c].astype("float32")
    pit["volume"] = pit["volume"].astype("int32")
    for c in ("market", "sector_tag", "action_kind"):
        pit[c] = pit[c].astype("category")
    featured = build_features(pit)
    featured["atr_pct"] = (featured["atr14"] / featured["adj_close"]).astype("float32")
    from v2.features import FEATURES as _F
    for c in _F:
        if c in featured.columns and featured[c].dtype == "float64":
            featured[c] = featured[c].astype("float32")
    if start:
        featured = featured[featured["session_date"] >= date.fromisoformat(start)].reset_index(drop=True)
    if verbose:
        print(f"[features] {len(featured):,} rows in {time.perf_counter()-t0:.1f}s", flush=True)

    index = load_index(sorted(data_dir.glob("kq-*.csv")))
    meta = {"rows": int(len(featured)), "codes": int(featured["code"].nunique()),
            "data_hash": frame_hash(featured), "data_version": str(meta_version),
            "desc": str(desc_path.name), "delisting": str(delist_path.name),
            "schema_errors": schema_errors}
    return featured, index, meta


def build_synthetic_frame(cfg: Config, *, seed: int = 7, codes: int = 45, sessions: int = 420):
    from v2.synthetic import make_market
    m = make_market(n_codes=codes, n_sessions=sessions, seed=seed, with_intraday=3, with_books=3)
    meta = {"rows": int(len(m.frame)), "codes": int(m.frame["code"].nunique()),
            "data_hash": frame_hash(m.frame), "provenance": "SYNTHETIC", **m.meta}
    return m, meta


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mode", choices=["synthetic", "real"], default="synthetic")
    ap.add_argument("--data-dir", type=Path, default=Path("data"))
    ap.add_argument("--out", type=Path, default=Path("runs"))
    ap.add_argument("--start", default=None)
    ap.add_argument("--end", default=None)
    ap.add_argument("--strategy", default="baseline_v1")
    ap.add_argument("--fill-mode", default="next_open")
    ap.add_argument("--stages", default="all")
    ap.add_argument("--full-grid", action="store_true")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--size-mode", choices=["risk", "fixed_pct"], default="risk")
    ap.add_argument("--nav-csv", type=Path, help="replay and export normalized daily NAV for the requested window")
    ap.add_argument("--tag-lookahead", action="store_true", default=True)
    args = ap.parse_args(argv)

    if args.nav_csv and args.mode == "real" and not (args.start or args.end):
        args.start, args.end = "2023-12-05", "2026-05-29"
    cfg = Config.overlay(DEFAULT, B_SEED=args.seed, B_FILL_MODE=args.fill_mode,
                         R_SIZE_MODE=args.size_mode)
    if args.start:
        cfg = Config.overlay(cfg, B_START=args.start)
    if args.end:
        cfg = Config.overlay(cfg, B_END=args.end)

    if args.mode == "real":
        frame, index, meta = build_real_frame(args.data_dir, cfg, start=args.start, end=args.end)
        provenance = "MEASURED"
        intraday, books = {}, {}
    else:
        market, meta = build_synthetic_frame(cfg, seed=args.seed)
        frame, index = market.frame, market.index
        intraday, books = market.intraday, market.books
        provenance = "SYNTHETIC"

    runner = ExperimentRunner(cfg, frame, index_close=index, out_dir=args.out,
                              data_hash=meta["data_hash"], provenance=provenance,
                              strategy=args.strategy, allow_tag_lookahead=args.tag_lookahead,
                              intraday=intraday, books=books,
                              v3_exclusion=(args.mode == "real"))
    if args.nav_csv:
        result = runner.backtest(start=args.start, end=args.end)
        target = args.nav_csv
        from v2.report import write_daily_nav
        write_daily_nav(target, result.daily_nav, index,
                        start=date.fromisoformat(cfg["B_START"]),
                        end=date.fromisoformat(cfg["B_END"]))
        print(f"[nav] {len(result.daily_nav)} observed sessions ({provenance}) -> {target}")
        return 0
    stages = args.stages.split(",") if args.stages != "all" else None
    t0 = time.perf_counter()
    for out in run_pipeline(runner, stages, full_grid=args.full_grid):
        print(f"[{out.stage}] {out.status} — {out.detail} ({out.run_id})", flush=True)
    print(f"[done] {time.perf_counter()-t0:.1f}s -> {args.out}")
    index_path = args.out / "index.json"
    rp_payload = {k: {"status": v.status, "detail": v.detail, "run_id": v.run_id,
                      "paths": v.paths} for k, v in runner.outputs.items()}
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text(json.dumps({"meta": meta, "stages": rp_payload}, indent=2,
                                     ensure_ascii=False, default=str), encoding="utf-8")
    return 0


def run_pipeline(runner: ExperimentRunner, stages: Optional[List[str]] = None,
                 *,
                 full_grid: bool = False) -> List:
    """Run the 14 stages in order; ``stages`` may name a subset."""
    order = ["S01_data_integrity", "S02_pit_universe", "S03_corporate_actions",
             "S04_features", "S05_regime", "S06_signals", "S07_baseline_replication",
             "S08_fill_modes", "S09_cost_sensitivity", "S10_risk_killswitch",
             "S11_liquidity_sizing", "S12_sensitivity_grid", "S13_walk_forward",
             "S14_gates_and_report"]
    wanted = order if not stages else [s for s in order if any(s.startswith(x) for x in stages)]
    out = []
    years = sorted({d.year for d in runner.frame["session_date"]})
    windows = []
    if len(years) >= 3:
        windows = [(f"{years[-3]}-12-01", f"{years[-2]}-11-30", f"{years[-2]}-12-01", f"{years[-1]}-11-30")]
    for name in wanted:
        if name.startswith("S01"):
            out.append(runner.stage_data_integrity())
        elif name.startswith("S02"):
            out.append(runner.stage_pit_universe())
        elif name.startswith("S03"):
            out.append(runner.stage_corporate_actions())
        elif name.startswith("S04"):
            out.append(runner.stage_features())
        elif name.startswith("S05"):
            out.append(runner.stage_regime())
        elif name.startswith("S06"):
            out.append(runner.stage_signals())
        elif name.startswith("S07"):
            out.append(runner.stage_baseline())
        elif name.startswith("S08"):
            out.append(runner.stage_fill_modes())
        elif name.startswith("S09"):
            out.append(runner.stage_costs())
        elif name.startswith("S10"):
            out.append(runner.stage_risk())
        elif name.startswith("S11"):
            out.append(runner.stage_liquidity())
        elif name.startswith("S12"):
            out.append(runner.stage_sensitivity(full=full_grid))
        elif name.startswith("S13"):
            if windows:
                out.append(runner.stage_walk_forward(windows))
            else:
                out.append(runner.stage_blocked(
                    "S13_walk_forward",
                    "fewer than three calendar years in the frame; walk-forward needs 3y train + 1y test"))
        elif name.startswith("S14"):
            out.append(runner.stage_gates())
    return out


if __name__ == "__main__":
    raise SystemExit(main())
