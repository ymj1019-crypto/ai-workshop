#!/usr/bin/env python3
"""AF-G0 백필 CLI — 날짜 범위를 걸어 KRX 원본을 날짜별 파티션으로 쌓는다.

    # 키는 환경변수로 (리포지토리에 두지 않는다)
    set -a; . /workspace/.secrets/krx.env; set +a

    # 1년치 일별 시세 + 지수 + 종목 마스터
    python3 -m data.backfill --from 2025-12-01 --to 2026-12-07

    # 실행 계획만 보기(호출 없음) — 예상 호출 수가 실제와 ±0으로 맞는다
    python3 -m data.backfill --from 2026-12-01 --to 2026-12-07 --dry-run

설계 규칙 (AF-G0 1순위 F1~F5·F9)

- **휴장 판정은 표로, 빈 응답은 3분기**: 휴장표(:mod:`data.krx_calendar`)와
  대조해 ``휴장 / 데이터없음(pending) / 장애(fault)`` 로 나눈다. ``pending``은
  "오늘"이 아니라 **"그 날의 데이터가 아직 게시 전"**(익영업일 08:00 KST)이다.
  표에 없는 날의 빈 응답은 **오류로 승격**한다 — 조용히 휴장으로 만들지 않는다.
- **시세 2종을 먼저 부른다(F1)**: 둘 다 비면 그날은 끝낸다(지수·마스터 호출 0).
  그래서 1년치 호출이 ``거래일 249×7 + 휴장 17×2 = 1,777회`` 로 떨어진다.
  보고서(1,777회)와 코드가 같은 수를 낸다.
- **dry-run이 비용 계획이다(F2)**: 거래일·휴장·주말·보류 일수, 데이터셋별 호출
  수, 일별 누적(일 한도 대비 %), 마스터 2종을 출력하고 실제 호출 수와 ±0으로
  맞는다. 같은 계획 함수를 실제 실행이 그대로 쓴다.
- **재개 판정이 해시를 본다(F5)**: 기본값이 ``verify()``다. 잘린 파티션은
  "이미 수집됨"으로 건너뛰지 않고 **다시 받아 고친다**(``복구``). 백필이 끝나면
  요청한 데이터셋의 전 파티션 해시를 검사한다(``--skip-audit``로 생략).
- **시계 주입(F9)**: ``now``를 주입하지 않으면 실제 시각을 쓰지만, 테스트·검증은
  항상 ``now``를 넘긴다. 그래서 어떤 시각에 돌려도 결과가 같다.
- **재개 가능**: 파티션마다 매니페스트가 있으므로 같은 명령을 다시 돌리면
  이미 받은 날짜는 HTTP 호출 없이 건너뛴다. 중간에 죽어도 손실이 없다.
  체크포인트(``_state/backfill_checkpoint.json``)는 **휴장으로 확인된 날**을
  기억해 재실행에서 그 확인 호출(2회)을 아낀다.
- **주말은 호출하지 않는다**(로컬 판정). 공휴일은 표로 알므로 **표에 있으면
  시세 2종만 확인**하고 끝낸다(표와 응답이 어긋나면 경고를 남기고 거래일로 둔다).
- **마스터는 거래일마다**: 상장·폐지가 어느 날 생기므로 기준일별 상장 유니버스를
  거래일마다 남겨야 AF-G0의 PIT 유니버스가 복원된다(연 2×250 콜, 파티션당 수십 KB).
- **안전장치**: 일일 호출 카운터(80% 경고·95% 정지)·0.65초 스로틀. 429는
  재시도하지 않는다(KRX 일일 한도 초과 — 재시도는 한도만 태운다).
"""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

try:  # 패키지로 쓸 때
    from .krx_calendar import (
        FAULT,
        HOLIDAY,
        KST,
        PENDING,
        TRADING,
        UNKNOWN,
        WEEKEND,
        KrxCalendar,
        default_calendar,
    )
    from .krx_client import (
        DATASETS,
        INDEX_DATASET,
        MASTER_DATASET,
        QUOTES_DATASET,
        Endpoint,
        KRXClient,
        KRXError,
        endpoints_for,
    )
    from .safety import (
        DAILY_LIMITS,
        DEFAULT_THROTTLE_SECONDS,
        CallBudget,
        CallBudgetExceeded,
        Checkpoint,
        Throttle,
    )
    from .store import EmptyPartitionError, SnapshotStore, StoreError, StoreIntegrityError
except ImportError:  # pragma: no cover - `python3 data/backfill.py` 직접 실행
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from data.krx_calendar import (  # type: ignore[no-redef]
        FAULT,
        HOLIDAY,
        KST,
        PENDING,
        TRADING,
        UNKNOWN,
        WEEKEND,
        KrxCalendar,
        default_calendar,
    )
    from data.krx_client import (  # type: ignore[no-redef]
        DATASETS,
        INDEX_DATASET,
        MASTER_DATASET,
        QUOTES_DATASET,
        Endpoint,
        KRXClient,
        KRXError,
        endpoints_for,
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
        EmptyPartitionError,
        SnapshotStore,
        StoreError,
        StoreIntegrityError,
    )


WEEKDAY_KO = ("월", "화", "수", "목", "금", "토", "일")

#: 게시 규칙. 예전 ``PUBLISH_CUTOFF = 18:00``(당일 장 마감 후 게시) 가정은
#: **근거가 틀렸다** — KRX FAQ는 전일 데이터를 **다음 영업일 08:00**에 게시한다.
#: 시각 계산은 :mod:`data.krx_calendar`가 한다(``publication_deadline``).
PUBLISH_RULE = "익영업일 08:00 KST"

#: 원천별 일일 호출 한도(KRX 약관 제8조④: 키당 1일 10,000회).
DAILY_CALL_LIMIT = DAILY_LIMITS["KRX"]

#: ``--to``를 주지 않았을 때 쓰는 "오늘"(주입 가능).
def _today() -> date:
    return datetime.now(KST).date()


def _now() -> datetime:
    return datetime.now(KST)


class _StopRun(Exception):
    """일일 호출 한도 정지처럼 그날 실행을 끝내야 하는 신호(내부용)."""


def _parse_day(value: str) -> date:
    text = value.strip()
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"날짜 형식이 아니다(YYYY-MM-DD): {value!r}")


def _iso(day: date) -> str:
    return day.strftime("%Y-%m-%d")


def _label(endpoint: Endpoint) -> str:
    return f"{endpoint.dataset}:{endpoint.market}"


def _stamp(day: date) -> str:
    return f"{_iso(day)} ({WEEKDAY_KO[day.weekday()]})"


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------


@dataclass
class DayReport:
    """하루치 결과.

    ``status``가 그 날의 판정이다: ``TRADING`` / ``HOLIDAY`` / ``PENDING`` /
    ``FAULT`` (주말은 리포트를 만들지 않는다).
    """

    day: date
    status: str = ""
    stored: Dict[str, int] = field(default_factory=dict)   # label -> rows
    skipped: List[str] = field(default_factory=list)       # 이미 수집됨(해시 확인)
    empty: List[str] = field(default_factory=list)         # 빈 응답
    errors: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    repaired: List[str] = field(default_factory=list)      # 손상 파티션 재수집
    calls: int = 0

    @property
    def market_open(self) -> bool:
        return self.status == TRADING

    @property
    def pending(self) -> bool:
        return self.status == PENDING

    @property
    def is_holiday(self) -> bool:
        return self.status == HOLIDAY

    @property
    def is_fault(self) -> bool:
        return self.status == FAULT

    @property
    def suspicious(self) -> List[str]:
        """시장은 열렸는데 빈 응답이 온 데이터셋(데이터 구멍 후보)."""

        return list(self.empty) if self.market_open else []

    def line(self) -> str:
        stamp = _stamp(self.day)
        if self.status == PENDING:
            return f"{stamp} 보류 — 데이터 없음(게시 전). 다음 실행에서 채워진다"
        if self.status == HOLIDAY:
            return f"{stamp} 휴장 — 저장 없음"
        if self.status == FAULT:
            return f"{stamp} 장애 — 오류 {len(self.errors)}건 (휴장으로 처리하지 않았다)"
        if not self.stored and not self.skipped:
            return f"{stamp} 실패 — 오류 {len(self.errors)}건"
        rows = sum(self.stored.values())
        parts = [f"저장 {len(self.stored)}개 파티션/{rows:,}행"]
        if self.skipped:
            parts.append(f"건너뜀 {len(self.skipped)}")
        if self.repaired:
            parts.append(f"복구 {len(self.repaired)}")
        if self.empty and self.market_open:
            parts.append(f"빈 응답 {len(self.empty)}")
        if self.errors:
            parts.append(f"오류 {len(self.errors)}")
        return f"{stamp} " + " · ".join(parts)


@dataclass
class BackfillReport:
    start: date
    end: date
    days: List[DayReport] = field(default_factory=list)
    started_at: str = ""
    finished_at: str = ""
    http_calls: int = 0
    calls_by_dataset: Dict[str, int] = field(default_factory=dict)
    plan: Optional["BackfillPlan"] = None
    audit_checked: int = 0
    audit_failures: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    stopped_reason: str = ""

    # -- 집계 ------------------------------------------------------------
    @property
    def stored_rows(self) -> int:
        return sum(sum(day.stored.values()) for day in self.days)

    @property
    def stored_partitions(self) -> int:
        return sum(len(day.stored) for day in self.days)

    @property
    def repaired_partitions(self) -> int:
        return sum(len(day.repaired) for day in self.days)

    @property
    def error_count(self) -> int:
        return sum(len(day.errors) for day in self.days)

    @property
    def trading_days(self) -> int:
        return sum(1 for day in self.days if day.status == TRADING)

    @property
    def holidays(self) -> int:
        return sum(1 for day in self.days if day.status == HOLIDAY)

    @property
    def pending_days(self) -> int:
        return sum(1 for day in self.days if day.status == PENDING)

    @property
    def fault_days(self) -> int:
        return sum(1 for day in self.days if day.status == FAULT)

    def summary(self) -> str:
        parts = [
            f"기간 {_iso(self.start)} ~ {_iso(self.end)}",
            f"거래일 {self.trading_days}일",
            f"휴장 {self.holidays}일",
        ]
        if self.pending_days:
            parts.append(f"보류 {self.pending_days}일")
        if self.fault_days:
            parts.append(f"장애 {self.fault_days}일")
        parts += [
            f"저장 {self.stored_partitions}개 파티션/{self.stored_rows:,}행",
        ]
        if self.repaired_partitions:
            parts.append(f"복구 {self.repaired_partitions}")
        parts += [
            f"오류 {self.error_count}건",
            f"HTTP {self.http_calls}회",
        ]
        if self.audit_checked:
            parts.append(f"무결성 {self.audit_checked}개 검사/실패 {len(self.audit_failures)}")
        return " · ".join(parts)


# ---------------------------------------------------------------------------
# plan (dry-run) — 실제 실행과 같은 함수가 호출 수를 센다
# ---------------------------------------------------------------------------


@dataclass
class DayPlan:
    day: date
    kind: str            # WEEKEND / HOLIDAY / TRADING / PENDING / UNKNOWN
    calls: int = 0
    by_label: Dict[str, int] = field(default_factory=dict)
    note: str = ""


@dataclass
class BackfillPlan:
    start: date
    end: date
    datasets: Sequence[str]
    days: List[DayPlan] = field(default_factory=list)
    by_dataset: Dict[str, int] = field(default_factory=dict)
    skipped_units: int = 0
    now: datetime = field(default_factory=_now)

    @property
    def total_calls(self) -> int:
        return sum(day.calls for day in self.days)

    @property
    def max_day_calls(self) -> int:
        return max((day.calls for day in self.days), default=0)

    @property
    def trading_days(self) -> int:
        return sum(1 for day in self.days if day.kind in (TRADING, UNKNOWN))

    @property
    def holidays(self) -> int:
        return sum(1 for day in self.days if day.kind == HOLIDAY)

    @property
    def weekends(self) -> int:
        return sum(1 for day in self.days if day.kind == WEEKEND)

    @property
    def pending_days(self) -> int:
        return sum(1 for day in self.days if day.kind == PENDING)

    @property
    def unknown_days(self) -> int:
        return sum(1 for day in self.days if day.kind == UNKNOWN)

    def limit_ratio(self, capacity: int = DAILY_CALL_LIMIT) -> float:
        return self.total_calls / capacity if capacity else 0.0


def plan_backfill(
    store: "SnapshotStore | None",
    start: "str | date",
    end: "str | date",
    *,
    datasets: Sequence[str] = DATASETS,
    calendar: Optional[KrxCalendar] = None,
    now: Optional[datetime] = None,
    overwrite: bool = False,
) -> BackfillPlan:
    """호출 없이 "무엇을 몇 번 부를지"를 계산한다.

    실제 실행(:func:`run_backfill`)과 **같은 규칙**을 쓴다. 그래서
    ``--dry-run`` 예상 호출 수와 실제 호출 수가 ±0으로 맞는다(F2).

    한 가지 예외: **손상(해시 불일치) 파티션**은 계획 단계에서 모른다(계획이 파일을
    읽지 않으니까). 그런 파티션이 있으면 실제 실행이 복구 호출만큼 더 부른다.
    """

    cal = calendar or default_calendar()
    start_day = start if isinstance(start, date) else _parse_day(str(start))
    end_day = end if isinstance(end, date) else _parse_day(str(end))
    if end_day < start_day:
        raise ValueError(f"끝 날짜가 시작보다 빠르다: {start_day} > {end_day}")
    unknown = [name for name in datasets if name not in DATASETS]
    if unknown:
        raise ValueError(f"알 수 없는 데이터셋: {', '.join(unknown)} (가능: {', '.join(DATASETS)})")

    moment = now or _now()
    order = [name for name in (QUOTES_DATASET, INDEX_DATASET, MASTER_DATASET) if name in datasets]
    phase_endpoints = {name: endpoints_for(name) for name in order}
    probe_dataset = order[0] if order else None

    plan = BackfillPlan(start=start_day, end=end_day, datasets=tuple(datasets), now=moment)

    def collected(endpoint: Endpoint, day: date) -> bool:
        if store is None or overwrite:
            return False
        return store.is_collected(endpoint.dataset, endpoint.market, _iso(day)) is not None

    cursor = start_day
    while cursor <= end_day:
        kind = cal.status(cursor)
        plan_day = DayPlan(day=cursor, kind=kind)

        if kind == WEEKEND:
            plan.days.append(plan_day)
            cursor += timedelta(days=1)
            continue

        if kind == HOLIDAY:
            holiday = cal.holiday(cursor)
            plan_day.note = f"휴장표: {holiday.reason if holiday else ''}".strip()
            # 휴장은 시세 2종(또는 첫 데이터셋)만 확인하고 끝낸다 — 표와 응답을 대조한다.
            if probe_dataset and probe_dataset != MASTER_DATASET:
                for endpoint in phase_endpoints[probe_dataset]:
                    if not collected(endpoint, cursor):
                        plan_day.by_label[_label(endpoint)] = 1
            plan_day.calls = sum(plan_day.by_label.values())
            plan.days.append(plan_day)
            cursor += timedelta(days=1)
            continue

        # TRADING 또는 UNKNOWN(달력 미보장 → 거래일로 가정하고 표시)
        if kind == UNKNOWN:
            plan_day.note = "달력 미보장 — 거래일로 가정(휴장이면 오류로 보고된다)"
        published = cal.is_published(cursor, moment)
        wanted = order if published else ([probe_dataset] if probe_dataset else [])
        if not published:
            plan_day.kind = PENDING
            plan_day.note = f"보류 — 게시 시한({PUBLISH_RULE}) 이전"
        for name in wanted:
            for endpoint in phase_endpoints[name]:
                if not collected(endpoint, cursor):
                    plan_day.by_label[_label(endpoint)] = 1
        plan_day.calls = sum(plan_day.by_label.values())
        plan.days.append(plan_day)
        cursor += timedelta(days=1)

    for plan_day in plan.days:
        for label in plan_day.by_label:
            dataset = label.split(":", 1)[0]
            plan.by_dataset[dataset] = plan.by_dataset.get(dataset, 0) + 1
    plan.skipped_units = sum(
        1
        for plan_day in plan.days
        for name in order
        for endpoint in phase_endpoints[name]
        if store is not None and not overwrite and store.is_collected(endpoint.dataset, endpoint.market, _iso(plan_day.day))
    )
    return plan


def plan_lines(plan: BackfillPlan, *, capacity: int = DAILY_CALL_LIMIT, show_days: bool = True) -> List[str]:
    """dry-run 출력. 요약 → 데이터셋별 → 일별 누적 순서."""

    lines: List[str] = []
    lines.append(
        f"[dry-run] {_iso(plan.start)} ~ {_iso(plan.end)} · 데이터셋 {len(plan.datasets)}종 · "
        f"예상 호출 {plan.total_calls:,}회 (호출은 하지 않는다)"
    )
    weekday_count = len(plan.days) - plan.weekends
    lines.append(
        f"  기간: 평일 {weekday_count} · 거래일 {plan.trading_days} · 휴장 {plan.holidays} · "
        f"주말 {plan.weekends} · 보류 {plan.pending_days} · 달력미보장 {plan.unknown_days}"
    )
    order = [n for n in (QUOTES_DATASET, INDEX_DATASET, MASTER_DATASET) if n in plan.datasets]
    probe = order[0] if order else None
    lines.append("  데이터셋별 예상 호출")
    for name in order:
        per_day = len(endpoints_for(name))
        holiday_probe = plan.holidays if name == probe and name != MASTER_DATASET else 0
        lines.append(
            f"    · {name:<18} 하루 {per_day}회 · 거래일 {plan.trading_days * per_day:,}회"
            + (f" + 휴장 확인 {holiday_probe * per_day:,}회" if holiday_probe else "")
            + f" = {plan.by_dataset.get(name, 0):,}회"
        )
    if plan.skipped_units:
        lines.append(f"  이미 수집된 파티션 {plan.skipped_units:,}개 — 그만큼 호출하지 않는다")
    if capacity:
        lines.append(
            f"  일 최대 {plan.max_day_calls}회 (일 한도 {capacity:,}의 "
            f"{plan.max_day_calls / capacity:.2%}) · 총 {plan.total_calls:,}회 "
            f"(한도의 {plan.limit_ratio(capacity):.1%})"
        )
    if show_days:
        lines.append("  일별 누적")
        cumulative = 0
        for plan_day in plan.days:
            cumulative += plan_day.calls
            if plan_day.kind == WEEKEND:
                continue
            ratio = (plan_day.calls / capacity * 100) if capacity else 0.0
            note = f" — {plan_day.note}" if plan_day.note else ""
            lines.append(
                f"    {_stamp(plan_day.day)} {plan_day.kind:<7} {plan_day.calls}회 · "
                f"누적 {cumulative:,}회 (일 한도 {ratio:.2f}%){note}"
            )
    if MASTER_DATASET in plan.datasets:
        lines.append("  · 마스터 2종 포함(krx_stock_master: KOSPI·KOSDAQ)")
    return lines


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------


def run_backfill(
    client: "KRXClient",
    store: SnapshotStore,
    start: "str | date",
    end: "str | date",
    *,
    datasets: Sequence[str] = DATASETS,
    overwrite: bool = False,
    dry_run: bool = False,
    fail_fast: bool = False,
    out: Callable[[str], None] = print,
    sleep: Callable[[float], None] = time.sleep,
    request_interval: float = 0.0,
    now: Optional[datetime] = None,
    today: Optional[date] = None,
    calendar: Optional[KrxCalendar] = None,
    verify_existing: bool = True,
    audit: bool = True,
    budget: Optional[CallBudget] = None,
    checkpoint: Optional[Checkpoint] = None,
    show_plan_days: bool = True,
) -> BackfillReport:
    """범위를 걸어 수집한다. 반환값이 그대로 리포트다(출력과 별개로 검사 가능).

    ``now``가 이 함수의 유일한 시계다(주입하지 않으면 실제 시각). ``today``만
    주면 그 날 **12:00**으로 본다(구 API 호환용).
    """

    moment = now or (datetime.combine(today, datetime.min.time(), tzinfo=KST).replace(hour=12) if today else _now())
    cal = calendar or default_calendar()
    start_day = start if isinstance(start, date) else _parse_day(str(start))
    end_day = end if isinstance(end, date) else _parse_day(str(end))
    if end_day < start_day:
        raise ValueError(f"끝 날짜가 시작보다 빠르다: {start_day} > {end_day}")

    unknown = [name for name in datasets if name not in DATASETS]
    if unknown:
        raise ValueError(f"알 수 없는 데이터셋: {', '.join(unknown)} (가능: {', '.join(DATASETS)})")

    report = BackfillReport(
        start=start_day,
        end=end_day,
        started_at=moment.isoformat(timespec="seconds"),
    )
    plan = plan_backfill(
        store, start_day, end_day, datasets=datasets, calendar=cal, now=moment, overwrite=overwrite
    )
    report.plan = plan

    if dry_run:
        for line in plan_lines(plan, show_days=show_plan_days):
            out(line)
        out(f"  · 저장 위치 {store.root} ({store.format})")
        return report

    order = [name for name in (QUOTES_DATASET, INDEX_DATASET, MASTER_DATASET) if name in datasets]
    phase_endpoints = {name: endpoints_for(name) for name in order}
    probe_dataset = order[0] if order else None

    throttle = Throttle(interval=request_interval, sleep=sleep) if request_interval else None

    def note_warning(message: str) -> None:
        if message and message not in report.warnings:
            report.warnings.append(message)
            out(f"  ! {message}")

    def existing(endpoint: Endpoint, day: date) -> "tuple[bool, bool]":
        """(이미 있음, 손상) — 기본은 해시까지 확인한다(F5)."""

        if overwrite:
            return False, False
        manifest = store.is_collected(endpoint.dataset, endpoint.market, _iso(day), verify=False)
        if manifest is None:
            return False, False
        if not verify_existing:
            return True, False
        try:
            store.verify(endpoint.dataset, endpoint.market, _iso(day))
        except StoreIntegrityError:
            return False, True
        return True, False

    def fetch_and_store(endpoint: Endpoint, day: date, day_report: DayReport) -> None:
        label = _label(endpoint)
        partition_key = _iso(day)
        already, damaged = existing(endpoint, day)
        if damaged:
            day_report.notes.append(f"{label}: 손상 파티션(해시 불일치) — 다시 받아 고친다")
        elif already:
            day_report.skipped.append(label)
            if checkpoint is not None:
                checkpoint.mark_day(endpoint.dataset, endpoint.market, day, save=False)
            return
        if throttle is not None:
            throttle.wait()
        if budget is not None:
            try:
                note_warning(budget.note(1) or "")
            except CallBudgetExceeded as exc:
                report.stopped_reason = str(exc)
                day_report.status = FAULT
                day_report.errors.append(f"일일 호출 한도 정지 — {exc}")
                raise _StopRun(str(exc)) from exc
        try:
            page = client.fetch_daily(endpoint, partition_key)
        except KRXError as exc:
            report.http_calls += 1
            report.calls_by_dataset[endpoint.dataset] = report.calls_by_dataset.get(endpoint.dataset, 0) + 1
            day_report.calls += 1
            day_report.errors.append(f"{label}: {exc}")
            if fail_fast:
                raise
            return
        report.http_calls += 1
        day_report.calls += 1
        report.calls_by_dataset[endpoint.dataset] = report.calls_by_dataset.get(endpoint.dataset, 0) + 1

        if not page.is_trading_day:
            day_report.empty.append(label)
            return
        try:
            result = store.write(
                endpoint.dataset,
                endpoint.market,
                partition_key,
                page.rows,
                source=f"krx:{endpoint.path}?basDd={page.bas_dd}",
                overwrite=overwrite or damaged,
                extra={"endpoint": endpoint.path, "bas_dd": page.bas_dd},
            )
        except (EmptyPartitionError, StoreError, ValueError) as exc:
            day_report.errors.append(f"{label}: {exc}")
            if fail_fast:
                raise
            return
        if result.written:
            day_report.stored[label] = result.rows
            if damaged:
                day_report.repaired.append(label)
            if checkpoint is not None:
                checkpoint.mark_day(endpoint.dataset, endpoint.market, day, save=False)
        else:  # pragma: no cover - overwrite=False 경로는 existing()이 먼저 걸러낸다
            day_report.skipped.append(label)

    day = start_day
    holder: Dict[str, DayReport] = {}

    def emit(day_report: DayReport) -> None:
        report.days.append(day_report)
        out(day_report.line())
        for label in day_report.suspicious:
            out(f"    ! {label}: 시장은 열렸는데 빈 응답 — 데이터 구멍일 수 있다")
        for note in day_report.notes:
            out(f"    · {note}")
        for error in day_report.errors:
            out(f"    x {error}")

    while day <= end_day:
        kind = cal.status(day)
        if kind == WEEKEND:
            day += timedelta(days=1)
            continue

        day_report = DayReport(day=day)
        holder["report"] = day_report
        try:
            if kind == HOLIDAY:
                # 휴장표 + 체크포인트: 이미 "휴장"으로 확인한 날은 다시 부르지 않는다.
                holiday = cal.holiday(day)
                reason = holiday.reason if holiday else ""
                day_report.status = HOLIDAY
                if checkpoint is not None and checkpoint.is_done(f"holiday/{_iso(day)}"):
                    day_report.notes.append(
                        f"휴장표 확인({reason}) — 체크포인트에 확인 기록이 있어 호출을 생략했다"
                    )
                    emit(day_report)
                    day += timedelta(days=1)
                    continue
                probes = () if probe_dataset in (None, MASTER_DATASET) else phase_endpoints[probe_dataset]
                for endpoint in probes:
                    fetch_and_store(endpoint, day, day_report)
                if day_report.errors:
                    day_report.status = FAULT
                elif day_report.stored or day_report.repaired:
                    # 표에 있는데 데이터가 왔다 → 표를 갱신해야 한다. 거래일로 처리한다.
                    day_report.status = TRADING
                    day_report.notes.append(
                        f"휴장표에 있는 날({reason})인데 시세가 왔다 — 표를 갱신해야 한다(거래일로 처리)"
                    )
                    note_warning(f"{_iso(day)}: 휴장표와 응답 불일치(휴장표 → 데이터 있음)")
                    for name in order:
                        if name == probe_dataset or name == MASTER_DATASET:
                            continue
                        for endpoint in phase_endpoints[name]:
                            fetch_and_store(endpoint, day, day_report)
                else:
                    if checkpoint is not None:
                        checkpoint.mark(f"holiday/{_iso(day)}")
                    day_report.notes.append(f"휴장표 확인: {reason}")
                if day_report.status == TRADING and MASTER_DATASET in phase_endpoints and probe_dataset != MASTER_DATASET:
                    for endpoint in phase_endpoints[MASTER_DATASET]:
                        fetch_and_store(endpoint, day, day_report)
                elif MASTER_DATASET in phase_endpoints:
                    day_report.notes.append(
                        "종목 마스터: 휴장일이라 받지 않음 (휴장일엔 직전 상장 목록이 와서 중복 파티션이 된다)"
                    )
                day += timedelta(days=1)
                emit(day_report)
                continue

            # 거래일(또는 달력 미보장) — 시세 2종 선호출 → 둘 다 비면 그날 종료(F1)
            probes = phase_endpoints.get(probe_dataset, ()) if probe_dataset else ()
            for endpoint in probes:
                fetch_and_store(endpoint, day, day_report)

            if day_report.stored or day_report.skipped:
                day_report.status = TRADING
                for name in order:
                    if name == probe_dataset or name == MASTER_DATASET:
                        continue
                    for endpoint in phase_endpoints[name]:
                        fetch_and_store(endpoint, day, day_report)
            elif day_report.errors:
                day_report.status = FAULT
            else:
                verdict = cal.classify_empty(day, moment)
                if verdict.is_holiday:
                    day_report.status = HOLIDAY
                    day_report.notes.append(f"휴장표 확인: {verdict.reason}")
                    if checkpoint is not None:
                        checkpoint.mark(f"holiday/{_iso(day)}")
                elif verdict.is_pending:
                    day_report.status = PENDING
                    day_report.notes.append(verdict.reason)
                else:
                    day_report.status = FAULT
                    day_report.errors.append(verdict.reason)

            if day_report.status == TRADING and MASTER_DATASET in phase_endpoints and probe_dataset != MASTER_DATASET:
                for endpoint in phase_endpoints[MASTER_DATASET]:
                    fetch_and_store(endpoint, day, day_report)
            elif day_report.status == HOLIDAY and MASTER_DATASET in phase_endpoints:
                day_report.notes.append(
                    "종목 마스터: 휴장일이라 받지 않음 (휴장일엔 직전 상장 목록이 와서 중복 파티션이 된다)"
                )
            if day_report.status == FAULT and not day_report.errors:
                day_report.errors.append("판정 실패 — 빈 응답의 원인을 확정하지 못했다")
        except _StopRun:
            if day_report.status not in (TRADING, HOLIDAY, PENDING, FAULT):
                day_report.status = FAULT
            emit(day_report)
            break
        day += timedelta(days=1)
        emit(day_report)

    if checkpoint is not None:
        checkpoint.save()

    report.finished_at = moment.isoformat(timespec="seconds")

    if audit and report.days:
        checked, failures = store.audit(datasets=list(datasets))
        report.audit_checked = checked
        report.audit_failures = failures
        for failure in failures:
            out(f"    x 무결성 실패: {failure}")

    out(report.summary())
    out(f"저장 위치 {store.root} ({store.format})")
    for special in cal.special_days(start_day, end_day):
        out(f"· 특이일 {special['date']}: {special.get('reason', '')} — {special.get('impact', '')}")
    return report


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m data.backfill",
        description="KRX 원본 데이터를 날짜별 파티션으로 백필한다(AF-G0).",
    )
    parser.add_argument("--from", dest="start", required=True, help="시작일 YYYY-MM-DD (포함)")
    parser.add_argument("--to", dest="end", default=None, help="끝일 YYYY-MM-DD (포함, 기본 오늘)")
    parser.add_argument(
        "--datasets",
        default=",".join(DATASETS),
        help=f"쉼표로 구분 (가능: {', '.join(DATASETS)})",
    )
    parser.add_argument("--root", default=None, help="저장 루트 (기본 kr-alpha-finder/data/_store)")
    parser.add_argument("--format", choices=("parquet", "csv"), default=None, help="저장 형식(기본 parquet)")
    parser.add_argument("--overwrite", action="store_true", help="이미 있는 파티션도 다시 받는다")
    parser.add_argument("--dry-run", action="store_true", help="계획만 출력하고 호출하지 않는다(예상=실제)")
    parser.add_argument("--fail-fast", action="store_true", help="첫 오류에서 멈춘다")
    parser.add_argument(
        "--interval",
        type=float,
        default=DEFAULT_THROTTLE_SECONDS,
        help=f"요청 사이 최소 간격 초(기본 {DEFAULT_THROTTLE_SECONDS} — 조이 C7)",
    )
    parser.add_argument(
        "--no-verify",
        dest="verify_existing",
        action="store_false",
        help="재개 판정에서 해시를 보지 않는다(기본은 해시 확인 — F5)",
    )
    parser.add_argument("--skip-audit", dest="audit", action="store_false", help="종료 시 전 파티션 해시 검사를 생략")
    parser.add_argument(
        "--daily-limit",
        type=int,
        default=DAILY_CALL_LIMIT,
        help=f"일일 호출 한도(기본 {DAILY_CALL_LIMIT:,} — KRX 약관)",
    )
    parser.add_argument("--state-dir", default=None, help="카운터·체크포인트 디렉터리(기본 <root>/_state)")
    parser.add_argument("--no-checkpoint", dest="checkpoint", action="store_false", help="체크포인트를 쓰지 않는다")
    parser.add_argument(
        "--now",
        default=None,
        help="실행 시각 고정(ISO8601, 재현·검증용). 기본은 실제 시각 — 판정 규칙은 시각과 무관하다",
    )
    parser.add_argument("--summary-only", dest="plan_days", action="store_false", help="dry-run에서 일별 줄을 생략")
    parser.set_defaults(verify_existing=True, audit=True, checkpoint=True, plan_days=True)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        start = _parse_day(args.start)
        end = _parse_day(args.end) if args.end else _today()
        datasets = [name.strip() for name in args.datasets.split(",") if name.strip()]
        moment = datetime.fromisoformat(args.now) if args.now else None
    except ValueError as exc:
        parser.error(str(exc))
        return 2

    unknown = [name for name in datasets if name not in DATASETS]
    if unknown:
        parser.error(f"알 수 없는 데이터셋: {', '.join(unknown)} (가능: {', '.join(DATASETS)})")
        return 2

    root = Path(args.root) if args.root else Path(__file__).resolve().parent / "_store"
    try:
        store = SnapshotStore(root, format=args.format)
    except StoreError as exc:
        print(f"저장소 설정 오류: {exc}", file=sys.stderr)
        return 2

    if not args.dry_run:
        try:
            client = KRXClient()
        except KRXError as exc:
            print(f"KRX 클라이언트 오류: {exc}", file=sys.stderr)
            return 2
    else:
        client = None  # 호출하지 않으므로 키도 필요 없다

    state_dir = Path(args.state_dir) if args.state_dir else root / "_state"
    budget = CallBudget(capacity=args.daily_limit, label="KRX", state_path=state_dir / "call_counter_krx.json")
    checkpoint = (
        Checkpoint(path=state_dir / "backfill_checkpoint.json", label="krx-backfill")
        if args.checkpoint
        else None
    )

    try:
        report = run_backfill(
            client,  # type: ignore[arg-type]
            store,
            start,
            end,
            datasets=datasets,
            overwrite=args.overwrite,
            dry_run=args.dry_run,
            fail_fast=args.fail_fast,
            request_interval=args.interval,
            now=moment,
            verify_existing=args.verify_existing,
            audit=args.audit,
            budget=budget if not args.dry_run else None,
            checkpoint=checkpoint,
            show_plan_days=args.plan_days,
        )
    except (KRXError, StoreError, ValueError) as exc:
        print(f"백필 중단: {exc}", file=sys.stderr)
        return 1

    if report.stopped_reason:
        return 1
    return 0 if report.error_count == 0 and not report.audit_failures else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
