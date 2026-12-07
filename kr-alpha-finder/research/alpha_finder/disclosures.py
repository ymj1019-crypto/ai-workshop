"""Module 4 — 공시 분류: DART filings → (category, polarity, materiality).

Nine positive and nine negative categories, defined as keyword rules so that
the classification can be re-run and audited. A rule match is a *label*, not a
score: scoring weighs it later, and the AI layer may disagree with it — both
are stored, so the disagreement ratio can be measured.

Unmatched filings stay ``UNCLASSIFIED`` with polarity 0. They are counted in
the report's quality block; they are never forced into a category.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, List, Mapping, Optional, Sequence, Tuple

from .schema import DisclosureRecord

# (code, keywords, weight 0..1)
POSITIVE_RULES: Tuple[Tuple[str, Tuple[str, ...], float], ...] = (
    ("ORDER_WIN", ("수주", "공급계약", "납품계약", "단일판매", "판매·공급계약"), 0.9),
    ("EARNINGS_TURN", ("잠정실적", "영업이익 증가", "흑자전환", "실적 개선"), 0.8),
    ("CAPACITY", ("증설", "설비투자", "신규공장", "생산능력"), 0.7),
    ("NEW_PRODUCT", ("신제품", "기술개발", "특허", "상용화"), 0.6),
    ("APPROVAL", ("품목허가", "임상", "승인", "인증"), 0.8),
    ("BUYBACK", ("자사주", "주식소각"), 0.7),
    ("DIVIDEND_UP", ("배당", "분배금"), 0.5),
    ("STAKE_BUY", ("지분인수", "경영권", "투자유치"), 0.6),
    ("CONTRACT_EXTEND", ("계약연장", "장기공급", "독점공급"), 0.7),
)

NEGATIVE_RULES: Tuple[Tuple[str, Tuple[str, ...], float], ...] = (
    ("RIGHTS_OFFERING", ("유상증자", "제3자배정", "주주배정"), 0.9),
    ("CB_BW", ("전환사채", "신주인수권부사채", "교환사채"), 0.8),
    ("CONTROL_CHANGE", ("최대주주 변경", "경영권 변경"), 0.7),
    ("ADMIN_DESIGNATION", ("관리종목", "투자경고", "투자위험"), 1.0),
    ("EMBEZZLEMENT", ("횡령", "배임"), 1.0),
    ("LAWSUIT", ("소송", "패소", "가압류"), 0.7),
    ("AUDIT_OPINION", ("의견거절", "비적정", "감사의견"), 1.0),
    ("EARNINGS_DOWN", ("영업이익 감소", "적자전환", "실적 악화"), 0.8),
    ("TRADING_HALT", ("거래정지", "상장폐지", "불성실공시"), 1.0),
)

POSITIVE_CATEGORIES = tuple(code for code, _, _ in POSITIVE_RULES)
NEGATIVE_CATEGORIES = tuple(code for code, _, _ in NEGATIVE_RULES)


@dataclass(frozen=True)
class Classification:
    category: str
    polarity: int
    weight: float
    matched: Tuple[str, ...]

    @property
    def is_positive(self) -> bool:
        return self.polarity > 0

    @property
    def is_negative(self) -> bool:
        return self.polarity < 0


def classify(title: str, body: str = "") -> Classification:
    """Keyword classification with a documented, inspectable rule set."""
    text = f"{title} {body}"
    best: Optional[Classification] = None
    for polarity, rules in ((1, POSITIVE_RULES), (-1, NEGATIVE_RULES)):
        for code, keywords, weight in rules:
            hits = tuple(k for k in keywords if k in text)
            if not hits:
                continue
            candidate = Classification(code, polarity, weight, hits)
            if best is None or candidate.weight > best.weight:
                best = candidate
    if best is None:
        return Classification("UNCLASSIFIED", 0, 0.0, ())
    return best


def materiality(contract_amount: Optional[float], marcap: Optional[float]) -> float:
    """0..1 scale for a contract/order size against market cap (log-shaped).

    A contract worth 1% of market cap is small; 50% is decisive. The curve is
    ``log10(1 + 100 * r) / log10(51)`` capped at 1.0, documented so the number
    in a report can be reproduced.
    """
    if not contract_amount or not marcap or contract_amount <= 0 or marcap <= 0:
        return 0.0
    ratio = contract_amount / marcap
    value = math.log10(1.0 + 100.0 * ratio) / math.log10(51.0)
    return max(0.0, min(1.0, value))


def apply_classification(
    record: DisclosureRecord,
    body: str = "",
    *,
    contract_amount: Optional[float] = None,
    marcap: Optional[float] = None,
) -> DisclosureRecord:
    """Return a new DisclosureRecord carrying the classification (append-only)."""
    from dataclasses import replace

    result = classify(record.title, body)
    return replace(
        record,
        category=result.category,
        polarity=result.polarity,
        materiality=materiality(contract_amount, marcap),
        model_version=record.model_version or "disclosure-rules-v1",
    )


def summarize(records: Iterable[DisclosureRecord]) -> Mapping[str, int]:
    out = {"positive": 0, "negative": 0, "unclassified": 0}
    for rec in records:
        if rec.polarity > 0:
            out["positive"] += 1
        elif rec.polarity < 0:
            out["negative"] += 1
        else:
            out["unclassified"] += 1
    return out
