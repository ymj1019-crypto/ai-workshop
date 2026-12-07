"""Execution engine: 5 fill modes, 13 failure scenarios, honest ADV participation.

Modes
    next_open    D+1 open (v1 default)
    next_close   D+1 close (v1 sensitivity)
    min_1        1-minute bars, entry at the first bar >= E_ENTRY_START
    min_5        5-minute bars, same rule
    book_shadow  measured order book only; refuses synthetic books unless the
                 caller explicitly allows them and the fill is tagged SYNTHETIC

What this module will never do
    * invent an order book, a 1-minute bar, or a 09:15 quote,
    * look at the current session's high/low/close to decide an entry at the open
      (v1's ``is_locked`` used ``h == l`` for exactly that),
    * apply a 0.5xADV participation limit to something other than the order size.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, time
from enum import Enum
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .config import Config
from .costs import CostModel, price_limit, round_to_tick, tick_size
from .errors import DataUnavailable, PITViolation, ProvenanceError


class FillMode(str, Enum):
    NEXT_OPEN = "next_open"
    NEXT_CLOSE = "next_close"
    MIN_1 = "min_1"
    MIN_5 = "min_5"
    BOOK_SHADOW = "book_shadow"

    @classmethod
    def parse(cls, value: str) -> "FillMode":
        try:
            return cls(value)
        except ValueError:
            raise ValueError(f"unknown fill mode {value!r}") from None


class Provenance(str, Enum):
    MEASURED = "MEASURED"
    SYNTHETIC = "SYNTHETIC"


class Scenario(str, Enum):
    """The 13 execution/failure scenarios the test suite exercises by name."""

    NORMAL = "normal"
    GAP_UP = "gap_up_cancel"
    GAP_DOWN = "gap_down_cancel"
    LOCKED_UP = "limit_up_locked"
    LOCKED_DOWN = "limit_down_locked"
    HALT = "trading_halt"
    NO_BAR = "missing_bar"
    PARTIAL_ADV = "partial_fill_adv"
    PARTIAL_DEPTH = "partial_fill_depth"
    SPREAD_WIDE = "spread_wide"
    STALE_BOOK = "stale_book"
    DELIST = "delisting"
    STOP_AND_TARGET = "stop_and_target_same_bar"


SCENARIOS: Tuple[str, ...] = tuple(s.value for s in Scenario)


@dataclass(frozen=True)
class Bar:
    code: str
    session: date
    open: float
    high: float
    low: float
    close: float
    volume: int
    amount: float
    valid: bool = True

    @property
    def tradable(self) -> bool:
        return self.valid and self.volume > 0 and self.open > 0


@dataclass(frozen=True)
class Intrabar:
    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int
    provenance: Provenance = Provenance.MEASURED


@dataclass(frozen=True)
class BookSnapshot:
    ts: datetime
    bid1: float
    ask1: float
    bid_qty: Tuple[int, int, int]
    ask_qty: Tuple[int, int, int]
    provenance: Provenance = Provenance.MEASURED

    @property
    def spread(self) -> float:
        return self.ask1 - self.bid1

    @property
    def ask_depth3(self) -> int:
        return int(sum(self.ask_qty))


@dataclass(frozen=True)
class OrderRequest:
    order_id: str
    code: str
    side: str                  # BUY | SELL
    qty: int
    session: date
    ref_close: float           # previous session raw close (limit basis)
    decision_ts: datetime
    adv20: float = 0.0
    market: str = "KOSDAQ"
    limit_price: Optional[float] = None
    reason: str = "ENTRY"


@dataclass(frozen=True)
class FillResult:
    order_id: str
    code: str
    side: str
    status: str                       # FILLED | PARTIAL | UNFILLED | REJECTED
    qty: int = 0
    price: float = 0.0
    reject_code: str = ""
    scenario: str = ""
    participation: float = 0.0
    provenance: str = Provenance.MEASURED.value
    note: str = ""

    @property
    def notional(self) -> float:
        return self.qty * self.price


def _now_ts(session: date, hhmm: str) -> datetime:
    from .data_loader import KST
    h, m = (int(x) for x in hhmm.split(":"))
    return datetime.combine(session, time(h, m), KST)


class ExecutionEngine:
    """Order simulator. Holds no cash and no positions."""

    def __init__(self, cfg: Config, costs: CostModel, *, mode: str | FillMode | None = None,
                 intraday: Optional[Mapping[str, Sequence[Intrabar]]] = None,
                 books: Optional[Mapping[str, Sequence[BookSnapshot]]] = None,
                 allow_synthetic_book: Optional[bool] = None):
        self.cfg = cfg
        self.costs = costs
        self.mode = FillMode.parse(mode or cfg["B_FILL_MODE"])
        self.intraday = intraday or {}
        self.books = books or {}
        self.allow_synthetic_book = cfg["E_ALLOW_SYNTHETIC_BOOK"] if allow_synthetic_book is None \
            else allow_synthetic_book

    # ------------------------------------------------------------------
    # entry
    # ------------------------------------------------------------------
    def entry(self, req: OrderRequest, bar: Optional[Bar]) -> FillResult:
        if self.mode is FillMode.NEXT_OPEN:
            return self._entry_daily(req, bar, at="open")
        if self.mode is FillMode.NEXT_CLOSE:
            return self._entry_daily(req, bar, at="close")
        if self.mode in (FillMode.MIN_1, FillMode.MIN_5):
            return self._entry_intraday(req, bar)
        if self.mode is FillMode.BOOK_SHADOW:
            return self._entry_book(req)
        raise ValueError(self.mode)

    def exit(self, req: OrderRequest, bar: Optional[Bar], *,
             stop_price: Optional[float] = None, at: str = "open") -> FillResult:
        if self.mode in (FillMode.NEXT_OPEN, FillMode.NEXT_CLOSE):
            return self._exit_daily(req, bar, stop_price=stop_price, at=at)
        if self.mode in (FillMode.MIN_1, FillMode.MIN_5):
            return self._exit_intraday(req, bar, stop_price=stop_price)
        if self.mode is FillMode.BOOK_SHADOW:
            return self._exit_book(req)
        raise ValueError(self.mode)

    # ------------------------------------------------------------------
    # daily-bar paths
    # ------------------------------------------------------------------
    def _entry_daily(self, req: OrderRequest, bar: Optional[Bar], *, at: str) -> FillResult:
        base = dict(order_id=req.order_id, code=req.code, side=req.side)
        if bar is None:
            return FillResult(**base, status="UNFILLED", reject_code="F_NO_BAR",
                              scenario=Scenario.NO_BAR.value)
        if not bar.tradable:
            return FillResult(**base, status="UNFILLED", reject_code="F_HALT",
                              scenario=Scenario.HALT.value)
        ref_price = bar.open if at == "open" else bar.close
        up = price_limit(req.ref_close)
        if at == "open" and up and ref_price >= up - 1e-9:
            # Knowable at the open: the printed open is already at the daily cap.
            return FillResult(**base, status="UNFILLED", reject_code="F_LOCKED_UP",
                              scenario=Scenario.LOCKED_UP.value)
        gap = ref_price / req.ref_close - 1.0 if req.ref_close else 0.0
        if at == "open":
            if gap > self.cfg["E_GAP_UP_MAX"]:
                return FillResult(**base, status="UNFILLED", reject_code="F_GAP_UP",
                                  scenario=Scenario.GAP_UP.value)
            if gap < self.cfg["E_GAP_DOWN_MIN"]:
                return FillResult(**base, status="UNFILLED", reject_code="F_GAP_DOWN",
                                  scenario=Scenario.GAP_DOWN.value)
        cap = min(req.ref_close * (1 + self.cfg["E_PRICE_CAP_PREV"]),
                  ref_price * (1 + self.cfg["E_PRICE_CAP_OPEN"]))
        if req.limit_price is not None:
            cap = min(cap, req.limit_price)
        if ref_price > cap + 1e-9:
            return FillResult(**base, status="UNFILLED", reject_code="F_PRICE_CAP",
                              scenario=Scenario.NORMAL.value)
        price = self.costs.buy_fill_price(ref_price, req.adv20, ref_price * req.qty)
        if price > cap + 1e-9:
            return FillResult(**base, status="UNFILLED", reject_code="F_PRICE_CAP",
                              scenario=Scenario.NORMAL.value)
        qty, status, scenario, note = self._apply_participation(req, price)
        if qty == 0:
            return FillResult(**base, status="REJECTED", reject_code="F_LIQUIDITY_ADV",
                              scenario=Scenario.PARTIAL_ADV.value,
                              participation=self._participation(req, price))
        return FillResult(**base, status=status, qty=qty, price=price,
                          scenario=scenario, note=note,
                          participation=self._participation(req, price))

    def _exit_daily(self, req: OrderRequest, bar: Optional[Bar], *,
                    stop_price: Optional[float], at: str) -> FillResult:
        base = dict(order_id=req.order_id, code=req.code, side=req.side)
        if bar is None:
            return FillResult(**base, status="UNFILLED", reject_code="F_NO_BAR",
                              scenario=Scenario.NO_BAR.value)
        if not bar.tradable:
            return FillResult(**base, status="UNFILLED", reject_code="F_HALT",
                              scenario=Scenario.HALT.value)
        ref_price = bar.open if at == "open" else bar.close
        down = price_limit(req.ref_close, "down")
        if at == "open" and down and ref_price <= down + 1e-9:
            return FillResult(**base, status="UNFILLED", reject_code="F_LOCKED_DOWN",
                              scenario=Scenario.LOCKED_DOWN.value)
        if stop_price is not None and at == "open" and ref_price <= stop_price:
            ref_price = ref_price          # gap-through: fill at the open, not the stop
        price = self.costs.sell_fill_price(ref_price, req.adv20, ref_price * req.qty)
        qty, status, scenario, note = self._apply_participation(req, price)
        if qty == 0:
            return FillResult(**base, status="UNFILLED", reject_code="F_LIQUIDITY_ADV",
                              scenario=Scenario.PARTIAL_ADV.value)
        return FillResult(**base, status=status, qty=qty, price=price, scenario=scenario,
                          note=note, participation=self._participation(req, price))

    # ------------------------------------------------------------------
    # intraday paths (1m / 5m)
    # ------------------------------------------------------------------
    def _intraday_for(self, req: OrderRequest) -> Sequence[Intrabar]:
        rows = self.intraday.get(req.code) or ()
        return [b for b in rows if b.ts.date() == req.session]

    def _entry_intraday(self, req: OrderRequest, bar: Optional[Bar]) -> FillResult:
        base = dict(order_id=req.order_id, code=req.code, side=req.side)
        rows = self._intraday_for(req)
        if not rows:
            raise DataUnavailable(
                f"fill mode {self.mode.value} needs intraday bars for {req.code} @ {req.session}; "
                "none were supplied (the engine will not synthesize them)")
        start = _now_ts(req.session, self.cfg["E_ENTRY_START"])
        end = _now_ts(req.session, self.cfg["E_ENTRY_END"])
        eligible = [b for b in rows if start <= b.ts <= end]
        if not eligible:
            return FillResult(**base, status="UNFILLED", reject_code="F_TIME",
                              scenario=Scenario.NORMAL.value)
        b = eligible[0]
        # Only the chosen bar's open is used; later bars are untouched.
        ref_price = b.open
        up = price_limit(req.ref_close)
        if up and ref_price >= up - 1e-9:
            return FillResult(**base, status="UNFILLED", reject_code="F_LOCKED_UP",
                              scenario=Scenario.LOCKED_UP.value)
        gap = ref_price / req.ref_close - 1.0 if req.ref_close else 0.0
        if gap > self.cfg["E_GAP_UP_MAX"]:
            return FillResult(**base, status="UNFILLED", reject_code="F_GAP_UP",
                              scenario=Scenario.GAP_UP.value)
        if gap < self.cfg["E_GAP_DOWN_MIN"]:
            return FillResult(**base, status="UNFILLED", reject_code="F_GAP_DOWN",
                              scenario=Scenario.GAP_DOWN.value)
        cap = min(req.ref_close * (1 + self.cfg["E_PRICE_CAP_PREV"]),
                  ref_price * (1 + self.cfg["E_PRICE_CAP_OPEN"]))
        if ref_price > cap + 1e-9:
            return FillResult(**base, status="UNFILLED", reject_code="F_PRICE_CAP")
        price = self.costs.buy_fill_price(ref_price, req.adv20, ref_price * req.qty)
        qty, status, scenario, note = self._apply_participation(req, price)
        if qty == 0:
            return FillResult(**base, status="REJECTED", reject_code="F_LIQUIDITY_ADV",
                              scenario=Scenario.PARTIAL_ADV.value)
        return FillResult(**base, status=status, qty=qty, price=price, scenario=scenario,
                          note=note, participation=self._participation(req, price),
                          provenance=b.provenance.value)

    def _exit_intraday(self, req: OrderRequest, bar: Optional[Bar], *,
                       stop_price: Optional[float]) -> FillResult:
        base = dict(order_id=req.order_id, code=req.code, side=req.side)
        rows = self._intraday_for(req)
        if not rows:
            raise DataUnavailable(
                f"fill mode {self.mode.value} needs intraday bars for {req.code} @ {req.session}")
        if stop_price is None:
            b = rows[0]
            ref_price = b.open
        else:
            hit = next((b for b in rows if b.low <= stop_price), None)
            if hit is None:
                return FillResult(**base, status="UNFILLED", reject_code="F_NOT_TRIGGERED",
                                  scenario=Scenario.NORMAL.value)
            ref_price = min(stop_price, hit.open)   # gap through the stop: fill at the open
        price = self.costs.sell_fill_price(ref_price, req.adv20, ref_price * req.qty)
        qty, status, scenario, note = self._apply_participation(req, price)
        if qty == 0:
            return FillResult(**base, status="UNFILLED", reject_code="F_LIQUIDITY_ADV",
                              scenario=Scenario.PARTIAL_ADV.value)
        return FillResult(**base, status=status, qty=qty, price=price, scenario=scenario,
                          note=note, provenance=rows[0].provenance.value)

    # ------------------------------------------------------------------
    # measured order book (shadow)
    # ------------------------------------------------------------------
    def _book_for(self, req: OrderRequest) -> BookSnapshot:
        snaps = [s for s in (self.books.get(req.code) or ()) if s.ts.date() == req.session]
        if not snaps:
            raise DataUnavailable(
                f"book_shadow needs a measured order book for {req.code} @ {req.session}")
        valid = [s for s in snaps if 0 <= (req.decision_ts - s.ts).total_seconds() <= 300]
        if not valid:
            raise DataUnavailable("no book snapshot within 300s of the decision time")
        snap = max(valid, key=lambda s: s.ts)
        if snap.provenance is Provenance.SYNTHETIC and not self.allow_synthetic_book:
            raise ProvenanceError(
                "order book is SYNTHETIC; set E_ALLOW_SYNTHETIC_BOOK only for code-path tests "
                "and the result will be tagged SYNTHETIC")
        return snap

    def _entry_book(self, req: OrderRequest) -> FillResult:
        base = dict(order_id=req.order_id, code=req.code, side=req.side)
        snap = self._book_for(req)
        tick = tick_size(snap.ask1)
        if snap.bid1 <= 0 or snap.ask1 <= 0 or snap.bid1 >= snap.ask1:
            return FillResult(**base, status="UNFILLED", reject_code="F_NOQUOTE",
                              scenario=Scenario.NO_BAR.value, provenance=snap.provenance.value)
        ticks = (snap.spread) / tick
        pct = snap.spread / snap.ask1
        if ticks > 3 or pct > 0.004:
            return FillResult(**base, status="UNFILLED", reject_code="F_SPREAD",
                              scenario=Scenario.SPREAD_WIDE.value, provenance=snap.provenance.value)
        price = snap.ask1 + tick
        if req.limit_price is not None:
            price = min(price, req.limit_price)
        up = price_limit(req.ref_close)
        if up and price > up:
            return FillResult(**base, status="UNFILLED", reject_code="F_PRICE_CAP",
                              provenance=snap.provenance.value)
        gap = snap.ask1 / req.ref_close - 1.0 if req.ref_close else 0.0
        if gap > self.cfg["E_GAP_UP_MAX"]:
            return FillResult(**base, status="UNFILLED", reject_code="F_GAP_UP",
                              scenario=Scenario.GAP_UP.value, provenance=snap.provenance.value)
        depth = snap.ask_depth3
        if depth < req.qty * 3:
            allowed = depth // 3
            if allowed <= 0:
                return FillResult(**base, status="REJECTED", reject_code="F_DEPTH",
                                  scenario=Scenario.PARTIAL_DEPTH.value,
                                  provenance=snap.provenance.value)
            return FillResult(**base, status="PARTIAL", qty=int(allowed), price=price,
                              scenario=Scenario.PARTIAL_DEPTH.value,
                              provenance=snap.provenance.value,
                              note=f"depth3={depth} < qty*3={req.qty*3}")
        return FillResult(**base, status="FILLED", qty=req.qty, price=price,
                          provenance=snap.provenance.value)

    def _exit_book(self, req: OrderRequest) -> FillResult:
        base = dict(order_id=req.order_id, code=req.code, side=req.side)
        snap = self._book_for(req)
        tick = tick_size(snap.bid1)
        if snap.bid1 <= 0:
            return FillResult(**base, status="UNFILLED", reject_code="F_NOQUOTE",
                              scenario=Scenario.NO_BAR.value, provenance=snap.provenance.value)
        price = max(1, snap.bid1 - tick)
        depth = int(sum(snap.bid_qty))
        if depth < req.qty * 3:
            allowed = depth // 3
            if allowed <= 0:
                return FillResult(**base, status="REJECTED", reject_code="F_DEPTH",
                                  scenario=Scenario.PARTIAL_DEPTH.value,
                                  provenance=snap.provenance.value)
            return FillResult(**base, status="PARTIAL", qty=int(allowed), price=price,
                              scenario=Scenario.PARTIAL_DEPTH.value,
                              provenance=snap.provenance.value)
        return FillResult(**base, status="FILLED", qty=req.qty, price=price,
                          provenance=snap.provenance.value)

    # ------------------------------------------------------------------
    # participation (0.5 x ADV applied to the *actual* order size)
    # ------------------------------------------------------------------
    def _participation(self, req: OrderRequest, price: float) -> float:
        if not req.adv20 or req.adv20 <= 0:
            return 0.0
        return (req.qty * price) / req.adv20

    def _apply_participation(self, req: OrderRequest, price: float) -> Tuple[int, str, str, str]:
        """Return (qty, status, scenario, note).

        Only when ``B_PARTIAL_STRESS`` is on does the cap bind. The cap is
        ``E_PARTICIPATION * ADV20`` **in notional of this order**, which is the
        number the v1 design compared against the wrong denominator (v1 capped
        orders at 0.005 x ADV, i.e. 100x below the 0.5 x ADV stress it claimed).
        """
        if not self.cfg["B_PARTIAL_STRESS"] or not req.adv20:
            return req.qty, "FILLED", Scenario.NORMAL.value, ""
        cap_notional = self.cfg["E_PARTICIPATION"] * req.adv20
        cap_qty = int(math.floor(cap_notional / price)) if price > 0 else 0
        if cap_qty >= req.qty:
            return req.qty, "FILLED", Scenario.NORMAL.value, ""
        ratio = cap_qty / req.qty if req.qty else 0.0
        note = (f"order {req.qty*price:,.0f} KRW vs participation cap {cap_notional:,.0f} KRW "
                f"({ratio:.1%} filled)")
        if ratio < 0.5:
            return cap_qty, "PARTIAL", Scenario.PARTIAL_ADV.value, note
        return cap_qty, "PARTIAL", Scenario.PARTIAL_ADV.value, note

    # ------------------------------------------------------------------
    # stop / target ordering inside one daily bar
    # ------------------------------------------------------------------
    def stop_and_target(self, bar: Bar, stop: float, target: Optional[float]) -> Tuple[str, float]:
        """Resolve a daily bar that touches both levels: stop first, always.

        The bar gives no ordering information. Choosing "target first" would make
        any backtest look better and would be unfalsifiable in live trading, so
        the conservative order is hard-coded (v1 also did this; the defect was
        that the *entry* path used ``h == l`` instead).
        """
        hit_stop = bar.low <= stop
        hit_target = target is not None and bar.high >= target
        if hit_stop and hit_target:
            return Scenario.STOP_AND_TARGET.value, min(stop, bar.open if bar.open < stop else stop)
        if hit_stop:
            return "SL", min(stop, bar.open) if bar.open < stop else stop
        if hit_target:
            return "TP", max(target, bar.open) if bar.open > target else target
        return "", 0.0


def validate_mode(mode: str) -> FillMode:
    return FillMode.parse(mode)


def require_measured(provenance: str, what: str = "data") -> None:
    if provenance != Provenance.MEASURED.value:
        raise ProvenanceError(f"{what} provenance is {provenance}, expected MEASURED")
