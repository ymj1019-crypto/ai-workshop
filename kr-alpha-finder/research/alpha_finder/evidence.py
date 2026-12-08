"""Module 10 — AI 분석 근거 관리: an AI score is only admissible with evidence.

Two rules, both enforced in code:

1. Every AI assessment names the disclosure/industry records it read, and each
   of those records must have been knowable at the assessment's ``as_of``. An
   assessment that cites a filing published later is rejected.
2. An assessment carries the model/prompt version that produced it. When the
   prompt changes, old and new assessments are different columns, not a silent
   overwrite.

The ratio of AI scores that a human later rejected is recorded, because the
whole point of keeping ``score_ai`` apart is to be able to say whether it added
anything.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .pit import PITViolation, PitStore
from .schema import AiAssessment, DisclosureRecord, IndustryRecord


class EvidenceError(ValueError):
    pass


@dataclass(frozen=True)
class EvidenceRef:
    kind: str                 # "disclosure" | "industry" | "flow" | "valuation"
    ref_id: str
    as_of: datetime


def collect_refs(store: PitStore, t: datetime, doc_ids: Sequence[str]) -> Tuple[EvidenceRef, ...]:
    """Resolve disclosure ids to the exact record version knowable at ``t``."""
    disclosures = [r for r in store.as_of(t, "disclosure") if isinstance(r, DisclosureRecord)]
    by_id = {d.doc_id: d for d in disclosures}
    refs: List[EvidenceRef] = []
    for doc_id in doc_ids:
        rec = by_id.get(doc_id)
        if rec is None:
            raise EvidenceError(f"evidence {doc_id!r} unknown at {t.isoformat()}")
        refs.append(EvidenceRef("disclosure", doc_id, rec.as_of))
    return tuple(refs)


def build_assessment(
    store: PitStore,
    t: datetime,
    ticker: str,
    score_ai: float,
    doc_ids: Sequence[str],
    rationale: str,
    *,
    model_version: str,
    human_reviewed: bool = False,
    data_date=None,
) -> AiAssessment:
    """Construct a validated AI assessment record (does not append it)."""
    refs = collect_refs(store, t, doc_ids)
    if any(ref.as_of > t for ref in refs):
        raise PITViolation("assessment cites evidence from the future")
    record = AiAssessment(
        ticker=ticker,
        data_date=data_date or t.date(),
        published_at=t.date(),
        as_of=t,
        source=f"AI:{model_version}",
        first_collected_at=t,
        revisions=(),
        model_version=model_version,
        score_ai=score_ai,
        evidence_doc_ids=tuple(doc_ids),
        rationale=rationale,
        human_reviewed=human_reviewed,
    )
    problems = record.violations()
    if problems:
        raise EvidenceError("; ".join(str(p) for p in problems))
    return record


def latest_assessments(store: PitStore, t: datetime) -> Dict[str, AiAssessment]:
    rows = [r for r in store.as_of(t, "ai_assessment") if isinstance(r, AiAssessment)]
    out: Dict[str, AiAssessment] = {}
    for row in rows:
        current = out.get(row.ticker)
        if current is None or row.as_of > current.as_of:
            out[row.ticker] = row
    return out


def coverage(snapshot_tickers: Iterable[str], assessments: Mapping[str, AiAssessment]) -> Dict[str, object]:
    tickers = list(snapshot_tickers)
    covered = [t for t in tickers if t in assessments]
    reviewed = [t for t in covered if assessments[t].human_reviewed]
    return {
        "universe": len(tickers),
        "ai_scored": len(covered),
        "human_reviewed": len(reviewed),
        "ai_coverage": round(len(covered) / len(tickers), 4) if tickers else 0.0,
    }
