"""미국 듀얼모멘텀 + 단기국채 완충 A 65/35 — 신호와 목표 비중 (순수 함수).

규칙 출처: data/reports/mugeuk-us-dual-mom-dd-fix-20261206.md §7.2·§7.3
           (검증: data/reports/gptdot-us-dual-mom-a-final-20261206.md)

  t   = 각 월의 마지막 SPY 거래일 종가
  M12(x) = P_t(x) / P_{t-252}(x) - 1
  w*  = argmax(M12(QQQ), M12(SPY))
  M12(w*) > 0 → risk = w*,  아니면 M12(IEF) > 0 → risk = IEF, 아니면 현금(완충 100%)
  A: 위험 비중 r=0.65 → 목표 w_risk = r, w_buffer = 1-r
  밴드 5%p: |목표 - 현재| <= 0.05 인 다리는 거래하지 않고 현재 비중을 목표로 쓴다.
"""
from __future__ import annotations

from collections import OrderedDict
from typing import Iterable, Mapping, Sequence
import datetime as dt

Series = Sequence[tuple[str, float]]


def month_end_dates(series: Series) -> list[str]:
    """월별 마지막 관측일 목록(오름차순). 시리즈에 존재하는 날짜만 쓴다."""
    last_by_month: "OrderedDict[str, str]" = OrderedDict()
    for d, _ in series:
        last_by_month[d[:7]] = d
    return list(last_by_month.values())


def last_completed_month_end(series: Series, today: str | None = None) -> str | None:
    """마지막 '완결된' 월말 거래일을 돌려준다.

    today(KST 기준일)가 속한 달은 아직 끝나지 않았으므로 쓰지 않는다. 신호는
    완결된 달의 마지막 거래일에 계산하고, 주문은 그 다음 거래일에 낸다(설계 §7.5).
    """
    ends = month_end_dates(series)
    if not ends:
        return None
    if today is None:
        today = dt.date.today().isoformat()
    for d in reversed(ends):
        if d[:7] < today[:7]:
            return d
    return None


def momentum(series: Series, t: str, lookback: int = 252) -> float | None:
    """M12: t 종가 / t-lookback 종가 - 1. 252거래일 전 관측이 없으면 None."""
    idx = {d: i for i, (d, _) in enumerate(series)}
    if t not in idx:
        return None
    j = idx[t]
    k = j - lookback
    if k < 0:
        return None
    base = series[k][1]
    if not base:
        return None
    return series[j][1] / base - 1.0


def pick_risk(
    prices: Mapping[str, Series],
    t: str,
    risk_universe: Sequence[str] = ("QQQ", "SPY"),
    defensive: str = "IEF",
    lookback: int = 252,
) -> dict:
    """신호일 t의 위험자산 선택. 반환: {risk, reason, m12:{ticker: 값|None}}"""
    m12 = {tk: momentum(prices[tk], t, lookback) if tk in prices else None for tk in (*risk_universe, defensive)}
    available = [tk for tk in risk_universe if m12.get(tk) is not None]
    if not available:
        return {"risk": None, "reason": "no_data", "m12": m12}

    best = max(available, key=lambda tk: m12[tk])
    if m12[best] > 0:
        return {"risk": best, "reason": f"{best} 12개월 모멘텀 양수·최고", "m12": m12}
    if m12.get(defensive) is not None and m12[defensive] > 0:
        return {"risk": defensive, "reason": f"위험자산 음수 → {defensive} 방어", "m12": m12}
    return {"risk": "CASH", "reason": "위험자산·방어 모두 음수 → 현금(완충 100%)", "m12": m12}


def target_weights(
    risk: str,
    risk_ratio: float,
    buffer: str,
    alias: Mapping[str, str] | None = None,
) -> dict[str, float]:
    """신호 결과를 '실행 티커' 기준 목표 비중으로 바꾼다."""
    alias = alias or {}
    if risk is None:
        raise ValueError("risk가 None입니다(가격 데이터 부족)")
    if risk == "CASH":
        return {alias.get(buffer, buffer): 1.0}
    ex = alias.get(risk, risk)
    buf = alias.get(buffer, buffer)
    if ex == buf:  # 실행 티커가 같아지면 완충을 합산
        return {ex: 1.0}
    return {ex: round(risk_ratio, 6), buf: round(1.0 - risk_ratio, 6)}


def apply_band(
    targets: Mapping[str, float],
    current: Mapping[str, float],
    band: float = 0.05,
) -> dict[str, float]:
    """설계 §7.3 밴드. 밴드 안이면 그 다리는 현재 비중을 목표로 쓰고, 남는 몫은
    거래하는 다리에 목표 비율대로 배분해 합계 1을 유지한다.

    주의: 밴드 잔차는 현금이 아니라 '그 다리의 기존 비중'으로 남긴다.
    """
    out = dict(targets)
    kept = [tk for tk in targets if abs(targets[tk] - current.get(tk, 0.0)) <= band]
    trading = [tk for tk in targets if tk not in kept]
    for tk in kept:
        out[tk] = current.get(tk, 0.0)

    # 보유 중인데 목표에 없는 티커(자산 교체·잔여 lot)는 밴드 판정과 무관하게 0으로 청산한다.
    # (목표 다리가 모두 밴드 안이면 조기 반환에 가로막혀 이 잔여 종목이 영원히 남았다 — 버그2)
    for tk, w in current.items():
        if tk not in out and w > 0:
            out[tk] = 0.0

    if not trading:
        # 전부 밴드 안 → 목표 다리는 거래 없음. 합계가 1보다 작은 몫(정수주 잔차·현금)은 현금으로 남긴다.
        return out

    remainder = sum(targets.values()) - sum(out[tk] for tk in kept)
    tsum = sum(targets[tk] for tk in trading)
    for tk in trading:
        out[tk] = round(remainder * (targets[tk] / tsum), 6) if tsum else 0.0
    return out


def next_signal_after(series: Series, t: str) -> str | None:
    """t 이후 첫 월말 거래일(테스트·로그용)."""
    for d in month_end_dates(series):
        if d > t:
            return d
    return None


def m12_table(prices: Mapping[str, Series], t: str, tickers: Iterable[str], lookback: int = 252) -> dict:
    return {tk: momentum(prices[tk], t, lookback) for tk in tickers if tk in prices}
