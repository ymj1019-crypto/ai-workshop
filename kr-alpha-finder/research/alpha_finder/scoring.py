"""Module 9 — 종목 평가·순위 산출: three score columns, one deterministic order.

``score_quant`` and ``score_ai`` are computed and stored separately; only
``score_total`` blends them, and the blend weight is a named constant so the
ablation run (정량만 vs AI 포함) can reproduce either column exactly. A ranking
snapshot is immutable: its SHA-256 covers inputs, universe config and rule
version, and a re-run at the same ``t`` must produce the same hash.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .catalysts import Catalyst, aggregate_strength
from .flows import FlowSummary
from .schema import AiAssessment, canonical_json, sha256_hex
from .statements import StatementView
from .valuation import Valuation

RULE_VERSION = "af-rank-v1"

# Hypothesis weights — to be tested by sensitivity, not tuned on the test window.
QUANT_WEIGHTS: Mapping[str, float] = {
    "valuation": 0.40,
    "quality": 0.25,
    "catalyst": 0.20,
    "flow": 0.15,
}

AI_BLEND = 0.40          # score_total = (1-w)*quant + w*ai
NEUTRAL = 50.0

MODES = ("quant_only", "total", "ai_only")


@dataclass(frozen=True)
class QuantScore:
    ticker: str
    valuation: float
    quality: float
    catalyst: float
    flow: float
    score_quant: float
    missing: Tuple[str, ...] = ()

    def payload(self) -> dict:
        return {
            "ticker": self.ticker,
            "valuation": self.valuation,
            "quality": self.quality,
            "catalyst": self.catalyst,
            "flow": self.flow,
            "score_quant": self.score_quant,
            "missing": list(self.missing),
        }


@dataclass(frozen=True)
class RankingRow:
    rank: int
    ticker: str
    name: str
    score_quant: float
    score_ai: Optional[float]
    score_total: float
    flags: Tuple[str, ...] = ()
    evidence: Tuple[str, ...] = ()

    def payload(self) -> dict:
        return {
            "rank": self.rank,
            "ticker": self.ticker,
            "name": self.name,
            "score_quant": round(self.score_quant, 6),
            "score_ai": None if self.score_ai is None else round(self.score_ai, 6),
            "score_total": round(self.score_total, 6),
            "flags": list(self.flags),
            "evidence": list(self.evidence),
        }


@dataclass(frozen=True)
class RankingSnapshot:
    as_of: datetime
    mode: str
    rule_version: str
    universe_label: str
    universe_fingerprint: str
    rows: Tuple[RankingRow, ...]

    def payload(self) -> dict:
        return {
            "schema": "kr-alpha-finder/ranking-v1",
            "as_of": self.as_of,
            "mode": self.mode,
            "rule_version": self.rule_version,
            "universe_label": self.universe_label,
            "universe_fingerprint": self.universe_fingerprint,
            "rows": [r.payload() for r in self.rows],
        }

    def sha256(self) -> str:
        return sha256_hex(self.payload())

    def top(self, n: int) -> Tuple[RankingRow, ...]:
        return self.rows[:n]

    def row(self, ticker: str) -> Optional[RankingRow]:
        for r in self.rows:
            if r.ticker == ticker:
                return r
        return None

    def tickers(self) -> Tuple[str, ...]:
        return tuple(r.ticker for r in self.rows)


# ---------------------------------------------------------------------------
# percentile helpers
# ---------------------------------------------------------------------------

def percentile_scores(values: Mapping[str, Optional[float]], *, higher_is_better: bool = True) -> Dict[str, Optional[float]]:
    """0..100 percentile per ticker; ``None`` when the input is missing."""
    present = [(k, v) for k, v in values.items() if v is not None and math.isfinite(v)]
    out: Dict[str, Optional[float]] = {k: None for k in values}
    n = len(present)
    if n == 0:
        return out
    if n == 1:
        out[present[0][0]] = NEUTRAL
        return out
    present.sort(key=lambda kv: kv[1])
    # average rank for ties keeps the score independent of iteration order
    i = 0
    while i < n:
        j = i
        while j + 1 < n and present[j + 1][1] == present[i][1]:
            j += 1
        avg_rank = (i + j) / 2.0
        score = avg_rank / (n - 1) * 100.0
        for k in range(i, j + 1):
            out[present[k][0]] = score if higher_is_better else 100.0 - score
        i = j + 1
    return out


def _mean_present(values: Iterable[Optional[float]]) -> Optional[float]:
    clean = [v for v in values if v is not None]
    if not clean:
        return None
    return sum(clean) / len(clean)


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


# ---------------------------------------------------------------------------
# quant score
# ---------------------------------------------------------------------------

def score_quant(
    tickers: Sequence[str],
    valuations: Mapping[str, Optional[Valuation]],
    views: Mapping[str, Optional[StatementView]],
    catalysts: Mapping[str, Sequence[Catalyst]],
    flows: Mapping[str, Optional[FlowSummary]],
    growths: Optional[Mapping[str, Optional[float]]] = None,
    weights: Mapping[str, float] = QUANT_WEIGHTS,
) -> Dict[str, QuantScore]:
    growths = growths or {}

    ey = {t: (valuations.get(t).earnings_yield if valuations.get(t) else None) for t in tickers}
    by = {t: (valuations.get(t).book_yield if valuations.get(t) else None) for t in tickers}
    ey_p = percentile_scores(ey, higher_is_better=True)
    by_p = percentile_scores(by, higher_is_better=True)

    roe = {t: (views[t].roe if views.get(t) else None) for t in tickers}
    opm = {t: (views[t].operating_margin if views.get(t) else None) for t in tickers}
    debt = {t: (views[t].debt_ratio if views.get(t) else None) for t in tickers}
    growth = {t: growths.get(t) for t in tickers}
    roe_p = percentile_scores(roe)
    opm_p = percentile_scores(opm)
    debt_p = percentile_scores(debt, higher_is_better=False)
    growth_p = percentile_scores(growth)

    out: Dict[str, QuantScore] = {}
    for t in tickers:
        missing: List[str] = []
        val = _mean_present([ey_p[t], by_p[t]])
        if val is None:
            val = NEUTRAL
            missing.append("VALUATION_MISSING")
        qual = _mean_present([roe_p[t], opm_p[t], debt_p[t], growth_p[t]])
        if qual is None:
            qual = NEUTRAL
            missing.append("QUALITY_MISSING")

        agg = aggregate_strength(catalysts.get(t, ()))
        cat = _clamp(NEUTRAL + 50.0 * agg)
        if not catalysts.get(t):
            missing.append("NO_CATALYST")

        flow_summary = flows.get(t)
        if flow_summary and flow_summary.net_buy_ratio is not None:
            flow = _clamp(NEUTRAL + 50.0 * max(-1.0, min(1.0, flow_summary.net_buy_ratio * 5.0)))
        else:
            flow = NEUTRAL
            missing.append("FLOW_MISSING")

        total = (
            weights["valuation"] * val
            + weights["quality"] * qual
            + weights["catalyst"] * cat
            + weights["flow"] * flow
        )
        out[t] = QuantScore(
            ticker=t, valuation=round(val, 6), quality=round(qual, 6),
            catalyst=round(cat, 6), flow=round(flow, 6),
            score_quant=round(total, 6), missing=tuple(missing),
        )
    return out


# ---------------------------------------------------------------------------
# ranking snapshot
# ---------------------------------------------------------------------------

def rank(
    names: Mapping[str, str],
    quant: Mapping[str, QuantScore],
    ai: Optional[Mapping[str, AiAssessment]] = None,
    *,
    as_of: datetime,
    mode: str = "total",
    universe_label: str = "hypothesis-v0",
    universe_fingerprint: str = "",
    ai_blend: float = AI_BLEND,
) -> RankingSnapshot:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    ai = ai or {}
    rows: List[Tuple[float, float, str, RankingRow]] = []
    for ticker, score in quant.items():
        assessment = ai.get(ticker)
        score_ai = assessment.score_ai if assessment else None
        flags: List[str] = list(score.missing)
        if assessment is None:
            flags.append("AI_MISSING")
        if mode == "quant_only":
            total = score.score_quant
            score_ai_out = None
        elif mode == "ai_only":
            total = score_ai if score_ai is not None else NEUTRAL
            score_ai_out = score_ai
        else:
            base = score_ai if score_ai is not None else NEUTRAL
            total = (1.0 - ai_blend) * score.score_quant + ai_blend * base
            score_ai_out = score_ai
        evidence = assessment.evidence_doc_ids if assessment else ()
        row = RankingRow(
            rank=0, ticker=ticker, name=names.get(ticker, ticker),
            score_quant=score.score_quant, score_ai=score_ai_out,
            score_total=round(total, 6), flags=tuple(flags), evidence=tuple(evidence),
        )
        # deterministic tie-break: total desc, quant desc, ticker asc
        rows.append((-row.score_total, -row.score_quant, ticker, row))
    rows.sort(key=lambda item: (item[0], item[1], item[2]))
    ranked = tuple(
        RankingRow(rank=i + 1, ticker=r.ticker, name=r.name, score_quant=r.score_quant,
                   score_ai=r.score_ai, score_total=r.score_total,
                   flags=r.flags, evidence=r.evidence)
        for i, (_, _, _, r) in enumerate(rows)
    )
    return RankingSnapshot(
        as_of=as_of, mode=mode, rule_version=RULE_VERSION,
        universe_label=universe_label, universe_fingerprint=universe_fingerprint,
        rows=ranked,
    )


def ablation_table(snapshots: Mapping[str, RankingSnapshot], top_k: int = 10) -> List[dict]:
    """Compare ranking modes side by side (정량 vs AI 포함 vs AI만)."""
    tickers = sorted({t for s in snapshots.values() for t in s.tickers()})
    out = []
    for ticker in tickers:
        row = {"ticker": ticker}
        for mode, snap in snapshots.items():
            r = snap.row(ticker)
            row[f"{mode}_rank"] = r.rank if r else None
            row[f"{mode}_score"] = r.score_total if r else None
        out.append(row)
    return out


# ---------------------------------------------------------------------------
# immutable snapshot ledger
# ---------------------------------------------------------------------------

class SnapshotLedger:
    """Append-only JSONL of ranking snapshots with their hashes.

    A ledger entry is never edited. Re-running a date writes a new line; the
    verification compares the recomputed hash to the earliest recorded line for
    that date, which is what makes "과거 순위가 나중에 바뀌었다" detectable.
    """

    def __init__(self, path) -> None:
        from pathlib import Path

        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, snapshot: RankingSnapshot) -> str:
        import json

        digest = snapshot.sha256()
        entry = {
            "as_of": snapshot.as_of.isoformat(),
            "mode": snapshot.mode,
            "rule_version": snapshot.rule_version,
            "universe_fingerprint": snapshot.universe_fingerprint,
            "sha256": digest,
            "rows": [r.payload() for r in snapshot.rows],
        }
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(canonical_json(entry) + "\n")
        return digest

    def entries(self) -> List[dict]:
        import json

        if not self.path.exists():
            return []
        with self.path.open(encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def first_hash(self, as_of_iso: str, mode: str) -> Optional[str]:
        for entry in self.entries():
            if entry["as_of"] == as_of_iso and entry["mode"] == mode:
                return entry["sha256"]
        return None
