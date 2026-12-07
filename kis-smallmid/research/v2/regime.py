"""Market regime gate with hysteresis.

v1 judged ``KOSDAQ > MA60`` once per day and applied it on the very next open.
A one-day whipsaw therefore closed the gate (and, in the "market exit" variant,
sold everything) and reopened it a day later. The re-test in
``mugeuk-kr-smallmid-v2-redesign-20261207.md`` measured 1-day gate -35.64% vs
2-day hysteresis -20.45%; the gate itself is kept here, with the hysteresis made
explicit and tested.

The gate only ever blocks *new* entries. It never forces an exit by default
(``M_EXIT_ON_BREAK`` is the A/B switch and stays False).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Dict, Iterable, List, Mapping, Optional, Sequence

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class GateState:
    session: date
    index_close: float
    ma: float
    above: bool          # raw condition today
    state: bool          # hysteresis-filtered state (# consecutive to switch)
    streak: int          # consecutive sessions in the current raw condition
    allow_new: bool


class IndexGate:
    """Hysteresis gate on ``index_close > MA(n)``.

    ``hyst=1`` reproduces v1. ``hyst=2`` switches only after two consecutive
    sessions confirm, in both directions.
    """

    def __init__(self, index_close: Mapping[date, float], ma_len: int = 60, hyst: int = 2):
        if ma_len < 1:
            raise ValueError("ma_len must be >= 1")
        if hyst < 1:
            raise ValueError("hyst must be >= 1")
        self.ma_len = ma_len
        self.hyst = hyst
        s = pd.Series(dict(sorted(index_close.items())), dtype="float64")
        self.series = s
        self.ma = s.rolling(ma_len).mean()
        self.sessions: List[date] = list(s.index)
        self._states: Dict[date, GateState] = {}
        self._build()

    def _build(self) -> None:
        state = False
        streak = 0
        prev_raw: Optional[bool] = None
        for d in self.sessions:
            close = float(self.series.loc[d])
            ma = float(self.ma.loc[d]) if pd.notna(self.ma.loc[d]) else float("nan")
            if pd.isna(ma):
                self._states[d] = GateState(d, close, ma, False, False, 0, False)
                continue
            raw = close > ma
            streak = streak + 1 if raw == prev_raw else 1
            prev_raw = raw
            if raw and not state and streak >= self.hyst:
                state = True
            elif (not raw) and state and streak >= self.hyst:
                state = False
            self._states[d] = GateState(d, close, ma, raw, state, streak, state)

    # -- queries ---------------------------------------------------------
    def state(self, session: date) -> GateState:
        if session not in self._states:
            raise KeyError(f"no gate state for {session} (not a session or no warm-up)")
        return self._states[session]

    def allow_new(self, session: date) -> bool:
        return self.state(session).allow_new

    def as_frame(self) -> pd.DataFrame:
        return pd.DataFrame([s.__dict__ for s in self._states.values()])


def gate_series(index_close: Mapping[date, float], ma_len: int = 60, hyst: int = 2) -> pd.Series:
    g = IndexGate(index_close, ma_len=ma_len, hyst=hyst)
    return pd.Series({d: s.allow_new for d, s in ((d, g.state(d)) for d in g.sessions)})


def whipsaw_count(gate: IndexGate) -> int:
    """How many times the filtered state flipped (diagnostic for the report)."""
    vals = [s.state for s in gate.as_frame().itertuples(index=False)]
    return int(sum(1 for a, b in zip(vals, vals[1:]) if a != b))
