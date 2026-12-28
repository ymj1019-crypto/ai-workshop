"""Module 14 — 리포트 생성: weekly/daily Markdown from a validated JSON payload.

The one rule that matters: **padding is a defect.** A weekly report lists at
most ten new candidates, and only those whose ``score_total`` clears the gate.
If two candidates clear it, the report says two. If none do, it says
"0종목" and the day still closes. Below-gate names are counted, not inserted.

The builder is deterministic: same payload → byte-identical Markdown, so a
report can be regenerated from the snapshot and compared by hash.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

NEW_CANDIDATE_GATE = 60.0
MAX_NEW_CANDIDATES = 10
MAX_FOCUS = 5
MAX_FOCUS_MIN = 3

#: v2 주간 리포트 규칙 버전(af-v3 배점 무변경).
REPORT_RULE_VERSION = "af-v3"
#: AF-G0 미통과 관찰 목록 모드 — 모든 결과에 PROVISIONAL 을 붙인다.
PROVISIONAL_MODE = "PROVISIONAL"
#: PROVISIONAL 리포트에 항상 붙는 문구.
ALLOCATION_NOTICE = "자본 배정·주문 입력 아님"
#: 데이터 기준일 3종(시세 · 공시 · 재무).
AS_OF_FIELDS: Tuple[str, str, str] = ("as_of_price", "as_of_disclosure", "as_of_financial")

WEEKLY_CANDIDATE_FIELDS = (
    "ticker", "name", "hypothesis", "earnings_or_orders",
    "valuation_vs_price", "risks", "score_total",
)

DAILY_SECTIONS = (
    ("new_disclosures", "신규 공시"),
    ("earnings_changes", "실적 변경"),
    ("hypothesis_breaks", "상승 가설 훼손"),
    ("industry_news", "주요 산업 뉴스"),
    ("flow_spikes", "수급 급변"),
    ("performance", "기존 추천 종목 성과"),
)


class ReportError(ValueError):
    pass


@dataclass(frozen=True)
class ReportResult:
    kind: str
    path: Path
    text: str
    warnings: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        pass


def _fmt_score(value) -> str:
    try:
        return f"{float(value):.1f}"
    except (TypeError, ValueError):
        return "-"


def _require(payload: Mapping, keys: Sequence[str], where: str) -> None:
    missing = [k for k in keys if k not in payload]
    if missing:
        raise ReportError(f"{where}: missing keys {missing}")


# ---------------------------------------------------------------------------
# mode · 기준일 · 게이트 (v2)
# ---------------------------------------------------------------------------

def report_mode(payload: Mapping) -> str:
    return str(payload.get("mode") or "").strip().upper()


def is_provisional(payload: Mapping) -> bool:
    return report_mode(payload) == PROVISIONAL_MODE


def _parse_ts(value) -> Optional[datetime]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        pass
    try:
        return datetime.combine(date.fromisoformat(text), datetime.min.time())
    except ValueError:
        return None


def _comparable_ts(value) -> Optional[datetime]:
    parsed = _parse_ts(value)
    if parsed is None:
        return None
    if parsed.tzinfo is not None:
        return parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def data_as_of(payload: Mapping) -> Dict[str, Optional[str]]:
    """데이터 기준일 3종 — 없으면 ``None``(지어내지 않는다)."""

    return {key: (None if payload.get(key) is None else str(payload.get(key)))
            for key in AS_OF_FIELDS}


def representative_as_of(payload: Mapping) -> Optional[str]:
    """3종 기준일이 **모두 있으면 가장 오래된 시점**, 아니면 단일 ``as_of``."""

    values = [payload.get(key) for key in AS_OF_FIELDS]
    if all(value is not None and str(value).strip() for value in values):
        comparable = [_comparable_ts(v) for v in values]
        if all(c is not None for c in comparable):
            return str(min(values, key=lambda v: _comparable_ts(v)))  # type: ignore[arg-type,return-value]
        return min(str(v) for v in values)
    return payload.get("as_of")


def _score_number(candidate: Mapping) -> Optional[float]:
    raw = candidate.get("score_total")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def weekly_metadata(payload: Mapping) -> Dict[str, object]:
    """리포트의 기계 판독 머리말(JSON/dict). PROVISIONAL 이면 할당 불가·G0 미통과 고정."""

    mode = report_mode(payload) or "STANDARD"
    provisional = mode == PROVISIONAL_MODE
    gate = float(payload.get("gate", NEW_CANDIDATE_GATE))
    return {
        "week": payload.get("week"),
        "as_of": payload.get("as_of"),
        "as_of_price": payload.get("as_of_price"),
        "as_of_disclosure": payload.get("as_of_disclosure"),
        "as_of_financial": payload.get("as_of_financial"),
        "representative_as_of": representative_as_of(payload),
        "rule_version": payload.get("rule_version", REPORT_RULE_VERSION),
        "mode": mode,
        "provisional": provisional,
        "allocatable": False if provisional else bool(payload.get("allocatable", False)),
        "g0_passed": False if provisional else bool(payload.get("g0_passed", False)),
        "allocation_notice": ALLOCATION_NOTICE,
        "gate": gate,
        "gate_applies_to_focus": provisional,
        "include_reason_bypass": not provisional,
    }


def _format_catalysts(value) -> Tuple[str, str]:
    """촉매 태그 목록 → ``(태그 줄, 근거 공시 번호 줄)``. 없으면 ``없음``."""

    items = list(value or [])
    if not items:
        return "없음", "없음"
    tags: List[str] = []
    evidence: List[str] = []
    for item in items:
        if isinstance(item, Mapping):
            tag = str(item.get("tag") or item.get("kind") or "").strip()
            label = str(item.get("label") or tag).strip()
            hypothesis = str(item.get("hypothesis") or "").strip()
            ev = [str(e) for e in (item.get("evidence") or [])]
            text = f"`{tag}`" if (not label or label == tag) else f"`{tag}` {label}"
            if hypothesis:
                text += f" — {hypothesis}"
            tags.append(text)
            evidence.extend(ev)
        else:
            tags.append(str(item))
    return "; ".join(tags), ", ".join(dict.fromkeys(evidence)) or "없음"


def _join_items(value) -> str:
    if value is None:
        return "없음"
    if isinstance(value, str):
        return value.strip() or "없음"
    items = [str(v) for v in value if str(v).strip()]
    return ", ".join(items) or "없음"


# ---------------------------------------------------------------------------
# weekly
# ---------------------------------------------------------------------------

def validate_weekly(payload: Mapping) -> List[str]:
    _require(payload, ("week", "as_of", "snapshot_sha256", "new_candidates", "focus"), "weekly")
    warnings: List[str] = []
    provisional = is_provisional(payload)
    if provisional:
        # 게이트 우회 차단 — PROVISIONAL 은 할당 불가·G0 미통과가고정이다.
        if payload.get("allocatable"):
            raise ReportError("weekly: PROVISIONAL 리포트는 allocatable 일 수 없다")
        if payload.get("g0_passed"):
            raise ReportError("weekly: PROVISIONAL 리포트는 g0_passed 일 수 없다")
    candidates = payload["new_candidates"]
    if len(candidates) > MAX_NEW_CANDIDATES:
        warnings.append(f"신규 후보 {len(candidates)}건 → 상한 {MAX_NEW_CANDIDATES}건만 게재")
    for c in candidates[:MAX_NEW_CANDIDATES]:
        missing = [f for f in WEEKLY_CANDIDATE_FIELDS if f not in c]
        if missing:
            raise ReportError(f"weekly candidate {c.get('ticker', '?')}: missing {missing}")
    if provisional:
        bypass = [c.get("ticker", "?") for c in candidates[:MAX_NEW_CANDIDATES]
                  if c.get("include_reason")]
        if bypass:
            warnings.append(
                f"PROVISIONAL: include_reason 우회 불허 — {len(bypass)}건은 게이트(60)로 판정"
            )
        invalid = [c.get("ticker", "?") for c in candidates[:MAX_NEW_CANDIDATES]
                   if _score_number(c) is None]
        if invalid:
            warnings.append(f"PROVISIONAL: 점수 없음/비숫자 {len(invalid)}건 제외")
    focus = payload["focus"]
    if len(focus) > MAX_FOCUS:
        warnings.append(f"집중 후보 {len(focus)}건 → 상한 {MAX_FOCUS}건만 게재")
    if 0 < len(focus) < MAX_FOCUS_MIN:
        warnings.append(f"집중 후보 {len(focus)}건 — 기준 통과 종목이 {MAX_FOCUS_MIN}건 미만(억지로 채우지 않음)")
    # 데이터 기준일 3종 — 일부만 있으면 경고(단일 as_of 는 하위 호환).
    present = [key for key in AS_OF_FIELDS if payload.get(key)]
    if present and len(present) < len(AS_OF_FIELDS):
        missing_dates = [key for key in AS_OF_FIELDS if key not in present]
        warnings.append("데이터 기준일 일부 누락: " + ", ".join(missing_dates))
    for key in present:
        if _parse_ts(payload.get(key)) is None:
            warnings.append(f"데이터 기준일 형식 오류: {key}={payload.get(key)!r}")
    return warnings


def _gate_candidates(
    candidates: Sequence[Mapping], gate: float, *, provisional: bool
) -> Tuple[List[Mapping], List[Tuple[Mapping, Optional[float]]]]:
    accepted: List[Mapping] = []
    dropped: List[Tuple[Mapping, Optional[float]]] = []
    for c in candidates:
        score = _score_number(c)
        if provisional:
            # PROVISIONAL: include_reason 우회도, None/비숫자 통과도 허용하지 않는다.
            if score is None or score < gate:
                dropped.append((c, score))
            else:
                accepted.append(c)
        else:
            # 기존 모드(하위 호환) — 모드를 안 준 호출은 기존 동작을 보존한다.
            if score is not None and score < gate and not c.get("include_reason"):
                dropped.append((c, score))
            else:
                accepted.append(c)
    return accepted, dropped


def build_weekly(payload: Mapping) -> str:
    warnings = validate_weekly(payload)
    provisional = is_provisional(payload)
    gate = float(payload.get("gate", NEW_CANDIDATE_GATE))
    candidates = [c for c in payload["new_candidates"]][:MAX_NEW_CANDIDATES]
    accepted, dropped = _gate_candidates(candidates, gate, provisional=provisional)
    if provisional:
        # 집중 추적 목록에도 같은 게이트(60 미만·비숫자 차단)를 적용한다.
        focus = [c for c in payload["focus"][:MAX_FOCUS]
                 if (score := _score_number(c)) is not None and score >= gate]
    else:
        focus = payload["focus"][:MAX_FOCUS]

    lines: List[str] = []
    lines.append(f"# KR Alpha Finder 주간 리포트 — {payload['week']}")
    lines.append("")
    if provisional:
        lines.append(f"> 상태: **{PROVISIONAL_MODE}** — AF-G0 관찰 목록 · **{ALLOCATION_NOTICE}**")
    lines.append(f"> 기준 시점(as_of): {payload['as_of']} · 규칙 버전: {payload.get('rule_version', REPORT_RULE_VERSION)}")
    dates = data_as_of(payload)
    if all(dates.get(key) for key in AS_OF_FIELDS):
        lines.append(
            f"> 데이터 기준일 — 시세: {dates['as_of_price']} · 공시: {dates['as_of_disclosure']} · "
            f"재무: {dates['as_of_financial']}"
        )
        lines.append(f"> 대표 기준일(가장 오래된 시점): {representative_as_of(payload)}")
    lines.append(f"> 순위 스냅샷 SHA-256: `{payload['snapshot_sha256']}`")
    lines.append(f"> 작성: 자동 생성(Module 14) · 매매 권유가 아니며 수익을 보장하지 않습니다.")
    lines.append("")
    universe = payload.get("universe") or {}
    if universe:
        lines.append(
            f"> 유니버스: {universe.get('members', '-')}종목 (제외 {universe.get('excluded', '-')}건, "
            f"가설 {universe.get('label', '-')}, config `{universe.get('config_fingerprint', '-')}`)"
        )
        funnel = dict(universe.get("funnel") or universe.get("excluded_by_reason") or {})
        reason_counts = {k: v for k, v in funnel.items() if k != "universe" and v}
        if reason_counts:
            items = " · ".join(
                f"{reason} {count}건"
                for reason, count in sorted(reason_counts.items(), key=lambda kv: (-kv[1], kv[0]))
            )
            lines.append(f"> 유니버스 탈락 사유별 건수: {items}")
        lines.append("")
    lines.append(f"## 1. 신규 상승 후보 ({len(accepted)}종목)")
    lines.append("")
    if not accepted:
        lines.append("기준 통과 종목이 **0종목**입니다. 미달 종목을 채워 넣지 않습니다.")
        lines.append("")

    def candidate_block(i: int, c: Mapping) -> None:
        lines.append(f"### {i}. {c['name']} ({c['ticker']}) — 종합 {_fmt_score(c['score_total'])}")
        lines.append("")
        lines.append(f"- **상승 가설**: {c['hypothesis']}")
        lines.append(f"- **실적·수주 변화**: {c['earnings_or_orders']}")
        lines.append(f"- **기업가치 대비 현재 가격**: {c['valuation_vs_price']}")
        lines.append(f"- **위험 요인**: {c['risks']}")
        lines.append(f"- **전주 대비 순위 변화**: {c.get('rank_change', '신규')}")
        catalyst_text, evidence_text = _format_catalysts(c.get("catalysts"))
        lines.append(f"- **촉매 태그**: {catalyst_text}")
        lines.append(f"- **근거 공시**: {evidence_text}")
        lines.append(f"- **함정 경고**: {_join_items(c.get('trap_warnings'))}")
        lines.append(f"- **결측·표시**: {_join_items(c.get('missing_or_flags'))}")
        if c.get("evidence"):
            lines.append(f"- **근거**: {', '.join(map(str, c['evidence']))}")
        lines.append("")

    for i, c in enumerate(accepted, 1):
        candidate_block(i, c)
    if dropped:
        names = ", ".join(
            f"{c['name']}({_fmt_score(s) if s is not None else '점수 없음'})" for c, s in dropped
        )
        lines.append(f"> 기준 미달로 제외: {len(dropped)}건 — {names}")
        lines.append("")

    lines.append(f"## 2. 집중 추적 후보 ({len(focus)}종목)")
    lines.append("")
    if not focus:
        lines.append("집중 추적 후보 **0종목**입니다. 기준 통과 종목이 없으면 비웁니다.")
        lines.append("")
    for i, c in enumerate(focus, 1):
        lines.append(f"### {i}. {c['name']} ({c['ticker']}) — 종합 {_fmt_score(c['score_total'])}")
        lines.append("")
        lines.append(f"- **상승 가설**: {c['hypothesis']}")
        lines.append(f"- **실적·수주 변화**: {c['earnings_or_orders']}")
        lines.append(f"- **기업가치 대비 현재 가격**: {c['valuation_vs_price']}")
        lines.append(f"- **위험 요인**: {c['risks']}")
        catalyst_text, evidence_text = _format_catalysts(c.get("catalysts"))
        lines.append(f"- **촉매 태그**: {catalyst_text}")
        lines.append(f"- **근거 공시**: {evidence_text}")
        lines.append(f"- **함정 경고**: {_join_items(c.get('trap_warnings'))}")
        lines.append(f"- **결측·표시**: {_join_items(c.get('missing_or_flags'))}")
        if c.get("watch_trigger"):
            lines.append(f"- **가설 훼손 트리거**: {c['watch_trigger']}")
        lines.append("")

    changes = payload.get("rank_changes") or []
    lines.append("## 3. 전주 대비 순위 변화")
    lines.append("")
    if not changes:
        lines.append("변동 없음 (0건).")
    else:
        lines.append("| 종목 | 이전 | 현재 | Δ |")
        lines.append("|---|---|---|---|")
        for ch in changes:
            delta = ch.get("delta")
            lines.append(f"| {ch['name']}({ch['ticker']}) | {ch.get('prev_rank', '-')} | {ch.get('rank', '-')} | {delta if delta is not None else '신규'} |")
    lines.append("")

    gaps = payload.get("data_gaps") or []
    lines.append("## 4. 데이터 결측·주의")
    lines.append("")
    if not gaps:
        lines.append("없음.")
    else:
        for gap in gaps:
            lines.append(f"- {gap}")
    lines.append("")
    if warnings:
        lines.append("## 5. 생성 경고")
        lines.append("")
        for w in warnings:
            lines.append(f"- {w}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------------------
# daily
# ---------------------------------------------------------------------------

def validate_daily(payload: Mapping) -> List[str]:
    _require(payload, ("date", "as_of"), "daily")
    warnings: List[str] = []
    for key, _ in DAILY_SECTIONS:
        if key not in payload:
            warnings.append(f"섹션 '{key}' 없음 → 0건으로 처리")
    return warnings


def build_daily(payload: Mapping) -> str:
    warnings = validate_daily(payload)
    lines: List[str] = []
    lines.append(f"# KR Alpha Finder 일간 리포트 — {payload['date']}")
    lines.append("")
    lines.append(f"> 기준 시점(as_of): {payload['as_of']} · 규칙 버전: {payload.get('rule_version', '-')}")
    if payload.get("snapshot_sha256"):
        lines.append(f"> 순위 스냅샷 SHA-256: `{payload['snapshot_sha256']}`")
    lines.append("")
    lines.append("## 0. 오늘의 요약")
    lines.append("")
    summary = payload.get("summary")
    if summary:
        lines.append(summary)
    else:
        lines.append("특이 사항 없음 (각 섹션 0건).")
    lines.append("")
    for idx, (key, title) in enumerate(DAILY_SECTIONS, 1):
        items = payload.get(key) or []
        lines.append(f"## {idx}. {title} ({len(items)}건)")
        lines.append("")
        if not items:
            lines.append("해당 없음.")
            lines.append("")
            continue
        for item in items:
            if isinstance(item, Mapping):
                head = item.get("title") or item.get("ticker") or "-"
                detail = item.get("detail", "")
                link = item.get("url") or item.get("source", "")
                suffix = f" — {detail}" if detail else ""
                ref = f" ({link})" if link else ""
                lines.append(f"- **{head}**{suffix}{ref}")
            else:
                lines.append(f"- {item}")
        lines.append("")
    if warnings:
        lines.append("## 부록. 생성 경고")
        lines.append("")
        for w in warnings:
            lines.append(f"- {w}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------------------
# file naming / writing
# ---------------------------------------------------------------------------

def weekly_path(root, week: str) -> Path:
    year = week.split("-")[0] if "-" in week else str(datetime.now().year)
    return Path(root) / "weekly" / year / f"{week}.md"


def daily_path(root, day) -> Path:
    d = date.fromisoformat(day) if isinstance(day, str) else day
    return Path(root) / "daily" / f"{d.year:04d}" / f"{d.isoformat()}.md"


def write_report(payload: Mapping, kind: str, root) -> ReportResult:
    if kind == "weekly":
        text = build_weekly(payload)
        path = weekly_path(root, payload["week"])
        warnings = tuple(validate_weekly(payload))
    elif kind == "daily":
        text = build_daily(payload)
        path = daily_path(root, payload["date"])
        warnings = tuple(validate_daily(payload))
    else:
        raise ReportError(f"unknown report kind {kind!r}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if kind == "weekly" and is_provisional(payload):
        # 기계 판독 머리말 — mode·allocatable=false·g0_passed=false·대표 기준일.
        meta_path = path.with_suffix(".meta.json")
        meta_path.write_text(
            json.dumps(weekly_metadata(payload), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    return ReportResult(kind=kind, path=path, text=text, warnings=warnings)


def load_payload(path) -> Mapping:
    return json.loads(Path(path).read_text(encoding="utf-8"))
