"""계획기 — 지정가 산출, 분할 매수 배분, 상한 내 정수주 계산.

원칙
  * **시장가 금지**: 주문구분은 지정가(00) 고정. 갭·급락에서 체결 가격을 통제할 수 없기 때문.
  * **호가단위 반올림**: 매수는 내림, 매도는 올림. 반올림 오차가 상한을 밀어 올리지 않게 한다.
  * **한도는 배분 뒤에 다시 확인**: 가중치대로 나눈 뒤에도 합계가 상한을 넘으면 잘라낸다.
  * **1회 몰빵 금지**: 2~3차 분할. 1차는 눌림 진입, 2차는 더 깊은 눌림 또는 재돌파 확인.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

from .config import Config
from .guards import PlanInvalid
from .indicators import Bar, Snapshot

TICK_TABLE = (
    (2_000, 1),
    (5_000, 5),
    (20_000, 10),
    (50_000, 50),
    (200_000, 100),
    (500_000, 500),
    (float("inf"), 1_000),
)


def tick_size(price: float) -> int:
    """KRX 호가단위(2023 개편 이후)."""
    if price <= 0:
        raise PlanInvalid("가격이 0 이하입니다.")
    for upper, tick in TICK_TABLE:
        if price < upper:
            return tick
    return 1_000


def round_to_tick(price: float, mode: str = "down") -> int:
    if mode not in ("down", "up", "nearest"):
        raise PlanInvalid("반올림 방향은 down/up/nearest 입니다.")
    tick = tick_size(price)
    if mode == "down":
        return int(price // tick) * tick
    if mode == "up":
        return int(-(-price // tick)) * tick
    return int(round(price / tick)) * tick


@dataclass
class Tranche:
    label: str
    weight: float
    limit_price: int
    qty: int
    amount: int
    trigger: str = ""

    def to_dict(self) -> dict:
        return {"label": self.label, "weight": self.weight, "limit_price": self.limit_price,
                "qty": self.qty, "amount": self.amount, "trigger": self.trigger}


@dataclass
class EntryPlan:
    symbol: str
    signal_date: str
    signal_close: float
    kind: str
    tranches: list[Tranche] = field(default_factory=list)
    total_qty: int = 0
    total_amount: int = 0
    avg_price: float = 0.0
    stop_price: int = 0
    stop_pct: float = 0.0
    r_unit: float = 0.0
    take_profit_price: int = 0
    breakeven_price: int = 0
    max_loss_krw: int = 0
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol, "signal_date": self.signal_date,
            "signal_close": self.signal_close, "kind": self.kind,
            "tranches": [t.to_dict() for t in self.tranches],
            "total_qty": self.total_qty, "total_amount": self.total_amount,
            "avg_price": self.avg_price, "stop_price": self.stop_price,
            "stop_pct": self.stop_pct, "r_unit": self.r_unit,
            "take_profit_price": self.take_profit_price,
            "breakeven_price": self.breakeven_price,
            "max_loss_krw": self.max_loss_krw, "notes": self.notes,
        }


def pullback_levels(snap: Snapshot, *, mode: str = "ladder") -> list[tuple[str, float, str]]:
    """눌림 진입 가격대. (라벨, 기준가, 트리거 설명)

    ladder  : 1차는 **얕은** 눌림(MA5·MA20 중 위쪽), 2차는 더 깊은 눌림 — 내려올 때 두 번 받는다.
              (예: 프로티나 MA5>MA20 → 1차 MA5, 2차 MA20 / 큐리옥스는 반대로 1차 MA20, 2차 MA5)
    confirm : 1차는 MA5 부근, 2차는 'MA5 재돌파 확인' 뒤 시가 — 올라갈 때 한 번 더 받는다.
    """
    if mode not in ("ladder", "confirm"):
        raise PlanInvalid("분할 방식은 ladder 또는 confirm 입니다.")
    if mode == "confirm":
        return [
            ("1차 눌림(MA5)", snap.ma5, "종가가 MA5 부근으로 눌린 뒤 회복 신호"),
            ("2차 확인(재돌파)", snap.ma5 * 1.03,
             "MA5 재돌파 확인된 다음 거래일 시초가 ±0.5%에서 2차 (추격 금지)"),
        ]
    candidates = sorted([("MA5", snap.ma5), ("MA20", snap.ma20 * 1.005)],
                        key=lambda item: item[1], reverse=True)
    first_tag, first_price = candidates[0]
    second_tag, second_price = candidates[1]
    return [
        (f"1차 눌림({first_tag})", first_price, "종가가 이동평균 부근으로 눌린 뒤 회복 신호"),
        (f"2차 깊은 눌림({second_tag})", second_price,
         f"{second_tag} 부근까지 깊게 눌릴 때 2차 (종가 ≥ 0.97×MA20 조건 유지)"),
    ]


def build_entry_plan(cfg: Config, snap: Snapshot, *, mode: str = "ladder",
                     available_krw: float | None = None,
                     reference_price: float | None = None,
                     symbol: str = "") -> EntryPlan:
    """분할 매수 계획. 총액은 **종목당 상한**과 **합산 여유**를 넘지 않는다.

    `available_krw` 는 runner 가 계산해 넘긴다(= min(종목당 상한, 합산 상한 − 기존 사용액)).
    """
    budget = cfg.effective_per_symbol_cap
    if available_krw is not None:
        budget = min(budget, float(available_krw))
    if budget <= 0:
        raise PlanInvalid("투입 가능 금액이 0입니다.")

    levels = pullback_levels(snap, mode=mode)
    weights = cfg.orders.tranche_weights[: len(levels)]
    if len(weights) < len(levels):
        raise PlanInvalid("분할 가중치가 단 수보다 적습니다.")
    total_weight = sum(weights)

    tranches: list[Tranche] = []
    spent = 0
    qty_total = 0
    for (label, ref_price, trigger), weight in zip(levels, weights):
        price = round_to_tick(ref_price, "down")
        if price <= 0:
            continue
        share = budget * (weight / total_weight)
        qty = int(share // price)
        # 남은 예산·유동성 가드로 다시 자른다
        qty = min(qty, int((budget - spent) // price))
        liquidity_cap = snap.avg_turnover_20 * cfg.entry.liquidity_order_share
        qty = min(qty, int(liquidity_cap // price))
        if qty <= 0:
            continue
        amount = int(qty * price)
        tranches.append(Tranche(label=label, weight=weight, limit_price=price, qty=qty,
                                amount=amount, trigger=trigger))
        spent += amount
        qty_total += qty

    if qty_total <= 0:
        raise PlanInvalid(f"상한 {budget:,.0f}원으로 1주도 살 수 없습니다(가격 {levels[0][1]:,.0f}원).")

    avg_price = spent / qty_total
    from .risk import initial_stop  # 순환 import 회피(런타임)

    d, stop = initial_stop(avg_price, snap.atr14, cfg)
    plan = EntryPlan(
        symbol=symbol or "", signal_date=snap.date, signal_close=snap.close, kind=mode,
        tranches=tranches, total_qty=qty_total, total_amount=spent,
        avg_price=round(avg_price), stop_price=stop, stop_pct=round(d * 100, 2),
        r_unit=round(avg_price * d),
        take_profit_price=round_to_tick(avg_price * (1 + cfg.risk.take_profit_r * d), "down"),
        breakeven_price=round_to_tick(avg_price * (1 + cfg.risk.breakeven_r * d), "up"),
        max_loss_krw=int(round((avg_price - stop) * qty_total)),
    )
    plan.notes.append(f"예산 {budget:,.0f}원 (종목당 상한 {cfg.effective_per_symbol_cap:,.0f}원 · "
                      f"합산 상한 {cfg.effective_total_cap:,.0f}원)")
    if reference_price:
        gap = (plan.avg_price / reference_price - 1) * 100
        plan.notes.append(f"기준가 {reference_price:,.0f}원 대비 평균단가 {gap:+.1f}%")
    plan.notes.append(f"초기 손절 {plan.stop_pct:.1f}% ({stop:,}원) — 2.0×ATR14 클램프 8~22%")
    plan.notes.append(f"계획 최대 손실 {plan.max_loss_krw:,}원 = 투입액의 {plan.stop_pct:.1f}% "
                      "(손절가까지 그대로 맞았을 때) — 비중은 이 값을 보고 정한다")
    return plan


@dataclass
class ExitPlan:
    symbol: str
    qty: int
    limit_price: int
    reason: str

    def to_dict(self) -> dict:
        return {"symbol": self.symbol, "qty": self.qty,
                "limit_price": self.limit_price, "reason": self.reason}


def build_exit_plan(cfg: Config, qty: int, reference_price: float, reason: str,
                    *, symbol: str = "") -> ExitPlan:
    """청산 지정가. 매도는 호가단위 **올림** — 내림하면 1틱 손해를 반복한다."""
    if qty <= 0:
        raise PlanInvalid("청산 수량이 0입니다.")
    price = round_to_tick(reference_price, "up")
    return ExitPlan(symbol=symbol, qty=int(qty), limit_price=price, reason=reason)


def would_fill_buy(limit_price: float, bar: Bar) -> bool:
    """지정가 매수 체결 근사 — 그날 저가가 지정가 이하로 내려오면 체결로 본다."""
    return bar.low <= limit_price


def would_fill_sell(limit_price: float, bar: Bar) -> bool:
    return bar.high >= limit_price


def simulate_fills(plan: EntryPlan, bars: Sequence[Bar]) -> list[dict]:
    """신호 다음 날부터 계획을 순서대로 채워 본다(드라이런 시뮬레이션)."""
    fills = []
    pending = list(plan.tranches)
    for bar in bars:
        if not pending:
            break
        tranche = pending[0]
        if would_fill_buy(tranche.limit_price, bar):
            fills.append({"date": bar.date, "label": tranche.label, "qty": tranche.qty,
                          "price": tranche.limit_price})
            pending.pop(0)
    if pending:
        fills.append({"date": bars[-1].date if bars else "", "label": "미체결",
                      "qty": sum(t.qty for t in pending),
                      "price": None})
    return fills
