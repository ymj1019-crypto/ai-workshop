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
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Iterable, List, Mapping, Optional, Sequence, Tuple

NEW_CANDIDATE_GATE = 60.0
MAX_NEW_CANDIDATES = 10
MAX_FOCUS = 5
MAX_FOCUS_MIN = 3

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
# weekly
# ---------------------------------------------------------------------------

def validate_weekly(payload: Mapping) -> List[str]:
    _require(payload, ("week", "as_of", "snapshot_sha256", "new_candidates", "focus"), "weekly")
    warnings: List[str] = []
    candidates = payload["new_candidates"]
    if len(candidates) > MAX_NEW_CANDIDATES:
        warnings.append(f"신규 후보 {len(candidates)}건 → 상한 {MAX_NEW_CANDIDATES}건만 게재")
    for c in candidates[:MAX_NEW_CANDIDATES]:
        missing = [f for f in WEEKLY_CANDIDATE_FIELDS if f not in c]
        if missing:
            raise ReportError(f"weekly candidate {c.get('ticker', '?')}: missing {missing}")
    focus = payload["focus"]
    if len(focus) > MAX_FOCUS:
        warnings.append(f"집중 후보 {len(focus)}건 → 상한 {MAX_FOCUS}건만 게재")
    if 0 < len(focus) < MAX_FOCUS_MIN:
        warnings.append(f"집중 후보 {len(focus)}건 — 기준 통과 종목이 {MAX_FOCUS_MIN}건 미만(억지로 채우지 않음)")
    return warnings


def build_weekly(payload: Mapping) -> str:
    warnings = validate_weekly(payload)
    gate = float(payload.get("gate", NEW_CANDIDATE_GATE))
    candidates = [c for c in payload["new_candidates"]][:MAX_NEW_CANDIDATES]
    accepted = []
    dropped = []
    for c in candidates:
        try:
            score = float(c["score_total"])
        except (TypeError, ValueError):
            score = None
        if score is not None and score < gate and not c.get("include_reason"):
            dropped.append((c, score))
        else:
            accepted.append(c)
    focus = payload["focus"][:MAX_FOCUS]

    lines: List[str] = []
    lines.append(f"# KR Alpha Finder 주간 리포트 — {payload['week']}")
    lines.append("")
    lines.append(f"> 기준 시점(as_of): {payload['as_of']} · 규칙 버전: {payload.get('rule_version', '-')}")
    lines.append(f"> 순위 스냅샷 SHA-256: `{payload['snapshot_sha256']}`")
    lines.append(f"> 작성: 자동 생성(Module 14) · 매매 권유가 아니며 수익을 보장하지 않습니다.")
    lines.append("")
    universe = payload.get("universe") or {}
    if universe:
        lines.append(
            f"> 유니버스: {universe.get('members', '-')}종목 (제외 {universe.get('excluded', '-')}건, "
            f"가설 {universe.get('label', '-')}, config `{universe.get('config_fingerprint', '-')}`)"
        )
        lines.append("")
    lines.append(f"## 1. 신규 상승 후보 ({len(accepted)}종목)")
    lines.append("")
    if not accepted:
        lines.append("기준 통과 종목이 **0종목**입니다. 미달 종목을 채워 넣지 않습니다.")
        lines.append("")
    for i, c in enumerate(accepted, 1):
        lines.append(f"### {i}. {c['name']} ({c['ticker']}) — 종합 {_fmt_score(c['score_total'])}")
        lines.append("")
        lines.append(f"- **상승 가설**: {c['hypothesis']}")
        lines.append(f"- **실적·수주 변화**: {c['earnings_or_orders']}")
        lines.append(f"- **기업가치 대비 현재 가격**: {c['valuation_vs_price']}")
        lines.append(f"- **위험 요인**: {c['risks']}")
        lines.append(f"- **전주 대비 순위 변화**: {c.get('rank_change', '신규')}")
        if c.get("evidence"):
            lines.append(f"- **근거**: {', '.join(map(str, c['evidence']))}")
        lines.append("")
    if dropped:
        names = ", ".join(f"{c['name']}({_fmt_score(s)})" for c, s in dropped)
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
    return ReportResult(kind=kind, path=path, text=text, warnings=warnings)


def load_payload(path) -> Mapping:
    return json.loads(Path(path).read_text(encoding="utf-8"))
