"""Offline demo CLI — proves the skeleton runs end to end with no network.

    python -m alpha_finder.cli demo --out /tmp/af-demo
    python -m alpha_finder.cli invariance --out /tmp/af-demo

``demo`` builds the synthetic fixture, ranks at 2026-11-30 18:00 KST, writes
the ranking CSV and a weekly report, then prints the snapshot hash.
``invariance`` adds future data to a copy of the same history and shows whether
the past ranking hash moved (it must not).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Dict, List

from .backtest import PipelineConfig, export_snapshot_csv, export_spec, run_pipeline, verify_invariance
from .catalysts import catalyst_tags
from .fixtures import T0, add_future_data, build_full_fixture
from .report import (
    NEW_CANDIDATE_GATE,
    PROVISIONAL_MODE,
    REPORT_RULE_VERSION,
    write_report,
)
from .scoring import AF_V2_BLOCK_WEIGHTS, RULE_VERSION, active_block_weights


def draft_weekly_payload(result, gate: float = NEW_CANDIDATE_GATE) -> Dict:
    """Turn a pipeline result into the weekly report payload (demo text).

    v2 주간 리포트 — ``mode: PROVISIONAL`` (관찰 목록), ``allocatable: false``,
    ``g0_passed: false``, 데이터 기준일 3종, 후보별 촉매 태그·함정 경고·결측 표시.
    """
    rows = [r for r in result.snapshot.rows if r.score_total >= gate][:10]
    candidates: List[Dict] = []
    for row in rows:
        catalysts = result.catalysts.get(row.ticker, ())
        tags = catalyst_tags(catalysts)
        hypothesis = catalysts[0].hypothesis if catalysts else "정량 점수 상위 — 가설 미작성"
        valuation = result.valuations.get(row.ticker)
        multiples = []
        if valuation and valuation.per:
            multiples.append(f"PER {valuation.per:.1f}")
        if valuation and valuation.pbr:
            multiples.append(f"PBR {valuation.pbr:.2f}")
        flow = result.flows.get(row.ticker)
        candidates.append({
            "ticker": row.ticker,
            "name": row.name,
            "hypothesis": hypothesis,
            "earnings_or_orders": "공시 기반 근거는 일간 리포트에서 확인",
            "valuation_vs_price": ", ".join(multiples) or "밸류에이션 결측",
            "risks": ", ".join(row.flags) or "플래그 없음",
            "score_total": row.score_total,
            "rank_change": "신규",
            "evidence": list(row.evidence),
            "catalysts": tags,
            "trap_warnings": [],
            "missing_or_flags": list(row.flags),
        })
    focus = candidates[:5]
    as_of = result.as_of.isoformat()
    return {
        "week": "2026-W49",
        "as_of": as_of,
        "as_of_price": as_of,
        "as_of_disclosure": as_of,
        "as_of_financial": as_of,
        "mode": PROVISIONAL_MODE,
        "allocatable": False,
        "g0_passed": False,
        "snapshot_sha256": result.snapshot.sha256(),
        "rule_version": REPORT_RULE_VERSION,
        "gate": gate,
        "universe": {
            "members": len(result.universe.members),
            "excluded": len(result.universe.excluded),
            "label": result.universe.config.label,
            "config_fingerprint": result.universe.config_fingerprint,
            "funnel": result.universe.funnel(),
        },
        "new_candidates": candidates,
        "focus": focus,
        "rank_changes": [],
        "data_gaps": list(result.universe.notes),
    }


def cmd_demo(out: Path) -> int:
    store = build_full_fixture()
    result = run_pipeline(store, T0, PipelineConfig())
    out.mkdir(parents=True, exist_ok=True)
    csv_path = export_snapshot_csv(result.snapshot, out / "ranking.csv")
    payload = draft_weekly_payload(result)
    weekly = write_report(payload, "weekly", out / "reports")
    (out / "snapshot.json").write_text(
        json.dumps(result.snapshot.payload(), ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    (out / "pipeline.json").write_text(
        json.dumps({
            "as_of": T0.isoformat(),
            "snapshot_sha256": result.snapshot.sha256(),
            "universe": result.universe.funnel(),
            "rule_version": RULE_VERSION,
            "block_weights_registered": dict(AF_V2_BLOCK_WEIGHTS),
            "block_weights_applied": dict(result.snapshot.block_weights),
            "snapshot_flags": list(result.snapshot.flags),
            "incomplete": [r.payload() for r in result.snapshot.incomplete],
            "export_spec": export_spec(),
            "warnings": list(result.warnings),
        }, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    print(f"universe: {len(result.universe.members)}종목 / 제외 {len(result.universe.excluded)}건")
    print(f"top: {[r.ticker for r in result.snapshot.top(5)]}")
    print(f"snapshot sha256: {result.snapshot.sha256()}")
    print(f"ranking csv: {csv_path}")
    print(f"weekly report: {weekly.path}")
    return 0


def cmd_invariance(out: Path) -> int:
    before = build_full_fixture("before")
    after = build_full_fixture("after")
    added = add_future_data(after, T0)
    ok, diagnosis, first, second = verify_invariance(before, after, T0, PipelineConfig())
    print(f"future records added: {added}")
    print(f"hash before: {first.sha256()}")
    print(f"hash after : {second.sha256()}")
    print(f"invariant: {ok}")
    print(diagnosis)
    (out).mkdir(parents=True, exist_ok=True)
    (out / "invariance.json").write_text(json.dumps({
        "added": added, "ok": ok, "before": first.sha256(), "after": second.sha256(),
        "diagnosis": diagnosis,
    }, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return 0 if ok else 1


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="alpha_finder")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("demo", "invariance"):
        p = sub.add_parser(name)
        p.add_argument("--out", default=f"/tmp/af-{name}", type=Path)
    args = parser.parse_args(argv)
    if args.command == "demo":
        return cmd_demo(args.out)
    if args.command == "invariance":
        return cmd_invariance(args.out)
    return 2


if __name__ == "__main__":
    sys.exit(main())
