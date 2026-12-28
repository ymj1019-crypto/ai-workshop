"""``TTM_MISMATCH`` 전수 감사 — 오프라인 원인 분류·판정·재산출 표.

근거 문서

* 무극이 설계 ``data/reports/mugeuk-af-g0-ttm-mismatch-design-20261209.md``(``18ee504``)
  — 0단계~전수 분류 절차, 클래스 ``S0/P1~P5/R1~R3/U``, 허용치·판정식, 원장 처리.
* 조이 레드팀 ``data/reports/joy-af-g0-pr12-redteam-20261209.md``(``7e8c197``)
  — F1 재무 as-of, F4 롤링 TTM, F5 계정 필터·순서 의존, F6 연간-as-단일분기,
  선결 조건 C1~C6.

이 도구가 하는 일

1. 저장된 ``dart_fin_q1``/``h1``/``q3``/``annual`` 파티션만 읽는다(**HTTP 0회**,
   쓰기 없음). 판정식은 ``dart_fin``을 그대로 쓴다.
2. **0단계** — ``reprt_code × 시장``별 ``thstrm_add_amount`` 존재율 교차표를 낸다.
   이 표가 "126건이 어디서 왔는가"의 첫 축이다(무극이 §2.3).
3. **두 측정을 나란히** 낸다.
   * ``legacy`` — 고치기 전 ``single()``(연간 행의 당기 금액을 4분기로 씀)을 재현한
     값. PR #12 보고의 126건이 이 측정이다.
   * ``fixed`` — 고친 ``dart_fin``(연간은 언제나 ``연간 − 3Q누적``, 매출 행만,
     as-of는 늦은 날) 기준 값. 이쪽이 G0 등록 지표의 재측정값이다.
4. 불일치 건을 무극이 §3.2 순서(**P1 → P3a → P3b → R2 → R1 → U**, ``S0``는 0순위 게이트)로
   **배타 분류**하고, 불일치로는 안 잡히는 결함(``P2``·``P5``·``R3``)을 따로 센다.
   ``ttm-audit-v2``(Patch A, 무극이 원인 조사 §4.1): A1 분기 잔차, A2 ``R1`` 계정 정합,
   A3 ``P3a``/``P3b`` 분리, A4 전년도 적재·``PRIOR_YEAR_ABSENT``.
5. §4.3 판정식으로 **PASS/HOLD/FAIL**을 내고, 이유 문장을 붙인다. 측정하지 못한
   항목(하네스 비교·엔진 ``TTM_SCOPE``)이 있으면 통과시키지 않고 HOLD로 둔다.
6. 케이스 CSV 1개(무극이 §3.2 고정 열 + 감사용 추가 열), 마크다운·JSON 요약.

이 도구가 하지 않는 일

* 저장소·코드·``data/status.json``·``data/handoff.md``를 바꾸지 않는다.
* ``data/reports/``에 새 리포트를 만들지 않는다(무극이 §3.2) — 산출물은 ``--out-dir``
  로 준 곳에만 쓴다.
* 롤링 TTM을 **기본값으로 켜지 않는다**. ``dart_fin.compute_ttm(scope=ROLLING_4Q)``
  로 계산은 되지만, 기본 전환은 전략 점수에 닿는 결정이라 별건이다(무극이 §2.4).

실행::

    cd kr-alpha-finder
    python3 -m data.ttm_diagnose --root data/_store --years 2024,2025 \\
        --out-dir /tmp/ttm-audit --harness-csv /tmp/harness_126.csv
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

try:  # 패키지로 쓸 때
    from .dart_fin import (
        REPRT_CODES,
        REPRT_DATASETS,
        TTM_TOLERANCE,
        DartFinError,
        FinRow,
        fiscal_end_for,
        is_revenue_row,
        is_operating_income_row,
        latest_rows_by_report,
        parse_amount,
        revenue_key,
        revenue_rank,
        select_fs_div,
        single_quarter_values,
        ttm_mismatch_ratio,
    )
    from .store import SnapshotStore, StoreIntegrityError
except ImportError:  # pragma: no cover - `python3 data/ttm_diagnose.py`
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from data.dart_fin import (  # type: ignore[no-redef]
        REPRT_CODES,
        REPRT_DATASETS,
        TTM_TOLERANCE,
        DartFinError,
        FinRow,
        fiscal_end_for,
        is_revenue_row,
        is_operating_income_row,
        latest_rows_by_report,
        parse_amount,
        revenue_key,
        revenue_rank,
        select_fs_div,
        single_quarter_values,
        ttm_mismatch_ratio,
    )
    from data.store import SnapshotStore, StoreIntegrityError  # type: ignore[no-redef]

__all__ = [
    "RULES_VERSION",
    "SCHEMA_VERSION",
    "CLASS_CODES",
    "A_CLASSES",
    "B_CLASSES",
    "Sample",
    "Finding",
    "AuditRow",
    "StoreScan",
    "Audit",
    "VerdictInputs",
    "fin_row_from_stored",
    "scan_store",
    "build_samples",
    "classify",
    "audit_samples",
    "af_g0_ttm_verdict",
    "load_v1_classes",
    "class_transition",
    "render_markdown",
    "render_json",
    "render_csv",
    "main",
]

KST = timezone(timedelta(hours=9))
#: JSON 스키마는 **추가만** 했다(기존 키·의미 불변) — 그래서 v1 그대로다.
SCHEMA_VERSION = "ttm-audit-v1"
#: v2 = Patch A(무극이 원인 조사 §4.1): A1 분기 잔차, A2 R1 계정 정합,
#: A3 P3a/P3b 분리, A4 전년도 적재·PRIOR_YEAR_ABSENT.
RULES_VERSION = "ttm-audit-v2"

#: 분기 코드의 사람용 이름.
REPORT_LABEL: Mapping[str, str] = {"11013": "1Q", "11012": "반기", "11014": "3Q", "11011": "연간"}
QUARTER_CODES: Tuple[str, ...] = ("11013", "11012", "11014", "11011")

#: 분기 간격 기대 범위(일). 3/31→6/30=91, 6/30→9/30=92, 9/30→12/31=92.
QUARTER_GAP_MIN, QUARTER_GAP_MAX = 80, 100

#: 반올림 허용 배수 — ``|d| ≤ 4u`` (u = 표시단위). 무극이 §3.1 R2.
ROUNDING_UNITS = 4

# -- 클래스 코드 -------------------------------------------------------------

S0 = "S0"   # MEASURE_SELECTOR_MISMATCH — 측정 절차 불일치
P1 = "P1"   # ANNUAL_ROW_AS_SINGLE — 연간 행을 단일분기로 셈
P2 = "P2"   # ACCOUNT_MIX — 매출 계정 혼재·비매출 선택
P3 = "P3"   # v1 라벨(호환 상수) — v2부터 P3a/P3b로 나뉜다
P3A = "P3a"  # UNIT_SCALE — 값 배율 사고(ratio>1.0 또는 정규화 후 max/min ≥ 10³)
P3B = "P3b"  # UNIT_META_MIX — unit_mult만 2종, 값 분포 정상 → KEEP_FLAGGED
P4 = "P4"   # SIGN_PARSE — 부호 파싱
P5 = "P5"   # PERIOD_MAP — 기간 매핑(결산일·분기 간격)
R1 = "R1"   # VINTAGE_MIX — 판본 혼재(정정·재작성)
R2 = "R2"   # ROUNDING — 반올림
R3 = "R3"   # FS_DIV_MIX — CFS/OFS 혼재로 4분기 미성립
U = "U"     # UNCLASSIFIED — 미분류

#: 불일치를 만들 수 있는 클래스 — 판정 순서 고정(무극이 §3.2 4단계, v2에서 P3 → P3a·P3b).
A_CLASSES: Tuple[str, ...] = (S0, P1, P3A, P3B, R2, R1, U)

#: 불일치로는 안 잡히는 클래스 — 별도 지표(무극이 §4.6).
B_CLASSES: Tuple[str, ...] = (P2, P5, R3, P4)

CLASS_LABELS: Mapping[str, str] = {
    S0: "측정 절차 불일치(정본으로 재현 안 됨)",
    P1: "연간 행을 단일분기로 셈",
    P2: "매출 계정 혼재·비매출 선택",
    P3A: "단위 배율 불일치 — 값 배율(P3a)",
    P3B: "단위 배율 불일치 — 메타데이터만 혼재(P3b)",
    P4: "부호 파싱(괄호·△)",
    P5: "기간 매핑(결산일·분기 간격)",
    R1: "판본 혼재(정정·재작성)",
    R2: "반올림(표시단위 이내)",
    R3: "CFS/OFS 혼재로 4분기 미성립",
    U: "미분류",
}

#: 클래스별 결함 구분 — 판정식이 "결함 클래스"를 따로 세는 데 쓴다.
#: v2에서는 P3b(메타데이터만 혼재·값 정상)를 결함에서 뺀다(무극이 §4.1 A3).
DEFECT_CLASSES: Tuple[str, ...] = (S0, P1, P3A, P4)

CLASS_CODES: Tuple[str, ...] = (S0, P1, P2, P3A, P3B, P4, P5, R1, R2, R3, U)

#: 값 처리 정책(무극이 §5.2). 진단은 값을 바꾸지 않고 정책만 제안한다.
KEEP = "KEEP"
KEEP_FLAGGED = "KEEP_FLAGGED"
ANNUAL_VALUE = "USE_ANNUAL"
REBUILD = "REBUILD_VINTAGE"
NULL = "NA_NO_REV"
QUARANTINE = "QUARANTINE"

# -- 검산 제외 사유 ----------------------------------------------------------

NO_FS_BASIS = "NO_FS_BASIS"
NO_REV_ACCOUNT = "NO_REV_ACCOUNT"
NO_ANNUAL_ROW = "NO_ANNUAL_ROW"
NO_ANNUAL_AMOUNT = "NO_ANNUAL_AMOUNT"
ZERO_ANNUAL = "ZERO_ANNUAL_BASE"
NO_FOUR_QUARTERS = "NO_FOUR_QUARTERS"
FS_MIX_INCOMPLETE = "FS_DIV_MIX_INCOMPLETE"
NO_EXPLICIT_SINGLE = "NO_EXPLICIT_SINGLE"

SKIP_LABELS: Mapping[str, str] = {
    NO_FS_BASIS: "fs_div가 CFS/OFS인 매출 행이 없다",
    NO_REV_ACCOUNT: "매출 계정 행이 없다",
    NO_ANNUAL_ROW: "연간(11011) 매출 행이 없다",
    NO_ANNUAL_AMOUNT: "연간 행은 있으나 금액이 비어 있다",
    ZERO_ANNUAL: "연간 매출이 0이라 비율을 만들 수 없다",
    NO_FOUR_QUARTERS: "4개 분기를 구성할 수 없다(중간 결측)",
    FS_MIX_INCOMPLETE: "선택한 판으로는 4분기가 안 되고 반대 판은 채워진다 — 판 혼재",
    NO_EXPLICIT_SINGLE: "반기·3분기 직접 분기 금액이 없어 차감만으로 사슬이 자동 일치한다",
}

INCOMPARABLE_LABELS: Mapping[str, str] = SKIP_LABELS

#: 크기 분포 구간(무극이 §3.2·조이 §3.2).
SIZE_BANDS: Tuple[Tuple[str, float, float], ...] = (
    ("0.5~2%", 0.005, 0.02),
    ("2~5%", 0.02, 0.05),
    ("5~10%", 0.05, 0.10),
    ("10~100%", 0.10, 1.00),
    (">100%", 1.00, float("inf")),
)


# ---------------------------------------------------------------------------
# 값 표기
# ---------------------------------------------------------------------------

def _fmt_amount(value: Optional[float]) -> str:
    return "—" if value is None else f"{value:,.0f}"


def _fmt_ratio(value: Optional[float]) -> str:
    return "—" if value is None else f"{value:.4%}"


def _fmt_share(value: Optional[float]) -> str:
    return "—" if value is None else f"{value:.2%}"


def _ratio_text(value: Optional[float]) -> str:
    return "" if value is None else f"{value:.8f}"


# ---------------------------------------------------------------------------
# 저장 행 → FinRow
# ---------------------------------------------------------------------------

def _optional_float(text: object) -> Optional[float]:
    return parse_amount(text)


def _optional_date(text: object) -> Optional[date]:
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def fin_row_from_stored(raw: Mapping[str, str]) -> Optional[FinRow]:
    """``dart_fin_*`` 파티션의 문자열 행 → :class:`FinRow`.

    ``rcept_no_dt``/``asof_dt`` 열이 없는 기존 파티션(``528b414``)도 읽는다 —
    두 값이 비면 :class:`FinRow` 가 접수번호·접수일자에서 같은 as-of를 다시 만든다.
    """

    try:
        fiscal_end = date.fromisoformat(str(raw.get("fiscal_end", "")).strip())
        rcept_dt = date.fromisoformat(str(raw.get("rcept_dt", "")).strip())
        bsns_year = int(str(raw.get("bsns_year", "")).strip())
    except (TypeError, ValueError):
        return None
    reprt_code = str(raw.get("reprt_code", "")).strip()
    if reprt_code not in REPRT_CODES:
        return None
    fs_div = str(raw.get("fs_div", "")).strip()
    if fs_div not in ("CFS", "OFS"):
        return None
    corp_code = str(raw.get("corp_code", "")).strip()
    if not (len(corp_code) == 8 and corp_code.isdigit()):
        return None
    try:
        unit_mult = float(str(raw.get("unit_mult", "") or 1.0))
    except ValueError:
        unit_mult = 1.0
    return FinRow(
        ticker=str(raw.get("ticker", "")).strip(),
        corp_code=corp_code,
        fiscal_end=fiscal_end,
        bsns_year=bsns_year,
        reprt_code=reprt_code,
        fs_div=fs_div,
        rcept_no=str(raw.get("rcept_no", "")).strip(),
        rcept_dt=rcept_dt,
        thstrm_amount=_optional_float(raw.get("thstrm_amount")),
        thstrm_add_amount=_optional_float(raw.get("thstrm_add_amount")),
        frmtrm_amount=_optional_float(raw.get("frmtrm_amount")),
        account_id=str(raw.get("account_id", "")).strip(),
        account_nm=str(raw.get("account_nm", "")).strip(),
        sj_div=str(raw.get("sj_div", "")).strip() or "MULTI",
        unit_mult=unit_mult,
        model_version=str(raw.get("model_version", "")).strip() or "dart-fin-v1",
        rcept_no_dt=_optional_date(raw.get("rcept_no_dt")),
        asof_dt=_optional_date(raw.get("asof_dt")),
    )


def _row_identity(row: FinRow) -> Tuple[str, ...]:
    """같은 사실을 두 번 세지 않기 위한 식별자(파티션·시장 중복 대비)."""

    return (
        row.corp_code, str(row.bsns_year), row.reprt_code, row.fs_div, row.rcept_no,
        row.account_id, row.account_nm, row.sj_div,
        repr(row.thstrm_amount), repr(row.thstrm_add_amount), repr(row.frmtrm_amount),
    )


# ---------------------------------------------------------------------------
# 스캔
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class StoreScan:
    """읽은 파티션·행 수, 매출 행, add 존재율, 손상 파티션."""

    partitions: int = 0
    rows: int = 0
    revenue_rows: int = 0
    unusable_rows: int = 0
    damaged: Tuple[str, ...] = ()
    markets: Tuple[str, ...] = ()
    partitions_by_dataset: Tuple[Tuple[str, int], ...] = ()
    #: ``(reprt_code, market) → (전체 행, 매출 행, 매출 행 중 add 있음)``
    add_existence: Tuple[Tuple[Tuple[str, str], Tuple[int, int, int]], ...] = ()

    def as_dict(self) -> Dict[str, object]:
        return {
            "partitions": self.partitions,
            "rows": self.rows,
            "revenue_rows": self.revenue_rows,
            "unusable_rows": self.unusable_rows,
            "damaged": list(self.damaged),
            "markets": list(self.markets),
            "partitions_by_dataset": {k: v for k, v in self.partitions_by_dataset},
            "add_existence": [
                {"reprt_code": code, "market": market, "rows": total,
                 "revenue_rows": revenue, "with_add": add}
                for (code, market), (total, revenue, add) in self.add_existence
            ],
        }


def _is_add_present(raw: Mapping[str, str]) -> bool:
    return parse_amount(raw.get("thstrm_add_amount")) is not None


def scan_store(
    store: SnapshotStore,
    *,
    markets: Optional[Sequence[str]] = ("KOSPI", "KOSDAQ"),
    years: Optional[Sequence[int]] = None,
    datasets: Sequence[str] = REPRT_DATASETS,
    with_prior_year: bool = False,
) -> Tuple[Dict[str, Dict[int, List[FinRow]]], Dict[str, str], StoreScan]:
    """저장소에서 **매출 행만** 읽어 ``corp → 연도 → 행`` 으로 모은다.

    손상 파티션은 예외를 올리지 않고 ``damaged`` 에 남긴다 — 한 파티션이 깨졌다고
    감사 전체를 멈추면 나머지 분류까지 못 한다. 대신 조용히 넘어가지 않는다.

    ``markets=None`` 이면 모든 시장. 반환값은 ``(행 묶음, corp_code → market, 스캔, 매출 필터
    없이 고른 행)`` 이다. 마지막 값이 P2(매출 계정 유효성) 판정의 근거다.

    ``with_prior_year=True``(A4) 랴면 ``years`` 각 연도의 **전년도**를 함께 적재한다 —
    전기 비교치 대조(``R1`` 증거)·잔차 확인에 필요하다. 감사 대상 연도 자체는
    :func:`build_samples` 의 ``years`` 가 제한한다.
    """

    wanted_markets = None if markets is None else {str(m) for m in markets}
    wanted_years = None if years is None else {int(y) for y in years}
    if wanted_years is not None and with_prior_year:
        wanted_years = wanted_years | {year - 1 for year in wanted_years}
    triples = [
        (dataset, market, key)
        for dataset, market, key in store.partitions(datasets)
        if wanted_markets is None or market in wanted_markets
    ]

    groups: Dict[str, Dict[int, Dict[Tuple[str, ...], FinRow]]] = {}
    #: 매출 필터를 걸지 않았을 때 각 보고서에서 고를 행 — P2(계정 유효성) 판정용.
    unfiltered: Dict[str, Dict[int, Dict[str, FinRow]]] = {}
    market_by_corp: Dict[str, str] = {}
    rows = revenue_rows = unusable = 0
    damaged: List[str] = []
    by_dataset: Dict[str, int] = {}
    seen_markets = set()
    add_stats: Dict[Tuple[str, str], List[int]] = {}
    market_order = {"KOSPI": 0, "KOSDAQ": 1}

    for dataset, market, key in sorted(triples):
        seen_markets.add(market)
        try:
            raw_rows = store.read(dataset, market, key)
        except StoreIntegrityError as exc:
            damaged.append(f"{dataset}/{market}/{key}: {str(exc).split(':')[0]}")
            continue
        by_dataset[dataset] = by_dataset.get(dataset, 0) + 1
        rows += len(raw_rows)
        for item in raw_rows:
            fin = fin_row_from_stored(item)
            if fin is None:
                unusable += 1
                continue
            if wanted_years is not None and fin.bsns_year not in wanted_years:
                continue
            # 매출·영업이익 행만 들고 있는다(나머지 계정은 검산·검산 보조에 필요 없다).
            keep = is_revenue_row(fin) or is_operating_income_row(fin)
            bucket = groups.setdefault(fin.corp_code, {}).setdefault(fin.bsns_year, {})
            best = unfiltered.setdefault(fin.corp_code, {}).setdefault(fin.bsns_year, {})
            current = best.get(fin.reprt_code)
            key_tuple = (
                fin.available_at, fin.rcept_no, revenue_rank(fin), fin.account_nm, fin.account_id,
            )
            if current is None or key_tuple > (
                current.available_at, current.rcept_no, revenue_rank(current),
                current.account_nm, current.account_id,
            ):
                best[fin.reprt_code] = fin
            if is_revenue_row(fin):
                stats = add_stats.setdefault((fin.reprt_code, market), [0, 0, 0])
                stats[0] += 1
                stats[1] += 1
                if _is_add_present(item):
                    stats[2] += 1
                revenue_rows += 1
            if keep:
                bucket[_row_identity(fin)] = fin
            existing = market_by_corp.get(fin.corp_code)
            if existing is None or (market_order.get(market, 9), market) < (
                market_order.get(existing, 9), existing,
            ):
                market_by_corp[fin.corp_code] = market

    packed: Dict[str, Dict[int, List[FinRow]]] = {
        corp: {year: list(rows_by_id.values()) for year, rows_by_id in years_map.items()}
        for corp, years_map in groups.items()
    }
    best_packed: Dict[str, Dict[int, Dict[str, FinRow]]] = unfiltered
    scan = StoreScan(
        partitions=len(triples) - len(damaged),
        rows=rows,
        revenue_rows=revenue_rows,
        unusable_rows=unusable,
        damaged=tuple(damaged),
        markets=tuple(sorted(seen_markets)),
        partitions_by_dataset=tuple(sorted(by_dataset.items())),
        add_existence=tuple(
            sorted((key, (value[0], value[1], value[2])) for key, value in add_stats.items())
        ),
    )
    return packed, market_by_corp, scan, best_packed


# ---------------------------------------------------------------------------
# 표본
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Quarter:
    """선택된 한 분기의 모든 값 — CSV 열이 이 필드에서 나온다."""

    code: str
    fiscal_end: date
    rcept_no: str
    rcept_dt: date
    account_nm: str
    account_id: str
    unit_mult: float
    thstrm_amount: Optional[float]
    thstrm_add_amount: Optional[float]
    single: Optional[float]

    @property
    def cumulative(self) -> Optional[float]:
        return self.thstrm_add_amount if self.thstrm_add_amount is not None else self.thstrm_amount


@dataclass(frozen=True)
class Sample:
    """``(corp_code, bsns_year)`` 하나의 측정 — 두 측정(legacy/fixed)과 B지표."""

    corp_code: str
    ticker: str
    market: str
    bsns_year: int
    fs_div: str
    quarters: Tuple[Quarter, ...]
    annual: float
    fixed_value: float
    fixed_ratio: Optional[float]
    legacy_value: float
    legacy_ratio: Optional[float]
    explicit: Tuple[str, ...]
    rev_keys: Tuple[str, ...]
    all_revenue: bool
    fiscal_gaps_ok: bool
    expected_fiscal_ends: bool
    has_annual: bool = False
    status: str = "COMPARABLE"
    skip: str = ""
    #: A1 — 분기 잔차 ``e_i − (C_i − C_{i−1})`` (reprt_code → 값 또는 None).
    residuals: Mapping[str, Optional[float]] = field(default_factory=dict)

    # -- 파생 ------------------------------------------------------------
    @property
    def comparable(self) -> bool:
        return self.status == "COMPARABLE"

    @property
    def rev_homogeneous(self) -> bool:
        return len(set(key for key in self.rev_keys if key)) <= 1

    @property
    def unit(self) -> float:
        return max((q.unit_mult for q in self.quarters), default=1.0)

    @property
    def unit_mults(self) -> Tuple[float, ...]:
        return tuple(q.unit_mult for q in self.quarters)

    def quarter(self, code: str) -> Optional[Quarter]:
        return next((q for q in self.quarters if q.code == code), None)

    @property
    def annual_quarter(self) -> Optional[Quarter]:
        return self.quarter("11011")

    @property
    def singles(self) -> Dict[str, float]:
        return {q.code: q.single for q in self.quarters if q.single is not None}

    def as_dict(self) -> Dict[str, object]:
        return {
            "corp_code": self.corp_code,
            "ticker": self.ticker,
            "market": self.market,
            "bsns_year": self.bsns_year,
            "fs_div": self.fs_div,
            "annual": self.annual,
            "fixed_value": self.fixed_value,
            "fixed_ratio": self.fixed_ratio,
            "legacy_value": self.legacy_value,
            "legacy_ratio": self.legacy_ratio,
            "explicit": list(self.explicit),
            "rev_keys": list(self.rev_keys),
            "rev_homogeneous": self.rev_homogeneous,
            "all_revenue": self.all_revenue,
            "has_annual": self.has_annual,
            "fiscal_gaps_ok": self.fiscal_gaps_ok,
            "expected_fiscal_ends": self.expected_fiscal_ends,
            "status": self.status,
            "residuals": {code: self.residuals.get(code) for code in QUARTER_CODES},
        }


def _quarter_residuals(
    single: Mapping[str, Optional[float]],
    cumulative: Mapping[str, Optional[float]],
) -> Dict[str, Optional[float]]:
    """A1 — 분기 잔차 ``r_i = e_i − (C_i − C_{i−1})``. 모자란 항은 ``None``(0 금지).

    ``e_i`` 는 fixed 측정의 단일분기(``single``), ``C_i`` 는 그 보고서의 누적이다.
    ``r_4`` 는 fixed가 Q4 = 연간 − 3Q누적으로 정의하므로 구조적으로 0이다.
    """

    out: Dict[str, Optional[float]] = {}
    prev: Optional[float] = None
    for index, code in enumerate(QUARTER_CODES):
        cur = cumulative.get(code)
        explicit = single.get(code)
        if index == 0:
            base = cur
        elif prev is not None and cur is not None:
            base = cur - prev
        else:
            base = None
        out[code] = (explicit - base) if (explicit is not None and base is not None) else None
        prev = cur if cur is not None else None
    return out


def _quarter_of(code: str, row: FinRow, single: Mapping[str, float]) -> Quarter:
    return Quarter(
        code=code,
        fiscal_end=row.fiscal_end,
        rcept_no=row.rcept_no,
        rcept_dt=row.rcept_dt,
        account_nm=row.account_nm,
        account_id=row.account_id,
        unit_mult=row.unit_mult,
        thstrm_amount=row.thstrm_amount,
        thstrm_add_amount=row.thstrm_add_amount,
        single=single.get(code),
    )


def _fiscal_checks(quarters: Sequence[Quarter], bsns_year: int) -> Tuple[bool, bool]:
    """``(분기 간격 3개월, 기대 결산일 일치)``. 결산월 대체(P5)를 잡는 값."""

    ends = [q.fiscal_end for q in quarters]
    gaps_ok = all(
        QUARTER_GAP_MIN <= (cur - prev).days <= QUARTER_GAP_MAX
        for prev, cur in zip(ends, ends[1:])
    ) and len(ends) == 4
    annual = quarters[-1].fiscal_end if quarters else None
    expected = True
    if annual is not None and annual.month in (3, 6, 9, 12):
        month = annual.month
        for quarter in quarters:
            if quarter.fiscal_end != fiscal_end_for(bsns_year, month, quarter.code):
                expected = False
                break
    return gaps_ok, expected


def _sample(
    corp_code: str,
    market: str,
    bsns_year: int,
    rows: Sequence[FinRow],
    best: Optional[Mapping[str, FinRow]] = None,
) -> Sample:
    """한 (법인, 사업연도)를 측정한다. 비교 불가면 ``status``에 사유를 담는다.

    ``rows`` 는 매출·영업이익 행, ``best`` 는 매출 필터 없이 고른 행(P2 판정용).
    """

    ticker = next((r.ticker for r in rows if r.ticker), "")
    base = Sample(
        corp_code=corp_code, ticker=ticker, market=market, bsns_year=bsns_year,
        fs_div="", quarters=(), annual=0.0, fixed_value=0.0, fixed_ratio=None,
        legacy_value=0.0, legacy_ratio=None, explicit=(), rev_keys=(),
        all_revenue=False, fiscal_gaps_ok=False, expected_fiscal_ends=True,
    )
    revenue_rows = [r for r in rows if is_revenue_row(r)]
    if not revenue_rows:
        return _with_skip(base, NO_REV_ACCOUNT)

    try:
        basis, _ = select_fs_div(revenue_rows)
    except DartFinError:
        return _with_skip(base, NO_FS_BASIS)
    pool = [r for r in revenue_rows if r.fs_div == basis]
    if best is None:
        best = latest_rows_by_report(rows)
    all_revenue = bool(best) and all(is_revenue_row(row) for row in best.values())

    latest = latest_rows_by_report(pool)
    single, cumulative = single_quarter_values(pool)
    annual = cumulative.get("11011")
    has_annual = "11011" in latest

    if annual is None or annual == 0 or len(single) < 4:
        # 선택한 판으로는 검산이 안 되는데 반대 판은 완성되는 경우 — 판 혼재다.
        alternate = "OFS" if basis == "CFS" else "CFS"
        alt_single, alt_cumulative = single_quarter_values(
            [r for r in revenue_rows if r.fs_div == alternate]
        )
        if len(alt_single) == 4 and alt_cumulative.get("11011") not in (None, 0):
            return _with_skip(base, FS_MIX_INCOMPLETE, basis=basis, all_revenue=all_revenue,
                              has_annual=has_annual)
        if annual is None:
            skip = NO_ANNUAL_ROW if not has_annual else NO_ANNUAL_AMOUNT
            return _with_skip(base, skip, basis=basis, all_revenue=all_revenue,
                              has_annual=has_annual)
        if annual == 0:
            return _with_skip(base, ZERO_ANNUAL, basis=basis, all_revenue=all_revenue,
                              has_annual=has_annual)
        return _with_skip(base, NO_FOUR_QUARTERS, basis=basis, all_revenue=all_revenue,
                          has_annual=has_annual)

    explicit = tuple(
        code for code in QUARTER_CODES if code in latest and latest[code].single() is not None
    )
    if not {"11012", "11014"} & set(explicit):
        return _with_skip(base, NO_EXPLICIT_SINGLE, basis=basis, all_revenue=all_revenue,
                          has_annual=has_annual)

    quarters = tuple(
        _quarter_of(code, latest[code], single) for code in QUARTER_CODES if code in latest
    )
    if len(quarters) != 4:
        return _with_skip(base, NO_FOUR_QUARTERS, basis=basis, all_revenue=all_revenue)
    fixed_value = sum(single.values())
    fixed_ratio = ttm_mismatch_ratio(single, annual)

    # 옛 코드 재현 — 연간 행에 add가 있으면 그 당기 금액을 4분기로 썼다.
    legacy_single = dict(single)
    annual_row = latest["11011"]
    if annual_row.thstrm_add_amount is not None and annual_row.thstrm_amount is not None:
        legacy_single["11011"] = annual_row.thstrm_amount
    legacy_value = sum(legacy_single.values())
    legacy_ratio = ttm_mismatch_ratio(legacy_single, annual)

    gaps_ok, expected_ends = _fiscal_checks(quarters, bsns_year)
    return Sample(
        corp_code=corp_code,
        ticker=ticker,
        market=market,
        bsns_year=bsns_year,
        fs_div=basis,
        quarters=quarters,
        annual=annual,
        fixed_value=fixed_value,
        fixed_ratio=fixed_ratio,
        legacy_value=legacy_value,
        legacy_ratio=legacy_ratio,
        explicit=explicit,
        rev_keys=tuple(revenue_key(latest[code]) for code in QUARTER_CODES if code in latest),
        all_revenue=all_revenue,
        fiscal_gaps_ok=gaps_ok,
        expected_fiscal_ends=expected_ends,
        has_annual=has_annual,
        residuals=_quarter_residuals(single, cumulative),
    )


def _with_skip(
    base: Sample,
    skip: str,
    *,
    basis: str = "",
    all_revenue: bool = False,
    has_annual: bool = False,
) -> Sample:
    return Sample(
        corp_code=base.corp_code, ticker=base.ticker, market=base.market,
        bsns_year=base.bsns_year, fs_div=basis, quarters=(), annual=0.0,
        fixed_value=0.0, fixed_ratio=None, legacy_value=0.0, legacy_ratio=None,
        explicit=(), rev_keys=(), all_revenue=all_revenue,
        fiscal_gaps_ok=False, expected_fiscal_ends=True,
        has_annual=has_annual, status=skip, skip=skip,
    )


def build_samples(
    groups: Mapping[str, Mapping[int, Sequence[FinRow]]],
    market_by_corp: Mapping[str, str],
    unfiltered: Optional[Mapping[str, Mapping[int, Mapping[str, FinRow]]]] = None,
    *,
    years: Optional[Sequence[int]] = None,
) -> List[Sample]:
    """모든 (법인, 사업연도)를 측정한다 — 결정적 순서(법인 → 연도).

    ``groups`` 에 전년도가 함께 적재됐어도(A4 ``with_prior_year``) ``years`` 를 주면
    그 연도만 표본이 된다 — 전년도는 증거로만 쓰인다.
    """

    wanted = None if years is None else {int(year) for year in years}
    samples: List[Sample] = []
    for corp_code in sorted(groups):
        market = market_by_corp.get(corp_code, "")
        best_years = (unfiltered or {}).get(corp_code, {})
        for year in sorted(groups[corp_code]):
            if wanted is not None and int(year) not in wanted:
                continue
            samples.append(
                _sample(
                    corp_code, market, int(year), groups[corp_code][year],
                    best_years.get(int(year)),
                )
            )
    return samples


# ---------------------------------------------------------------------------
# 분류
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Finding:
    """한 건의 분류 결과 — 배타 코드 1개와 근거."""

    code: str
    sub_reason: str = ""
    evidence: str = ""
    detected_by: str = ""      # legacy | fixed | both
    value_policy: str = KEEP
    #: A2 — 전기 비교를 계정 불일치로 건넌 기록(``ACCOUNT_SWITCH``). R1 증거로 쓰지 않는다.
    account_switches: Tuple[str, ...] = ()

    def as_dict(self) -> Dict[str, object]:
        return {
            "class_code": self.code,
            "class_label": CLASS_LABELS[self.code],
            "sub_reason": self.sub_reason,
            "evidence": self.evidence,
            "detected_by": self.detected_by,
            "value_policy": self.value_policy,
            "account_switches": list(self.account_switches),
        }


def _restatement_notes(
    groups: Mapping[str, Mapping[int, Sequence[FinRow]]],
    corp_code: str,
    bsns_year: int,
) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    """전기 비교치(``frmtrm_amount``)가 전년도 저장값과 다른 보고서 — 소급 재작성의 흔적.

    재무 파티션에는 정정 접두어가 없으므로(``rm`` 열 없음), "이번 보고서가 말하는
    작년 같은 기간"과 "작년에 저장된 그 기간"을 비교하는 것이 유일한 자동 증거다.

    **v2 A2 — 계정 정합.** 당기 행도 전기 행과 같은 ``latest_rows_by_report`` 로
    고르고(v1은 목록 첫 매출 행이었다), ``revenue_key`` 가 다르면 그 두 값을
    비교하지 않고 ``ACCOUNT_SWITCH`` 로 따로 돌려준다 — 매출액↔영업수익 표기 변경을
    거짓 ``R1`` 으로 붙이지 않는다(무극이 실측 J).

    반환: ``(전기 비교치 불일치 notes, ACCOUNT_SWITCH notes)``
    """

    prior_year = int(bsns_year) - 1
    prior = groups.get(corp_code, {}).get(prior_year)
    current = groups.get(corp_code, {}).get(int(bsns_year))
    if not prior or not current:
        return (), ()
    notes: List[str] = []
    switches: List[str] = []
    prior_latest = latest_rows_by_report([r for r in prior if is_revenue_row(r)])
    current_latest = latest_rows_by_report([r for r in current if is_revenue_row(r)])
    for code in ("11012", "11014", "11011"):
        row = current_latest.get(code)
        if row is None or row.frmtrm_amount is None:
            continue
        stored = prior_latest.get(code)
        if stored is None:
            continue
        prior_value = stored.cumulative()
        if prior_value is None:
            continue
        if revenue_key(row) != revenue_key(stored):
            switches.append(
                f"{REPORT_LABEL[code]} 계정 전환: {stored.account_nm or revenue_key(stored)} → "
                f"{row.account_nm or revenue_key(row)}"
            )
            continue
        tolerance = ROUNDING_UNITS * max(row.unit_mult, stored.unit_mult, 1.0)
        if abs(row.frmtrm_amount - prior_value) > tolerance:
            notes.append(
                f"{REPORT_LABEL[code]} 전기 비교치 {_fmt_amount(row.frmtrm_amount)} ≠ "
                f"FY{prior_year} 저장 {_fmt_amount(prior_value)}"
            )
    return tuple(notes), tuple(switches)


def _duplicate_versions(sample: Sample, groups: Mapping[str, Mapping[int, Sequence[FinRow]]]) -> Tuple[str, ...]:
    rows = groups.get(sample.corp_code, {}).get(sample.bsns_year, ())
    out = []
    for code in QUARTER_CODES:
        versions = sorted({r.rcept_no for r in rows if r.reprt_code == code and r.rcept_no})
        if len(versions) > 1:
            out.append(f"{REPORT_LABEL[code]} 접수번호 {len(versions)}개")
    return tuple(out)


def _scale_gap(sample: Sample) -> bool:
    values = [abs(v) for v in sample.singles.values() if v]
    if len(values) < 2:
        return False
    low = min(values)
    high = max(values)
    return low > 0 and high / low >= 1_000


def classify(
    sample: Sample,
    *,
    tolerance: float = TTM_TOLERANCE,
    restatement: Sequence[str] = (),
    duplicate_versions: Sequence[str] = (),
    harness_ratio: Optional[float] = None,
    account_switches: Sequence[str] = (),
) -> Finding:
    """무극이 §3.2 4단계 — 판정 순서 고정(P1 → P3a → P3b → R2 → R1 → U), ``S0``는 0순위.

    ``d``는 **불일치를 만든 측정**에서 잰다. legacy만 불일치면 legacy의 d를,
    fixed도 불일치면 fixed의 d를 쓴다(고친 코드 기준의 원인을 본다).

    v2(``ttm-audit-v2``): ``P3`` 를 ``P3a``(값 배율 — ``ratio > 1.0`` 또는 원 단위
    singles ``max/min ≥ 10³``)와 ``P3b``(``unit_mult`` 만 2종이고 값 분포 정상,
    ``KEEP_FLAGGED``)로 나눈다. ``account_switches`` 는 A2 의 ``ACCOUNT_SWITCH`` 기록이다.
    """

    switches = tuple(account_switches)

    legacy_flagged = sample.legacy_ratio is not None and sample.legacy_ratio > tolerance
    fixed_flagged = sample.fixed_ratio is not None and sample.fixed_ratio > tolerance
    detected = "both" if legacy_flagged and fixed_flagged else (
        "legacy" if legacy_flagged else ("fixed" if fixed_flagged else "")
    )

    # S0 — 하네스가 잡았는데 정본(옛 셀렉터 재현)으로는 재현되지 않는다.
    if harness_ratio is not None and harness_ratio > tolerance and not legacy_flagged:
        return Finding(
            S0, "harness_only",
            f"하네스 {_fmt_ratio(harness_ratio)} · 정본 재현 {_fmt_ratio(sample.legacy_ratio)}",
            detected, KEEP, switches,
        )

    unit = sample.unit
    rounding = ROUNDING_UNITS * unit
    d_legacy = sample.legacy_value - sample.annual
    d_fixed = sample.fixed_value - sample.annual
    delta = d_fixed if fixed_flagged else d_legacy
    ratio = max(
        sample.fixed_ratio if sample.fixed_ratio is not None else 0.0,
        sample.legacy_ratio if sample.legacy_ratio is not None else 0.0,
    )

    # P1 — 연간 행에 add가 있어 옛 코드가 연간 금액을 4분기로 썼다.
    annual = sample.annual_quarter
    if legacy_flagged and annual is not None and annual.thstrm_add_amount is not None:
        singles = sample.singles
        tail = sum(singles.get(code, 0.0) for code in ("11013", "11012", "11014"))
        same = (
            annual.thstrm_amount is not None
            and annual.thstrm_add_amount is not None
            and abs(annual.thstrm_amount - annual.thstrm_add_amount) <= rounding
        )
        if same or abs(d_legacy - tail) <= rounding:
            return Finding(
                P1, "annual_row_as_quarter",
                f"연간 행 당기 {_fmt_amount(annual.thstrm_amount)} · 누적 "
                f"{_fmt_amount(annual.thstrm_add_amount)} · 옛 Σ {_fmt_amount(sample.legacy_value)}"
                f" · 연간 {_fmt_amount(sample.annual)}",
                detected, ANNUAL_VALUE, switches,
            )

    # P3 — 단위 배율(v2: 두 갈래로 나눈다).
    #   P3a(값 배율): 비율 > 100% 또는 원 단위 singles의 max/min ≥ 10³ → 결함(NULL).
    #   P3b(메타 혼재): unit_mult만 2종이고 값 분포 정상 → KEEP_FLAGGED, 판정 FAIL 대상 제외.
    mixed_units = len({round(mult, 6) for mult in sample.unit_mults}) > 1
    unit_text = "unit_mult " + "/".join(f"{mult:g}" for mult in sample.unit_mults)
    if ratio > 1.0 or _scale_gap(sample):
        return Finding(
            P3A, "unit_scale",
            f"{unit_text} · 비율 {_fmt_ratio(ratio)}",
            detected, NULL, switches,
        )
    if mixed_units:
        return Finding(
            P3B, "unit_meta_mixed",
            f"{unit_text} · 값 분포 정상 · 비율 {_fmt_ratio(ratio)}",
            detected, KEEP_FLAGGED, switches,
        )

    # P4 — 부호 파싱은 **원문 문자열이 남아 있지 않아** 과거 행에서 검출할 수 없다.
    #       (파서는 고쳤고, 재수집분부터 유효하다 — 아래 unmeasurable 목록에 남긴다.)

    # R2 — 표시단위 이내의 차이(반올림).
    if 0 < abs(delta) <= rounding:
        return Finding(
            R2, "rounding",
            f"차이 {_fmt_amount(delta)} ≤ 4u({_fmt_amount(rounding)})",
            detected, KEEP, switches,
        )

    # R1 — 판본 혼재: 전기 비교치 불일치 또는 같은 보고서의 접수번호 둘 이상.
    if restatement or duplicate_versions:
        evidence = "; ".join(list(restatement) + list(duplicate_versions))
        return Finding(R1, "vintage_mix", evidence, detected, REBUILD, switches)

    return Finding(
        U, "unclassified",
        f"차이 {_fmt_amount(delta)} · 비율 {_fmt_ratio(ratio)}",
        detected, QUARANTINE, switches,
    )


@dataclass(frozen=True)
class AuditRow:
    """불일치 1건 — CSV 한 행이자 리포트의 표본."""

    sample: Sample
    finding: Finding
    #: A4 — 같은 법인의 전년도 행이 스캔(``groups``)에 없었다. ``True`` 랴면 R1 증거를
    #: 만들 수 없어 U로 흘러갈 수 있다(``PRIOR_YEAR_ABSENT``).
    prior_year_absent: bool = False

    @property
    def ratio(self) -> Optional[float]:
        return max(
            self.sample.fixed_ratio if self.sample.fixed_ratio is not None else 0.0,
            self.sample.legacy_ratio if self.sample.legacy_ratio is not None else 0.0,
        )

    @property
    def delta(self) -> float:
        if self.finding.detected_by == "legacy":
            return self.sample.legacy_value - self.sample.annual
        return self.sample.fixed_value - self.sample.annual

    def residuals(self) -> Tuple[Optional[float], ...]:
        return tuple(self.sample.residuals.get(code) for code in QUARTER_CODES)

    def as_dict(self) -> Dict[str, object]:
        residual_flat = {
            f"residual_{i}": self.sample.residuals.get(code)
            for i, code in enumerate(QUARTER_CODES, 1)
        }
        return {
            **self.sample.as_dict(),
            **self.finding.as_dict(),
            "delta": self.delta,
            **residual_flat,
            "prior_year_absent": self.prior_year_absent,
        }


# ---------------------------------------------------------------------------
# 판정 (무극이 §4.3)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class VerdictInputs:
    """판정식 입력. 측정하지 못한 항목은 ``None`` (0으로 채우지 않는다)."""

    s0: Optional[int]
    p1: int
    p3: int
    p4: Optional[int]
    rev_account_valid: Optional[float]
    ttm_scope_all: Optional[bool]
    unclassified: int
    ratio: Optional[float]
    ratio_year_max: Optional[float]
    p5_ratio: Optional[float]
    denominator_share: Optional[float]
    r1_ratio: Optional[float]
    r1_single_vintage: Optional[int]
    rev_account_homogeneity: Optional[float]
    r3_ratio: Optional[float] = None
    #: v2 — P3b(메타데이터만 혼재·값 정상)는 결함이 아니라 건수 병기다(FAIL 사유 아님).
    p3b: int = 0


def af_g0_ttm_verdict(m: VerdictInputs) -> Tuple[str, str]:
    """무극이 §4.3의 판정식을 그대로 옮긴 것.

    ``FAIL`` = 결함이 있다. ``HOLD`` = 판정 보류(G0 진입 차단 유지). ``PASS`` = 충족.
    **측정하지 못한 필수 항목이 있으면 PASS로 가지 않는다** — 비율이 좋아도
    절차가 확인되지 않았으면 통과가 아니다.

    v2: 결함 클래스는 ``P1·P3a·P4``다. ``P3b``(``m.p3b``)는 값이 정상인 메타데이터
    혼재라 FAIL 사유가 아니고 건수로만 병기된다.
    """

    if m.s0 is not None and m.s0 >= 1:
        return "FAIL", "측정 절차 불일치(S0) — 비율의 정의가 서지 않는다"
    if m.p1 + m.p3 + (m.p4 or 0) >= 1:
        return "FAIL", "코드 결함 클래스(P1·P3a·P4)가 남아 있다"
    if m.rev_account_valid is not None and m.rev_account_valid < 1.0:
        return "FAIL", "매출 계정이 아닌 값이 분모로 선택된다(P2)"
    if m.ttm_scope_all is False:
        return "FAIL", "TTM_SCOPE 라벨 누락"
    if m.unclassified > 5:
        return "FAIL", "미분류(U) 5건 초과 — 분류 축 추가 필요"
    if m.ratio is not None and m.ratio > 0.010:
        return "FAIL", "불일치 비율 1% 초과"
    if m.ratio_year_max is not None and m.ratio_year_max > 0.010:
        return "FAIL", "연도별 불일치 비율 1% 초과"
    if m.p5_ratio is not None and m.p5_ratio > 0.001:
        return "FAIL", "기간 매핑 결함(P5) 0.1% 초과"
    if m.denominator_share is not None and m.denominator_share < 0.80:
        return "FAIL", "분모 무결성 80% 미달"

    missing = []
    if m.s0 is None:
        missing.append("S0(하네스 비교)")
    if m.ttm_scope_all is None:
        missing.append("엔진 TTM_SCOPE")
    if m.p4 is None:
        missing.append("P4(부호 원문)")
    if m.r1_single_vintage is None:
        missing.append("R1(단일 판본 재계산)")
    if missing:
        return "HOLD", "미측정: " + " · ".join(missing)
    if m.unclassified >= 1:
        return "HOLD", "미분류 1~5건 — 원인 확정 전"
    if m.r1_ratio is not None and m.r1_ratio > 0.005:
        return "HOLD", "판본 혼재 비율 0.5% 초과"
    if m.r1_single_vintage is not None and m.r1_single_vintage != 0:
        return "HOLD", "한 판본으로 재구성해도 불일치가 남는다"
    if m.ratio is not None and m.ratio > 0.005:
        return "HOLD", "불일치 비율 0.5~1%"
    if m.ratio_year_max is not None and m.ratio_year_max > 0.005:
        return "HOLD", "연도별 불일치 비율 0.5~1%"
    if m.denominator_share is not None and m.denominator_share < 0.85:
        return "HOLD", "분모 무결성 80~85%"
    if m.p5_ratio is not None and m.p5_ratio > 0:
        return "HOLD", "기간 매핑 결함 잔존"
    if m.rev_account_homogeneity is not None and m.rev_account_homogeneity < 0.995:
        return "HOLD", "계정 동질성 99.5% 미달"
    if m.r3_ratio is not None and m.r3_ratio < 0.995:
        return "HOLD", "fs 단일 기준 99.5% 미달"
    return "PASS", "모든 클래스·비율·분모·라벨 충족"


# ---------------------------------------------------------------------------
# 감사 묶음
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Audit:
    as_of: str
    tolerance: float
    store_root: str
    markets: Tuple[str, ...]
    years: Tuple[int, ...]
    scan: StoreScan
    samples: Tuple[Sample, ...] = field(default_factory=tuple)
    rows: Tuple[AuditRow, ...] = field(default_factory=tuple)
    group_rows: Mapping[str, Mapping[int, Sequence[FinRow]]] = field(
        default_factory=dict, compare=False, repr=False
    )
    harness_rows: int = 0
    harness_path: str = ""
    #: v1 케이스 CSV의 ``(corp_code, bsns_year) → class_code`` — 주면 v1→v2 이동표를 낸다.
    v1_classes: Mapping[Tuple[str, int], str] = field(
        default_factory=dict, compare=False, repr=False
    )
    @property
    def comparable(self) -> Tuple[Sample, ...]:
        return tuple(s for s in self.samples if s.comparable)

    @property
    def legacy_mismatches(self) -> Tuple[AuditRow, ...]:
        return tuple(
            row for row in self.rows
            if row.sample.legacy_ratio is not None and row.sample.legacy_ratio > self.tolerance
        )

    @property
    def fixed_mismatches(self) -> Tuple[AuditRow, ...]:
        return tuple(
            row for row in self.rows
            if row.sample.fixed_ratio is not None and row.sample.fixed_ratio > self.tolerance
        )

    def incomparable(self) -> Dict[str, int]:
        counts = Counter(s.status for s in self.samples if not s.comparable)
        return dict(sorted(counts.items()))

    # -- A4 — 전년도 행 부재 -------------------------------------------
    def prior_year_absent_rows(self) -> Tuple[AuditRow, ...]:
        return tuple(row for row in self.rows if row.prior_year_absent)

    def prior_year_absent_samples(self) -> int:
        """비교 가능 표본 중 전년도 행이 ``groups`` 에 없던 것의 수."""

        absent = 0
        for sample in self.comparable:
            prior = self.group_rows.get(sample.corp_code, {}).get(sample.bsns_year - 1)
            if not prior:
                absent += 1
        return absent

    def class_diff(self) -> Optional[Dict[str, object]]:
        """v1 클래스 CSV를 줬을 때만 v1→v2 이동표를 만든다(안 주면 ``None``)."""

        if not self.v1_classes:
            return None
        return class_transition(self.rows, self.v1_classes)

    def by_year(self) -> List[Dict[str, object]]:
        out = []
        for year in sorted({s.bsns_year for s in self.samples}):
            comparable = [s for s in self.comparable if s.bsns_year == year]
            legacy = [s for s in comparable if s.legacy_ratio and s.legacy_ratio > self.tolerance]
            fixed = [s for s in comparable if s.fixed_ratio and s.fixed_ratio > self.tolerance]
            out.append({
                "bsns_year": year,
                "comparable": len(comparable),
                "legacy_mismatch": len(legacy),
                "legacy_ratio": (len(legacy) / len(comparable)) if comparable else None,
                "fixed_mismatch": len(fixed),
                "fixed_ratio": (len(fixed) / len(comparable)) if comparable else None,
            })
        return out

    def class_counts(self, rows: Iterable[AuditRow]) -> Dict[str, int]:
        counts = Counter(row.finding.code for row in rows)
        return {code: counts.get(code, 0) for code in A_CLASSES}

    def defects(self, rows: Iterable[AuditRow]) -> int:
        return sum(1 for row in rows if row.finding.code in DEFECT_CLASSES)

    def size_bands(self, rows: Iterable[AuditRow]) -> Dict[str, int]:
        counts = {label: 0 for label, _, _ in SIZE_BANDS}
        for row in rows:
            ratio = row.ratio
            if ratio is None:
                continue
            for label, low, high in SIZE_BANDS:
                if low < ratio <= high:
                    counts[label] += 1
                    break
            else:  # pragma: no cover - 첫 구간은 (0.005, 0.02]
                counts[SIZE_BANDS[0][0]] += 1
        return counts

    # -- B 클래스·부수 지표 ----------------------------------------------
    def metrics(self) -> Dict[str, object]:
        comparable = self.comparable
        total = len(comparable)
        with_annual = [s for s in self.samples if s.has_annual]
        p2 = [s for s in comparable if not s.rev_homogeneous]
        p5 = [s for s in comparable if not (s.fiscal_gaps_ok and s.expected_fiscal_ends)]
        r3 = [s for s in self.samples if s.status == FS_MIX_INCOMPLETE]
        op = self.operating_income_check()
        return {
            "comparable": total,
            "samples": len(self.samples),
            "with_annual": len(with_annual),
            "denominator_share": (total / len(with_annual)) if with_annual else None,
            "rev_account_valid": (
                sum(1 for s in comparable if s.all_revenue) / total if total else None
            ),
            "rev_account_homogeneity": (
                sum(1 for s in comparable if s.rev_homogeneous) / total if total else None
            ),
            "p2_count": len(p2),
            "p2_ratio": (len(p2) / total) if total else None,
            "p5_count": len(p5),
            "p5_ratio": (len(p5) / total) if total else None,
            "r3_count": len(r3),
            "r3_ratio": (1.0 - len(r3) / total) if total else None,
            "p3a_count": sum(1 for row in self.rows if row.finding.code == P3A),
            "p3b_count": sum(1 for row in self.rows if row.finding.code == P3B),
            "prior_year_absent": len(self.prior_year_absent_rows()),
            "prior_year_absent_samples": self.prior_year_absent_samples(),
            "p4": None,
            "p4_note": "원문 금액 문자열이 저장돼 있지 않아 과거 행에서 검출할 수 없다(파서는 수정, 재수집분부터 유효)",
            "ttm_scope_labeled_ratio": 1.0,
            "ttm_scope_note": "이 감사의 산출물은 전부 ttm_scope를 가진다. 엔진 산출물은 미측정(C6)",
            "op_ttm": op,
            "harness_rows": self.harness_rows,
        }

    def operating_income_check(self) -> Dict[str, object]:
        """영업이익 TTM 검산(조이 R7) — 매출과 같은 식, 같은 표본."""

        checked = mismatched = 0
        for sample in self.samples:
            if not sample.comparable:
                continue
            rows = self._rows_of(sample)
            if not rows:
                continue
            pool = [r for r in rows if r.fs_div == sample.fs_div and is_operating_income_row(r)]
            if not pool:
                continue
            single, cumulative = single_quarter_values(pool)
            ratio = ttm_mismatch_ratio(single, cumulative.get("11011"))
            if ratio is None:
                continue
            checked += 1
            if ratio > self.tolerance:
                mismatched += 1
        return {
            "checked": checked,
            "mismatch": mismatched,
            "ratio": (mismatched / checked) if checked else None,
        }

    def _rows_of(self, sample: Sample) -> Sequence[FinRow]:
        return self.group_rows.get(sample.corp_code, {}).get(sample.bsns_year, ())

    # -- 판정 ------------------------------------------------------------
    def verdict_inputs(self) -> VerdictInputs:
        fixed_rows = self.fixed_mismatches
        metrics = self.metrics()
        all_counts = Counter(row.finding.code for row in self.rows)
        fixed_counts = self.class_counts(fixed_rows)
        ratio = len(fixed_rows) / len(self.comparable) if self.comparable else None
        year_ratios = [row["fixed_ratio"] for row in self.by_year() if row["fixed_ratio"] is not None]
        r1_fixed = fixed_counts[R1]
        # P1은 **고친 코드**에서 0이어야 한다(구조적으로 0). legacy의 P1은 §4 귀속에만 쓴다.
        # S0은 legacy로 재현되지 않는 하네스 단독 건이라 하네스를 줘야만 셀 수 있다.
        return VerdictInputs(
            s0=(all_counts.get(S0, 0) if self.harness_rows else None),
            p1=fixed_counts[P1],
            p3=fixed_counts[P3A],
            p3b=fixed_counts[P3B],
            p4=None,  # 원문 문자열 미보존 — 과거 행 검출 불가
            rev_account_valid=metrics["rev_account_valid"],  # type: ignore[arg-type]
            ttm_scope_all=None,  # 엔진 산출물 미측정(C6)
            unclassified=fixed_counts[U],
            ratio=ratio,
            ratio_year_max=max(year_ratios) if year_ratios else None,
            p5_ratio=metrics["p5_ratio"],  # type: ignore[arg-type]
            denominator_share=metrics["denominator_share"],  # type: ignore[arg-type]
            r1_ratio=(r1_fixed / len(self.comparable)) if self.comparable else None,
            r1_single_vintage=None,  # 파티션에 판본이 겹쳐 남지 않아 재계산 불가(§5.4-1)
            rev_account_homogeneity=metrics["rev_account_homogeneity"],  # type: ignore[arg-type]
            r3_ratio=metrics["r3_ratio"],  # type: ignore[arg-type]
        )

    def verdict(self) -> Tuple[str, str]:
        return af_g0_ttm_verdict(self.verdict_inputs())

    # -- 직렬화 ----------------------------------------------------------
    def payload(self) -> Dict[str, object]:
        verdict, reason = self.verdict()
        metrics = self.metrics()
        return {
            "schema_version": SCHEMA_VERSION,
            "rules_version": RULES_VERSION,
            "as_of": self.as_of,
            "store_root": self.store_root,
            "markets": list(self.markets),
            "years": list(self.years),
            "tolerance": self.tolerance,
            "scan": self.scan.as_dict(),
            "totals": {
                "samples": len(self.samples),
                "comparable": len(self.comparable),
                "legacy_mismatch": len(self.legacy_mismatches),
                "legacy_ratio": (
                    len(self.legacy_mismatches) / len(self.comparable) if self.comparable else None
                ),
                "fixed_mismatch": len(self.fixed_mismatches),
                "fixed_ratio": (
                    len(self.fixed_mismatches) / len(self.comparable) if self.comparable else None
                ),
            },
            "verdict": {"value": verdict, "reason": reason},
            "by_year": self.by_year(),
            "legacy_classes": self.class_counts(self.legacy_mismatches),
            "fixed_classes": self.class_counts(self.fixed_mismatches),
            "size_bands": {
                "legacy": self.size_bands(self.legacy_mismatches),
                "fixed": self.size_bands(self.fixed_mismatches),
            },
            "metrics": metrics,
            "incomparable": self.incomparable(),
            "harness": {"path": self.harness_path, "rows": self.harness_rows},
            "class_diff": self.class_diff(),
            "rows": [row.as_dict() for row in self.rows],
        }


def audit_samples(
    samples: Sequence[Sample],
    *,
    groups: Mapping[str, Mapping[int, Sequence[FinRow]]],
    tolerance: float = TTM_TOLERANCE,
    harness: Optional[Mapping[Tuple[str, int], float]] = None,
    harness_path: str = "",
) -> Tuple[AuditRow, ...]:
    """불일치(legacy 또는 fixed) 건을 분류한다 — 표본은 결정적 순서."""

    rows: List[AuditRow] = []
    for sample in samples:
        if not sample.comparable:
            continue
        legacy = sample.legacy_ratio is not None and sample.legacy_ratio > tolerance
        fixed = sample.fixed_ratio is not None and sample.fixed_ratio > tolerance
        harness_ratio = (harness or {}).get((sample.corp_code, sample.bsns_year))
        if harness_ratio is None:
            harness_ratio = (harness or {}).get((sample.ticker, sample.bsns_year))
        harness_flagged = harness_ratio is not None and harness_ratio > tolerance
        if not (legacy or fixed or harness_flagged):
            continue
        restatement, switches = _restatement_notes(groups, sample.corp_code, sample.bsns_year)
        finding = classify(
            sample,
            tolerance=tolerance,
            restatement=restatement,
            duplicate_versions=_duplicate_versions(sample, groups),
            harness_ratio=harness_ratio,
            account_switches=switches,
        )
        prior = groups.get(sample.corp_code, {}).get(int(sample.bsns_year) - 1)
        rows.append(AuditRow(sample=sample, finding=finding, prior_year_absent=not prior))
    return tuple(sorted(rows, key=lambda row: (row.sample.bsns_year, row.sample.corp_code)))


# ---------------------------------------------------------------------------
# v1 대비 클래스 이동표 (규칙 버전 v2 감사 기록, 무극이 §4.1)
# ---------------------------------------------------------------------------

def load_v1_classes(path: str) -> Dict[Tuple[str, int], str]:
    """v1 케이스 CSV(``ttm-audit-v1.csv``) → ``(corp_code, bsns_year) → class_code``.

    읽는 열은 ``corp_code``·``bsns_year``·``class_code`` 뿐이다. 다른 열(금액 등)은
    메모리에 남기지 않는다.
    """

    table: Dict[Tuple[str, int], str] = {}
    text = Path(path).read_text(encoding="utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    for row in reader:
        corp = str(row.get("corp_code") or "").strip()
        year = str(row.get("bsns_year") or "").strip()
        code = str(row.get("class_code") or "").strip()
        if not corp or not year.isdigit() or not code:
            continue
        table[(corp, int(year))] = code
    return table


def class_transition(
    rows: Sequence[AuditRow],
    v1_classes: Mapping[Tuple[str, int], str],
) -> Dict[str, object]:
    """v1 클래스 → v2 클래스 이동표. v1 ``P3`` 는 v2 ``P3a``·``P3b`` 로 갈린다.

    * ``matrix``: ``{v1 클래스: {v2 클래스: 건수}}`` — v1 에 없고 v2 에만 있으면 ``NEW``.
    * ``moved``: v1→v2 클래스가 바뀐 건 목록.
    * ``resolved``: v1 불일치였는데 v2 불일치가 아닌 건(클래스 ``RESOLVED``).
    """

    transitions: Counter = Counter()
    moved: List[Dict[str, object]] = []
    current_keys = set()
    for row in rows:
        key = (row.sample.corp_code, int(row.sample.bsns_year))
        current_keys.add(key)
        before = v1_classes.get(key, "NEW")
        after = row.finding.code
        transitions[(before, after)] += 1
        if before != "NEW" and before != after:
            moved.append({"corp_code": key[0], "bsns_year": key[1], "v1": before, "v2": after})
    resolved: List[Dict[str, object]] = []
    resolved_by_class: Counter = Counter()
    for (corp, year), code in sorted(v1_classes.items()):
        if (corp, year) in current_keys:
            continue
        resolved.append({"corp_code": corp, "bsns_year": year, "v1": code, "v2": "RESOLVED"})
        resolved_by_class[code] += 1
    matrix: Dict[str, Dict[str, int]] = {}
    for (before, after), count in sorted(transitions.items()):
        matrix.setdefault(before, {})[after] = count
    return {
        "v1_rows": len(v1_classes),
        "v2_rows": len(rows),
        "moved_count": len(moved),
        "resolved_count": len(resolved),
        "matrix": matrix,
        "resolved_by_class": dict(sorted(resolved_by_class.items())),
        "moved": moved,
        "resolved": resolved,
    }


# ---------------------------------------------------------------------------
# 리포트
# ---------------------------------------------------------------------------

def _table(header: Sequence[str], rows: Sequence[Sequence[object]]) -> List[str]:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    out.extend("| " + " | ".join(str(cell) for cell in row) + " |" for row in rows)
    return out


def _case_line(row: AuditRow) -> str:
    sample = row.sample
    return (
        f"`{sample.corp_code}` {sample.ticker or '—'} · {sample.bsns_year} · {sample.fs_div} · "
        f"연간 {_fmt_amount(sample.annual)} · 옛 Σ {_fmt_amount(sample.legacy_value)} "
        f"({_fmt_ratio(sample.legacy_ratio)}) · 고친 Σ {_fmt_amount(sample.fixed_value)} "
        f"({_fmt_ratio(sample.fixed_ratio)}) · 차이 {_fmt_amount(row.delta)}"
    )


def render_markdown(audit: Audit, *, samples: int = 5) -> str:
    verdict, reason = audit.verdict()
    metrics = audit.metrics()
    comparable = len(audit.comparable)
    legacy_rows = audit.legacy_mismatches
    fixed_rows = audit.fixed_mismatches
    legacy_ratio = len(legacy_rows) / comparable if comparable else None
    fixed_ratio = len(fixed_rows) / comparable if comparable else None

    lines: List[str] = []
    lines.append(f"# TTM 불일치 감사 — {audit.as_of}")
    lines.append("")
    lines.append(
        "> 저장된 `dart_fin_q1`/`h1`/`q3`/`annual` 파티션만 읽었습니다. **외부 호출 0회.** "
        f"규칙 버전 `{RULES_VERSION}` · 문턱 {audit.tolerance:.1%} · "
        "판정식은 무극이 설계 §4.3, 분류는 §3.2 순서입니다."
    )
    lines.append("")
    lines.append(f"- 저장 루트: `{audit.store_root}`")
    lines.append(f"- 읽은 시장: {', '.join(audit.markets) or '—'}")
    lines.append(
        f"- 파티션 {audit.scan.partitions:,}개 · 행 {audit.scan.rows:,}개"
        f"(매출 행 {audit.scan.revenue_rows:,}개)"
    )
    if audit.scan.unusable_rows:
        lines.append(f"- 형식이 맞지 않아 건너뛴 행: {audit.scan.unusable_rows:,}개")
    lines.append(f"- 대상 사업연도: {', '.join(str(y) for y in audit.years) or '전체'}")
    lines.append("")

    lines.append("## 1. 판정")
    lines.append("")
    lines.append(f"**{verdict}** — {reason}")
    lines.append("")
    lines.append(
        "> 판정은 **고친 코드(fixed) 기준**입니다. PR #12 보고의 126건은 옛 코드(legacy) "
        "측정이며 §3에서 원인을 귀속합니다."
    )
    lines.append("")

    lines.append("## 2. 요약")
    lines.append("")
    lines.extend(
        _table(
            ["항목", "legacy(고치기 전)", "fixed(고친 코드)"],
            [
                ["비교 가능(법인·사업연도)", f"{comparable:,}", f"{comparable:,}"],
                ["TTM 불일치", f"{len(legacy_rows):,}", f"{len(fixed_rows):,}"],
                ["불일치 비율", _fmt_share(legacy_ratio), _fmt_share(fixed_ratio)],
                ["결함 클래스(P1·P3·P4)", f"{audit.defects(legacy_rows):,}",
                 f"{audit.defects(fixed_rows):,}"],
                ["미분류(U)", f"{audit.class_counts(legacy_rows)[U]:,}",
                 f"{audit.class_counts(fixed_rows)[U]:,}"],
            ],
        )
    )
    lines.append("")

    lines.append("## 3. 사업연도별")
    lines.append("")
    lines.extend(
        _table(
            ["사업연도", "비교 가능", "legacy 불일치", "legacy 비율", "fixed 불일치", "fixed 비율"],
            [
                [row["bsns_year"], f"{row['comparable']:,}", f"{row['legacy_mismatch']:,}",
                 _fmt_share(row["legacy_ratio"]), f"{row['fixed_mismatch']:,}",
                 _fmt_share(row["fixed_ratio"])]
                for row in audit.by_year()
            ],
        )
    )
    lines.append("")

    def class_table(rows: Sequence[AuditRow], title: str) -> None:
        counts = audit.class_counts(rows)
        total = sum(counts.values())
        lines.append(f"## {title}")
        lines.append("")
        lines.extend(
            _table(
                ["코드", "의미", "건수", "비중"],
                [
                    [f"`{code}`", CLASS_LABELS[code], f"{counts[code]:,}",
                     _fmt_share(counts[code] / total if total else None)]
                    for code in A_CLASSES
                ],
            )
        )
        lines.append("")

    class_table(legacy_rows, "4. PR #12의 126건(legacy) 원인 귀속")
    class_table(fixed_rows, "5. 고친 코드(fixed) 기준 남은 불일치")

    lines.append("## 6. 불일치 크기 분포")
    lines.append("")
    lines.extend(
        _table(
            ["구간", "legacy", "fixed"],
            [
                [label, f"{audit.size_bands(legacy_rows)[label]:,}",
                 f"{audit.size_bands(fixed_rows)[label]:,}"]
                for label, _, _ in SIZE_BANDS
            ],
        )
    )
    lines.append("")

    lines.append("## 7. 불일치로 안 잡히는 결함과 부수 지표")
    lines.append("")
    lines.extend(
        _table(
            ["지표", "값", "문턱(무극이 §4.2)"],
            [
                ["매출 계정 유효(P2)", _fmt_share(metrics["rev_account_valid"]), "= 100% (Pass)"],
                ["매출 계정 동질성", _fmt_share(metrics["rev_account_homogeneity"]), "≥ 99.5%"],
                ["P2 건수(계정 혼재)", f"{metrics['p2_count']:,}", "—"],
                ["기간 매핑 결함(P5) 비율", _fmt_share(metrics["p5_ratio"]), "0건 (Pass)"],
                ["fs 단일 기준(R3)", _fmt_share(metrics["r3_ratio"]), "≥ 99.5%"],
                ["분모 무결성", _fmt_share(metrics["denominator_share"]), "≥ 85%"],
                ["단위 배율 P3a(값 배율)", f"{metrics['p3a_count']:,}", "결함 — FAIL 대상"],
                ["단위 배율 P3b(메타만 혼재)", f"{metrics['p3b_count']:,}", "KEEP_FLAGGED — FAIL 대상 아님"],
                ["전년도 행 부재(PRIOR_YEAR_ABSENT, 불일치 건)", f"{metrics['prior_year_absent']:,}", "—"],
                ["전년도 행 부재(비교 가능 표본)", f"{metrics['prior_year_absent_samples']:,}", "—"],
                ["영업이익 TTM 불일치(R7)",
                 f"{metrics['op_ttm']['mismatch']:,}/{metrics['op_ttm']['checked']:,}",
                 "—"],
                ["부호 파싱(P4)", "검출 불가", "원문 문자열 미보존"],
                ["TTM_SCOPE 라벨", "감사 산출물 100%", "엔진 산출물 미측정(C6)"],
            ],
        )
    )
    lines.append("")
    lines.append(f"- P4: {metrics['p4_note']}")
    lines.append(f"- TTM_SCOPE: {metrics['ttm_scope_note']}")
    lines.append("")

    lines.append("## 8. 0단계 — `thstrm_add_amount` 존재율 (매출 행)")
    lines.append("")
    lines.extend(
        _table(
            ["보고서", "시장", "매출 행", "add 있음", "비율"],
            [
                [REPORT_LABEL.get(code, code), market, f"{revenue:,}", f"{add:,}",
                 _fmt_share(add / revenue if revenue else None)]
                for (code, market), (_, revenue, add) in audit.scan.add_existence
            ],
        )
    )
    lines.append("")
    lines.append(
        "> add가 있는 행은 그 보고서가 단일분기(3개월)와 누적을 함께 준 경우입니다. "
        "126건은 이 행이 최소 하나 있어야 만들어질 수 있습니다(차감 전용은 검산이 항등)."
    )
    lines.append("")

    lines.append("## 9. S0 — 하네스 대조")
    lines.append("")
    if audit.harness_rows:
        s0 = sum(1 for row in audit.rows if row.finding.code == S0)
        lines.append(
            f"- 하네스 행 {audit.harness_rows:,}개(`{audit.harness_path}`)와 대조했습니다. "
            f"`S0` {s0:,}건."
        )
    else:
        lines.append(
            "- **미측정** — `--harness-csv`(ticker/corp_code, bsns_year, ratio)를 주면 "
            "점점 하네스의 126건과 정본 재현을 대조합니다. 주지 않으면 `S0`가 미측정으로 남아, "
            "다른 사유가 없더라도 판정은 HOLD입니다."
        )
    lines.append("")

    lines.append("## 10. 검산 제외 사유")
    lines.append("")
    incomparable = audit.incomparable()
    if incomparable:
        lines.extend(
            _table(
                ["사유", "의미", "건수"],
                [[f"`{code}`", INCOMPARABLE_LABELS.get(code, code), f"{count:,}"]
                 for code, count in sorted(incomparable.items(), key=lambda kv: -kv[1])],
            )
        )
    else:
        lines.append("없음 — 모든 법인·사업연도가 검산 조건을 채웠습니다.")
    lines.append("")

    lines.append("## 11. 손상·미수집 파티션")
    lines.append("")
    if audit.scan.damaged:
        for item in audit.scan.damaged[:50]:
            lines.append(f"- `{item}`")
        if len(audit.scan.damaged) > 50:
            lines.append(f"- … 외 {len(audit.scan.damaged) - 50:,}개")
    else:
        lines.append(
            f"없음 — 읽은 파티션 {audit.scan.partitions:,}개의 매니페스트 해시가 전부 일치했습니다."
        )
    lines.append("")

    lines.append("## 12. 표본")
    lines.append("")
    for code in A_CLASSES:
        subset = [row for row in legacy_rows if row.finding.code == code]
        if not subset:
            continue
        lines.append(f"### legacy `{code}` — {CLASS_LABELS[code]} ({len(subset):,}건)")
        lines.append("")
        for row in subset[:samples]:
            lines.append(f"- {_case_line(row)}")
            if row.finding.evidence:
                lines.append(f"  - {row.finding.sub_reason}: {row.finding.evidence}")
            lines.append(f"  - 값 처리 제안: `{row.finding.value_policy}`")
        if len(subset) > samples:
            lines.append(f"- … 외 {len(subset) - samples:,}건 (CSV·JSON에 전부 있음)")
        lines.append("")

    lines.append("## 13. 방법과 한계")
    lines.append("")
    lines.append("- 판정식·분류 순서는 무극이 설계 §3.2·§4.3 그대로입니다: "
                 "`S0` → `P1` → `P3a` → `P3b` → `R2` → `R1` → `U` "
                 "(v2에서 `P3` 가 값 배율 `P3a` 와 메타 혼재 `P3b` 로 나뉘었다).")
    lines.append("- `ttm-audit-v2`(Patch A): A1 분기 잔차(`residual_1..4`) · A2 `R1` 계정 정합"
                 "(`ACCOUNT_SWITCH` 는 비교에서 건넌다) · A3 `P3a`(값 배율, 결함)/`P3b`(메타만 혼재, "
                 "`KEEP_FLAGGED` — FAIL 대상 아님) · A4 전년도 적재(`PRIOR_YEAR_ABSENT`).")
    lines.append("- `ttm-audit-v1` 과의 차이는 §14의 이동표로 함께 냅니다 — 문턱(0.5%)은 바꾸지 않았습니다.")
    lines.append("- `legacy`는 고치기 전 `single()`(연간 행의 당기 금액을 4분기로 씀)을 재현한 값입니다. "
                 "PR #12 보고의 126건이 이 측정이며, `fixed`가 고친 코드의 재측정값입니다.")
    lines.append("- 비교 조건: CFS 우선(없으면 OFS), 연간+4분기, **반기·3분기의 직접 분기 금액이 최소 하나**. "
                 "차감만으로 만든 사슬은 Σ4분기 = 연간이 대수적으로 성립해 제외합니다.")
    lines.append("- `P4`(부호 파싱)는 금액 원문 문자열이 저장돼 있지 않아 **과거 행에서 검출할 수 없습니다**. "
                 "파서는 고쳤으므로 재수집분부터 유효합니다.")
    lines.append("- `P2`·`P5`·`R3`는 불일치 비율로는 0으로 숨는 결함이라 §7에서 따로 셉니다.")
    lines.append("- 결산월을 12월로 가정한 표시(`ACC_MT_ASSUMED`)는 파티션에 저장되지 않습니다. "
                 "그래서 `P5`는 분기 간격과 기대 결산일로만 잡히고, 6월 결산을 12월로 저장한 경우는 "
                 "잡히지 않을 수 있습니다.")
    lines.append("- 선행 조건 C1(재무 as-of)·C2(롤링 TTM·영업이익 검산)는 `dart_fin`에서 구현했고 "
                 "이 감사가 그 값을 씁니다. C4(상폐 6창)·C5(상폐 처리)·C6(store→8필드 로더)는 "
                 "이 감사의 범위가 아닙니다.")
    lines.append("- 값 처리(`value_policy`)는 **제안**입니다. 진단은 어떤 값도 바꾸지 않습니다.")
    lines.append(f"- 재현: `python3 -m data.ttm_diagnose --root \"{audit.store_root}\" "
                 f"--tolerance {audit.tolerance:g}"
                 + (f" --years {','.join(str(y) for y in audit.years)}" if audit.years else "")
                 + "`")
    lines.append("")

    # -- 14. v1 대비 클래스 이동표 --------------------------------------
    lines.append("## 14. v1 대비 클래스 이동표")
    lines.append("")
    diff = audit.class_diff()
    if diff is None:
        lines.append(
            "- v1 케이스 CSV(`--v1-csv <ttm-audit-v1.csv>`)를 주지 않아 자리만 열어 둡니다. "
            "주면 같은 입력의 v1 클래스와 v2 클래스를 대조해 이동표를 채웁니다."
        )
        lines.append("")
        lines.extend(
            _table(
                ["v1 \\ v2", *[f"`{code}`" for code in A_CLASSES], "해소(RESOLVED)", "계"],
                [["v1 클래스 (예: `P3`·`R1`·`U`)", "", "", "", "", "", "", "", "", ""]],
            )
        )
    else:
        matrix = diff["matrix"]  # type: ignore[index]
        resolved_by = diff["resolved_by_class"]  # type: ignore[index]
        v1_codes = sorted(set(matrix) - {"NEW"})
        if "NEW" in matrix:
            v1_codes.append("NEW")
        rows_out = []
        for before in v1_codes:
            cells = matrix[before]
            row_cells = [f"`{before}`"] + [f"{cells.get(code, 0):,}" for code in A_CLASSES]
            resolved = resolved_by.get(before, 0)
            total = sum(cells.values()) + resolved
            row_cells += [f"{resolved:,}", f"{total:,}"]
            rows_out.append(row_cells)
        lines.extend(
            _table(
                ["v1 \\ v2", *[f"`{code}`" for code in A_CLASSES], "해소(RESOLVED)", "계"],
                rows_out,
            )
        )
        lines.append("")
        lines.append(
            f"- v1 {diff['v1_rows']:,}건 · v2 {diff['v2_rows']:,}건 · 클래스 이동 "
            f"{diff['moved_count']:,}건 · 해소 {diff['resolved_count']:,}건"
        )
    lines.append("")
    return "\n".join(lines)


def render_json(audit: Audit) -> str:
    return json.dumps(audit.payload(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"


CSV_HEADER: Tuple[str, ...] = (
    "ticker", "corp_code", "market", "fs_div", "bsns_year",
    *[f"fiscal_end_{i}" for i in range(1, 5)],
    *[f"reprt_code_{i}" for i in range(1, 5)],
    *[f"rcept_no_{i}" for i in range(1, 5)],
    *[f"rcept_dt_{i}" for i in range(1, 5)],
    *[f"account_nm_{i}" for i in range(1, 5)],
    *[f"account_id_{i}" for i in range(1, 5)],
    *[f"unit_mult_{i}" for i in range(1, 5)],
    *[f"thstrm_amount_{i}" for i in range(1, 5)],
    *[f"thstrm_add_amount_{i}" for i in range(1, 5)],
    *[f"single_{i}" for i in range(1, 5)],
    "annual", "delta", "mismatch_ratio", "class_code", "sub_reason", "evidence",
    "rules_version", "as_of",
    # -- 감사용 추가 열(무극이 고정 열 뒤에 붙인다) --
    "legacy_delta", "legacy_mismatch_ratio", "detected_by", "value_policy",
    # -- v2 추가 열(Patch A) — 기존 열 순서·의미 불변 --
    "residual_1", "residual_2", "residual_3", "residual_4",
    "account_switches", "prior_year_absent",
)


def _csv_row(row: AuditRow, as_of: str) -> List[str]:
    sample = row.sample
    cells = [sample.ticker, sample.corp_code, sample.market, sample.fs_div, str(sample.bsns_year)]
    quarters = list(sample.quarters) + [None] * (4 - len(sample.quarters))
    for attribute in ("fiscal_end", "code", "rcept_no", "rcept_dt", "account_nm",
                      "account_id", "unit_mult", "thstrm_amount", "thstrm_add_amount", "single"):
        for quarter in quarters:
            if quarter is None:
                cells.append("")
                continue
            value = getattr(quarter, attribute)
            if value is None:
                cells.append("")
            elif isinstance(value, float):
                cells.append(f"{value:.4f}")
            else:
                cells.append(str(value))
    cells.extend([
        f"{sample.annual:.4f}",
        f"{row.delta:.4f}",
        _ratio_text(sample.fixed_ratio),
        row.finding.code,
        row.finding.sub_reason,
        row.finding.evidence,
        RULES_VERSION,
        as_of,
        f"{sample.legacy_value - sample.annual:.4f}",
        _ratio_text(sample.legacy_ratio),
        row.finding.detected_by,
        row.finding.value_policy,
    ])
    cells.extend(
        "" if value is None else f"{value:.4f}" for value in row.residuals()
    )
    cells.extend([
        "; ".join(row.finding.account_switches),
        "true" if row.prior_year_absent else "false",
    ])
    return cells


def render_csv(audit: Audit) -> str:
    """무극이 §3.2 고정 열 + 감사용 추가 열. 같은 입력이면 같은 바이트."""

    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(list(CSV_HEADER))
    for row in audit.rows:
        writer.writerow(_csv_row(row, audit.as_of))
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _split_list(text: Optional[str]) -> Optional[Tuple[str, ...]]:
    if text is None:
        return None
    items = tuple(part.strip() for part in text.split(",") if part.strip())
    return items or None


def _parse_years(text: Optional[str]) -> Optional[Tuple[int, ...]]:
    items = _split_list(text)
    if items is None:
        return None
    try:
        return tuple(int(item) for item in items)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"--years는 쉼표로 구분한 연도다: {text!r}") from exc


def load_harness(path: str) -> Dict[Tuple[str, int], float]:
    """하네스 CSV ``(ticker|corp_code, bsns_year, ratio)`` → 비교용 사전.

    점점의 측정 스크립트가 낸 (법인, 연도)별 불일치 비율이다. 헤더가 있으면 건너뛴다.
    """

    table: Dict[Tuple[str, int], float] = {}
    text = Path(path).read_text(encoding="utf-8-sig")
    for line in text.splitlines():
        parts = [cell.strip() for cell in line.split(",")]
        if len(parts) < 3:
            continue
        try:
            year = int(parts[1])
            ratio = float(parts[2])
        except ValueError:
            continue        # 헤더·메모 줄
        table[(parts[0], year)] = ratio
    return table


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m data.ttm_diagnose",
        description="저장된 dart_fin_* 파티션만 읽어 TTM 불일치를 전수 분류하고 판정한다(HTTP 0회).",
    )
    parser.add_argument("--root", default=None, help="저장 루트 (기본 kr-alpha-finder/data/_store)")
    parser.add_argument("--markets", default="KOSPI,KOSDAQ", help="쉼표 구분 시장. 'all'이면 전부")
    parser.add_argument("--years", default=None, help="쉼표 구분 사업연도 (기본 전체)")
    parser.add_argument(
        "--with-prior-year",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="--years 각 연도의 전년도를 함께 적재한다(기본 켬 — 전기 비교·R1 증거용). "
             "--no-with-prior-year 로 끈다",
    )
    parser.add_argument("--v1-csv", default=None,
                        help="v1 케이스 CSV(ttm-audit-v1.csv) — 주면 v1→v2 클래스 이동표를 채운다")
    parser.add_argument("--tolerance", type=float, default=TTM_TOLERANCE,
                        help=f"불일치 문턱 (기본 {TTM_TOLERANCE:g})")
    parser.add_argument("--harness-csv", default=None,
                        help="점점 하네스의 (ticker|corp_code, bsns_year, ratio) CSV — S0 대조")
    parser.add_argument("--samples", type=int, default=5, help="클래스별 표본 수 (기본 5)")
    parser.add_argument("--out-dir", default=None,
                        help="디렉터리를 주면 ttm-audit-<as_of>.md/.json/.csv 를 쓴다")
    parser.add_argument("--md", default=None, help="마크다운 출력 경로 (기본 표준출력)")
    parser.add_argument("--json", default=None, help="JSON 출력 경로 (기본 쓰지 않음)")
    parser.add_argument("--csv", default=None, help="케이스 CSV 출력 경로 (기본 쓰지 않음)")
    parser.add_argument("--as-of", default=None, help="감사 기준일 YYYY-MM-DD (기본 오늘 KST)")
    parser.add_argument("--quiet", action="store_true", help="표준출력에 리포트를 찍지 않는다")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    root = Path(args.root) if args.root else Path(__file__).resolve().parent / "_store"
    if not root.exists():
        print(f"저장 루트가 없다: {root}", file=sys.stderr)
        return 2
    if args.tolerance <= 0:
        print(f"문턱은 0보다 커야 한다: {args.tolerance}", file=sys.stderr)
        return 2

    markets = _split_list(args.markets)
    if markets is not None and set(markets) & {"all", "*"}:
        markets = None
    try:
        years = _parse_years(args.years)
    except argparse.ArgumentTypeError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    harness: Dict[Tuple[str, int], float] = {}
    if args.harness_csv:
        try:
            harness = load_harness(args.harness_csv)
        except OSError as exc:
            print(f"하네스 CSV를 읽지 못했다: {exc}", file=sys.stderr)
            return 2

    v1_classes: Dict[Tuple[str, int], str] = {}
    if args.v1_csv:
        try:
            v1_classes = load_v1_classes(args.v1_csv)
        except OSError as exc:
            print(f"v1 케이스 CSV를 읽지 못했다: {exc}", file=sys.stderr)
            return 2

    store = SnapshotStore(root)
    groups, market_by_corp, scan, unfiltered = scan_store(
        store, markets=markets, years=years, with_prior_year=bool(args.with_prior_year)
    )
    if scan.partitions == 0:
        print(
            f"저장된 dart_fin 파티션이 없다: {root} "
            f"(데이터셋 {', '.join(REPRT_DATASETS)} · 시장 {','.join(markets or ['전체'])})",
            file=sys.stderr,
        )
        return 2

    as_of = args.as_of or datetime.now(KST).date().isoformat()
    samples = build_samples(groups, market_by_corp, unfiltered, years=years)
    rows = audit_samples(
        samples, groups=groups, tolerance=float(args.tolerance),
        harness=harness or None, harness_path=args.harness_csv or "",
    )
    audit = Audit(
        as_of=as_of,
        tolerance=float(args.tolerance),
        store_root=str(root),
        markets=tuple(sorted(scan.markets)),
        years=tuple(sorted(years)) if years else tuple(sorted({s.bsns_year for s in samples})),
        scan=scan,
        samples=tuple(samples),
        rows=rows,
        group_rows=groups,
        harness_rows=len(harness),
        harness_path=args.harness_csv or "",
        v1_classes=v1_classes,
    )

    markdown = render_markdown(audit, samples=max(0, int(args.samples)))
    payload = render_json(audit)
    csv_text = render_csv(audit)

    md_path: Optional[Path] = Path(args.md) if args.md else None
    json_path: Optional[Path] = Path(args.json) if args.json else None
    csv_path: Optional[Path] = Path(args.csv) if args.csv else None
    if args.out_dir:
        out_dir = Path(args.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        md_path = md_path or out_dir / f"ttm-audit-{as_of}.md"
        json_path = json_path or out_dir / f"ttm-audit-{as_of}.json"
        csv_path = csv_path or out_dir / f"ttm-audit-{as_of}.csv"

    for path, text in ((md_path, markdown), (json_path, payload), (csv_path, csv_text)):
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    if not args.quiet and md_path is None:
        sys.stdout.write(markdown)
    if md_path is not None or json_path is not None or csv_path is not None:
        verdict, reason = audit.verdict()
        print(
            f"판정 {verdict} — {reason} · 비교 가능 {len(audit.comparable):,}건 · "
            f"legacy 불일치 {len(audit.legacy_mismatches):,}건 · "
            f"fixed 불일치 {len(audit.fixed_mismatches):,}건"
            + (f" · md {md_path}" if md_path else "")
            + (f" · csv {csv_path}" if csv_path else ""),
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
