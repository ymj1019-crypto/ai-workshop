"""Portfolio accounting and exit-rule evaluation.

The book itself lives in ``ledger.operational``. This module owns the *policy*
that surrounds it: what a mark is, which exit rule fires at the close, how slots
and sector counts are derived, and how a corporate action reaches an open
position. Keeping valuation here (and not inside the ledger) is what lets the
research signal ledger be reconstructed independently.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .config import Config
from .ledger.operational import OperationalLedger, Position


@dataclass
class ExitDecision:
    code: str
    reason: str            # SL | GAP_STOP | TP1 | TRAIL | MA | TIME | MARKET | DELIST
    qty: int               # 0 = full remaining
    at_open: bool = True   # executed next session's open (or intraday for SL)


@dataclass
class Portfolio:
    ledger: OperationalLedger
    cfg: Config
    marks: Dict[str, float] = field(default_factory=dict)
    under_ma: Dict[str, int] = field(default_factory=dict)

    # -- valuation -------------------------------------------------------
    def nav(self) -> float:
        return self.ledger.nav(self.marks)

    def exposure(self) -> float:
        return self.ledger.exposure(self.marks)

    def heat(self) -> float:
        return self.ledger.heat()

    def slots(self) -> int:
        return len(self.ledger.positions)

    def sector_counts(self) -> Dict[str, int]:
        return self.ledger.sectors()

    def position(self, code: str) -> Optional[Position]:
        return self.ledger.positions.get(code)

    def codes(self) -> List[str]:
        return list(self.ledger.positions)

    def set_mark(self, code: str, price: float) -> None:
        if price > 0:
            self.marks[code] = float(price)

    def mark_day(self, day: Mapping[str, object]) -> None:
        """Mark every holding from the session's close (missing bar keeps last mark)."""
        for code in list(self.ledger.positions):
            row = day.get(code)
            if row is None:
                continue
            close = float(getattr(row, "close", 0.0))
            if close > 0:
                self.marks[code] = close

    # -- close-time exit policy -----------------------------------------
    def evaluate_exits(self, session: date, day: Mapping[str, object], *,
                       session_index: int, market_open: bool) -> Dict[str, str]:
        """Return {code: reason} for exits to execute at the next open."""
        cfg = self.cfg
        out: Dict[str, str] = {}
        for code, pos in self.ledger.positions.items():
            row = day.get(code)
            if row is None:
                out[code] = "NO_BAR"
                continue
            close = float(getattr(row, "close", 0.0))
            ma = float(getattr(row, "ma20", float("nan")))
            if close <= 0:
                continue
            pos.peak_close = max(pos.peak_close, close)
            held = session_index - pos.entry_index
            if not pos.tp1_done and cfg["X_TRAIL_START"] == "always":
                if close <= pos.peak_close * (1 - cfg["X_TRAIL_PCT"]):
                    out[code] = "TRAIL"
            if pos.tp1_done and cfg["X_TRAIL_START"] != "off":
                if close <= pos.peak_close * (1 - cfg["X_TRAIL_PCT"]):
                    out[code] = "TRAIL"
                    continue
            if ma == ma:  # not NaN
                self.under_ma[code] = self.under_ma.get(code, 0) + 1 if close < ma else 0
                if self.under_ma[code] >= cfg["X_MA_EXIT_DAYS"]:
                    out.setdefault(code, "MA")
            if held >= cfg["X_TIME_DAYS"]:
                out.setdefault(code, "TIME")
            if cfg["M_EXIT_ON_BREAK"] and not market_open:
                out.setdefault(code, "MARKET")
        return out

    # -- intraday stop / target -----------------------------------------
    def stop_and_target(self, code: str, day: Mapping[str, object]) -> Tuple[str, float, int]:
        """Return (reason, price, qty). qty=0 means "all remaining"."""
        pos = self.ledger.positions.get(code)
        if pos is None:
            return "", 0.0, 0
        row = day.get(code)
        if row is None:
            return "", 0.0, 0
        o = float(getattr(row, "open"))
        h = float(getattr(row, "high"))
        l = float(getattr(row, "low"))
        target = None if pos.tp1_done else pos.avg_price * (1 + self.cfg["X_TP1_PCT"])
        if l <= pos.stop:
            # stop first: the bar gives no ordering, so the conservative order wins
            price = o if o < pos.stop else pos.stop
            return "GAP_STOP" if o < pos.stop else "SL", price, 0
        if target is not None and h >= target:
            price = o if o > target else target
            qty = int(pos.qty * self.cfg["X_TP1_FRAC"]) if pos.qty > 1 else pos.qty
            return "TP1", price, max(1, min(qty, pos.qty))
        return "", 0.0, 0

    # -- corporate actions ----------------------------------------------
    def apply_actions(self, day: Mapping[str, object]) -> Dict[str, float]:
        """Apply split-like events to holdings. Returns {code: residual cash}."""
        out: Dict[str, float] = {}
        for code in list(self.ledger.positions):
            row = day.get(code)
            if row is None:
                continue
            if str(getattr(row, "action_kind", "")) != "SPLIT_LIKE":
                continue
            ratio = float(getattr(row, "action_share_ratio", 1.0) or 1.0)
            if abs(ratio - 1.0) < 1e-9:
                continue
            residual = self.ledger.apply_split(code, ratio)
            out[code] = residual
            self.marks.pop(code, None)
        return out

    # -- snapshots -------------------------------------------------------
    def state(self) -> dict:
        return {"ledger": self.ledger.to_state(), "marks": self.marks, "under_ma": self.under_ma}

    @classmethod
    def from_state(cls, state: Mapping, cfg: Config) -> "Portfolio":
        return cls(ledger=OperationalLedger.from_state(state["ledger"]), cfg=cfg,
                   marks=dict(state.get("marks", {})), under_ma=dict(state.get("under_ma", {})))
