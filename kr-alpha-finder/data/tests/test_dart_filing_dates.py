"""공시 접수일 처리 규칙 — 재현에서 고친 규칙까지.

2026-12-09 점점(집 PC) 실측 보고: 공시 목록 본배치가 **6회째**에 앱의
``DartLedgerError``로 멈췄다(파티션·행 0). 응답 ``rcept_dt``가 14자리
``rcept_no`` 앞 8자리 날짜보다 **하루 늦은** 공시 1건이 원인이고, 같은 응답이
다시 오는 현상도 확인됐다.

이 파일은 그 중단을 **실호출 없이** 픽스처로 재현하고, 규칙 6개를 고정한다.

1. ``rcept_no``와 ``rcept_dt``를 둘 다 보존한다(한쪽으로 덮어쓰지 않는다).
2. 백테스트 시점(as-of)은 두 날짜 중 **더 늦은** 날짜다 — 이른 시점을 쓰지 않는다.
3. 불일치는 ``DATE_MISMATCH``로 태깅하고 배치·파티션 메타에 건수·최대 차이를 남긴다
   (행을 버리거나 건너뛰지 않는다).
4. as-of를 정할 수 없는 건만 ``UNRESOLVED_DATE``로 분리 보관하고 배치를 완료로
   표시하지 않는다(하드 실패는 이 경우로 한정).
5. ``rcept_no`` 중복 응답은 1행으로 병합하고, 최신 응답 값을 쓰되 응답 개수를 남긴다.
6. ``g0_report``가 불일치 건수·비율·최대 일수와 미해소 건수를 데이터 품질 지표로
   내고, 미해소가 0이 아니면 AF-G0 판정에 그 사실이 드러난다.

네트워크를 쓰지 않는다.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

import data.backfill_dart as bd
from data.dart_ledger import (
    DATE_MISMATCH,
    DATE_OK,
    UNRESOLVED_DATE,
    DART_FILING_COLUMNS,
    DateQuality,
    FilingRow,
    date_quality,
    effective_facts,
    filing_from_row,
    merge_duplicate_filings,
    resolve_receipt_dates,
)
from data.g0_report import G0Stage2Report, main as g0_main
from data.safety import Checkpoint
from data.store import SnapshotStore

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 9, 9, 0, tzinfo=KST)
START = date(2026, 12, 1)
END = date(2026, 12, 31)
CORP = "00000001"


def filing_row(**overrides) -> dict:
    row = {
        "corp_code": CORP, "stock_code": "900001", "report_nm": "단일판매ㆍ공급계약체결",
        "rcept_no": "20261207000101", "rcept_dt": "20261208", "rm": "",
        "corp_cls": "Y", "flr_nm": "가상전자",
    }
    row.update(overrides)
    return row


#: 점점이 본 응답 그대로 — 접수번호 날짜(12/07)보다 접수일자(12/08)가 하루 늦다.
LATE_RECEPT_DT = filing_row()
#: 반대 방향 — 접수일자가 접수번호 날짜보다 하루 이르다(as-of는 늦은 쪽).
EARLY_RECEPT_DT = filing_row(rcept_no="20261207000102", rcept_dt="20261206",
                             report_nm="유상증자결정")
#: 정상 — 두 날짜가 같다.
ALIGNED = filing_row(rcept_no="20261207000103", rcept_dt="20261207",
                     report_nm="사업보고서")
#: 판정 불가 — 접수일자 필드가 비었다.
MISSING_RECEPT_DT = filing_row(rcept_no="20261207000104", rcept_dt="",
                               report_nm="임원ㆍ주주특별관계자")


class DateFake:
    """``list.json`` 응답을 유형별로 돌려주는 가짜 클라이언트."""

    def __init__(self, by_type=None):
        self.calls: list[str] = []
        self.by_type = {"B": [LATE_RECEPT_DT, EARLY_RECEPT_DT, ALIGNED]} if by_type is None else by_type

    def list_filings_guarded(self, bgn, end, *, corp_code=None, pblntf_ty=None, **kwargs):
        self.calls.append(f"list:{corp_code}:{pblntf_ty}")
        return tuple(self.by_type.get(pblntf_ty, ()))

    def document(self, rcept_no):  # pragma: no cover - 이 테스트는 원문을 받지 않는다
        raise AssertionError("document()를 부르면 안 된다")

    def multi_account(self, *args, **kwargs):  # pragma: no cover
        raise AssertionError("multi_account()를 부르면 안 된다")


def run(store, client, **kwargs):
    kwargs.setdefault("stage", "filing")
    kwargs.setdefault("start", START)
    kwargs.setdefault("end", END)
    kwargs.setdefault("markets", ("KOSPI",))
    kwargs.setdefault("corp_codes_by_market", {"KOSPI": [CORP]})
    kwargs.setdefault("out", lambda _line: None)
    kwargs.setdefault("checkpoint", Checkpoint(path=None, label="dart-backfill"))
    kwargs.setdefault("now", NOW)
    return run_dart(client, store, **kwargs)


def run_dart(client, store, **kwargs):
    return bd.run_dart_backfill(client, store, **kwargs)


@pytest.fixture()
def store(tmp_path):
    return SnapshotStore(tmp_path / "_store", format="csv")


# -- 규칙 0: 날짜 판정 자체 --------------------------------------------------

def test_both_dates_are_reported_when_they_disagree():
    resolved = resolve_receipt_dates("20261207000101", "20261208")
    assert resolved.rcept_no_dt == date(2026, 12, 7)
    assert resolved.rcept_dt == date(2026, 12, 8)
    assert resolved.asof_dt == date(2026, 12, 8)          # 더 늦은 쪽
    assert resolved.status == DATE_MISMATCH
    assert resolved.diff_days == 1


def test_asof_is_never_earlier_than_either_date():
    early = resolve_receipt_dates("20261207000102", "20261206")
    assert early.asof_dt == date(2026, 12, 7)             # 접수번호 날짜가 더 늦다
    assert early.status == DATE_MISMATCH
    aligned = resolve_receipt_dates("20261207000103", "2026-12-07")
    assert aligned.status == DATE_OK and aligned.asof_dt == date(2026, 12, 7)


@pytest.mark.parametrize("rcept_dt", ["", None, "2026-13-01", "20261208x"])
def test_a_broken_receipt_date_cannot_be_resolved(rcept_dt):
    resolved = resolve_receipt_dates("20261207000101", rcept_dt)
    assert resolved.status == UNRESOLVED_DATE
    assert resolved.asof_dt is None


def test_a_broken_receipt_number_cannot_be_resolved():
    assert resolve_receipt_dates("2026-12-07-1", "20261207").status == UNRESOLVED_DATE


# -- 규칙 1~3: 둘 다 보존 · as-of · 태깅 -------------------------------------

def test_the_mismatched_filing_is_stored_with_both_dates(store):
    run(store, DateFake())

    rows = {row["rcept_no"]: row for row in store.read("dart_filing", "KOSPI", "2026-12-08")}
    row = rows["20261207000101"]
    assert row["rcept_no"] == "20261207000101"            # 접수번호 그대로
    assert row["rcept_dt"] == "2026-12-08"                # 응답 접수일자 그대로
    assert row["rcept_no_dt"] == "2026-12-07"             # 접수번호 앞 8자리
    assert row["asof_dt"] == "2026-12-08"
    assert row["date_status"] == DATE_MISMATCH
    assert row["date_diff_days"] == "1"


def test_the_earlier_direction_uses_the_later_date_as_asof(store):
    run(store, DateFake())
    rows = {row["rcept_no"]: row for row in store.read("dart_filing", "KOSPI", "2026-12-06")}
    row = rows["20261207000102"]
    assert row["rcept_dt"] == "2026-12-06"
    assert row["rcept_no_dt"] == "2026-12-07"
    assert row["asof_dt"] == "2026-12-07"                 # 이른 시점을 쓰지 않는다


def test_a_mismatch_never_drops_rows_or_stops_the_batch(store):
    report = run(store, DateFake())
    assert report.error_count == 0
    stored = [row for day in store.list_partitions("dart_filing", "KOSPI")
              for row in store.read("dart_filing", "KOSPI", day)]
    assert {row["rcept_no"] for row in stored} == {
        "20261207000101", "20261207000102", "20261207000103",
    }


def test_the_partition_meta_counts_mismatches_and_the_largest_gap(store):
    run(store, DateFake())
    late = store.verify("dart_filing", "KOSPI", "2026-12-08")
    assert late.extra["rcept_date_mismatch"] == "1"
    assert late.extra["rcept_date_max_diff_days"] == "1"
    aligned = store.verify("dart_filing", "KOSPI", "2026-12-07")
    assert aligned.extra["rcept_date_mismatch"] == "0"


def test_the_batch_meta_records_the_mismatch_summary(store):
    checkpoint = Checkpoint(path=None, label="dart-backfill")
    report = run(store, DateFake(), checkpoint=checkpoint)
    assert report.date_quality.mismatch == 2
    assert report.date_quality.max_diff_days == 1
    assert report.date_quality.total == 3
    recorded = checkpoint.meta["filing_date_quality"]["filing/KOSPI/2026-12-01_2026-12-31"]
    assert recorded["rcept_date_mismatch"] == "2"
    assert recorded["rcept_date_max_diff_days"] == "1"
    assert recorded["unresolved_date"] == "0"


def test_the_backtest_asof_is_not_earlier_than_the_filing_was_public(store):
    run(store, DateFake())
    row = filing_from_row(store.read("dart_filing", "KOSPI", "2026-12-08")[0])
    fact = {"rcept_no": row.rcept_no, "parent_rcept_no": "", "amount": "100"}
    # 접수번호 날짜(12/07)+1일 뒤에는 이미 볼 수 있었다고 계산하면 미래참조다.
    selected, _ = effective_facts([fact], [row], datetime(2026, 12, 8, 12, 0, tzinfo=KST))
    assert selected == []
    selected, _ = effective_facts([fact], [row], datetime(2026, 12, 9, 0, 0, tzinfo=KST))
    assert [item["rcept_no"] for item in selected] == [row.rcept_no]


# -- 규칙 4: 판정 불가만 중단 ------------------------------------------------

def test_an_unresolvable_date_is_quarantined_and_the_batch_is_not_complete(store):
    client = DateFake({"B": [LATE_RECEPT_DT, MISSING_RECEPT_DT]})
    checkpoint = Checkpoint(path=None, label="dart-backfill")

    with pytest.raises(ValueError) as excinfo:
        run(store, client, checkpoint=checkpoint)
    assert "UNRESOLVED_DATE" in str(excinfo.value)

    # 판정할 수 있었던 행은 버리지 않고 저장한다.
    stored = [row for day in store.list_partitions("dart_filing", "KOSPI")
              for row in store.read("dart_filing", "KOSPI", day)]
    assert [row["rcept_no"] for row in stored] == ["20261207000101"]

    quarantine = store.read("dart_filing_unresolved", "KOSPI", NOW.date().isoformat())
    assert [(row["rcept_no_raw"], row["reason"]) for row in quarantine] == [
        ("20261207000104", "RCEPT_DT_MISSING"),
    ]

    # 배치는 완료가 아니다 — 범위 영수증도, 법인 완료 표시도 남기지 않는다.
    assert not checkpoint.meta.get("filing_receipts")
    assert not checkpoint.is_done(f"filing/KOSPI/2026-12-01_2026-12-31/{CORP}")


def test_a_broken_receipt_number_is_quarantined_too(store):
    client = DateFake({"B": [filing_row(rcept_no="20261207000", rcept_dt="20261207")]})
    with pytest.raises(ValueError):
        run(store, client)
    quarantine = store.read("dart_filing_unresolved", "KOSPI", NOW.date().isoformat())
    assert quarantine[0]["reason"] == "RCEPT_NO_BROKEN"


def test_a_later_resolved_filing_stops_counting_as_unresolved(store):
    """분리 보관은 append-only지만, 원장에 들어오면 미해소 집계에서 빠진다."""

    with pytest.raises(ValueError):
        run(store, DateFake({"B": [MISSING_RECEPT_DT]}))
    quarantine = store.read("dart_filing_unresolved", "KOSPI", NOW.date().isoformat())
    assert len(quarantine) == 1                         # 원 응답은 지우지 않는다

    fixed = filing_row(rcept_no="20261207000104", rcept_dt="20261207")
    report = run(store, DateFake({"B": [fixed]}))
    assert report.date_quality.unresolved == 0
    assert report.date_quality.total == 1
    assert len(store.read("dart_filing_unresolved", "KOSPI", NOW.date().isoformat())) == 1


# -- 규칙 5: 중복 응답 병합 --------------------------------------------------

def test_a_repeated_response_becomes_one_row_and_keeps_the_count(store):
    # 같은 응답이 A·B 두 유형 질의에 다시 온다(점점이 본 현상).
    client = DateFake({"A": [ALIGNED], "B": [ALIGNED]})
    run(store, client)
    rows = store.read("dart_filing", "KOSPI", "2026-12-07")
    assert len(rows) == 1
    assert rows[0]["rcept_no"] == "20261207000103"
    assert rows[0]["response_count"] == "2"
    assert rows[0]["pblntf_ty_q"] == "A+B"


def test_merge_keeps_the_latest_response_values_and_the_response_count():
    first = FilingRow(
        corp_code=CORP, rcept_no="20261207000103", rcept_dt=date(2026, 12, 7),
        report_nm="사업보고서", pblntf_ty_q="A", collected_at="2026-12-09T09:00:00+09:00",
    )
    second = FilingRow(
        corp_code=CORP, rcept_no="20261207000103", rcept_dt=date(2026, 12, 7),
        report_nm="사업보고서", pblntf_ty_q="B", collected_at="2026-12-09T09:10:00+09:00",
        rm_ascollected="정",
    )
    merged = merge_duplicate_filings([first, second])
    assert len(merged) == 1
    assert merged[0].rm_ascollected == "정"                # 최신 응답 값
    assert merged[0].response_count == 2
    assert merged[0].pblntf_ty_q == "A+B"


def test_a_second_run_does_not_inflate_the_stored_response_count(store):
    run(store, DateFake(), checkpoint=None)
    first = store.read("dart_filing", "KOSPI", "2026-12-08")
    run(store, DateFake(), checkpoint=None)               # 같은 응답을 다시 받는다
    assert store.read("dart_filing", "KOSPI", "2026-12-08") == first


# -- 규칙 6: 게이트 지표 -----------------------------------------------------

def test_the_report_exposes_the_date_quality_indicators():
    report = G0Stage2Report.from_payload({
        "as_of": "2026-12-09",
        "filing_date_quality": {"total": 100, "mismatch": 3, "unresolved": 1, "max_diff_days": 2},
    })
    assert report.measured("rcept_date_mismatch_count") == 3
    assert report.measured("rcept_date_mismatch_ratio") == pytest.approx(0.03)
    assert report.measured("rcept_date_mismatch_max_days") == 2
    assert report.measured("unresolved_date_count") == 1
    verdict = report.g0_verdict()
    assert verdict["g0_passed"] is False
    assert "UNRESOLVED_DATE 1건" in verdict["data_quality"]
    text = "\n".join(report.render_markdown())
    assert "접수일 불일치" in text and "3.0%" in text


def test_the_report_does_not_pass_a_batch_with_unresolved_dates():
    report = G0Stage2Report.from_payload({
        "filing_date_quality": {"total": 10, "mismatch": 0, "unresolved": 2, "max_diff_days": 0},
    })
    assert report.g0_verdict()["data_quality_blocked"] is True


def test_the_report_can_count_the_quality_straight_from_the_store(store):
    run(store, DateFake())
    report = G0Stage2Report.from_payload({"as_of": "2026-12-09"})
    out = g0_main(["--filing-store", str(store.root), "--out", str(store.root / "g0.md")])
    assert out == 0
    text = (store.root / "g0.md").read_text(encoding="utf-8")
    assert "33.3%" in text or "66.7%" in text            # 3건 중 2건 불일치
    assert report.measured("rcept_date_mismatch_count") is None   # 저장소를 주지 않으면 미측정


# -- 저장 계약 ---------------------------------------------------------------

def test_the_new_columns_are_part_of_the_filing_schema():
    for column in ("rcept_no_dt", "asof_dt", "date_status", "date_diff_days", "response_count"):
        assert column in DART_FILING_COLUMNS


def test_a_row_that_disagrees_with_its_own_status_is_refused():
    row = FilingRow(corp_code=CORP, rcept_no="20261207000101", rcept_dt=date(2026, 12, 8),
                    report_nm="사업보고서", asof_dt=date(2026, 12, 8),
                    date_status=DATE_MISMATCH, date_diff_days=1)
    assert row.row()["asof_dt"] == "2026-12-08"
    broken = FilingRow(**{**row.__dict__, "date_status": DATE_OK})
    with pytest.raises(ValueError):
        broken.row()


def test_the_quality_summary_reads_stored_rows(store):
    run(store, DateFake())
    rows = [row for day in store.list_partitions("dart_filing", "KOSPI")
            for row in store.read("dart_filing", "KOSPI", day)]
    quality = date_quality(rows)
    assert quality == DateQuality(total=3, mismatch=2, unresolved=0, max_diff_days=1)
    assert quality.ratio == pytest.approx(2 / 3)
