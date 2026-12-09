"""DART 백필 재현 테스트 — 결함 2건.

- **결함 1(법인 목록 연결)**: `corpCode.xml`(`dart_corp_map`) + KRX 마스터로 만든
  시장별 법인 목록이 백필 실행(CLI)까지 전달되는가. 넘기지 못하면 공시 수집 전에
  멈춘다(0건으로 진행하지 않는다).
- **결함 2(이어받기 판정)**: 소량 수집 뒤 다시 돌릴 때 아직 받지 않은 법인까지
  "완료"로 건너뛰지 않는가. 완료는 **파티션 + 매니페스트 해시**로만 인정한다.

네트워크를 쓰지 않는다. 모든 응답은 가짜 클라이언트가 돌려준다.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest

import data.backfill_dart as bd
from data.backfill_dart import CorpUniverseError, build_corp_universe, main, run_dart_backfill
from data.opendart_client import DartStatusError, DocumentBundle
from data.safety import CallBudget, Checkpoint
from data.store import SnapshotStore

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 9, 9, 0, tzinfo=KST)
START = date(2024, 1, 1)
END = date(2024, 12, 31)

CONTRACT_HTML = (
    "<table>"
    "<tr><td>계약금액</td><td>1,200억원</td></tr>"
    "<tr><td>계약기간</td><td>2024-01-01 ~ 2024-12-31</td></tr>"
    "</table>"
)

CORP_MAP_ROWS = [
    # 상장 3사(코스피 2, 코스닥 1) + 비상장 1 + 요청 시장 마스터에 없는 상장 1(코넥스 등)
    {"corp_code": "00000001", "corp_name": "가상전자", "stock_code": "900001",
     "modify_date": "20261201", "snapshot_date": "2026-12-08"},
    {"corp_code": "00000002", "corp_name": "가상소재", "stock_code": "900002",
     "modify_date": "20261201", "snapshot_date": "2026-12-08"},
    {"corp_code": "00000003", "corp_name": "가상바이오", "stock_code": "900003",
     "modify_date": "20261201", "snapshot_date": "2026-12-08"},
    {"corp_code": "00000004", "corp_name": "가상비상장", "stock_code": "",
     "modify_date": "20261201", "snapshot_date": "2026-12-08"},
    {"corp_code": "00000005", "corp_name": "가상코넥스", "stock_code": "900005",
     "modify_date": "20261201", "snapshot_date": "2026-12-08"},
]

MASTER_ROWS = {
    "KOSPI": [
        {"ISU_CD": "KRX900001", "ISU_SRT_CD": "900001", "ISU_NM": "가상전자", "MKT_TP_NM": "KOSPI"},
        {"ISU_CD": "KRX900002", "ISU_SRT_CD": "900002", "ISU_NM": "가상소재", "MKT_TP_NM": "KOSPI"},
    ],
    "KOSDAQ": [
        {"ISU_CD": "KRX900003", "ISU_SRT_CD": "900003", "ISU_NM": "가상바이오", "MKT_TP_NM": "KOSDAQ"},
    ],
}

FILINGS = {
    "00000001": [
        {"corp_code": "00000001", "stock_code": "900001", "report_nm": "단일판매ㆍ공급계약체결",
         "rcept_no": "20240321000001", "rcept_dt": "20240321", "rm": "", "corp_cls": "Y", "flr_nm": "가상전자"},
    ],
    "00000002": [
        {"corp_code": "00000002", "stock_code": "900002", "report_nm": "유상증자결정",
         "rcept_no": "20240321000002", "rcept_dt": "20240321", "rm": "", "corp_cls": "Y", "flr_nm": "가상소재"},
    ],
    "00000003": [
        {"corp_code": "00000003", "stock_code": "900003", "report_nm": "사업보고서",
         "rcept_no": "20240322000003", "rcept_dt": "20240322", "rm": "", "corp_cls": "K", "flr_nm": "가상바이오"},
    ],
}


class FakeDart:
    """``list.json``은 ``B`` 유형에만 행을 돌려준다(유형 4종 × 법인 = 4콜)."""

    def __init__(self, *, filings=None, failing_types=(), documents=None):
        self.calls: list[str] = []
        self.filings = FILINGS if filings is None else filings
        self.failing_types = set(failing_types)
        self.documents = documents or {
            "20240321000001": CONTRACT_HTML,
            "20240321000002": "<p>표가 없다</p>",
            "20240322000003": "<p>표가 없다</p>",
        }

    def corp_codes(self):  # pragma: no cover - 이 테스트는 매핑 스냅샷을 쓰지 않는다
        raise AssertionError("corp_codes()를 부르면 안 된다(스냅샷은 저장소에 있다)")

    def list_filings_guarded(self, bgn, end, *, corp_code=None, pblntf_ty=None, **kwargs):
        self.calls.append(f"list:{corp_code}:{pblntf_ty}")
        if pblntf_ty in self.failing_types:
            raise DartStatusError("800", "시스템 점검", "list.json")
        if pblntf_ty != "B":
            return ()
        return tuple(self.filings.get(corp_code, ()))

    def document(self, rcept_no):
        self.calls.append(f"document:{rcept_no}")
        return DocumentBundle(rcept_no=rcept_no, files={}, text=self.documents[rcept_no])

    def multi_account(self, bsns_year, reprt_code, corp_codes, *, fs_div=None):
        self.calls.append(f"fin:{bsns_year}:{reprt_code}:{len(corp_codes)}")
        return {
            "status": "000",
            "list": [
                {"corp_code": code, "fs_div": "CFS", "account_nm": "매출액",
                 "thstrm_amount": "100", "rcept_no": "20240516000010"}
                for code in corp_codes
            ],
        }


class MappingDart(FakeDart):
    """``corpCode.xml`` 스냅샷까지 돌려주는 가짜(``--stage all`` 한 번 실행용)."""

    def corp_codes(self):
        from data.opendart_client import CorpCode

        return {
            row["corp_code"]: CorpCode(row["corp_code"], row["corp_name"], row["stock_code"], row["modify_date"])
            for row in CORP_MAP_ROWS
        }


def stock_store(tmp_path, *, master=True, corp_map=True) -> SnapshotStore:
    """법인 목록 스냅샷 + KRX 마스터를 미리 넣은 저장소."""

    store = SnapshotStore(tmp_path / "_store", format="csv")
    if corp_map:
        store.write("dart_corp_map", "ALL", "2026-12-08", CORP_MAP_ROWS,
                    source="dart:corpCode.xml", extra={"unique_stock_codes": "4"})
    if master:
        for market, rows in MASTER_ROWS.items():
            store.write("krx_stock_master", market, "2026-12-07", rows, source="krx:isu_base_info")
    return store


def run(store, client, **kwargs):
    kwargs.setdefault("stage", "filing")
    kwargs.setdefault("start", START)
    kwargs.setdefault("end", END)
    kwargs.setdefault("markets", ("KOSPI", "KOSDAQ"))
    kwargs.setdefault("out", lambda _line: None)
    kwargs.setdefault("checkpoint", Checkpoint(path=None, label="dart-backfill"))
    kwargs.setdefault("now", NOW)
    return run_dart_backfill(client, store, **kwargs)


# -- 결함 1: 시장별 법인 목록 -------------------------------------------------

def test_build_corp_universe_joins_corp_map_with_krx_master(tmp_path):
    store = stock_store(tmp_path)
    universe = build_corp_universe(store, markets=("KOSPI", "KOSDAQ"))
    assert universe.by_market["KOSPI"] == ("00000001", "00000002")
    assert universe.by_market["KOSDAQ"] == ("00000003",)
    assert universe.counts == {"KOSPI": 2, "KOSDAQ": 1}
    # 비상장은 유니버스 밖(정상), 요청 시장 마스터에 없는 상장은 '미분류'로 남긴다(조용히 버리지 않는다)
    unresolved = {code for code, _name, _stock in universe.unresolved}
    assert unresolved == {"00000005"}
    assert any("미분류" in note for note in universe.notes)


def test_filing_stage_without_explicit_codes_uses_the_store_universe(tmp_path):
    store = stock_store(tmp_path)
    client = FakeDart()
    report = run(store, client)

    assert report.error_count == 0
    assert store.list_partitions("dart_filing", "KOSPI") == ["2024-03-21"]
    assert store.list_partitions("dart_filing", "KOSDAQ") == ["2024-03-22"]
    # KOSPI 2사 × 4유형 + KOSDAQ 1사 × 4유형
    assert len(client.calls) == 12


def test_universe_without_corp_map_fails_loudly(tmp_path):
    store = stock_store(tmp_path, corp_map=False)
    with pytest.raises(CorpUniverseError, match="dart_corp_map"):
        run(store, FakeDart())


def test_universe_without_krx_master_fails_loudly(tmp_path):
    store = stock_store(tmp_path, master=False)
    with pytest.raises(CorpUniverseError, match="krx_stock_master"):
        run(store, FakeDart())


def test_universe_market_with_no_members_fails_loudly(tmp_path):
    store = stock_store(tmp_path, master=False)
    store.write("krx_stock_master", "KOSPI", "2026-12-07", MASTER_ROWS["KOSPI"], source="krx")
    with pytest.raises(CorpUniverseError, match="KOSDAQ"):
        run(store, FakeDart())


def test_cli_filing_stage_runs_with_a_fake_client(tmp_path, monkeypatch):
    """점점이 재현한 경로 — 같은 실행 명령을 가짜 응답으로 돌린다."""

    store = stock_store(tmp_path)
    monkeypatch.setattr(bd, "OpenDartClient", lambda *a, **k: FakeDart())

    code = main([
        "--stage", "filing", "--from", "2024-01-01", "--to", "2024-12-31",
        "--root", str(store.root), "--state-dir", str(tmp_path / "_state"),
        "--now", NOW.isoformat(), "--interval", "0",
    ])
    assert code == 0
    assert store.list_partitions("dart_filing", "KOSPI") == ["2024-03-21"]
    assert store.list_partitions("dart_filing", "KOSDAQ") == ["2024-03-22"]


def test_cli_stage_all_fetches_the_corp_map_and_then_the_universe(tmp_path, monkeypatch):
    """한 번에 돌리는 경로 — 매핑 스냅샷을 먼저 받고 그걸로 시장 목록을 만든다."""

    store = stock_store(tmp_path, corp_map=False)
    monkeypatch.setattr(bd, "OpenDartClient", lambda *a, **k: MappingDart())

    code = main([
        "--stage", "all", "--from", "2024-01-01", "--to", "2024-12-31", "--years", "2024",
        "--root", str(store.root), "--state-dir", str(tmp_path / "_state"),
        "--now", NOW.isoformat(), "--interval", "0",
    ])
    assert code == 0
    assert store.list_partitions("dart_corp_map", "ALL") == ["2026-12-09"]
    assert store.list_partitions("dart_filing", "KOSPI") == ["2024-03-21"]
    assert store.list_partitions("dart_filing_fact", "KOSPI") == ["2024-03-21"]


def test_cli_corp_codes_json_is_an_explicit_override(tmp_path, monkeypatch):
    """마스터가 없어도 명시 목록을 주면 수집한다(오류 메시지가 안내하는 경로)."""

    store = SnapshotStore(tmp_path / "_store", format="csv")
    path = tmp_path / "corp_codes.json"
    path.write_text(json.dumps({"KOSPI": ["00000001"], "KOSDAQ": ["00000002"]}), encoding="utf-8")
    monkeypatch.setattr(bd, "OpenDartClient", lambda *a, **k: FakeDart())

    code = main([
        "--stage", "filing", "--from", "2024-01-01", "--to", "2024-12-31",
        "--root", str(store.root), "--state-dir", str(tmp_path / "_state"),
        "--corp-codes-json", str(path), "--now", NOW.isoformat(), "--interval", "0",
    ])
    assert code == 0
    assert store.list_partitions("dart_filing", "KOSPI") == ["2024-03-21"]


def test_cli_rejects_a_malformed_corp_codes_json(tmp_path, monkeypatch):
    store = SnapshotStore(tmp_path / "_store", format="csv")
    path = tmp_path / "corp_codes.json"
    path.write_text(json.dumps({"KOSPI": ["123"]}), encoding="utf-8")
    monkeypatch.setattr(bd, "OpenDartClient", lambda *a, **k: FakeDart())
    with pytest.raises(SystemExit):
        main([
            "--stage", "filing", "--from", "2024-01-01", "--to", "2024-12-31",
            "--root", str(store.root), "--state-dir", str(tmp_path / "_state"),
            "--corp-codes-json", str(path),
        ])


# -- 결함 2: 이어받기 판정 ----------------------------------------------------

def test_partial_run_leaves_unfetched_corporations_pending(tmp_path):
    store = stock_store(tmp_path)
    checkpoint = Checkpoint(path=None, label="dart-backfill")
    first = FakeDart()
    run(store, first, checkpoint=checkpoint, max_units=4)      # 법인 1곳(4유형)만
    assert [c for c in first.calls if c.startswith("list:00000001")]

    second = FakeDart()
    report = run(store, second, checkpoint=checkpoint)
    fetched = {c.split(":")[1] for c in second.calls if c.startswith("list:")}
    assert fetched == {"00000002", "00000003"}                 # 아직 안 받은 법인은 다시 부른다
    assert not any("HTTP 0회" in note for note in report.stages["filing"].notes)


def test_partial_type_failure_is_not_promoted_to_done(tmp_path):
    store = stock_store(tmp_path)
    checkpoint = Checkpoint(path=None, label="dart-backfill")
    broken = FakeDart(failing_types=("J",))
    report = run(store, broken, checkpoint=checkpoint)
    assert report.error_count                     # 실패는 보고된다

    healthy = FakeDart()
    run(store, healthy, checkpoint=checkpoint)
    fetched = {c.split(":")[1] for c in healthy.calls if c.startswith("list:")}
    assert "00000001" in fetched                  # 부분 실패 법인은 완료가 아니다


def test_resume_merges_rows_for_an_already_written_day(tmp_path):
    store = stock_store(tmp_path)
    checkpoint = Checkpoint(path=None, label="dart-backfill")
    run(store, FakeDart(), checkpoint=checkpoint, max_units=4)
    rows = store.read("dart_filing", "KOSPI", "2024-03-21")
    assert [r["corp_code"] for r in rows] == ["00000001"]

    run(store, FakeDart(), checkpoint=checkpoint)
    rows = store.read("dart_filing", "KOSPI", "2024-03-21")
    assert [r["corp_code"] for r in rows] == ["00000001", "00000002"]   # 새 법인 행이 합쳐진다


def test_budget_stop_keeps_the_remaining_corporations_pending(tmp_path):
    store = stock_store(tmp_path)
    checkpoint = Checkpoint(path=None, label="dart-backfill")
    run(store, FakeDart(), checkpoint=checkpoint, budget=CallBudget(capacity=5, label="DART"))

    second = FakeDart()
    run(store, second, checkpoint=checkpoint)
    fetched = {c.split(":")[1] for c in second.calls if c.startswith("list:")}
    assert "00000002" in fetched and "00000003" in fetched


def test_full_rerun_is_zero_calls_and_keeps_the_partitions(tmp_path):
    store = stock_store(tmp_path)
    checkpoint = Checkpoint(path=None, label="dart-backfill")
    run(store, FakeDart(), checkpoint=checkpoint)
    before = store.verify("dart_filing", "KOSPI", "2024-03-21").sha256

    second = FakeDart()
    report = run(store, second, checkpoint=checkpoint)
    assert second.calls == []
    assert any("HTTP 0회" in note for note in report.stages["filing"].notes)
    assert store.verify("dart_filing", "KOSPI", "2024-03-21").sha256 == before


def test_rerun_without_checkpoint_does_not_duplicate_rows(tmp_path):
    store = stock_store(tmp_path)
    run(store, FakeDart(), checkpoint=None)
    first = store.read("dart_filing", "KOSPI", "2024-03-21")

    run(store, FakeDart(), checkpoint=None)
    second = store.read("dart_filing", "KOSPI", "2024-03-21")
    assert second == first                        # 같은 행을 두 번 더하지 않는다


def test_resume_produces_the_same_partitions_as_one_full_run(tmp_path):
    """끊어 받은 결과가 한 번에 받은 결과와 **바이트까지** 같다(이어받기의 본질)."""

    full = stock_store(tmp_path / "full")
    run(full, FakeDart())

    partial = stock_store(tmp_path / "partial")
    checkpoint = Checkpoint(path=None, label="dart-backfill")
    for _ in range(6):                       # 법인 하나(4유형)씩만 받으며 재개한다
        run(partial, FakeDart(), checkpoint=checkpoint, max_units=3)

    for market in ("KOSPI", "KOSDAQ"):
        assert full.list_partitions("dart_filing", market) == partial.list_partitions("dart_filing", market)
        for day in full.list_partitions("dart_filing", market):
            assert full.read("dart_filing", market, day) == partial.read("dart_filing", market, day)
            assert (
                full.verify("dart_filing", market, day).sha256
                == partial.verify("dart_filing", market, day).sha256
            )

    # 이어받기가 끝나면 범위 영수증이 서서 다시 돌려도 호출이 없다.
    last = FakeDart()
    run(partial, last, checkpoint=checkpoint)
    assert last.calls == []


def test_checkpoint_marks_without_partitions_are_discarded(tmp_path):
    """저장물이 사라졌는데 완료 표시만 남은 상태를 "완료"로 믿지 않는다."""

    store = stock_store(tmp_path)
    checkpoint = Checkpoint(path=None, label="dart-backfill")
    run(store, FakeDart(), checkpoint=checkpoint)
    # 저장소만 지우고 상태(_state)는 남긴 상황을 만든다
    import shutil

    shutil.rmtree(store.root / "dart_filing")
    assert checkpoint.done

    second = FakeDart()
    report = run(store, second, checkpoint=checkpoint)
    assert second.calls                                  # 표시를 지우고 다시 받는다
    assert any("파티션이 없다" in note for note in report.stages["filing"].notes)
    assert store.list_partitions("dart_filing", "KOSPI") == ["2024-03-21"]


def test_a_damaged_partition_invalidates_the_completion_receipt(tmp_path):
    store = stock_store(tmp_path)
    checkpoint = Checkpoint(path=None, label="dart-backfill")
    run(store, FakeDart(), checkpoint=checkpoint)
    path = store.data_path("dart_filing", "KOSPI", "2024-03-21")
    path.write_bytes(path.read_bytes()[:12])

    second = FakeDart()
    report = run(store, second, checkpoint=checkpoint)
    assert second.calls                                   # 손상 파티션은 다시 받아 고친다
    assert any("손상" in note for note in report.stages["filing"].notes)
    store.verify("dart_filing", "KOSPI", "2024-03-21")


# -- 같은 결함류: fact·재무의 부분 수집 --------------------------------------

def test_partial_facts_day_is_not_written_as_complete(tmp_path):
    store = stock_store(tmp_path)
    run(store, FakeDart())                                        # 원장 먼저
    checkpoint = Checkpoint(path=None, label="dart-backfill")
    first = FakeDart()
    run(store, first, stage="facts", checkpoint=checkpoint, max_units=1)
    assert len([c for c in first.calls if c.startswith("document:")]) == 1
    assert store.list_partitions("dart_filing_fact", "KOSPI") == []   # 부분 수집은 파티션을 만들지 않는다

    second = FakeDart()
    run(store, second, stage="facts", checkpoint=checkpoint)
    rows = store.read("dart_filing_fact", "KOSPI", "2024-03-21")
    assert {r["rcept_no"] for r in rows} == {"20240321000001", "20240321000002"}


def test_partial_fin_run_merges_remaining_chunks(tmp_path, monkeypatch):
    monkeypatch.setattr(bd, "MAX_MULTI_COMPANIES", 2)              # 코스피 3사 → 묶음 2개
    store = stock_store(tmp_path)
    checkpoint = Checkpoint(path=None, label="dart-backfill")
    codes = {"KOSPI": ["00000001", "00000002", "00000003"], "KOSDAQ": ["00000005"]}
    # ``sorted(REPRT_CODES)``의 첫 보고서는 사업보고서(11011)다 → 첫 호출이 그 묶음 0이다
    run(store, FakeDart(), stage="fin", years=(2024,), checkpoint=checkpoint,
        corp_codes_by_market=codes, max_units=1)
    first_rows = store.read("dart_fin_annual", "KOSPI", "2024-12-31")
    assert {r["ticker"] for r in first_rows} == {"900001", "900002"}

    second = FakeDart()
    run(store, second, stage="fin", years=(2024,), checkpoint=checkpoint, corp_codes_by_market=codes)
    assert second.calls                                    # 남은 묶음을 실제로 부른다
    rows = store.read("dart_fin_annual", "KOSPI", "2024-12-31")
    assert {r["ticker"] for r in rows} == {"900001", "900002", "900003"}   # 남은 묶음이 합쳐진다
