"""백필 CLI — 휴장·주말·재개·마스터 처리·리포트."""

from __future__ import annotations

import pytest

from data.backfill import main, run_backfill
from data.krx_client import ENDPOINTS, DailyPage, KRXEmptyResponseError, KRXHTTPError
from data.store import SnapshotStore


def rows_for(path: str, count: int = 2) -> tuple[dict[str, str], ...]:
    if path.startswith("idx/"):
        return tuple(
            {"BAS_DD": "20261207", "IDX_CLSS": "KOSDAQ", "IDX_NM": f"가상지수{i}", "CLSPRC_IDX": "700.00"}
            for i in range(count)
        )
    if "isu_base_info" in path:
        return tuple(
            {"ISU_CD": f"KR700000{i}000", "ISU_SRT_CD": f"00000{i}", "ISU_NM": f"가상{i}", "MKT_TP_NM": "KOSDAQ"}
            for i in range(count)
        )
    return tuple(
        {"BAS_DD": "20261207", "ISU_CD": f"00000{i}", "ISU_NM": f"가상{i}", "MKT_NM": "KOSDAQ"}
        for i in range(count)
    )


ALL_PATHS = [endpoint.path for endpoint in ENDPOINTS.values()]
QUOTES = "sto/ksq_bydd_trd"
INDEX = "idx/kosdaq_dd_trd"
MASTER = "sto/ksq_isu_base_info"


class FakeClient:
    """네트워크 없이 ``DailyPage``를 돌려주고 호출을 기록한다.

    실제 클라이언트와 같은 규칙을 지킨다: 휴장일에는 빈 배열, 종목 마스터의
    빈 배열은 ``KRXEmptyResponseError``.
    """

    def __init__(self, rows_by_path: dict[str, tuple] | None = None,
                 fail_paths: tuple[str, ...] = (), holidays: tuple[str, ...] = ()):
        self.rows_by_path = dict(rows_by_path or {})
        self.fail_paths = tuple(fail_paths)
        self.holidays = set(holidays)
        self.calls: list[tuple[str, str]] = []

    def fetch_daily(self, endpoint, bas_dd):
        day = str(bas_dd)[:10]
        self.calls.append((endpoint.path, day))
        if endpoint.path in self.fail_paths:
            raise KRXHTTPError(500, endpoint.path, b"boom")
        if day in self.holidays:
            rows: tuple = ()
        else:
            rows = tuple(self.rows_by_path.get(endpoint.path, ()))
        if not rows and not endpoint.empty_is_holiday:
            raise KRXEmptyResponseError(endpoint.path, day.replace("-", ""))
        return DailyPage(endpoint=endpoint, bas_dd=day.replace("-", ""), rows=rows)

    def paths_called(self) -> list[str]:
        return [path for path, _ in self.calls]

    def days_called(self) -> list[str]:
        return [day for _, day in self.calls]


@pytest.fixture
def store(tmp_path) -> SnapshotStore:
    return SnapshotStore(tmp_path / "store", format="csv")


@pytest.fixture
def full_client() -> FakeClient:
    return FakeClient({path: rows_for(path) for path in ALL_PATHS})


@pytest.fixture
def holiday_client() -> FakeClient:
    # 2026-10-09 한글날 — 휴장표에 있는 실제 휴장일(금요일)
    return FakeClient({path: rows_for(path) for path in ALL_PATHS}, holidays=("2026-10-09",))


def test_weekend_makes_no_calls(store, full_client):
    report = run_backfill(
        full_client, store, "2026-12-05", "2026-12-06",
        datasets=["krx_daily_quotes", "krx_index_series"], out=lambda _line: None,
    )
    assert full_client.calls == []
    assert report.days == []
    assert report.stored_partitions == 0


def test_holiday_is_not_stored_and_master_not_fetched(store, holiday_client):
    report = run_backfill(holiday_client, store, "2026-10-09", "2026-10-09", out=lambda _line: None)

    day = report.days[0]
    assert day.is_holiday is True
    assert day.market_open is False
    assert day.stored == {}
    # F1 수정 후: 시세 2종만 부르고 둘 다 비면 그날을 끝낸다(지수 3회 호출 없음).
    assert len(day.empty) == 2
    assert day.calls == 2
    assert MASTER not in holiday_client.paths_called()   # 휴장일엔 마스터를 받지 않는다
    assert any("종목 마스터" in note for note in day.notes)
    assert any("휴장표 확인" in note for note in day.notes)
    assert store.list_partitions("krx_daily_quotes") == []


def test_trading_day_stores_all_datasets(store, full_client):
    report = run_backfill(full_client, store, "2026-12-07", "2026-12-07", out=lambda _line: None)

    day = report.days[0]
    assert day.market_open is True
    assert day.is_holiday is False
    assert set(day.stored) == {
        "krx_daily_quotes:KOSPI", "krx_daily_quotes:KOSDAQ",
        "krx_index_series:KOSPI", "krx_index_series:KOSDAQ", "krx_index_series:KRX",
        "krx_stock_master:KOSPI", "krx_stock_master:KOSDAQ",
    }
    assert report.stored_partitions == 7
    assert report.stored_rows == 14
    assert report.trading_days == 1

    assert store.list_partitions("krx_daily_quotes", "KOSDAQ") == ["2026-12-07"]
    assert store.list_partitions("krx_stock_master", "KOSDAQ") == ["2026-12-07"]
    assert len(store.read("krx_daily_quotes", "KOSDAQ", "2026-12-07")) == 2


def test_rerun_is_resumable(store, full_client):
    run_backfill(full_client, store, "2026-12-07", "2026-12-07", out=lambda _line: None)
    assert len(full_client.calls) == 7

    before = len(full_client.calls)
    second = run_backfill(full_client, store, "2026-12-04", "2026-12-07", out=lambda _line: None)
    new_calls = full_client.calls[before:]

    # 12-07은 매니페스트(해시 확인)가 있어 다시 부르지 않는다. 새 호출은 12-04 7건뿐.
    assert len(new_calls) == 7
    assert all(day == "2026-12-04" for _, day in new_calls)
    assert second.days[-1].skipped and second.days[-1].stored == {}
    assert second.stored_partitions == 7


def test_partial_day_is_completed_on_rerun(store, full_client):
    """하루치 중 일부만 받은 상태에서 다시 돌리면 나머지만 채운다."""

    store.write("krx_daily_quotes", "KOSDAQ", "2026-12-07", rows_for(QUOTES))

    report = run_backfill(
        full_client, store, "2026-12-07", "2026-12-07",
        datasets=["krx_daily_quotes"], out=lambda _line: None,
    )
    assert full_client.paths_called() == ["sto/stk_bydd_trd"]   # KOSDAQ은 이미 있어 건너뜀
    assert report.days[0].skipped == ["krx_daily_quotes:KOSDAQ"]
    assert report.days[0].stored == {"krx_daily_quotes:KOSPI": 2}


def test_one_dataset_empty_while_market_open_is_flagged(store):
    client = FakeClient({QUOTES: rows_for(QUOTES), "sto/stk_bydd_trd": rows_for(QUOTES)})
    report = run_backfill(
        client, store, "2026-12-07", "2026-12-07",
        datasets=["krx_daily_quotes", "krx_index_series"], out=lambda _line: None,
    )
    day = report.days[0]
    assert day.market_open is True
    assert day.is_holiday is False
    assert sorted(day.suspicious) == ["krx_index_series:KOSDAQ", "krx_index_series:KOSPI", "krx_index_series:KRX"]


def test_http_error_is_reported_and_run_continues(store):
    client = FakeClient(
        {path: rows_for(path) for path in ALL_PATHS},
        fail_paths=("idx/krx_dd_trd",),
    )
    report = run_backfill(client, store, "2026-12-07", "2026-12-07", out=lambda _line: None)

    day = report.days[0]
    assert report.error_count == 1
    assert any("idx/krx_dd_trd" in error for error in day.errors)
    assert day.market_open is True          # 나머지 데이터셋은 저장됐다
    assert report.stored_partitions == 6


def test_master_empty_on_trading_day_is_error_not_holiday(store):
    client = FakeClient({path: rows_for(path) for path in ALL_PATHS if "isu_base_info" not in path})
    report = run_backfill(client, store, "2026-12-07", "2026-12-07", out=lambda _line: None)
    day = report.days[0]
    assert day.market_open is True
    assert sum("krx_stock_master" in error for error in day.errors) == 2
    assert store.list_partitions("krx_stock_master", "KOSDAQ") == []


def test_same_day_before_publish_is_pending_not_holiday(store):
    """게시 전(익영업일 08:00 이전) 빈 응답은 휴장이 아니라 보류다.

    시각은 주입한다 — 벽시계를 읽지 않으므로 밤낮 어느 때 돌려도 같은 결과다(F9).
    조이 레드팀이 21:31에 재현한 바로 그 시각을 쓴다.
    """

    from datetime import datetime

    from data.krx_calendar import KST

    client = FakeClient({})
    report = run_backfill(
        client, store, "2026-12-08", "2026-12-08",
        out=lambda _line: None, now=datetime(2026, 12, 8, 21, 31, tzinfo=KST),
    )
    day = report.days[0]
    assert day.pending is True
    assert day.is_holiday is False
    assert day.status == "PENDING"
    assert report.holidays == 0
    assert report.stored_partitions == 0
    assert store.list_partitions("krx_daily_quotes") == []
    assert MASTER not in client.paths_called()


def test_dry_run_makes_no_calls_and_stores_nothing(store, full_client):
    lines: list[str] = []
    report = run_backfill(full_client, store, "2026-12-07", "2026-12-07", dry_run=True, out=lines.append)
    assert full_client.calls == []
    assert report.days == []
    assert any("[dry-run]" in line for line in lines)
    assert store.list_partitions("krx_daily_quotes") == []

def test_cli_dry_run_wires_up(tmp_path, monkeypatch):
    # dry-run은 호출하지 않으므로 키가 없어도 계획을 낼 수 있다(F2).
    monkeypatch.delenv("KRX_AUTH_KEY", raising=False)
    code = main(["--from", "2026-12-07", "--to", "2026-12-07", "--dry-run", "--root", str(tmp_path)])
    assert code == 0


def test_cli_reports_bad_dataset(monkeypatch):
    monkeypatch.setenv("KRX_AUTH_KEY", "TEST_KEY")
    with pytest.raises(SystemExit) as excinfo:
        main(["--from", "2026-12-07", "--datasets", "nope", "--root", "/tmp/x"])
    assert excinfo.value.code == 2


def test_cli_without_key_fails_before_network(monkeypatch, tmp_path):
    monkeypatch.delenv("KRX_AUTH_KEY", raising=False)
    code = main(["--from", "2026-12-07", "--root", str(tmp_path)])
    assert code == 2


def test_report_summary_is_one_line(store, full_client):
    report = run_backfill(full_client, store, "2026-12-05", "2026-12-07", out=lambda _line: None)
    summary = report.summary()
    assert "\n" not in summary
    assert "거래일 1일" in summary
    assert "HTTP" in summary
