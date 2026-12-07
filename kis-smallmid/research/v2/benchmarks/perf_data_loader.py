#!/usr/bin/env python3
"""Measure whole-memory vs per-year loading with the real parquet files.

    python benchmarks/perf_data_loader.py --data-dir /path/to/marcap --years 2024 2025 2026

Writes ``bench.json`` next to the script (or --out). Numbers are measured in this
process; peak RSS comes from /proc/self/status VmHWM, reset between phases.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from v2.data_loader import benchmark_load_modes, peak_rss_mb  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", type=Path, required=True)
    ap.add_argument("--years", nargs="*", type=int, default=None)
    ap.add_argument("--out", type=Path, default=Path(__file__).with_name("bench.json"))
    args = ap.parse_args()
    print(f"platform rss at start: {peak_rss_mb():.0f} MB", flush=True)
    result = benchmark_load_modes(args.data_dir, years=args.years)
    result["start_rss_mb"] = round(peak_rss_mb(), 1)
    args.out.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
