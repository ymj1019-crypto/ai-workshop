"""목표 비중 → 정수주 주문 계획.

규칙 출처: mugeuk 설계 §7.5(체결)·§7.6(비용·$700 정수주), KIS 해외주식 제약은
data/reports/taboi-us-kis-api-spec-20261205.md.

- 1주 정수만(소수점 미지원). 목표금액 = 목표비중 × NAV ÷ 지정가, 내림.
- 매도 먼저 → 매수. 매수 예산은 매도 대금과 현금을 합친 범위 안에서만.
- 지정가만(모의투자 00 전용). 매수 +cushion, 매도 -cushion.
- 1회 티켓 $700: 신규 1주 가격이 티켓을 넘으면 그 주문은 내지 않는다.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, asdict
from typing import Mapping


@dataclass
class Order:
    side: str              # buy | sell
    ticker: str
    qty: int
    limit_price: float
    exchange: str
    ord_dvsn: str = "00"
    ref_price: float = 0.0
    est_amount: float = 0.0     # limit_price × qty
    est_fee: float = 0.0
    ticket: int = 1

    def as_dict(self) -> dict:
        d = asdict(self)
        d["est_amount"] = round(self.est_amount, 2)
        d["est_fee"] = round(self.est_fee, 4)
        return d


def round_price(p: float) -> float:
    """KIS 호가: $1 이상 소수 2자리, $1 미만 소수 4자리."""
    return round(p, 2) if p >= 1 else round(p, 4)


def limit_price(ref: float, side: str, cushion: float) -> float:
    raw = ref * (1 + cushion) if side == "buy" else ref * (1 - cushion)
    return round_price(raw)


def fee_of(side: str, amount: float, qty: int, fees: Mapping[str, float]) -> float:
    fee = amount * float(fees.get("commission", 0.0))
    if side == "sell":
        fee += amount * float(fees.get("sec_fee_sell", 0.0))
        fee += qty * float(fees.get("taf_per_share_sell", 0.0))
    return fee


def _split_tickets(qty: int, limit: float, ticket_usd: float) -> list[int]:
    """같은 지정가에서 1회 주문 금액이 ticket_usd를 넘지 않게 쪼갠다."""
    if ticket_usd <= 0 or limit <= 0:
        return [qty]
    per = max(1, int(math.floor(ticket_usd / limit)))
    out, left = [], qty
    while left > 0:
        take = min(per, left)
        out.append(take)
        left -= take
    return out


def plan_orders(
    targets: Mapping[str, float],
    holdings: Mapping[str, int],
    prices: Mapping[str, float],
    nav: float,
    exchange_of,
    fees: Mapping[str, float],
    cushion: float = 0.005,
    ticket_usd: float = 700.0,
    split_tickets: bool = True,
    min_drift_usd: float = 0.0,
) -> dict:
    """매도 → 매수 순서의 주문 목록과 잔차·비용 추정을 만든다."""
    positive = [tk for tk in targets if targets[tk] > 0]
    tickers = positive + [tk for tk in sorted(holdings) if tk not in positive]

    current_value = {tk: holdings.get(tk, 0) * prices.get(tk, 0.0) for tk in tickers}
    target_value = {tk: nav * targets.get(tk, 0.0) for tk in tickers}
    delta = {tk: target_value[tk] - current_value[tk] for tk in tickers}
    cash_before = nav - sum(current_value.values())

    sells: list[Order] = []
    buys: list[Order] = []

    # 1) 매도 — 보유 초과분. 잔고를 넘겨 팔지 않는다.
    for tk in tickers:
        if delta[tk] >= -max(min_drift_usd, 0.0):
            continue
        ref = prices.get(tk, 0.0)
        if ref <= 0:
            continue
        lim = limit_price(ref, "sell", cushion)
        qty = min(holdings.get(tk, 0), int(math.floor((-delta[tk]) / lim)))
        if qty <= 0:
            continue
        tickets = _split_tickets(qty, lim, ticket_usd) if split_tickets else [qty]
        for i, q in enumerate(tickets, 1):
            amt = lim * q
            sells.append(Order("sell", tk, q, lim, exchange_of(tk), ref_price=ref,
                               est_amount=amt, est_fee=fee_of("sell", amt, q, fees), ticket=i))

    # 2) 매수 — 매도 정산대금 + 기존 현금 범위 안에서만
    cash = cash_before + sum(o.est_amount - o.est_fee for o in sells)
    for tk in tickers:
        if delta[tk] <= max(min_drift_usd, 0.0):
            continue
        ref = prices.get(tk, 0.0)
        if ref <= 0:
            continue
        lim = limit_price(ref, "buy", cushion)
        if split_tickets and ticket_usd > 0 and lim > ticket_usd:
            continue  # 신규 1주가 티켓을 넘으면 통과시키지 않는다
        per_share = lim * (1 + float(fees.get("commission", 0.0)))
        qty = int(math.floor(min(delta[tk], cash) / per_share))
        if qty <= 0:
            continue
        tickets = _split_tickets(qty, lim, ticket_usd) if split_tickets else [qty]
        for i, q in enumerate(tickets, 1):
            amt = lim * q
            fee = fee_of("buy", amt, q, fees)
            if amt + fee > cash:      # 잔여 현금을 넘는 마지막 티켓은 건너뛴다
                continue
            cash -= amt + fee
            buys.append(Order("buy", tk, q, lim, exchange_of(tk), ref_price=ref,
                              est_amount=amt, est_fee=fee, ticket=i))

    orders = sells + buys
    proceeds = sum(o.est_amount for o in sells)
    sell_fees = sum(o.est_fee for o in sells)
    buy_spend = sum(o.est_amount for o in buys)
    buy_fees = sum(o.est_fee for o in buys)
    cash_after = cash_before + proceeds - sell_fees - buy_spend - buy_fees

    pos = {tk: holdings.get(tk, 0) for tk in holdings}
    for o in orders:
        pos[o.ticker] = pos.get(o.ticker, 0) + (o.qty if o.side == "buy" else -o.qty)
    value_after = {tk: max(q, 0) * prices.get(tk, 0.0) for tk, q in pos.items()}
    total_after = sum(value_after.values()) + max(cash_after, 0.0)

    return {
        "nav": round(nav, 2),
        "cash_before": round(cash_before, 2),
        "targets": {tk: round(w, 6) for tk, w in targets.items()},
        "current_value": {tk: round(v, 2) for tk, v in current_value.items()},
        "target_value": {tk: round(v, 2) for tk, v in target_value.items()},
        "delta_value": {tk: round(v, 2) for tk, v in delta.items()},
        "orders": orders,
        "sell_proceeds": round(proceeds, 2),
        "buy_spend": round(buy_spend, 2),
        "est_fees": round(sell_fees + buy_fees, 2),
        "cash_after": round(cash_after, 2),
        "projected_weights": {tk: round(v / total_after, 4) for tk, v in value_after.items() if v > 0}
        | ({"_cash": round(max(cash_after, 0.0) / total_after, 4)} if total_after else {}),
    }
