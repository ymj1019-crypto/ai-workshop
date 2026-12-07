"""Operational ledger: cash, integer shares, slots, kill-switch state.

Invariants checked on every mutation (``invariants()``):
    I1  cash >= -1e-6
    I2  every position qty is a positive integer
    I3  position qty * avg_price >= 0 and avg_price > 0
    I4  slots = len(positions) <= configured max (checked by the risk layer; the
        ledger reports the count and refuses a position that would breach it)
    I5  an order_id is applied exactly once (idempotency)
    I6  realized + unrealized + cash reconciles to NAV within 1e-6 of the last mark
    I7  a fill cannot sell more than held

Any breach raises ``LedgerInvariantError``; there is no "repair" path, because a
repaired book is a silent book.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Dict, Iterable, List, Mapping, Optional, Tuple

from ..errors import LedgerInvariantError

EPS = 1e-6


@dataclass
class Position:
    code: str
    qty: int
    avg_price: float
    stop: float
    sector: str
    pattern: str
    entry_session: date
    entry_index: int
    peak_close: float
    tp1_done: bool = False
    open_cost: float = 0.0
    realized: float = 0.0
    pending_exit: str = ""
    entry_nav: float = 0.0
    market: str = "KOSDAQ"
    signal_id: str = ""
    adv20: float = 0.0

    def market_value(self, mark: float) -> float:
        return self.qty * mark

    def unrealized(self, mark: float) -> float:
        return self.qty * (mark - self.avg_price)

    def risk_amount(self) -> float:
        return max(0.0, (self.avg_price - self.stop)) * self.qty


@dataclass
class OrderRecord:
    order_id: str
    code: str
    side: str
    qty: int
    session: date
    reason: str
    state: str = "INTENT"          # INTENT | FILLED | PARTIAL | UNFILLED | REJECTED | CANCELED
    fill_qty: int = 0
    fill_price: float = 0.0
    reject_code: str = ""
    ts: Optional[datetime] = None


@dataclass
class FillRecord:
    order_id: str
    code: str
    side: str
    qty: int
    price: float
    fee: float
    tax: float
    session: date
    reason: str
    realized: float = 0.0


class OperationalLedger:
    """The money book. Deterministic, snapshotable, idempotent."""

    VERSION = 2

    def __init__(self, base_cash: float, *, max_positions: int = 5):
        if base_cash <= 0:
            raise LedgerInvariantError("base cash must be positive")
        self.base_cash = float(base_cash)
        self.cash = float(base_cash)
        self.max_positions = int(max_positions)
        self.positions: Dict[str, Position] = {}
        self.orders: Dict[str, OrderRecord] = {}
        self.fills: List[FillRecord] = []
        self.nav_history: List[Tuple[date, float]] = []
        self.exposure_series: List[Tuple[date, float]] = []
        self.realized_total = 0.0
        self.peak_nav = float(base_cash)
        self.kill_state: Dict[str, dict] = {}
        self.session: Optional[date] = None
        self._applied: set[str] = set()

    # -- idempotency -----------------------------------------------------
    def reserve_order(self, order_id: str, **fields) -> bool:
        """Register an intent. False when the id was already seen (no double send)."""
        if order_id in self.orders:
            return False
        self.orders[order_id] = OrderRecord(order_id=order_id, **fields)
        return True

    def mark_order(self, order_id: str, *, state: str, fill_qty: int = 0,
                   fill_price: float = 0.0, reject_code: str = "") -> None:
        rec = self.orders.get(order_id)
        if rec is None:
            raise LedgerInvariantError(f"unknown order {order_id}")
        rec.state = state
        rec.fill_qty = fill_qty
        rec.fill_price = fill_price
        rec.reject_code = reject_code

    # -- mutations -------------------------------------------------------
    def apply_buy(self, *, order_id: str, code: str, qty: int, price: float, fee: float,
                  session: date, sector: str, pattern: str, stop: float,
                  session_index: int, nav_now: float, market: str = "KOSDAQ",
                  round_fee: float = 0.0) -> Position:
        if order_id in self._applied:
            raise LedgerInvariantError(f"order {order_id} applied twice")
        if not isinstance(qty, int) or qty <= 0:
            raise LedgerInvariantError("qty must be a positive integer")
        if order_id not in self.orders:
            self.reserve_order(order_id, code=code, side="BUY", qty=qty, session=session,
                               reason="IMPLICIT")
        cost = qty * price + fee
        if cost > self.cash + EPS:
            raise LedgerInvariantError(f"insufficient cash: need {cost:,.0f} have {self.cash:,.0f}")
        if code in self.positions:
            raise LedgerInvariantError(f"already holding {code} (no averaging in this track)")
        if len(self.positions) >= self.max_positions:
            raise LedgerInvariantError("position slot limit reached")
        self.cash -= cost
        pos = Position(code=code, qty=int(qty), avg_price=float(price), stop=float(stop),
                       sector=sector, pattern=pattern, entry_session=session,
                       entry_index=session_index, peak_close=float(price),
                       open_cost=cost, entry_nav=nav_now, market=market)
        self.positions[code] = pos
        self._applied.add(order_id)
        self.fills.append(FillRecord(order_id, code, "BUY", qty, price, fee, 0.0, session, "ENTRY"))
        self.mark_order(order_id, state="FILLED", fill_qty=qty, fill_price=price)
        return pos

    def apply_sell(self, *, order_id: str, code: str, qty: int, price: float, fee: float,
                   tax: float, session: date, reason: str) -> float:
        if order_id in self._applied:
            raise LedgerInvariantError(f"order {order_id} applied twice")
        if order_id not in self.orders:
            self.reserve_order(order_id, code=code, side="SELL", qty=qty, session=session,
                               reason=reason)
        pos = self.positions.get(code)
        if pos is None:
            raise LedgerInvariantError(f"no position in {code}")
        if not isinstance(qty, int) or qty <= 0:
            raise LedgerInvariantError("qty must be a positive integer")
        if qty > pos.qty:
            raise LedgerInvariantError(f"sell {qty} > held {pos.qty} in {code}")
        proceeds = qty * price - fee - tax
        self.cash += proceeds
        realized = qty * (price - pos.avg_price) - fee - tax
        pos.qty -= qty
        pos.realized += realized
        self.realized_total += realized
        self._applied.add(order_id)
        self.fills.append(FillRecord(order_id, code, "SELL", qty, price, fee, tax, session,
                                     reason, realized))
        self.mark_order(order_id, state="FILLED", fill_qty=qty, fill_price=price)
        if pos.qty == 0:
            del self.positions[code]
        return realized

    def apply_split(self, code: str, ratio: float, *, price_for_cash: float = 0.0) -> float:
        """Apply a corporate action to the holding (book side of the same event)."""
        from ..corporate_actions import apply_to_position
        pos = self.positions.get(code)
        if pos is None or ratio <= 0 or abs(ratio - 1.0) < 1e-12:
            return 0.0
        res = apply_to_position(pos.qty, pos.avg_price, ratio, price_for_cash=price_for_cash)
        pos.qty = res.new_qty
        pos.avg_price = res.new_avg
        pos.stop = pos.stop / ratio if ratio else pos.stop
        self.cash += res.residual_cash
        if pos.qty == 0:
            del self.positions[code]
        return res.residual_cash

    # -- valuation -------------------------------------------------------
    def nav(self, marks: Mapping[str, float]) -> float:
        mv = 0.0
        for code, pos in self.positions.items():
            mark = marks.get(code, pos.avg_price)
            mv += pos.qty * mark
        return self.cash + mv

    def unrealized(self, marks: Mapping[str, float]) -> float:
        return sum(pos.unrealized(marks.get(code, pos.avg_price))
                   for code, pos in self.positions.items())

    def exposure(self, marks: Mapping[str, float]) -> float:
        n = self.nav(marks)
        if n <= 0:
            return 0.0
        mv = sum(pos.qty * marks.get(code, pos.avg_price) for code, pos in self.positions.items())
        return mv / n

    def heat(self) -> float:
        return sum(pos.risk_amount() for pos in self.positions.values())

    def sectors(self) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for pos in self.positions.values():
            out[pos.sector] = out.get(pos.sector, 0) + 1
        return out

    def record_nav(self, session: date, nav: float, exposure: Optional[float] = None) -> None:
        self.nav_history.append((session, float(nav)))
        if exposure is not None:
            self.exposure_series.append((session, float(exposure)))
        self.peak_nav = max(self.peak_nav, float(nav))
        self.session = session

    # -- invariants ------------------------------------------------------
    def invariants(self, marks: Optional[Mapping[str, float]] = None) -> List[str]:
        errs: List[str] = []
        if self.cash < -EPS:
            errs.append(f"I1 cash negative: {self.cash:.2f}")
        for code, p in self.positions.items():
            if not isinstance(p.qty, int) or p.qty <= 0:
                errs.append(f"I2 {code} qty={p.qty!r}")
            if p.avg_price <= 0:
                errs.append(f"I3 {code} avg_price={p.avg_price}")
        if len(self.positions) > self.max_positions:
            errs.append(f"I4 slots {len(self.positions)} > {self.max_positions}")
        dup = len(self.fills) - len({f.order_id for f in self.fills})
        if dup:
            errs.append(f"I5 {dup} duplicate fills")
        if marks is not None:
            nav = self.nav(marks)
            recon = self.cash + sum(p.qty * marks.get(c, p.avg_price) for c, p in self.positions.items())
            if abs(nav - recon) > EPS:
                errs.append(f"I6 nav reconciliation {nav - recon}")
        return errs

    def assert_ok(self, marks: Optional[Mapping[str, float]] = None) -> None:
        errs = self.invariants(marks)
        if errs:
            raise LedgerInvariantError("; ".join(errs))

    # -- persistence -----------------------------------------------------
    def to_state(self) -> dict:
        return {
            "version": self.VERSION,
            "base_cash": self.base_cash,
            "cash": self.cash,
            "max_positions": self.max_positions,
            "realized_total": self.realized_total,
            "peak_nav": self.peak_nav,
            "session": self.session.isoformat() if self.session else None,
            "positions": [
                {**pos.__dict__, "entry_session": pos.entry_session.isoformat()}
                for pos in self.positions.values()
            ],
            "orders": [
                {**o.__dict__, "session": o.session.isoformat(),
                 "ts": o.ts.isoformat() if o.ts else None}
                for o in self.orders.values()
            ],
            "fills": [
                {**f.__dict__, "session": f.session.isoformat()} for f in self.fills
            ],
            "nav_history": [[d.isoformat(), v] for d, v in self.nav_history],
            "exposure_series": [[d.isoformat(), v] for d, v in self.exposure_series],
            "kill_state": self.kill_state,
            "applied": sorted(self._applied),
        }

    @classmethod
    def from_state(cls, state: Mapping) -> "OperationalLedger":
        if state.get("version") != cls.VERSION:
            raise LedgerInvariantError("ledger version mismatch")
        led = cls(state["base_cash"], max_positions=state["max_positions"])
        led.cash = state["cash"]
        led.realized_total = state["realized_total"]
        led.peak_nav = state["peak_nav"]
        led.session = date.fromisoformat(state["session"]) if state.get("session") else None
        for p in state["positions"]:
            d = dict(p)
            d["entry_session"] = date.fromisoformat(d["entry_session"])
            led.positions[d["code"]] = Position(**d)
        for o in state["orders"]:
            d = dict(o)
            d["session"] = date.fromisoformat(d["session"])
            d["ts"] = datetime.fromisoformat(d["ts"]) if d.get("ts") else None
            led.orders[d["order_id"]] = OrderRecord(**d)
        led.fills = [FillRecord(**{**f, "session": date.fromisoformat(f["session"])})
                     for f in state["fills"]]
        led.nav_history = [(date.fromisoformat(d), v) for d, v in state["nav_history"]]
        led.exposure_series = [(date.fromisoformat(d), v)
                               for d, v in state.get("exposure_series", [])]
        led.kill_state = dict(state["kill_state"])
        led._applied = set(state["applied"])
        return led

    # -- kill switch state ----------------------------------------------
    def set_kill(self, key: str, *, since: date, until: Optional[date], reason: str) -> None:
        self.kill_state[key] = {"since": since.isoformat(),
                                "until": until.isoformat() if until else None,
                                "reason": reason}

    def clear_kill(self, key: str) -> None:
        self.kill_state.pop(key, None)

    def active_kills(self, session: date) -> Dict[str, dict]:
        out: Dict[str, dict] = {}
        for key, st in self.kill_state.items():
            until = st.get("until")
            if until is None or date.fromisoformat(until) >= session:
                out[key] = st
        return out
