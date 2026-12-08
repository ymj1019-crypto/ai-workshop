"""``b2`` 입력 산출 — 계약·주주환원·신규사업의 **원값**과 도입 게이트.

AF-G0 2순위 구현(무극이 설계 §3.1·§3.4·§3.4.2). 이 모듈은 점수를 만들지 않는다.
백분위(``neu``)는 단면(cross-section) 함수라서 연구 계층(`research/`)이 하고,
여기서는 **PIT 창 안의 사실로부터 낼 수 있는 원값**과 **적용 가능 여부**만 낸다.

핵심 규칙

* ``c_ratio = (Σ신규계약 − Σ해지계약) / rev_TTM`` — 해지를 빼고, **음수를 0으로
  자르지 않는다**(순취소라는 사실이다).
* ``c_size = max(계약금액) / rev_TTM``.
* ``shareholder_return = 0.6·neu(tshare) + 0.4·neu(burn)`` — ``AF-S09`` 식 그대로.
  여기서는 ``tshare``·``burn`` 원값을 낸다.
* ``new_business = min(1, 1.0·L1 + 0.3·L0·(1−L1) + 0.2·L2)``.
* **도입 최소선**: 계약만(12/25=48%)에서 켜면 유니버스 전원이
  ``SCORE_INCOMPLETE:b2``가 된다. 계약+주주환원(**19/25=76%**)에서만 켠다.
  켜는 실행은 새 원장 ``af-v3``이고 ``WEIGHT_RENORM``이 없다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .dart_facts import dedupe_buybacks, sum_contracts
from .dart_fin import TTMResult

__all__ = [
    "B2_SUBFACTOR_WEIGHTS",
    "B2_INTERNAL_TOTAL",
    "B2_INTRO_MIN_RATIO",
    "B2_INTRO_MIN_WEIGHT",
    "SMALL_CONTRACT_RATIO",
    "NEW_SEGMENT_SHARE",
    "B2Readiness",
    "SubfactorState",
    "B2Raw",
    "B2Inputs",
    "b2_introduction_status",
    "b2_subfactor_states",
    "b2_block_score",
    "compute_b2_raw",
    "shareholder_return_raw",
    "new_business_value",
]

#: 내부 배점(합 25) — `research/alpha_finder/scoring.py`의 값과 같아야 한다.
B2_SUBFACTOR_WEIGHTS: Mapping[str, float] = {
    "c_ratio": 8.0,
    "shareholder_return": 7.0,
    "new_business": 6.0,
    "c_size": 4.0,
}
B2_INTERNAL_TOTAL = sum(B2_SUBFACTOR_WEIGHTS.values())

#: 블록 성립 문턱(적용 가능 배점의 70%). 결과를 본 뒤 조정하지 않는다.
B2_INTRO_MIN_RATIO = 0.70
B2_INTRO_MIN_WEIGHT = B2_INTRO_MIN_RATIO * B2_INTERNAL_TOTAL  # 17.5

#: 소액 필터(자기자본 대비 5%, 없으면 시총 5%).
SMALL_CONTRACT_RATIO = 0.05
#: 신규 부문 매출이 총매출의 5% 이상이면 L2.
NEW_SEGMENT_SHARE = 0.05

CONTRACT_WINDOW_DAYS = 365

#: 적용 불가(분모 제외) 사유 — 값이 없다고 0을 넣지 않는다.
_NOT_APPLICABLE = ("NA:NO_REV", "NA:FIN_HOLDING", "NA:NO_EQUITY_MARCAP", "NA:NO_SHARES", "NA:NO_CORP_CODE")


@dataclass(frozen=True)
class B2Readiness:
    """``b2``를 켜도 되는가 + 켤 때의 원장 규칙."""

    available: Tuple[str, ...]
    weight: float
    ratio: float
    allowed: bool
    rule_version: str
    absent_blocks: Tuple[str, ...]
    flags: Tuple[str, ...]

    def explain(self) -> str:
        names = ", ".join(self.available) or "없음"
        verdict = "도입 가능" if self.allowed else "켜면 안 된다"
        return (
            f"b2 준비 {self.weight:.0f}/{B2_INTERNAL_TOTAL:.0f} = {self.ratio:.0%} "
            f"(문턱 {B2_INTRO_MIN_RATIO:.0%}) · {names} · {verdict}"
        )


def b2_introduction_status(available_subfactors: Iterable[str]) -> B2Readiness:
    """산출 가능한 서브팩터로 ``b2`` 도입 가능 여부를 판정한다.

    켜기 전에는 ``absent_blocks=("b2",)`` + ``WEIGHT_RENORM:b2``를 **유지**한다.
    계약만(12/25) 상태에서 켜면 블록 성립 규칙(70%) 때문에 전 종목이 순위에서
    사라지므로, 그 실행을 코드가 거부하도록 게이트를 여기에 둔다.
    """

    unknown = sorted(set(available_subfactors) - set(B2_SUBFACTOR_WEIGHTS))
    if unknown:
        raise ValueError(f"알 수 없는 b2 서브팩터: {unknown}")
    available = tuple(sorted(set(available_subfactors), key=lambda n: -B2_SUBFACTOR_WEIGHTS[n]))
    weight = sum(B2_SUBFACTOR_WEIGHTS[name] for name in available)
    ratio = weight / B2_INTERNAL_TOTAL
    allowed = weight >= B2_INTRO_MIN_WEIGHT
    if allowed:
        return B2Readiness(
            available=available, weight=weight, ratio=ratio, allowed=True,
            rule_version="af-v3", absent_blocks=(), flags=("B2_ON",),
        )
    return B2Readiness(
        available=available, weight=weight, ratio=ratio, allowed=False,
        rule_version="af-v2", absent_blocks=("b2",), flags=("WEIGHT_RENORM:b2",),
    )


@dataclass(frozen=True)
class SubfactorState:
    """서브팩터 하나의 적용 가능성·측정 여부. ``block`` 계산의 입력이다."""

    name: str
    weight: float
    applicable: bool
    present: bool
    na: str = ""
    value: Optional[float] = None
    flags: Tuple[str, ...] = ()


def b2_subfactor_states(raw: "B2Raw") -> Dict[str, SubfactorState]:
    """``B2Raw`` → 서브팩터 4개 상태. ``NA:NO_NOBODY``는 값 0으로 **적용**된다."""

    def state(name: str, na: str, value: Optional[float], *, extra: Tuple[str, ...] = ()) -> SubfactorState:
        applicable = na not in _NOT_APPLICABLE
        present = applicable and na != "NA:PENDING" and value is not None
        weight = B2_SUBFACTOR_WEIGHTS[name]
        if na in ("NA:NO_NOBODY",) and value is None:
            value = 0.0
            present = applicable
        return SubfactorState(
            name=name, weight=weight, applicable=applicable,
            present=present, na=na, value=value, flags=extra,
        )

    return {
        "c_ratio": state("c_ratio", raw.na.get("c_ratio", ""), raw.c_ratio),
        "c_size": state("c_size", raw.na.get("c_size", ""), raw.c_size),
        "shareholder_return": state(
            "shareholder_return", raw.na.get("shareholder_return", ""), raw.shareholder_return_raw,
        ),
        "new_business": state("new_business", raw.na.get("new_business", ""), raw.new_business),
    }


def b2_block_score(
    percentiles: Mapping[str, Optional[float]],
    states: Mapping[str, SubfactorState],
    *,
    min_share: float = B2_INTRO_MIN_RATIO,
) -> Tuple[Optional[float], Tuple[str, ...]]:
    """서브팩터 백분위(0~1) → ``b2`` 블록 점수(0~1). 성립률 < 70%면 ``None``.

    ``percentiles``에 없는 서브팩터는 **적용 불가**로 본다. 키가 있는데 ``None``
    이면 적용 가능하지만 미측정이라 70% 계산에서 분모에 들어간다.
    """

    applicable = [s for s in states.values() if s.applicable and s.name in percentiles]
    if not applicable:
        return None, ("BLOCK_ABSENT:b2",)
    w_applicable = sum(s.weight for s in applicable)
    present = [s for s in applicable if percentiles[s.name] is not None]
    w_present = sum(s.weight for s in present)
    share = (w_present / w_applicable) if w_applicable else 0.0
    flags: List[str] = []
    if share < min_share:
        flags.extend(["SCORE_INCOMPLETE:b2", f"BLOCK_SHARE:b2={share:.2f}"])
        for s in applicable:
            if s.na:
                flags.append(f"{s.name}:{s.na}")
        return None, tuple(dict.fromkeys(flags))
    score = sum(s.weight * float(percentiles[s.name]) for s in present) / w_present
    if len(present) == 1:
        flags.append("NARROW_BLOCK:b2")
    return score, tuple(flags)


# ---------------------------------------------------------------------------
# 원값 산출
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class B2Inputs:
    """``b2`` 원값을 내는 데 필요한 PIT 입력. 없는 값은 ``None``이다."""

    ticker: str
    as_of: datetime
    facts: Sequence[Mapping[str, str]]
    available_by_rcept: Mapping[str, datetime]
    rev_ttm: Optional[TTMResult] = None
    equity: Optional[float] = None
    marcap: Optional[float] = None
    shares_outstanding: Optional[float] = None
    current_segments: Optional[Mapping[str, float]] = None
    previous_segments: Optional[Mapping[str, float]] = None
    is_financial_or_holding: bool = False
    has_corp_code: bool = True


@dataclass(frozen=True)
class B2Raw:
    """서브팩터 원값과 사유 코드. 백분위는 연구 계층이 만든다."""

    ticker: str
    as_of: datetime
    rev_ttm: Optional[float] = None
    contract_sum: Optional[float] = None
    max_contract: Optional[float] = None
    c_ratio: Optional[float] = None
    c_size: Optional[float] = None
    dividends: Optional[float] = None
    buyback_amount: Optional[float] = None
    cancel_amount: Optional[float] = None
    burned_shares: Optional[float] = None
    tshare: Optional[float] = None
    burn: Optional[float] = None
    shareholder_return_raw: Optional[float] = None
    l0: int = 0
    l1: Optional[int] = None
    l2: Optional[int] = None
    new_business: Optional[float] = None
    na: Mapping[str, str] = field(default_factory=dict)
    flags: Tuple[str, ...] = field(default_factory=tuple)
    audit: Mapping[str, object] = field(default_factory=dict)

    def payload(self) -> dict:
        return {
            "ticker": self.ticker,
            "as_of": self.as_of.isoformat(),
            "rev_ttm": self.rev_ttm,
            "c_ratio": self.c_ratio,
            "c_size": self.c_size,
            "tshare": self.tshare,
            "burn": self.burn,
            "l0": self.l0,
            "l1": self.l1,
            "l2": self.l2,
            "new_business": self.new_business,
            "na": dict(self.na),
            "flags": list(self.flags),
            "audit": dict(self.audit),
        }


def _amount(fact: Mapping[str, str]) -> Optional[float]:
    text = str(fact.get("amount", "") or "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _in_window(
    fact: Mapping[str, str],
    available_by_rcept: Mapping[str, datetime],
    lo: datetime,
    hi: datetime,
) -> bool:
    moment = available_by_rcept.get(str(fact.get("rcept_no", "")))
    return moment is not None and lo < moment <= hi


def _sum_amount(
    facts: Sequence[Mapping[str, str]],
    fact_type: str,
    available_by_rcept: Mapping[str, datetime],
    lo: datetime,
    hi: datetime,
) -> Tuple[float, int]:
    total = 0.0
    count = 0
    for fact in facts:
        if str(fact.get("fact_type", "")) != fact_type:
            continue
        if not _in_window(fact, available_by_rcept, lo, hi):
            continue
        value = _amount(fact)
        if value is None:
            continue
        total += value
        count += 1
    return total, count


def _sum_shares(
    facts: Sequence[Mapping[str, str]],
    fact_type: str,
    available_by_rcept: Mapping[str, datetime],
    lo: datetime,
    hi: datetime,
) -> Tuple[float, int]:
    total = 0.0
    count = 0
    for fact in facts:
        if str(fact.get("fact_type", "")) != fact_type:
            continue
        if not _in_window(fact, available_by_rcept, lo, hi):
            continue
        text = str(fact.get("shares", "") or "").strip()
        if not text:
            continue
        try:
            total += float(text)
            count += 1
        except ValueError:
            continue
    return total, count


def shareholder_return_raw(
    tshare: Optional[float],
    burn: Optional[float],
    *,
    tshare_available: bool = True,
    burn_available: bool = True,
) -> Tuple[Optional[float], Tuple[str, ...]]:
    """``0.6·tshare + 0.4·burn``. 한쪽만 적용 가능하면 그쪽만 쓰고 플래그를 남긴다.

    여기 값은 업종중립 백분위(``neu``)가 아니라 **원값**이다. 백분위를 섞는 것은
    연구 계층이며, 가중 0.6/0.4는 ``AF-S09`` 식 그대로다.
    """

    flags: List[str] = []
    parts: List[Tuple[float, float]] = []
    if tshare_available and tshare is not None:
        parts.append((0.6, float(tshare)))
    elif not tshare_available:
        flags.append("TSHARE_NOT_APPLICABLE")
    if burn_available and burn is not None:
        parts.append((0.4, float(burn)))
    elif not burn_available:
        flags.append("SHAREHOLDER_RETURN_BURN_ONLY" if parts else "BURN_NOT_APPLICABLE")
    if not parts:
        return None, tuple(flags)
    total_weight = sum(w for w, _ in parts)
    if total_weight <= 0:
        return None, tuple(flags)
    if len(parts) == 1:
        flags.append("SHAREHOLDER_RETURN_SINGLE_COMPONENT")
    return sum(w * v for w, v in parts) / total_weight, tuple(dict.fromkeys(flags))


def new_business_value(
    l0: int,
    l1: Optional[int],
    l2: Optional[int],
) -> Optional[float]:
    """``min(1, 1.0·L1 + 0.3·L0·(1−L1) + 0.2·L2)``.

    ``L1``이 정의되지 않으면(부문 매출 없음) ``L1=0``으로 두고 ``0.3·L0``만 쓴다.
    """

    if l1 is None and l2 is None and l0 == 0:
        return None
    base = 1.0 * (l1 or 0) + 0.3 * l0 * (1 - (l1 or 0)) + 0.2 * (l2 or 0)
    return min(1.0, base)


def compute_b2_raw(inputs: B2Inputs) -> B2Raw:
    """PIT 창 안의 fact·재무로 ``b2`` 원값을 낸다(점수 아님)."""

    t = inputs.as_of
    if t.tzinfo is None:
        raise ValueError("as_of는 timezone-aware 여야 한다")
    hi = t
    lo = t - timedelta(days=CONTRACT_WINDOW_DAYS)
    na: Dict[str, str] = {}
    flags: List[str] = []
    audit: Dict[str, object] = {}

    rev = inputs.rev_ttm
    rev_value = None
    if rev is None:
        na["c_ratio"] = "NA:NO_REV"
        na["c_size"] = "NA:NO_REV"
    elif not rev.is_available:
        na["c_ratio"] = "NA:NO_REV"
        na["c_size"] = "NA:NO_REV"
        flags.extend(rev.flags)
    else:
        rev_value = rev.value
        if rev.mismatch:
            flags.append("TTM_MISMATCH")

    if not inputs.has_corp_code:
        na["c_ratio"] = "NA:NO_CORP_CODE"
        na["c_size"] = "NA:NO_CORP_CODE"
        na["shareholder_return"] = "NA:NO_CORP_CODE"
        na["new_business"] = "NA:NO_CORP_CODE"

    # -- 계약 ----------------------------------------------------------
    contract_sum = max_contract = c_ratio = c_size = None
    if "c_ratio" not in na:
        if inputs.is_financial_or_holding:
            na["c_ratio"] = "NA:FIN_HOLDING"
            na["c_size"] = "NA:FIN_HOLDING"
            flags.append("FIN_HOLDING")
        else:
            total, contract_audit = sum_contracts(
                inputs.facts,
                start_exclusive=lo.date(),
                end_inclusive=hi.date(),
                available_by_rcept=inputs.available_by_rcept,
                equity_by_ticker={inputs.ticker: inputs.equity},
                marcap_by_ticker={inputs.ticker: inputs.marcap},
                small_filter_ratio=SMALL_CONTRACT_RATIO,
            )
            audit["contracts"] = contract_audit
            for flag in contract_audit.get("flags", ()):  # type: ignore[union-attr]
                if flag not in flags:
                    flags.append(flag)
            if "NA:NO_EQUITY_MARCAP" in flags:
                na["c_ratio"] = "NA:NO_EQUITY_MARCAP"
                na["c_size"] = "NA:NO_EQUITY_MARCAP"
            elif contract_audit.get("used") == 0 and contract_audit.get("pending"):
                na["c_ratio"] = "NA:PENDING"
                na["c_size"] = "NA:PENDING"
            elif contract_audit.get("used") == 0 and contract_audit.get("unparsed"):
                na["c_ratio"] = "NA:PENDING"
                na["c_size"] = "NA:PENDING"
                flags.append("CONTRACT_UNPARSED")
            else:
                contract_sum = total
                c_ratio = total / rev_value if rev_value else None
                amounts = [
                    abs(_amount(f) or 0.0)
                    for f in inputs.facts
                    if str(f.get("fact_type", "")) == "CONTRACT_NEW"
                    and _in_window(f, inputs.available_by_rcept, lo, hi)
                    and _amount(f) is not None
                ]
                threshold_basis = inputs.equity if inputs.equity and inputs.equity > 0 else inputs.marcap
                threshold = (
                    SMALL_CONTRACT_RATIO * threshold_basis
                    if threshold_basis and threshold_basis > 0 else 0.0
                )
                filtered = [a for a in amounts if a >= threshold]
                max_contract = max(filtered) if filtered else 0.0
                c_size = max_contract / rev_value if rev_value else None
                if contract_audit.get("used") == 0:
                    na.setdefault("c_ratio", "NA:NO_NOBODY")
                    na.setdefault("c_size", "NA:NO_NOBODY")
                    c_ratio = 0.0
                    c_size = 0.0

    # -- 주주환원 ------------------------------------------------------
    dividends, dividend_count = _sum_amount(inputs.facts, "DIVIDEND", inputs.available_by_rcept, lo, hi)
    cancel_amount, _ = _sum_amount(inputs.facts, "SHARE_CANCEL", inputs.available_by_rcept, lo, hi)
    buyback_facts = [f for f in inputs.facts
                     if str(f.get("fact_type", "")).startswith("BUYBACK")
                     and _in_window(f, inputs.available_by_rcept, lo, hi)]
    buyback_facts, buyback_flags = dedupe_buybacks(buyback_facts)
    for flag in buyback_flags:
        if flag not in flags:
            flags.append(flag)
    buyback_amount = 0.0
    for fact in buyback_facts:
        value = _amount(fact)
        if value is not None:
            buyback_amount += value
    burned_shares, burn_count = _sum_shares(inputs.facts, "SHARE_CANCEL", inputs.available_by_rcept, lo, hi)

    tshare = burn = None
    shareholder_return = None
    if "shareholder_return" not in na:
        if inputs.marcap and inputs.marcap > 0:
            tshare = (dividends + cancel_amount + buyback_amount) / inputs.marcap
        else:
            na["shareholder_return"] = "NA:NO_EQUITY_MARCAP"
        burn_available = bool(inputs.shares_outstanding and inputs.shares_outstanding > 0)
        if burn_available:
            burn = burned_shares / float(inputs.shares_outstanding)  # type: ignore[arg-type]
        else:
            na.setdefault("shareholder_return", "NA:NO_SHARES")
            flags.append("BURN_NOT_APPLICABLE")
        if tshare is not None:
            shareholder_return, sr_flags = shareholder_return_raw(
                tshare, burn, tshare_available=True, burn_available=burn_available
            )
            flags.extend(sr_flags)
        elif burn is not None:
            shareholder_return, sr_flags = shareholder_return_raw(
                None, burn, tshare_available=False, burn_available=True
            )
            flags.extend(sr_flags)
        if dividend_count == 0 and cancel_amount == 0 and buyback_amount == 0:
            # 공시가 없다는 사실 자체가 값 0이다(NA:NO_NOBODY).
            na["shareholder_return"] = "NA:NO_NOBODY"
            shareholder_return = 0.0

    # -- 신규사업 ------------------------------------------------------
    facility_sum, facility_count = _sum_amount(inputs.facts, "FACILITY", inputs.available_by_rcept, lo, hi)
    stake_sum, stake_count = _sum_amount(inputs.facts, "STAKE_INVEST", inputs.available_by_rcept, lo, hi)
    l0 = 1 if (facility_count or stake_count) else 0
    l1: Optional[int] = None
    l2: Optional[int] = None
    if inputs.current_segments is not None:
        current = {str(k): float(v) for k, v in inputs.current_segments.items()}
        previous = {str(k): float(v) for k, v in (inputs.previous_segments or {}).items()}
        if current:
            new_names = sorted(set(current) - set(previous)) if previous else sorted(current)
            l1 = 1 if new_names else 0
            total_rev = sum(current.values())
            if total_rev > 0 and new_names:
                l2 = 1 if (sum(current[n] for n in new_names) / total_rev) >= NEW_SEGMENT_SHARE else 0
            else:
                l2 = 0
            audit["new_segments"] = new_names
        else:
            na["new_business"] = "NA:NO_SEGMENT"
            flags.append("NA:NO_SEGMENT")
    else:
        if "new_business" not in na:
            na["new_business"] = "NA:NO_SEGMENT"
            flags.append("NA:NO_SEGMENT")

    new_business = new_business_value(l0, l1, l2)
    if "new_business" in na and na["new_business"] == "NA:NO_SEGMENT" and new_business is None:
        new_business = None
    if new_business is None and "new_business" not in na:
        na["new_business"] = "NA:NO_NOBODY"
        new_business = 0.0

    audit.update({"dividend_count": dividend_count, "burn_count": burn_count})

    return B2Raw(
        ticker=inputs.ticker,
        as_of=t,
        rev_ttm=rev_value,
        contract_sum=contract_sum,
        max_contract=max_contract,
        c_ratio=c_ratio,
        c_size=c_size,
        dividends=dividends,
        buyback_amount=buyback_amount,
        cancel_amount=cancel_amount,
        burned_shares=burned_shares,
        tshare=tshare,
        burn=burn,
        shareholder_return_raw=shareholder_return,
        l0=l0,
        l1=l1,
        l2=l2,
        new_business=new_business,
        na=dict(na),
        flags=tuple(dict.fromkeys(flags)),
        audit=audit,
    )
