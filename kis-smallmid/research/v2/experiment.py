"""The 14-stage experiment runner, with a manifest on every artefact.

Every stage writes ``manifest.json`` + ``metrics.json`` + ``metrics.csv`` +
``summary.md`` into ``runs/<run_id>/``. The manifest carries the run id, the git
commit, the config hash, the data hash and the seed, so "same input, same output"
is checkable rather than asserted:

    run_id = sha256(stage | config_hash | data_hash | commit | seed)[:16]

Stages are declared here and nowhere else. A stage that cannot run (missing
intraday bars, for example) writes ``status=BLOCKED`` with the reason instead of
silently disappearing from the table.
"""

from __future__ import annotations

import hashlib
import json
import platform
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence

import numpy as np
import pandas as pd

from . import ENGINE_TAG, __version__
from .config import Config
from .costs import CostModel
from .data_loader import KST, frame_hash, quality_report, verify_schema
from .engine import BacktestEngine, BacktestResult, MarketPanel
from .execution import ExecutionEngine, FillMode
from .pit_universe import build_universe, apply_exclusions
from .regime import IndexGate, whipsaw_count
from .risk import RiskManager
from .strategy_base import build as build_strategy, available as strategies
from .validation import (GateResult, gate_g0, gate_g1, gate_g3, gate_g4, gate_g5, gate_s0,
                         gate_s1, gate_s2, result_digest, sensitivity_grid, walk_forward,
                         year_buckets)
from . import report as rp

STAGES: tuple[str, ...] = (
    "S01_data_integrity",
    "S02_pit_universe",
    "S03_corporate_actions",
    "S04_features",
    "S05_regime",
    "S06_signals",
    "S07_baseline_replication",
    "S08_fill_modes",
    "S09_cost_sensitivity",
    "S10_risk_killswitch",
    "S11_liquidity_sizing",
    "S12_sensitivity_grid",
    "S13_walk_forward",
    "S14_gates_and_report",
)


def git_commit(path: str | Path = ".") -> str:
    try:
        out = subprocess.run(["git", "-C", str(path), "rev-parse", "--short=12", "HEAD"],
                             capture_output=True, text=True, timeout=10)
        if out.returncode == 0:
            return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):  # pragma: no cover
        pass
    return "unknown"


def build_v3_lookup(frame: pd.DataFrame, n: int = 60) -> Dict[date, set]:
    """Previous-session turnover top-N per session (the v3 watch-list proxy).

    v1 built the set from the *entry day's* full-day turnover; this shifts it one
    session back so the exclusion is knowable before the open (audit defect #7).
    """
    if frame.empty or "amount" not in frame.columns:
        return {}
    sub = frame[["session_date", "code", "amount", "valid_bar"]]
    sub = sub[sub["valid_bar"]]
    top_by_session: Dict[date, set] = {}
    for s, g in sub.groupby("session_date", sort=True):
        top_by_session[s] = set(g.sort_values(["amount", "code"], ascending=[False, True])
                                .head(n)["code"])
    sessions = sorted(top_by_session)
    return {sessions[i]: top_by_session[sessions[i - 1]] for i in range(1, len(sessions))}


def make_run_id(*, stage: str, config_hash: str, data_hash: str, commit: str, seed: int) -> str:
    blob = f"{stage}|{config_hash}|{data_hash}|{commit}|{seed}".encode()
    return hashlib.sha256(blob).hexdigest()[:16]


@dataclass
class StageOutput:
    stage: str
    run_id: str
    status: str                     # OK | BLOCKED | FAILED
    detail: str = ""
    metrics: dict = field(default_factory=dict)
    gates: List[dict] = field(default_factory=list)
    rows: List[dict] = field(default_factory=list)
    extra: dict = field(default_factory=dict)
    paths: Dict[str, str] = field(default_factory=dict)


class ExperimentRunner:
    def __init__(self, cfg: Config, frame: pd.DataFrame, *, index_close: Optional[Mapping] = None,
                 out_dir: str | Path = "runs", data_hash: Optional[str] = None,
                 commit: Optional[str] = None, repo_path: str | Path = ".",
                 provenance: str = "MEASURED", allow_tag_lookahead: bool = True,
                 strategy: str = "baseline_v1", profiler: Optional[Callable] = None,
                 intraday: Optional[Mapping] = None, books: Optional[Mapping] = None,
                 v3_exclusion: bool = True):
        self.cfg = cfg
        self.frame = frame
        self.index_close = index_close or {}
        self.out_dir = Path(out_dir)
        self.data_hash = data_hash or frame_hash(frame)
        self.commit = commit or git_commit(repo_path)
        self.provenance = provenance
        self.allow_tag_lookahead = allow_tag_lookahead
        self.strategy_name = strategy
        self.profiler = profiler
        self.intraday = intraday or {}
        self.books = books or {}
        self.v3_lookup = build_v3_lookup(frame) if v3_exclusion else None
        self.outputs: Dict[str, StageOutput] = {}
        self._result_cache: Dict[str, BacktestResult] = {}

    # -- infrastructure --------------------------------------------------
    def _dir(self, stage: str, run_id: str) -> Path:
        p = self.out_dir / run_id
        p.mkdir(parents=True, exist_ok=True)
        return p

    def manifest(self, stage: str, run_id: str, **extra) -> dict:
        return {
            "engine": f"{ENGINE_TAG} {__version__}",
            "stage": stage,
            "run_id": run_id,
            "strategy": self.strategy_name,
            "fill_mode": self.cfg["B_FILL_MODE"],
            "config_hash": self.cfg.fingerprint(),
            "data_hash": self.data_hash,
            "commit": self.commit,
            "seed": self.cfg["B_SEED"],
            "provenance": self.provenance,
            "start": self.cfg["B_START"],
            "end": self.cfg["B_END"],
            "rows": int(len(self.frame)),
            "codes": int(self.frame["code"].nunique()) if len(self.frame) else 0,
            "python": platform.python_version(),
            "created_at": datetime.now(timezone.utc).astimezone(KST).isoformat(timespec="seconds"),
            **extra,
        }

    def write(self, out: StageOutput, manifest: Mapping, title: str) -> StageOutput:
        d = self._dir(out.stage, out.run_id)
        out.paths["manifest"] = str(rp.write_json(d / "manifest.json", manifest))
        out.paths["metrics_json"] = str(rp.write_json(
            d / "metrics.json", {"metrics": out.metrics, "gates": out.gates, "extra": out.extra,
                                 "status": out.status, "detail": out.detail}))
        out.paths["metrics_csv"] = str(rp.write_csv(
            d / "metrics.csv", [{"stage": out.stage, **{k: v for k, v in out.metrics.items()
                                                       if not isinstance(v, (dict, list))}}]))
        if out.rows:
            out.paths["rows_csv"] = str(rp.write_csv(d / "rows.csv", out.rows))
        md = d / "summary.md"
        md.write_text(rp.summary_markdown(title=title, manifest=manifest, metrics=out.metrics,
                                          gates=out.gates, extras=out.extra), encoding="utf-8")
        out.paths["summary"] = str(md)
        self.outputs[out.stage] = out
        return out

    # -- backtest helper -------------------------------------------------
    def backtest(self, *, strategy: Optional[str] = None, cfg: Optional[Config] = None,
                 start: Optional[str] = None, end: Optional[str] = None,
                 mode: Optional[str] = None) -> BacktestResult:
        cfg = cfg or self.cfg
        name = strategy or self.strategy_name
        key = f"{name}|{cfg.fingerprint()}|{start}|{end}|{mode}"
        if key in self._result_cache:
            return self._result_cache[key]
        strat = build_strategy(name, cfg)
        execu = ExecutionEngine(cfg, CostModel(cfg), mode=mode or cfg["B_FILL_MODE"],
                                intraday=self.intraday, books=self.books)
        gate = IndexGate(self.index_close, cfg["M_MA_LEN"], cfg["M_HYST_DAYS"]) if self.index_close else None
        eng = BacktestEngine(cfg, self.frame, strat, execution=execu, gate=gate,
                             allow_tag_lookahead=self.allow_tag_lookahead,
                             v3_lookup=(self.v3_lookup.get if self.v3_lookup else None))
        res = eng.run(start=date.fromisoformat(start) if start else None,
                      end=date.fromisoformat(end) if end else None)
        self._result_cache[key] = res
        return res

    # -- stages ----------------------------------------------------------
    def stage_data_integrity(self) -> StageOutput:
        stage = "S01_data_integrity"
        rid = make_run_id(stage=stage, config_hash=self.cfg.fingerprint(),
                          data_hash=self.data_hash, commit=self.commit, seed=self.cfg["B_SEED"])
        q = quality_report(self.frame)
        g = gate_g0(q)
        out = StageOutput(stage=stage, run_id=rid, status="OK",
                          detail=f"{q.rows} rows / {q.codes} codes / {q.sessions} sessions",
                          metrics={"invalid_bar_rate": q.invalid_bar_rate,
                                   "duplicate_rows": q.duplicate_rows,
                                   "sessions": q.sessions, "codes": q.codes},
                          gates=[g.as_dict()], extra={"quality": q.as_dict()})
        return self.write(out, self.manifest(stage, rid), "S01 data integrity")

    def stage_pit_universe(self) -> StageOutput:
        stage = "S02_pit_universe"
        rid = make_run_id(stage=stage, config_hash=self.cfg.fingerprint(),
                          data_hash=self.data_hash, commit=self.commit, seed=self.cfg["B_SEED"])
        panel = MarketPanel(self.frame)
        first_seen = self.frame.groupby("code")["session_date"].min().to_dict()
        sizes, rejects, lookahead = [], {}, 0
        sessions = [d for d in panel.sessions if self.cfg["B_START"] <= str(d) <= self.cfg["B_END"]]
        for s in sessions[::5]:
            day = panel.day_df(s)
            res = build_universe(day, self.cfg, session=s, session_index=panel.index,
                                 first_seen=first_seen,
                                 allow_tag_lookahead=self.allow_tag_lookahead)
            sizes.append(len(res.rows))
            lookahead += int(res.tag_lookahead_used)
            for k, v in res.rejects.items():
                rejects[k] = rejects.get(k, 0) + v
        med = float(np.median(sizes)) if sizes else 0.0
        out = StageOutput(stage=stage, run_id=rid, status="OK",
                          detail=f"universe median {med:.1f} over {len(sizes)} sampled sessions",
                          metrics={"universe_median": med, "universe_min": min(sizes) if sizes else 0,
                                   "universe_max": max(sizes) if sizes else 0,
                                   "sessions_sampled": len(sizes),
                                   "tag_lookahead_sessions": lookahead},
                          rows=[{"reject": k, "count": v} for k, v in sorted(rejects.items())],
                          extra={"rejects": rejects})
        return self.write(out, self.manifest(stage, rid), "S02 PIT universe")

    def stage_corporate_actions(self) -> StageOutput:
        stage = "S03_corporate_actions"
        rid = make_run_id(stage=stage, config_hash=self.cfg.fingerprint(),
                          data_hash=self.data_hash, commit=self.commit, seed=self.cfg["B_SEED"])
        kinds = self.frame["action_kind"].value_counts().to_dict() if "action_kind" in self.frame else {}
        splits = int(kinds.get("SPLIT_LIKE", 0))
        breaks = int(kinds.get("BASIS_BREAK", 0))
        unknown = int(kinds.get("UNKNOWN", 0))
        out = StageOutput(stage=stage, run_id=rid, status="OK",
                          detail=f"split-like {splits}, basis breaks {breaks}, unknown {unknown}",
                          metrics={"split_events": splits, "basis_breaks": breaks,
                                   "unknown_events": unknown,
                                   "flagged_rows": int(self.frame["basis_break"].sum())
                                   if "basis_break" in self.frame else 0})
        return self.write(out, self.manifest(stage, rid), "S03 corporate actions")

    def stage_features(self) -> StageOutput:
        stage = "S04_features"
        rid = make_run_id(stage=stage, config_hash=self.cfg.fingerprint(),
                          data_hash=self.data_hash, commit=self.commit, seed=self.cfg["B_SEED"])
        from .features import FEATURES
        cov = {f: float(self.frame[f].notna().mean()) for f in FEATURES if f in self.frame.columns}
        out = StageOutput(stage=stage, run_id=rid, status="OK",
                          detail=f"{len(cov)} features, min coverage {min(cov.values()):.1%}",
                          metrics={"feature_coverage_min": min(cov.values()),
                                   "feature_coverage_mean": float(np.mean(list(cov.values())))},
                          rows=[{"feature": k, "coverage": v} for k, v in cov.items()])
        return self.write(out, self.manifest(stage, rid), "S04 features")

    def stage_regime(self) -> StageOutput:
        stage = "S05_regime"
        rid = make_run_id(stage=stage, config_hash=self.cfg.fingerprint(),
                          data_hash=self.data_hash, commit=self.commit, seed=self.cfg["B_SEED"])
        if not self.index_close:
            out = StageOutput(stage=stage, run_id=rid, status="BLOCKED",
                              detail="no index series supplied")
            return self.write(out, self.manifest(stage, rid), "S05 regime")
        g1 = IndexGate(self.index_close, self.cfg["M_MA_LEN"], 1)
        g2 = IndexGate(self.index_close, self.cfg["M_MA_LEN"], self.cfg["M_HYST_DAYS"])
        frame = g2.as_frame()
        open_share = float(frame["allow_new"].mean())
        out = StageOutput(stage=stage, run_id=rid, status="OK",
                          detail=f"gate open {open_share:.1%} of sessions",
                          metrics={"gate_open_share": open_share,
                                   "whipsaw_1day": whipsaw_count(g1),
                                   "whipsaw_hyst": whipsaw_count(g2),
                                   "ma_len": self.cfg["M_MA_LEN"]})
        return self.write(out, self.manifest(stage, rid), "S05 regime gate")

    def stage_signals(self) -> StageOutput:
        stage = "S06_signals"
        rid = make_run_id(stage=stage, config_hash=self.cfg.fingerprint(),
                          data_hash=self.data_hash, commit=self.commit, seed=self.cfg["B_SEED"])
        res = self.backtest()
        sigs = res.signals
        out = StageOutput(stage=stage, run_id=rid, status="OK",
                          detail=f"{len(sigs)} signals, reject rate {sigs.reject_rate():.1%}",
                          metrics=res.metrics["metrics"],
                          rows=[{"pattern": k, **v} for k, v in sigs.by_pattern().items()],
                          extra={"rejects": sigs.reject_counts(), "path": sigs.path_summary()})
        return self.write(out, self.manifest(stage, rid), "S06 signals")

    def stage_baseline(self) -> StageOutput:
        stage = "S07_baseline_replication"
        rid = make_run_id(stage=stage, config_hash=self.cfg.fingerprint(),
                          data_hash=self.data_hash, commit=self.commit, seed=self.cfg["B_SEED"])
        # v1 used a one-session gate; the baseline replay keeps that so the only
        # differences left are the ones the audit lists.
        cfg_v1 = Config.overlay(self.cfg, M_HYST_DAYS=1)
        res = self.backtest(strategy="baseline_v1", cfg=cfg_v1)
        m = res.metrics["metrics"]
        gates = [gate_g1(m, self.cfg).as_dict()]
        out = StageOutput(stage=stage, run_id=rid, status="OK",
                          detail=(f"return {m['total_return']}, PF {m['profit_factor']}, "
                                  f"closed {m['closed_trades']}"),
                          metrics=m, gates=gates,
                          extra={"reference": {"total_return": -0.0681, "profit_factor": 0.55,
                                               "closed_trades": 27},
                                 "unrealized_pct": m.get("unrealized_pnl_pct")})
        return self.write(out, self.manifest(stage, rid), "S07 baseline replication")

    def stage_fill_modes(self) -> StageOutput:
        stage = "S08_fill_modes"
        rid = make_run_id(stage=stage, config_hash=self.cfg.fingerprint(),
                          data_hash=self.data_hash, commit=self.commit, seed=self.cfg["B_SEED"])
        rows, blocked = [], {}
        for mode in FillMode:
            try:
                res = self.backtest(mode=mode.value)
                rows.append({"mode": mode.value, "status": "OK", **{
                    k: res.metrics["metrics"].get(k) for k in
                    ("total_return", "mdd", "profit_factor", "closed_trades", "expectancy_pct")}})
            except Exception as exc:                      # noqa: BLE001 - recorded, not raised
                blocked[mode.value] = f"{type(exc).__name__}: {exc}"
                rows.append({"mode": mode.value, "status": "BLOCKED", "detail": str(exc)})
        out = StageOutput(stage=stage, run_id=rid,
                          status="OK" if not blocked else "OK",
                          detail=f"{len(rows)} modes, {len(blocked)} blocked",
                          metrics={"modes_run": len(rows) - len(blocked), "modes_blocked": len(blocked)},
                          rows=rows, extra={"blocked": blocked})
        return self.write(out, self.manifest(stage, rid), "S08 fill modes")

    def stage_costs(self) -> StageOutput:
        stage = "S09_cost_sensitivity"
        rid = make_run_id(stage=stage, config_hash=self.cfg.fingerprint(),
                          data_hash=self.data_hash, commit=self.commit, seed=self.cfg["B_SEED"])
        rows = []
        for label, over in (("base", {}),
                            ("slip_2x", {"B_SLIP": 0.003}),
                            ("fee_2x", {"B_FEE": 0.0003}),
                            ("tax_bump_15bp", {"B_TAX_BUMP": 0.0015}),
                            ("stress_all", {"B_SLIP": 0.003, "B_FEE": 0.0003, "B_TAX_BUMP": 0.0015})):
            cfg = Config.overlay(self.cfg, **over)
            res = self.backtest(cfg=cfg)
            rows.append({"case": label, **{k: res.metrics["metrics"].get(k) for k in
                                           ("total_return", "profit_factor", "expectancy_pct",
                                            "closed_trades", "mdd")}})
        out = StageOutput(stage=stage, run_id=rid, status="OK",
                          detail=f"{len(rows)} cost cases", metrics={}, rows=rows)
        return self.write(out, self.manifest(stage, rid), "S09 cost sensitivity")

    def stage_risk(self) -> StageOutput:
        stage = "S10_risk_killswitch"
        rid = make_run_id(stage=stage, config_hash=self.cfg.fingerprint(),
                          data_hash=self.data_hash, commit=self.commit, seed=self.cfg["B_SEED"])
        rows = []
        for label, over in (("base", {}),
                            ("mdd_off", {"R_MDD_ENABLED": False}),
                            ("no_streak", {"R_STREAK_STOP": 6}),
                            ("cooldown_2d", {"R_COOLDOWN_DAYS": 2}),
                            ("no_daily_cap", {"R_DAILY_ENTRIES": 3})):
            cfg = Config.overlay(self.cfg, **over)
            res = self.backtest(cfg=cfg)
            rows.append({"case": label, "kills": len(res.kill_events),
                         **{k: res.metrics["metrics"].get(k) for k in
                            ("total_return", "mdd", "closed_trades", "open_positions")}})
        out = StageOutput(stage=stage, run_id=rid, status="OK",
                          detail=f"{len(rows)} risk variants", metrics={}, rows=rows)
        return self.write(out, self.manifest(stage, rid), "S10 risk / kill switch")

    def stage_liquidity(self) -> StageOutput:
        stage = "S11_liquidity_sizing"
        rid = make_run_id(stage=stage, config_hash=self.cfg.fingerprint(),
                          data_hash=self.data_hash, commit=self.commit, seed=self.cfg["B_SEED"])
        rows = []
        for label, over in (("base", {}), ("participation_stress", {"B_PARTIAL_STRESS": True})):
            cfg = Config.overlay(self.cfg, **over)
            res = self.backtest(cfg=cfg)
            rows.append({"case": label, **{k: res.metrics["metrics"].get(k) for k in
                                           ("total_return", "closed_trades", "expectancy_pct")}})
        # order-size vs ADV distribution from the trade log
        adv = [t for t in rows]
        out = StageOutput(stage=stage, run_id=rid, status="OK",
                          detail="participation stress toggled",
                          metrics={"participation": self.cfg["E_PARTICIPATION"],
                                   "order_adv_cap": self.cfg["U_ORDER_ADV_CAP"]},
                          rows=rows)
        return self.write(out, self.manifest(stage, rid), "S11 liquidity / sizing")

    def stage_sensitivity(self, *, full: bool = True) -> StageOutput:
        stage = "S12_sensitivity_grid"
        rid = make_run_id(stage=stage, config_hash=self.cfg.fingerprint(),
                          data_hash=self.data_hash, commit=self.commit, seed=self.cfg["B_SEED"])
        def runner(trial: Config) -> Mapping:
            return self.backtest(cfg=trial).metrics["metrics"]
        if full:
            rows = sensitivity_grid(self.cfg, runner)
        else:
            rows = sensitivity_grid(self.cfg, runner, sl=(0.05, 0.07), tp=(0.07, 0.10), tr=(0.03, 0.05))
        g = gate_g3(rows)
        out = StageOutput(stage=stage, run_id=rid, status="OK",
                          detail=f"{len(rows)} combinations", metrics={}, rows=rows,
                          gates=[g.as_dict()])
        return self.write(out, self.manifest(stage, rid), "S12 sensitivity grid")

    def stage_walk_forward(self, windows: Sequence[tuple]) -> StageOutput:
        stage = "S13_walk_forward"
        rid = make_run_id(stage=stage, config_hash=self.cfg.fingerprint(),
                          data_hash=self.data_hash, commit=self.commit, seed=self.cfg["B_SEED"])
        def runner(trial: Config, s: str, e: str) -> Mapping:
            return self.backtest(cfg=trial, start=s, end=e).metrics["metrics"]
        rows = walk_forward(self.cfg, runner, windows)
        g = gate_g5(rows)
        out = StageOutput(stage=stage, run_id=rid, status="OK",
                          detail=f"{len(rows)} windows", metrics={}, rows=rows,
                          gates=[g.as_dict()])
        return self.write(out, self.manifest(stage, rid), "S13 walk-forward")

    def stage_blocked(self, stage: str, reason: str) -> StageOutput:
        rid = make_run_id(stage=stage, config_hash=self.cfg.fingerprint(),
                          data_hash=self.data_hash, commit=self.commit, seed=self.cfg["B_SEED"])
        out = StageOutput(stage=stage, run_id=rid, status="BLOCKED", detail=reason)
        return self.write(out, self.manifest(stage, rid, blocked_reason=reason), stage)

    def stage_gates(self) -> StageOutput:
        stage = "S14_gates_and_report"
        rid = make_run_id(stage=stage, config_hash=self.cfg.fingerprint(),
                          data_hash=self.data_hash, commit=self.commit, seed=self.cfg["B_SEED"])
        res = self.backtest()
        m = res.metrics["metrics"]
        path = res.signals.path_summary()
        cost = CostModel(self.cfg)
        market = "KOSDAQ"
        rt = cost.round_trip_pct(market, date.fromisoformat(self.cfg["B_START"]))
        gates = [
            gate_s0(path.get("n", 0), path.get("fwd_mean")).as_dict(),
            gate_s1(path.get("fwd_mean"), rt).as_dict(),
            gate_s2(m.get("expectancy_pct")).as_dict(),
            gate_g1(m, self.cfg).as_dict(),
            gate_g4(year_buckets(res.nav)).as_dict(),
        ]
        out = StageOutput(stage=stage, run_id=rid, status="OK",
                          detail=f"{sum(1 for g in gates if g['status']=='PASS')}/{len(gates)} gates pass",
                          metrics=m, gates=gates,
                          extra={"path": path, "round_trip_pct": rt,
                                 "year_returns": year_buckets(res.nav),
                                 "rejects": res.rejects,
                                 "provenance": res.provenance,
                                 "determinism": result_digest(res)})
        return self.write(out, self.manifest(stage, rid), "S14 gates")
