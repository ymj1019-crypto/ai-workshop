#!/usr/bin/env python3
"""DART 백필 CLI — ``dart_corp_map`` · ``dart_filing`` · ``dart_filing_fact`` · ``dart_fin_*``.

    # 계획만(호출 0회, 키도 필요 없다) — 예상 = 실제(±0)
    python3 -m data.backfill_dart --stage all --from 2015-01-01 --to 2026-12-07 --dry-run

    # 매핑 스냅샷 1회
    python3 -m data.backfill_dart --stage corp_map

    # 공시 원장(2015~) → 정량 fact → 분기 재무
    python3 -m data.backfill_dart --stage filing --from 2015-01-01 --to 2026-12-07
    python3 -m data.backfill_dart --stage facts  --from 2025-01-01 --to 2025-12-31
    python3 -m data.backfill_dart --stage fin    --years 2015-2026

설계 규칙 (무극이 §3.3 · 조이 C1/C2 · F1/F2/F5 상속 금지)

- **단계별 재개**: 0 매핑(스냅샷 1회) → 1 원장 → 2 원문 fact → 3 재무.
  파티션이 있으면 그 단위는 **HTTP 호출 없이** 건넌다.
- **시장별 법인 목록은 스냅샷에서 만든다**: ``dart_corp_map``(corpCode.xml)에는
  시장 구분이 없다. KRX 마스터(``ISU_SRT_CD``, 요청 기간의 상장 유니온)와
  ``stock_code``를 조인해 KOSPI/KOSDAQ 목록을 만들고 실행에 넘긴다
  (:func:`build_corp_universe`). 목록을 만들 수 없으면 **수집 전에 명시적으로
  실패**한다(0건으로 진행하지 않는다). ``--corp-codes-json``은 명시 우회로다.
- **완료 판정은 저장 증거만 본다**: 법인·묶음 단위 체크포인트는 *힌트*이고,
  범위를 건너뛰려면 ⑴ 그 범위의 파티션이 전부 **매니페스트 해시 검증**을
  통과하고 ⑵ 체크포인트 영수증(receipt)의 법인 목록 지문이 현재 목록과 같아야
  한다. 손상 파티션이 하나라도 있으면 영수증을 버리고 범위를 다시 받아 고친다.
  부분 실패·예산 정지·``--max-units`` 중단은 완료로 승격하지 않는다.
- **``corp_code`` 필수**: ``list.json``에 ``corp_code``를 넣지 않으면 검색기간이
  3개월로 제한된다. 법인별로 부르고, 범위가 3개월을 넘어도 자동 분할된다.
- **``last_reprt_at``은 비운다(N)** — ``Y``면 정정 전 원공시가 사라져 과거를
  재현할 수 없다.
- **빈 응답은 파티션을 만들지 않는다** — 공시 0건은 정상이므로 ``EMPTY_OK``로
  세고, 휴장일과 수집 실패를 구분한다.
- **재개는 기존 행과 합친다**: 하루 파티션은 여러 법인의 행을 담으므로, 뒤이은
  실행이 그 날짜에 새 법인 행을 더하면 기존 행과 병합해 다시 쓴다(행 유실 금지).
- **일일 호출 카운터(80%/95%)·체크포인트·0.65초 스로틀**을 모든 단계에 건다.
  429와 ``020``은 재시도하지 않는다(재시도는 한도만 태운다).
- **dry-run이 비용 계획이다**: 단계별·시장별 호출 수와 일별 누적을 출력하고,
  실측 전 값은 **[미측정]**으로 남긴다(추정으로 채우지 않는다).
- 종료 코드: ``0`` 정상, ``1`` 수집 오류, ``2`` 설정 오류.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

try:  # 패키지로 쓸 때
    from .dart_facts import FactRow, detect_fact_type, parse_document_facts
    from .dart_fin import REPRT_CODES, fin_rows_from_multi_account
    from .dart_ledger import (
        DART_FILING_UNRESOLVED_COLUMNS,
        PBLNTF_TYPES,
        DateQuality,
        DartLedgerError,
        FilingRow,
        UnresolvedDateError,
        date_quality,
        filing_from_list_row,
        filing_from_row,
        link_corrections,
        merge_duplicate_filings,
        merge_stored_and_collected,
    )
    from .krx_calendar import KST
    from .opendart_client import MAX_MULTI_COMPANIES, DartError, DartNoDataError, OpenDartClient
    from .safety import (
        DAILY_LIMITS, DEFAULT_THROTTLE_SECONDS, CallBudget, CallBudgetExceeded, Checkpoint, Throttle,
    )
    from .store import SnapshotStore, StoreError, StoreIntegrityError
except ImportError:  # pragma: no cover - `python3 data/backfill_dart.py`
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from data.dart_facts import FactRow, detect_fact_type, parse_document_facts  # type: ignore[no-redef]
    from data.dart_fin import REPRT_CODES, fin_rows_from_multi_account  # type: ignore[no-redef]
    from data.dart_ledger import (  # type: ignore[no-redef]
        DART_FILING_UNRESOLVED_COLUMNS,
        PBLNTF_TYPES,
        DateQuality,
        DartLedgerError,
        FilingRow,
        UnresolvedDateError,
        date_quality,
        filing_from_list_row,
        filing_from_row,
        link_corrections,
        merge_duplicate_filings,
        merge_stored_and_collected,
    )
    from data.krx_calendar import KST  # type: ignore[no-redef]
    from data.opendart_client import (  # type: ignore[no-redef]
        MAX_MULTI_COMPANIES,
        DartError,
        DartNoDataError,
        OpenDartClient,
    )
    from data.safety import (  # type: ignore[no-redef]
        DAILY_LIMITS,
        DEFAULT_THROTTLE_SECONDS,
        CallBudget,
        CallBudgetExceeded,
        Checkpoint,
        Throttle,
    )
    from data.store import (  # type: ignore[no-redef]
        SnapshotStore,
        StoreError,
        StoreIntegrityError,
    )


STAGES: Tuple[str, ...] = ("corp_map", "filing", "facts", "fin")
MARKETS: Tuple[str, ...] = ("KOSPI", "KOSDAQ")
DAILY_CALL_LIMIT = DAILY_LIMITS["DART"]

#: 첫 배치 측정 전에는 공시 건수를 모른다. 추정치를 표에 넣지 않고 [미측정]으로 둔다.
UNMEASURED = "[미측정]"

#: ``list.json`` 유형 1개당 평균 페이지 수 — **[설계] 가정**(실측 후 확정).
ASSUMED_PAGES_PER_TYPE = 2

#: 12/7 KRX 마스터 실측 종목 수. ``--corp-counts``로 덮어쓴다.
MEASURED_CORP_COUNTS: Mapping[str, int] = {"KOSPI": 935, "KOSDAQ": 1837}


def _now() -> datetime:
    return datetime.now(KST)


def _parse_day(value: str) -> date:
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(value.strip(), fmt).date()
        except ValueError:
            continue
    raise ValueError(f"날짜 형식이 아니다(YYYY-MM-DD): {value!r}")


def _iso(day: date) -> str:
    return day.strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# 시장별 법인 목록 (dart_corp_map × KRX 마스터)
# ---------------------------------------------------------------------------

#: ``stock_code`` = 6자리 단축코드(코스닥 영숫자 코드 포함).
_STOCK_CODE_RE = re.compile(r"^[0-9A-Z]{6}$")

#: 체크포인트 ``meta``에 남기는 공시 범위 영수증(receipt)의 키.
FILING_RECEIPT_KEY = "filing_receipts"
#: 접수일 품질(불일치 건수·비율·최대 차이·미해소)을 남기는 키.
FILING_QUALITY_KEY = "filing_date_quality"
#: as-of를 정할 수 없는 공시의 분리 보관소(원장 밖).
UNRESOLVED_DATASET = "dart_filing_unresolved"


class CorpUniverseError(ValueError):
    """시장별 법인 목록을 만들 수 없다 — 공시 수집 전에 **명시적으로** 멈춘다.

    빈 목록으로 조용히 0건 수집을 하면 "공시가 없다"와 "목록을 못 만들었다"가
    구분되지 않는다. 그래서 이 오류는 종료 코드 1(수집 오류)이 아니라 설정
    오류(CLI에서 2)로 다룬다.
    """


def _six_digit(value: object) -> str:
    """6자리 단축코드만 남긴다(숫자·영숫자). 아니면 빈 문자열."""

    text = str(value or "").strip().upper()
    return text if _STOCK_CODE_RE.match(text) else ""


def _eight_digit(value: object) -> str:
    text = str(value or "").strip()
    return text if re.fullmatch(r"\d{8}", text) else ""


def _keys_within(keys: Sequence[str], start: Optional[date], end: Optional[date]) -> List[str]:
    """``YYYY-MM-DD`` 키 목록을 기간으로 자른다(경계 포함)."""

    if start is None and end is None:
        return list(keys)
    lo = _iso(start) if start is not None else ""
    hi = _iso(end) if end is not None else "9999-12-31"
    return [key for key in keys if lo <= key <= hi]


@dataclass(frozen=True)
class CorpUniverse:
    """시장별 ``corp_code`` 목록과 그 근거(어느 스냅샷·마스터에서 나왔는지)."""

    by_market: Mapping[str, Tuple[str, ...]]
    unresolved: Tuple[Tuple[str, str, str], ...] = ()      # (corp_code, corp_name, stock_code)
    corp_map_key: str = ""
    master_keys: Mapping[str, str] = field(default_factory=dict)
    notes: Tuple[str, ...] = ()

    @property
    def counts(self) -> Dict[str, int]:
        return {market: len(codes) for market, codes in self.by_market.items()}

    @property
    def all_codes(self) -> Tuple[str, ...]:
        return tuple(sorted({code for codes in self.by_market.values() for code in codes}))


def build_corp_universe(
    store: SnapshotStore,
    *,
    markets: Sequence[str] = MARKETS,
    start: Optional[date] = None,
    end: Optional[date] = None,
    corp_codes_by_market: Optional[Mapping[str, Sequence[str]]] = None,
) -> CorpUniverse:
    """시장별 법인 목록을 만든다 — **네트워크 호출 0회**(저장소만 읽는다).

    경로는 둘이다.

    1. ``corp_codes_by_market``을 직접 주면 그것을 쓴다(``--corp-codes-json``).
    2. 아니면 ⑴ ``dart_corp_map`` 최신 스냅샷(``corpCode.xml``)의 ``stock_code``를
       ⑵ ``krx_stock_master``의 ``ISU_SRT_CD``(요청 기간 파티션의 합집합)와
       조인해 시장을 정한다. corpCode.xml에는 시장 구분이 없고, KRX 마스터는
       시장별 파티션(market=KOSPI/KOSDAQ)으로만 존재하기 때문이다.

    마스터 합집합을 쓰는 이유: 1년치 백필에서 기간 중 상장폐지한 법인도 그 기간의
    공시를 남겼으므로, 최신 스냅샷 하나로 과거를 덮으면 유니버스가 미래를 본다.

    **명시적으로 실패하는 경우**(``CorpUniverseError``):
    ``dart_corp_map``이 없거나 손상, 요청 시장의 마스터가 없거나 손상, 조인
    뒤 어느 한 시장이라도 목록이 빔. 상장인데 요청 시장 마스터에 없는 법인은
    버리지 않고 ``unresolved``에 남겨 보고한다(코넥스 등 유니버스 밖).
    """

    if corp_codes_by_market is not None:
        by_market: Dict[str, Tuple[str, ...]] = {}
        for market in markets:
            codes = sorted({_eight_digit(c) for c in corp_codes_by_market.get(market, ()) if _eight_digit(c)})
            by_market[market] = tuple(codes)
        missing = [m for m in markets if not by_market[m]]
        if missing:
            raise CorpUniverseError(f"corp_code 목록이 비었다: {', '.join(missing)}")
        return CorpUniverse(
            by_market=by_market,
            notes=("법인 목록을 호출자가 직접 주었다(dart_corp_map·KRX 마스터 조인 생략)",),
        )

    corp_keys = store.list_partitions("dart_corp_map", "ALL")
    if not corp_keys:
        raise CorpUniverseError(
            "dart_corp_map 파티션이 없다 — 시장별 법인 목록을 만들 수 없다. "
            "`python3 -m data.backfill_dart --stage corp_map`을 먼저 돌리거나 "
            "--corp-codes-json으로 목록을 주라"
        )
    corp_map_key = corp_keys[-1]
    try:
        corp_rows = store.read("dart_corp_map", "ALL", corp_map_key)
    except StoreIntegrityError as exc:
        raise CorpUniverseError(f"dart_corp_map/{corp_map_key}이 손상됐다: {exc}") from exc

    short_by_market: Dict[str, Set[str]] = {}
    master_keys: Dict[str, str] = {}
    for market in markets:
        keys = _keys_within(store.list_partitions("krx_stock_master", market), start, end)
        if not keys:
            keys = store.list_partitions("krx_stock_master", market)
        if not keys:
            raise CorpUniverseError(
                f"KRX 마스터(krx_stock_master/{market}) 파티션이 없다 — 시장 구분을 만들 수 없다. "
                "`python3 -m data.backfill`로 마스터를 먼저 받거나 --corp-codes-json으로 주라"
            )
        codes: Set[str] = set()
        for key in keys:
            try:
                rows = store.read("krx_stock_master", market, key)
            except StoreIntegrityError as exc:
                raise CorpUniverseError(f"krx_stock_master/{market}/{key}이 손상됐다: {exc}") from exc
            for row in rows:
                code = _six_digit(row.get("ISU_SRT_CD")) or _six_digit(row.get("ISU_CD"))
                if code:
                    codes.add(code)
        if not codes:
            raise CorpUniverseError(f"krx_stock_master/{market}가 비었다({len(keys)}개 파티션) — 유니버스를 만들 수 없다")
        short_by_market[market] = codes
        master_keys[market] = keys[0] if len(keys) == 1 else f"{keys[0]}~{keys[-1]} ({len(keys)}개)"

    by_market_codes: Dict[str, Set[str]] = {market: set() for market in markets}
    unresolved: List[Tuple[str, str, str]] = []
    ambiguous: List[str] = []
    for row in corp_rows:
        corp_code = _eight_digit(row.get("corp_code"))
        if not corp_code:
            continue
        stock = _six_digit(row.get("stock_code"))
        if not stock:
            continue      # 비상장 — 공시 유니버스 밖(주문·시세가 없는 법인)
        hits = [market for market in markets if stock in short_by_market[market]]
        if not hits:
            unresolved.append((corp_code, str(row.get("corp_name", "")), stock))
            continue
        if len(hits) > 1:
            ambiguous.append(f"{corp_code}({stock})→{'+'.join(hits)}")
        by_market_codes[hits[0]].add(corp_code)

    notes: List[str] = [
        f"법인 목록: dart_corp_map/{corp_map_key} {len(corp_rows):,}행 × KRX 마스터 "
        + ", ".join(f"{m} {master_keys[m]}" for m in markets),
    ]
    if unresolved:
        sample = ", ".join(f"{name or code}({stock})" for code, name, stock in unresolved[:5])
        more = " 외" if len(unresolved) > 5 else ""
        notes.append(
            f"미분류(상장이나 요청 시장 마스터에 없음): {len(unresolved):,}곳 — {sample}{more}. "
            "코넥스·폐지 등 유니버스 밖이면 KOSPI/KOSDAQ 수집 대상이 아니다"
        )
    if ambiguous:
        notes.append(f"시장 중복(첫 시장으로 배정): {', '.join(ambiguous[:5])}")

    missing = [market for market in markets if not by_market_codes[market]]
    if missing:
        raise CorpUniverseError(
            f"시장별 법인 목록이 비었다: {', '.join(missing)} — 공시 수집 전에 멈춘다. "
            "마스터 기간·corp_map 스냅샷을 확인하거나 --corp-codes-json으로 주라"
        )

    return CorpUniverse(
        by_market={market: tuple(sorted(codes)) for market, codes in by_market_codes.items()},
        unresolved=tuple(unresolved),
        corp_map_key=corp_map_key,
        master_keys=master_keys,
        notes=tuple(notes),
    )


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PlanLine:
    stage: str
    unit: str
    calls: int
    note: str = ""
    measured: bool = True


@dataclass
class DartPlan:
    stages: Tuple[str, ...]
    start: date
    end: date
    markets: Tuple[str, ...]
    corp_counts: Mapping[str, int]
    years: Tuple[int, ...]
    lines: List[PlanLine] = field(default_factory=list)
    expected_facts: Optional[int] = None
    corp_counts_source: str = "실측 2026-12-07"

    @property
    def total_calls(self) -> int:
        return sum(line.calls for line in self.lines if line.measured)

    @property
    def unmeasured_units(self) -> List[PlanLine]:
        return [line for line in self.lines if not line.measured]

    def by_stage(self) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for line in self.lines:
            out[line.stage] = out.get(line.stage, 0) + (line.calls if line.measured else 0)
        return out

    def limit_ratio(self, capacity: int = DAILY_CALL_LIMIT) -> float:
        return self.total_calls / capacity if capacity else 0.0

    def days_needed(self, capacity: int = DAILY_CALL_LIMIT) -> int:
        import math

        return max(1, int(math.ceil(self.total_calls / capacity))) if self.total_calls else 0


def plan_dart_backfill(
    *,
    stage: str,
    start: date,
    end: date,
    markets: Sequence[str] = MARKETS,
    corp_counts: Optional[Mapping[str, int]] = None,
    years: Sequence[int] = (),
    expected_facts: Optional[int] = None,
    pages_per_type: int = ASSUMED_PAGES_PER_TYPE,
    corp_counts_source: str = "실측 2026-12-07",
) -> DartPlan:
    """호출 없이 단계별 호출 수를 센다(실행과 같은 규칙)."""

    if stage != "all" and stage not in STAGES:
        raise ValueError(f"알 수 없는 단계: {stage!r} (가능: all, {', '.join(STAGES)})")
    unknown = [m for m in markets if m not in MARKETS]
    if unknown:
        raise ValueError(f"알 수 없는 시장: {', '.join(unknown)} (가능: {', '.join(MARKETS)})")
    chosen = STAGES if stage == "all" else (stage,)
    counts = dict(corp_counts or MEASURED_CORP_COUNTS)
    plan = DartPlan(
        stages=chosen, start=start, end=end, markets=tuple(markets),
        corp_counts=counts, years=tuple(years), expected_facts=expected_facts,
        corp_counts_source=corp_counts_source,
    )

    if "corp_map" in chosen:
        plan.lines.append(PlanLine("corp_map", "corpCode.xml", 1, "스냅샷 1회(덮어쓰지 않는다)"))

    if "filing" in chosen:
        per_market = len(PBLNTF_TYPES) * max(1, pages_per_type)
        for market in markets:
            calls = counts.get(market, 0) * per_market
            plan.lines.append(
                PlanLine(
                    "filing", f"{market} 법인별 4유형 × 평균 {pages_per_type}페이지",
                    calls,
                    f"종목 {counts.get(market, 0):,} × {per_market}회 · 공시 건수 {UNMEASURED}",
                )
            )

    if "facts" in chosen:
        if expected_facts is None:
            plan.lines.append(
                PlanLine("facts", "document.xml", 1, f"대상 공시 건수 {UNMEASURED} — 첫 배치에서 측정", measured=False)
            )
        else:
            plan.lines.append(
                PlanLine("facts", "document.xml", int(expected_facts),
                         f"대상 공시 {expected_facts:,}건 × 1회")
            )

    if "fin" in chosen:
        if not years:
            plan.lines.append(PlanLine("fin", "fnlttMultiAcnt", 0, "연도를 주지 않았다(--years)", measured=False))
        else:
            for market in markets:
                companies = counts.get(market, 0)
                chunks = -(-companies // MAX_MULTI_COMPANIES) if companies else 0
                calls = chunks * len(years) * len(REPRT_CODES)
                plan.lines.append(
                    PlanLine(
                        "fin", f"{market} {len(years)}년 × 4보고서",
                        calls,
                        f"{companies:,}사 ÷ {MAX_MULTI_COMPANIES} = {chunks}묶음 × 4 × {len(years)}년",
                    )
                )
    return plan


def plan_lines(plan: DartPlan, *, capacity: int = DAILY_CALL_LIMIT) -> List[str]:
    lines: List[str] = []
    lines.append(
        f"[dry-run] DART · 단계 {', '.join(plan.stages)} · {_iso(plan.start)} ~ {_iso(plan.end)} · "
        f"시장 {', '.join(plan.markets)} · 예상 호출 {plan.total_calls:,}회 (호출은 하지 않는다)"
    )
    lines.append("  단계별 예상 호출")
    by_stage = plan.by_stage()
    for stage in plan.stages:
        lines.append(f"    · {stage:<9} {by_stage.get(stage, 0):,}회")
    if plan.unmeasured_units:
        lines.append("  실측 전(숫자를 지어내지 않는다)")
        for line in plan.unmeasured_units:
            lines.append(f"    · {line.stage}: {line.note}")
    lines.append("  가정")
    for market in plan.markets:
        lines.append(f"    · {market} 법인 {plan.corp_counts.get(market, 0):,} ({plan.corp_counts_source})")
    lines.append(f"    · list.json 유형당 평균 {ASSUMED_PAGES_PER_TYPE}페이지 [설계 가정]")
    lines.append(f"    · 일 한도 {capacity:,}(OpenDART 개인 키) · 80% 경고·95% 정지 · 간격 {DEFAULT_THROTTLE_SECONDS}s")
    if capacity:
        lines.append(
            f"  총 {plan.total_calls:,}회 = 한도의 {plan.limit_ratio(capacity):.1%} → "
            f"최소 {plan.days_needed(capacity)}일"
        )
    lines.append("  · 재개: 법인/묶음 완료 + 파티션 해시 검증 영수증이 맞을 때만 범위를 건너뛴다(아니면 다시 받는다)")
    return lines


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------

@dataclass
class StageReport:
    stage: str
    calls: int = 0
    written: List[str] = field(default_factory=list)
    rows: int = 0
    skipped: List[str] = field(default_factory=list)
    empty: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)


@dataclass
class DartReport:
    started_at: str = ""
    finished_at: str = ""
    stages: Dict[str, StageReport] = field(default_factory=dict)
    stopped_reason: str = ""
    plan: Optional[DartPlan] = None
    date_quality: DateQuality = field(default_factory=DateQuality)

    @property
    def calls(self) -> int:
        return sum(s.calls for s in self.stages.values())

    @property
    def error_count(self) -> int:
        return sum(len(s.errors) for s in self.stages.values())

    @property
    def written(self) -> int:
        return sum(len(s.written) for s in self.stages.values())

    @property
    def rows(self) -> int:
        return sum(s.rows for s in self.stages.values())

    def summary(self) -> str:
        parts = [
            f"단계 {len(self.stages)}개",
            f"저장 {self.written}개 파티션/{self.rows:,}행",
            f"오류 {self.error_count}건",
            f"HTTP {self.calls}회",
        ]
        if self.date_quality.total or self.date_quality.unresolved:
            parts.append(
                f"접수일 불일치 {self.date_quality.mismatch:,}건"
                f"({self.date_quality.ratio:.1%}·최대 {self.date_quality.max_diff_days}일)"
                f" · 미해소 {self.date_quality.unresolved:,}건"
            )
        if self.plan is not None:
            parts.append(f"예상 {self.plan.total_calls:,}회(±0 목표)")
        return " · ".join(parts)


class _StopRun(Exception):
    """일일 호출 한도 정지."""


def _stock_index(corp_map: Mapping[str, object]) -> Dict[str, str]:
    """``corp_code`` → 최신 ``stock_code`` (6자리만)."""

    out: Dict[str, str] = {}
    for code, item in corp_map.items():
        stock = getattr(item, "stock_code", "")
        if stock and len(str(stock)) == 6:
            out[str(code)] = str(stock)
    return out


def _resume_state(store: SnapshotStore, dataset: str, market: str, key: str) -> Tuple[bool, bool]:
    """``(이미 수집됨, 손상)`` — 존재가 아니라 **해시**를 본다(F5 상속 금지).

    손상 파티션은 "이미 수집됨"으로 건너뛰지 않는다. 다시 받아 고쳐야 한다.
    """

    manifest = store.is_collected(dataset, market, key)
    if manifest is None:
        return False, False
    try:
        store.verify(dataset, market, key)
    except StoreIntegrityError:
        return False, True
    return True, False


def _already(store: SnapshotStore, dataset: str, market: str, key: str) -> bool:
    return _resume_state(store, dataset, market, key)[0]


def _read_partition(
    store: SnapshotStore, dataset: str, market: str, key: str
) -> Tuple[List[Dict[str, str]], bool]:
    """``(행, 손상)``. 매니페스트가 없으면 ``([], False)``, 해시가 어긋나면 ``([], True)``."""

    if store.is_collected(dataset, market, key) is None:
        return [], False
    try:
        return store.read(dataset, market, key), False
    except StoreIntegrityError:
        return [], True


def _damaged_keys(
    store: SnapshotStore, dataset: str, market: str, start: date, end: date
) -> List[str]:
    """기간 안에서 **매니페스트 해시 검증에 실패한** 파티션 키."""

    damaged: List[str] = []
    for key in _keys_within(store.list_partitions(dataset, market), start, end):
        if store.is_collected(dataset, market, key) is None:
            continue
        try:
            store.verify(dataset, market, key)
        except StoreIntegrityError:
            damaged.append(key)
    return damaged


def _partition_stamps(
    store: SnapshotStore, dataset: str, market: str, start: date, end: date
) -> List[Dict[str, str]]:
    """기간 안 파티션의 ``(key, sha256, rows)`` — 완료 영수증의 증거 목록."""

    stamps: List[Dict[str, str]] = []
    for key in _keys_within(store.list_partitions(dataset, market), start, end):
        try:
            manifest = store.verify(dataset, market, key)
        except StoreError:
            continue
        stamps.append({"key": key, "sha256": manifest.sha256, "rows": str(manifest.rows)})
    return stamps


def _codes_fingerprint(codes: Iterable[str]) -> str:
    """법인 목록 지문 — 목록이 바뀌면 이전 영수증은 무효다."""

    return hashlib.sha256("\n".join(sorted(str(c) for c in codes)).encode("utf-8")).hexdigest()


def _filing_receipts(checkpoint: Optional[Checkpoint]) -> Dict[str, Mapping[str, object]]:
    if checkpoint is None:
        return {}
    bucket = checkpoint.meta.get(FILING_RECEIPT_KEY)
    return dict(bucket) if isinstance(bucket, dict) else {}


def _receipt_holds(
    store: SnapshotStore, dataset: str, market: str, receipt: Mapping[str, object]
) -> bool:
    """영수증이 가리키는 파티션이 **지금도 전부 해시 검증을 통과**하는가.

    행이 있었다고 기록된 법인(``corp_rows``)은 그 파티션 안에 행이 실제로 있어야
    한다 — 체크포인트 표시만 있고 저장물이 없는 상태를 완료로 인정하지 않는다.
    """

    partitions = receipt.get("partitions")
    if not isinstance(partitions, list):
        return False
    for item in partitions:
        if not isinstance(item, Mapping):
            return False
        key = str(item.get("key", ""))
        if not key:
            return False
        try:
            manifest = store.verify(dataset, market, key)
        except StoreError:
            return False
        if item.get("sha256") and str(item["sha256"]) != manifest.sha256:
            return False
    corp_rows = receipt.get("corp_rows")
    if isinstance(corp_rows, list) and corp_rows:
        present: Set[str] = set()
        for item in partitions:
            try:
                present.update(str(row.get("corp_code", "")) for row in store.read(dataset, market, str(item["key"])))
            except (StoreError, KeyError):
                return False
        if not {str(code) for code in corp_rows}.issubset(present):
            return False
    return True


def _write_filing_receipt(
    checkpoint: Optional[Checkpoint],
    range_key: str,
    *,
    codes: Sequence[str],
    stamps: Sequence[Mapping[str, str]],
    corp_rows: Sequence[str],
    rows: int,
    moment: datetime,
) -> None:
    if checkpoint is None:
        return
    bucket = checkpoint.meta.get(FILING_RECEIPT_KEY)
    if not isinstance(bucket, dict):
        bucket = {}
        checkpoint.meta[FILING_RECEIPT_KEY] = bucket
    bucket[range_key] = {
        "codes_sha": _codes_fingerprint(codes),
        "codes": len(codes),
        "partitions": [dict(stamp) for stamp in stamps],
        "corp_rows": sorted(str(code) for code in corp_rows),
        "rows": int(rows),
        "at": moment.isoformat(timespec="seconds"),
    }
    checkpoint.save()


def _corp_codes_in_partitions(
    store: SnapshotStore, dataset: str, market: str, keys: Sequence[str]
) -> Set[str]:
    present: Set[str] = set()
    for key in keys:
        try:
            rows = store.read(dataset, market, key)
        except StoreError:
            continue
        present.update(str(row.get("corp_code", "")) for row in rows)
    return present


def _write_filing_quality(
    checkpoint: Optional[Checkpoint], range_key: str, quality: DateQuality, moment: datetime
) -> None:
    """배치 메타에 접수일 품질을 남긴다(불일치 건수·비율·최대 차이·미해소).

    값은 **범위 안 파티션에서 다시 센 것**이다. 같은 범위를 여러 번에 나눠
    받아도 행을 두 번 세지 않는다.
    """

    if checkpoint is None:
        return
    bucket = checkpoint.meta.get(FILING_QUALITY_KEY)
    if not isinstance(bucket, dict):
        bucket = {}
        checkpoint.meta[FILING_QUALITY_KEY] = bucket
    entry: Dict[str, object] = dict(quality.as_meta())
    entry["at"] = moment.isoformat(timespec="seconds")
    bucket[range_key] = entry
    checkpoint.save()


def _stored_date_quality(
    store: SnapshotStore, market: str, start: date, end: date
) -> Tuple[DateQuality, Set[str]]:
    """범위 안 ``dart_filing`` 파티션의 접수일 품질과 **원장에 있는 접수번호**.

    두 번째 값은 분리 보관소의 미해소 건을 셀 때 쓴다 — 나중에 판정되어 원장에
    들어온 공시는 더 이상 미해소가 아니다(분리 보관 이력은 지우지 않는다).
    """

    quality = DateQuality()
    resolved: Set[str] = set()
    for key in _keys_within(store.list_partitions("dart_filing", market), start, end):
        try:
            rows = store.read("dart_filing", market, key)
        except StoreError:
            continue
        quality = quality.merge(date_quality(rows))
        resolved.update(str(row.get("rcept_no", "")) for row in rows)
    return quality, resolved


def _stored_unresolved(store: SnapshotStore, market: str) -> List[Dict[str, str]]:
    """분리 보관소의 행 전체(날짜·시장별). 해소 여부는 호출자가 원장과 대조해 가른다."""

    rows: List[Dict[str, str]] = []
    for key in store.list_partitions(UNRESOLVED_DATASET, market):
        try:
            rows.extend(store.read(UNRESOLVED_DATASET, market, key))
        except StoreError:
            continue
    return rows


def _write_unresolved_days(
    store: SnapshotStore,
    market: str,
    rows: Sequence[Mapping[str, str]],
    *,
    day: date,
    sec: StageReport,
) -> int:
    """as-of를 정할 수 없는 공시를 원장 밖에 분리 보관한다(원 응답 값 그대로, append-only).

    같은 접수번호가 나중에 판정되어 원장에 들어오면 그 사실은 **원장이 이긴다** —
    미해소 집계에서 빠진다(:func:`_stored_date_quality`의 두 번째 값). 보관 행은
    지우지 않는다(그때 원 응답이 어땠는지가 감사 근거다).
    """

    key = _iso(day)
    existing, damaged = _read_partition(store, UNRESOLVED_DATASET, market, key)
    seen = {(row.get("corp_code", ""), row.get("rcept_no_raw", ""), row.get("reason", ""))
            for row in existing}
    final = [dict(row) for row in existing]
    for row in rows:
        identity = (row.get("corp_code", ""), row.get("rcept_no_raw", ""), row.get("reason", ""))
        if identity in seen:
            continue
        seen.add(identity)
        final.append({column: str(row.get(column, "")) for column in DART_FILING_UNRESOLVED_COLUMNS})
    final.sort(key=lambda r: (r["corp_code"], r["rcept_no_raw"], r["reason"]))
    if not final:
        return 0
    if existing and final == existing:
        sec.skipped.append(f"{UNRESOLVED_DATASET}/{market}/{key}")
        return 0
    result = store.write(
        UNRESOLVED_DATASET, market, key, final,
        source="dart:list.json", overwrite=damaged or bool(existing),
        extra={"unresolved": str(len(final)), "reason": "UNRESOLVED_DATE"},
    )
    if result.written:
        sec.written.append(f"{UNRESOLVED_DATASET}/{market}/{key}")
        return max(0, len(final) - len(existing))
    return 0


def _link_if_needed(rows: Sequence[FilingRow]) -> List[FilingRow]:
    """부모가 **아직 연결되지 않은** 정정이 있을 때만 다시 연결한다.

    하루 파티션에는 같은 회사의 원공시와 정정본이 다른 날로 나뉠 수 있다. 이미
    연결된 정정을 그 날 행만으로 다시 연결하면 부모를 다른 날에서 못 찾아
    ``ORPHAN_CORRECTION``이 잘못 붙으므로, 빈 부모만 대상으로 한다.
    """

    if not any(row.correction_type != "NONE" and not row.parent_rcept_no for row in rows):
        return list(rows)
    return link_corrections(rows)


def _write_filing_days(
    store: SnapshotStore,
    market: str,
    collected: Sequence[FilingRow],
    *,
    start: date,
    end: date,
    overwrite: bool,
    sec: StageReport,
) -> int:
    """수집분을 접수일 파티션에 **기존 행과 합쳐** 쓴다. 더해진 행 수를 돌려준다.

    하루 파티션은 여러 법인의 행을 담는다. 부분 실행이 끝나고 재개하면 그 날짜에
    새 법인 행이 생기므로, 기존 파티션을 건너뛰면 행이 영구히 사라진다. 그래서
    이미 있는 날은 읽어서 같은 접수번호끼리 합친 뒤(최신 응답 값·응답 개수 보존)
    바뀐 경우에만 다시 쓴다(같으면 매니페스트를 건드리지 않는다).

    파티션 키는 **응답의 접수일자**(``rcept_dt``)다. 접수번호 날짜와 다른 공시는
    그 날의 파티션에 들어가고, 백테스트 시점은 각 행의 ``asof_dt``(더 늦은 날)가
    결정한다 — 파티션 키로 시점을 재구성하지 않는다.
    """

    if not collected:
        return 0
    by_day: Dict[str, List[FilingRow]] = {}
    out_of_range = 0
    for row in link_corrections(merge_duplicate_filings(collected)):
        day = row.rcept_dt.isoformat()
        if not (_iso(start) <= day <= _iso(end)):
            out_of_range += 1   # 응답이 요청 범위 밖 접수일을 줬다 — 이 실행의 파티션이 아니다
            continue
        by_day.setdefault(day, []).append(row)
    if out_of_range:
        sec.notes.append(
            f"{market}: 요청 범위 밖 접수일 {out_of_range}행 — 파티션을 만들지 않았다"
            "(조용히 버리지 않고 센다)"
        )

    added = 0
    for day, rows in sorted(by_day.items()):
        existing, damaged = ([], False) if overwrite else _read_partition(store, "dart_filing", market, day)
        final_rows = _link_if_needed(rows)
        if existing:
            final_rows = _link_if_needed(merge_stored_and_collected(
                [filing_from_row(row) for row in existing], rows
            ))
        final = [row.row() for row in final_rows]
        if existing and final == existing:
            sec.skipped.append(f"dart_filing/{market}/{day}")
            continue
        if existing:
            added += max(0, len(final) - len(existing))
        else:
            added += len(final)
        day_quality = date_quality(final_rows)
        result = store.write(
            "dart_filing", market, day, final,
            source=f"dart:list.json?corp_scope={len({r['corp_code'] for r in final})}&ty={'+'.join(PBLNTF_TYPES)}",
            overwrite=overwrite or damaged or bool(existing),
            extra={
                "pblntf_ty": "+".join(PBLNTF_TYPES),
                "bgn_de": _iso(start).replace("-", ""),
                "end_de": _iso(end).replace("-", ""),
                "total_count": str(len(final)),
                "corp_scope": str(len({r["corp_code"] for r in final})),
                **day_quality.as_meta(),
            },
        )
        if result.written:
            sec.written.append(f"dart_filing/{market}/{day}")
    return added


def _fin_unit(market: str, year: int, reprt_code: str, index: int) -> str:
    """재무 묶음 완료 단위 — 같은 결산일 파티션에 여러 묶음이 더해지므로 묶음별로 센다."""

    return f"fin/{market}/{year}/{reprt_code}/{index}"


def _fin_key(row: Mapping[str, str]) -> Tuple[str, ...]:
    return (
        str(row.get("ticker", "")), str(row.get("corp_code", "")), str(row.get("bsns_year", "")),
        str(row.get("reprt_code", "")), str(row.get("fs_div", "")),
        str(row.get("account_id", "")) or str(row.get("account_nm", "")), str(row.get("sj_div", "")),
    )


def _merge_fin_rows(
    existing: Sequence[Mapping[str, str]], new: Sequence[Mapping[str, str]]
) -> List[Dict[str, str]]:
    """계정 단위 행을 합친다 — 먼저 본 행(이전 수집)을 남긴다(PIT 최초 관측 유지)."""

    merged: Dict[Tuple[str, ...], Dict[str, str]] = {}
    for row in list(existing) + list(new):
        key = _fin_key(row)
        if key not in merged:
            merged[key] = dict(row)
    return [merged[key] for key in sorted(merged)]


def run_dart_backfill(
    client: "OpenDartClient",
    store: SnapshotStore,
    *,
    stage: str,
    start: date,
    end: date,
    markets: Sequence[str] = MARKETS,
    years: Sequence[int] = (),
    corp_codes_by_market: Optional[Mapping[str, Sequence[str]]] = None,
    corp_counts: Optional[Mapping[str, int]] = None,
    expected_facts: Optional[int] = None,
    overwrite: bool = False,
    fail_fast: bool = False,
    dry_run: bool = False,
    out: Callable[[str], None] = print,
    sleep: Callable[[float], None] = time.sleep,
    request_interval: float = 0.0,
    now: Optional[datetime] = None,
    budget: Optional[CallBudget] = None,
    checkpoint: Optional[Checkpoint] = None,
    plan: Optional[DartPlan] = None,
    acc_mt_by_corp: Optional[Mapping[str, object]] = None,
    ticker_by_corp: Optional[Mapping[str, str]] = None,
    max_units: Optional[int] = None,
    corp_counts_source: str = "",
) -> DartReport:
    """단계를 골라 수집한다. ``dry_run``이면 계획만 출력하고 호출은 0회다.

    ``corp_codes_by_market``을 주지 않으면 ``dart_corp_map``과 KRX 마스터로
    시장별 법인 목록을 만든다(:func:`build_corp_universe`). 만들 수 없으면
    공시 수집 전에 ``CorpUniverseError``로 멈춘다.
    """

    moment = now or _now()
    chosen = STAGES if stage == "all" else (stage,)
    report = DartReport(started_at=moment.isoformat(timespec="seconds"))
    plan = plan or plan_dart_backfill(
        stage=stage, start=start, end=end, markets=markets,
        corp_counts=corp_counts, years=years, expected_facts=expected_facts,
        corp_counts_source=corp_counts_source or "실측 2026-12-07",
    )
    report.plan = plan

    if dry_run:
        for line in plan_lines(plan):
            out(line)
        out(f"  · 저장 위치 {store.root} ({store.format})")
        return report

    throttle = Throttle(interval=request_interval, sleep=sleep) if request_interval else None
    stock_index: Dict[str, str] = {}
    corp_map_rows: List[Dict[str, str]] = []
    snapshot_day = moment.date()

    def call_budget() -> None:
        if throttle is not None:
            throttle.wait()
        if budget is None:
            return
        try:
            message = budget.note(1)
        except CallBudgetExceeded as exc:
            report.stopped_reason = str(exc)
            raise _StopRun(str(exc)) from exc
        if message:
            out(f"  ! {message}")

    def section(stage_name: str) -> StageReport:
        return report.stages.setdefault(stage_name, StageReport(stage=stage_name))

    # -- 0 매핑 ---------------------------------------------------------
    if "corp_map" in chosen:
        sec = section("corp_map")
        key = _iso(snapshot_day)
        try:
            collected_already, damaged = _resume_state(store, "dart_corp_map", "ALL", key)
            if not overwrite and collected_already:
                sec.skipped.append(f"dart_corp_map/ALL/{key}")
                out(f"dart_corp_map {key}: 이미 수집됨 — HTTP 0회")
            else:
                call_budget()
                mapping = client.corp_codes()
                sec.calls += 1
                rows = []
                for code, item in sorted(mapping.items()):
                    rows.append({
                        "corp_code": code,
                        "corp_name": item.corp_name,
                        "stock_code": item.stock_code,
                        "modify_date": item.modify_date,
                        "snapshot_date": key,
                    })
                result = store.write(
                    "dart_corp_map", "ALL", key, rows,
                    source="dart:corpCode.xml", overwrite=overwrite or damaged,
                    extra={"unique_stock_codes": str(len({r['stock_code'] for r in rows if r['stock_code']}))},
                )
                corp_map_rows = rows
                stock_index.update(_stock_index(mapping))
                if result.written:
                    sec.written.append(f"dart_corp_map/ALL/{key}")
                    sec.rows += result.rows
                out(f"dart_corp_map {key}: {result.rows:,}행 (고유 종목코드 "
                    f"{len({r['stock_code'] for r in rows if r['stock_code']}):,})")
        except _StopRun:
            out(f"  ! {report.stopped_reason}")
        except DartError as exc:
            sec.errors.append(f"corp_map: {exc}")
            out(f"  x corp_map: {exc}")

    # 매핑 파티션이 이미 있으면 여기서 읽어 stock_index를 채운다(재실행 시).
    if not stock_index:
        keys = store.list_partitions("dart_corp_map", "ALL")
        if keys:
            for row in store.read("dart_corp_map", "ALL", keys[-1]):
                if row.get("stock_code"):
                    stock_index[row["corp_code"]] = row["stock_code"]

    codes_by_market = {
        market: sorted({str(c).strip() for c in (corp_codes_by_market or {}).get(market, ()) if str(c).strip()})
        for market in markets
    }
    if "filing" in chosen or "fin" in chosen:
        missing = [m for m in markets if not codes_by_market.get(m)]
        if missing and corp_codes_by_market is None:
            universe = build_corp_universe(store, markets=markets, start=start, end=end)
            for note in universe.notes:
                out(f"  · {note}")
            codes_by_market = {m: list(universe.by_market.get(m, ())) for m in markets}
            missing = [m for m in markets if not codes_by_market.get(m)]
        if missing:
            raise CorpUniverseError(
                f"corp_code 목록이 없다: {', '.join(missing)} — dart_corp_map과 KRX 마스터로 "
                "시장별 매핑을 먼저 만들거나 --corp-codes-json을 주라"
            )

    # -- 1 공시 원장 ----------------------------------------------------
    if "filing" in chosen:
        sec = section("filing")
        receipts = _filing_receipts(checkpoint)
        for market in markets:
            codes = codes_by_market.get(market, [])
            range_key = f"filing/{market}/{_iso(start)}_{_iso(end)}"
            damaged = _damaged_keys(store, "dart_filing", market, start, end)
            if damaged:
                sec.notes.append(
                    f"{market}: 손상 파티션 {len(damaged)}개({', '.join(damaged[:3])}"
                    f"{' 외' if len(damaged) > 3 else ''}) — 범위를 다시 받아 고친다"
                )
            receipt = None if (overwrite or damaged) else receipts.get(range_key)
            first_codes_sha = _codes_fingerprint(codes)
            if (
                receipt is not None
                and str(receipt.get("codes_sha", "")) == first_codes_sha
                and _receipt_holds(store, "dart_filing", market, receipt)
            ):
                sec.skipped.append(range_key)
                sec.notes.append(f"{market}: 이미 수집한 범위({_iso(start)}~{_iso(end)}) — HTTP 0회")
                out(f"dart_filing {market}: 이미 수집한 범위({_iso(start)}~{_iso(end)}) — HTTP 0회")
                continue

            def _corp_done(code: str) -> bool:
                return checkpoint is not None and checkpoint.is_done(f"{range_key}/{code}")

            if overwrite or damaged or checkpoint is None:
                pending = list(codes)      # 증거가 없거나 목록이 바뀌면 전부 다시 본다
            else:
                pending = [code for code in codes if not _corp_done(code)]
            if (
                not pending
                and checkpoint is not None
                and not _keys_within(store.list_partitions("dart_filing", market), start, end)
            ):
                # 표시만 있고 파티션이 없다(저장소를 지웠다·옮겼다). 표시를 지우고
                # 처음부터 다시 받는다 — 표시만으로 범위를 건너뛰지 않는다.
                removed = checkpoint.unmark_prefix(f"{range_key}/")
                sec.notes.append(
                    f"{market}: 완료 표시 {removed}개는 있지만 범위 안 파티션이 없다 — "
                    "표시를 지우고 다시 받는다"
                )
                pending = list(codes)
            if not pending:
                sec.notes.append(f"{market}: 법인 {len(codes):,}곳 모두 완료 표시 — 파티션만 다시 검증")
            collected: List[FilingRow] = []
            completed: List[str] = []
            unresolved: List[Dict[str, str]] = []
            failed = 0
            stopped = False
            date_stop = False
            for index, corp_code in enumerate(pending, start=1):
                if max_units is not None and sec.calls >= max_units:
                    sec.notes.append(
                        f"max_units={max_units} 도달 — {market} {index-1}/{len(pending)}에서 멈춤"
                        "(남은 법인은 pending으로 남긴다)"
                    )
                    stopped = True
                    break
                corp_ok = True
                for pblntf_ty in PBLNTF_TYPES:
                    try:
                        call_budget()
                        sec.calls += 1
                        raw_rows = client.list_filings_guarded(
                            start, end, corp_code=corp_code, pblntf_ty=pblntf_ty,
                        )
                    except _StopRun:
                        out(f"  ! {report.stopped_reason}")
                        corp_ok = False
                        stopped = True
                        break
                    except DartNoDataError:
                        continue
                    except DartError as exc:
                        sec.errors.append(f"{market}/{corp_code}/{pblntf_ty}: {exc}")
                        corp_ok = False
                        if fail_fast:
                            raise
                        continue
                    for raw in raw_rows:
                        try:
                            collected.append(
                                filing_from_list_row(
                                    raw, pblntf_ty=pblntf_ty, corp_map=stock_index,
                                    collected_at=moment.isoformat(timespec="seconds"),
                                )
                            )
                        except UnresolvedDateError as exc:
                            # as-of를 정할 수 없다 — 행을 만들지 않고 분리 보관하며,
                            # 이 배치는 완료로 표시하지 않는다(유일한 하드 중단).
                            unresolved.append(exc.quarantine_row(batch_day=_iso(moment.date())))
                            sec.notes.append(f"{market}/{corp_code}/{pblntf_ty}: {exc}")
                            corp_ok = False
                            date_stop = True
                if corp_ok:
                    completed.append(corp_code)
                else:
                    failed += 1
                if stopped or date_stop:
                    break

            sec.rows += _write_filing_days(
                store, market, collected, start=start, end=end, overwrite=overwrite, sec=sec,
            )
            # 법인 완료 표시는 **파티션이 실제로 기록된 뒤에** 한다. 예산 정지로
            # 멈춰도 이미 기록된 법인은 완료다(행은 위에서 저장됐다).
            if checkpoint is not None:
                checkpoint.mark(*(f"{range_key}/{code}" for code in completed))
            if unresolved:
                moved = _write_unresolved_days(store, market, unresolved, day=moment.date(), sec=sec)
                sec.notes.append(
                    f"{market}: UNRESOLVED_DATE {len(unresolved):,}건 — 원장 밖으로 분리 보관"
                    f"({moved}행 신규). 이 배치는 완료가 아니다"
                )

            # 접수일 품질은 **저장된 파티션에서 다시 센 것**을 남긴다(재개로 나눠
            # 받아도 같은 행을 두 번 세지 않는다). 미해소는 분리 보관 행 중 아직
            # 원장에 들어오지 않은 것만 센다.
            quality, resolved_codes = _stored_date_quality(store, market, start, end)
            quality = quality.merge(DateQuality(unresolved=sum(
                1 for row in _stored_unresolved(store, market)
                if str(row.get("rcept_no_raw", "")) not in resolved_codes
            )))
            report.date_quality = report.date_quality.merge(quality)
            _write_filing_quality(checkpoint, range_key, quality, moment)
            out(f"dart_filing {market}: {len(collected):,}행 · 법인 {len(completed):,}곳 완료"
                f"{f' · 미완료 {failed:,}곳' if failed else ''}"
                f" · 접수일 불일치 {quality.mismatch:,}건(최대 {quality.max_diff_days}일)"
                f" · 미해소 {quality.unresolved:,}건")

            # 범위 영수증은 이번 실행이 범위를 끝까지 처리했고 실패가 0이고
            # 모든 법인이 완료이며 파티션이 전부 무결할 때만 쓸 수 있다.
            all_done = not overwrite and checkpoint is not None and all(
                _corp_done(code) or code in completed for code in codes
            )
            if not stopped and failed == 0 and all_done:
                stamps = _partition_stamps(store, "dart_filing", market, start, end)
                if not _damaged_keys(store, "dart_filing", market, start, end):
                    corp_rows = _corp_codes_in_partitions(
                        store, "dart_filing", market, [str(stamp["key"]) for stamp in stamps]
                    )
                    _write_filing_receipt(
                        checkpoint, range_key,
                        codes=codes, stamps=stamps, corp_rows=sorted(corp_rows),
                        rows=sum(int(stamp["rows"]) for stamp in stamps), moment=moment,
                    )

            if date_stop:
                # as-of를 정할 수 없는 공시가 있다 — 판정 불가만 하드 중단한다.
                # 수집분은 위에서 이미 저장했고, 범위 영수증은 쓰지 않았다.
                sample = ", ".join(
                    f"{row['rcept_no_raw'] or '(접수번호 없음)'}({row['reason']})"
                    for row in unresolved[:5]
                )
                raise DartLedgerError(
                    f"{market}: 접수일을 판정할 수 없는 공시 {len(unresolved):,}건"
                    f"(UNRESOLVED_DATE) — 원장 밖으로 분리 보관했고 이 배치는 완료가 아니다: {sample}"
                )

    # -- 2 정량 fact ----------------------------------------------------
    if "facts" in chosen:
        sec = section("facts")
        filings_by_market_day: Dict[Tuple[str, str], List[Dict[str, str]]] = {}
        for market in markets:
            for day in store.list_partitions("dart_filing", market):
                if not (_iso(start) <= day <= _iso(end)):
                    continue
                filings_by_market_day[(market, day)] = store.read("dart_filing", market, day)
        fact_targets = 0
        for (market, day), rows in sorted(filings_by_market_day.items()):
            targets = [(r, detect_fact_type(r.get("report_nm", ""))) for r in rows]
            targets = [(r, t) for r, t in targets if t]
            fact_targets += len(targets)
            if not targets:
                sec.empty.append(f"dart_filing_fact/{market}/{day}")
                continue
            collected_already, damaged = _resume_state(store, "dart_filing_fact", market, day)
            if not overwrite and collected_already:
                sec.skipped.append(f"dart_filing_fact/{market}/{day}")
                continue
            facts: List[Dict[str, str]] = []
            parsed = failed = unparsed = empty_docs = 0
            complete = True
            for row, fact_type in targets:
                if max_units is not None and sec.calls >= max_units:
                    complete = False
                    break
                try:
                    call_budget()
                    sec.calls += 1
                    bundle = client.document(row["rcept_no"])
                except _StopRun:
                    out(f"  ! {report.stopped_reason}")
                    complete = False
                    break
                except DartNoDataError:
                    empty_docs += 1      # 013은 오류가 아니다(원문 없음)
                    continue
                except DartError as exc:
                    failed += 1
                    complete = False
                    sec.errors.append(f"{row['rcept_no']}: {exc}")
                    if fail_fast:
                        raise
                    continue
                parsed_rows: List[FactRow] = parse_document_facts(
                    bundle.text, rcept_no=row["rcept_no"], ticker=row.get("ticker", ""),
                    fact_type=fact_type,
                )
                for fact in parsed_rows:
                    if fact.fact_status == "PARSED":
                        parsed += 1
                    elif fact.fact_status == "UNPARSED":
                        unparsed += 1
                    facts.append(fact.row())
            if not complete:
                # 부분 수집은 파티션을 만들지 않는다. 만들면 다음 재개가 그 날을
                # "이미 수집됨"으로 건너뛰어 나머지 원문이 영구히 빠진다.
                sec.notes.append(
                    f"{market}/{day}: 부분 수집(원문 {len(facts):,} fact) — 파티션을 만들지 않는다"
                    "(다음 실행에서 이 날을 다시 받는다)"
                )
                continue
            if not facts:
                sec.notes.append(f"{market}/{day}: fact 0건 — 파티션을 만들지 않는다")
                continue
            result = store.write(
                "dart_filing_fact", market, day, facts,
                source=f"dart:document.xml?n={len(targets)}", overwrite=overwrite or damaged,
                extra={
                    "parser_version": "dart-fact-v1",
                    "fact_types": "+".join(sorted({t for _, t in targets})),
                    "parsed": str(parsed), "failed": str(failed), "unparsed": str(unparsed),
                    "empty_docs": str(empty_docs),
                },
            )
            if result.written:
                sec.written.append(f"dart_filing_fact/{market}/{day}")
                sec.rows += result.rows
        sec.notes.append(f"대상 공시 {fact_targets:,}건")

    # -- 3 재무 ---------------------------------------------------------
    if "fin" in chosen:
        sec = section("fin")
        if not years:
            sec.notes.append("연도를 주지 않아 재무 단계를 건너뛴다(--years)")
        for market in markets:
            codes = codes_by_market.get(market, [])
            chunks = [codes[i:i + MAX_MULTI_COMPANIES] for i in range(0, len(codes), MAX_MULTI_COMPANIES)]
            for year in years:
                for reprt_code, dataset in sorted(REPRT_CODES.items()):
                    if not reprt_code:
                        continue
                    # 결산일 파티션은 **여러 묶음의 행을 담는다**. 묶음 완료를 따로
                    # 세지 않으면 부분 실행이 만든 파티션이 "완료"로 보여 나머지
                    # 묶음의 행이 영구히 사라진다.
                    if overwrite or checkpoint is None:
                        pending = list(enumerate(chunks))
                    else:
                        pending = [
                            (index, chunk) for index, chunk in enumerate(chunks)
                            if not checkpoint.is_done(_fin_unit(market, year, reprt_code, index))
                        ]
                    if not pending:
                        sec.skipped.append(f"{dataset}/{market}/{year}/{reprt_code}")
                        continue
                    empty_units = 0
                    for index, chunk in pending:
                        if max_units is not None and sec.calls >= max_units:
                            sec.notes.append(
                                f"max_units={max_units} 도달 — {market} {year}/{reprt_code} 묶음 "
                                f"{index}/{len(chunks)}에서 멈춤(남은 묶음은 pending)"
                            )
                            break
                        try:
                            call_budget()
                            sec.calls += 1
                            payload = client.multi_account(year, reprt_code, chunk)
                        except _StopRun:
                            out(f"  ! {report.stopped_reason}")
                            break
                        except DartError as exc:
                            sec.errors.append(f"{market}/{year}/{reprt_code}: {exc}")
                            if fail_fast:
                                raise
                            continue
                        fin_rows = fin_rows_from_multi_account(
                            payload, bsns_year=year, reprt_code=reprt_code,
                            acc_mt_by_corp=acc_mt_by_corp or {},
                            ticker_by_corp=ticker_by_corp or stock_index or {},
                            collected_on=moment.date(),
                        )
                        if not fin_rows:
                            empty_units += 1     # 빈 응답도 이 묶음의 사실이다
                        else:
                            by_end: Dict[str, List[Dict[str, str]]] = {}
                            for fin in fin_rows:
                                by_end.setdefault(fin.fiscal_end.isoformat(), []).append(fin.row())
                            for fiscal_end, rows in sorted(by_end.items()):
                                existing, damaged = ([], False) if overwrite else _read_partition(
                                    store, dataset, market, fiscal_end
                                )
                                final = _merge_fin_rows(existing, rows)
                                if existing and final == existing:
                                    sec.skipped.append(f"{dataset}/{market}/{fiscal_end}")
                                else:
                                    result = store.write(
                                        dataset, market, fiscal_end, final,
                                        source=f"dart:fnlttMultiAcnt?{year}/{reprt_code}",
                                        overwrite=overwrite or damaged or bool(existing),
                                        extra={
                                            "reprt_code": reprt_code,
                                            "fs_div": "+".join(sorted({r["fs_div"] for r in final})),
                                            "bsns_year": str(year),
                                            "companies": str(len({r["corp_code"] for r in final})),
                                        },
                                    )
                                    if result.written:
                                        sec.written.append(f"{dataset}/{market}/{fiscal_end}")
                                        sec.rows += max(0, result.rows - len(existing))
                        # 묶음 완료는 그 묶음의 행이 파티션에 기록된 뒤에만 표시한다.
                        if checkpoint is not None:
                            checkpoint.mark(_fin_unit(market, year, reprt_code, index))
                    out(f"{dataset} {market} {year}: {sec.rows:,}행 누적(호출 {sec.calls}회)")
                    if empty_units:
                        sec.notes.append(f"{market}/{year}/{reprt_code}: 빈 응답 {empty_units}묶음")

    if checkpoint is not None:
        checkpoint.save()
    report.finished_at = moment.isoformat(timespec="seconds")
    out(report.summary())
    for section_report in report.stages.values():
        for note in section_report.notes:
            out(f"  · {note}")
        for name in section_report.skipped:
            out(f"  · 건너뜀 {name}")
        for name in section_report.empty:
            out(f"  · 빈 응답 {name}")
        for err in section_report.errors:
            out(f"  x {err}")
    out(f"저장 위치 {store.root} ({store.format})")
    return report


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _parse_counts(value: Optional[str]) -> Optional[Dict[str, int]]:
    if not value:
        return None
    out: Dict[str, int] = {}
    for part in value.split(","):
        if not part.strip():
            continue
        if "=" not in part:
            raise ValueError(f"--corp-counts 형식은 KOSPI=935,KOSDAQ=1837 이다: {part!r}")
        key, number = part.split("=", 1)
        out[key.strip().upper()] = int(number.strip())
    return out


def _parse_years(value: Optional[str]) -> Tuple[int, ...]:
    if not value:
        return ()
    text = value.strip()
    if "-" in text:
        lo, hi = text.split("-", 1)
        return tuple(range(int(lo), int(hi) + 1))
    return tuple(int(part) for part in text.split(",") if part.strip())


def _load_corp_codes_json(path: str) -> Dict[str, List[str]]:
    """``--corp-codes-json`` — ``{"KOSPI": ["00000001", ...], "KOSDAQ": [...]}``.

    마스터·corp_map이 없거나 목록을 사람이 고정하려는 때 쓰는 명시 우회로다.
    형식이 틀리면 설정 오류(종료 코드 2)로 멈춘다.
    """

    target = Path(path)
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"--corp-codes-json을 읽지 못했다({path}): {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"--corp-codes-json 최상위는 객체다: {{'KOSPI': [...], 'KOSDAQ': [...]}} ({path})")
    out: Dict[str, List[str]] = {}
    for market, codes in payload.items():
        if not isinstance(codes, list):
            raise ValueError(f"--corp-codes-json의 {market!r}는 배열이다: {path}")
        checked: List[str] = []
        for code in codes:
            text = str(code).strip()
            if not _eight_digit(text):
                raise ValueError(f"corp_code는 8자리 숫자다: {code!r} ({path})")
            checked.append(text)
        out[str(market).strip().upper()] = checked
    if not out:
        raise ValueError(f"--corp-codes-json이 비었다: {path}")
    return out


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m data.backfill_dart",
        description="OpenDART 원장·fact·재무를 파티션으로 백필한다(AF-G0 2순위).",
    )
    parser.add_argument("--stage", choices=("all",) + STAGES, default="all")
    parser.add_argument("--from", dest="start", default="2015-01-01", help="시작일 YYYY-MM-DD")
    parser.add_argument("--to", dest="end", default=None, help="끝일 YYYY-MM-DD (기본 오늘)")
    parser.add_argument("--markets", default=",".join(MARKETS))
    parser.add_argument("--years", default="", help="재무 사업연도(2015-2026 또는 2024,2025)")
    parser.add_argument("--corp-counts", default=None, help="계획용 시장별 법인 수(KOSPI=935,KOSDAQ=1837)")
    parser.add_argument("--corp-codes-json", default=None,
                        help='시장별 법인 목록을 직접 고정한다: {"KOSPI": ["00000001"], "KOSDAQ": [...]}')
    parser.add_argument("--expected-facts", type=int, default=None, help="계획용 대상 공시 건수(실측값)")
    parser.add_argument("--root", default=None, help="저장 루트(기본 kr-alpha-finder/data/_store)")
    parser.add_argument("--format", choices=("parquet", "csv"), default=None)
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--dry-run", action="store_true", help="계획만(호출 0회·키 불필요)")
    parser.add_argument("--fail-fast", action="store_true")
    parser.add_argument("--interval", type=float, default=DEFAULT_THROTTLE_SECONDS)
    parser.add_argument("--daily-limit", type=int, default=DAILY_CALL_LIMIT)
    parser.add_argument("--state-dir", default=None)
    parser.add_argument("--now", default=None, help="실행 시각 고정(ISO8601)")
    parser.add_argument("--max-units", type=int, default=None, help="이번 실행에서 부를 최대 단위(시험 실행)")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        start = _parse_day(args.start)
        end = _parse_day(args.end) if args.end else _now().date()
        markets = tuple(m.strip().upper() for m in args.markets.split(",") if m.strip())
        years = _parse_years(args.years)
        counts = _parse_counts(args.corp_counts)
        corp_codes = _load_corp_codes_json(args.corp_codes_json) if args.corp_codes_json else None
        moment = datetime.fromisoformat(args.now) if args.now else None
        if any(m not in MARKETS for m in markets):
            raise ValueError(f"알 수 없는 시장: {markets} (가능: {MARKETS})")
        if end < start:
            raise ValueError(f"끝 날짜가 시작보다 빠르다: {start} > {end}")
    except ValueError as exc:
        parser.error(str(exc))
        return 2

    root = Path(args.root) if args.root else Path(__file__).resolve().parent / "_store"
    try:
        store = SnapshotStore(root, format=args.format)
    except StoreError as exc:
        print(f"저장소 설정 오류: {exc}", file=sys.stderr)
        return 2

    if not args.dry_run:
        try:
            client = OpenDartClient()
        except DartError as exc:
            print(f"OpenDART 클라이언트 오류: {exc}", file=sys.stderr)
            return 2
    else:
        client = None  # type: ignore[assignment]

    state_dir = Path(args.state_dir) if args.state_dir else root / "_state"
    budget = CallBudget(capacity=args.daily_limit, label="DART",
                        state_path=state_dir / "call_counter_dart.json")
    checkpoint = Checkpoint(path=state_dir / "backfill_dart_checkpoint.json", label="dart-backfill")

    # 시장별 법인 목록을 **실행 전에** 만든다. 만들지 못하면 수집을 시작하지 않는다.
    # (dry-run은 계획만 내므로 목록이 없어도 실측 법인 수로 계산한다.)
    chosen = STAGES if args.stage == "all" else (args.stage,)
    universe: Optional[CorpUniverse] = None
    if corp_codes is not None or "filing" in chosen or "fin" in chosen:
        try:
            universe = build_corp_universe(
                store, markets=markets, start=start, end=end, corp_codes_by_market=corp_codes,
            )
        except CorpUniverseError as exc:
            if args.dry_run:
                print(f"  · 법인 목록을 만들지 못했다(계획은 실측 법인 수로 낸다): {exc}")
            elif "corp_map" in chosen and corp_codes is None:
                # 이번 실행이 매핑 스냅샷을 먼저 받으므로 목록은 그 뒤에 만든다.
                print(f"  · 법인 목록은 이번 실행의 corp_map 단계 뒤에 만든다 — {exc}")
            else:
                print(f"DART 법인 목록 오류: {exc}", file=sys.stderr)
                return 2
        else:
            for note in universe.notes:
                print(f"  · {note}")

    counts_source = "실측 2026-12-07"
    if counts is not None:
        counts_source = "--corp-counts"
    elif universe is not None:
        counts = dict(universe.counts)
        counts_source = "저장소 유니버스(dart_corp_map × KRX 마스터)"

    try:
        report = run_dart_backfill(
            client, store, stage=args.stage, start=start, end=end, markets=markets,
            years=years, corp_counts=counts, expected_facts=args.expected_facts,
            corp_codes_by_market={m: list(codes) for m, codes in universe.by_market.items()} if universe else None,
            corp_counts_source=counts_source,
            overwrite=args.overwrite, fail_fast=args.fail_fast, dry_run=args.dry_run,
            request_interval=args.interval, now=moment,
            budget=budget if not args.dry_run else None,
            checkpoint=checkpoint if not args.dry_run else None,
            max_units=args.max_units,
        )
    except CorpUniverseError as exc:
        print(f"DART 법인 목록 오류: {exc}", file=sys.stderr)
        return 2
    except (ValueError, DartError, StoreError) as exc:
        print(f"DART 백필 중단: {exc}", file=sys.stderr)
        return 1
    if report.stopped_reason:
        return 1
    return 0 if report.error_count == 0 else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
