"""Report writers: JSON (machine), CSV (spreadsheet), MD (human).

A run always writes all three, plus the signal ledger CSV, so a claim in the
markdown can be traced to a row without re-running anything.
"""

from __future__ import annotations

import csv
import json
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path
from typing import Iterable, List, Mapping, Optional, Sequence


def _jsonable(x):
    if isinstance(x, (date, datetime)):
        return x.isoformat()
    if isinstance(x, (set, tuple)):
        return list(x)
    if hasattr(x, "item"):
        try:
            return x.item()
        except Exception:  # pragma: no cover
            return str(x)
    return x


def write_json(path: str | Path, payload: Mapping) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=_jsonable),
                 encoding="utf-8")
    return p


def write_csv(path: str | Path, rows: Sequence[Mapping]) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        p.write_text("", encoding="utf-8")
        return p
    keys: List[str] = []
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    with p.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=keys)
        w.writeheader()
        for r in rows:
            w.writerow({k: _jsonable(v) for k, v in r.items()})
    return p


def _fmt(v, digits: int = 4) -> str:
    if v is None:
        return "–"
    if isinstance(v, bool):
        return "✓" if v else "✗"
    if isinstance(v, float):
        return f"{v:.{digits}f}"
    return str(v)


def metrics_table(metrics: Mapping[str, object], *, digits: int = 4) -> str:
    lines = ["| metric | value |", "|---|---:|"]
    for k, v in metrics.items():
        lines.append(f"| {k} | {_fmt(v, digits)} |")
    return "\n".join(lines)


def summary_markdown(*, title: str, manifest: Mapping, metrics: Mapping,
                     gates: Sequence[Mapping] = (), extras: Optional[Mapping] = None,
                     notes: Sequence[str] = ()) -> str:
    out = [f"# {title}", ""]
    out.append("## manifest")
    out.append("")
    out.append("| key | value |")
    out.append("|---|---|")
    for k in ("run_id", "stage", "strategy", "fill_mode", "config_hash", "data_hash",
              "commit", "seed", "engine", "provenance", "start", "end", "rows", "codes"):
        if k in manifest:
            out.append(f"| {k} | {_fmt(manifest[k])} |")
    out.append("")
    out.append("## metrics")
    out.append("")
    out.append(metrics_table(metrics))
    if gates:
        out.append("")
        out.append("## gates")
        out.append("")
        out.append("| gate | status | detail |")
        out.append("|---|---|---|")
        for g in gates:
            out.append(f"| {g.get('name')} | {g.get('status')} | {g.get('detail')} |")
    if extras:
        out.append("")
        out.append("## extras")
        out.append("")
        out.append(metrics_table({k: v for k, v in extras.items()
                                  if not isinstance(v, (dict, list))}))
    if notes:
        out.append("")
        out.append("## notes")
        out.append("")
        for n in notes:
            out.append(f"- {n}")
    return "\n".join(out) + "\n"


def reject_markdown(rejects: Mapping[str, int]) -> str:
    if not rejects:
        return "| reject | count |\n|---|---:|\n"
    lines = ["| reject | count |", "|---|---:|"]
    for k, v in sorted(rejects.items(), key=lambda kv: (-kv[1], kv[0])):
        lines.append(f"| {k} | {v} |")
    return "\n".join(lines)


def trade_markdown(trades: Sequence[Mapping], limit: int = 40) -> str:
    if not trades:
        return "| no trades |\n|---|\n"
    lines = ["| session | code | side | qty | price | reason | pattern | realized |",
             "|---|---|---|---:|---:|---|---|---:|"]
    for t in trades[-limit:]:
        lines.append(f"| {t['session']} | {t['code']} | {t['side']} | {t['qty']} | "
                     f"{t['price']:.2f} | {t['reason']} | {t.get('pattern','')} | "
                     f"{_fmt(t.get('realized'))} |")
    return "\n".join(lines)


NAV_FIELDS = ("date", "nav_index", "cash_pct", "exposure_pct", "realized_pnl",
              "unrealized_pnl", "n_positions", "notes")


def write_daily_nav(path, rows, expected_sessions=(), *, start, end):
    """Never carry forward missing marks or publish raw cash/PnL."""
    by_day = {r["date"]: r for r in rows}
    if len(by_day) != len(rows):
        raise ValueError("duplicate daily NAV dates")
    days = sorted(d for d in set(by_day) | set(expected_sessions) if start <= d <= end)
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=NAV_FIELDS)
        writer.writeheader()
        for day in days:
            row = by_day.get(day, {"date": day, "notes": "missing_market_data"})
            writer.writerow({key: row.get(key) for key in NAV_FIELDS})
    return p
