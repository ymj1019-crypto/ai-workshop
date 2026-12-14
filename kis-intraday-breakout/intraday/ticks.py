"""KRX 호가단위 — 스윙 트랙(`kis-protina-curiox/protina_curiox/plan.py`)과 **같은 표**를 쓴다.

같은 표를 복사해 두는 이유: 이 트랙이 저 패키지를 import 하면 두 트랙이 한 모듈에 묶여
한쪽 수정이 다른 쪽을 흔든다. 대신 `tests/test_compat.py` 가 두 구현이 같은 값을 내는지
검사한다(값이 갈라지면 테스트가 먼저 깨진다).
"""
from __future__ import annotations

from .errors import PlanInvalid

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
    """호가단위 반올림 — 매수는 내림, 매도는 올림이 기본이다."""
    if mode not in ("down", "up", "nearest"):
        raise PlanInvalid("반올림 방향은 down/up/nearest 입니다.")
    tick = tick_size(price)
    if mode == "down":
        return int(price // tick) * tick
    if mode == "up":
        return int(-(-price // tick)) * tick
    return int(round(price / tick)) * tick


def ticks_between(ask: float, bid: float, price: float) -> int:
    """호가 스프레드를 틱 수로 센다(0 이하는 0)."""
    if ask <= 0 or bid <= 0:
        return 999  # 호가 공백은 '아주 넓다'로 본다(F7).
    tick = tick_size(price)
    diff = max(0.0, float(ask) - float(bid))
    return int(round(diff / tick))
