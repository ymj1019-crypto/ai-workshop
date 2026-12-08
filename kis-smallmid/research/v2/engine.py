"""Backtest engine: one session loop, no hidden state.

Session order (identical for every fill mode)
    1 corporate actions reach the position
    2 opening: gap stops and exits decided at the previous close
    3 entries: previous session's signals, gated and sized now
    4 intraday: stop before target (bar order is unknowable, so it is fixed)
    5 close: mark to market, evaluate exits for tomorrow, update kill switches

Every decision sees only what the sequence above makes available:
    * entry at the open uses the open price and the *previous* session's features,
    * the gate state is the previous session's,
    * the day's high/low/close are used only after entries are done.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import pandas as pd

from .config import Config
from .data_loader import KST
from .costs import CostModel
from .diagnostics import compute_paths
from .errors import DataUnavailable
from .execution import Bar, ExecutionEngine, FillMode, FillResult, OrderRequest
from .ledger.operational import OperationalLedger
from .ledger.signals import SignalLedger, SignalRecord
from .metrics import compute_metrics
from .portfolio import Portfolio
from .regime import IndexGate
from .risk import KillSwitch, RiskManager
from .strategy_base import Signal, Strategy, StrategyContext
from .pit_universe import UniverseRow, build_universe, apply_exclusions, v3_top60_proxy


# ---------------------------------------------------------------------------
# panel
# ---------------------------------------------------------------------------
class MarketPanel:
    """Per-session row access without holding a second copy of the frame."""

    def __init__(self, frame: pd.DataFrame):
        if frame.empty:
            raise DataUnavailable("empty feature frame")
        self.frame = frame.sort_values(["session_date", "code"], kind="mergesort")
        self.sessions = sorted(self.frame["session_date"].unique())
        self.index = {d: i for i, d in enumerate(self.sessions)}
        self._groups = self.frame.groupby("session_date", sort=True)
        self._delist = {}
        if "delisting_date" in self.frame.columns:
            sub = self.frame[["code", "delisting_date"]].dropna().drop_duplicates("code")
            self._delist = {c: d for c, d in zip(sub["code"], sub["delisting_date"])}
        self._name = {}
        if "name" in self.frame.columns:
            sub = self.frame[["code", "name"]].drop_duplicates("code")
            self._name = {c: n for c, n in zip(sub["code"], sub["name"])}

    def day_df(self, session: date):
        try:
            return self._groups.get_group(session)
        except KeyError:
            return self.frame.iloc[0:0]

    def day(self, session: date) -> Dict[str, object]:
        return {r.code: r for r in self.day_df(session).itertuples(index=False)}

    def prev(self, session: date) -> Optional[date]:
        i = self.index.get(session)
        if i is None or i == 0:
            return None
        return self.sessions[i - 1]

    def delist_date(self, code: str) -> Optional[date]:
        return self._delist.get(code)

    def bar(self, code: str, session: date) -> Optional[Bar]:
        g = self.day(session)
        r = g.get(code)
        if r is None:
            return None
        return Bar(code=code, session=session, open=float(r.open), high=float(r.high),
                   low=float(r.low), close=float(r.close), volume=int(r.volume),
                   amount=float(r.amount), valid=bool(r.valid_bar))


@dataclass
class BacktestResult:
    cfg: Config
    strategy: str
    start: date
    end: date
    nav: List[Tuple[date, float]]
    ledger: OperationalLedger
    signals: SignalLedger
    trades: List[dict]
    rejects: Dict[str, int]
    metrics: dict
    kill_events: List[dict]
    unrealized_at_end: float
    fill_mode: str
    provenance: Dict[str, int]
    notes: List[str] = field(default_factory=list)
    daily_nav: List[dict] = field(default_factory=list)

    def marks(self) -> Dict[str, float]:
        return {c: p.avg_price for c, p in self.ledger.positions.items()}


class BacktestEngine:
    def __init__(self, cfg: Config, frame: pd.DataFrame, strategy: Strategy, *,
                 costs: Optional[CostModel] = None,
                 execution: Optional[ExecutionEngine] = None,
                 gate: Optional[IndexGate] = None,
                 index_close: Optional[Mapping[date, float]] = None,
                 sector_tagger=None,
                 base_cash: Optional[float] = None,
                 allow_tag_lookahead: bool = True,
                 v3_lookup: Optional[Callable[[date], set]] = None,
                 protina: Optional[Sequence[str]] = None):
        self.cfg = cfg
        self.panel = MarketPanel(frame)
        self.frame = self.panel.frame
        self.strategy = strategy
        self.costs = costs or CostModel(cfg)
        self.fee = cfg["B_FEE"]
        self.execution = execution or ExecutionEngine(cfg, self.costs)
        self.gate = gate or (IndexGate(index_close, cfg["M_MA_LEN"], cfg["M_HYST_DAYS"])
                             if index_close else None)
        self.base_cash = float(base_cash if base_cash is not None else cfg["B_BASE"])
        self.allow_tag_lookahead = allow_tag_lookahead
        self.v3_lookup = v3_lookup
        self.protina = set(protina or PROTINA)
        self.risk = RiskManager(cfg)
        self.prepared = self.strategy.prepare(self.frame, cfg)
        self.first_seen = (self.frame.groupby("code", sort=True)["session_date"].min().to_dict())
        self.notes: List[str] = []
        if allow_tag_lookahead:
            self.notes.append("TAG_LOOKAHEAD: sector tags come from a single snapshot; "
                              "using them before their date is a known bias (recorded, not hidden).")

    # -- helpers ---------------------------------------------------------
    def _universe(self, session: date) -> tuple[dict, dict, dict]:
        day_df = self.panel.day_df(session)
        res = build_universe(day_df, self.cfg, session=session,
                             session_index=self.panel.index,
                             first_seen=self.first_seen,
                             allow_tag_lookahead=self.allow_tag_lookahead)
        v3 = (self.v3_lookup(session) or set()) if self.v3_lookup else set()
        rows, rej = apply_exclusions(res.rows, v3=v3, protina=self.protina)
        return rows, dict(res.rejects) | dict(rej), {"overlap": res.overlap_ratio,
                                                     "tag_lookahead": res.tag_lookahead_used}

    def _nav_open(self, day: Mapping[str, object]) -> float:
        total = self.portfolio.ledger.cash
        for code, pos in self.portfolio.ledger.positions.items():
            r = day.get(code)
            px = float(getattr(r, "open", 0.0)) if r is not None else 0.0
            total += pos.qty * (px if px > 0 else self.portfolio.marks.get(code, pos.avg_price))
        return total

    def _sell(self, code: str, qty: int, price: float, session: date, reason: str,
              order_id: str) -> Optional[float]:
        pos = self.portfolio.ledger.positions.get(code)
        if pos is None:
            return None
        qty = min(qty if qty > 0 else pos.qty, pos.qty)
        if qty <= 0:
            return None
        if order_id in self.portfolio.ledger._applied:
            return None
        if order_id not in self.portfolio.ledger.orders:
            if not self.portfolio.ledger.reserve_order(order_id, code=code, side="SELL",
                                                       qty=qty, session=session, reason=reason):
                return None
        cost = self.costs.sell(price, qty, pos.market, session, pos.entry_nav)
        realized = self.portfolio.ledger.apply_sell(
            order_id=order_id, code=code, qty=qty, price=price, fee=cost.fee,
            tax=cost.tax, session=session, reason=reason)
        sig_id = pos.signal_id
        self._trade_log.append({
            "session": session.isoformat(), "code": code, "side": "SELL", "qty": qty,
            "price": price, "reason": reason, "realized": realized,
            "pattern": pos.pattern, "sector": pos.sector,
        })
        if pos.qty == 0 and sig_id:
            rec = self._signal_index.get(sig_id)
            if rec is not None:
                ret = price / rec.entry_price - 1 if rec.entry_price else 0.0
                self.signals.mark_exit(sig_id, exit_session=session, price=price,
                                       reason=reason, ret_pct=ret)
            for e in self.kill.on_trade(session, realized):
                self._kill_events.extend(self.kill.events[-1:])
        return realized

    # -- main ------------------------------------------------------------
    def run(self, *, start: Optional[date] = None, end: Optional[date] = None,
            progress: Optional[Callable[[date, int], None]] = None) -> BacktestResult:
        cfg = self.cfg
        start = start or date.fromisoformat(cfg["B_START"])
        end = end or date.fromisoformat(cfg["B_END"])
        sessions = [d for d in self.panel.sessions if start <= d <= end]
        if not sessions:
            raise DataUnavailable(f"no sessions between {start} and {end}")

        ledger = OperationalLedger(self.base_cash, max_positions=cfg["R_MAX_POSITIONS"])
        self.portfolio = Portfolio(ledger=ledger, cfg=cfg)
        self.signals = SignalLedger()
        self.kill = KillSwitch(cfg)
        self._trade_log: List[dict] = []
        self._signal_index: Dict[str, SignalRecord] = {}
        self._kill_events: List[dict] = []
        rejects: Dict[str, int] = {}
        daily_nav: List[dict] = []
        provenance = {"MEASURED": 0, "SYNTHETIC": 0}
        prev_day_nav = self.base_cash
        week_key: Optional[tuple] = None
        week_start_nav = self.base_cash
        prev_session: Optional[date] = None
        pending: List[Signal] = []
        pending_exits: Dict[str, str] = {}
        universe_prev: Dict[str, UniverseRow] = {}

        def bump(code: str, n: int = 1) -> None:
            rejects[code] = rejects.get(code, 0) + n

        for ordinal, session in enumerate(sessions):
            day = self.panel.day(session)
            if not day:
                continue
            idx = self.panel.index[session]
            # 1 corporate actions -> position
            self.portfolio.apply_actions(day)
            # 2 opening exits
            for code in list(self.portfolio.codes()):
                pos = self.portfolio.ledger.positions.get(code)
                if pos is None:
                    continue
                row = day.get(code)
                if row is None:
                    if self.panel.delist_date(code) == session:
                        self._sell(code, 0, 0.0, session, "DELIST_ZERO", f"{session}_{code}_DEL")
                        bump("X_DELIST_ZERO")
                    continue
                bar = Bar(code=code, session=session, open=float(row.open), high=float(row.high),
                          low=float(row.low), close=float(row.close), volume=int(row.volume),
                          amount=float(row.amount), valid=bool(row.valid_bar))
                reason = pending_exits.get(code, "")
                if not reason and bar.open > 0 and bar.open <= pos.stop:
                    reason = "GAP_STOP"
                if not reason:
                    continue
                req = OrderRequest(order_id=f"{session}_{code}_X", code=code, side="SELL",
                                   qty=pos.qty, session=session, ref_close=pos.avg_price,
                                   decision_ts=datetime.combine(session, time(9, 0), KST),
                                   adv20=pos.adv20)
                res = self.execution.exit(req, bar, stop_price=pos.stop if reason == "GAP_STOP" else None)
                if res.qty > 0:
                    self._sell(code, res.qty, res.price, session, reason, req.order_id)
                    self.portfolio.marks[code] = res.price
                else:
                    bump(res.reject_code or "X_UNFILLED")
            pending_exits = {}

            # 3 entries from the previous session's signals
            if pending:
                rows = universe_prev
                nav_open = self._nav_open(day)
                market_open = True
                if self.gate is not None and prev_session is not None:
                    try:
                        market_open = self.gate.allow_new(prev_session)
                    except KeyError:
                        market_open = False
                day_pnl = nav_open / prev_day_nav - 1 if prev_day_nav else 0.0
                week_pnl = nav_open / week_start_nav - 1 if week_start_nav else 0.0
                earned = 0
                for sig in pending:
                    sid = sig.signal_id
                    uni_row = rows.get(sig.code)
                    if uni_row is None:
                        self.signals.reject(signal_id=sid, session=sig.session, code=sig.code,
                                            pattern=sig.pattern, stage="UNIVERSE",
                                            code_reason="F_UNIVERSE", sector=sig.sector,
                                            ref_close=sig.ref_close, adv20=sig.adv20,
                                            features=sig.features)
                        continue
                    if sig.code in self.portfolio.ledger.positions:
                        self.signals.reject(signal_id=sid, session=sig.session, code=sig.code,
                                            pattern=sig.pattern, stage="RISK",
                                            code_reason="F_HELD", sector=sig.sector,
                                            ref_close=sig.ref_close, adv20=sig.adv20,
                                            features=sig.features)
                        bump("F_HELD")
                        continue
                    dec = self.risk.gate(
                        session=session, nav=nav_open, peak_nav=self.portfolio.ledger.peak_nav,
                        day_pnl_pct=day_pnl, week_pnl_pct=week_pnl,
                        loss_streak=self.kill.loss_streak, positions=self.portfolio.slots(),
                        sector=uni_row.sector, sector_counts=self.portfolio.sector_counts(),
                        earned_today=earned, market_open=market_open,
                        active_kills=self.kill.active(session))
                    if not dec.allowed:
                        self.signals.reject(signal_id=sid, session=sig.session, code=sig.code,
                                            pattern=sig.pattern, stage="RISK",
                                            code_reason=dec.reject_code, sector=sig.sector,
                                            ref_close=sig.ref_close, adv20=sig.adv20,
                                            features=sig.features)
                        bump(dec.reject_code)
                        continue
                    row = day.get(sig.code)
                    if row is None:
                        self.signals.reject(signal_id=sid, session=sig.session, code=sig.code,
                                            pattern=sig.pattern, stage="EXEC",
                                            code_reason="F_NO_BAR", sector=sig.sector,
                                            ref_close=sig.ref_close, adv20=sig.adv20)
                        bump("F_NO_BAR")
                        continue
                    stop_pct = cfg["X_SL_PCT"]
                    ref_price = float(getattr(row, "open", 0.0)) or sig.ref_close
                    sizing = self.risk.size(nav=nav_open, cash=self.portfolio.ledger.cash,
                                            price=ref_price * (1 + self.fee), stop_pct=stop_pct,
                                            adv20=uni_row.adv20, heat=self.portfolio.heat(),
                                            multiplier=self.risk.mdd_multiplier(nav_open, self.portfolio.ledger.peak_nav))
                    if not sizing.ok:
                        self.signals.reject(signal_id=sid, session=sig.session, code=sig.code,
                                            pattern=sig.pattern, stage="RISK",
                                            code_reason="F_SIZE", sector=sig.sector,
                                            ref_close=sig.ref_close, adv20=sig.adv20)
                        bump("F_SIZE")
                        continue
                    req = OrderRequest(order_id=f"{session}_{sig.code}_B", code=sig.code,
                                       side="BUY", qty=sizing.qty, session=session,
                                       ref_close=sig.ref_close,
                                       decision_ts=datetime.combine(session, time(9, 0), KST),
                                       adv20=uni_row.adv20, market=uni_row.market)
                    bar = Bar(code=sig.code, session=session, open=float(row.open),
                              high=float(row.high), low=float(row.low), close=float(row.close),
                              volume=int(row.volume), amount=float(row.amount),
                              valid=bool(row.valid_bar))
                    if not self.portfolio.ledger.reserve_order(
                            req.order_id, code=sig.code, side="BUY", qty=sizing.qty,
                            session=session, reason=f"ENTRY_{sig.pattern}"):
                        bump("X_DUPLICATE_ORDER")
                        continue
                    res = self.execution.entry(req, bar)
                    provenance[res.provenance] = provenance.get(res.provenance, 0) + 1
                    if res.qty <= 0:
                        self.portfolio.ledger.mark_order(req.order_id, state=res.status,
                                                         reject_code=res.reject_code)
                        self.signals.reject(signal_id=sid, session=sig.session, code=sig.code,
                                            pattern=sig.pattern, stage="EXEC",
                                            code_reason=res.reject_code, sector=sig.sector,
                                            ref_close=sig.ref_close, adv20=sig.adv20)
                        bump(res.reject_code or "X_UNFILLED")
                        continue
                    self.signals.record(SignalRecord(
                        signal_id=sid, session=sig.session, code=sig.code, pattern=sig.pattern,
                        sector=uni_row.sector, ref_close=sig.ref_close, adv20=uni_row.adv20,
                        features=dict(sig.features)))
                    fee = self.costs.buy(res.price, res.qty, uni_row.adv20).fee
                    pos = self.portfolio.ledger.apply_buy(
                        order_id=req.order_id, code=sig.code, qty=res.qty, price=res.price,
                        fee=fee, session=session, sector=uni_row.sector, pattern=sig.pattern,
                        stop=res.price * (1 - stop_pct), session_index=idx, nav_now=nav_open,
                        market=uni_row.market)
                    pos.signal_id = sid
                    pos.adv20 = uni_row.adv20
                    self._signal_index[sid] = self.signals._by_id[sid]
                    self.portfolio.marks[sig.code] = res.price
                    self.signals.mark_entry(sid, entry_session=session, price=res.price, qty=res.qty)
                    self._trade_log.append({"session": session.isoformat(), "code": sig.code,
                                            "side": "BUY", "qty": res.qty, "price": res.price,
                                            "reason": f"ENTRY_{sig.pattern}", "realized": 0.0,
                                            "pattern": sig.pattern, "sector": uni_row.sector})
                    earned += 1
                    nav_open = self._nav_open(day)

            # 4 intraday stop / target
            for code in list(self.portfolio.codes()):
                pos = self.portfolio.ledger.positions.get(code)
                if pos is None:
                    continue
                reason, price, qty = self.portfolio.stop_and_target(code, day)
                if not reason:
                    continue
                res_qty = qty if qty > 0 else pos.qty
                realized = self._sell(code, res_qty, price, session, reason, f"{session}_{code}_S")
                if reason == "TP1":
                    pos = self.portfolio.ledger.positions.get(code)
                    if pos is not None:
                        pos.tp1_done = True
                        pos.stop = pos.avg_price
                        self.portfolio.marks[code] = price
                elif pos.qty == 0:
                    self.portfolio.marks.pop(code, None)

            # 5 close
            self.portfolio.mark_day(day)
            nav_close = self.portfolio.nav()
            self.portfolio.ledger.record_nav(session, nav_close,
                                             exposure=self.portfolio.exposure())
            exposure = self.portfolio.exposure()
            unrealized = ledger.unrealized(self.portfolio.marks)
            daily_nav.append({
                "date": session,
                "nav_index": 100 * nav_close / self.base_cash,
                "cash_pct": ledger.cash / nav_close if nav_close > 0 else None,
                "exposure_pct": exposure if nav_close > 0 else None,
                # Fees not capitalized by the ledger, and other cash effects,
                # belong in the net realized component for reconciliation.
                "realized_pnl": (nav_close - self.base_cash - unrealized) / self.base_cash,
                "unrealized_pnl": unrealized / self.base_cash,
                "n_positions": len(ledger.positions),
                "notes": "nonpositive_nav" if nav_close <= 0 else "",
            })
            key = tuple(session.isocalendar()[:2])
            if key != week_key:
                week_key, week_start_nav = key, prev_day_nav
            day_pnl = nav_close / prev_day_nav - 1 if prev_day_nav else 0.0
            week_pnl = nav_close / week_start_nav - 1 if week_start_nav else 0.0
            for key_name in self.kill.on_day(session, nav_close, day_pnl):
                pass
            self.kill.on_week(session, week_pnl)
            self.kill.on_drawdown(session, nav_close, self.portfolio.ledger.peak_nav)

            # signals for tomorrow
            rows_u, _rej, _m = self._universe(session)
            for k, v in _rej.items():
                bump(k, v)
            ctx = StrategyContext(session=session, universe=rows_u, frame=self.prepared,
                                  cfg=cfg, gate_open=True)
            pending = self.strategy.generate(ctx)
            universe_prev = rows_u
            prev_day_nav = nav_close
            prev_session = session
            if progress is not None:
                progress(session, ordinal)

        # -- end of run -------------------------------------------------
        paths = compute_paths(self.frame, self.signals.rows, horizon=cfg["X_TIME_DAYS"],
                              stop_pct=cfg["X_SL_PCT"])
        for sid, stats in paths.items():
            rec = self.signals._by_id.get(sid)
            if rec is not None:
                self.signals.mark_path(sid, **stats)
        marks = dict(self.portfolio.marks)
        nav = list(self.portfolio.ledger.nav_history)
        unreal = self.portfolio.ledger.unrealized(marks)
        metrics = compute_metrics(nav=nav, ledger=self.portfolio.ledger, trades=self._trade_log,
                                 signals=self.signals, cfg=cfg, marks=marks,
                                 base_cash=self.base_cash)
        return BacktestResult(cfg=cfg, strategy=getattr(self.strategy, "name", "?"),
                              start=sessions[0], end=sessions[-1], nav=nav,
                              ledger=self.portfolio.ledger, signals=self.signals,
                              trades=self._trade_log, rejects=rejects, metrics=metrics,
                              kill_events=self.kill.events, unrealized_at_end=unreal,
                              fill_mode=self.execution.mode.value, provenance=provenance,
                              notes=list(self.notes), daily_nav=daily_nav)


PROTINA = frozenset("468530 950160 226950 310210 290650 141080 298380 086520".split())
