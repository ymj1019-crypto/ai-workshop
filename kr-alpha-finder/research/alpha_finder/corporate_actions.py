"""Corporate actions and the identity keys that survive them.

A price series is not continuous in the ticker namespace. Between two backtest
dates a company can change its code, split 5:1, merge, or delist. Every module
that joins on ``ticker`` reads this module first.

Tables touched (see the design report §B.2):

| event            | table                         | key change                         |
|------------------|-------------------------------|------------------------------------|
| code change      | ``ticker_alias``              | old -> new, effective date         |
| split / reverse  | ``corporate_action``          | ``ratio`` on price & shares        |
| merger / spin-off| ``corporate_action``          | ``counterpart``                    |
| delisting        | ``listing.delisting_date``    | row stays queryable after the date |
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .schema import PriceBar, TICKER_RE

SUPPORTED_KINDS = (
    "CODE_CHANGE", "SPLIT", "REVERSE_SPLIT", "MERGER", "SPINOFF",
    "RIGHTS_OFFERING", "DELISTING", "IPO",
)


class UnknownTicker(KeyError):
    pass


@dataclass(frozen=True)
class CodeChange:
    old: str
    new: str
    effective_date: date
    source: str = "KIND:code-change"

    def __post_init__(self) -> None:
        for code in (self.old, self.new):
            if not TICKER_RE.match(code) or not code.isdigit():
                raise ValueError(f"code change needs 6-digit codes, got {code!r}")
        if self.old == self.new:
            raise ValueError("code change with identical codes")


@dataclass(frozen=True)
class CorporateAction:
    """One event. ``ratio`` = new shares per old share (2.0 for a 2:1 split)."""

    kind: str
    ticker: str
    effective_date: date
    ratio: float = 1.0
    counterpart: Optional[str] = None
    source: str = "KIND:corporate-action"
    as_of: Optional[datetime] = None

    def __post_init__(self) -> None:
        if self.kind not in SUPPORTED_KINDS:
            raise ValueError(f"unsupported corporate action {self.kind!r}")
        if self.ratio <= 0:
            raise ValueError("ratio must be > 0")


class TickerMap:
    """Old-code → current-code resolution with an explicit as-of."""

    def __init__(self, changes: Iterable[CodeChange] = ()) -> None:
        self._forward: Dict[str, List[CodeChange]] = {}
        for change in changes:
            self.add(change)
        self._check_cycles()

    def add(self, change: CodeChange) -> None:
        self._forward.setdefault(change.old, []).append(change)
        self._forward[change.old].sort(key=lambda c: c.effective_date)

    def _check_cycles(self) -> None:
        for code in list(self._forward):
            self.current(code)

    def current(self, ticker: str, as_of: Optional[date] = None) -> str:
        """Follow the alias chain forward; stop before changes after ``as_of``."""
        seen = {ticker}
        code = ticker
        while True:
            changes = self._forward.get(code, [])
            nxt = None
            for change in changes:
                if as_of is None or change.effective_date <= as_of:
                    nxt = change.new
            if nxt is None:
                return code
            if nxt in seen:
                raise ValueError(f"alias cycle at {nxt}")
            seen.add(nxt)
            code = nxt

    def alias_chain(self, ticker: str, as_of: Optional[date] = None) -> Tuple[str, ...]:
        """Every code the security has carried, oldest first."""
        chain = [ticker]
        seen = {ticker}
        code = ticker
        while True:
            candidates = [
                c for c in self._forward.get(code, [])
                if as_of is None or c.effective_date <= as_of
            ]
            if not candidates:
                return tuple(chain)
            nxt = min(candidates, key=lambda c: c.effective_date).new
            if nxt in seen:
                raise ValueError(f"alias cycle at {nxt}")
            chain.append(nxt)
            seen.add(nxt)
            code = nxt

    def known(self, ticker: str) -> bool:
        return ticker in self._forward or any(
            ticker == c.new for cs in self._forward.values() for c in cs
        )


# ---------------------------------------------------------------------------
# price / share adjustment
# ---------------------------------------------------------------------------

def price_factor(action: CorporateAction) -> float:
    """Multiplier applied to prices *before* the event to make them comparable after.

    A 2:1 split halves the price, so pre-event prices are multiplied by 1/2.
    A rights offering at a discount needs the subscription price to be exact;
    this function only handles the mechanical split/reverse case and returns
    1.0 for events that do not change the share count.
    """
    if action.kind == "SPLIT":
        return 1.0 / action.ratio
    if action.kind == "REVERSE_SPLIT":
        return 1.0 / action.ratio
    return 1.0


def share_factor(action: CorporateAction) -> float:
    if action.kind in ("SPLIT", "REVERSE_SPLIT", "RIGHTS_OFFERING"):
        return action.ratio
    return 1.0


def cumulative_factor(actions: Sequence[CorporateAction]) -> float:
    """Total factor across events, applied oldest-first."""
    factor = 1.0
    for action in sorted(actions, key=lambda a: a.effective_date):
        factor *= price_factor(action)
    return factor


def adjust_bars(
    bars: Sequence[PriceBar],
    actions: Sequence[CorporateAction],
) -> Tuple[Tuple[PriceBar, ...], Dict[str, float]]:
    """Return bars with a back-adjusted ``adj_factor`` plus the raw closes.

    ``PriceBar`` is frozen, so adjusted copies are produced with
    ``dataclasses.replace``. The raw close stays in the record; every consumer
    that computes a return uses ``adj_close``.
    """
    from dataclasses import replace

    ordered = sorted(bars, key=lambda b: b.data_date)
    out: List[PriceBar] = []
    running = 1.0
    # Walk from the newest bar backwards, accumulating events that happened
    # after each bar; that factor belongs on the bar.
    factors: Dict[date, float] = {}
    events = sorted(actions, key=lambda a: a.effective_date, reverse=True)
    idx = 0
    for bar in reversed(ordered):
        while idx < len(events) and events[idx].effective_date > bar.data_date:
            running *= price_factor(events[idx])
            idx += 1
        factors[bar.data_date] = running
    for bar in ordered:
        out.append(replace(bar, adj_factor=bar.adj_factor * factors[bar.data_date]))
    return tuple(out), factors


def adjust_shares(shares: int, actions: Sequence[CorporateAction],
                  before: date) -> int:
    """Share count scaled through every event effective after ``before``."""
    total = float(shares)
    for action in sorted(actions, key=lambda a: a.effective_date):
        if action.effective_date > before:
            total *= share_factor(action)
    return int(round(total))


# ---------------------------------------------------------------------------
# series joins across a code change
# ---------------------------------------------------------------------------

def join_on_code_change(
    old_bars: Sequence[PriceBar],
    new_bars: Sequence[PriceBar],
    change: CodeChange,
) -> Tuple[Tuple[PriceBar, ...], Tuple[PriceBar, ...]]:
    """Relabel the pre-change bars to the new code and detect overlap.

    Returns ``(relabelled_old, new_bars)`` so a caller can concatenate them.
    Raises if both series carry a bar on the effective date (the source would
    have double-counted the session).
    """
    from dataclasses import replace

    relabelled = tuple(
        replace(bar, ticker=change.new)
        for bar in old_bars
        if bar.data_date < change.effective_date
    )
    overlap = set(b.data_date for b in relabelled) & set(b.data_date for b in new_bars)
    if overlap:
        raise ValueError(f"overlapping sessions across code change: {sorted(overlap)[:5]}")
    return relabelled, tuple(new_bars)


def actions_for(
    actions: Iterable[CorporateAction],
    ticker: str,
    as_of: Optional[date] = None,
) -> Tuple[CorporateAction, ...]:
    out = [a for a in actions if a.ticker == ticker]
    if as_of is not None:
        out = [a for a in out if a.effective_date <= as_of]
    return tuple(sorted(out, key=lambda a: a.effective_date))
