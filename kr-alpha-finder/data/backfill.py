#!/usr/bin/env python3
"""AF-G0 백필 CLI — 날짜 범위를 걸어 KRX 원본을 날짜별 파티션으로 쌓는다.

    # 키는 환경변수로 (리포지토리에 두지 않는다)
    set -a; . /workspace/.secrets/krx.env; set +a

    # 1년치 일별 시세 + 지수 + 종목 마스터
    python3 -m data.backfill --from 2025-12-01 --to 2026-12-07

    # 실행 계획만 보기(호출 없음)
    python3 -m data.backfill --from 2026-12-01 --to 2026-12-07 --dry-run

설계 규칙

- **재개 가능**: 파티션마다 매니페스트가 있으므로 같은 명령을 다시 돌리면
  이미 받은 날짜는 HTTP 호출 없이 건너뛴다. 중간에 죽어도 손실이 없다.
- **휴장은 정상**: 일별 시세·지수의 빈 ``OutBlock_1``은 휴장이다. 파티션을 만들지
  않고 ``휴장``으로 집계한다. 반면 종목 마스터는 휴장일에도 직전 상장 목록을
  돌려주므로, 휴장일에는 마스터를 **일부러 받지 않는다**(직전 스냅샷과 같은
  중복 파티션이 되어 PIT 멤버십을 왜곡한다).
- **휴장 판정은 시세·지수로 한다**: 종목 마스터만 골라 돌리면 휴장을 알 수 없다
  (휴장에도 값이 오기 때문). 그때는 주말만 건너뛴다.
- **주말은 호출 자체를 아낀다**: 로컬에서 토·일을 건너뛴다. 공휴일은 서버
  응답으로만 알 수 있어 호출한다.
- **마스터는 거래일마다**: 상장·폐지가 어느 날 생기므로 기준일별 상장 유니버스를
  거래일마다 남겨야 AF-G0의 PIT 유니버스가 복원된다(연 2×250 콜, 파티션당 수십 KB).
"""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime, time as clock, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

try:  # 패키지로 쓸 때
    from .krx_client import (
        DATASETS,
        MASTER_DATASET,
        Endpoint,
        KRXClient,
        KRXError,
        endpoints_for,
        is_weekend,
    )
    from .store import EmptyPartitionError, SnapshotStore, StoreError
except ImportError:  # pragma: no cover - `python3 data/backfill.py` 직접 실행
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from data.krx_client import (  # type: ignore[no-redef]
        DATASETS,
        MASTER_DATASET,
        Endpoint,
        KRXClient,
        KRXError,
        endpoints_for,
        is_weekend,
    )
    from data.store import EmptyPartitionError, SnapshotStore, StoreError  # type: ignore[no-redef]


WEEKDAY_KO = ("월", "화", "수", "목", "금", "토", "일")

# 당일 일별 데이터는 장 마감(15:30) 뒤 정산·게시된다. 이 시각 전에 오늘 날짜를
# 돌리면 "빈 응답"이 오는데, 그건 휴장이 아니라 아직 게시 전이다.
PUBLISH_CUTOFF: clock = clock(18, 0)


def _today() -> date:
    return datetime.now().date()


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


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------


@dataclass
class DayReport:
    """하루치 결과."""

    day: date
    market_open: bool = False
    pending: bool = False                                  # 당일·게시 전
    stored: Dict[str, int] = field(default_factory=dict)   # label -> rows
    skipped: List[str] = field(default_factory=list)       # 이미 수집됨
    empty: List[str] = field(default_factory=list)         # 빈 응답
    errors: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    @property
    def is_holiday(self) -> bool:
        return (
            not self.market_open
            and not self.pending
            and not self.errors
            and bool(self.empty)
        )

    @property
    def suspicious(self) -> List[str]:
        """시장은 열렸는데 빈 응답이 온 데이터셋(데이터 구멍 후보)."""

        return list(self.empty) if self.market_open else []

    def line(self) -> str:
        stamp = f"{_iso(self.day)} ({WEEKDAY_KO[self.day.weekday()]})"
        if self.pending:
            return f"{stamp} 당일 — 장 마감 후 게시, 수집 보류(다음 실행에서 채워진다)"
        if self.is_holiday:
            return f"{stamp} 휴장 — 저장 없음"
        if not self.stored and not self.skipped:
            return f"{stamp} 실패 — 오류 {len(self.errors)}건"
        rows = sum(self.stored.values())
        parts = [f"저장 {len(self.stored)}개 파티션/{rows:,}행"]
        if self.skipped:
            parts.append(f"건너뜀 {len(self.skipped)}")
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

    @property
    def stored_rows(self) -> int:
        return sum(sum(day.stored.values()) for day in self.days)

    @property
    def stored_partitions(self) -> int:
        return sum(len(day.stored) for day in self.days)

    @property
    def error_count(self) -> int:
        return sum(len(day.errors) for day in self.days)

    @property
    def trading_days(self) -> int:
        return sum(1 for day in self.days if day.market_open)

    @property
    def holidays(self) -> int:
        return sum(1 for day in self.days if day.is_holiday)

    def summary(self) -> str:
        return (
            f"기간 {_iso(self.start)} ~ {_iso(self.end)}: 거래일 {self.trading_days}일 · "
            f"휴장 {self.holidays}일 · 저장 {self.stored_partitions}개 파티션/"
            f"{self.stored_rows:,}행 · 오류 {self.error_count}건 · HTTP {self.http_calls}회"
        )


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
    today: Optional[date] = None,
    publish_cutoff: clock = PUBLISH_CUTOFF,
) -> BackfillReport:
    """범위를 걸어 수집한다. 반환값이 그대로 리포트다(출력과 별개로 검사 가능)."""

    start_day = start if isinstance(start, date) else _parse_day(str(start))
    end_day = end if isinstance(end, date) else _parse_day(str(end))
    if end_day < start_day:
        raise ValueError(f"끝 날짜가 시작보다 빠르다: {start_day} > {end_day}")

    current_day = today if today is not None else _today()
    current_clock = datetime.now().time()

    unknown = [name for name in datasets if name not in DATASETS]
    if unknown:
        raise ValueError(f"알 수 없는 데이터셋: {', '.join(unknown)} (가능: {', '.join(DATASETS)})")

    all_endpoints: List[Endpoint] = [ep for name in datasets for ep in endpoints_for(name)]
    intraday = [ep for ep in all_endpoints if ep.dataset != MASTER_DATASET]
    masters = [ep for ep in all_endpoints if ep.dataset == MASTER_DATASET]

    report = BackfillReport(
        start=start_day,
        end=end_day,
        started_at=datetime.now().isoformat(timespec="seconds"),
    )

    if dry_run:
        out(f"[dry-run] {_iso(start_day)} ~ {_iso(end_day)} 계획 — 호출은 하지 않는다")
        for endpoint in intraday:
            out(f"  · {_label(endpoint)} ← {endpoint.path} (거래일마다)")
        for endpoint in masters:
            out(f"  · {_label(endpoint)} ← {endpoint.path} (거래일마다, 휴장일 제외)")
        out(f"  · 저장 위치 {store.root} ({store.format})")

    def fetch_and_store(endpoint: Endpoint, day: date, day_report: DayReport) -> None:
        label = _label(endpoint)
        partition_key = _iso(day)
        if not overwrite:
            existing = store.is_collected(endpoint.dataset, endpoint.market, partition_key)
            if existing is not None:
                day_report.skipped.append(label)
                return
        try:
            page = client.fetch_daily(endpoint, partition_key)
            report.http_calls += 1
        except KRXError as exc:
            day_report.errors.append(f"{label}: {exc}")
            if fail_fast:
                raise
            return
        finally:
            if request_interval:
                sleep(request_interval)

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
                overwrite=overwrite,
                extra={"endpoint": endpoint.path, "bas_dd": page.bas_dd},
            )
        except (EmptyPartitionError, StoreError, ValueError) as exc:
            day_report.errors.append(f"{label}: {exc}")
            if fail_fast:
                raise
            return
        if result.written:
            day_report.stored[label] = result.rows
        else:
            day_report.skipped.append(label)

    day = start_day
    while day <= end_day:
        day_report = DayReport(day=day)

        if is_weekend(day):
            if dry_run:
                out(f"{_iso(day)} ({WEEKDAY_KO[day.weekday()]}) 주말 — 건너뜀")
            day += timedelta(days=1)
            continue

        for endpoint in intraday:
            if dry_run:
                day_report.stored[_label(endpoint)] = 0
                continue
            fetch_and_store(endpoint, day, day_report)

        if intraday:
            # 이미 수집된 파티션도 "그날 시장이 열렸다"는 증거다(재개 실행).
            day_report.market_open = bool(day_report.stored or day_report.skipped)
            if not day_report.market_open and day == current_day and current_clock < publish_cutoff:
                day_report.pending = True
                day_report.notes.append(
                    "당일 데이터는 장 마감 후 게시된다 — 오늘 날짜는 보류하고 다음 실행에서 채운다"
                )

        if masters and not dry_run:
            if intraday and not day_report.market_open:
                if not day_report.pending:
                    day_report.notes.append(
                        "종목 마스터: 휴장일이라 받지 않음 (휴장일엔 직전 상장 목록이 와서 중복 파티션이 된다)"
                    )
            else:
                for endpoint in masters:
                    fetch_and_store(endpoint, day, day_report)
                if not intraday:
                    day_report.market_open = bool(day_report.stored or day_report.skipped)

        if dry_run:
            if day_report.stored:
                out(f"{_iso(day)} ({WEEKDAY_KO[day.weekday()]}) 예정 {len(day_report.stored)}개 파티션")
        else:
            report.days.append(day_report)
            out(day_report.line())
            for label in day_report.suspicious:
                out(f"    ! {label}: 시장은 열렸는데 빈 응답 — 데이터 구멍일 수 있다")
            for note in day_report.notes:
                out(f"    · {note}")
            for error in day_report.errors:
                out(f"    x {error}")
        day += timedelta(days=1)

    report.finished_at = datetime.now().isoformat(timespec="seconds")
    if not dry_run:
        out(report.summary())
        out(f"저장 위치 {store.root} ({store.format})")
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
    parser.add_argument("--dry-run", action="store_true", help="계획만 출력하고 호출하지 않는다")
    parser.add_argument("--fail-fast", action="store_true", help="첫 오류에서 멈춘다")
    parser.add_argument("--interval", type=float, default=0.2, help="요청 사이 대기 초(기본 0.2)")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        start = _parse_day(args.start)
        end = _parse_day(args.end) if args.end else _today()
        datasets = [name.strip() for name in args.datasets.split(",") if name.strip()]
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

    try:
        client = KRXClient()
    except KRXError as exc:
        print(f"KRX 클라이언트 오류: {exc}", file=sys.stderr)
        return 2

    try:
        report = run_backfill(
            client,
            store,
            start,
            end,
            datasets=datasets,
            overwrite=args.overwrite,
            dry_run=args.dry_run,
            fail_fast=args.fail_fast,
            request_interval=args.interval,
        )
    except (KRXError, StoreError, ValueError) as exc:
        print(f"백필 중단: {exc}", file=sys.stderr)
        return 1

    return 0 if report.error_count == 0 else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
