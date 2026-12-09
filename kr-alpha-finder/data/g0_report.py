#!/usr/bin/env python3
"""G0-2단계 판정·검증 리포트 헬퍼 — **하드코딩 수치 금지**.

AF-G0 2순위 구현(무극이 설계 §7 · 통합 판정 §4). 이 모듈은 리포트를 쓰는 도구지
리포트가 아니다. 규칙은 하나다.

* 값은 **측정 기록**(``Measurement``)으로만 들어온다. ``MEASURED``는 값·출처가
  모두 있어야 하고, ``NOT_RUN``/``NO_DATA``는 **값을 가질 수 없다**(``G0ReportError``).
  그래서 "실행하지 않은 것을 실행했다고 쓰는" 문장이 만들어지지 않는다.
* 실측하지 않은 항목은 ``미실행(NOT_RUN)`` 또는 ``데이터 없음(NO_DATA)``으로
  출력한다. 추정치를 괄호로 붙이지 않는다.
* G0 판정문은 측정에서 계산한다. ``#5``는 커버리지가 측정되어 0.80 이상일 때만
  "닫힘"이고, ``#1``·``#6``은 이 단계에서 변하지 않으므로 **G0는 미통과**다.

    python3 -m data.g0_report --measurements measurements.json --out - 

측정 JSON 형식::

    {"as_of": "2026-12-08",
     "measurements": [
       {"key": "delisted_coverage_af", "value": 0.81, "source": "batch_journal 6창"},
       {"key": "sector_stale_ratio", "status": "NOT_RUN"}
     ]}
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

try:  # 패키지로 쓸 때
    from .dart_ledger import DateQuality, date_quality
    from .delisted import COVERAGE_DENOMINATOR, COVERAGE_MIN, required_delisted_count
    from .krx_calendar import KST
    from .store import SnapshotStore, StoreError
except ImportError:  # pragma: no cover - `python3 data/g0_report.py`
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from data.dart_ledger import DateQuality, date_quality  # type: ignore[no-redef]
    from data.delisted import (  # type: ignore[no-redef]
        COVERAGE_DENOMINATOR,
        COVERAGE_MIN,
        required_delisted_count,
    )
    from data.krx_calendar import KST  # type: ignore[no-redef]
    from data.store import SnapshotStore, StoreError  # type: ignore[no-redef]


MEASURED = "MEASURED"
NOT_RUN = "NOT_RUN"
NO_DATA = "NO_DATA"
STATUSES: Tuple[str, ...] = (MEASURED, NOT_RUN, NO_DATA)

STATUS_LABEL: Mapping[str, str] = {MEASURED: "측정", NOT_RUN: "미실행", NO_DATA: "데이터 없음"}


class G0ReportError(ValueError):
    """측정 기록이 계약을 어겼다 — 값이 없는데 측정으로 표기했거나 그 반대."""


@dataclass(frozen=True)
class Measurement:
    """측정 한 건. ``MEASURED``가 아니면 값을 가질 수 없다."""

    key: str
    label: str
    status: str = NOT_RUN
    value: Optional[float] = None
    unit: str = ""
    threshold: str = ""
    source: str = ""
    note: str = ""

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise G0ReportError(f"status는 {STATUSES} 중 하나다: {self.status!r}")
        if self.status == MEASURED:
            if self.value is None:
                raise G0ReportError(f"{self.key}: MEASURED인데 값이 없다")
            if not self.source.strip():
                raise G0ReportError(f"{self.key}: MEASURED인데 출처(source)가 없다")
        elif self.value is not None:
            raise G0ReportError(
                f"{self.key}: {self.status}인데 값({self.value})이 있다 — 측정하지 않은 값은 쓰지 않는다"
            )

    def render_value(self) -> str:
        if self.status != MEASURED:
            return STATUS_LABEL[self.status]
        value = self.value  # type: ignore[assignment]
        if self.unit == "%":
            return f"{value * 100:.1f}%"
        if self.unit == "count":
            return f"{int(value):,}건"
        if self.unit == "ratio":
            return f"{value:.4f}"
        if self.unit == "days":
            return f"{int(value)}일"
        if self.unit:
            return f"{value:,.4f} {self.unit}"
        return f"{value:,.4f}"

    def payload(self) -> dict:
        return {
            "key": self.key,
            "label": self.label,
            "status": self.status,
            "value": self.value,
            "unit": self.unit,
            "threshold": self.threshold,
            "source": self.source,
            "note": self.note,
        }


#: 2순위 완료 판정 항목(설계 §6 A-3~C-2 · §9). 라벨은 리포트에 그대로 쓴다.
STAGE2_ITEMS: Tuple[Tuple[str, str, str, str], ...] = (
    ("b2_first_batch_parse_rate", "b2 첫 배치 파싱 성공률", "%", "≥ 70%"),
    ("contract_cancel_deduction", "계약 해지 차감·중복 집계 검증", "bool", "해지 차감 검증"),
    ("ttm_mismatch_ratio", "TTM 검산 불일치 비율", "%", "≤ 0.5%"),
    ("sector_map_coverage", "sector_map_v1 매핑 커버리지", "%", "≥ 95%"),
    ("sector_stale_ratio", "SECTOR_STALE_RATIO", "%", "병기(문턱 없음)"),
    ("sector_unknown_count", "SECTOR_UNKNOWN 건수", "count", "병기(문턱 없음)"),
    ("delisted_coverage_af", "폐지 커버리지 coverage_AF", "%", "≥ 80%"),
    ("delisted_batch_journal", "batch_journal 창 수", "count", "6창"),
    ("filing_rerun_http_calls", "공시 원장 재실행 HTTP 호출", "count", "0회"),
    ("facts_unparsed_count", "fact 파싱 실패(UNPARSED) 건수", "count", "병기"),
    # -- 접수일 데이터 품질 (2026-12-09 점점 중단 보고 후속) ------------------
    ("rcept_date_mismatch_count", "공시 접수일 불일치(DATE_MISMATCH) 건수", "count", "병기(문턱 없음)"),
    ("rcept_date_mismatch_ratio", "공시 접수일 불일치 비율", "%", "병기(문턱 없음)"),
    ("rcept_date_mismatch_max_days", "접수일 최대 차이", "days", "병기(문턱 없음)"),
    ("unresolved_date_count", "판정 불가(UNRESOLVED_DATE) 건수", "count", "0건이어야 완료"),
)

#: 무극이 §9의 잔여 실측 12건 — 이 단계에서 상태를 **확정**해야 하는 목록.
OPEN_ITEMS: Tuple[Tuple[str, str], ...] = (
    ("fnlttMultiAcnt_delisted_included", "fnlttMultiAcnt가 폐지 종목을 포함하는가"),
    ("sector_table_variance", "사업보고서 업종 표 형식 편차(20개사)"),
    ("codes_317_vs_4254", "317 vs 4,254의 관계"),
    ("universe_unmapped_ratio", "유니버스 내 미조인 비율"),
    ("event_document_calls", "이벤트 원문 총 콜 수"),
    ("krx_sector_codes", "KRX 업종 대분류 코드 목록 확보"),
    ("delisting_return", "delisting_return(정리매매 손실)"),
    ("pblntf_ty_coverage", "pblntf_ty 4종으로 b2 대상이 모두 잡히는가"),
    ("rm_value_set", "rm 값 집합(정·철 외)"),
    ("amount_unit", "계약금액 amount 단위(원/백만원)"),
    ("no_segment_ratio", "부문 매출 표가 없는 기업 비율"),
    ("delisted_filing_lag", "폐지 종목 사업보고서 접수 지연·누락"),
)


@dataclass
class G0Stage2Report:
    as_of: date
    measurements: Dict[str, Measurement] = field(default_factory=dict)
    open_items: Dict[str, Measurement] = field(default_factory=dict)
    denominator: int = COVERAGE_DENOMINATOR

    # -- 생성 -----------------------------------------------------------
    @classmethod
    def empty(cls, *, as_of: Optional[date] = None, denominator: int = COVERAGE_DENOMINATOR) -> "G0Stage2Report":
        report = cls(as_of=as_of or datetime.now(KST).date(), denominator=denominator)
        for key, label, unit, threshold in STAGE2_ITEMS:
            report.measurements[key] = Measurement(key, label, NOT_RUN, unit=unit, threshold=threshold)
        for key, label in OPEN_ITEMS:
            report.open_items[key] = Measurement(key, label, NOT_RUN)
        return report

    @classmethod
    def from_payload(cls, payload: Mapping[str, object]) -> "G0Stage2Report":
        as_of_raw = payload.get("as_of")
        as_of = date.fromisoformat(str(as_of_raw)) if as_of_raw else datetime.now(KST).date()
        report = cls.empty(as_of=as_of, denominator=int(payload.get("denominator", COVERAGE_DENOMINATOR)))  # type: ignore[arg-type]
        for item in payload.get("measurements", []) or []:  # type: ignore[union-attr]
            if not isinstance(item, Mapping):
                continue
            key = str(item.get("key", "")).strip()
            if not key:
                raise G0ReportError("측정 항목에 key가 없다")
            known = report.measurements.get(key) or report.open_items.get(key)
            label = str(item.get("label") or (known.label if known else key))
            unit = str(item.get("unit") or (known.unit if known else ""))
            threshold = str(item.get("threshold") or (known.threshold if known else ""))
            status = str(item.get("status", MEASURED if item.get("value") is not None else NOT_RUN))
            value = item.get("value")
            measurement = Measurement(
                key=key, label=label, status=status,
                value=None if value is None else float(value),  # type: ignore[arg-type]
                unit=unit, threshold=threshold,
                source=str(item.get("source", "")),
                note=str(item.get("note", "")),
            )
            if key in report.open_items:
                report.open_items[key] = measurement
            else:
                report.measurements[key] = measurement
        quality = payload.get("filing_date_quality")
        if isinstance(quality, Mapping):
            report.apply_filing_date_quality(quality)
        return report

    # -- 판정 -----------------------------------------------------------
    def get(self, key: str) -> Measurement:
        if key in self.measurements:
            return self.measurements[key]
        return self.open_items[key]

    def measured(self, key: str) -> Optional[float]:
        item = self.get(key)
        return item.value if item.status == MEASURED else None

    def apply_filing_date_quality(self, quality: Mapping[str, object], *, source: str = "") -> None:
        """접수일 품질 집계를 측정 기록으로 올린다(값이 없으면 미실행으로 둔다).

        ``quality``는 ``total``·``mismatch``·``unresolved``·``max_diff_days``를
        가진 매핑이다(``dart_ledger.DateQuality.as_meta``와 같은 값).
        """

        def number(key: str) -> Optional[float]:
            raw = quality.get(key)
            if raw is None or str(raw).strip() == "":
                return None
            try:
                return float(str(raw))
            except ValueError:
                raise G0ReportError(f"접수일 품질의 {key}가 숫자가 아니다: {raw!r}")

        total = number("total") or number("filing_total") or 0.0
        mismatch = number("mismatch") or number("rcept_date_mismatch") or 0.0
        unresolved = number("unresolved") or number("unresolved_date") or 0.0
        max_days = number("max_diff_days")
        if max_days is None:
            max_days = number("rcept_date_max_diff_days") or 0.0
        label = str(source or quality.get("source") or f"dart_filing {int(total):,}행")
        ratio = mismatch / total if total else 0.0
        values = {
            "rcept_date_mismatch_count": (mismatch, "count"),
            "rcept_date_mismatch_ratio": (ratio, "%"),
            "rcept_date_mismatch_max_days": (max_days, "days"),
            "unresolved_date_count": (unresolved, "count"),
        }
        for key, (value, unit) in values.items():
            known = self.measurements.get(key)
            self.measurements[key] = Measurement(
                key=key,
                label=known.label if known else key,
                status=MEASURED,
                value=float(value),
                unit=known.unit if known and known.unit else unit,
                threshold=known.threshold if known else "",
                source=label,
            )

    def filing_date_quality(self) -> Dict[str, object]:
        """접수일 품질 한 줄 + 미해소로 인한 차단 여부(판정문이 그대로 쓴다)."""

        count = self.measured("rcept_date_mismatch_count")
        ratio = self.measured("rcept_date_mismatch_ratio")
        max_days = self.measured("rcept_date_mismatch_max_days")
        unresolved = self.measured("unresolved_date_count")
        parts: List[str] = []
        if count is not None:
            text = f"DATE_MISMATCH {int(count):,}건"
            if ratio is not None:
                text += f"({ratio:.1%})"
            if max_days is not None:
                text += f"·최대 {int(max_days)}일"
            parts.append(text)
        if unresolved is not None:
            if unresolved > 0:
                parts.append(f"UNRESOLVED_DATE {int(unresolved):,}건 — 배치 미완료(임의 통과 없음)")
            else:
                parts.append("UNRESOLVED_DATE 0건")
        if not parts:
            line = "미측정 — 접수일 불일치·판정 불가를 아직 재지 않았다"
        else:
            line = " · ".join(parts)
        return {"line": line, "blocked": bool(unresolved)}

    def delisted_coverage(self) -> Optional[float]:
        return self.measured("delisted_coverage_af")

    def g0_verdict(self) -> Dict[str, object]:
        """측정에서 계산한 G0 상태. 측정이 없으면 "미측정"이다."""

        coverage = self.delisted_coverage()
        target = required_delisted_count(self.denominator)
        if coverage is None:
            hash5 = "미측정 — 폐지 커버리지가 아직 재지 않았다"
        elif coverage >= COVERAGE_MIN:
            hash5 = f"닫힘 — coverage_AF {coverage:.1%} ≥ {COVERAGE_MIN:.0%}(목표 {target}종목)"
        else:
            hash5 = f"미달 — coverage_AF {coverage:.1%} < {COVERAGE_MIN:.0%}"
        quality = self.filing_date_quality()
        reason = "#1(2021-03 이전 PIT 일봉)·#6(관리종목·감사의견 이력)이 남아 있다"
        if quality["blocked"]:
            reason += f" · {quality['line']}"
        return {
            "g0_passed": False,
            "reason": reason,
            "hash4": "조건부 통과 유지 — 연 1회 갱신(SECTOR_LOOKAHEAD)·STALE_RATIO 병기",
            "hash5": hash5,
            "ranking_label": "PROVISIONAL",
            "data_quality": quality["line"],
            "data_quality_blocked": quality["blocked"],
        }

    # -- 출력 -----------------------------------------------------------
    def render_markdown(self) -> List[str]:
        lines: List[str] = []
        lines.append("# AF-G0 2단계 판정·검증 리포트")
        lines.append("")
        lines.append(
            f"> 자동 생성: `data/g0_report.py` · 기준일 {self.as_of.isoformat()} · "
            "측정하지 않은 항목은 **미실행/데이터 없음**으로 표기한다(값을 지어내지 않는다)."
        )
        lines.append("")
        lines.append("## 1. 2순위 완료 판정 항목")
        lines.append("")
        lines.append("| # | 항목 | 값 | 문턱 | 상태 | 출처 |")
        lines.append("|---:|---|---:|---|---|---|")
        for index, (key, label, _unit, threshold) in enumerate(STAGE2_ITEMS, start=1):
            item = self.measurements[key]
            lines.append(
                f"| {index} | {label} | {item.render_value()} | {threshold or item.threshold} | "
                f"{STATUS_LABEL[item.status]} | {item.source or '—'} |"
            )
        lines.append("")
        lines.append("## 2. 잔여 실측 12건")
        lines.append("")
        lines.append("| # | 항목 | 상태 | 출처·비고 |")
        lines.append("|---:|---|---|---|")
        for index, (key, label) in enumerate(OPEN_ITEMS, start=1):
            item = self.open_items[key]
            detail = item.note or item.source or "—"
            lines.append(f"| {index} | {label} | {STATUS_LABEL[item.status]} | {detail} |")
        lines.append("")
        verdict = self.g0_verdict()
        lines.append("## 3. G0 판정")
        lines.append("")
        lines.append(f"- **G0 통과 여부**: {'통과' if verdict['g0_passed'] else '미통과'}")
        lines.append(f"- 이유: {verdict['reason']}")
        lines.append(f"- #4 업종: {verdict['hash4']}")
        lines.append(f"- #5 폐지: {verdict['hash5']}")
        lines.append(f"- 공시 접수일 품질: {verdict['data_quality']}")
        if verdict["data_quality_blocked"]:
            lines.append(
                "- **판정 불가(UNRESOLVED_DATE)가 남아 있어 이 배치는 완료로 보지 않는다** "
                "— 게이트 임의 통과 없음."
            )
        lines.append(f"- 이 문서로 산출되는 모든 순위는 **{verdict['ranking_label']}** 이다.")
        lines.append("")
        missing = [item.label for item in self.measurements.values() if item.status != MEASURED]
        if missing:
            lines.append("## 4. 이 리포트로 확정되지 않은 것")
            lines.append("")
            for label in missing:
                lines.append(f"- {label}: 미측정(실행하지 않았다)")
            lines.append("")
        return lines


def load_measurements(path: "str | Path") -> G0Stage2Report:
    file = Path(path)
    payload = json.loads(file.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise G0ReportError("측정 파일 최상위가 객체가 아니다")
    return G0Stage2Report.from_payload(payload)


def _dataset_markets(store: SnapshotStore, dataset: str) -> List[str]:
    """저장소에 실제로 있는 ``market=`` 파티션 이름(데이터가 없으면 빈 목록)."""

    base = Path(store.root) / dataset
    if not base.exists():
        return []
    return sorted(
        item.name.split("=", 1)[1]
        for item in base.iterdir()
        if item.is_dir() and item.name.startswith("market=")
    )


def filing_date_quality_from_store(store: SnapshotStore) -> Dict[str, object]:
    """저장된 ``dart_filing`` 파티션에서 접수일 품질을 센다(게이트 입력).

    ``dart_filing_unresolved``(판정 불가)는 원장 행이 아니라 따로 센다. 같은
    접수번호가 나중에 판정돼 원장에 들어오면 그 사실은 원장이 이기므로 미해소
    집계에서 **포함되지 않는다**(분리 보관 이력은 남긴다). 그래서 이 값은 **현재 상태**다.
    """

    quality = DateQuality()
    resolved = set()
    for market in _dataset_markets(store, "dart_filing"):
        for key in store.list_partitions("dart_filing", market):
            rows = store.read("dart_filing", market, key)
            quality = quality.merge(date_quality(rows))
            resolved.update(str(row.get("rcept_no", "")) for row in rows)
    unresolved = 0
    for market in _dataset_markets(store, "dart_filing_unresolved"):
        for key in store.list_partitions("dart_filing_unresolved", market):
            unresolved += sum(
                1 for row in store.read("dart_filing_unresolved", market, key)
                if str(row.get("rcept_no_raw", "")) not in resolved
            )
    payload: Dict[str, object] = dict(quality.as_meta())
    payload["unresolved"] = str(unresolved)
    payload["source"] = (
        f"dart_filing 파티션 {quality.total:,}행 · 미해소 {unresolved:,}행"
    )
    return payload


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m data.g0_report",
        description="G0 2단계 판정 리포트를 측정 기록에서 만든다(하드코딩 수치 금지).",
    )
    parser.add_argument("--measurements", default=None, help="측정 JSON 경로(없으면 전부 미실행)")
    parser.add_argument("--filing-store", default=None,
                        help="DART 저장소 루트 — 접수일 품질을 파티션에서 직접 센다")
    parser.add_argument("--out", default="-", help="출력 파일(기본 stdout)")
    parser.add_argument("--as-of", default=None, help="기준일 YYYY-MM-DD")
    parser.add_argument("--denominator", type=int, default=COVERAGE_DENOMINATOR)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.measurements:
            report = load_measurements(args.measurements)
            if args.as_of:
                report.as_of = date.fromisoformat(args.as_of)
        else:
            as_of = date.fromisoformat(args.as_of) if args.as_of else None
            report = G0Stage2Report.empty(as_of=as_of, denominator=args.denominator)
    except (G0ReportError, json.JSONDecodeError, OSError, ValueError) as exc:
        print(f"리포트 생성 실패: {exc}", file=sys.stderr)
        return 2
    if args.filing_store:
        try:
            quality = filing_date_quality_from_store(SnapshotStore(args.filing_store))
        except (StoreError, OSError, ValueError) as exc:
            print(f"DART 저장소를 읽지 못했다: {exc}", file=sys.stderr)
            return 2
        report.apply_filing_date_quality(quality)
    lines = report.render_markdown()
    text = "\n".join(lines) + "\n"
    if args.out == "-":
        sys.stdout.write(text)
    else:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
