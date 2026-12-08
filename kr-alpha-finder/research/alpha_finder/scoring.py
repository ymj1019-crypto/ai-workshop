"""Module 9 — 종목 평가·순위 산출: one registered formula, three columns, no fill-ins.

**2026-12-08 결정 ①~② (사용자 확정).** 무극이 `§6.1` V2의 6블록 배점이 **유일한
정량 점수식**이다. b4(수급)는 전 기간 데이터 원천이 없으므로 **영구 제외**하고
(D5) 남은 블록을 `35 / 29 / 18 / 12 / 6`으로 **한 번만** 등록한다. 탭오이가
유지하는 것은 세 가지다.

* 3칸 분리 — ``score_quant`` · ``score_ai`` · ``score_total``. AI는 G3 전까지
  **가중 0%**(``AI_BLEND = 0.0``)이고 ``score_total == score_quant``다.
* 순위 스냅샷 해시 — 입력·유니버스 config·규칙 버전·블록 가중·미산출 목록을 덮는다.
* append-only 원장 — 같은 ``t`` 재실행은 같은 해시를 내야 한다.

**D15 (결측 정책).** 서브팩터가 결측일 때 중립값(50)으로 채우지 않는다. 블록은
"적용 가능 서브팩터"의 배점 합 대비 **70% 이상**이 실제 값으로 채워져야 성립하고,
못 채우면 그 종목은 ``SCORE_INCOMPLETE``로 **순위에서 빠진다**(0으로 채우지 않고,
재정규화도 하지 않는다 — 시점별 재정규화 금지는 무극이 §6.4).

결측을 0.5(중립)로 채우던 상수는 이 모듈에서 **제거**했다. 화면에 50이 보인다면
그것은 값이 아니라 결측이며, 이제는 그런 행이 아예 순위에 들어오지 않는다.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .schema import AiAssessment, canonical_json, sha256_hex

RULE_VERSION = "af-v2"              # 무극이 §6.1 6블록 단일식 (결정 ①)
LEGACY_RULE_VERSION = "af-rank-v1"  # 4성분 골격 — 신 원장과 순위를 비교하지 않는다

#: ``b2``를 켜는 실행의 원장. **새 원장**이며 ``af-v2``와 순위를 비교하지 않는다.
RULE_VERSION_AF_V3 = "af-v3"

#: 예약 이름 — 수급 도입(`b4`) 전용. ``af-v3``와 섞으면 원장이 뒤섞인다.
RESERVED_RULE_VERSIONS: Mapping[str, str] = {
    "af-quant-v2": "수급(b4) 도입 전용 — b2·af-v3와 섞지 않는다",
}

#: 원장 경로. append-only이며 이전 원장을 삭제하지 않는다.
LEDGER_PATHS: Mapping[str, str] = {
    "af-v2": "ledger/af-v2",
    "af-v3": "ledger/af-v3",
}

#: ``b2``가 붙은 실행의 등록 배점. 합 100이며 ``WEIGHT_RENORM``이 없다.
AF_V3_BLOCK_WEIGHTS: Mapping[str, float] = {
    "b1": 35.0,
    "b2": 29.0,
    "b3": 18.0,
    "b5": 12.0,
    "b6": 6.0,
}

AI_BLEND = 0.0                      # G3 통과 전 AI 가중 0% (결정 ②)

MODES = ("quant_only", "total", "ai_only")

# ---------------------------------------------------------------------------
# 무극이 §6.1 V2 (사전 고정) — b4 영구 제외 반영
# ---------------------------------------------------------------------------

AF_V2_BLOCK_WEIGHTS: Mapping[str, float] = {
    "b1": 35.0,   # 실적 개선·성장 가속
    "b2": 29.0,   # 수주·공시·사업 변화
    "b3": 18.0,   # 기업가치 대비 저평가
    "b4": 0.0,    # 수급 — **[데이터 없음] → 영구 제외**(결정 ①·D5). 수급은 af-quant-v2로 분리
    "b5": 12.0,   # 산업 성장성
    "b6": 6.0,    # 기술적 진입 적합성
}

# 내부 배점은 블록 안에서만 쓰인다(블록 점수 = 내부 배점 가중평균 0~1).
AF_V2_SUBFACTOR_WEIGHTS: Mapping[str, Mapping[str, float]] = {
    "b1": {"rev_yoy": 10.0, "g_accel": 8.0, "opm_d": 7.0, "op_yoy": 5.0},
    "b2": {"c_ratio": 8.0, "shareholder_return": 7.0, "new_business": 6.0, "c_size": 4.0},
    "b3": {"ev_ebitda_inv": 5.0, "per_inv": 4.0, "pbr_inv": 3.0, "peg_inv": 3.0},
    "b4": {"flow20": 7.0, "persist": 4.0, "foreign_hold_change": 4.0},
    "b5": {"sector_lead_accel": 6.0, "sector_mom120": 4.0},
    "b6": {"vol20_inv": 2.0, "ma20_gap_inv": 1.0, "trend60": 1.0, "turnover_spike_avoid": 1.0},
}

PERMANENTLY_EXCLUDED_BLOCKS: Tuple[str, ...] = ("b4",)

# 블록이 성립하려면 적용 가능 서브팩터 배점의 70% 이상이 실제 값이어야 한다
# (무극이 §2.5·§6.4: 서브팩터 30% 초과 결측 → SCORE_INCOMPLETE).
MIN_APPLICABLE_SHARE = 0.70


# ---------------------------------------------------------------------------
# weight registration
# ---------------------------------------------------------------------------

def active_block_weights(
    absent_blocks: Sequence[str] = (),
) -> Tuple[Dict[str, float], Tuple[str, ...]]:
    """Resolve the block weights for one registered run.

    ``absent_blocks`` names blocks whose **data source is absent for the whole
    period** (무극이 §6.4 첫 행). They are removed for every date at once and the
    remaining weights are rescaled to 100 — never per date, never per ticker.
    The applied map and a ``WEIGHT_RENORM:<blocks>`` flag travel with the
    snapshot hash so two runs with different weights cannot be compared by
    accident.
    """
    unknown = sorted(set(absent_blocks) - set(AF_V2_BLOCK_WEIGHTS))
    if unknown:
        raise ValueError(f"unknown block(s): {unknown}")
    rederived = sorted(set(absent_blocks) & set(PERMANENTLY_EXCLUDED_BLOCKS))
    if rederived:
        raise ValueError(f"{rederived} is already excluded permanently; do not pass it again")

    active = {b: w for b, w in AF_V2_BLOCK_WEIGHTS.items()
              if w > 0.0 and b not in absent_blocks}
    total = sum(active.values())
    if total <= 0:
        raise ValueError("no active block weight")
    weights = {b: w / total for b, w in sorted(active.items())}
    flags: List[str] = ["B4_EXCLUDED"] if "b4" in PERMANENTLY_EXCLUDED_BLOCKS else []
    if absent_blocks:
        flags.append("WEIGHT_RENORM:" + "+".join(sorted(absent_blocks)))
    return weights, tuple(flags)


# ---------------------------------------------------------------------------
# percentile helper
# ---------------------------------------------------------------------------

def percentile_scores(
    values: Mapping[str, Optional[float]],
    *,
    higher_is_better: bool = True,
) -> Dict[str, Optional[float]]:
    """0..100 percentile per ticker; ``None`` when the input is missing.

    A single observation has no percentile — it returns ``None`` rather than a
    neutral 50. Ties share the average rank, which keeps the score independent
    of iteration order.
    """
    present = [(k, v) for k, v in values.items() if v is not None and math.isfinite(v)]
    out: Dict[str, Optional[float]] = {k: None for k in values}
    n = len(present)
    if n <= 1:
        return out
    present.sort(key=lambda kv: kv[1])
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


def _block_score(
    block: str,
    values: Mapping[str, Optional[float]],
    applicable_weight: Optional[float] = None,
) -> Tuple[Optional[float], List[str]]:
    """One block → (score 0..1 | None, flags).

    ``values`` keys are the **applicable** sub-factors for this ticker (a key
    that is absent is not applicable — e.g. PER for a loss-making issuer, which
    is what D1's ``b3_alt`` covers). A key present with ``None`` is applicable
    but unmeasured and counts against the 70% rule.

    ``applicable_weight``은 **적용 가능 배점의 상한**을 호출자가 지정하는 값이다
    (``b2`` 전용). 키를 빼면 "그 종목에 적용 불가"가 되므로, "파서가 아직 없다"와
    구별되지 않는다. 그래서 ``b2``는 등록 배점 25를 기본 상한으로 넘긴다 —
    일부 서브팩터만 준비된 상태를 48%로 보이게 하는 장치다.
    """
    sf_weights = AF_V2_SUBFACTOR_WEIGHTS[block]
    flags: List[str] = []
    applicable = [sf for sf in sf_weights if sf in values]
    if not applicable and not applicable_weight:
        return None, [f"BLOCK_ABSENT:{block}"]
    w_applicable = sum(sf_weights[sf] for sf in applicable)
    if applicable_weight is not None:
        w_applicable = max(w_applicable, float(applicable_weight))
    present = [sf for sf in applicable if values[sf] is not None]
    w_present = sum(sf_weights[sf] for sf in present)
    share = (w_present / w_applicable) if w_applicable > 0 else 0.0
    if share < MIN_APPLICABLE_SHARE:
        flags.append(f"SCORE_INCOMPLETE:{block}")
        flags.append(f"BLOCK_SHARE:{block}={share:.2f}")
        return None, flags
    score = sum(sf_weights[sf] * float(values[sf]) for sf in present) / w_present
    if len(present) == 1:
        # 한 서브팩터가 블록을 혼자 만들면 그 블록은 사실상 그 지표의 순위다 — 감사 대상
        flags.append(f"NARROW_BLOCK:{block}")
    return score, flags


# ---------------------------------------------------------------------------
# score records
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class QuantScore:
    ticker: str
    score_quant: Optional[float]          # 0..100; None = SCORE_INCOMPLETE(순위 제외)
    score_af_v2: Optional[float]          # 위와 같은 값의 명시적 병렬 칸
    blocks: Mapping[str, Optional[float]] = field(default_factory=dict)   # 블록 점수 0..1
    components: Mapping[str, Optional[float]] = field(default_factory=dict)  # 서브팩터 백분위 0..1
    missing: Tuple[str, ...] = ()
    flags: Tuple[str, ...] = ()
    rule_version: str = RULE_VERSION

    def payload(self) -> dict:
        return {
            "ticker": self.ticker,
            "rule_version": self.rule_version,
            "score_quant": self.score_quant,
            "score_af_v2": self.score_af_v2,
            "blocks": {k: (None if v is None else round(v, 6)) for k, v in sorted(self.blocks.items())},
            "components": {k: (None if v is None else round(v, 6))
                           for k, v in sorted(self.components.items())},
            "missing": list(self.missing),
            "flags": list(self.flags),
        }


def score_af_v2(
    tickers: Sequence[str],
    inputs: Mapping[str, Mapping[str, Mapping[str, Optional[float]]]],
    *,
    flags: Optional[Mapping[str, Sequence[str]]] = None,
    absent_blocks: Sequence[str] = (),
) -> Dict[str, QuantScore]:
    """무극이 §6.1 6블록 점수 → ``score_quant`` / ``score_af_v2``.

    ``inputs[ticker][block][subfactor]`` is a 0~1 cross-sectional percentile
    (mugeuk §2.4: 업종중립 백분위). The caller decides **applicability**: it
    passes a key only for a sub-factor that applies to that issuer, and passes
    ``None`` when it applies but could not be measured.
    """
    weights, run_flags = active_block_weights(absent_blocks)
    flag_map = flags or {}
    out: Dict[str, QuantScore] = {}
    for ticker in tickers:
        per_block = inputs.get(ticker, {})
        blocks: Dict[str, Optional[float]] = {}
        components: Dict[str, Optional[float]] = {}
        missing: List[str] = []
        ticker_flags: List[str] = []
        for block in weights:
            score, block_flags = _block_score(block, per_block.get(block, {}))
            blocks[block] = score
            ticker_flags.extend(block_flags)
            for subfactor, value in sorted(per_block.get(block, {}).items()):
                components[f"{block}.{subfactor}"] = value
        incomplete = [b for b, v in blocks.items() if v is None]
        if incomplete:
            missing.append("SCORE_INCOMPLETE")
        total = None
        if not incomplete:
            total = 100.0 * sum(weights[b] * float(blocks[b]) for b in weights)
        out[ticker] = QuantScore(
            ticker=ticker,
            score_quant=None if total is None else round(total, 6),
            score_af_v2=None if total is None else round(total, 6),
            blocks={b: (None if v is None else round(v, 6)) for b, v in sorted(blocks.items())},
            components=components,
            missing=tuple(missing),
            flags=tuple(run_flags) + tuple(ticker_flags) + tuple(flag_map.get(ticker, ())),
            rule_version=RULE_VERSION,
        )
    return out


# ---------------------------------------------------------------------------
# af-v3 — b2를 켜는 새 원장 (무극이 §2.5·§3.4.2·§6.4)
# ---------------------------------------------------------------------------

def ledger_path(rule_version: str) -> str:
    """원장 경로. 모르는 버전이나 예약 이름은 거절한다."""

    if rule_version in RESERVED_RULE_VERSIONS:
        raise ValueError(f"{rule_version}은(는) 예약 이름이다: {RESERVED_RULE_VERSIONS[rule_version]}")
    try:
        return LEDGER_PATHS[rule_version]
    except KeyError as exc:
        raise ValueError(f"원장 경로가 등록되지 않은 규칙 버전: {rule_version!r}") from exc


def assert_same_ledger(a: str, b: str) -> None:
    """다른 원장의 순위를 비교하지 않도록 막는다(비교 자체가 오류)."""

    if a != b:
        raise ValueError(
            f"원장이 다르다: {a} vs {b} — 서로 다른 원장의 순위는 비교하지 않는다 "
            f"({LEDGER_PATHS.get(a, '?')} / {LEDGER_PATHS.get(b, '?')})"
        )


def active_block_weights_v3(
    absent_blocks: Sequence[str] = (),
) -> Tuple[Dict[str, float], Tuple[str, ...]]:
    """``af-v3``의 가중 map — **재정규화 없음**.

    ``af-v3``는 ``b2``를 켠 실행이다. ``b2``를 다시 원천 부재로 돌리는 것은
    ``af-v2``의 일이다. 그래서 ``absent_blocks``는 빈 튜플이어야 한다.
    (``b4``는 영구 제외라 넘길 필요도 없다.)
    """

    if "b2" in absent_blocks:
        raise ValueError(
            "af-v3는 b2를 켠 실행이다 — b2를 absent로 두려면 af-v2를 쓴다 "
            "(켜는 순간이 원장이 갈리는 지점이다)"
        )
    others = sorted(set(absent_blocks) - {"b4"})
    if others:
        raise ValueError(f"af-v3에는 WEIGHT_RENORM이 없다: {others}")
    total = sum(AF_V3_BLOCK_WEIGHTS.values())
    if abs(total - 100.0) > 1e-9:
        raise ValueError(f"af-v3 배점 합이 100이 아니다: {total}")
    weights = {b: w / total for b, w in sorted(AF_V3_BLOCK_WEIGHTS.items())}
    return weights, ("B4_EXCLUDED", "B2_ON")


def score_af_v3(
    tickers: Sequence[str],
    inputs: Mapping[str, Mapping[str, Mapping[str, Optional[float]]]],
    *,
    flags: Optional[Mapping[str, Sequence[str]]] = None,
    b2_applicable_weight: Optional[Mapping[str, float]] = None,
) -> Dict[str, QuantScore]:
    """``b2``를 포함한 5블록 점수 (배점 35/29/18/12/6, ``WEIGHT_RENORM`` 없음).

    ``inputs[ticker]["b2"]``의 키는 **그 종목에 적용 가능한** 서브팩터만 넣는다.
    ``NA:NO_NOBODY``(값 0)는 키＋0.0, ``NA:PENDING``은 키＋``None``이다 — 후자만
    70% 문턱을 깎는다.

    ``b2_applicable_weight``는 종목별 **적용 가능 배점 상한**이다(기본 25).
    넘기지 않으면 등록 배점 25를 상한으로 본다 — 일부 서브팩터만 준비된 상태
    (예: 계약만 = 12/25)에서 블록이 열리지 않게 하는 사전 고정값이다.
    """

    weights, run_flags = active_block_weights_v3()
    flag_map = flags or {}
    default_b2_weight = sum(AF_V2_SUBFACTOR_WEIGHTS["b2"].values())
    out: Dict[str, QuantScore] = {}
    for ticker in tickers:
        per_block = inputs.get(ticker, {})
        blocks: Dict[str, Optional[float]] = {}
        components: Dict[str, Optional[float]] = {}
        missing: List[str] = []
        ticker_flags: List[str] = list(run_flags)
        for block in weights:
            applicable_weight = None
            if block == "b2":
                applicable_weight = (b2_applicable_weight or {}).get(ticker, default_b2_weight)
            score, block_flags = _block_score(block, per_block.get(block, {}), applicable_weight)
            blocks[block] = score
            ticker_flags.extend(block_flags)
            for subfactor, value in sorted(per_block.get(block, {}).items()):
                components[f"{block}.{subfactor}"] = value
        if any(value is None for value in blocks.values()):
            missing.append("SCORE_INCOMPLETE")
        total = None
        if not missing:
            total = 100.0 * sum(weights[b] * float(blocks[b]) for b in weights)
        out[ticker] = QuantScore(
            ticker=ticker,
            score_quant=None if total is None else round(total, 6),
            score_af_v2=None if total is None else round(total, 6),
            blocks={b: (None if v is None else round(v, 6)) for b, v in sorted(blocks.items())},
            components=components,
            missing=tuple(missing),
            flags=tuple(dict.fromkeys(ticker_flags + list(flag_map.get(ticker, ())))),
            rule_version=RULE_VERSION_AF_V3,
        )
    return out


def b2_percentile_inputs(
    raw_by_ticker: Mapping[str, "object"],
    percentiles: Mapping[str, Mapping[str, Optional[float]]],
) -> Tuple[
    Dict[str, Dict[str, Optional[float]]], Dict[str, List[str]], Dict[str, float]
]:
    """``data.b2``의 원값 → ``inputs[*]["b2"]``·종목별 플래그·적용 가능 배점.

    적용 불가 사유(``NA:NO_REV``·``NA:FIN_HOLDING`` 등)면 그 서브팩터 키를 **빼고**
    적용 가능 배점에서도 뺀다. ``NA:PENDING``이면 키를 넣고 ``None``을 주며
    배점은 남긴다(70% 문턱을 깎는다). ``NA:NO_NOBODY``는 0.0이다
    (``dart_facts.NA_REASONS``의 구분을 연구 계층에서도 유지한다).
    """

    not_applicable = {
        "NA:NO_REV", "NA:FIN_HOLDING", "NA:NO_EQUITY_MARCAP", "NA:NO_SHARES", "NA:NO_CORP_CODE",
    }
    b2_weights = AF_V2_SUBFACTOR_WEIGHTS["b2"]
    inputs: Dict[str, Dict[str, Optional[float]]] = {}
    flags: Dict[str, List[str]] = {}
    applicable: Dict[str, float] = {}
    for ticker, raw in raw_by_ticker.items():
        na = dict(getattr(raw, "na", {}) or {})
        values: Dict[str, Optional[float]] = {}
        weight = 0.0
        for name in ("c_ratio", "c_size", "shareholder_return", "new_business"):
            reason = na.get(name, "")
            if reason in not_applicable:
                flags.setdefault(ticker, []).append(f"{name}:{reason}")
                continue
            weight += b2_weights[name]
            if reason == "NA:PENDING":
                values[name] = None
                flags.setdefault(ticker, []).append(f"{name}:NA:PENDING")
                continue
            values[name] = percentiles.get(ticker, {}).get(name)
        inputs[ticker] = {"b2": values}
        # 준비되지 않은 서브팩터(파서 없음)는 적용 가능 배점에 그대로 남는다.
        applicable[ticker] = max(weight, 0.0)
        for extra in getattr(raw, "flags", ()) or ():
            if extra not in flags.setdefault(ticker, []):
                flags[ticker].append(extra)
    return inputs, flags, applicable


# ---------------------------------------------------------------------------
# ranking snapshot
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RankingRow:
    rank: int
    ticker: str
    name: str
    score_quant: float
    score_af_v2: float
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
            "score_af_v2": round(self.score_af_v2, 6),
            "score_ai": None if self.score_ai is None else round(self.score_ai, 6),
            "score_total": round(self.score_total, 6),
            "flags": list(self.flags),
            "evidence": list(self.evidence),
        }


@dataclass(frozen=True)
class IncompleteRow:
    """A name the run could not score — kept visible instead of silently dropped."""

    ticker: str
    flags: Tuple[str, ...] = ()

    def payload(self) -> dict:
        return {"ticker": self.ticker, "flags": list(self.flags)}


@dataclass(frozen=True)
class RankingSnapshot:
    as_of: datetime
    mode: str
    rule_version: str
    universe_label: str
    universe_fingerprint: str
    rows: Tuple[RankingRow, ...]
    incomplete: Tuple[IncompleteRow, ...] = ()
    block_weights: Mapping[str, float] = field(default_factory=dict)
    ai_blend: float = AI_BLEND
    flags: Tuple[str, ...] = ()

    def payload(self) -> dict:
        return {
            "schema": "kr-alpha-finder/ranking-v2",
            "as_of": self.as_of,
            "mode": self.mode,
            "rule_version": self.rule_version,
            "ai_blend": self.ai_blend,
            "universe_label": self.universe_label,
            "universe_fingerprint": self.universe_fingerprint,
            "block_weights": {k: round(v, 8) for k, v in sorted(self.block_weights.items())},
            "flags": list(self.flags),
            "rows": [r.payload() for r in self.rows],
            "incomplete": [r.payload() for r in self.incomplete],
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


def rank(
    names: Mapping[str, str],
    quant: Mapping[str, QuantScore],
    ai: Optional[Mapping[str, AiAssessment]] = None,
    *,
    as_of: datetime,
    mode: str = "total",
    rule_version: str = RULE_VERSION,
    universe_label: str = "hypothesis-v0",
    universe_fingerprint: str = "",
    ai_blend: float = AI_BLEND,
    block_weights: Optional[Mapping[str, float]] = None,
    flags: Sequence[str] = (),
) -> RankingSnapshot:
    """Turn per-ticker quant scores into one deterministic ordering.

    An unmeasured name is **not** ranked and **not** filled: it lands in
    ``snapshot.incomplete`` with the reason, so a reader can tell "no signal"
    from "middle of the pack".
    """
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    if not 0.0 <= ai_blend <= 1.0:
        raise ValueError("ai_blend must be within 0..1")
    ai = ai or {}
    weights = dict(block_weights or {})
    if not weights:
        weights, _ = active_block_weights()

    run_flags: List[str] = list(flags)
    if ai_blend > 0.0:
        run_flags.append("AI_BLEND_NONZERO")

    rows: List[Tuple[float, float, str, RankingRow]] = []
    incomplete: List[IncompleteRow] = []
    for ticker, score in quant.items():
        assessment = ai.get(ticker)
        score_ai = assessment.score_ai if assessment else None
        flags_row: List[str] = list(score.flags)
        if assessment is None:
            flags_row.append("AI_MISSING")
        if score.score_quant is None:
            incomplete.append(IncompleteRow(ticker, tuple(flags_row)))
            continue
        if mode == "quant_only":
            total = score.score_quant
            score_ai_out = None
        elif mode == "ai_only":
            if score_ai is None:
                incomplete.append(IncompleteRow(ticker, tuple(flags_row + ["AI_ONLY_UNASSESSED"])))
                continue
            total = score_ai
            score_ai_out = score_ai
        else:
            if score_ai is None and ai_blend > 0.0:
                # no neutral blend: an unassessed name cannot borrow a score
                incomplete.append(IncompleteRow(ticker, tuple(flags_row + ["AI_MISSING_FOR_BLEND"])))
                continue
            base = score_ai if score_ai is not None else 0.0
            total = (1.0 - ai_blend) * score.score_quant + ai_blend * base
            score_ai_out = score_ai
        evidence = assessment.evidence_doc_ids if assessment else ()
        row = RankingRow(
            rank=0, ticker=ticker, name=names.get(ticker, ticker),
            score_quant=score.score_quant, score_af_v2=score.score_af_v2 or score.score_quant,
            score_ai=score_ai_out, score_total=round(total, 6),
            flags=tuple(flags_row), evidence=tuple(evidence),
        )
        # deterministic tie-break: total desc, quant desc, ticker asc
        rows.append((-row.score_total, -row.score_quant, ticker, row))
    rows.sort(key=lambda item: (item[0], item[1], item[2]))
    ranked = tuple(
        RankingRow(rank=i + 1, ticker=r.ticker, name=r.name, score_quant=r.score_quant,
                   score_af_v2=r.score_af_v2, score_ai=r.score_ai, score_total=r.score_total,
                   flags=r.flags, evidence=r.evidence)
        for i, (_, _, _, r) in enumerate(rows)
    )
    incomplete.sort(key=lambda r: r.ticker)
    return RankingSnapshot(
        as_of=as_of, mode=mode, rule_version=rule_version,
        universe_label=universe_label, universe_fingerprint=universe_fingerprint,
        rows=ranked, incomplete=tuple(incomplete), block_weights=weights,
        ai_blend=ai_blend, flags=tuple(run_flags),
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
