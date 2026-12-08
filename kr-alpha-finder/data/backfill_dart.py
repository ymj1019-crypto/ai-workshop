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
- **``corp_code`` 필수**: ``list.json``에 ``corp_code``를 넣지 않으면 검색기간이
  3개월로 제한된다. 법인별로 부르고, 범위가 3개월을 넘어도 자동 분할된다.
- **``last_reprt_at``은 비운다(N)** — ``Y``면 정정 전 원공시가 사라져 과거를
  재현할 수 없다.
- **빈 응답은 파티션을 만들지 않는다** — 공시 0건은 정상이므로 ``EMPTY_OK``로
  세고, 휴장일과 수집 실패를 구분한다.
- **일일 호출 카운터(80%/95%)·체크포인트·0.65초 스로틀**을 모든 단계에 건다.
  429와 ``020``은 재시도하지 않는다(재시도는 한도만 태운다).
- **dry-run이 비용 계획이다**: 단계별·시장별 호출 수와 일별 누적을 출력하고,
  실측 전 값은 **[미측정]**으로 남긴다(추정으로 채우지 않는다).
- 종료 코드: ``0`` 정상, ``1`` 수집 오류, ``2`` 설정 오류.
"""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Tuple

try:  # 패키지로 쓸 때
    from .dart_facts import FactRow, detect_fact_type, parse_document_facts
    from .dart_fin import REPRT_CODES, fin_rows_from_multi_account
    from .dart_ledger import (
        PBLNTF_TYPES,
        FilingRow,
        filing_from_list_row,
        link_corrections,
        merge_duplicate_filings,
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
        PBLNTF_TYPES,
        FilingRow,
        filing_from_list_row,
        link_corrections,
        merge_duplicate_filings,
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
        lines.append(f"    · {market} 법인 {plan.corp_counts.get(market, 0):,} (실측 2026-12-07, --corp-counts로 교체)")
    lines.append(f"    · list.json 유형당 평균 {ASSUMED_PAGES_PER_TYPE}페이지 [설계 가정]")
    lines.append(f"    · 일 한도 {capacity:,}(OpenDART 개인 키) · 80% 경고·95% 정지 · 간격 {DEFAULT_THROTTLE_SECONDS}s")
    if capacity:
        lines.append(
            f"  총 {plan.total_calls:,}회 = 한도의 {plan.limit_ratio(capacity):.1%} → "
            f"최소 {plan.days_needed(capacity)}일"
        )
    lines.append("  · 파티션 단위 재개: 이미 있는 (시장, 접수일/결산일)은 호출하지 않는다")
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
) -> DartReport:
    """단계를 골라 수집한다. ``dry_run``이면 계획만 출력하고 호출은 0회다."""

    moment = now or _now()
    chosen = STAGES if stage == "all" else (stage,)
    report = DartReport(started_at=moment.isoformat(timespec="seconds"))
    plan = plan or plan_dart_backfill(
        stage=stage, start=start, end=end, markets=markets,
        corp_counts=corp_counts, years=years, expected_facts=expected_facts,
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
        market: [str(c) for c in (corp_codes_by_market or {}).get(market, ()) if str(c).strip()]
        for market in markets
    }
    if "filing" in chosen or "fin" in chosen:
        missing = [m for m in markets if not codes_by_market.get(m)]
        if missing:
            raise ValueError(
                f"corp_code 목록이 없다: {', '.join(missing)} — dart_corp_map과 KRX 마스터로 "
                "시장별 매핑을 먼저 만들거나 --corp-codes-json을 주라"
            )

    # -- 1 공시 원장 ----------------------------------------------------
    if "filing" in chosen:
        sec = section("filing")
        for market in markets:
            codes = codes_by_market.get(market, [])
            range_key = f"filing/{market}/{_iso(start)}_{_iso(end)}"
            if checkpoint is not None and checkpoint.is_done(range_key) and not overwrite:
                sec.notes.append(f"{market}: 이미 수집한 범위({_iso(start)}~{_iso(end)}) — HTTP 0회")
                continue
            collected: List[FilingRow] = []
            for index, corp_code in enumerate(codes, start=1):
                if max_units is not None and sec.calls >= max_units:
                    sec.notes.append(f"max_units={max_units} 도달 — {market} {index-1}/{len(codes)}에서 멈춤")
                    break
                done_key = f"filing/{market}/{_iso(start)}_{_iso(end)}/{corp_code}"
                if checkpoint is not None and checkpoint.is_done(done_key) and not overwrite:
                    continue
                for pblntf_ty in PBLNTF_TYPES:
                    try:
                        call_budget()
                        sec.calls += 1
                        raw_rows = client.list_filings_guarded(
                            start, end, corp_code=corp_code, pblntf_ty=pblntf_ty,
                        )
                    except _StopRun:
                        out(f"  ! {report.stopped_reason}")
                        break
                    except DartNoDataError:
                        continue
                    except DartError as exc:
                        sec.errors.append(f"{market}/{corp_code}/{pblntf_ty}: {exc}")
                        if fail_fast:
                            raise
                        continue
                    for raw in raw_rows:
                        collected.append(
                            filing_from_list_row(
                                raw, pblntf_ty=pblntf_ty, corp_map=stock_index,
                                collected_at=moment.isoformat(timespec="seconds"),
                            )
                        )
                if checkpoint is not None:
                    checkpoint.mark(done_key)
            if not collected:
                sec.notes.append(f"{market}: 공시 0건(EMPTY_OK) — 파티션을 만들지 않는다")
                continue
            try:
                merged = link_corrections(merge_duplicate_filings(collected))
            except Exception as exc:  # DartLedgerError
                sec.errors.append(f"{market}: 원장 병합 실패 — {exc}")
                continue
            by_day: Dict[str, List[Dict[str, str]]] = {}
            for row in merged:
                by_day.setdefault(row.rcept_dt.isoformat(), []).append(row.row())
            for day, rows in sorted(by_day.items()):
                collected_already, damaged = _resume_state(store, "dart_filing", market, day)
                if not overwrite and collected_already:
                    sec.skipped.append(f"dart_filing/{market}/{day}")
                    continue
                result = store.write(
                    "dart_filing", market, day, rows,
                    source=f"dart:list.json?corp={len(codes)}&ty={'+'.join(PBLNTF_TYPES)}",
                    overwrite=overwrite or damaged,
                    extra={
                        "pblntf_ty": "+".join(PBLNTF_TYPES),
                        "bgn_de": _iso(start).replace("-", ""),
                        "end_de": _iso(end).replace("-", ""),
                        "total_count": str(len(rows)),
                        "corp_scope": str(len(codes)),
                    },
                )
                if result.written:
                    sec.written.append(f"dart_filing/{market}/{day}")
                    sec.rows += result.rows
            if checkpoint is not None:
                checkpoint.mark(range_key)
            out(f"dart_filing {market}: {len(merged):,}행 → {len(by_day)}개 접수일")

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
            parsed = failed = unparsed = 0
            for row, fact_type in targets:
                if max_units is not None and sec.calls >= max_units:
                    break
                done_key = f"facts/{row['rcept_no']}"
                if checkpoint is not None and checkpoint.is_done(done_key) and not overwrite:
                    continue
                try:
                    call_budget()
                    sec.calls += 1
                    bundle = client.document(row["rcept_no"])
                except _StopRun:
                    break
                except DartError as exc:
                    failed += 1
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
                if checkpoint is not None:
                    checkpoint.mark(done_key)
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
                    empty_units = 0
                    for chunk in chunks:
                        if max_units is not None and sec.calls >= max_units:
                            break
                        try:
                            call_budget()
                            sec.calls += 1
                            payload = client.multi_account(year, reprt_code, chunk)
                        except _StopRun:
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
                            empty_units += 1
                            continue
                        by_end: Dict[str, List[Dict[str, str]]] = {}
                        for fin in fin_rows:
                            by_end.setdefault(fin.fiscal_end.isoformat(), []).append(fin.row())
                        for fiscal_end, rows in sorted(by_end.items()):
                            collected_already, damaged = _resume_state(store, dataset, market, fiscal_end)
                            if not overwrite and collected_already:
                                sec.skipped.append(f"{dataset}/{market}/{fiscal_end}")
                                continue
                            result = store.write(
                                dataset, market, fiscal_end, rows,
                                source=f"dart:fnlttMultiAcnt?{year}/{reprt_code}", overwrite=overwrite or damaged,
                                extra={
                                    "reprt_code": reprt_code,
                                    "fs_div": "+".join(sorted({r["fs_div"] for r in rows})),
                                    "bsns_year": str(year),
                                    "companies": str(len(chunk)),
                                },
                            )
                            if result.written:
                                sec.written.append(f"{dataset}/{market}/{fiscal_end}")
                                sec.rows += result.rows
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

    try:
        report = run_dart_backfill(
            client, store, stage=args.stage, start=start, end=end, markets=markets,
            years=years, corp_counts=counts, expected_facts=args.expected_facts,
            overwrite=args.overwrite, fail_fast=args.fail_fast, dry_run=args.dry_run,
            request_interval=args.interval, now=moment,
            budget=budget if not args.dry_run else None,
            checkpoint=checkpoint if not args.dry_run else None,
            max_units=args.max_units,
        )
    except (ValueError, DartError, StoreError) as exc:
        print(f"DART 백필 중단: {exc}", file=sys.stderr)
        return 1
    if report.stopped_reason:
        return 1
    return 0 if report.error_count == 0 else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
