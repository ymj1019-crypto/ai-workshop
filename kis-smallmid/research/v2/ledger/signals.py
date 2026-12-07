"""Research signal ledger: every signal, including the ones never traded.

This book exists because the operational ledger can only answer "what did I
trade". The v1 post-mortem could not answer "how many signals did I reject and
why", which is the only input for the next design. Here every signal gets a row
whether it is entered, rejected at the universe, or skipped by a kill switch, and
the row later receives the forward path facts (MFE/MAE, 1R/2R reach) computed
from *later* bars. Using later bars here is legitimate: nothing in this book ever
feeds a decision, and the engine never reads it back into execution.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Dict, Iterable, List, Mapping, Optional


@dataclass
class SignalRecord:
    signal_id: str
    session: date
    code: str
    pattern: str
    sector: str
    ref_close: float
    adv20: float
    entered: bool = False
    reject_code: str = ""
    reject_stage: str = ""             # UNIVERSE | SIGNAL | EXEC | RISK | PIT
    entry_session: Optional[date] = None
    entry_price: float = 0.0
    entry_qty: int = 0
    exit_session: Optional[date] = None
    exit_price: float = 0.0
    exit_reason: str = ""
    ret_pct: Optional[float] = None
    mfe_pct: Optional[float] = None    # max favourable excursion, %
    mae_pct: Optional[float] = None    # max adverse excursion, %
    hit_1r: Optional[bool] = None
    hit_2r: Optional[bool] = None
    horizon: int = 20
    fwd_return_pct: Optional[float] = None
    features: Mapping[str, float] = field(default_factory=dict)

    def as_row(self) -> dict:
        d = self.__dict__.copy()
        d["session"] = self.session.isoformat()
        d["entry_session"] = self.entry_session.isoformat() if self.entry_session else ""
        d["exit_session"] = self.exit_session.isoformat() if self.exit_session else ""
        d["features"] = ";".join(f"{k}={v:.4g}" for k, v in sorted(self.features.items()))
        return d


class SignalLedger:
    """Append-only research book. No cash, no slots, no orders."""

    __slots__ = ("_rows", "_by_id", "_rejects")

    def __init__(self) -> None:
        self._rows: List[SignalRecord] = []
        self._by_id: Dict[str, SignalRecord] = {}
        self._rejects: Dict[str, int] = {}

    # -- write -----------------------------------------------------------
    def record(self, rec: SignalRecord) -> SignalRecord:
        if rec.signal_id in self._by_id:
            return self._by_id[rec.signal_id]          # idempotent by signal id
        self._rows.append(rec)
        self._by_id[rec.signal_id] = rec
        return rec

    def reject(self, *, signal_id: str, session: date, code: str, pattern: str,
               stage: str, code_reason: str, sector: str = "", ref_close: float = 0.0,
               adv20: float = 0.0, features: Optional[Mapping[str, float]] = None) -> SignalRecord:
        rec = SignalRecord(signal_id=signal_id, session=session, code=code, pattern=pattern,
                           sector=sector, ref_close=ref_close, adv20=adv20,
                           entered=False, reject_code=code_reason, reject_stage=stage,
                           features=features or {})
        self._rejects[code_reason] = self._rejects.get(code_reason, 0) + 1
        return self.record(rec)

    def mark_entry(self, signal_id: str, *, entry_session: date, price: float, qty: int) -> None:
        r = self._by_id[signal_id]
        r.entered, r.entry_session, r.entry_price, r.entry_qty = True, entry_session, price, qty

    def mark_exit(self, signal_id: str, *, exit_session: date, price: float, reason: str,
                  ret_pct: float) -> None:
        r = self._by_id[signal_id]
        r.exit_session, r.exit_price, r.exit_reason, r.ret_pct = exit_session, price, reason, ret_pct

    def mark_path(self, signal_id: str, *, mfe_pct: float, mae_pct: float,
                  hit_1r: bool, hit_2r: bool, fwd_return_pct: float, horizon: int) -> None:
        r = self._by_id[signal_id]
        r.mfe_pct, r.mae_pct = mfe_pct, mae_pct
        r.hit_1r, r.hit_2r = hit_1r, hit_2r
        r.fwd_return_pct, r.horizon = fwd_return_pct, horizon

    # -- read ------------------------------------------------------------
    @property
    def rows(self) -> List[SignalRecord]:
        return list(self._rows)

    def __len__(self) -> int:
        return len(self._rows)

    def entered(self) -> List[SignalRecord]:
        return [r for r in self._rows if r.entered]

    def rejected(self) -> List[SignalRecord]:
        return [r for r in self._rows if not r.entered]

    def reject_counts(self) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for r in self._rows:
            if not r.entered and r.reject_code:
                out[r.reject_code] = out.get(r.reject_code, 0) + 1
        return dict(sorted(out.items(), key=lambda kv: (-kv[1], kv[0])))

    def reject_rate(self) -> float:
        if not self._rows:
            return 0.0
        return len(self.rejected()) / len(self._rows)

    def by_pattern(self) -> Dict[str, dict]:
        out: Dict[str, dict] = {}
        for r in self._rows:
            d = out.setdefault(r.pattern, {"n": 0, "entered": 0, "rejected": 0})
            d["n"] += 1
            d["entered" if r.entered else "rejected"] += 1
        return out

    def path_summary(self) -> dict:
        rows = [r for r in self._rows if r.mfe_pct is not None]
        if not rows:
            return {"n": 0}
        import statistics as st
        return {
            "n": len(rows),
            "mfe_median": st.median(r.mfe_pct for r in rows),
            "mae_median": st.median(r.mae_pct for r in rows),
            "hit_1r_rate": sum(bool(r.hit_1r) for r in rows) / len(rows),
            "hit_2r_rate": sum(bool(r.hit_2r) for r in rows) / len(rows),
            "fwd_mean": st.fmean(r.fwd_return_pct for r in rows
                                 if r.fwd_return_pct is not None) if rows else None,
        }

    def to_rows(self) -> List[dict]:
        return [r.as_row() for r in self._rows]

    # deliberate: no cash, no positions, no orders in this class
