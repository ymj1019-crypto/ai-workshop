"""TTM 불일치 감사 — 합성 파티션으로 측정·분류·판정·산출물 검증.

실데이터는 이 저장소에 없다(``data/_store`` 는 gitignore). 그래서 모든 테스트는
``SnapshotStore`` 에 합성 행을 써서 만든 **진짜 파티션**을 읽는다. 네트워크는 쓰지 않는다.

금액은 원 단위이고 기본값을 수천억 규모로 둔다. 클래스별 서명은 무극이 설계
§3.1·§3.4와 조이 §3.1의 실측값(예: 연간-as-단일분기 73.3%)을 따른다.
"""

from __future__ import annotations

import json
import re
import socket
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from data.dart_fin import FinRow, fiscal_end_for
from data.store import SnapshotStore
from data.ttm_diagnose import (
    A_CLASSES,
    ANNUAL_VALUE,
    B_CLASSES,
    CLASS_CODES,
    CLASS_LABELS,
    CSV_HEADER,
    FS_MIX_INCOMPLETE,
    NO_ANNUAL_ROW,
    NO_EXPLICIT_SINGLE,
    NO_FS_BASIS,
    NO_REV_ACCOUNT,
    NULL,
    P1,
    P2,
    P3,
    P3A,
    P3B,
    P4,
    P5,
    QUARANTINE,
    R1,
    R2,
    RULES_VERSION,
    S0,
    U,
    ZERO_ANNUAL,
    Audit,
    VerdictInputs,
    af_g0_ttm_verdict,
    audit_samples,
    build_samples,
    class_transition,
    fin_row_from_stored,
    load_harness,
    load_v1_classes,
    main,
    render_csv,
    render_json,
    render_markdown,
    scan_store,
)

KST = timezone(timedelta(hours=9))
MODULE_SOURCE = Path(__file__).resolve().parents[1] / "ttm_diagnose.py"

# 합성 누적 매출(원) — 1Q 1조 · 반기 2.2조 · 3Q 누적 3.3조 · 연간 4.5조.
Q1 = 1_000_000_000_000.0
HALF = 2_200_000_000_000.0
Q3 = 3_300_000_000_000.0
ANNUAL = 4_500_000_000_000.0

_SEQ = {"11013": 1, "11012": 2, "11014": 3, "11011": 4}
_DAY = {"11013": (0, 5, 16), "11012": (0, 8, 14), "11014": (0, 11, 14), "11011": (1, 3, 20)}


def _default_day(code: str, year: int) -> date:
    offset, month, day = _DAY[code]
    return date(year + offset, month, day)


def make_row(
    reprt: str,
    cumulative: float,
    *,
    three_month: float | None = None,
    day: date | None = None,
    year: int = 2024,
    corp: str = "00000001",
    ticker: str = "000001",
    fs: str = "CFS",
    nm: str = "매출액",
    account_id: str = "",
    mult: float = 1.0,
    fiscal_end: date | None = None,
    seq: int = 0,
    rcept_dt: date | None = None,
    frmtrm: float | None = None,
) -> FinRow:
    """``cumulative`` 는 누적 매출. ``three_month`` 를 주면 직접 분기(SinglAcntAll 모양)."""

    rcept_day = day or _default_day(reprt, year)
    rcept_no = f"{rcept_day:%Y%m%d}{_SEQ[reprt]:02d}{seq:04d}"
    return FinRow(
        ticker=ticker,
        corp_code=corp,
        fiscal_end=fiscal_end or fiscal_end_for(year, 12, reprt),
        bsns_year=year,
        reprt_code=reprt,
        fs_div=fs,
        rcept_no=rcept_no,
        rcept_dt=rcept_dt or rcept_day,
        thstrm_amount=cumulative if three_month is None else three_month,
        thstrm_add_amount=None if three_month is None else cumulative,
        frmtrm_amount=frmtrm,
        account_id=account_id,
        account_nm=nm,
        unit_mult=mult,
    )


def year_rows(
    *,
    year: int = 2024,
    corp: str = "00000001",
    ticker: str = "000001",
    q1: float = Q1,
    h1: float = HALF,
    q3: float = Q3,
    annual: float = ANNUAL,
    singles: dict[str, float] | None = None,
    explicit: bool = True,
    **kwargs,
) -> list[FinRow]:
    """1Q·반기·3Q·연간 네 행. 기본은 누적과 일치하는 직접 분기를 함께 준다."""

    if singles is None:
        singles = (
            {"11013": q1, "11012": h1 - q1, "11014": q3 - h1, "11011": annual - q3}
            if explicit
            else {}
        )
    cumulative = {"11013": q1, "11012": h1, "11014": q3, "11011": annual}
    return [
        make_row(code, cumulative[code], three_month=singles.get(code), year=year,
                 corp=corp, ticker=ticker, seq=_SEQ[code], **kwargs)
        for code in ("11013", "11012", "11014", "11011")
    ]


def restated_singles() -> dict[str, float]:
    """3Q 직접 3개월(1.15조)이 누적 차이(1.1조)와 다르다 — 고친 코드에서도 남는 불일치."""

    return {"11013": Q1, "11012": 1_200_000_000_000.0,
            "11014": 1_150_000_000_000.0, "11011": 1_200_000_000_000.0}


def write_rows(store: SnapshotStore, rows: list[FinRow], *, market: str = "KOSPI") -> None:
    by_partition: dict[tuple[str, str], list[dict[str, str]]] = {}
    for row in rows:
        by_partition.setdefault((row.dataset, row.fiscal_end.isoformat()), []).append(row.row())
    for (dataset, key), payload in by_partition.items():
        merged: dict[tuple[tuple[str, str], ...], dict[str, str]] = {}
        if store.is_collected(dataset, market, key):
            for existing in store.read(dataset, market, key):
                merged[tuple(sorted(existing.items()))] = existing
        for item in payload:
            merged[tuple(sorted(item.items()))] = item
        store.write(dataset, market, key, list(merged.values()), source="test", overwrite=True)


@pytest.fixture
def store(tmp_path) -> SnapshotStore:
    return SnapshotStore(tmp_path, format="parquet")


def run(
    store: SnapshotStore,
    *,
    harness: dict[tuple[str, int], float] | None = None,
    tolerance: float = 0.005,
    years=None,
    with_prior_year: bool = False,
    v1_classes=None,
) -> Audit:
    groups, markets, scan, best = scan_store(
        store, markets=("KOSPI", "KOSDAQ"), years=years, with_prior_year=with_prior_year
    )
    samples = build_samples(groups, markets, best, years=years)
    rows = audit_samples(samples, groups=groups, tolerance=tolerance, harness=harness)
    return Audit(
        as_of="2026-12-09",
        tolerance=tolerance,
        store_root=str(store.root),
        markets=scan.markets,
        years=tuple(sorted({s.bsns_year for s in samples})) if years is None else tuple(years),
        scan=scan,
        samples=tuple(samples),
        rows=rows,
        group_rows=groups,
        harness_rows=len(harness or {}),
        harness_path="harness.csv" if harness else "",
        v1_classes=v1_classes or {},
    )


def only_sample(audit: Audit):
    comparable = audit.comparable
    assert len(comparable) == 1, [s.status for s in audit.samples]
    return comparable[0]


def only_row(audit: Audit):
    assert len(audit.rows) == 1, [(r.sample.corp_code, r.finding.code) for r in audit.rows]
    return audit.rows[0]


# ---------------------------------------------------------------------------
# 저장 행 해석 — 새 날짜 열과 기존 파티션 호환
# ---------------------------------------------------------------------------

def test_fin_row_from_stored_roundtrips_the_date_columns():
    row = make_row("11012", HALF, three_month=1_200_000_000_000.0,
                   rcept_dt=date(2024, 8, 20))
    restored = fin_row_from_stored(row.row())
    assert restored is not None
    assert restored.rcept_no_dt == date(2024, 8, 14)
    assert restored.rcept_dt == date(2024, 8, 20)
    assert restored.asof_dt == date(2024, 8, 20)      # 늦은 날
    assert restored.date_status == "DATE_MISMATCH"
    assert restored.row()["date_diff_days"] == "6"


def test_a_legacy_partition_without_date_columns_still_gets_the_later_asof():
    legacy = make_row("11011", ANNUAL, rcept_dt=date(2025, 3, 26)).row()
    for column in ("rcept_no_dt", "asof_dt", "date_status", "date_diff_days"):
        legacy.pop(column)
    restored = fin_row_from_stored(legacy)
    assert restored is not None
    assert restored.rcept_no_dt == date(2025, 3, 20)
    assert restored.asof_dt == date(2025, 3, 26)      # 접수번호 날짜를 쓰지 않는다
    assert restored.available_at == datetime(2025, 3, 27, tzinfo=KST)


def test_fin_row_from_stored_keeps_a_missing_amount_as_missing():
    raw = make_row("11013", Q1).row()
    raw["thstrm_amount"] = ""
    restored = fin_row_from_stored(raw)
    assert restored is not None and restored.thstrm_amount is None


@pytest.mark.parametrize(
    "field,value",
    [("reprt_code", "11099"), ("fs_div", "XYZ"), ("fiscal_end", "2024-13-01"),
     ("rcept_dt", "not-a-date"), ("bsns_year", "x"), ("corp_code", "123")],
)
def test_fin_row_from_stored_rejects_an_unreadable_row(field, value):
    raw = make_row("11013", Q1).row()
    raw[field] = value
    assert fin_row_from_stored(raw) is None


# ---------------------------------------------------------------------------
# 스캔 — 0단계 교차표 포함
# ---------------------------------------------------------------------------

def test_scan_reads_revenue_rows_and_counts_them(store):
    rows = year_rows()
    rows.append(make_row("11013", 55.0, nm="영업이익", seq=9))
    write_rows(store, rows)
    groups, markets, scan, best = scan_store(store, markets=("KOSPI", "KOSDAQ"))
    assert scan.partitions == 4
    assert scan.rows == 5 and scan.revenue_rows == 4
    assert scan.unusable_rows == 0
    assert markets["00000001"] == "KOSPI"
    assert len(groups["00000001"][2024]) == 5     # 매출 4 + 영업이익 1 (검산 보조)


def test_scan_builds_the_add_existence_cross_table(store):
    rows = year_rows()                                  # 네 보고서 모두 add 있음
    rows.append(make_row("11013", 44.0, corp="00000002", ticker="000002", seq=7))  # add 없음
    write_rows(store, rows)
    _, _, scan, _ = scan_store(store, markets=("KOSPI", "KOSDAQ"))
    table = {(code, market): (total, revenue, add) for (code, market), (total, revenue, add)
             in scan.add_existence}
    assert table[("11013", "KOSPI")] == (2, 2, 1)
    assert table[("11011", "KOSPI")] == (1, 1, 1)
    payload = scan.as_dict()["add_existence"]
    assert any(item["reprt_code"] == "11013" and item["with_add"] == 1 for item in payload)


def test_scan_ignores_other_datasets(store):
    write_rows(store, year_rows())
    store.write("krx_daily_quotes", "KOSPI", "2024-05-16",
                [{"BAS_DD": "20240516", "ISU_CD": "000001", "ISU_NM": "테스트"}], source="test")
    _, _, scan, _ = scan_store(store, markets=("KOSPI", "KOSDAQ"))
    assert scan.partitions == 4
    assert "krx_daily_quotes" not in dict(scan.partitions_by_dataset)


def test_scan_filters_market_and_year(store):
    write_rows(store, year_rows(), market="KOSPI")
    write_rows(store, year_rows(year=2023, corp="00000002", ticker="000002"), market="KOSDAQ")
    groups, markets, scan, best = scan_store(store, markets=("KOSPI",), years=(2024,))
    assert set(groups) == {"00000001"} and scan.markets == ("KOSPI",)


def test_scan_counts_a_fact_once_when_two_markets_hold_it(store):
    write_rows(store, year_rows(), market="KOSPI")
    write_rows(store, year_rows(), market="KOSDAQ")
    groups, markets, scan, best = scan_store(store, markets=("KOSPI", "KOSDAQ"))
    assert scan.revenue_rows == 8
    assert len(groups["00000001"][2024]) == 4
    assert markets["00000001"] == "KOSPI"      # 결정적(사전순 첫 시장)


def test_scan_reports_a_damaged_partition_and_keeps_going(store, tmp_path):
    write_rows(store, year_rows(year=2023, corp="00000002", ticker="000002"))
    write_rows(store, year_rows())
    (tmp_path / "dart_fin_q1" / "market=KOSPI" / "key=2024-03-31" / "data.parquet").write_bytes(b"x")
    groups, _, scan, _ = scan_store(store, markets=("KOSPI", "KOSDAQ"))
    assert len(scan.damaged) == 1 and "2024-03-31" in scan.damaged[0]
    assert scan.partitions == 7


def test_scan_with_no_fin_partition_is_empty(store):
    groups, _, scan, _ = scan_store(store, markets=("KOSPI", "KOSDAQ"))
    assert groups == {} and scan.partitions == 0


# ---------------------------------------------------------------------------
# 측정 — legacy vs fixed
# ---------------------------------------------------------------------------

def test_a_consistent_year_has_zero_on_both_measurements(store):
    write_rows(store, year_rows())
    audit = run(store)
    sample = only_sample(audit)
    assert sample.fixed_ratio == 0.0 and sample.legacy_ratio == 0.0
    assert audit.rows == ()


def test_the_annual_row_is_not_a_quarter_in_the_fixed_measurement(store):
    # 연간 행이 당기=누적(4.5조)을 함께 준다 — 옛 코드는 이것을 4분기로 셌다.
    rows = [
        make_row("11013", Q1, three_month=Q1),
        make_row("11012", HALF, three_month=1_200_000_000_000.0),
        make_row("11014", Q3, three_month=1_100_000_000_000.0),
        make_row("11011", ANNUAL, three_month=ANNUAL),
    ]
    write_rows(store, rows)
    audit = run(store)
    sample = only_sample(audit)
    assert sample.fixed_ratio == 0.0
    assert sample.legacy_ratio == pytest.approx(3_300_000_000_000.0 / ANNUAL)  # 73.3%
    assert only_row(audit).finding.code == P1


def test_a_restated_quarter_stays_flagged_after_the_fix(store):
    write_rows(store, year_rows(singles=restated_singles()))
    audit = run(store)
    sample = only_sample(audit)
    assert sample.fixed_ratio == pytest.approx(5e10 / ANNUAL)
    assert only_row(audit).finding.detected_by in ("both", "fixed")


# ---------------------------------------------------------------------------
# 비교 조건
# ---------------------------------------------------------------------------

def test_a_derived_only_chain_is_excluded(store):
    write_rows(store, year_rows(explicit=False))
    audit = run(store)
    assert audit.comparable == ()
    assert audit.incomparable() == {NO_EXPLICIT_SINGLE: 1}


def test_a_missing_annual_is_excluded(store):
    write_rows(store, year_rows()[:3])
    audit = run(store)
    assert audit.incomparable() == {NO_ANNUAL_ROW: 1}


def test_a_zero_annual_is_excluded(store):
    write_rows(store, year_rows(annual=0.0))
    assert run(store).incomparable() == {ZERO_ANNUAL: 1}


def test_rows_without_a_basis_are_excluded(store):
    rows = [replace(make_row("11013", Q1), fs_div="XYZ")]
    write_rows(store, [replace(r, fs_div="CFS") for r in rows])
    groups, markets, _, best = scan_store(store, markets=("KOSPI", "KOSDAQ"))
    groups["00000001"][2024][0] = replace(groups["00000001"][2024][0], fs_div="XYZ")
    samples = build_samples(groups, markets, best)
    assert samples[0].status == NO_FS_BASIS


def test_a_basis_mix_is_reported_separately(store):
    write_rows(store, [
        make_row("11013", Q1, fs="CFS"),
        make_row("11013", Q1, fs="OFS"),
        make_row("11012", HALF, fs="OFS"),
        make_row("11014", Q3, fs="OFS"),
        make_row("11011", ANNUAL, fs="OFS"),
    ])
    audit = run(store)
    assert audit.incomparable() == {FS_MIX_INCOMPLETE: 1}
    assert audit.metrics()["r3_count"] == 1


def test_a_year_without_revenue_rows_is_excluded(store):
    rows = [make_row(code, 10.0, nm="당기순이익", seq=_SEQ[code])
            for code in ("11013", "11012", "11014", "11011")]
    write_rows(store, rows)
    assert run(store).incomparable() == {NO_REV_ACCOUNT: 1}


# ---------------------------------------------------------------------------
# 분류 — A 클래스 (배타, 순서 고정)
# ---------------------------------------------------------------------------

def test_a_purely_numeric_gap_is_unclassified(store):
    write_rows(store, year_rows(singles=restated_singles()))
    row = only_row(run(store))
    assert row.finding.code == U
    assert row.finding.value_policy == QUARANTINE


def test_a_rounding_gap_within_the_display_unit_is_r2(store):
    write_rows(store, [
        make_row("11013", 25.0, three_month=25.0),
        make_row("11012", 50.0, three_month=25.0),
        make_row("11014", 75.0, three_month=26.0),     # 누적 차이 25인데 26
        make_row("11011", 99.0),
    ])
    row = only_row(run(store))
    assert row.finding.code == R2
    assert row.finding.value_policy == "KEEP"


def test_a_mixed_unit_is_p3b_metadata_only(store):
    # 실측 B — unit_mult만 2종이고 값 분포는 정상 → P3b, KEEP_FLAGGED(결함 아님).
    rows = year_rows(singles=restated_singles())
    rows[0] = make_row("11013", Q1, three_month=Q1, mult=1_000_000.0)
    write_rows(store, rows)
    row = only_row(run(store))
    assert row.finding.code == P3B
    assert row.finding.sub_reason == "unit_meta_mixed"
    assert row.finding.value_policy == "KEEP_FLAGGED"
    assert "unit_mult" in row.finding.evidence
    assert "값 분포 정상" in row.finding.evidence


def test_a_scale_outlier_is_p3a_value_scale(store):
    # 실측 H — 값이 10³배 이상 어긋남 → P3a, NULL(결함).
    rows = year_rows(singles=restated_singles())
    rows[2] = make_row("11014", Q3, three_month=1.0e15)
    write_rows(store, rows)
    row = only_row(run(store))
    assert row.finding.code == P3A
    assert row.finding.sub_reason == "unit_scale"
    assert row.finding.value_policy == NULL


def test_p3b_is_not_a_defect_in_the_verdict():
    # 결함 클래스는 P1·P3a·P4뿐이다 — P3b는 건수로만 병기된다.
    assert af_g0_ttm_verdict(_inputs(p3=0, p3b=3)) == ("PASS", "모든 클래스·비율·분모·라벨 충족")
    assert af_g0_ttm_verdict(_inputs(p3=1, p3b=0)) == ("FAIL", "코드 결함 클래스(P1·P3a·P4)가 남아 있다")


def test_a_restatement_with_prior_year_evidence_is_r1(store):
    # FY2023 반기 누적 2.2조 → FY2024 반기의 전기 비교치가 2.0조로 다르다(소급 재작성).
    write_rows(store, year_rows(year=2023, annual=4.0e12))
    rows = year_rows(singles=restated_singles())
    rows[1] = make_row("11012", HALF, three_month=1_200_000_000_000.0,
                       frmtrm=2_000_000_000_000.0)
    write_rows(store, rows)
    audit = run(store)
    row = next(r for r in audit.rows if r.sample.corp_code == "00000001")
    assert row.finding.code == R1
    assert "전기 비교치" in row.finding.evidence
    assert row.finding.value_policy == "REBUILD_VINTAGE"


def test_two_versions_of_one_report_are_r1(store):
    rows = year_rows(singles=restated_singles())
    rows.append(make_row("11012", HALF + 5.0e9, three_month=1_260_000_000_000.0,
                         day=date(2024, 8, 22), seq=9))
    write_rows(store, rows)
    row = only_row(run(store))
    assert row.finding.code == R1 and "접수번호" in row.finding.evidence


def test_p1_wins_over_p3_when_both_apply(store):
    rows = [
        make_row("11013", Q1, three_month=Q1, mult=1_000_000.0),
        make_row("11012", HALF, three_month=1_200_000_000_000.0),
        make_row("11014", Q3, three_month=1_100_000_000_000.0),
        make_row("11011", ANNUAL, three_month=ANNUAL),
    ]
    write_rows(store, rows)
    assert only_row(run(store)).finding.code == P1


def test_a_harness_only_case_is_s0(store):
    write_rows(store, year_rows())
    audit = run(store, harness={("000001", 2024): 0.02})
    row = only_row(audit)
    assert row.finding.code == S0 and row.finding.detected_by == ""


def test_the_p1_value_policy_uses_the_annual_amount(store):
    rows = [
        make_row("11013", Q1, three_month=Q1),
        make_row("11012", HALF, three_month=1_200_000_000_000.0),
        make_row("11014", Q3, three_month=1_100_000_000_000.0),
        make_row("11011", ANNUAL, three_month=ANNUAL),
    ]
    write_rows(store, rows)
    assert only_row(run(store)).finding.value_policy == ANNUAL_VALUE


def test_every_class_has_a_label_and_appears_in_the_taxonomy():
    assert set(CLASS_CODES) == set(CLASS_LABELS)
    assert set(A_CLASSES) | set(B_CLASSES) | {P1, R1, R2, U, S0, P3A, P3B} <= set(CLASS_CODES)
    assert P3A in A_CLASSES and P3B in A_CLASSES
    assert P3A not in B_CLASSES and P3B not in B_CLASSES


# ---------------------------------------------------------------------------
# B 클래스 — 불일치로는 안 잡히는 결함
# ---------------------------------------------------------------------------

def test_a_quarterly_account_name_shift_is_p2(store):
    rows = year_rows()
    rows[1] = make_row("11012", HALF, three_month=1_200_000_000_000.0, nm="영업수익")
    write_rows(store, rows)
    audit = run(store)
    metrics = audit.metrics()
    assert metrics["p2_count"] == 1
    assert metrics["rev_account_homogeneity"] < 1.0
    assert audit.rows == ()          # 검산은 0 — 그래서 B지표로만 잡힌다


def test_a_non_revenue_first_row_lowers_the_valid_ratio(store):
    rows = year_rows()
    rows.extend(make_row(r.reprt_code, 9_000.0, nm="당기순이익", seq=9) for r in list(rows))
    write_rows(store, rows)
    audit = run(store)
    assert audit.metrics()["rev_account_valid"] < 1.0


def test_a_june_year_end_is_a_period_mapping_finding(store):
    rows = [
        make_row("11013", Q1, three_month=Q1, fiscal_end=fiscal_end_for(2024, 6, "11013")),
        make_row("11012", HALF, three_month=HALF - Q1, fiscal_end=fiscal_end_for(2024, 6, "11012")),
        make_row("11014", Q3, three_month=Q3 - HALF, fiscal_end=fiscal_end_for(2024, 6, "11014")),
        make_row("11011", ANNUAL, three_month=ANNUAL - Q3, fiscal_end=fiscal_end_for(2024, 6, "11011")),
    ]
    write_rows(store, rows)
    audit = run(store)
    sample = only_sample(audit)
    assert sample.expected_fiscal_ends is True     # 6월 결산도 기대일에 맞으면 정상
    assert audit.metrics()["p5_count"] == 0


def test_a_broken_quarter_sequence_is_p5(store):
    rows = year_rows()
    rows[1] = make_row("11012", HALF, three_month=1_200_000_000_000.0,
                       fiscal_end=date(2024, 7, 31))
    write_rows(store, rows)
    audit = run(store)
    assert audit.metrics()["p5_count"] == 1


# ---------------------------------------------------------------------------
# 판정식
# ---------------------------------------------------------------------------

def _inputs(**overrides) -> VerdictInputs:
    base = dict(
        s0=0, p1=0, p3=0, p4=0, rev_account_valid=1.0, ttm_scope_all=True,
        unclassified=0, ratio=0.001, ratio_year_max=0.001, p5_ratio=0.0,
        denominator_share=0.90, r1_ratio=0.0, r1_single_vintage=0,
        rev_account_homogeneity=1.0, r3_ratio=1.0,
    )
    base.update(overrides)
    return VerdictInputs(**base)


def test_the_verdict_passes_only_when_everything_is_measured_and_clean():
    assert af_g0_ttm_verdict(_inputs()) == ("PASS", "모든 클래스·비율·분모·라벨 충족")


@pytest.mark.parametrize(
    "overrides,reason",
    [
        ({"s0": 1}, "측정 절차 불일치(S0) — 비율의 정의가 서지 않는다"),
        ({"p1": 1}, "코드 결함 클래스(P1·P3a·P4)가 남아 있다"),
        ({"p3": 2}, "코드 결함 클래스(P1·P3a·P4)가 남아 있다"),
        ({"rev_account_valid": 0.99}, "매출 계정이 아닌 값이 분모로 선택된다(P2)"),
        ({"unclassified": 6}, "미분류(U) 5건 초과 — 분류 축 추가 필요"),
        ({"ratio": 0.02}, "불일치 비율 1% 초과"),
        ({"p5_ratio": 0.01}, "기간 매핑 결함(P5) 0.1% 초과"),
        ({"denominator_share": 0.79}, "분모 무결성 80% 미달"),
        ({"ttm_scope_all": False}, "TTM_SCOPE 라벨 누락"),
    ],
)
def test_the_verdict_fails_on_a_defect_class(overrides, reason):
    assert af_g0_ttm_verdict(_inputs(**overrides)) == ("FAIL", reason)


@pytest.mark.parametrize(
    "overrides,reason_start",
    [
        ({"s0": None}, "미측정"),
        ({"ttm_scope_all": None}, "미측정"),
        ({"p4": None}, "미측정"),
        ({"r1_single_vintage": None}, "미측정"),
        ({"unclassified": 2}, "미분류 1~5건"),
        ({"ratio": 0.007}, "불일치 비율 0.5~1%"),
        ({"r1_ratio": 0.006}, "판본 혼재 비율 0.5% 초과"),
        ({"denominator_share": 0.83}, "분모 무결성 80~85%"),
    ],
)
def test_the_verdict_holds_when_it_cannot_conclude(overrides, reason_start):
    verdict, reason = af_g0_ttm_verdict(_inputs(**overrides))
    assert verdict == "HOLD" and reason.startswith(reason_start)


def test_the_verdict_never_passes_with_an_unmeasured_item():
    verdict, reason = af_g0_ttm_verdict(_inputs(s0=None, ratio=0.0))
    assert verdict == "HOLD" and "S0" in reason


# ---------------------------------------------------------------------------
# 감사 묶음 — 집계·리포트
# ---------------------------------------------------------------------------

def two_year_audit(store) -> Audit:
    write_rows(store, year_rows())
    write_rows(store, year_rows(year=2023, corp="00000002", ticker="000002"))
    write_rows(store, year_rows(year=2024, corp="00000003", ticker="000003",
                                singles=restated_singles()))
    return run(store)


def test_the_audit_counts_legacy_and_fixed_separately(store):
    audit = two_year_audit(store)
    assert len(audit.comparable) == 3
    assert len(audit.legacy_mismatches) == 1
    assert len(audit.fixed_mismatches) == 1
    years = {row["bsns_year"]: row for row in audit.by_year()}
    assert years[2024]["comparable"] == 2 and years[2024]["fixed_mismatch"] == 1
    assert years[2023]["fixed_mismatch"] == 0


def test_the_class_table_has_every_a_class(store):
    audit = two_year_audit(store)
    counts = audit.class_counts(audit.fixed_mismatches)
    assert set(counts) == set(A_CLASSES)
    assert counts[U] == 1 and counts[R1] == 0


def test_the_size_bands_cover_the_mismatch(store):
    audit = two_year_audit(store)
    bands = audit.size_bands(audit.fixed_mismatches)
    assert sum(bands.values()) == 1
    assert bands["0.5~2%"] == 1        # 1.11%


def test_metrics_include_the_b_class_and_denominator(store):
    audit = two_year_audit(store)
    metrics = audit.metrics()
    assert metrics["rev_account_valid"] == 1.0
    assert metrics["rev_account_homogeneity"] == 1.0
    assert metrics["denominator_share"] == 1.0
    assert metrics["op_ttm"]["checked"] == 0      # 영업이익 행이 없다
    assert metrics["p4"] is None                  # 원문 미보존 → 측정 불가
    assert "ttm_scope" in metrics["ttm_scope_note"]


def test_the_operating_income_check_runs_on_the_same_samples(store):
    rows = year_rows(singles=restated_singles())
    rows += [
        make_row("11013", 10.0, three_month=10.0, nm="영업이익", seq=8),
        make_row("11012", 25.0, three_month=15.0, nm="영업이익", seq=8),
        make_row("11014", 31.0, three_month=6.0, nm="영업이익", seq=8),
        make_row("11011", 40.0, nm="영업이익", seq=8),
    ]
    write_rows(store, rows)
    audit = run(store)
    op = audit.metrics()["op_ttm"]
    assert op["checked"] == 1 and op["mismatch"] == 0


def test_markdown_reports_the_verdict_and_both_measurements(store):
    text = render_markdown(two_year_audit(store))
    assert "## 1. 판정" in text
    assert "**FAIL**" in text                    # 비교 가능 3건 중 1건 = 33%
    assert "불일치 비율 1% 초과" in text
    assert "legacy(고치기 전)" in text
    assert "## 8. 0단계" in text and "## 13. 방법과 한계" in text
    assert "비교 가능(법인·사업연도) | 3 | 3" in text
    assert "`U`" in text


def test_json_payload_is_deterministic_and_carries_the_verdict(store):
    audit = two_year_audit(store)
    first = render_json(audit)
    assert first == render_json(audit)
    payload = json.loads(first)
    assert payload["schema_version"] == "ttm-audit-v1"
    assert payload["rules_version"] == RULES_VERSION
    assert payload["verdict"]["value"] == "FAIL"
    assert payload["totals"] == {"samples": 3, "comparable": 3, "legacy_mismatch": 1,
                                 "legacy_ratio": pytest.approx(1 / 3),
                                 "fixed_mismatch": 1, "fixed_ratio": pytest.approx(1 / 3)}
    assert payload["rows"][0]["class_code"] == U
    assert payload["metrics"]["p4"] is None


def test_csv_has_the_fixed_columns_and_one_row_per_case(store):
    audit = two_year_audit(store)
    import csv as _csv
    import io as _io

    text = render_csv(audit)
    lines = text.strip().split("\n")
    assert lines[0].split(",") == list(CSV_HEADER)
    assert len(lines) == 1 + len(audit.rows)
    header, *records = list(_csv.reader(_io.StringIO(text)))
    row = dict(zip(header, records[0]))
    assert row["corp_code"] == "00000003"
    assert row["class_code"] == U
    assert row["rules_version"] == RULES_VERSION
    assert row["as_of"] == "2026-12-09"
    assert row["reprt_code_1"] == "11013" and row["reprt_code_4"] == "11011"
    assert row["legacy_mismatch_ratio"]          # 추가 열
    assert text == render_csv(audit)             # 같은 입력이면 같은 바이트


def test_an_empty_audit_still_renders_a_complete_report(store):
    write_rows(store, year_rows())
    audit = run(store)
    text = render_markdown(audit)
    assert "TTM 불일치 | 0 | 0" in text
    assert render_csv(audit).strip().split("\n") == [",".join(CSV_HEADER)]
    assert audit.verdict()[0] == "HOLD"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def test_cli_writes_three_files(store, tmp_path, capsys):
    write_rows(store, year_rows(singles=restated_singles()))
    out = tmp_path / "out"
    assert main(["--root", str(store.root), "--out-dir", str(out),
                 "--as-of", "2026-12-09"]) == 0
    md = out / "ttm-audit-2026-12-09.md"
    js = out / "ttm-audit-2026-12-09.json"
    cs = out / "ttm-audit-2026-12-09.csv"
    assert md.exists() and js.exists() and cs.exists()
    assert json.loads(js.read_text(encoding="utf-8"))["totals"]["fixed_mismatch"] == 1
    assert "판정 FAIL" in capsys.readouterr().err


def test_cli_prints_markdown_by_default(store, capsys):
    write_rows(store, year_rows())
    assert main(["--root", str(store.root), "--as-of", "2026-12-09"]) == 0
    captured = capsys.readouterr()
    assert "# TTM 불일치 감사 — 2026-12-09" in captured.out
    assert captured.err == ""


def test_cli_reads_the_harness_csv_and_counts_s0(store, tmp_path):
    write_rows(store, year_rows())
    harness = tmp_path / "harness.csv"
    harness.write_text("ticker,bsns_year,ratio\n000001,2024,0.02\n", encoding="utf-8")
    out = tmp_path / "out"
    assert main(["--root", str(store.root), "--harness-csv", str(harness),
                 "--out-dir", str(out), "--as-of", "2026-12-09"]) == 0
    payload = json.loads((out / "ttm-audit-2026-12-09.json").read_text(encoding="utf-8"))
    assert payload["harness"]["rows"] == 1
    assert payload["rows"][0]["class_code"] == "S0"
    assert payload["verdict"]["value"] == "FAIL"      # S0 1건은 FAIL 사유


def test_load_harness_tolerates_headers_and_extra_columns(tmp_path):
    path = tmp_path / "h.csv"
    path.write_text("corp_code,bsns_year,ratio,note\n00000001,2024,0.011,x\n\n", encoding="utf-8")
    assert load_harness(str(path)) == {("00000001", 2024): 0.011}


def test_cli_exits_two_without_fin_partitions(store, capsys):
    assert main(["--root", str(store.root)]) == 2
    assert "dart_fin" in capsys.readouterr().err


def test_cli_exits_two_for_a_missing_root(tmp_path):
    assert main(["--root", str(tmp_path / "nope")]) == 2


def test_cli_exits_two_for_bad_arguments(store):
    write_rows(store, year_rows())
    assert main(["--root", str(store.root), "--tolerance", "0"]) == 2
    assert main(["--root", str(store.root), "--years", "2024,x"]) == 2
    assert main(["--root", str(store.root), "--harness-csv", "/nope.csv"]) == 2


def test_the_audit_runs_with_sockets_disabled(store, monkeypatch):
    write_rows(store, year_rows(singles=restated_singles()))

    def no_socket(*args, **kwargs):
        raise AssertionError("감사는 네트워크를 쓰지 않는다")

    monkeypatch.setattr(socket, "socket", no_socket)
    monkeypatch.setattr(socket, "create_connection", no_socket)
    assert main(["--root", str(store.root), "--quiet", "--as-of", "2026-12-09"]) == 0


def test_the_module_imports_no_network_client():
    patterns = ("requests", "urllib", "httpx", "http.client", "aiohttp", "socket",
                "opendart_client", "krx_client", "_http")
    lines = [
        line.strip()
        for line in MODULE_SOURCE.read_text(encoding="utf-8").splitlines()
        if re.match(r"^(import|from)\s", line.strip())
    ]
    assert lines
    for line in lines:
        for pattern in patterns:
            assert pattern not in line, f"네트워크 의존 import: {line}"


def test_the_gate_rules_are_not_tuned_after_measurement():
    # 무극이 §3.1의 문턱·배수가 코드에 그대로 있어야 한다(사후 조정 금지).
    source = MODULE_SOURCE.read_text(encoding="utf-8")
    assert 'RULES_VERSION = "ttm-audit-v2"' in source
    assert "ROUNDING_UNITS = 4" in source
    assert "TTM_TOLERANCE" in source      # 0.5%는 dart_fin에서 온다


def test_a_legacy_only_p1_does_not_count_against_the_fixed_verdict(store):
    rows = [
        make_row("11013", Q1, three_month=Q1),
        make_row("11012", HALF, three_month=1_200_000_000_000.0),
        make_row("11014", Q3, three_month=1_100_000_000_000.0),
        make_row("11011", ANNUAL, three_month=ANNUAL),
    ]
    write_rows(store, rows)
    audit = run(store)
    assert audit.class_counts(audit.legacy_mismatches)[P1] == 1
    assert audit.verdict_inputs().p1 == 0          # 고친 코드에는 P1이 없다
    assert "코드 결함" not in audit.verdict()[1]
    assert audit.verdict()[0] == "HOLD"            # 미측정(S0·P4·R1·엔진 라벨)


def test_the_denominator_counts_years_that_have_an_annual_report(store):
    write_rows(store, year_rows())
    write_rows(store, [make_row("11011", ANNUAL, corp="00000002", ticker="000002")])
    audit = run(store)
    assert len(audit.comparable) == 1
    assert audit.metrics()["with_annual"] == 2
    assert audit.metrics()["denominator_share"] == 0.5
    assert audit.incomparable() == {"NO_FOUR_QUARTERS": 1}
    # 분모 무결성 50% → FAIL (80% 미달)
    assert audit.verdict()[0] == "FAIL"


# ---------------------------------------------------------------------------
# Patch A (ttm-audit-v2) — 무극이 원인 조사 §4.2 테스트 1~6
# ---------------------------------------------------------------------------

def test_patch_a1_quarterly_residuals_localise_the_gap(store):
    # 실측: 반기 3개월만 어긋난 합성 4행 → residual_2 ≠ 0, residual_3 = 0, residual_4 = 0
    singles = {
        "11013": Q1,
        "11012": 1_250_000_000_000.0,      # 반기 누적 차이 1.2조 대비 +5e10
        "11014": Q3 - HALF,
        "11011": ANNUAL - Q3,
    }
    write_rows(store, year_rows(singles=singles))
    audit = run(store)
    sample = only_sample(audit)
    assert sample.residuals["11013"] == pytest.approx(0.0)
    assert sample.residuals["11012"] == pytest.approx(5e10)
    assert sample.residuals["11014"] == pytest.approx(0.0)
    assert sample.residuals["11011"] == pytest.approx(0.0)
    row = only_row(audit)
    data = row.as_dict()
    assert data["residual_2"] == pytest.approx(5e10)
    assert data["residual_3"] == pytest.approx(0.0)
    assert data["residual_4"] == pytest.approx(0.0)
    assert data["residuals"]["11012"] == pytest.approx(5e10)

    import csv as _csv
    import io as _io

    text = render_csv(audit)
    header, record = list(_csv.reader(_io.StringIO(text)))[:2]
    cells = dict(zip(header, record))
    assert float(cells["residual_2"]) == pytest.approx(5e10)
    assert float(cells["residual_4"]) == pytest.approx(0.0)


def test_patch_a2_account_switch_is_not_a_restatement(store):
    # 실측 J 재현: 매출액 ↔ 영업수익 표기 변경. 전기 비교치가 달라도 R1 이 아니다.
    write_rows(store, year_rows(year=2023, annual=4.0e12))          # FY2023 반기 매출액 2.2조
    rows = year_rows(singles=restated_singles())
    rows[1] = make_row("11012", HALF, three_month=1_200_000_000_000.0,
                       nm="영업수익", frmtrm=1_100_000_000_000.0)
    write_rows(store, rows)
    audit = run(store)
    row = next(r for r in audit.rows if r.sample.bsns_year == 2024)
    assert row.finding.code == U                    # 거짓 R1 제거 → U
    assert "전기 비교치" not in row.finding.evidence
    assert any("계정 전환" in note for note in row.finding.account_switches)
    assert "계정 전환" in render_csv(audit)


def test_patch_a2_picks_the_same_account_and_ignores_the_other(store):
    # 같은 보고서에 매출액·영업수익이 함께 있고 재작성은 없다 — 최신 선택 규칙으로 매출액을
    # 골라 전기 비교치(2.2조)가 저장값(2.2조)과 일치한다. v1의 목록 첫 행 선택이면 거짓 R1.
    write_rows(store, year_rows(year=2023, annual=4.0e12))
    rows = year_rows(singles=restated_singles())
    rows[1] = make_row("11012", HALF, three_month=1_200_000_000_000.0,
                       nm="매출액", frmtrm=2_200_000_000_000.0)
    rows.append(make_row("11012", HALF, three_month=1_200_000_000_000.0,
                         nm="영업수익", frmtrm=1_100_000_000_000.0))
    write_rows(store, rows)
    audit = run(store)
    row = next(r for r in audit.rows if r.sample.bsns_year == 2024)
    assert row.finding.code == U
    assert row.finding.account_switches == ()
    assert "전기 비교치" not in row.finding.evidence


def test_patch_a4_with_prior_year_loads_the_previous_year(store):
    write_rows(store, year_rows(year=2023, annual=4.0e12))
    write_rows(store, year_rows(singles=restated_singles()))
    audit = run(store, years=(2024,), with_prior_year=True)
    assert 2023 in audit.group_rows["00000001"]     # 전년도가 groups 에 적재
    assert {s.bsns_year for s in audit.samples} == {2024}   # 표본은 감사 연도만
    assert len(audit.rows) == 1
    assert audit.rows[0].prior_year_absent is False
    assert audit.metrics()["prior_year_absent"] == 0
    assert audit.metrics()["prior_year_absent_samples"] == 0

    without = run(store, years=(2024,), with_prior_year=False)
    assert 2023 not in without.group_rows["00000001"]
    assert without.rows[0].prior_year_absent is True
    assert without.metrics()["prior_year_absent"] == 1
    assert without.metrics()["prior_year_absent_samples"] == 1


def test_patch_a6_same_input_twice_is_byte_identical(store, tmp_path):
    write_rows(store, year_rows(singles=restated_singles()))
    audit = run(store)
    assert render_csv(audit) == render_csv(run(store))
    out_a, out_b = tmp_path / "a", tmp_path / "b"
    assert main(["--root", str(store.root), "--out-dir", str(out_a), "--as-of", "2026-12-09"]) == 0
    assert main(["--root", str(store.root), "--out-dir", str(out_b), "--as-of", "2026-12-09"]) == 0
    for name in ("ttm-audit-2026-12-09.csv", "ttm-audit-2026-12-09.json", "ttm-audit-2026-12-09.md"):
        assert (out_a / name).read_bytes() == (out_b / name).read_bytes()


def test_the_v1_csv_is_read_and_the_transition_table_is_rendered(tmp_path, store):
    v1_path = tmp_path / "v1.csv"
    v1_path.write_text(
        "corp_code,bsns_year,class_code\n00000001,2023,P3\n00000001,2024,R1\n\n",
        encoding="utf-8",
    )
    assert load_v1_classes(str(v1_path)) == {("00000001", 2023): "P3", ("00000001", 2024): "R1"}

    write_rows(store, year_rows(singles=restated_singles()))
    audit = run(store, v1_classes=load_v1_classes(str(v1_path)))
    diff = audit.class_diff()
    assert diff is not None
    assert diff["matrix"]["R1"]["U"] == 1
    assert diff["resolved_by_class"] == {"P3": 1}
    assert diff["moved_count"] == 1 and diff["resolved_count"] == 1
    text = render_markdown(audit)
    assert "## 14. v1 대비 클래스 이동표" in text
    assert "`R1`" in text and "해소(RESOLVED)" in text
    payload = json.loads(render_json(audit))
    assert payload["class_diff"]["v1_rows"] == 2


def test_the_empty_markdown_template_has_a_class_diff_slot(store):
    write_rows(store, year_rows())
    text = render_markdown(run(store))
    assert "## 14. v1 대비 클래스 이동표" in text
    assert "--v1-csv" in text


def test_cli_years_loads_the_prior_year_by_default(store, tmp_path):
    write_rows(store, year_rows(year=2023, annual=4.0e12))
    write_rows(store, year_rows(singles=restated_singles()))
    out_on = tmp_path / "on"
    assert main(["--root", str(store.root), "--years", "2024", "--out-dir", str(out_on),
                 "--as-of", "2026-12-09"]) == 0
    payload = json.loads((out_on / "ttm-audit-2026-12-09.json").read_text(encoding="utf-8"))
    assert payload["years"] == [2024]
    assert payload["metrics"]["prior_year_absent"] == 0      # 기본 켬

    out_off = tmp_path / "off"
    assert main(["--root", str(store.root), "--years", "2024", "--no-with-prior-year",
                 "--out-dir", str(out_off), "--as-of", "2026-12-09"]) == 0
    payload_off = json.loads((out_off / "ttm-audit-2026-12-09.json").read_text(encoding="utf-8"))
    assert payload_off["metrics"]["prior_year_absent"] == 1
