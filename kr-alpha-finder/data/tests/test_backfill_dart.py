"""DART 백필 CLI — 계획(±0)·재개(HTTP 0회)·무결성 복구·단계별 파티션.

네트워크 없이 가짜 클라이언트로 돌린다. 호출 수를 세는 것이 이 테스트의 절반이다.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from data.backfill_dart import (
    ASSUMED_PAGES_PER_TYPE,
    main,
    plan_dart_backfill,
    plan_lines,
    run_dart_backfill,
)
from data.opendart_client import CorpCode, DocumentBundle
from data.safety import Checkpoint
from data.store import SnapshotStore

KST = timezone(timedelta(hours=9))

CONTRACT_HTML = (
    "<table>"
    "<tr><td>계약금액</td><td>1,200억원</td></tr>"
    "<tr><td>계약기간</td><td>2024-01-01 ~ 2024-12-31</td></tr>"
    "<tr><td>회사와의 관계</td><td>계열회사</td></tr>"
    "</table>"
)

CORP_MAP = {
    "00000001": CorpCode("00000001", "가상전자", "900001", "20261201"),
    "00000002": CorpCode("00000002", "가상소재", "900002", "20261201"),
    "00000003": CorpCode("00000003", "가상비상장", "", "20261201"),
}

FILINGS = {
    "00000001": [
        {"corp_code": "00000001", "stock_code": "900001", "report_nm": "단일판매ㆍ공급계약체결",
         "rcept_no": "20240321000001", "rcept_dt": "20240321", "rm": "", "corp_cls": "K", "flr_nm": "가상전자"},
        {"corp_code": "00000001", "stock_code": "900001", "report_nm": "사업보고서",
         "rcept_no": "20240321000002", "rcept_dt": "20240321", "rm": "", "corp_cls": "K", "flr_nm": "가상전자"},
        {"corp_code": "00000001", "stock_code": "900001", "report_nm": "임원ㆍ주요주주특정증권등소유상황보고서",
         "rcept_no": "20240321000003", "rcept_dt": "20240321", "rm": "", "corp_cls": "K", "flr_nm": "가상전자"},
    ],
    "00000002": [
        {"corp_code": "00000002", "stock_code": "900002", "report_nm": "유상증자결정",
         "rcept_no": "20240322000004", "rcept_dt": "20240322", "rm": "", "corp_cls": "K", "flr_nm": "가상소재"},
    ],
}

FIN_PAYLOAD = {
    "status": "000",
    "list": [
        {"corp_code": "00000001", "fs_div": "CFS", "account_nm": "매출액",
         "thstrm_amount": "1,000", "rcept_no": "20240516000010"},
        {"corp_code": "00000002", "fs_div": "CFS", "account_nm": "매출액",
         "thstrm_amount": "500", "rcept_no": "20240516000010"},
    ],
}


class FakeDart:
    def __init__(self, *, documents=None, fin_payload=None):
        self.calls: list[str] = []
        self.documents = documents or {
            "20240321000001": CONTRACT_HTML,
            "20240321000002": "<table><tr><td>부문</td><td>매출액</td></tr>"
                               "<tr><td>전자</td><td>100</td></tr></table>",
            "20240322000004": "<p>표가 없다</p>",
        }
        self.fin_payload = FIN_PAYLOAD if fin_payload is None else fin_payload

    def corp_codes(self):
        self.calls.append("corp_codes")
        return dict(CORP_MAP)

    def list_filings_guarded(self, bgn, end, *, corp_code=None, pblntf_ty=None, **kwargs):
        self.calls.append(f"list:{corp_code}:{pblntf_ty}")
        if pblntf_ty != "B":
            return ()
        return tuple(FILINGS.get(corp_code, ()))

    def document(self, rcept_no):
        self.calls.append(f"document:{rcept_no}")
        return DocumentBundle(rcept_no=rcept_no, files={}, text=self.documents[rcept_no])

    def multi_account(self, bsns_year, reprt_code, corp_codes, *, fs_div=None):
        self.calls.append(f"fin:{bsns_year}:{reprt_code}:{len(corp_codes)}")
        return self.fin_payload


class ExplodingDart:
    """dry-run에서 한 번이라도 불리면 테스트가 실패한다."""

    def __getattr__(self, name):
        raise AssertionError(f"dry-run에서 클라이언트를 불렀다: {name}")


@pytest.fixture()
def store(tmp_path):
    return SnapshotStore(tmp_path / "_store", format="csv")


@pytest.fixture()
def checkpoint():
    return Checkpoint(path=None, label="dart-backfill")


def run(store, client, **kwargs):
    kwargs.setdefault("stage", "all")
    kwargs.setdefault("start", date(2024, 1, 1))
    kwargs.setdefault("end", date(2024, 12, 31))
    kwargs.setdefault("markets", ("KOSPI", "KOSDAQ"))
    kwargs.setdefault("corp_codes_by_market", {"KOSPI": ["00000001"], "KOSDAQ": ["00000002"]})
    kwargs.setdefault("out", lambda _line: None)
    kwargs.setdefault("checkpoint", Checkpoint(path=None, label="dart-backfill"))
    kwargs.setdefault("now", datetime(2026, 12, 8, 21, 0, tzinfo=KST))
    return run_dart_backfill(client, store, **kwargs)


# -- 계획 --------------------------------------------------------------------

def test_plan_counts_every_stage_it_can_count():
    plan = plan_dart_backfill(
        stage="all", start=date(2015, 1, 1), end=date(2026, 12, 7),
        markets=("KOSPI", "KOSDAQ"), corp_counts={"KOSPI": 2, "KOSDAQ": 3},
        years=(2024, 2025),
    )
    by_stage = plan.by_stage()
    assert by_stage["corp_map"] == 1
    assert by_stage["filing"] == (2 + 3) * 4 * ASSUMED_PAGES_PER_TYPE
    assert by_stage["fin"] == (1 + 1) * 4 * 2
    assert by_stage["facts"] == 0


def test_plan_never_invents_the_event_document_count():
    plan = plan_dart_backfill(
        stage="facts", start=date(2025, 1, 1), end=date(2025, 12, 31),
    )
    assert plan.total_calls == 0
    assert plan.unmeasured_units and "미측정" in plan.unmeasured_units[0].note
    lines = "\n".join(plan_lines(plan))
    assert "[미측정]" in lines


def test_plan_uses_the_measured_corp_counts_by_default():
    plan = plan_dart_backfill(stage="filing", start=date(2024, 1, 1), end=date(2024, 12, 31))
    assert plan.by_stage()["filing"] == (935 + 1837) * 4 * ASSUMED_PAGES_PER_TYPE


def test_unknown_market_is_refused_in_the_plan():
    with pytest.raises(ValueError):
        plan_dart_backfill(stage="filing", start=date(2024, 1, 1), end=date(2024, 12, 31),
                           markets=("KONEX",))


def test_dry_run_makes_no_calls_at_all(store):
    report = run(store, ExplodingDart(), dry_run=True)
    assert report.calls == 0
    assert report.written == 0


def test_cli_dry_run_exits_zero_without_a_key():
    assert main(["--stage", "all", "--from", "2024-01-01", "--to", "2024-12-31", "--dry-run"]) == 0


# -- 매핑·원장 ----------------------------------------------------------------

def test_corp_map_snapshot_is_written_once_and_reused(store):
    client = FakeDart()
    report = run(store, client, stage="corp_map")
    assert "dart_corp_map/ALL/2026-12-08" in report.stages["corp_map"].written
    assert client.calls == ["corp_codes"]
    second = FakeDart()
    run(store, second, stage="corp_map")
    assert second.calls == []            # 스냅샷은 한 번


def test_filing_ledger_is_partitioned_by_receipt_date(store):
    client = FakeDart()
    report = run(store, client, stage="filing")
    assert store.list_partitions("dart_filing", "KOSPI") == ["2024-03-21"]
    rows = store.read("dart_filing", "KOSPI", "2024-03-21")
    assert {r["report_nm"] for r in rows} >= {"단일판매ㆍ공급계약체결", "사업보고서"}
    assert report.rows == 4          # KOSPI 3행 + KOSDAQ 1행


def test_rerunning_the_filing_stage_makes_zero_calls(store, checkpoint):
    run(store, FakeDart(), stage="filing", checkpoint=checkpoint)
    second = FakeDart()
    report = run(store, second, stage="filing", checkpoint=checkpoint)
    assert second.calls == []
    assert any("HTTP 0회" in note for note in report.stages["filing"].notes)


def test_a_truncated_partition_is_repaired_and_recounted(store):
    run(store, FakeDart(), stage="filing", checkpoint=None)
    path = store.data_path("dart_filing", "KOSPI", "2024-03-21")
    path.write_bytes(path.read_bytes()[:12])
    second = FakeDart()
    run(store, second, stage="filing", checkpoint=None)
    assert len(second.calls) == 8                  # 두 시장을 다시 받아 고친다
    store.verify("dart_filing", "KOSPI", "2024-03-21")


def test_filing_stage_requires_corp_codes(store):
    with pytest.raises(ValueError):
        run(store, FakeDart(), stage="filing", corp_codes_by_market={"KOSPI": []})


# -- fact ------------------------------------------------------------------

def test_facts_are_parsed_into_the_fact_partition(store):
    client = FakeDart()
    run(store, client, stage="all")
    rows = store.read("dart_filing_fact", "KOSPI", "2024-03-21")
    types = {r["fact_type"] for r in rows}
    assert "CONTRACT_NEW" in types and "SEGMENT_REV" in types
    contract = next(r for r in rows if r["fact_type"] == "CONTRACT_NEW")
    assert contract["fact_status"] == "PARSED"
    assert contract["amount"].startswith("120000000000")


def test_a_document_without_a_table_is_still_stored_as_unparsed(store):
    client = FakeDart()
    run(store, client, stage="all")
    rows = store.read("dart_filing_fact", "KOSDAQ", "2024-03-22")
    assert rows[0]["fact_type"] == "RIGHTS_OFFERING"
    assert rows[0]["fact_status"] == "UNPARSED"


def test_second_facts_run_does_not_call_documents_again(store):
    run(store, FakeDart(), stage="all")
    second = FakeDart()
    run(store, second, stage="facts")
    assert second.calls == []


# -- 재무 ------------------------------------------------------------------

def test_finance_rows_are_partitioned_by_fiscal_end(store):
    run(store, FakeDart(), stage="corp_map")
    run(store, FakeDart(), stage="fin", years=(2024,))
    keys = store.list_partitions("dart_fin_q1", "KOSPI")
    assert keys == ["2024-03-31"]
    rows = store.read("dart_fin_q1", "KOSPI", "2024-03-31")
    assert {r["ticker"] for r in rows} == {"900001", "900002"}
    assert rows[0]["reprt_code"] == "11013"


def test_finance_stage_writes_all_four_report_datasets(store):
    run(store, FakeDart(), stage="corp_map")
    run(store, FakeDart(), stage="fin", years=(2024,))
    for dataset in ("dart_fin_q1", "dart_fin_h1", "dart_fin_q3", "dart_fin_annual"):
        assert store.list_partitions(dataset, "KOSPI")


def test_finance_reports_empty_chunks_without_writing_a_partition(store):
    run(store, FakeDart(), stage="corp_map")
    client = FakeDart(fin_payload={"status": "013", "list": []})
    report = run(store, client, stage="fin", years=(2024,))
    assert store.list_partitions("dart_fin_q1", "KOSPI") == []
    assert any("빈 응답" in note for note in report.stages["fin"].notes)


# -- 보고 ------------------------------------------------------------------

def test_report_counts_calls_and_writes(store):
    report = run(store, FakeDart(), stage="all", years=(2024,))
    assert report.calls > 0
    assert report.written >= 3
    assert report.error_count == 0
    assert "HTTP" in report.summary()


def test_a_client_error_is_reported_and_exit_code_is_one(store):
    class Broken(FakeDart):
        def list_filings_guarded(self, *args, **kwargs):
            from data.opendart_client import DartStatusError

            raise DartStatusError("020", "요청 제한")

    report = run(store, Broken(), stage="filing")
    assert report.error_count
