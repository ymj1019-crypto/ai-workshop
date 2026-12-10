"""거래비용 모형 — 한투 표준 온라인 요율(우대 미적용) 기준.

설계 문서 `data/reports/mugeuk-us-active-strategy-design-20261210.md` §1.1과
조이 반증 기준 `data/reports/joy-us-active-redteam-criteria-20261210.md` §1.1의
상수를 그대로 옮겼다.

    위탁 수수료        편도 0.25%      (매수·매도 각각)
    SEC Section 31     매도 0.00206%
    TAF                매도 주당 $0.000195 → 2026-10-01~12-31 한시 0
    슬리피지           편도 0.05%      (시가 체결 마찰)
    ─────────────────────────────────────────────
    수수료 왕복        ≈ 0.503%
    총 왕복            ≈ 0.602%
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CostModel:
    """한 방향·왕복 비용을 계산하는 순수 값 객체.

    ``commission``과 ``slippage``는 **편도** 기준이다.
    """

    name: str = "base"
    commission: float = 0.0025          # 편도 위탁 수수료
    sec_fee_sell: float = 0.0000206     # 매도 대금에만
    taf_per_share_sell: float = 0.0     # 주당(매도). 2027-01-01 재개 예정
    slippage: float = 0.0005            # 편도 체결 마찰

    # ── 왕복 비율 ────────────────────────────────────────────────
    @property
    def commission_roundtrip(self) -> float:
        """수수료만 왕복(비율). 기본 0.00503."""
        return self.commission * 2.0 + self.sec_fee_sell

    @property
    def roundtrip(self) -> float:
        """슬리피지 포함 왕복 비율. 기본 0.00603 (0.602%)."""
        return self.commission_roundtrip + self.slippage * 2.0

    # ── 체결가·수수료 ────────────────────────────────────────────
    def buy_fill_price(self, open_price: float) -> float:
        return open_price * (1.0 + self.slippage)

    def sell_fill_price(self, open_price: float) -> float:
        return open_price * (1.0 - self.slippage)

    def buy(self, open_price: float, qty: float) -> tuple[float, float]:
        """(체결가, 수수료) — 매수."""
        px = self.buy_fill_price(open_price)
        fee = px * qty * self.commission
        return px, fee

    def sell(self, open_price: float, qty: float) -> tuple[float, float]:
        """(체결가, 수수료) — 매도. SEC Fee·TAF 포함."""
        px = self.sell_fill_price(open_price)
        notional = px * qty
        fee = notional * (self.commission + self.sec_fee_sell) + qty * self.taf_per_share_sell
        return px, fee

    def shares_for(self, budget: float, open_price: float, fractional: bool = False) -> float:
        """예산으로 살 수 있는 수량.

        정수주: ``floor(예산 ÷ (시가 × (1+슬리피지) × (1+수수료)))``.
        `usdm/plan.py`의 ``floor(목표금액 ÷ (지정가 × (1+0.25%)))``와 같은 형태다.
        """
        px = self.buy_fill_price(open_price)
        if px <= 0:
            return 0.0
        raw = budget / (px * (1.0 + self.commission))
        if fractional:
            return raw
        import math

        return float(math.floor(raw)) if raw >= 0 else 0.0

    # ── 사전 정의 모형 ───────────────────────────────────────────
    def doubled(self) -> "CostModel":
        """조이 R-1의 '비용 2배' — 수수료·슬리피지·SEC 모두 2배(왕복 1.206%)."""
        return CostModel(
            name=f"{self.name}-2x",
            commission=self.commission * 2.0,
            sec_fee_sell=self.sec_fee_sell * 2.0,
            taf_per_share_sell=self.taf_per_share_sell * 2.0,
            slippage=self.slippage * 2.0,
        )

    def stress(self) -> "CostModel":
        """설계 §1.1 스트레스 — 수수료 편도 0.375%, 슬리피지 편도 0.15%."""
        return CostModel(
            name="stress",
            commission=0.00375,
            sec_fee_sell=self.sec_fee_sell,
            taf_per_share_sell=self.taf_per_share_sell,
            slippage=0.0015,
        )


BASE = CostModel()


def breakeven_win_rate(win_pct: float, loss_pct: float, cost: float) -> float:
    """손익분기 승률 ``p* = (L + c) / (W + L)`` (조이 §2.1(c))."""
    if win_pct + loss_pct <= 0:
        raise ValueError("W + L 은 양수여야 한다")
    return (loss_pct + cost) / (win_pct + loss_pct)


def effective_ratio(win_pct: float, loss_pct: float, buffer: float = 0.005) -> float:
    """지정가 버퍼를 반영한 실효 손익비 (조이 §2.1(d))."""
    eff_win = (1.0 + win_pct) / (1.0 + buffer) - 1.0
    eff_loss = 1.0 - (1.0 - loss_pct) / (1.0 + buffer)
    return eff_win / eff_loss if eff_loss else float("inf")
