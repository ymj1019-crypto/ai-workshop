"""Module 5 — 기업별 상승 촉매 탐지: evidence → a hypothesis, not a forecast.

A catalyst is a *reason the next 20–60 sessions might re-rate the stock*, with
the evidence it rests on. Detection is rule-based so the AI layer receives a
list of hypotheses rather than a blank page; the AI may add or reject, and its
verdict is stored separately (``score_ai``).

Each catalyst carries ``strength`` 0..1 and the disclosure ids behind it. A
catalyst without evidence cannot be constructed: the dataclass raises, which is
what keeps "AI가 그럴듯하게 쓴 이유" out of the evidence table.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .flows import FlowSummary
from .industry import IndustrySignal
from .schema import DisclosureRecord
from .statements import StatementView
from .valuation import Valuation

CATALYST_KINDS = (
    "ORDER_WIN", "EARNINGS_TURN", "MARGIN_INFLECTION", "CAPACITY",
    "INDUSTRY_TAILWIND", "FLOW_REVERSAL", "VALUATION_GAP", "POLICY",
)

#: 리포트의 사람용 촉매 태그 이름(점수는 바꾸지 않는다 — 표시용 라벨).
CATALYST_LABELS: Mapping[str, str] = {
    "ORDER_WIN": "수주",
    "EARNINGS_TURN": "실적 개선",
    "MARGIN_INFLECTION": "이익률 변곡",
    "CAPACITY": "증설·설비투자",
    "INDUSTRY_TAILWIND": "업종 순풍",
    "FLOW_REVERSAL": "수급 반전(표시만)",
    "VALUATION_GAP": "가치 갭",
    "POLICY": "정책",
}


@dataclass(frozen=True)
class Catalyst:
    kind: str
    ticker: str
    as_of: datetime
    strength: float
    evidence: Tuple[str, ...]
    hypothesis: str

    def __post_init__(self) -> None:
        if self.kind not in CATALYST_KINDS:
            raise ValueError(f"unknown catalyst {self.kind!r}")
        if not self.evidence:
            raise ValueError("a catalyst without evidence is not admissible")
        if not 0.0 <= self.strength <= 1.0:
            raise ValueError("strength must be 0..1")


def detect(
    ticker: str,
    t: datetime,
    disclosures: Sequence[DisclosureRecord],
    view: Optional[StatementView],
    industry_signal: IndustrySignal,
    flow: Optional[FlowSummary],
    valuation: Optional[Valuation],
    *,
    sector_per: Optional[float] = None,
    sector_pbr: Optional[float] = None,
    growth: Optional[float] = None,
) -> Tuple[Catalyst, ...]:
    out: List[Catalyst] = []

    positives = [d for d in disclosures if d.polarity > 0]
    for d in positives:
        if d.category == "ORDER_WIN" and d.materiality >= 0.2:
            out.append(Catalyst(
                "ORDER_WIN", ticker, t,
                strength=min(1.0, d.materiality),
                evidence=(d.doc_id,),
                hypothesis=f"수주 공시(시총 대비 {d.materiality:.0%})가 향후 매출로 인식될 것",
            ))
        elif d.category == "EARNINGS_TURN":
            out.append(Catalyst(
                "EARNINGS_TURN", ticker, t, strength=d.materiality or 0.6,
                evidence=(d.doc_id,),
                hypothesis="잠정실적 개선이 다음 분기 이익 추정 상향으로 이어질 것",
            ))
        elif d.category == "CAPACITY":
            out.append(Catalyst(
                "CAPACITY", ticker, t, strength=0.6, evidence=(d.doc_id,),
                hypothesis="증설 투자가 가동되면 매출 상한이 확대될 것",
            ))

    if view is not None and growth is not None and growth > 0.15 and (view.operating_margin or 0) > 0:
        doc_ids = tuple(d.doc_id for d in disclosures if d.polarity >= 0)
        if doc_ids:
            out.append(Catalyst(
                "MARGIN_INFLECTION", ticker, t, strength=min(1.0, growth), evidence=doc_ids[:3],
                hypothesis=f"매출 성장 {growth:.1%}와 영업이익률이 동시에 개선되는 국면",
            ))

    if not industry_signal.unavailable and industry_signal.trend is not None and industry_signal.trend > 0:
        out.append(Catalyst(
            "INDUSTRY_TAILWIND", ticker, t,
            strength=min(1.0, industry_signal.trend / 2.0),
            evidence=industry_signal.indicators,
            hypothesis=f"섹터 선행지표 상승({industry_signal.trend:+.2f})이 실적으로 연결될 것",
        ))

    if flow is not None and flow.net_buy_ratio is not None and flow.net_buy_ratio > 0.05:
        out.append(Catalyst(
            "FLOW_REVERSAL", ticker, t,
            strength=min(1.0, flow.net_buy_ratio * 5),
            evidence=("flow:20d",),
            hypothesis="외국인·기관 순매수가 20일간 누적되어 수급이 우위로 전환",
        ))

    if valuation is not None and sector_pbr and valuation.pbr and valuation.pbr < sector_pbr * 0.8:
        out.append(Catalyst(
            "VALUATION_GAP", ticker, t,
            strength=min(1.0, 1.0 - valuation.pbr / (sector_pbr)),
            evidence=("valuation:pbr",),
            hypothesis="동종 업종 PBR 대비 할인 상태로 재평가 여지",
        ))

    return tuple(out)


def aggregate_strength(catalysts: Iterable[Catalyst]) -> float:
    """Diminishing returns: strongest catalyst plus 30% of the rest, capped at 1."""
    strengths = sorted((c.strength for c in catalysts), reverse=True)
    if not strengths:
        return 0.0
    tail = sum(strengths[1:]) * 0.3
    return min(1.0, strengths[0] + tail)


def catalyst_tag(catalyst: Catalyst) -> Dict[str, object]:
    """리포트의 촉매 태그 한 칸 — 종류·라벨·근거 공시 번호·가설·강도."""

    return {
        "tag": catalyst.kind,
        "label": CATALYST_LABELS.get(catalyst.kind, catalyst.kind),
        "evidence": list(catalyst.evidence),
        "hypothesis": catalyst.hypothesis,
        "strength": round(float(catalyst.strength), 4),
    }


def catalyst_tags(catalysts: Iterable[Catalyst]) -> List[Dict[str, object]]:
    """후보 옆에 붙는 촉매 태그 목록(순서 보존 — 결정적)."""

    return [catalyst_tag(c) for c in catalysts]
