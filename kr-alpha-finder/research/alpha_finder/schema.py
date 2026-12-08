"""KR Alpha Finder — record schema and the 8-field data-integrity contract.

Every record that can reach a ranking must carry the eight fields below. The
contract is enforced in one place (``validate``) so a loader cannot quietly
skip a field that a later module depends on.

The eight fields (Korean name in the design report, field name here):

  1 종목코드            ``ticker``              str, ``\\d{6}`` or a namespaced
                                                entity id (``SEC:...``, ``IND:...``)
  2 데이터 기준일        ``data_date``           date — the period the value describes
  3 실제 공시일          ``published_at``        date — the filing/publication date
  4 정보 이용 가능 시각  ``as_of``               tz-aware datetime (KST) — when a
                                                decision made at that instant could
                                                legitimately have used the value
  5 원본 출처            ``source``              str, ``PREFIX:payload``
  6 최초 수집일          ``first_collected_at``  tz-aware datetime >= ``as_of``
  7 정정·수정 이력       ``revisions``           tuple[Revision, ...], append-only
  8 분석 모델 버전       ``model_version``       str, non-empty

Why ``as_of`` is not ``published_at``: a DART filing published at 18:00 on a
Friday was not usable by a close-of-day run that same Friday, and a restated
statement published later must not rewrite what was known earlier. Backtests
query ``PitStore.as_of(t)`` and never touch a raw table.

Record versions: a correction does not mutate a record. ``corrected()`` builds a
new version that ``supersedes`` the old one and appends a ``Revision``. The
store refuses versions that rewrite earlier history (see ``pit.py``).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from enum import Enum
from typing import Any, ClassVar, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# constants
# ---------------------------------------------------------------------------

KST = timezone(timedelta(hours=9))

TICKER_RE = re.compile(r"^(?:\d{6}|(?:SEC|IND|MKT):[A-Z0-9_]+)$")

SOURCE_PREFIXES: Tuple[str, ...] = (
    "DART", "KRX", "KIND", "FSS", "BOK", "KOSIS", "CUSTOMS",
    "BROKER", "IR", "MANUAL", "DERIVED", "FIXTURE", "AI",
)

# A model version of "unknown" is the same as no version at all: the field
# exists so a score can be attributed to the code that produced it.
INVALID_MODEL_VERSIONS = {"", "unknown", "none", "null", "n/a", "tbd", "-", "0"}

FISCAL_BASES = ("CONSOLIDATED", "SEPARATE")

_SECURITY_TYPES = ("COMMON", "PREFERRED", "REIT", "SPAC", "ETF", "ETN", "OTHER")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def canonical_json(obj: Any) -> str:
    """Deterministic JSON: sorted keys, compact, floats rounded to 8 decimals.

    Floats are rounded so that a 1e-15 difference in an intermediate sum cannot
    change a snapshot hash (which would make the invariance test flaky rather
    than honest).
    """
    return json.dumps(
        _normalise(obj),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def sha256_hex(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def _normalise(obj: Any) -> Any:
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            raise ValueError("NaN/Inf cannot be hashed")
        return round(obj, 8)
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, Mapping):
        return {str(k): _normalise(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_normalise(v) for v in obj]
    if isinstance(obj, (set, frozenset)):
        return sorted(_normalise(v) for v in obj)
    if isinstance(obj, (str, int, bool)) or obj is None:
        return obj
    return str(obj)


def is_aware(ts: datetime) -> bool:
    return isinstance(ts, datetime) and ts.tzinfo is not None and ts.utcoffset() is not None


# ---------------------------------------------------------------------------
# violations / errors
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Violation:
    field: str
    code: str
    detail: str

    def __str__(self) -> str:  # pragma: no cover - formatting only
        return f"[{self.code}] {self.field}: {self.detail}"


class SchemaError(ValueError):
    def __init__(self, subject: str, violations: Sequence[Violation]):
        self.subject = subject
        self.violations = tuple(violations)
        lines = [f"{subject}: {len(self.violations)} violation(s)"]
        lines += [f"  - {v}" for v in self.violations]
        super().__init__("\n".join(lines))


# ---------------------------------------------------------------------------
# revision
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Revision:
    """One correction event, appended to a record's history.

    ``seq`` starts at 1. ``changes`` holds ``(field, old_value, new_value)``
    triples. Values are kept verbatim (JSON-safe) so the report can show what a
    number was before the restatement, not only what it is now.
    """

    seq: int
    published_at: date
    as_of: datetime
    source: str
    reason: str
    changes: Tuple[Tuple[str, Any, Any], ...] = ()

    def payload(self) -> dict:
        return {
            "seq": self.seq,
            "published_at": self.published_at,
            "as_of": self.as_of,
            "source": self.source,
            "reason": self.reason,
            "changes": [list(c) for c in self.changes],
        }


# ---------------------------------------------------------------------------
# base record
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PitRecord:
    """Common 8-field envelope. Subclasses add table-specific columns."""

    ticker: str
    data_date: date
    published_at: date
    as_of: datetime
    source: str
    first_collected_at: datetime
    revisions: Tuple[Revision, ...] = field(default=())
    model_version: str = ""
    supersedes: Optional[str] = None

    TABLE: ClassVar[str] = "base"

    # ---- identity -------------------------------------------------------
    def key(self) -> Tuple[str, ...]:
        return (self.ticker, self.data_date.isoformat(), self.published_at.isoformat())

    @property
    def revision_seq(self) -> int:
        return len(self.revisions)

    @property
    def record_id(self) -> str:
        ident = [self.TABLE, *self.key(), self.revision_seq]
        return hashlib.sha256(canonical_json(ident).encode("utf-8")).hexdigest()[:16]

    # ---- correction -----------------------------------------------------
    def corrected(
        self,
        *,
        published_at: date,
        as_of: datetime,
        source: str,
        reason: str,
        changes: Sequence[Tuple[str, Any, Any]] = (),
        model_version: Optional[str] = None,
        **updates: Any,
    ) -> "PitRecord":
        """Return a new version. ``self`` is never mutated (append-only)."""
        revision = Revision(
            seq=self.revision_seq + 1,
            published_at=published_at,
            as_of=as_of,
            source=source,
            reason=reason,
            changes=tuple(tuple(c) for c in changes),
        )
        return replace(
            self,
            published_at=published_at,
            as_of=as_of,
            # a new version is first collected when it becomes available
            first_collected_at=as_of,
            source=source,
            revisions=self.revisions + (revision,),
            supersedes=self.record_id,
            model_version=(model_version if model_version is not None else self.model_version),
            **updates,
        )

    # ---- serialisation --------------------------------------------------
    def _extra(self) -> Dict[str, Any]:
        return {}

    def payload(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "table": self.TABLE,
            "ticker": self.ticker,
            "data_date": self.data_date,
            "published_at": self.published_at,
            "as_of": self.as_of,
            "source": self.source,
            "first_collected_at": self.first_collected_at,
            "revisions": [r.payload() for r in self.revisions],
            "model_version": self.model_version,
            "supersedes": self.supersedes,
            "record_id": self.record_id,
        }
        out.update(self._extra())
        return out

    # ---- validation -----------------------------------------------------
    def _extra_violations(self) -> List[Violation]:
        return []

    def violations(self) -> List[Violation]:
        v: List[Violation] = []

        # field 1: ticker
        if not isinstance(self.ticker, str) or not TICKER_RE.match(self.ticker):
            v.append(Violation("ticker", "BAD_TICKER", f"{self.ticker!r} is not 6 digits or a namespaced id"))

        # fields 2-4: dates and the availability instant
        for name in ("data_date", "published_at"):
            value = getattr(self, name)
            if not isinstance(value, date) or isinstance(value, datetime):
                v.append(Violation(name, "BAD_TYPE", f"{type(value).__name__}, expected date"))
        if not is_aware(self.as_of):
            v.append(Violation("as_of", "NAIVE_DATETIME", "as_of must be timezone-aware (KST)"))
        if not is_aware(self.first_collected_at):
            v.append(Violation("first_collected_at", "NAIVE_DATETIME",
                               "first_collected_at must be timezone-aware (KST)"))

        if isinstance(self.data_date, date) and isinstance(self.published_at, date):
            if self.published_at < self.data_date:
                v.append(Violation("published_at", "ORDER",
                                   "published_at earlier than data_date"))
            if is_aware(self.as_of) and self.as_of.date() < self.published_at:
                v.append(Violation("as_of", "ORDER",
                                   "as_of earlier than published_at (value not knowable yet)"))

        # field 5: source
        if not isinstance(self.source, str) or ":" not in self.source:
            v.append(Violation("source", "BAD_SOURCE", "expected 'PREFIX:payload'"))
        else:
            prefix = self.source.split(":", 1)[0]
            if prefix not in SOURCE_PREFIXES:
                v.append(Violation("source", "UNKNOWN_SOURCE", f"prefix {prefix!r} not registered"))

        # field 6: first collection
        if is_aware(self.as_of) and is_aware(self.first_collected_at):
            if self.first_collected_at < self.as_of:
                v.append(Violation("first_collected_at", "ORDER",
                                   "first_collected_at earlier than as_of"))

        # field 7: revisions, append-only and monotone
        if not isinstance(self.revisions, tuple):
            v.append(Violation("revisions", "BAD_TYPE", "revisions must be a tuple"))
        else:
            prev_as_of: Optional[datetime] = None
            for i, rev in enumerate(self.revisions):
                if not isinstance(rev, Revision):
                    v.append(Violation(f"revisions[{i}]", "BAD_TYPE", "not a Revision"))
                    continue
                if rev.seq != i + 1:
                    v.append(Violation(f"revisions[{i}].seq", "SEQ_GAP",
                                       f"expected {i + 1}, got {rev.seq}"))
                if not is_aware(rev.as_of):
                    v.append(Violation(f"revisions[{i}].as_of", "NAIVE_DATETIME", "must be aware"))
                elif isinstance(self.data_date, date) and rev.published_at < self.data_date:
                    v.append(Violation(f"revisions[{i}].published_at", "ORDER",
                                       "revision published before the period it corrects"))
                if i > 0 and isinstance(self.revisions[i - 1].published_at, date) \
                        and rev.published_at < self.revisions[i - 1].published_at:
                    v.append(Violation(f"revisions[{i}].published_at", "ORDER",
                                       "revisions must be non-decreasing in publication date"))
                if prev_as_of is not None and is_aware(rev.as_of) and rev.as_of < prev_as_of:
                    v.append(Violation(f"revisions[{i}].as_of", "ORDER",
                                       "revision as_of went backwards"))
                if is_aware(rev.as_of):
                    prev_as_of = rev.as_of

        # field 8: model version
        if not isinstance(self.model_version, str) or self.model_version.strip().lower() in INVALID_MODEL_VERSIONS:
            v.append(Violation("model_version", "MISSING_MODEL_VERSION",
                               "every record must name the model/rule version that produced it"))

        v.extend(self._extra_violations())
        return v


def validate(record: PitRecord) -> List[Violation]:
    return record.violations()


def require_valid(record: PitRecord, subject: str = "") -> PitRecord:
    problems = validate(record)
    if problems:
        raise SchemaError(subject or f"{record.TABLE}@{record.ticker}", problems)
    return record


def require_valid_all(records: Iterable[PitRecord]) -> None:
    for rec in records:
        require_valid(rec)


# ---------------------------------------------------------------------------
# concrete tables
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ListingRecord(PitRecord):
    """One row per security per snapshot of the listing master."""

    name: str = ""
    market: str = "KOSPI"                    # KOSPI | KOSDAQ | KONEX
    listing_date: Optional[date] = None
    delisting_date: Optional[date] = None
    admin_flag: bool = False                 # 관리종목 window flag
    admin_known: bool = True                 # False -> 관리·경고·정지 이력 확보 안 됨 (G0 #1)
    trading_halt: bool = False               # 거래정지 flag
    security_type: str = "COMMON"            # COMMON | PREFERRED | REIT | SPAC | ETF | ETN
    sector: Optional[str] = None             # None -> 시점별 섹터 태그 결측 (G0 #2)

    TABLE: ClassVar[str] = "listing"

    def key(self) -> Tuple[str, ...]:
        return (self.ticker, self.data_date.isoformat())

    def _extra(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "market": self.market,
            "listing_date": self.listing_date,
            "delisting_date": self.delisting_date,
            "admin_flag": self.admin_flag,
            "admin_known": self.admin_known,
            "trading_halt": self.trading_halt,
            "security_type": self.security_type,
            "sector": self.sector,
        }

    def _extra_violations(self) -> List[Violation]:
        v: List[Violation] = []
        if self.security_type not in _SECURITY_TYPES:
            v.append(Violation("security_type", "BAD_ENUM", f"{self.security_type!r}"))
        if self.market not in ("KOSPI", "KOSDAQ", "KONEX"):
            v.append(Violation("market", "BAD_ENUM", f"{self.market!r}"))
        if self.listing_date and self.delisting_date and self.delisting_date < self.listing_date:
            v.append(Violation("delisting_date", "ORDER", "delisting before listing"))
        return v


@dataclass(frozen=True)
class PriceBar(PitRecord):
    """Raw (unadjusted) daily bar. ``as_of`` is the session close, 15:30 KST."""

    close: float = 0.0
    volume: int = 0
    amount: float = 0.0                      # traded value, KRW
    market: str = "KOSPI"
    adj_factor: float = 1.0                  # cumulative split/rights factor, 1.0 = none
    valid_bar: bool = True                   # OHLC 정합·거래량>0 (무극이 §2.3 유효봉)

    TABLE: ClassVar[str] = "price"

    def key(self) -> Tuple[str, ...]:
        return (self.ticker, self.data_date.isoformat())

    def _extra(self) -> Dict[str, Any]:
        return {
            "close": self.close,
            "volume": self.volume,
            "amount": self.amount,
            "market": self.market,
            "adj_factor": self.adj_factor,
            "valid_bar": self.valid_bar,
        }

    def _extra_violations(self) -> List[Violation]:
        v: List[Violation] = []
        if self.close <= 0:
            v.append(Violation("close", "BAD_PRICE", "close must be > 0"))
        if self.volume < 0 or self.amount < 0:
            v.append(Violation("volume", "BAD_PRICE", "negative volume/amount"))
        if self.adj_factor <= 0:
            v.append(Violation("adj_factor", "BAD_PRICE", "adj_factor must be > 0"))
        return v

    @property
    def adj_close(self) -> float:
        return self.close * self.adj_factor


@dataclass(frozen=True)
class FundamentalRecord(PitRecord):
    """Normalised financial statement, one row per (ticker, fiscal end, basis)."""

    fiscal_basis: str = "CONSOLIDATED"       # 연결 | 별도
    currency: str = "KRW"
    shares_outstanding: Optional[int] = None
    accounts: Mapping[str, Optional[float]] = field(default_factory=dict)

    TABLE: ClassVar[str] = "fundamental"

    def key(self) -> Tuple[str, ...]:
        return (self.ticker, self.data_date.isoformat(), self.fiscal_basis)

    def _extra(self) -> Dict[str, Any]:
        return {
            "fiscal_basis": self.fiscal_basis,
            "currency": self.currency,
            "shares_outstanding": self.shares_outstanding,
            "accounts": dict(self.accounts),
        }

    def _extra_violations(self) -> List[Violation]:
        v: List[Violation] = []
        if self.fiscal_basis not in FISCAL_BASES:
            v.append(Violation("fiscal_basis", "BAD_ENUM", f"{self.fiscal_basis!r}"))
        if self.shares_outstanding is not None and self.shares_outstanding <= 0:
            v.append(Violation("shares_outstanding", "BAD_VALUE", "must be > 0"))
        if not isinstance(self.accounts, Mapping):
            v.append(Violation("accounts", "BAD_TYPE", "accounts must be a mapping"))
        return v


@dataclass(frozen=True)
class DisclosureRecord(PitRecord):
    """One DART/KIND filing. ``category`` is filled by the classifier module."""

    doc_id: str = ""
    title: str = ""
    url: str = ""
    category: str = "UNCLASSIFIED"
    polarity: int = 0                        # +1 긍정, -1 부정, 0 중립/미분류
    materiality: float = 0.0                 # 0..1, 계약금액/시총 등으로 산출

    TABLE: ClassVar[str] = "disclosure"

    def key(self) -> Tuple[str, ...]:
        return (self.ticker, self.doc_id or self.published_at.isoformat())

    def _extra(self) -> Dict[str, Any]:
        return {
            "doc_id": self.doc_id,
            "title": self.title,
            "url": self.url,
            "category": self.category,
            "polarity": self.polarity,
            "materiality": self.materiality,
        }

    def _extra_violations(self) -> List[Violation]:
        v: List[Violation] = []
        if self.polarity not in (-1, 0, 1):
            v.append(Violation("polarity", "BAD_ENUM", "expected -1, 0 or 1"))
        if not 0.0 <= self.materiality <= 1.0:
            v.append(Violation("materiality", "OUT_OF_RANGE", "expected 0..1"))
        return v


@dataclass(frozen=True)
class FlowRecord(PitRecord):
    """Investor-type net flows and liquidity for one session."""

    foreign_net: float = 0.0                 # KRW, + = net buy
    institution_net: float = 0.0
    retail_net: float = 0.0
    adv20_amount: Optional[float] = None     # 20-session average traded value

    TABLE: ClassVar[str] = "flow"

    def key(self) -> Tuple[str, ...]:
        return (self.ticker, self.data_date.isoformat())

    def _extra(self) -> Dict[str, Any]:
        return {
            "foreign_net": self.foreign_net,
            "institution_net": self.institution_net,
            "retail_net": self.retail_net,
            "adv20_amount": self.adv20_amount,
        }


@dataclass(frozen=True)
class IndustryRecord(PitRecord):
    """Industry / macro series. ``ticker`` is ``IND:<series>`` or ``SEC:<sector>``."""

    indicator: str = ""
    value: Optional[float] = None
    unit: str = ""
    unavailable: bool = False                # 데이터 없음 -> 수치 대신 상태로 전달

    TABLE: ClassVar[str] = "industry"

    def key(self) -> Tuple[str, ...]:
        return (self.ticker, self.data_date.isoformat(), self.indicator)

    def _extra(self) -> Dict[str, Any]:
        return {
            "indicator": self.indicator,
            "value": self.value,
            "unit": self.unit,
            "unavailable": self.unavailable,
        }

    def _extra_violations(self) -> List[Violation]:
        v: List[Violation] = []
        if not self.ticker.startswith(("IND:", "SEC:")):
            v.append(Violation("ticker", "BAD_TICKER", "industry rows use IND: or SEC: namespace"))
        if self.unavailable and self.value is not None:
            v.append(Violation("value", "CONFLICT", "unavailable=True must carry value=None"))
        if not self.unavailable and self.value is None:
            v.append(Violation("value", "MISSING", "value=None requires unavailable=True"))
        return v


@dataclass(frozen=True)
class AiAssessment(PitRecord):
    """AI 정성 평가 결과. 점수는 근거 공시 id와 함께 저장한다."""

    score_ai: float = 0.0                    # 0..100
    evidence_doc_ids: Tuple[str, ...] = ()
    rationale: str = ""
    human_reviewed: bool = False

    TABLE: ClassVar[str] = "ai_assessment"

    def key(self) -> Tuple[str, ...]:
        return (self.ticker, self.data_date.isoformat())

    def _extra(self) -> Dict[str, Any]:
        return {
            "score_ai": self.score_ai,
            "evidence_doc_ids": list(self.evidence_doc_ids),
            "rationale": self.rationale,
            "human_reviewed": self.human_reviewed,
        }

    def _extra_violations(self) -> List[Violation]:
        v: List[Violation] = []
        if not 0.0 <= self.score_ai <= 100.0:
            v.append(Violation("score_ai", "OUT_OF_RANGE", "expected 0..100"))
        if not self.evidence_doc_ids:
            v.append(Violation("evidence_doc_ids", "MISSING_EVIDENCE",
                               "AI score without a disclosure reference is not admissible"))
        return v


# ---------------------------------------------------------------------------
# 가치함정 코드 — 조이 §A.1 (결정 ③, 2026-12-08)
# ---------------------------------------------------------------------------
#
# `redteam_review.pattern_code`는 자유 문자열이 아니다. 9유형+보조 2개를 enum으로
# 고정하지 않으면 유형이 문서마다 흘어져 집계·백테스트가 불가능해진다.
# `VT_UNCLASSIFIED`는 "코드표에 없는 유형"을 남기는 **유일한** 예외값이다.

class VtPattern(str, Enum):
    LOW_PER_PERSIST = "VT01_LOW_PER_PERSIST"
    ONE_OFF_OP = "VT02_ONE_OFF_OP"
    REV_UP_CF_DOWN = "VT03_REV_UP_CF_DOWN"
    ORDER_UP_PROFIT_DOWN = "VT04_ORDER_UP_PROFIT_DOWN"
    RELATED_PARTY = "VT05_RELATED_PARTY"
    DEBT_FUELED_GROWTH = "VT06_DEBT_FUELED_GROWTH"
    DILUTION = "VT07_DILUTION"
    NEWBIZ_REPEAT = "VT08_NEWBIZ_REPEAT"
    PRICE_ALREADY_REFLECTED = "VT09_PRICE_ALREADY_REFLECTED"
    ACCOUNTING_RED_FLAG = "VT10_ACCOUNTING_RED_FLAG"
    POLICY_THEME_ONLY = "VT11_POLICY_THEME_ONLY"


VT_UNCLASSIFIED = "VT_UNCLASSIFIED"
VT_PATTERN_CODES: Tuple[str, ...] = tuple(p.value for p in VtPattern)
VT_ALLOWED_CODES: Tuple[str, ...] = VT_PATTERN_CODES + (VT_UNCLASSIFIED,)

REDTEAM_VERDICTS: Tuple[str, ...] = ("PASS", "WATCH", "BREAK")


def validate_pattern_code(code: Optional[str]) -> str:
    """Return the canonical code or raise — an unknown code must not be stored."""
    if not isinstance(code, str) or not code.strip():
        raise ValueError(f"pattern_code is required (one of {VT_ALLOWED_CODES})")
    normalised = code.strip().upper()
    if normalised not in VT_ALLOWED_CODES:
        raise ValueError(f"unknown pattern_code {code!r}; allowed: {VT_ALLOWED_CODES}")
    return normalised


@dataclass(frozen=True)
class RedteamReview(PitRecord):
    """반증 검토 1건 — 가치함정 코드·판정·근거 (설계 보고서 §F.3, 조이 §A).

    ``verdict``가 PASS가 아니면 ``counter_evidence``가 필요하다. 근거 없는
    WATCH/BREAK는 판정이 아니라 인상이므로 저장을 거부한다.
    """

    rec_id: str = ""
    pattern_code: str = VT_UNCLASSIFIED
    verdict: str = "PASS"                 # PASS | WATCH | BREAK
    counter_evidence: str = ""            # 공시 id·지표 (근거)
    reviewer: str = "joy"                 # joy | human

    TABLE: ClassVar[str] = "redteam_review"

    def key(self) -> Tuple[str, ...]:
        return (self.ticker, self.data_date.isoformat())

    def _extra(self) -> Dict[str, Any]:
        return {
            "rec_id": self.rec_id,
            "pattern_code": self.pattern_code,
            "verdict": self.verdict,
            "counter_evidence": self.counter_evidence,
            "reviewer": self.reviewer,
        }

    def _extra_violations(self) -> List[Violation]:
        v: List[Violation] = []
        try:
            validate_pattern_code(self.pattern_code)
        except ValueError as exc:
            v.append(Violation("pattern_code", "BAD_PATTERN_CODE", str(exc)))
        if self.verdict not in REDTEAM_VERDICTS:
            v.append(Violation("verdict", "BAD_VERDICT", f"expected one of {REDTEAM_VERDICTS}"))
        if self.verdict in ("WATCH", "BREAK") and not self.counter_evidence.strip():
            v.append(Violation("counter_evidence", "MISSING_EVIDENCE",
                               "WATCH/BREAK requires counter evidence"))
        if not self.reviewer.strip():
            v.append(Violation("reviewer", "MISSING", "reviewer is required"))
        return v


RECORD_TYPES = {
    "listing": ListingRecord,
    "price": PriceBar,
    "fundamental": FundamentalRecord,
    "disclosure": DisclosureRecord,
    "flow": FlowRecord,
    "industry": IndustryRecord,
    "ai_assessment": AiAssessment,
    "redteam_review": RedteamReview,
}
