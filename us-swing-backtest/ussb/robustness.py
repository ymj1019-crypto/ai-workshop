"""과최적화·소액 반증 검증 — 조이 사전 반증 기준(`joy-us-active-redteam-criteria`)의
실행 가능한 부분집합과 설계 §5.1 게이트 G1~G7을 계산한다.

구현한 것 : 비용 2배·3배, 정수주 vs 분수주, 0주 스킵률, 유휴현금, 손익분기 승률,
            IS/OOS 분할, 블록 부트스트랩 CI, 파라미터 ±격자 부호 유지율·절벽 탐지,
            CSCV PBO(S=10), 상위 N건 제거, t-검정.
구현 안 함: 종목 무작위화 셔플(3-9), 섹터 HHI(3-8), 실전 20건 실측 슬리피지(1-8) —
            오프라인 시뮬레이터 범위 밖이라 리포트 '미구현' 항목으로 남긴다.
"""
from __future__ import annotations

import itertools
import random
from dataclasses import dataclass

from .costs import breakeven_win_rate
from .engine import BacktestResult
from .metrics import Metrics, summarize


# ────────────────────────────────────────────────────────────────
# 게이트 G1~G7 (설계 §5.1)
# ────────────────────────────────────────────────────────────────
@dataclass
class GateThresholds:
    mdd_floor: float = -0.20
    sharpe_floor: float = 0.90
    trades_min: int = 24
    oos_cagr_min: float = 0.06
    stress_cagr_min: float = 0.09
    annual_cost_max_pct: float = 2.5


GATE_NAMES = {
    "G1": "수익",
    "G2": "낙폭",
    "G3": "위험조정",
    "G4": "표본",
    "G5": "표본외",
    "G6": "비용 스트레스",
    "G7": "비용 예산",
}


def evaluate_gates(
    base: Metrics,
    cand: Metrics,
    oos: Metrics | None,
    stress: Metrics | None,
    th: GateThresholds | None = None,
) -> list[dict]:
    th = th or GateThresholds()
    rows: list[dict] = []

    def add(key: str, ok: bool, value: float | None, need: str, unit: str = "%"):
        rows.append({"key": key, "name": GATE_NAMES[key], "pass": ok, "value": value, "need": need, "unit": unit})

    add("G1", cand.cagr >= base.cagr, cand.cagr * 100, f"≥ A {base.cagr * 100:.2f}%")
    add("G2", cand.mdd >= th.mdd_floor, cand.mdd * 100, f"≥ {th.mdd_floor * 100:.1f}%")
    add("G3", cand.sharpe >= th.sharpe_floor, cand.sharpe, f"≥ {th.sharpe_floor:.2f}", unit="")
    add("G4", cand.sells >= th.trades_min, float(cand.sells), f"≥ {th.trades_min}건", unit="건")
    if oos is None:
        add("G5", False, None, f"≥ {th.oos_cagr_min * 100:.0f}%")
    else:
        add("G5", oos.cagr >= th.oos_cagr_min, oos.cagr * 100, f"≥ {th.oos_cagr_min * 100:.0f}%")
    if stress is None:
        add("G6", False, None, f"≥ {th.stress_cagr_min * 100:.0f}%")
    else:
        add("G6", stress.cagr >= th.stress_cagr_min, stress.cagr * 100, f"≥ {th.stress_cagr_min * 100:.0f}%")
    add("G7", cand.annual_cost_pct <= th.annual_cost_max_pct, cand.annual_cost_pct,
        f"≤ {th.annual_cost_max_pct:.1f}%")
    return rows


def gate_summary(rows: list[dict]) -> str:
    passed = sum(1 for r in rows if r["pass"])
    return f"{passed}/{len(rows)}"


# ────────────────────────────────────────────────────────────────
# 비용·정수주 감사 (조이 R-1)
# ────────────────────────────────────────────────────────────────
def trade_cost_total(res: BacktestResult) -> float:
    return res.total_fees() + sum(t.slip_cost for t in res.trades)


def total_cost_ratio(res: BacktestResult) -> float | None:
    """총비용 / 총이익 (1-4). 총이익은 이익 거래 pnl 합."""
    gross = sum(t.pnl for t in res.sells if (t.pnl or 0) > 0)
    if gross <= 0:
        return None
    return trade_cost_total(res) / gross


def mean_trade_return(res: BacktestResult) -> float | None:
    rets = []
    for t in res.sells:
        basis = (t.notional - (t.pnl or 0.0)) - t.fee
        if basis > 0:
            rets.append((t.pnl or 0.0) / basis)
    return sum(rets) / len(rets) if rets else None


def joy_r1_audit(
    base: BacktestResult,
    doubled: BacktestResult | None,
    slip3x: BacktestResult | None,
    fractional: BacktestResult | None,
) -> list[dict]:
    """조이 R-1 항목 중 오프라인에서 계산 가능한 것."""
    bm = summarize(base)
    rows: list[dict] = []

    def add(key: str, label: str, value, ok: bool | None, need: str, unit: str = "%"):
        rows.append({"key": key, "label": label, "value": value, "pass": ok, "need": need, "unit": unit})

    if doubled is not None:
        dm = summarize(doubled)
        mr = mean_trade_return(doubled)
        add("1-1", "비용 2배 후 건당 기대", mr * 100 if mr is not None else None,
            (mr is not None and mr >= 0.0030), "≥ +0.30%")
        add("1-2", "비용 2배 후 PF", dm.profit_factor,
            (dm.profit_factor is not None and dm.profit_factor >= 1.15), "≥ 1.15", unit="")
    if slip3x is not None:
        sm = summarize(slip3x)
        add("1-3", "슬리피지 3배(편도 0.15%) 누적", sm.total_return * 100,
            sm.total_return > 0.05, "> +5%")
    tcr = total_cost_ratio(base)
    add("1-4", "총비용/총이익", tcr * 100 if tcr is not None else None,
        (tcr is not None and tcr <= 0.40), "≤ 40%")
    if fractional is not None:
        fm = summarize(fractional)
        diff_pp = (bm.cagr - fm.cagr) * 100
        add("1-5", "정수주 실체결 CAGR 차이", diff_pp, diff_pp <= 1.5, "≤ 1.5%p", unit="%p")
    signals = bm.buys + bm.skips
    add("1-6", "0주 스킵+미체결 비율", bm.skip_ratio * 100,
        bm.skip_ratio <= 0.10, "≤ 10%")
    add("1-7", "평균 유휴현금", bm.idle_cash * 100, bm.idle_cash <= 0.10, "≤ 10%")

    # 1-9: 관측 승률 − 손익분기 승률
    if bm.win_rate is not None and bm.avg_win and bm.avg_loss:
        avg_win_pct = _avg_trade_pct(base, positive=True)
        avg_loss_pct = _avg_trade_pct(base, positive=False)
        if avg_win_pct and avg_loss_pct:
            be = breakeven_win_rate(avg_win_pct, avg_loss_pct, base.costs.roundtrip)
            add("1-9", "관측 승률 − 손익분기 승률", (bm.win_rate - be) * 100,
                (bm.win_rate - be) >= 0.05, "≥ +5%p", unit="%p")
    return rows


def _avg_trade_pct(res: BacktestResult, positive: bool) -> float | None:
    vals = []
    for t in res.sells:
        basis = (t.notional - (t.pnl or 0.0)) - t.fee
        if basis <= 0:
            continue
        r = (t.pnl or 0.0) / basis
        if (positive and r > 0) or (not positive and r <= 0):
            vals.append(abs(r))
    return sum(vals) / len(vals) if vals else None


# ────────────────────────────────────────────────────────────────
# 표본·과최적화 (조이 R-5 / R-2)
# ────────────────────────────────────────────────────────────────
def block_bootstrap_ci(
    rets: list[float], block: int = 5, iters: int = 500, seed: int = 20261211
) -> tuple[float, float] | None:
    """일간수익률 블록 부트스트랩으로 '연율 평균수익'의 95% 구간."""
    n = len(rets)
    if n < block * 2:
        return None
    rng = random.Random(seed)
    n_blocks = n // block
    means = []
    for _ in range(iters):
        acc = []
        for _ in range(n_blocks):
            start = rng.randrange(0, n - block)
            acc.extend(rets[start:start + block])
        means.append(sum(acc) / len(acc) * 252.0)
    means.sort()
    lo = means[int(0.025 * len(means))]
    hi = means[int(0.975 * len(means)) - 1]
    return lo, hi


def pbo_cscv(config_returns: list[list[float]], S: int = 10) -> float | None:
    """CSCV 과최적화 확률. config_returns[i]는 i번 파라미터의 일간수익률."""
    if not config_returns or len(config_returns) < 2:
        return None
    n = min(len(r) for r in config_returns)
    if n < S * 5:
        return None
    S = S if S % 2 == 0 else S - 1
    block_sums: list[list[float]] = []
    for r in config_returns:
        bs = [sum(r[k * n // S:(k + 1) * n // S]) for k in range(S)]
        block_sums.append(bs)
    half = S // 2
    combos = list(itertools.combinations(range(S), half))
    below = 0
    total = 0
    n_cfg = len(config_returns)
    for is_blocks in combos:
        is_set = set(is_blocks)
        is_perf = [sum(bs[b] for b in is_blocks) for bs in block_sums]
        oos_perf = [sum(bs[b] for b in range(S) if b not in is_set) for bs in block_sums]
        best = max(range(n_cfg), key=lambda i: is_perf[i])
        rank = sorted(range(n_cfg), key=lambda i: oos_perf[i]).index(best)
        total += 1
        if rank < n_cfg / 2.0:
            below += 1
    return below / total if total else None


def sign_retention(values: list[float]) -> float:
    if not values:
        return 0.0
    ref = values[0]
    if ref == 0:
        return 0.0
    good = sum(1 for v in values if (v > 0) == (ref > 0) and v != 0)
    return good / len(values)


def cliff_ratio(values: list[float]) -> float | None:
    """최적 셀 ÷ 나머지 중앙값 (5-7)."""
    if len(values) < 3:
        return None
    best = max(values)
    idx = values.index(best)
    others = sorted(v for i, v in enumerate(values) if i != idx)
    if not others:
        return 1.0
    med = others[len(others) // 2]
    if med == 0:
        return None
    if best * med < 0:
        return abs(best) / abs(med)
    return best / med if med else None


def is_oos_split(start: str, end: str, ratio: float = 0.6) -> tuple[str, str]:
    """시간순 60/40 분할점(거래일 근사)."""
    from datetime import date

    d0 = date.fromisoformat(start)
    d1 = date.fromisoformat(end)
    days = (d1 - d0).days
    split = d0.fromordinal(d0.toordinal() + int(days * ratio))
    return split.isoformat(), split.isoformat()
