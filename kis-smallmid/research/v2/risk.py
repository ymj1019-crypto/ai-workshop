"""Sizing, entry gates and kill switches.

Sizing is three caps and two budgets, all in the same unit (KRW of a single
order), so the "who bound it" answer is a name and not a guess:

    w_risk  = R_RISK_PER_TRADE / stop_pct      (risk budget / stop distance)
    w_cap   = R_POS_CAP                         (single-order ceiling)
    w_liq   = U_ORDER_ADV_CAP * ADV20 / NAV     (policy cap, 0.5% of ADV)
    cash    = (cash - NAV*R_CASH_MIN) / (1+fee)
    heat    = (NAV*R_PORTFOLIO_HEAT_MAX - open_heat) / stop_pct
    qty     = floor(min(w_risk*w, ...) / price)   -> integer shares, 0 is a refusal

Kill switches block *new entries only*. Exits always run. KS_MDD has no automatic
reset: v1's permanent -10% lock is kept as a state, but it is now explicit,
dated, attributable, and reported instead of being an invisible `hard=True`
flag that silently ends a five-year run after 27 trades.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Dict, List, Mapping, Optional, Tuple

from .config import Config

KILL_KEYS = ("KS_DAILY", "KS_WEEK", "KS_STREAK", "KS_MDD", "KS_DATA", "KS_FILTER")


@dataclass(frozen=True)
class SizingResult:
    qty: int
    price: float
    caps: Mapping[str, float]
    binding: str
    reason: str = ""

    @property
    def notional(self) -> float:
        return self.qty * self.price

    @property
    def ok(self) -> bool:
        return self.qty > 0


@dataclass
class GateDecision:
    allowed: bool
    reject_code: str = ""
    reasons: List[str] = field(default_factory=list)
    multiplier: float = 1.0

    @classmethod
    def allow(cls) -> "GateDecision":
        return cls(True)

    @classmethod
    def block(cls, code: str, why: str) -> "GateDecision":
        return cls(False, code, [why])


class RiskManager:
    def __init__(self, cfg: Config, *, fee: Optional[float] = None):
        self.cfg = cfg
        self.fee = cfg["B_FEE"] if fee is None else fee

    # -- sizing ----------------------------------------------------------
    def size(self, *, nav: float, cash: float, price: float, stop_pct: float,
             adv20: float, heat: float = 0.0, multiplier: float = 1.0) -> SizingResult:
        if nav <= 0 or price <= 0:
            return SizingResult(0, price, {}, "invalid", "non-positive nav/price")
        if stop_pct <= 0:
            return SizingResult(0, price, {}, "invalid", "non-positive stop")
        w_risk = self.cfg["R_RISK_PER_TRADE"] / stop_pct
        w_cap = self.cfg["R_POS_CAP"]
        w_liq = (self.cfg["U_ORDER_ADV_CAP"] * adv20 / nav) if adv20 and nav else 0.0
        cash_room = max(0.0, cash - nav * self.cfg["R_CASH_MIN"]) / (1 + self.fee)
        heat_room = max(0.0, nav * self.cfg["R_PORTFOLIO_HEAT_MAX"] - heat) / stop_pct
        caps = {
            "risk": w_risk * nav * multiplier,
            "cap": w_cap * nav * multiplier,
            "liq": w_liq * nav,
            "cash": cash_room,
            "heat": heat_room,
        }
        if self.cfg["R_SIZE_MODE"] == "fixed_pct":
            # E-16 prereg §2.2: stop width does not set the order budget.
            caps = {
                "fixed_pct": self.cfg["R_FIX_WEIGHT"] * nav,
                "cap": w_cap * nav, "liq": w_liq * nav, "cash": cash_room,
            }
        binding = min(caps, key=lambda k: caps[k])
        budget = caps[binding]
        qty = int(budget // price) if price > 0 else 0
        if qty <= 0:
            return SizingResult(0, price, caps, binding, f"below one share ({binding})")
        # re-check cash with fees on the actual integer quantity
        while qty > 0 and qty * price * (1 + self.fee) > cash - nav * self.cfg["R_CASH_MIN"] + 1e-6:
            qty -= 1
            binding = "cash"
        if qty <= 0:
            return SizingResult(0, price, caps, "cash", "cash floor")
        return SizingResult(qty, price, caps, binding)

    # -- entry gates -----------------------------------------------------
    def gate(self, *, session: date, nav: float, peak_nav: float, day_pnl_pct: Optional[float],
             week_pnl_pct: Optional[float], loss_streak: int, positions: int, sector: str,
             sector_counts: Mapping[str, int], earned_today: int, market_open: bool,
             active_kills: Mapping[str, dict], data_ok: bool = True) -> GateDecision:
        cfg = self.cfg
        if not data_ok:
            return GateDecision.block("F_DATA", "data gate not satisfied")
        for key in active_kills:
            if key in ("KS_DATA", "KS_FILTER"):
                return GateDecision.block("F_KILL", f"{key} active")
        if not market_open:
            return GateDecision.block("F_MARKET", "index gate closed")
        if "KS_MDD" in active_kills:
            return GateDecision.block("F_KILL", "KS_MDD active (manual reset required)")
        if "KS_DAILY" in active_kills:
            return GateDecision.block("F_KILL", "KS_DAILY active")
        if "KS_WEEK" in active_kills:
            return GateDecision.block("F_KILL", "KS_WEEK active")
        if "KS_STREAK" in active_kills:
            return GateDecision.block("F_KILL", "KS_STREAK active")
        if day_pnl_pct is not None and day_pnl_pct <= cfg["R_DAILY_LOSS_STOP"]:
            return GateDecision.block("F_KILL", f"day pnl {day_pnl_pct:.2%}")
        if week_pnl_pct is not None and week_pnl_pct <= cfg["R_WEEKLY_LOSS_STOP"]:
            return GateDecision.block("F_KILL", f"week pnl {week_pnl_pct:.2%}")
        if loss_streak >= cfg["R_STREAK_STOP"]:
            return GateDecision.block("F_KILL", f"loss streak {loss_streak}")
        if positions >= cfg["R_MAX_POSITIONS"]:
            return GateDecision.block("F_SLOTS", f"slots {positions}")
        if sector_counts.get(sector, 0) >= cfg["R_SECTOR_MAX"]:
            return GateDecision.block("F_SECTOR_CAP", f"sector {sector}")
        if earned_today >= cfg["R_DAILY_ENTRIES"]:
            return GateDecision.block("F_DAILY_CAP", "daily entry cap")
        if cfg["R_MDD_ENABLED"] and nav <= peak_nav * (1 + cfg["R_MDD_HARD"]):
            return GateDecision.block("F_KILL", "drawdown hard stop")
        return GateDecision.allow()

    def mdd_multiplier(self, nav: float, peak_nav: float) -> float:
        """v3-style DD ramp kept for continuity: 1.0 / 0.5 / 0.25 / 0."""
        if peak_nav <= 0 or not self.cfg["R_MDD_ENABLED"]:
            return 1.0
        dd = nav / peak_nav - 1.0
        if dd <= self.cfg["R_MDD_HARD"]:
            return 0.0
        if dd <= self.cfg["R_MDD_HARD"] * 0.5:
            return 0.25
        if dd <= self.cfg["R_MDD_HARD"] * 0.3:
            return 0.5
        return 1.0


class KillSwitch:
    """Dated, attributable stop states. Only KS_MDD needs a human to reset."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.state: Dict[str, dict] = {}
        self.events: List[dict] = []
        self.loss_streak = 0
        self.cooldown_until: Optional[date] = None

    # -- triggering ------------------------------------------------------
    def _set(self, key: str, session: date, until: Optional[date], reason: str) -> None:
        if key in self.state:
            return
        self.state[key] = {"since": session, "until": until, "reason": reason}
        self.events.append({"key": key, "since": session.isoformat(),
                            "until": until.isoformat() if until else None, "reason": reason})

    def on_day(self, session: date, nav: float, day_pnl_pct: float) -> List[str]:
        fired: List[str] = []
        if day_pnl_pct <= self.cfg["R_DAILY_LOSS_STOP"]:
            self._set("KS_DAILY", session, session, f"day {day_pnl_pct:.2%}")
            fired.append("KS_DAILY")
        return fired

    def on_week(self, session: date, week_pnl_pct: float) -> List[str]:
        if week_pnl_pct <= self.cfg["R_WEEKLY_LOSS_STOP"]:
            until = session + timedelta(days=7)
            self._set("KS_WEEK", session, until, f"week {week_pnl_pct:.2%}")
            return ["KS_WEEK"]
        return []

    def on_trade(self, session: date, realized: float) -> List[str]:
        self.loss_streak = self.loss_streak + 1 if realized < 0 else 0
        fired: List[str] = []
        if self.loss_streak >= self.cfg["R_STREAK_STOP"]:
            fired.append("KS_STREAK")
            self._set("KS_STREAK", session, session + timedelta(days=max(1, int(self.cfg["R_COOLDOWN_DAYS"]))),
                      f"streak {self.loss_streak}")
            # reset the counter: the switch itself carries the block. Keeping 5
            # here makes the entry gate refuse every future signal forever
            # (found by the 5-year replay: 8 trades in Dec-2021 then silence).
            self.loss_streak = 0
            cd = int(self.cfg["R_COOLDOWN_DAYS"])
            if cd:
                self.cooldown_until = session + timedelta(days=cd)
        return fired

    def on_drawdown(self, session: date, nav: float, peak_nav: float) -> List[str]:
        if not self.cfg["R_MDD_ENABLED"]:
            return []
        if peak_nav > 0 and nav <= peak_nav * (1 + self.cfg["R_MDD_HARD"]):
            self._set("KS_MDD", session, None, f"nav {nav:,.0f} vs peak {peak_nav:,.0f}")
            return ["KS_MDD"]
        return []

    def set_external(self, key: str, session: date, reason: str,
                     until: Optional[date] = None) -> None:
        if key not in ("KS_DATA", "KS_FILTER"):
            raise ValueError("external kill switch must be KS_DATA or KS_FILTER")
        self._set(key, session, until, reason)

    # -- queries ---------------------------------------------------------
    def expire(self, session: date) -> List[str]:
        released = []
        for key in list(self.state):
            until = self.state[key]["until"]
            if until is not None and until < session:
                released.append(key)
                del self.state[key]
        return released

    def active(self, session: date) -> Dict[str, dict]:
        out = {}
        for key, st in self.state.items():
            until = st["until"]
            if until is None or until >= session:
                out[key] = st
        return out

    def blocked(self, session: date) -> bool:
        return bool(self.active(session))

    def reset(self, key: str, *, manual: bool = False) -> None:
        if key == "KS_MDD" and not manual:
            raise PermissionError("KS_MDD can only be reset by a human (manual=True)")
        self.state.pop(key, None)
        self.events.append({"key": key, "since": None, "until": None, "reason": "RESET"})

    def to_state(self) -> dict:
        return {"state": self.state, "events": self.events, "loss_streak": self.loss_streak,
                "cooldown_until": self.cooldown_until.isoformat() if self.cooldown_until else None}

    @classmethod
    def from_state(cls, cfg: Config, state: Mapping) -> "KillSwitch":
        ks = cls(cfg)
        ks.state = {k: dict(v) for k, v in state.get("state", {}).items()}
        ks.events = list(state.get("events", []))
        ks.loss_streak = state.get("loss_streak", 0)
        cu = state.get("cooldown_until")
        ks.cooldown_until = date.fromisoformat(cu) if cu else None
        return ks
