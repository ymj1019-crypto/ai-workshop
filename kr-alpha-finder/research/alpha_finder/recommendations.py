"""Module 11 — 과거 추천 기록: append-only recommendations, so the score can be
judged later.

A recommendation is a promise with a date on it. It stores the snapshot hash it
came from, the hypothesis in one sentence, the score columns, and the evidence.
Nothing here is editable: a change of view is a new record with ``status``
``DROPPED`` and a reason, which is how a "가설 훼손" line in the daily report is
produced rather than remembered.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .schema import canonical_json

STATUSES = ("FOCUS", "WATCH", "NEW", "DROPPED", "CLOSED")


class LedgerError(ValueError):
    pass


@dataclass(frozen=True)
class Recommendation:
    rec_id: str
    as_of: datetime
    ticker: str
    name: str
    status: str
    hypothesis: str
    snapshot_sha256: str
    score_quant: float
    score_ai: Optional[float]
    score_total: float
    evidence: Tuple[str, ...] = ()
    risk_note: str = ""
    reason: str = ""                       # required when status == DROPPED

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise LedgerError(f"unknown status {self.status!r}")
        if self.status == "DROPPED" and not self.reason:
            raise LedgerError("a dropped recommendation needs a reason")

    def payload(self) -> dict:
        return {
            "rec_id": self.rec_id,
            "as_of": self.as_of,
            "ticker": self.ticker,
            "name": self.name,
            "status": self.status,
            "hypothesis": self.hypothesis,
            "snapshot_sha256": self.snapshot_sha256,
            "score_quant": round(self.score_quant, 6),
            "score_ai": None if self.score_ai is None else round(self.score_ai, 6),
            "score_total": round(self.score_total, 6),
            "evidence": list(self.evidence),
            "risk_note": self.risk_note,
            "reason": self.reason,
        }


class RecommendationLedger:
    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else None
        self._rows: List[Recommendation] = []
        if self.path and self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    data = json.loads(line)
                    self._rows.append(_from_payload(data))

    def append(self, rec: Recommendation) -> None:
        if any(r.rec_id == rec.rec_id for r in self._rows):
            raise LedgerError(f"duplicate rec_id {rec.rec_id}")
        self._rows.append(rec)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(canonical_json(rec.payload()) + "\n")

    def rows(self) -> Tuple[Recommendation, ...]:
        return tuple(self._rows)

    def open_positions(self, as_of: Optional[datetime] = None) -> Tuple[Recommendation, ...]:
        latest: Dict[str, Recommendation] = {}
        for rec in self._rows:
            if as_of is not None and rec.as_of > as_of:
                continue
            latest[rec.ticker] = rec
        return tuple(r for r in latest.values() if r.status in ("FOCUS", "WATCH", "NEW"))

    def status_of(self, ticker: str, as_of: datetime) -> Optional[str]:
        last = None
        for rec in self._rows:
            if rec.ticker == ticker and rec.as_of <= as_of:
                last = rec
        return last.status if last else None

    def rank_changes(self, previous: Mapping[str, int], current: Mapping[str, int]) -> Dict[str, Optional[int]]:
        """Rank delta per ticker (positive = moved up)."""
        out: Dict[str, Optional[int]] = {}
        for ticker, rank in current.items():
            out[ticker] = previous.get(ticker, 0) - rank if ticker in previous else None
        return out


def _from_payload(data: Mapping) -> Recommendation:
    return Recommendation(
        rec_id=data["rec_id"],
        as_of=datetime.fromisoformat(data["as_of"]),
        ticker=data["ticker"],
        name=data.get("name", data["ticker"]),
        status=data["status"],
        hypothesis=data.get("hypothesis", ""),
        snapshot_sha256=data.get("snapshot_sha256", ""),
        score_quant=float(data.get("score_quant", 0.0)),
        score_ai=(None if data.get("score_ai") is None else float(data["score_ai"])),
        score_total=float(data.get("score_total", 0.0)),
        evidence=tuple(data.get("evidence", ())),
        risk_note=data.get("risk_note", ""),
        reason=data.get("reason", ""),
    )


def make_rec_id(as_of: datetime, ticker: str, status: str) -> str:
    return f"{as_of.strftime('%Y%m%dT%H%M')}-{ticker}-{status}"
