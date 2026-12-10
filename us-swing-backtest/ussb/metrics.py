"""성과 지표 — 일간 자본곡선에서 계산한다(설계 §3 리스크 항목과 같은 정의)."""
from __future__ import annotations

import math
from dataclasses import dataclass

from .engine import BacktestResult


@dataclass
class Metrics:
    name: str
    start: str
    end: str
    years: float
    initial: float
    final: float
    total_return: float
    cagr: float
    mdd: float
    sharpe: float
    vol: float
    worst_12m: float | None
    sells: int
    buys: int
    trades_per_year: float
    win_rate: float | None
    profit_factor: float | None
    avg_win: float | None       # 평균 이익(달러)
    avg_loss: float | None      # 평균 손실(달러)
    avg_hold: float | None
    exposure: float
    idle_cash: float
    idle_cash_holding: float
    fees: float
    annual_cost_pct: float      # 연 비용 / 평균 NAV
    turnover: float             # 거래 명목 / 평균 NAV / 년
    skips: int
    skip_ratio: float
    max_consec_losses: int
    max_dd_days: int
    t_stat: float | None
    trade_sd: float | None

    def as_row(self) -> dict:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}


def _equity_series(res: BacktestResult) -> list[tuple[str, float]]:
    return list(res.equity)


def _daily_returns(eq: list[float]) -> list[float]:
    return [eq[i] / eq[i - 1] - 1.0 for i in range(1, len(eq)) if eq[i - 1] > 0]


def max_drawdown(eq: list[float]) -> float:
    if not eq:
        return 0.0
    peak = eq[0]
    mdd = 0.0
    for v in eq:
        peak = max(peak, v)
        if peak > 0:
            mdd = min(mdd, v / peak - 1.0)
    return mdd


def _longest_dd_days(eq: list[float]) -> int:
    peak = eq[0] if eq else 0.0
    peak_i = 0
    start_i = 0
    worst = 0
    for i, v in enumerate(eq):
        if v >= peak:
            peak = v
            peak_i = i
            start_i = i
        else:
            worst = max(worst, i - peak_i)
    return worst


def _worst_12m(eq: list[float]) -> float | None:
    if len(eq) <= 252:
        return None
    worst = 0.0
    for i in range(252, len(eq)):
        if eq[i - 252] > 0:
            worst = min(worst, eq[i] / eq[i - 252] - 1.0)
    return worst


def _sharpe(rets: list[float]) -> tuple[float, float]:
    if len(rets) < 2:
        return 0.0, 0.0
    n = len(rets)
    mean = sum(rets) / n
    var = sum((r - mean) ** 2 for r in rets) / (n - 1)
    sd = math.sqrt(var)
    sharpe = (mean / sd * math.sqrt(252)) if sd > 0 else 0.0
    vol = sd * math.sqrt(252)
    return sharpe, vol


def _trade_stats(res: BacktestResult) -> dict:
    sells = res.sells
    wins = [t for t in sells if (t.pnl or 0) > 0]
    losses = [t for t in sells if (t.pnl or 0) <= 0]
    gross_win = sum(t.pnl for t in wins)
    gross_loss = -sum(t.pnl for t in losses)
    rets = []
    for t in sells:
        cost_basis = (t.notional - (t.pnl or 0.0)) - t.fee
        if cost_basis > 0:
            rets.append((t.pnl or 0.0) / cost_basis)
    t_stat = None
    sd = None
    if len(rets) >= 3:
        n = len(rets)
        mean = sum(rets) / n
        var = sum((r - mean) ** 2 for r in rets) / (n - 1)
        sd = math.sqrt(var)
        if sd > 0:
            t_stat = mean / (sd / math.sqrt(n))
    holds = [t.holding_days for t in sells if t.holding_days is not None]
    # 최대 연속손실
    streak = 0
    worst = 0
    for t in sells:
        if (t.pnl or 0) <= 0:
            streak += 1
            worst = max(worst, streak)
        else:
            streak = 0
    return {
        "sells": len(sells),
        "buys": len(res.buys),
        "win_rate": (len(wins) / len(sells)) if sells else None,
        "profit_factor": (gross_win / gross_loss) if gross_loss > 0 else (None if not wins else float("inf")),
        "avg_win": (gross_win / len(wins)) if wins else None,
        "avg_loss": (-gross_loss / len(losses)) if losses else None,
        "avg_hold": (sum(holds) / len(holds)) if holds else None,
        "max_consec_losses": worst,
        "t_stat": t_stat,
        "trade_sd": sd,
        "trade_rets": rets,
    }


def summarize(res: BacktestResult) -> Metrics:
    eq = [v for _, v in res.equity]
    rets = _daily_returns(eq)
    sharpe, vol = _sharpe(rets)
    years = res.years
    initial, final = res.initial, res.final
    cagr = (final / initial) ** (1.0 / years) - 1.0 if initial > 0 and years > 0 else 0.0
    avg_nav = sum(eq) / len(eq) if eq else initial
    fees = res.total_fees()
    ts = _trade_stats(res)
    daily = res.daily
    idle = [r.cash / r.equity for r in daily if r.equity > 0]
    idle_holding = [r.cash / r.equity for r in daily if r.equity > 0 and r.invested > 0]
    skips = len(res.skips)
    signals = ts["buys"] + skips
    return Metrics(
        name=res.name,
        start=res.start,
        end=res.end,
        years=years,
        initial=initial,
        final=final,
        total_return=final / initial - 1.0 if initial > 0 else 0.0,
        cagr=cagr,
        mdd=max_drawdown(eq),
        sharpe=sharpe,
        vol=vol,
        worst_12m=_worst_12m(eq),
        sells=ts["sells"],
        buys=ts["buys"],
        trades_per_year=ts["sells"] / years if years > 0 else 0.0,
        win_rate=ts["win_rate"],
        profit_factor=ts["profit_factor"],
        avg_win=ts["avg_win"],
        avg_loss=ts["avg_loss"],
        avg_hold=ts["avg_hold"],
        exposure=(sum(r.exposure for r in daily) / len(daily)) if daily else 0.0,
        idle_cash=(sum(idle) / len(idle)) if idle else 0.0,
        idle_cash_holding=(sum(idle_holding) / len(idle_holding)) if idle_holding else 0.0,
        fees=fees,
        annual_cost_pct=(fees / avg_nav / years * 100.0) if avg_nav > 0 and years > 0 else 0.0,
        turnover=(res.turnover_notional() / avg_nav / years) if avg_nav > 0 and years > 0 else 0.0,
        skips=skips,
        skip_ratio=(skips / signals) if signals else 0.0,
        max_consec_losses=ts["max_consec_losses"],
        max_dd_days=_longest_dd_days(eq),
        t_stat=ts["t_stat"],
        trade_sd=ts["trade_sd"],
    )


def yearly_returns(res: BacktestResult) -> dict[str, float]:
    """연도별 수익률(%). 첫 해는 그 해 첫 관측 대비."""
    out: dict[str, float] = {}
    last_by_year: dict[str, float] = {}
    prev_year_end: float | None = None
    cur_year = res.equity[0][0][:4]
    base = res.equity[0][1]
    for date, v in res.equity:
        y = date[:4]
        if y != cur_year:
            if prev_year_end is not None:
                out[cur_year] = (prev_year_end / base - 1.0) * 100.0
            base = prev_year_end if prev_year_end is not None else base
            cur_year = y
        prev_year_end = v
        last_by_year[y] = v
    if prev_year_end is not None:
        out[cur_year] = (prev_year_end / base - 1.0) * 100.0
    return out


def slice_result(res: BacktestResult, start: str | None = None, end: str | None = None) -> BacktestResult:
    """기간 부분집합. 자본곡선은 구간 첫 값에서 다시 시작한다(수익률 계산용)."""
    daily = [r for r in res.daily if (start is None or r.date >= start) and (end is None or r.date <= end)]
    if not daily:
        raise ValueError("구간에 관측이 없다")
    trades = [t for t in res.trades if (start is None or t.date >= start) and (end is None or t.date <= end)]
    skips = [s for s in res.skips if (start is None or s.date >= start) and (end is None or s.date <= end)]
    eq = [(r.date, r.equity) for r in daily]
    return BacktestResult(
        name=res.name,
        start=eq[0][0],
        end=eq[-1][0],
        initial=eq[0][1],
        final=eq[-1][1],
        equity=eq,
        daily=daily,
        trades=trades,
        skips=skips,
        costs=res.costs,
        fractional=res.fractional,
        decisions=[d for d in res.decisions if (start is None or d[0] >= start) and (end is None or d[0] <= end)],
        meta=dict(res.meta),
    )


def top_n_removed_return(res: BacktestResult, n: int) -> float:
    """상위 n개 이익 거래를 제거한 최종 자본(수익률) — 조이 R-5 5-3~5-5."""
    sells = sorted(res.sells, key=lambda t: (t.pnl or 0.0), reverse=True)
    removed = sum(max(t.pnl or 0.0, 0.0) for t in sells[:n])
    return (res.final - removed) / res.initial - 1.0


def format_pct(x: float | None, digits: int = 2) -> str:
    if x is None:
        return "—"
    return f"{x * 100:.{digits}f}%"
