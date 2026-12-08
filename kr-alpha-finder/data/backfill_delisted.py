#!/usr/bin/env python3
"""상장폐지 2년 단위 배치 CLI — **수동 파일 적재 전용** (AF-G0 2순위, 결정 ⑤).

자동 API가 없다. KRX Open API에 폐지종목 서비스가 없고 정보데이터시스템은
회원제+자동 수집 금지다. 그래서 이 CLI는 **사람이 내려받은 파일을 읽어 적재만**
한다. 거래소 화면을 부르는 코드는 여기에 없다(약관).

    # 계획만 — 창 6개와 읽을 파일 목록, 호출 0회
    python3 -m data.backfill_delisted --dry-run --raw-dir _store/_raw/delisted

    # 한 창 적재(목록 + 시세)
    python3 -m data.backfill_delisted \
      --batch-id 2023-01-01_2024-12-31 --market KOSDAQ \
      --master-csv raw/2023-2024_master.csv --quotes-csv raw/2023-2024_quotes.csv

    # 커버리지 판정(거래일 목록은 저장소의 krx_daily_quotes 파티션에서 읽는다)
    python3 -m data.backfill_delisted --coverage --market KOSDAQ

규칙

- 원본은 ``_store/_raw/delisted/<batch_id>/``에 **그대로** 둔다(파싱 전 원본).
- ``batch_journal.jsonl``에 **원본 sha256**·행 수·코드 수·빈 배치 여부를 남긴다.
- 빈 배치는 파티션을 만들지 않고 ``empty=True``로 기록한다(빈 파티션 금지).
- 커버리지 3조건(⑴ ≥1행 ⑵ 마지막 ≥ 폐지일−10거래일 ⑶ 상장기간 60%)을
  만족해야 "수집 성공"이고, 분모는 **317**로 고정한다(게이트 ``≥0.80``).
- 거래일 목록을 얻지 못하면 **커버리지를 계산하지 않고 "미실행"으로 출력**한다.
  없는 거래일 표를 추정으로 만들지 않는다.
- 종료 코드: ``0`` 정상, ``1`` 적재 오류, ``2`` 설정 오류.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

try:  # 패키지로 쓸 때
    from .delisted import (
        BATCH_WINDOWS,
        COVERAGE_DENOMINATOR,
        COVERAGE_MIN,
        append_journal,
        batch_done,
        batch_window,
        coverage_af,
        coverage_of,
        journal_entry,
        load_master_csv,
        load_quotes_csv,
        mark_quote_states,
        read_journal,
        required_delisted_count,
    )
    from .krx_calendar import KST
    from .store import SnapshotStore, StoreError
except ImportError:  # pragma: no cover - `python3 data/backfill_delisted.py`
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from data.delisted import (  # type: ignore[no-redef]
        BATCH_WINDOWS,
        COVERAGE_DENOMINATOR,
        COVERAGE_MIN,
        append_journal,
        batch_done,
        batch_window,
        coverage_af,
        coverage_of,
        journal_entry,
        load_master_csv,
        load_quotes_csv,
        mark_quote_states,
        read_journal,
        required_delisted_count,
    )
    from data.krx_calendar import KST  # type: ignore[no-redef]
    from data.store import SnapshotStore, StoreError  # type: ignore[no-redef]


def _now() -> datetime:
    return datetime.now(KST)


def _iso(day: date) -> str:
    return day.strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class WindowPlan:
    batch_id: str
    start: date
    end: date
    master_file: Optional[Path]
    quotes_file: Optional[Path]
    done: bool = False

    @property
    def ready(self) -> bool:
        return bool(self.master_file and self.master_file.exists())


def plan_windows(
    *,
    raw_dir: "str | Path",
    market: str,
    journal: Sequence[Mapping[str, object]] = (),
) -> List[WindowPlan]:
    """6창 계획 — 각 창이 읽을 수동 파일 경로와 완료 여부."""

    base = Path(raw_dir)
    plans: List[WindowPlan] = []
    for batch_id, start, end in BATCH_WINDOWS:
        folder = base / batch_id
        master = next((p for p in sorted(folder.glob("*master*.csv")) if p.is_file()), None) if folder.exists() else None
        quotes = next((p for p in sorted(folder.glob("*quote*.csv")) if p.is_file()), None) if folder.exists() else None
        plans.append(
            WindowPlan(
                batch_id=batch_id, start=start, end=end,
                master_file=master, quotes_file=quotes,
                done=batch_done(journal, batch_id, market),
            )
        )
    return plans


def plan_lines(plans: Sequence[WindowPlan], *, market: str) -> List[str]:
    lines = [
        f"[dry-run] 상장폐지 2년 배치 · {market} · 창 {len(plans)}개 · "
        "거래소 호출 0회(사람이 내려받은 파일만 적재한다)"
    ]
    for plan in plans:
        state = "완료" if plan.done else ("파일 있음" if plan.ready else "파일 없음")
        lines.append(
            f"  · {plan.batch_id}  목록={plan.master_file.name if plan.master_file else '없음'} · "
            f"시세={plan.quotes_file.name if plan.quotes_file else '없음'} → {state}"
        )
    lines.append(f"  · 원본 보관 {Path(plans[0].master_file).parent if plans and plans[0].master_file else '_raw/delisted/<batch_id>/'}")
    lines.append("  · 빈 창은 파티션을 만들지 않고 journal에 empty=True로 남긴다")
    return lines


# ---------------------------------------------------------------------------
# 적재
# ---------------------------------------------------------------------------

@dataclass
class BatchReport:
    batch_id: str
    market: str
    started_at: str = ""
    finished_at: str = ""
    master_rows: int = 0
    quote_rows: int = 0
    written: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    empty: bool = False
    source_sha256: str = ""
    coverage: Optional[Tuple[float, int, int]] = None
    coverage_not_run: str = ""

    def summary(self) -> str:
        parts = [
            f"{self.batch_id} {self.market}",
            f"목록 {self.master_rows:,}행",
            f"시세 {self.quote_rows:,}행",
            f"저장 {len(self.written)}개 파티션",
            f"오류 {len(self.errors)}건",
        ]
        if self.coverage is not None:
            ratio, ok, denominator = self.coverage
            parts.append(f"coverage_AF {ok}/{denominator} = {ratio:.1%}")
        if self.coverage_not_run:
            parts.append(f"커버리지 미실행({self.coverage_not_run})")
        return " · ".join(parts)


def store_trading_days(
    store: SnapshotStore,
    *,
    market: str,
    start: date,
    end: date,
) -> List[date]:
    """저장소의 ``krx_daily_quotes`` 파티션 키 = 그 시장의 거래일.

    별도 캘린더가 없는 연도(2015~2024)도 **실제로 받은 날**만 거래일로 쓴다.
    파티션이 없으면 빈 목록 — 추정하지 않는다.
    """

    keys = store.list_partitions("krx_daily_quotes", market)
    out: List[date] = []
    for key in keys:
        try:
            day = date.fromisoformat(key)
        except ValueError:
            continue
        if start <= day <= end:
            out.append(day)
    return sorted(out)


def run_batch(
    store: SnapshotStore,
    *,
    batch_id: str,
    market: str,
    master_csv: "str | Path",
    quotes_csv: Optional["str | Path"] = None,    raw_dir: Optional["str | Path"] = None,
    journal_path: Optional["str | Path"] = None,
    overwrite: bool = False,
    out=print,
    now: Optional[datetime] = None,
    universe_codes: Optional[Sequence[str]] = None,
    denominator: int = COVERAGE_DENOMINATOR,
) -> BatchReport:
    """한 창을 적재한다. 원본은 ``raw_dir/<batch_id>/``에 복사해 보관한다."""

    moment = now or _now()
    start, end = batch_window(batch_id)
    report = BatchReport(batch_id=batch_id, market=market, started_at=moment.isoformat(timespec="seconds"))
    journal_file = Path(journal_path) if journal_path else store.root / "_journal" / "batch_journal.jsonl"

    if batch_done(read_journal(journal_file), batch_id, market) and not overwrite:
        report.notes.append("journal에 완료 기록이 있다 — 다시 적재하지 않는다(--overwrite로 강제)")
        out(f"{batch_id} {market}: 이미 완료(HTTP·파일 읽기 0회)")
        return report

    try:
        records, master_audit = load_master_csv(master_csv, market=market, batch_id=batch_id)
    except Exception as exc:
        report.errors.append(f"목록 적재 실패: {exc}")
        out(f"  x {exc}")
        return report
    report.source_sha256 = str(master_audit.get("source_file_sha256", ""))
    report.master_rows = len(records)

    if raw_dir is not None:
        target_dir = Path(raw_dir) / batch_id
        target_dir.mkdir(parents=True, exist_ok=True)
        for source in (Path(master_csv), Path(quotes_csv) if quotes_csv else None):
            if source is None or not source.exists():
                continue
            destination = target_dir / source.name
            if not destination.exists() or overwrite:
                shutil.copy2(source, destination)

    # -- 목록 -----------------------------------------------------------
    if not records:
        report.empty = True
        report.notes.append("이 창에 폐지 0건 — 파티션을 만들지 않고 journal에 empty로 남긴다")
    else:
        key = _iso(end)
        rows = [r.row() for r in records]
        result = store.write(
            "krx_delisting_master", market, key, rows,
            source=f"manual:{Path(master_csv).name}", overwrite=overwrite,
            extra={
                "bld": "MDCSTAT23801",
                "window_from": _iso(start),
                "window_to": _iso(end),
                "rows": str(len(rows)),
                "source_kind": "MANUAL_CSV",
                "source_file_sha256": report.source_sha256,
            },
        )
        if result.written:
            report.written.append(f"krx_delisting_master/{market}/{key}")
        out(f"krx_delisting_master {market} {key}: {result.rows:,}행")

    # -- 시세 -----------------------------------------------------------
    delisting_by_code = {r.ticker: r for r in records}
    if quotes_csv and Path(quotes_csv).exists():
        try:
            quote_rows, quote_audit = load_quotes_csv(quotes_csv, market=market, batch_id=batch_id)
        except Exception as exc:
            report.errors.append(f"시세 적재 실패: {exc}")
            quote_rows, quote_audit = [], {}
        report.quote_rows = len(quote_rows)
        by_code: Dict[str, List[Dict[str, str]]] = {}
        for row in quote_rows:
            by_code.setdefault(row["ISU_CD"], []).append(row)
        trading_days = store_trading_days(store, market=market, start=start, end=end)
        marked_by_day: Dict[str, List[Dict[str, str]]] = {}
        for code, rows in sorted(by_code.items()):
            record = delisting_by_code.get(code)
            if record is None:
                report.notes.append(f"{code}: 목록에 없는 코드 — 시세를 적재하지 않는다")
                continue
            marked = mark_quote_states(
                rows,
                cleanup_start=record.cleanup_start,
                cleanup_end=record.cleanup_end,
                trading_days=trading_days,
                listing_start=record.listing_start,
                delisting_date=record.delisting_date,
                batch_id=batch_id,
            )
            for row in marked:
                marked_by_day.setdefault(row["BAS_DD"], []).append(row)
        for day, day_rows in sorted(marked_by_day.items()):
            result = store.write(
                "krx_delisted_quotes", market, day, day_rows,
                source=f"manual:{Path(quotes_csv).name}", overwrite=overwrite,
                extra={
                    "bld": "MDCSTAT23902",
                    "codes": str(len({r['ISU_CD'] for r in day_rows})),
                    "no_trade": str(sum(1 for r in day_rows if r["state"] == "HALT")),
                    "batch_id": batch_id,
                },
            )
            if result.written:
                report.written.append(f"krx_delisted_quotes/{market}/{day}")
        if quote_audit:
            report.notes.append(f"시세 원본 sha256 {str(quote_audit.get('source_file_sha256', ''))[:12]}…")

    # -- 커버리지 -------------------------------------------------------
    if universe_codes:
        report.coverage, report.coverage_not_run = _coverage_for_batch(
            store, market=market, records=records, universe_codes=universe_codes,
            denominator=denominator,
        )
    else:
        report.coverage_not_run = "AF 대상 317 코드 목록이 없다(--universe-codes)"

    entry = journal_entry(
        batch_id=batch_id, market=market, audit=master_audit,
        rows=report.master_rows, codes=len(records),
        started_at=report.started_at, finished_at=moment.isoformat(timespec="seconds"),
        errors=report.errors,
        crosscheck={
            "universe_codes": len(universe_codes) if universe_codes else 0,
            "coverage_af": None if report.coverage is None else round(report.coverage[0], 4),
            "empty": report.empty,
        },
    )
    append_journal(journal_file, entry)
    report.finished_at = moment.isoformat(timespec="seconds")
    out(report.summary())
    for note in report.notes:
        out(f"  · {note}")
    for err in report.errors:
        out(f"  x {err}")
    return report


def _coverage_for_batch(
    store: SnapshotStore,
    *,
    market: str,
    records: Sequence[object],
    universe_codes: Sequence[str],
    denominator: int,
) -> Tuple[Optional[Tuple[float, int, int]], str]:
    """317 코드 ∩ 적재된 폐지 시세 → 커버리지. 거래일 목록이 없으면 미실행."""

    wanted = {str(code).strip() for code in universe_codes if str(code).strip()}
    if not wanted:
        return None, "코드 목록이 비었다"
    dates: Dict[str, List[date]] = {}
    for key in store.list_partitions("krx_delisted_quotes", market):
        try:
            day = date.fromisoformat(key)
        except ValueError:
            continue
        for row in store.read("krx_delisted_quotes", market, key):
            code = row.get("ISU_CD", "")
            if code in wanted and row.get("state") != "HALT":
                dates.setdefault(code, []).append(day)
    if not dates:
        return None, "적재된 폐지 시세가 없다"
    start = min(min(days) for days in dates.values())
    end = max(max(days) for days in dates.values())
    trading_days = store_trading_days(store, market=market, start=start, end=end)
    if not trading_days:
        return None, "거래일 목록 없음(krx_daily_quotes 파티션 없음)"
    by_ticker = {getattr(r, "ticker", ""): r for r in records}
    successes: List[str] = []
    for code, days in dates.items():
        record = by_ticker.get(code)
        result = coverage_of(
            code, days,
            delisting_date=getattr(record, "delisting_date", None),
            trading_days=trading_days,
            listing_start=getattr(record, "listing_start", None),
        )
        if result.success:
            successes.append(code)
    return coverage_af(successes, denominator=denominator), ""


def coverage_table(
    store: SnapshotStore,
    *,
    market: str,
    universe_codes: Sequence[str],
    pool: Sequence[object],
    denominator: int = COVERAGE_DENOMINATOR,
) -> List[str]:
    """이미 적재된 창들로 커버리지 표를 만든다(실측만 적는다)."""

    wanted = {str(c).strip() for c in universe_codes}
    dates: Dict[str, List[date]] = {}
    for key in store.list_partitions("krx_delisted_quotes", market):
        try:
            day = date.fromisoformat(key)
        except ValueError:
            continue
        for row in store.read("krx_delisted_quotes", market, key):
            code = row.get("ISU_CD", "")
            if code in wanted and row.get("state") != "HALT":
                dates.setdefault(code, []).append(day)
    if not dates:
        return ["coverage_AF: 미실행 — 적재된 폐지 시세가 없다"]
    trading_days = store_trading_days(
        store, market=market,
        start=min(min(d) for d in dates.values()), end=max(max(d) for d in dates.values()),
    )
    if not trading_days:
        return ["coverage_AF: 미실행 — 거래일 목록이 없다(krx_daily_quotes 파티션 없음)"]
    by_ticker = {getattr(r, "ticker", ""): r for r in pool}
    lines = [f"coverage_AF 분모 {denominator} · 목표 {required_delisted_count(denominator)}종목"]
    successes = []
    for code, days in sorted(dates.items()):
        record = by_ticker.get(code)
        result = coverage_of(
            code, days,
            delisting_date=getattr(record, "delisting_date", None),
            trading_days=trading_days,
            listing_start=getattr(record, "listing_start", None),
        )
        if result.success:
            successes.append(code)
        lines.append(
            f"  · {code}: {result.rows}행 · 마지막 {result.last_day} · "
            f"tail={'OK' if result.tail_ok else 'NG'} · "
            f"presence={'-' if result.presence_share is None else f'{result.presence_share:.2f}'} · "
            f"{'성공' if result.success else '실패:' + ','.join(result.reasons)}"
        )
    ratio, ok, total = coverage_af(successes, denominator=denominator)
    gate = "통과" if ratio >= COVERAGE_MIN else "미달"
    lines.append(f"coverage_AF = {ok}/{total} = {ratio:.1%} (게이트 {COVERAGE_MIN:.0%}) → {gate}")
    return lines


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _read_codes(path: Optional[str]) -> Optional[List[str]]:
    if not path:
        return None
    file = Path(path)
    if not file.exists():
        raise ValueError(f"코드 목록 파일이 없다: {file}")
    codes: List[str] = []
    for line in file.read_text(encoding="utf-8-sig").splitlines():
        token = line.strip().split(",")[0].strip()
        if re.fullmatch(r"[0-9A-Za-z]{6}", token):
            codes.append(token)
    return codes


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m data.backfill_delisted",
        description="상장폐지 2년 배치를 수동 파일에서 적재한다(거래소 호출 없음).",
    )
    parser.add_argument("--batch-id", default=None, help=f"6창 중 하나: {', '.join(b[0] for b in BATCH_WINDOWS)}")
    parser.add_argument("--market", choices=("KOSPI", "KOSDAQ"), default="KOSDAQ")
    parser.add_argument("--master-csv", default=None)
    parser.add_argument("--quotes-csv", default=None)
    parser.add_argument("--raw-dir", default=None, help="원본 보관 폴더(기본 <root>/_raw/delisted)")
    parser.add_argument("--journal", default=None, help="batch_journal.jsonl 경로")
    parser.add_argument("--root", default=None)
    parser.add_argument("--format", choices=("parquet", "csv"), default=None)
    parser.add_argument("--universe-codes", default=None, help="AF 대상 317 코드 파일(한 줄 1코드)")
    parser.add_argument("--denominator", type=int, default=COVERAGE_DENOMINATOR)
    parser.add_argument("--coverage", action="store_true", help="적재된 배치의 커버리지만 계산")
    parser.add_argument("--dry-run", action="store_true", help="창 계획만(파일 읽기·호출 0)")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--now", default=None)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    root = Path(args.root) if args.root else Path(__file__).resolve().parent / "_store"
    raw_dir = Path(args.raw_dir) if args.raw_dir else root / "_raw" / "delisted"
    journal_path = Path(args.journal) if args.journal else root / "_journal" / "batch_journal.jsonl"
    moment = datetime.fromisoformat(args.now) if args.now else None

    try:
        store = SnapshotStore(root, format=args.format)
    except StoreError as exc:
        print(f"저장소 설정 오류: {exc}", file=sys.stderr)
        return 2

    try:
        universe = _read_codes(args.universe_codes)
    except ValueError as exc:
        print(f"설정 오류: {exc}", file=sys.stderr)
        return 2

    if args.dry_run:
        plans = plan_windows(raw_dir=raw_dir, market=args.market,
                             journal=read_journal(journal_path))
        for line in plan_lines(plans, market=args.market):
            print(line)
        return 0

    if args.coverage:
        pool: List[Mapping[str, str]] = []
        # 목록은 저장소에서 읽는다(원본 CSV가 없어도 커버리지는 계산된다).
        for key in store.list_partitions("krx_delisting_master", args.market):
            pool.extend(store.read("krx_delisting_master", args.market, key))
        if not universe:
            print("coverage_AF: 미실행 — --universe-codes(317 코드)가 필요하다")
            return 0
        for line in coverage_table(store, market=args.market, universe_codes=universe, pool=pool,
                                   denominator=args.denominator):
            print(line)
        return 0

    if not args.batch_id or not args.master_csv:
        parser.error("--batch-id와 --master-csv가 필요하다(또는 --dry-run / --coverage)")
        return 2

    try:
        report = run_batch(
            store, batch_id=args.batch_id, market=args.market,
            master_csv=args.master_csv, quotes_csv=args.quotes_csv,
            raw_dir=raw_dir, journal_path=journal_path, overwrite=args.overwrite,
            now=moment, universe_codes=universe, denominator=args.denominator,
        )
    except (ValueError, StoreError) as exc:
        print(f"폐지 배치 중단: {exc}", file=sys.stderr)
        return 1
    return 0 if not report.errors else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
