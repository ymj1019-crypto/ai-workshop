"""백테스트 엔진 — 신호는 t일 종가, 체결은 t+1일 시가.

원칙(설계 §2 공통 실행 규약):
  * 미래참조 금지. 지표는 t일까지의 봉만 쓴다.
  * 신호는 t일 종가에 확정되고, 주문은 **다음 거래일 시가**에 체결된다.
  * 수량은 **정수주**(기본). ``floor(예산 ÷ (시가 × (1+슬리피지) × (1+수수료)))``.
  * 현금은 ``cash_ticker``(기본 BIL)의 일간수익률로 이자를 받는다(분수 단위).
  * 매도 먼저, 매수 나중. 현금이 모자라면 수량을 깎고, 0주면 스킵으로 기록한다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from .costs import BASE, CostModel
from .data import Bar, PriceBook


# ────────────────────────────────────────────────────────────────
# 기록 객체
# ────────────────────────────────────────────────────────────────
@dataclass(slots=True)
class Position:
    qty: float
    avg_cost: float          # 주당 평균 취득원가(매수 수수료 포함)
    entry_date: str
    entry_open: float        # 최초 진입 시가(원시)


@dataclass(slots=True)
class Trade:
    date: str
    ticker: str
    side: str                # buy | sell
    qty: float
    fill_price: float
    fee: float
    notional: float          # 체결가 × 수량
    slip_cost: float = 0.0   # 슬리피지로 지불한 금액(시가 대비)
    pnl: float | None = None         # 매도 시 실현손익(수수료 차감)
    holding_days: int | None = None  # 매도 시 보유 거래일 수


@dataclass(slots=True)
class Skip:
    date: str
    ticker: str
    reason: str              # round_lot | cash | no_bar | min_trade
    target_weight: float
    price: float


@dataclass(slots=True)
class DailyRow:
    date: str
    equity: float
    cash: float
    invested: float
    exposure: float          # invested / equity


@dataclass
class BacktestResult:
    name: str
    start: str
    end: str
    initial: float
    final: float
    equity: list[tuple[str, float]]
    daily: list[DailyRow]
    trades: list[Trade]
    skips: list[Skip]
    costs: CostModel
    fractional: bool
    decisions: list[tuple[str, dict[str, float]]] = field(default_factory=list)
    meta: dict = field(default_factory=dict)

    # 편의 ---------------------------------------------------------
    @property
    def years(self) -> float:
        from datetime import date

        d0 = date.fromisoformat(self.start)
        d1 = date.fromisoformat(self.end)
        return max((d1 - d0).days / 365.25, 1e-9)

    @property
    def sells(self) -> list[Trade]:
        return [t for t in self.trades if t.side == "sell"]

    @property
    def buys(self) -> list[Trade]:
        return [t for t in self.trades if t.side == "buy"]

    def total_fees(self) -> float:
        return sum(t.fee for t in self.trades)

    def turnover_notional(self) -> float:
        return sum(t.notional for t in self.trades)


# ────────────────────────────────────────────────────────────────
# 전략 인터페이스
# ────────────────────────────────────────────────────────────────
class Strategy(Protocol):
    name: str

    def warmup_days(self) -> int: ...

    def on_close(self, ctx: "Context") -> dict[str, float] | None: ...


@dataclass
class Context:
    date: str
    index: int
    book: PriceBook
    cash: float
    equity: float
    positions: dict[str, Position]
    _cal: list[str]

    # 가격 -------------------------------------------------------
    def bars(self, ticker: str, n: int) -> list[Bar]:
        return self.book.bars_upto(ticker, self.date, n)

    def closes(self, ticker: str, n: int) -> list[float]:
        return self.book.closes(ticker, self.date, n)

    def close(self, ticker: str) -> float | None:
        return self.book.close(ticker, self.date)

    # 포트폴리오 -------------------------------------------------
    def current_weights(self) -> dict[str, float]:
        if self.equity <= 0:
            return {}
        out = {}
        for tk, pos in self.positions.items():
            px = self.book.close(tk, self.date)
            if px is None:
                px = pos.avg_cost
            out[tk] = pos.qty * px / self.equity
        return out

    def qty(self, ticker: str) -> float:
        pos = self.positions.get(ticker)
        return pos.qty if pos else 0.0

    def avg_cost(self, ticker: str) -> float | None:
        pos = self.positions.get(ticker)
        return pos.avg_cost if pos else None

    def entry_date(self, ticker: str) -> str | None:
        pos = self.positions.get(ticker)
        return pos.entry_date if pos else None

    def holding_days(self, ticker: str) -> int:
        pos = self.positions.get(ticker)
        if not pos:
            return 0
        try:
            return self._cal.index(self.date) - self._cal.index(pos.entry_date)
        except ValueError:
            return 0

    def is_month_end(self) -> bool:
        i = self.index
        if i + 1 >= len(self._cal):
            return True
        return self._cal[i + 1][:7] != self.date[:7]


# ────────────────────────────────────────────────────────────────
# 설정·실행
# ────────────────────────────────────────────────────────────────
@dataclass
class RunConfig:
    capital: float = 680.0
    costs: CostModel = BASE
    fractional: bool = False
    min_trade_usd: float = 0.0
    cash_ticker: str = "BIL"
    cash_yield: bool = True


class Backtester:
    def __init__(self, book: PriceBook, strategy: Strategy, cfg: RunConfig | None = None):
        self.book = book
        self.strategy = strategy
        self.cfg = cfg or RunConfig()
        self.cash = float(self.cfg.capital)
        self.positions: dict[str, Position] = {}
        self.trades: list[Trade] = []
        self.skips: list[Skip] = []
        self.daily: list[DailyRow] = []
        self.decisions: list[tuple[str, dict[str, float]]] = []
        self._last_close: dict[str, float] = {}
        self._cash_prev: dict[str, float] = {}
        self._cal: list[str] = []
        self._cash_ret_cache: dict[str, float] = {}

    # 현금 이자 --------------------------------------------------
    def _cash_return(self, date: str) -> float:
        tk = self.cfg.cash_ticker
        if not self.cfg.cash_yield or tk not in self.book.series:
            return 0.0
        if date in self._cash_ret_cache:
            return self._cash_ret_cache[date]
        cur = self.book.close(tk, date)
        ret = 0.0
        if cur is not None:
            prev = self._cash_prev.get(tk)
            if prev:
                ret = cur / prev - 1.0
            self._cash_prev[tk] = cur
        self._cash_ret_cache[date] = ret
        return ret

    # 체결 -------------------------------------------------------
    def _equity_at_open(self, date: str, open_px: dict[str, float]) -> float:
        total = self.cash
        for tk, pos in self.positions.items():
            total += pos.qty * (open_px.get(tk) or self._last_close.get(tk) or pos.avg_cost)
        return total

    def _record_skip(self, date: str, tk: str, reason: str, weight: float, px: float) -> None:
        self.skips.append(Skip(date=date, ticker=tk, reason=reason, target_weight=weight, price=px))

    def _sell(self, date: str, tk: str, qty: float, open_px: float) -> None:
        pos = self.positions[tk]
        qty = min(qty, pos.qty)
        if qty <= 0:
            return
        px, fee = self.cfg.costs.sell(open_px, qty)
        notional = px * qty
        proceeds = notional - fee
        pnl = proceeds - qty * pos.avg_cost
        self.cash += proceeds
        idx_today = self._cal.index(date) if date in self._cal else 0
        try:
            hold = idx_today - self._cal.index(pos.entry_date)
        except ValueError:
            hold = None
        self.trades.append(
            Trade(date=date, ticker=tk, side="sell", qty=qty, fill_price=px,
                  fee=fee, notional=notional, slip_cost=qty * abs(open_px - px),
                  pnl=pnl, holding_days=hold)
        )
        pos.qty -= qty
        if pos.qty <= 1e-9:
            del self.positions[tk]

    def _buy(self, date: str, tk: str, qty: float, open_px: float) -> None:
        px, fee = self.cfg.costs.buy(open_px, qty)
        notional = px * qty
        total = notional + fee
        if total > self.cash + 1e-9:
            qty = max(self.cfg.costs.shares_for(self.cash, open_px, self.cfg.fractional), 0.0)
            if qty <= 0:
                self._record_skip(date, tk, "cash", 0.0, open_px)
                return
            px, fee = self.cfg.costs.buy(open_px, qty)
            notional = px * qty
            total = notional + fee
        self.cash -= total
        if tk in self.positions:
            pos = self.positions[tk]
            pos.avg_cost = (pos.qty * pos.avg_cost + total) / (pos.qty + qty)
            pos.qty += qty
        else:
            self.positions[tk] = Position(qty=qty, avg_cost=total / qty, entry_date=date, entry_open=open_px)
        self.trades.append(
            Trade(date=date, ticker=tk, side="buy", qty=qty, fill_price=px, fee=fee,
                  notional=notional, slip_cost=qty * abs(px - open_px))
        )

    def _rebalance(self, date: str, targets: dict[str, float]) -> None:
        tickers = set(targets) | set(self.positions)
        open_px: dict[str, float] = {}
        for tk in tickers:
            bar = self.book.bar(tk, date)
            if bar is not None:
                open_px[tk] = bar.open
            else:
                self._record_skip(date, tk, "no_bar", targets.get(tk, 0.0), 0.0)

        equity_open = self._equity_at_open(date, open_px)
        if equity_open <= 0:
            return

        # 목표 수량
        desired: dict[str, float] = {}
        for tk, w in targets.items():
            if w <= 0:
                desired[tk] = 0.0
                continue
            px = open_px.get(tk)
            if px is None:
                continue
            q = self.cfg.costs.shares_for(w * equity_open, px, self.cfg.fractional)
            desired[tk] = q
            if q <= 0:
                self._record_skip(date, tk, "round_lot", w, px)

        # 매도 먼저
        for tk in list(self.positions):
            want = desired.get(tk, 0.0)
            pos = self.positions[tk]
            if pos.qty - want > 1e-9:
                qty = pos.qty - want
                px = open_px.get(tk)
                if px is None:
                    continue
                fill = self.cfg.costs.sell_fill_price(px)
                if qty * fill < self.cfg.min_trade_usd:
                    self._record_skip(date, tk, "min_trade", targets.get(tk, 0.0), px)
                    continue
                self._sell(date, tk, qty, px)

        # 매수 나중
        for tk, want in desired.items():
            held = self.positions[tk].qty if tk in self.positions else 0.0
            need = want - held
            if need <= 1e-9:
                continue
            px = open_px.get(tk)
            if px is None:
                continue
            fill = self.cfg.costs.buy_fill_price(px)
            if need * fill < self.cfg.min_trade_usd:
                self._record_skip(date, tk, "min_trade", targets.get(tk, 0.0), px)
                continue
            afford = self.cfg.costs.shares_for(self.cash, px, self.cfg.fractional)
            qty = min(need, afford)
            if qty <= 1e-9:
                self._record_skip(date, tk, "cash", targets.get(tk, 0.0), px)
                continue
            if qty < need - 1e-9:
                self._record_skip(date, tk, "cash", targets.get(tk, 0.0), px)
            self._buy(date, tk, qty, px)

    # 실행 -------------------------------------------------------
    def run(self, start: str | None = None, end: str | None = None) -> BacktestResult:
        full_cal = self.book.trading_days(None, end)
        if len(full_cal) < 2:
            raise ValueError("거래일이 2일 미만이다")
        warmup = max(int(self.strategy.warmup_days()), 0)
        # 워밍업은 '시작일 이전 데이터'로 소화한다. 평가는 start 부터.
        i0 = 0
        if start:
            i0 = next((i for i, d in enumerate(full_cal) if d >= start), len(full_cal) - 1)
        i0 = max(i0, min(warmup, len(full_cal) - 1))
        cal = full_cal
        if len(cal) - i0 < 2:
            raise ValueError("평가 구간이 2거래일 미만이다")
        self._cal = cal

        pending: dict[str, float] | None = None
        for i in range(i0, len(cal)):
            date = cal[i]
            # 1) 어제 종가에 낸 주문을 오늘 시가에 체결
            if pending is not None:
                self._rebalance(date, pending)
                pending = None

            # 2) 오늘 종가로 현금 이자·평가
            self.cash *= 1.0 + self._cash_return(date)
            invested = 0.0
            for tk, pos in self.positions.items():
                px = self.book.close(tk, date)
                if px is None:
                    px = self._last_close.get(tk, pos.avg_cost)
                else:
                    self._last_close[tk] = px
                invested += pos.qty * px
            equity = self.cash + invested
            self.daily.append(
                DailyRow(date=date, equity=equity, cash=self.cash, invested=invested,
                         exposure=(invested / equity) if equity > 0 else 0.0)
            )

            # 3) 종가 신호 → 내일 시가 주문
            ctx = Context(date=date, index=i, book=self.book, cash=self.cash,
                          equity=equity, positions=self.positions, _cal=cal)
            target = self.strategy.on_close(ctx)
            if target is not None:
                pending = {k: float(v) for k, v in target.items()}
                self.decisions.append((date, dict(pending)))

        if not self.daily:
            raise ValueError("평가 구간이 비었다")
        equity_curve = [(r.date, r.equity) for r in self.daily]
        return BacktestResult(
            name=getattr(self.strategy, "name", "strategy"),
            start=equity_curve[0][0],
            end=equity_curve[-1][0],
            initial=float(self.cfg.capital),
            final=equity_curve[-1][1],
            equity=equity_curve,
            daily=self.daily,
            trades=self.trades,
            skips=self.skips,
            costs=self.cfg.costs,
            fractional=self.cfg.fractional,
            decisions=self.decisions,
            meta={"warmup_days": warmup},
        )


def run(book: PriceBook, strategy: Strategy, cfg: RunConfig | None = None,
        start: str | None = None, end: str | None = None) -> BacktestResult:
    return Backtester(book, strategy, cfg).run(start=start, end=end)
