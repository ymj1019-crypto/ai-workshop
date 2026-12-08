"""AF-G0 1순위 패치 검증 — F1(재현성)·F2(dry-run)·F3/F9(시계)·F5(무결성)·안전장치.

기존 ``test_backfill.py``는 "휴장·주말·재개·마스터·리포트"의 기본 동작을 보고,
이 파일은 **패치가 고친 것**을 수치로 고정한다. 특히 1년치(2025-12-01~2026-12-07)
호출 수가 조이 보고서의 **1,777회**와 ±0으로 맞는지, dry-run 예상이 실제와
±0인지를 디스크 없이 검증한다(파티션 1,743개를 임시 폴더에 쓰면 테스트가 느려진다).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from data.backfill import (
    DAILY_CALL_LIMIT,
    main,
    plan_backfill,
    plan_lines,
    run_backfill,
)
from data.krx_calendar import KST
from data.krx_client import ENDPOINTS, DailyPage, KRXHTTPError
from data.safety import CallBudget, Checkpoint
from data.store import Manifest, SnapshotStore, WriteResult


def rows_for(path: str, count: int = 2, day: str = "20261207") -> tuple[dict[str, str], ...]:
    if path.startswith("idx/"):
        return tuple(
            {"BAS_DD": day, "IDX_CLSS": "KOSDAQ", "IDX_NM": f"가상지수{i}", "CLSPRC_IDX": "700.00"}
            for i in range(count)
        )
    if "isu_base_info" in path:
        return tuple(
            {"ISU_CD": f"KR700000{i}000", "ISU_SRT_CD": f"00000{i}", "ISU_NM": f"가상{i}", "MKT_TP_NM": "KOSDAQ"}
            for i in range(count)
        )
    return tuple(
        {"BAS_DD": day, "ISU_CD": f"00000{i}", "ISU_NM": f"가상{i}", "MKT_NM": "KOSDAQ"}
        for i in range(count)
    )


ALL_PATHS = [endpoint.path for endpoint in ENDPOINTS.values()]
QUOTES_KOSPI = "sto/stk_bydd_trd"
QUOTES_KOSDAQ = "sto/ksq_bydd_trd"
MASTER_KOSDAQ = "sto/ksq_isu_base_info"


class FakeClient:
    """네트워크 없이 ``DailyPage``를 돌려주고 호출을 기록한다.

    실제 클라이언트와 같은 규칙: 휴장일에는 빈 배열, 종목 마스터의 빈 배열은
    ``KRXEmptyResponseError``. 휴장 여부는 기본으로 **휴장표**를 따른다
    (실제 API가 그러하다 — 휴장일에는 시세가 오지 않는다).
    """

    def __init__(
        self,
        rows_by_path=None,
        fail_paths=(),
        empty_days=(),
        empty_paths=(),
        *, ignore_calendar: bool = False,
    ):
        self.rows_by_path = dict(rows_by_path or {})
        self.fail_paths = tuple(fail_paths)
        self.empty_days = set(empty_days)
        self.empty_paths = set(empty_paths)
        self.ignore_calendar = ignore_calendar
        self.calls: list[tuple[str, str]] = []

    def _is_empty_day(self, day: str, endpoint) -> bool:
        if day in self.empty_days or endpoint.path in self.empty_paths:
            return True
        if self.ignore_calendar or not endpoint.empty_is_holiday:
            return False
        from data.krx_calendar import default_calendar

        return default_calendar().is_holiday(day)

    def fetch_daily(self, endpoint, bas_dd):
        day = str(bas_dd)[:10]
        if len(day) == 8:
            day = f"{day[:4]}-{day[4:6]}-{day[6:]}"
        self.calls.append((endpoint.path, day))
        if endpoint.path in self.fail_paths:
            raise KRXHTTPError(500, endpoint.path, b"boom")
        if self._is_empty_day(day, endpoint):
            rows: tuple = ()
        else:
            rows = tuple(self.rows_by_path.get(endpoint.path, ()))
        if not rows and not endpoint.empty_is_holiday:
            from data.krx_client import KRXEmptyResponseError

            raise KRXEmptyResponseError(endpoint.path, day.replace("-", ""))
        return DailyPage(endpoint=endpoint, bas_dd=day.replace("-", ""), rows=rows)

    def paths_called(self) -> list[str]:
        return [path for path, _ in self.calls]

    def days_called(self) -> list[str]:
        return [day for _, day in self.calls]


class MemoryStore:
    """디스크 없는 ``SnapshotStore`` 대역 — 같은 계약(멱등·해시·감사)을 지킨다."""

    root = "<memory>"
    format = "memory"

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str, str], list[dict[str, str]]] = {}
        self.writes = 0

    def _manifest(self, dataset, market, key) -> Manifest | None:
        rows = self._rows.get((dataset, market, key))
        if rows is None:
            return None
        return Manifest(
            dataset=dataset,
            market=market,
            partition_key=key,
            rows=len(rows),
            columns=tuple(rows[0]) if rows else (),
            format="memory",
            sha256="0" * 64,
            bytes=len(rows),
            collected_at="2026-12-08T22:00:00+09:00",
        )

    def is_collected(self, dataset, market, partition_key, *, verify: bool = False):
        return self._manifest(dataset, market, partition_key)

    def verify(self, dataset, market, partition_key):
        manifest = self._manifest(dataset, market, partition_key)
        if manifest is None:
            raise AssertionError("없는 파티션")
        return manifest

    def write(self, dataset, market, partition_key, rows, *, source="", overwrite=False, extra=None):
        key = (dataset, market, partition_key)
        if not rows:
            raise AssertionError("빈 파티션")
        if key in self._rows and not overwrite:
            return WriteResult(written=False, partition=None, rows=len(self._rows[key]), reason="already_collected")
        self._rows[key] = list(rows)
        self.writes += 1
        return WriteResult(written=True, partition=None, rows=len(rows), reason="written")

    def audit(self, datasets=None):
        return len(self._rows), []

    def list_partitions(self, dataset, market=None):
        return sorted(key for (ds, mk, key) in self._rows if ds == dataset and (market is None or mk == market))

    def read(self, dataset, market, partition_key):
        return list(self._rows[(dataset, market, partition_key)])

    def summary(self):
        return {}


def full_client(**kwargs) -> FakeClient:
    client = FakeClient({path: rows_for(path) for path in ALL_PATHS}, **kwargs)
    return client


NOW = datetime(2026, 12, 8, 22, 0, tzinfo=KST)   # 화요일 밤 — 조이 실험과 같은 시간대


@pytest.fixture
def store(tmp_path) -> SnapshotStore:
    return SnapshotStore(tmp_path / "store", format="csv")


# ---------------------------------------------------------------------------
# F1 — 1년치 호출 수가 보고서 모델(1,777)과 일치한다
# ---------------------------------------------------------------------------


def test_full_year_call_count_matches_report_model():
    """2025-12-01~2026-12-07: 거래일 249×7 + 휴장 17×2 = **1,777회**.

    조이 F1의 불일치(저장소 1,828 vs 보고서 1,777)는 "휴장일에도 지수 3회를
    더 불렀기 때문"이었다. 시세 2종을 먼저 부르고 둘 다 비면 끝내면 1,777이 된다.
    """

    memory = MemoryStore()
    client = full_client()
    report = run_backfill(
        client, memory, "2025-12-01", "2026-12-07",
        out=lambda _line: None, now=NOW, audit=False,
    )

    assert report.http_calls == 1_777
    assert report.http_calls == 249 * 7 + 17 * 2
    assert report.trading_days == 249
    assert report.holidays == 17
    assert report.error_count == 0
    assert report.stored_partitions == 249 * 7
    assert client.calls and len(client.calls) == 1_777
    # 휴장일에는 시세 2종만, 지수·마스터는 0회
    holiday_calls = [path for path, day in client.calls if day == "2026-10-09"]
    assert sorted(holiday_calls) == [QUOTES_KOSDAQ, QUOTES_KOSPI]
    # 거래일에는 7회(시세 2 + 지수 3 + 마스터 2)
    assert len([path for path, day in client.calls if day == "2026-12-07"]) == 7


def test_second_year_run_makes_zero_calls(store):
    """같은 범위 재실행은 덮어쓰기 0건·호출 0회(해시 확인 재개)."""

    client = full_client()
    first_range = ("2026-12-03", "2026-12-07")
    run_backfill(client, store, *first_range, out=lambda _line: None, now=NOW, audit=False)
    before = len(client.calls)
    assert before == 3 * 7

    second = run_backfill(client, store, *first_range, out=lambda _line: None, now=NOW, audit=False)
    assert len(client.calls) == before          # 새 호출 0
    assert second.stored_partitions == 0
    assert second.trading_days == 3


# ---------------------------------------------------------------------------
# F2 — dry-run 예상 = 실제 (±0)
# ---------------------------------------------------------------------------


def test_dry_run_prediction_equals_actual_calls():
    memory = MemoryStore()
    client = full_client()

    plan = plan_backfill(memory, "2025-12-01", "2026-12-07", now=NOW)
    report = run_backfill(
        client, memory, "2025-12-01", "2026-12-07",
        out=lambda _line: None, now=NOW, audit=False,
    )

    assert plan.total_calls == 1_777
    assert plan.total_calls == report.http_calls
    assert plan.by_dataset == report.calls_by_dataset
    assert plan.max_day_calls == 7
    assert plan.trading_days == 249
    assert plan.holidays == 17
    assert plan.pending_days == 0


def test_dry_run_lines_show_cost_plan():
    plan = plan_backfill(None, "2025-12-01", "2026-12-07", now=NOW)
    text = "\n".join(plan_lines(plan))

    assert "평일 266" in text
    assert "거래일 249" in text
    assert "휴장 17" in text
    assert "주말 106" in text
    assert "krx_daily_quotes" in text and "krx_index_series" in text and "krx_stock_master" in text
    assert "마스터 2종 포함" in text
    assert "일별 누적" in text
    assert f"{plan.total_calls:,}회" in text
    assert f"일 한도 {DAILY_CALL_LIMIT:,}" in text


def test_dry_run_subtracts_collected_partitions(store):
    client = full_client()
    run_backfill(client, store, "2026-12-07", "2026-12-07", out=lambda _line: None, now=NOW, audit=False)
    plan = plan_backfill(store, "2026-12-07", "2026-12-07", now=NOW)
    assert plan.total_calls == 0
    assert plan.skipped_units == 7


def test_cli_dry_run_prints_plan_without_key(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("KRX_AUTH_KEY", raising=False)
    code = main(["--from", "2026-12-01", "--to", "2026-12-07", "--dry-run", "--root", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 0
    assert "[dry-run]" in out
    assert "거래일 5" in out
    assert "마스터 2종 포함" in out


# ---------------------------------------------------------------------------
# F3 — 빈 응답 3분기 (휴장 / 보류 / 장애)
# ---------------------------------------------------------------------------


def test_pending_boundary_is_publication_deadline_not_18h(store):
    """12-07(월) 데이터의 게시 시한은 12-08(화) 08:00 — 18:00 가정은 폐기됐다."""

    client = FakeClient({})
    before = run_backfill(
        client, store, "2026-12-07", "2026-12-07",
        out=lambda _line: None, now=datetime(2026, 12, 8, 7, 59, tzinfo=KST), audit=False,
    )
    assert before.days[0].status == "PENDING"
    assert before.days[0].calls == 2          # 시세 2종만 확인하고 기다린다

    after = run_backfill(
        client, store, "2026-12-07", "2026-12-07",
        out=lambda _line: None, now=datetime(2026, 12, 8, 8, 0, tzinfo=KST), audit=False,
    )
    day = after.days[0]
    assert day.status == "FAULT"
    assert after.error_count == 1
    assert "게시 시한" in day.errors[0]


def test_empty_on_trading_day_after_publish_is_error(store):
    client = FakeClient({})
    report = run_backfill(
        client, store, "2026-10-08", "2026-10-08",
        out=lambda _line: None, now=NOW, audit=False,
    )
    day = report.days[0]
    assert day.status == "FAULT"
    assert day.is_holiday is False
    assert report.holidays == 0
    assert report.error_count == 1


def test_empty_in_uncovered_calendar_year_is_error(store):
    """2015~2024는 휴장표가 없다 — 빈 응답을 휴장으로 확정하지 않고 오류로 승격한다."""

    client = FakeClient({})
    report = run_backfill(
        client, store, "2019-05-01", "2019-05-01",
        out=lambda _line: None, now=NOW, audit=False,
    )
    day = report.days[0]
    assert day.status == "FAULT"
    assert "달력 미보장" in day.errors[0]


def test_holiday_table_mismatch_warns_and_treats_as_trading(store):
    """표에 휴장인데 데이터가 오면 표를 의심하고 거래일로 처리한다(경고)."""

    client = FakeClient({path: rows_for(path) for path in ALL_PATHS}, ignore_calendar=True)
    report = run_backfill(
        client, store, "2026-10-09", "2026-10-09",
        out=lambda _line: None, now=NOW, audit=False,
    )
    day = report.days[0]
    assert day.status == "TRADING"
    assert day.stored and len(day.stored) == 7
    assert any("휴장표와 응답 불일치" in warning for warning in report.warnings)


def test_pending_day_does_not_fetch_master(store):
    client = FakeClient({})
    run_backfill(
        client, store, "2026-12-07", "2026-12-07",
        out=lambda _line: None, now=datetime(2026, 12, 8, 3, 0, tzinfo=KST), audit=False,
    )
    assert MASTER_KOSDAQ not in client.paths_called()


def test_checkpoint_skipped_holiday_keeps_status(store, tmp_path):
    """체크포인트로 호출을 아꿘도 판정(휴장)은 그대로 남는다."""

    checkpoint = Checkpoint(path=tmp_path / "cp.json", label="krx-backfill")
    checkpoint.mark("holiday/2026-10-09")
    client = FakeClient({})
    report = run_backfill(
        client, store, "2026-10-09", "2026-10-09",
        out=lambda _line: None, now=NOW, audit=False, checkpoint=checkpoint,
    )
    assert report.http_calls == 0
    assert report.days[0].status == "HOLIDAY"


# ---------------------------------------------------------------------------
# F9 — 시계 주입: 어떤 시각에 돌려도 같은 결과
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "moment",
    [
        datetime(2026, 12, 9, 0, 30, tzinfo=KST),
        datetime(2026, 12, 9, 8, 0, tzinfo=KST),
        datetime(2026, 12, 9, 15, 30, tzinfo=KST),
        datetime(2026, 12, 9, 18, 0, tzinfo=KST),
        datetime(2026, 12, 9, 21, 30, tzinfo=KST),
        datetime(2026, 12, 9, 23, 59, tzinfo=KST),
    ],
)
def test_clock_injection_gives_identical_result(store, moment):
    client = full_client()
    report = run_backfill(
        client, store, "2026-10-08", "2026-10-09",
        out=lambda _line: None, now=moment, audit=False,
    )
    kinds = [(day.day.isoformat(), day.status) for day in report.days]
    assert kinds == [("2026-10-08", "TRADING"), ("2026-10-09", "HOLIDAY")]
    assert report.http_calls == 7 + 2


def test_run_without_clock_uses_wall_clock_but_not_for_decisions(store, monkeypatch):
    """``now``를 주지 않아도 (실제 시각) 판정 규칙 자체는 결정적임을 확인한다.

    오래 지난 날짜는 게시 시한이 지났으므로, 실제 시각이 언제든 결과가 같다.
    """

    client = full_client()
    report = run_backfill(client, store, "2026-10-08", "2026-10-08", out=lambda _line: None, audit=False)
    assert report.days[0].status == "TRADING"
    assert report.error_count == 0


# ---------------------------------------------------------------------------
# F5 — 재개 판정이 해시를 본다
# ---------------------------------------------------------------------------


def _truncate(store: SnapshotStore, dataset: str, market: str, key: str, size: int = 12) -> None:
    path = store.data_path(dataset, market, key)
    path.write_bytes(path.read_bytes()[:size])


def test_truncated_partition_is_resent_on_resume(store):
    client = full_client()
    run_backfill(client, store, "2026-12-07", "2026-12-07", out=lambda _line: None, now=NOW, audit=False)
    _truncate(store, "krx_daily_quotes", "KOSDAQ", "2026-12-07", 12)
    with pytest.raises(Exception):
        store.read("krx_daily_quotes", "KOSDAQ", "2026-12-07")

    before = len(client.calls)
    second = run_backfill(client, store, "2026-12-07", "2026-12-07", out=lambda _line: None, now=NOW, audit=False)
    new_calls = client.calls[before:]

    assert [path for path, _ in new_calls] == [QUOTES_KOSDAQ]      # 잘린 파티션만 다시 받는다
    assert second.days[0].repaired == ["krx_daily_quotes:KOSDAQ"]
    assert second.days[0].stored == {"krx_daily_quotes:KOSDAQ": 2}
    assert len(store.read("krx_daily_quotes", "KOSDAQ", "2026-12-07")) == 2


def test_no_verify_keeps_old_skip_behaviour_but_documents_it(store):
    client = full_client()
    run_backfill(client, store, "2026-12-07", "2026-12-07", out=lambda _line: None, now=NOW, audit=False)
    _truncate(store, "krx_daily_quotes", "KOSDAQ", "2026-12-07", 12)

    before = len(client.calls)
    second = run_backfill(
        client, store, "2026-12-07", "2026-12-07",
        out=lambda _line: None, now=NOW, audit=False, verify_existing=False,
    )
    assert client.calls[before:] == []                      # --no-verify: 존재만 본다(구 동작)
    assert second.days[0].skipped                             # 그래서 조용한 구멍이 남는다


def test_audit_reports_damaged_partition_after_run(store):
    client = full_client()
    run_backfill(client, store, "2026-12-04", "2026-12-04", out=lambda _line: None, now=NOW, audit=False)
    _truncate(store, "krx_index_series", "KRX", "2026-12-04", 12)

    report = run_backfill(client, store, "2026-12-07", "2026-12-07", out=lambda _line: None, now=NOW, audit=True)
    assert report.audit_checked == 7 + 7      # 12-04 7개 + 12-07 7개
    assert len(report.audit_failures) == 1
    assert "krx_index_series/KRX/2026-12-04" in report.audit_failures[0]


def test_store_is_collected_with_verify_raises_on_truncation(store):
    store.write("krx_daily_quotes", "KOSDAQ", "2026-12-07", rows_for(QUOTES_KOSDAQ))
    _truncate(store, "krx_daily_quotes", "KOSDAQ", "2026-12-07", 12)
    assert store.is_collected("krx_daily_quotes", "KOSDAQ", "2026-12-07") is not None
    with pytest.raises(Exception):
        store.is_collected("krx_daily_quotes", "KOSDAQ", "2026-12-07", verify=True)


# ---------------------------------------------------------------------------
# 체크포인트·카운터·스로틀
# ---------------------------------------------------------------------------


def test_checkpoint_skips_already_confirmed_holiday(store, tmp_path):
    checkpoint = Checkpoint(path=tmp_path / "state" / "cp.json", label="krx-backfill")
    client = full_client()

    first = run_backfill(
        client, store, "2026-10-09", "2026-10-09",
        out=lambda _line: None, now=NOW, audit=False, checkpoint=checkpoint,
    )
    assert first.http_calls == 2
    assert first.days[0].status == "HOLIDAY"

    before = len(client.calls)
    second = run_backfill(
        client, store, "2026-10-09", "2026-10-09",
        out=lambda _line: None, now=NOW, audit=False, checkpoint=checkpoint,
    )
    assert client.calls[before:] == []                 # 확인 기록이 있어 호출 0회
    assert second.days[0].status == "HOLIDAY"
    assert any("체크포인트" in note for note in second.days[0].notes)


def test_budget_stops_the_run_before_the_limit(store):
    client = full_client()
    budget = CallBudget(capacity=20, label="KRX")

    report = run_backfill(
        client, store, "2026-12-07", "2026-12-09",
        out=lambda _line: None, now=NOW, audit=False, budget=budget,
    )
    assert report.stopped_reason                      # 정지선(95%)에서 멈췄다
    assert budget.used == 18                          # 20 × 0.95 = 19번째는 거절(그 아래까지만)
    assert report.http_calls == 18
    assert report.days and report.days[-1].is_fault


def test_throttle_spaces_calls(store):
    client = full_client()
    sleeps: list[float] = []
    run_backfill(
        client, store, "2026-12-07", "2026-12-07",
        out=lambda _line: None, now=NOW, audit=False, sleep=sleeps.append, request_interval=0.65,
    )
    assert len(sleeps) == 6                            # 첫 호출 뒤 6번
    assert all(0.6 <= value <= 0.66 for value in sleeps)


def test_warning_when_crossing_80_percent(store):
    client = full_client()
    budget = CallBudget(capacity=8, label="KRX")
    report = run_backfill(
        client, store, "2026-12-07", "2026-12-07",
        out=lambda _line: None, now=NOW, audit=False, budget=budget,
    )
    assert report.http_calls == 7
    assert any("경고선" in warning for warning in report.warnings)
