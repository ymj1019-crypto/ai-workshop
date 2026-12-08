"""Module 13 — 백테스트 연결: the whole pipeline at ``as_of(t)``, plus a verifier.

``run_pipeline(store, t)`` is the single entry point a backtest loops over. It
reads only through ``PitStore.as_of(t)``, so re-running a past date after new
data arrives must return the same ``RankingSnapshot`` hash. That property is
the product of this module; everything else is bookkeeping.

The export columns are what 점점's backtest reads. They are frozen in
``EXPORT_COLUMNS`` and written by ``export_snapshot_csv`` — no side explanations
needed, no per-run schema drift.
"""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from . import catalysts as catalyst_mod
from . import flows as flow_mod
from . import industry as industry_mod
from . import statements as statement_mod
from . import valuation as valuation_mod
from .evidence import latest_assessments
from .pit import PitStore
from .schema import (
    KST,
    AiAssessment,
    DisclosureRecord,
    FlowRecord,
    FundamentalRecord,
    ListingRecord,
    PriceBar,
    sha256_hex,
)
from .scoring import (
    AI_BLEND,
    QuantScore,
    RankingSnapshot,
    SnapshotLedger,
    active_block_weights,
    percentile_scores,
    rank,
    score_af_v2,
)
from .universe import UniverseConfig, UniverseSnapshot, build_universe

EVAL_TIME = time(18, 0)     # after the KRX close and the evening DART window

EXPORT_COLUMNS = (
    "as_of", "mode", "rule_version", "universe_fingerprint", "snapshot_sha256",
    "rank", "ticker", "name", "score_quant", "score_af_v2", "score_ai", "score_total", "flags",
)

# Blocks whose data source is absent for the whole period, declared once per run
# (무극이 §6.4 첫 행). ``b2``(수주·공시·사업 변화)의 원천인 DART 공시 정량 파싱은
# **[미착수]**(이조이 §B)라서, 이번 반복에서는 b2를 전 시점에서 빼고 남은 가중을
# 100으로 재산정한다. 시점별·종목별 재정규화가 아니다 — 실행 한 번에 한 번이다.
DEFAULT_ABSENT_BLOCKS: Tuple[str, ...] = ("b2",)


@dataclass(frozen=True)
class PipelineConfig:
    universe: UniverseConfig = field(default_factory=UniverseConfig)
    mode: str = "total"
    ai_blend: float = AI_BLEND
    absent_blocks: Tuple[str, ...] = DEFAULT_ABSENT_BLOCKS
    bench_horizons: Tuple[int, ...] = (5, 20, 60)


@dataclass
class PipelineResult:
    as_of: datetime
    universe: UniverseSnapshot
    views: Dict[str, statement_mod.StatementView]
    growths: Dict[str, Optional[float]]
    valuations: Dict[str, Optional[valuation_mod.Valuation]]
    flows: Dict[str, Optional[flow_mod.FlowSummary]]
    industries: Dict[str, industry_mod.IndustrySignal]
    catalysts: Dict[str, Tuple[catalyst_mod.Catalyst, ...]]
    quant: Dict[str, QuantScore]
    assessments: Dict[str, AiAssessment]
    snapshot: RankingSnapshot
    warnings: Tuple[str, ...] = ()

    def top(self, n: int = 10):
        return self.snapshot.top(n)


# ---------------------------------------------------------------------------
# pipeline
# ---------------------------------------------------------------------------

def _publication_record(t: datetime, source: str, model_version: str):
    return dict(published_at=t.date(), as_of=t, source=source,
                first_collected_at=t, revisions=(), model_version=model_version)


def run_pipeline(store: PitStore, t: datetime, config: Optional[PipelineConfig] = None) -> PipelineResult:
    cfg = config or PipelineConfig()
    universe = build_universe(store, t, cfg.universe)
    warnings: List[str] = list(universe.notes)
    if universe.selection_halted:
        warnings.append("SELECTION_HALTED: 신규 후보 선정을 중단합니다(유니버스 하한 미달)")
    tickers = universe.tickers

    listings = {r.ticker: r for r in store.as_of(t, "listing") if isinstance(r, ListingRecord)}
    disclosures_by = _group(store.as_of(t, "disclosure"), "disclosure", set(tickers))
    fundamentals_by = _group(store.as_of(t, "fundamental"), "fundamental", set(tickers))
    bars_by = _group(store.as_of(t, "price"), "price", set(tickers))
    flow_rows = [r for r in store.as_of(t, "flow") if isinstance(r, FlowRecord) and r.ticker in tickers]

    views: Dict[str, statement_mod.StatementView] = {}
    prev_views: Dict[str, Optional[statement_mod.StatementView]] = {}
    growths: Dict[str, Optional[float]] = {}
    valuations: Dict[str, Optional[valuation_mod.Valuation]] = {}

    members = {m.ticker: m for m in universe.members}
    for ticker in tickers:
        records = sorted(fundamentals_by.get(ticker, ()), key=lambda r: r.data_date)
        if not records:
            warnings.append(f"{ticker}: 재무제표 없음 → 밸류에이션 결측")
            views[ticker] = None
            prev_views[ticker] = None
            growths[ticker] = None
            valuations[ticker] = None
            continue
        latest_end = max(r.data_date for r in records)
        available = [r.fiscal_basis for r in records if r.data_date == latest_end]
        sector = listings[ticker].sector if ticker in listings else None
        basis, reason = statement_mod.choose_statement_basis(sector, available)
        current = [r for r in records if r.data_date == latest_end and r.fiscal_basis == basis][0]
        prev_end = date(latest_end.year - 1, latest_end.month, latest_end.day)
        previous = [r for r in records if r.data_date == prev_end and r.fiscal_basis == basis]
        view = statement_mod.view_of(current, reason)
        views[ticker] = view
        prev_views[ticker] = statement_mod.view_of(previous[0], reason) if previous else None
        growths[ticker] = (
            statement_mod.growth(current.accounts.get("revenue"), previous[0].accounts.get("revenue"))
            if previous else None
        )
        valuations[ticker] = valuation_mod.compute_valuation(ticker, t, float(members[ticker].marcap), view)

    flow_summaries = flow_mod.collect_summaries(
        t, {k: tuple(v) for k, v in bars_by.items()}, flow_rows
    )
    flows: Dict[str, Optional[flow_mod.FlowSummary]] = {t2: flow_summaries.get(t2) for t2 in tickers}

    industries: Dict[str, industry_mod.IndustrySignal] = {}
    tailwinds: Dict[str, float] = {}
    for ticker in tickers:
        sector = listings[ticker].sector if ticker in listings else None
        key = sector or "_unmapped"
        if key not in industries:
            tailwinds[key], industries[key] = industry_mod.tailwind(store, t, sector)
        tailwinds[ticker] = tailwinds[key]

    sector_pbr = _sector_medians({t2: valuations[t2].pbr if valuations[t2] else None for t2 in tickers},
                                 {t2: (listings[t2].sector if t2 in listings else None) for t2 in tickers})
    sector_per = _sector_medians({t2: valuations[t2].per if valuations[t2] else None for t2 in tickers},
                                 {t2: (listings[t2].sector if t2 in listings else None) for t2 in tickers})

    catalyst_map: Dict[str, Tuple[catalyst_mod.Catalyst, ...]] = {}
    for ticker in tickers:
        sector = listings[ticker].sector if ticker in listings else None
        catalyst_map[ticker] = catalyst_mod.detect(
            ticker, t,
            disclosures_by.get(ticker, ()),
            views.get(ticker),
            industries.get(sector or "_unmapped") or industry_mod.IndustrySignal(sector, (), None, None, True),
            flows.get(ticker),
            valuations.get(ticker),
            sector_per=sector_per.get(sector),
            sector_pbr=sector_pbr.get(sector),
            growth=growths.get(ticker),
        )

    # ---- af-v2 블록 입력 → 6블록 점수 (무극이 §6.1, 결정 ①) -----------------
    af_raw: Dict[str, Dict[str, Dict[str, Optional[float]]]] = {}
    for ticker in tickers:
        sector = listings[ticker].sector if ticker in listings else None
        af_raw[ticker] = {
            "b1": _fundamental_block(views.get(ticker), prev_views.get(ticker), growths.get(ticker)),
            "b2": {},          # 수주·공시 정량 파싱 [미착수] — 원천 부재 블록
            "b3": _valuation_block(valuations.get(ticker), growths.get(ticker)),
            "b5": _industry_block(industries.get(sector or "_unmapped")),
            "b6": _technical_metrics(bars_by.get(ticker, ())),
        }
    af_inputs = _to_percentiles(af_raw)
    quant = score_af_v2(tickers, af_inputs, absent_blocks=cfg.absent_blocks)
    weights, weight_flags = active_block_weights(cfg.absent_blocks)
    assessments = {k: v for k, v in latest_assessments(store, t).items() if k in tickers}

    snapshot = rank(
        {m.ticker: m.name for m in universe.members},
        quant,
        assessments,
        as_of=t,
        mode=cfg.mode,
        universe_label=cfg.universe.label,
        universe_fingerprint=universe.config_fingerprint,
        ai_blend=cfg.ai_blend,
        block_weights=weights,
        flags=weight_flags,
    )
    return PipelineResult(
        as_of=t, universe=universe, views=views, growths=growths, valuations=valuations,
        flows=flows, industries=industries, catalysts=catalyst_map, quant=quant,
        assessments=assessments, snapshot=snapshot, warnings=tuple(warnings),
    )


# ---------------------------------------------------------------------------
# af-v2 block inputs (무극이 §6.1) — 원시값 → 횡단면 백분위
# ---------------------------------------------------------------------------

def _fundamental_block(
    view: Optional[statement_mod.StatementView],
    prev: Optional[statement_mod.StatementView],
    growth: Optional[float],
) -> Dict[str, Optional[float]]:
    """b1 sub-factors (higher is better). A key is present only when applicable.

    ``g_accel``(성장 가속)은 3개년 재무가 필요해 이번 반복에서는 키를 열지
    않는다 — 결측을 0/중립으로 채우는 대신 "적용 가능 서브팩터"에서 뺀다.
    """
    out: Dict[str, Optional[float]] = {}
    if growth is not None:
        out["rev_yoy"] = growth
    if view is None or prev is None:
        return out
    op_now, op_prev = view.get("operating_income"), prev.get("operating_income")
    if op_now is not None and op_prev is not None and op_prev > 0:
        out["op_yoy"] = op_now / op_prev - 1.0
    if view.operating_margin is not None and prev.operating_margin is not None:
        out["opm_d"] = view.operating_margin - prev.operating_margin
    return out


def _valuation_block(
    valuation: Optional[valuation_mod.Valuation],
    growth: Optional[float],
) -> Dict[str, Optional[float]]:
    """b3 sub-factors as *inverse* multiples (higher = cheaper).

    An issuer with no positive earnings has no PER/PEG — those keys are left out
    instead of being set to a neutral value (D1's ``b3_alt`` fills this gap once
    무극이 defines it; until then a loss-making name shows ``NARROW_BLOCK:b3`` or
    ``SCORE_INCOMPLETE:b3`` rather than a made-up score).
    """
    out: Dict[str, Optional[float]] = {}
    if valuation is None:
        return out
    if valuation.earnings_yield is not None:
        out["per_inv"] = valuation.earnings_yield
    if valuation.book_yield is not None:
        out["pbr_inv"] = valuation.book_yield
    if valuation.ev_ebitda is not None and valuation.ev_ebitda > 0:
        out["ev_ebitda_inv"] = 1.0 / valuation.ev_ebitda
    if valuation.per is not None and valuation.per > 0 and growth is not None and growth > 0:
        out["peg_inv"] = (growth * 100.0) / valuation.per
    return out


def _industry_block(signal: Optional[industry_mod.IndustrySignal]) -> Dict[str, Optional[float]]:
    """b5 — 업종 선행지표 가속. 업종지수 120일 모멘텀은 지수 시계열 부재(G0 #4)로 키 없음."""
    out: Dict[str, Optional[float]] = {}
    if signal is not None and not signal.unavailable and signal.trend is not None:
        out["sector_lead_accel"] = signal.trend
    return out


def _technical_metrics(bars: Sequence[PriceBar]) -> Dict[str, Optional[float]]:
    """b6 — 가격에서 바로 계산되는 4개 지표(역방향은 부호를 뒤집어 "높을수록 좋게")."""
    closes = [b.close for b in bars if b.close and b.close > 0]
    amounts = [b.amount for b in bars]
    out: Dict[str, Optional[float]] = {"vol20_inv": None, "ma20_gap_inv": None,
                                       "trend60": None, "turnover_spike_avoid": None}
    if len(closes) >= 21:
        window = closes[-21:]
        rets = [math.log(window[i] / window[i - 1]) for i in range(1, len(window))
                if window[i - 1] > 0 and window[i] > 0]
        if len(rets) >= 2:
            mean = sum(rets) / len(rets)
            var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
            out["vol20_inv"] = -math.sqrt(var)
        ma20 = sum(closes[-20:]) / 20.0
        if ma20 > 0:
            out["ma20_gap_inv"] = -abs(closes[-1] / ma20 - 1.0)
    if len(closes) >= 61 and closes[-61] > 0:
        out["trend60"] = closes[-1] / closes[-61] - 1.0
    if len(amounts) >= 60:
        a20 = sum(amounts[-20:]) / 20.0
        a60 = sum(amounts[-60:]) / 60.0
        if a60 > 0:
            out["turnover_spike_avoid"] = -(a20 / a60 - 1.0)
    return out


def _to_percentiles(
    raw: Mapping[str, Mapping[str, Mapping[str, Optional[float]]]],
) -> Dict[str, Dict[str, Dict[str, Optional[float]]]]:
    """Cross-sectional 0~1 percentile per (block, sub-factor) at this instant."""
    out: Dict[str, Dict[str, Dict[str, Optional[float]]]] = {t: {} for t in raw}
    keys = sorted({(b, sf) for t in raw for b, sfs in raw[t].items() for sf in sfs})
    for block, subfactor in keys:
        column = {t: raw[t].get(block, {}).get(subfactor) for t in raw}
        pct = percentile_scores(column)
        for t in raw:
            value = pct.get(t)
            out[t].setdefault(block, {})[subfactor] = None if value is None else value / 100.0
    return out


def _group(rows, table: str, tickers=None) -> Dict[str, Tuple]:
    out: Dict[str, List] = {}
    for row in rows:
        if tickers is not None and row.ticker not in tickers:
            continue
        out.setdefault(row.ticker, []).append(row)
    return {k: tuple(v) for k, v in out.items()}


def _sector_medians(
    values: Mapping[str, Optional[float]],
    sectors: Mapping[str, Optional[str]],
) -> Dict[Optional[str], Optional[float]]:
    buckets: Dict[Optional[str], List[Optional[float]]] = {}
    for ticker, value in values.items():
        buckets.setdefault(sectors.get(ticker), []).append(value)
    return {sector: valuation_mod.sector_median(vals) for sector, vals in buckets.items()}


# ---------------------------------------------------------------------------
# invariance verifier
# ---------------------------------------------------------------------------

def verify_invariance(
    before: PitStore,
    after: PitStore,
    t: datetime,
    config: Optional[PipelineConfig] = None,
) -> Tuple[bool, str, RankingSnapshot, RankingSnapshot]:
    """Run the pipeline on two versions of history and compare snapshot hashes.

    Returns ``(ok, diagnosis, snapshot_before, snapshot_after)``. On failure the
    diagnosis names the columns that changed at ``t`` — the leaking loader is
    found by field, not by bisecting the code.
    """
    first = run_pipeline(before, t, config).snapshot
    second = run_pipeline(after, t, config).snapshot
    if first.sha256() == second.sha256():
        return True, "PIT 불변성 통과: t 시점 순위 해시 동일", first, second
    before_rows = {r.ticker: r.payload() for r in first.rows}
    after_rows = {r.ticker: r.payload() for r in second.rows}
    changed = sorted(
        {t2 for t2 in set(before_rows) | set(after_rows)
         if before_rows.get(t2) != after_rows.get(t2)}
    )
    report = before.leak_report(after, t, changed_rows=changed)
    return False, report.describe(), first, second


# ---------------------------------------------------------------------------
# backtest loop and export
# ---------------------------------------------------------------------------

def as_eval_time(day: date) -> datetime:
    return datetime.combine(day, EVAL_TIME, KST)


def run_backtest(
    store: PitStore,
    rebalance_days: Sequence[date],
    config: Optional[PipelineConfig] = None,
    ledger_path: Optional[Path] = None,
) -> List[RankingSnapshot]:
    cfg = config or PipelineConfig()
    if isinstance(ledger_path, SnapshotLedger):
        ledger = ledger_path
    else:
        ledger = SnapshotLedger(ledger_path) if ledger_path else None
    snapshots: List[RankingSnapshot] = []
    for day in rebalance_days:
        result = run_pipeline(store, as_eval_time(day), cfg)
        snapshots.append(result.snapshot)
        if ledger:
            ledger.append(result.snapshot)
    return snapshots


def verify_ledger(
    store: PitStore,
    rebalance_days: Sequence[date],
    config: Optional[PipelineConfig],
    ledger: SnapshotLedger,
) -> List[dict]:
    """Recompute every recorded date and compare to the first recorded hash."""
    cfg = config or PipelineConfig()
    out: List[dict] = []
    for day in rebalance_days:
        t = as_eval_time(day)
        snapshot = run_pipeline(store, t, cfg).snapshot
        recorded = ledger.first_hash(t.isoformat(), cfg.mode)
        out.append({
            "as_of": t.isoformat(),
            "recomputed": snapshot.sha256(),
            "recorded": recorded,
            "ok": recorded is None or recorded == snapshot.sha256(),
        })
    return out


def export_snapshot_csv(snapshot: RankingSnapshot, path, *, extra: Optional[Mapping[str, object]] = None) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    digest = snapshot.sha256()
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(EXPORT_COLUMNS))
        writer.writeheader()
        for row in snapshot.rows:
            writer.writerow({
                "as_of": snapshot.as_of.isoformat(),
                "mode": snapshot.mode,
                "rule_version": snapshot.rule_version,
                "universe_fingerprint": snapshot.universe_fingerprint,
                "snapshot_sha256": digest,
                "rank": row.rank,
                "ticker": row.ticker,
                "name": row.name,
                "score_quant": row.score_quant,
                "score_af_v2": row.score_af_v2,
                "score_ai": "" if row.score_ai is None else row.score_ai,
                "score_total": row.score_total,
                "flags": "|".join(row.flags),
            })
    return path


def export_spec() -> Dict[str, object]:
    """Frozen input spec for 점점's backtest (report §F.4)."""
    return {
        "format": "csv",
        "encoding": "utf-8",
        "columns": list(EXPORT_COLUMNS),
        "key": ["as_of", "ticker"],
        "as_of_rule": "KRX close 15:30 KST + evening DART window → 18:00 KST",
        "score_columns": ["score_quant", "score_af_v2", "score_ai", "score_total"],
        "missing_rule": "score_ai blank = AI 미평가(0이 아님) · 미산출 종목은 ranking.csv에 없음(snapshot.incomplete)",
        "hash": "snapshot_sha256 covers rows + universe config + rule_version",
    }


# ---------------------------------------------------------------------------
# run audit — the four extra checks of report §D.4
# ---------------------------------------------------------------------------

def audit_run(store: PitStore, result: PipelineResult) -> Dict[str, object]:
    """Quantitative self-checks attached to every backtest run.

    * ``future_records`` — how many stored records are *not* knowable at
      ``as_of`` (they exist; they must not reach ``as_of``'s ranking).
    * ``delisted_in_universe`` — must be 0; a delisted name inside the universe
      means the listing filter read a stale master.
    * ``universe_reconstruction`` — rebuilding the universe twice must give the
      same ticker list and config fingerprint.
    * ``missing_rate`` — share of members carrying each missing flag, so a
      ranking built mostly on neutral fallbacks is visible.
    """
    from .pit import future_records

    t = result.as_of
    rebuilt = build_universe(store, t, result.universe.config)
    delisted = 0
    for member in result.universe.members:
        rows = [r for r in store.as_of(t, "listing") if isinstance(r, ListingRecord)
                and r.ticker == member.ticker]
        if rows and max(rows, key=lambda r: r.data_date).delisting_date:
            latest = max(rows, key=lambda r: r.data_date)
            if latest.delisting_date and latest.delisting_date <= t.date():
                delisted += 1

    members = result.universe.members or ()
    flag_counts: Dict[str, int] = {}
    for member in members:
        for flag in member.flags:
            flag_counts[flag] = flag_counts.get(flag, 0) + 1
    score_missing: Dict[str, int] = {}
    for score in result.quant.values():
        for flag in score.missing:
            score_missing[flag] = score_missing.get(flag, 0) + 1
    n = max(1, len(members))

    return {
        "as_of": t.isoformat(),
        "snapshot_sha256": result.snapshot.sha256(),
        "rule_version": result.snapshot.rule_version,
        "block_weights": {k: round(v, 6) for k, v in result.snapshot.block_weights.items()},
        "incomplete": [r.payload() for r in result.snapshot.incomplete],
        "stored_records": len(store),
        "future_records": len(future_records(store.records, t)),
        "delisted_in_universe": delisted,
        "universe_reconstruction": {
            "same_tickers": rebuilt.tickers == result.universe.tickers,
            "same_config": rebuilt.config_fingerprint == result.universe.config_fingerprint,
        },
        "missing_rate": {
            "universe_flags": {k: round(v / n, 4) for k, v in sorted(flag_counts.items())},
            "score_flags": {k: round(v / n, 4) for k, v in sorted(score_missing.items())},
        },
    }
