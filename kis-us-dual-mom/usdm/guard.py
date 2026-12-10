"""실전 주문 원화 상한 가드 — 계획 단위와 주문 단위, 두 곳에서 같은 상한을 본다.

KIS_ENV=live 로 실제 주문이 나가는 경로에서만 쓰인다. 네트워크를 쓰지 않는다.

왜 두 번 보나
  - runner 는 주문을 보내기 **전에 계획 전체**를 본다(매수 소요 합계 × 환율 ≤ 상한).
    이 검사에서 걸리면 매도까지 포함해 주문을 한 건도 보내지 않는다.
  - KISClient 는 주문 **1건**을 보내기 직전에 같은 상한을 한 번 더 본다. runner 를 거치지
    않고 클라이언트를 직접 쓰는 호출부가 생겨도 상한을 우회하지 못하게 하는 두 번째 잠금이다.

상한의 성격
  - 상한은 원화(KRW)다. 달러 계좌에서 나가는 주문을 환율로 환산해 비교한다.
  - KRW_HARD_CAP(1,000,000원)은 코드에 박은 절대 상한이다. 설정으로 올릴 수 없고 낮출 수만 있다.
  - 환율을 작게 잡으면 같은 달러가 적은 원화로 계산되어 상한이 느슨해진다. 그래서 없거나
    이상한 환율은 보수적 기본값(1,450원/달러)으로 되돌린다(usdm/config.py).
  - 매수 소요에는 매수 수수료를 포함하고, 매도 대금으로 상계하지 않는다(보수적).
  - 매도 대금에도 상한이 있다(원화 상한×2 또는 NAV×1.2 중 큰 쪽). 매도는 현금을 쓰지
    않지만, 계획의 분모(--nav)와 계좌가 어긋나면 매도가 계좌 규모를 넘어설 수 있다.
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping

KRW_HARD_CAP = 1_000_000          # 절대 상한(원). 설정으로 올릴 수 없다.
DEFAULT_USD_KRW = 1450.0          # 보수적 기본 환율(원/달러)
RATE_SANE_RANGE = (500.0, 5000.0)
_EPS = 1e-6                       # 경계값(정확히 상한)은 통과시킨다

# F-02. --nav 와 계좌 실제 보유의 불일치 판정 — 보유 평가액이 NAV 의 105% 를 넘으면 불일치.
NAV_TOLERANCE = 0.05
# F-02. 실전 매도 대금 상한 — 원화 상한의 2배 또는 NAV 의 120% 중 큰 쪽.
LIVE_SELL_CAP_KRW_MULT = 2.0
LIVE_SELL_CAP_NAV_MULT = 1.2


class LiveOrderLimitExceeded(RuntimeError):
    """실전 주문 금액이 원화 상한을 넘었다 — 전송 전에 멈춘다.

    KISError 를 상속하지 않는다. send_orders/_order_call 이 KISError 를 '주문 거부'로
    바꿔 기록하는데, 상한 초과는 거부가 아니라 **보내면 안 되는 계획**이라 그 경로로
    흘러가면 안 된다(조용히 '거부 1건'으로 남고 다음 주문이 계속 나간다).
    """

    def __init__(self, message: str, *, limit_krw: float, total_krw: float,
                 usd: float, rate: float):
        super().__init__(message)
        self.limit_krw = limit_krw
        self.total_krw = total_krw
        self.usd = usd
        self.rate = rate


class LiveSellLimitExceeded(LiveOrderLimitExceeded):
    """실전 **매도** 대금이 매도 상한을 넘었다 — 전송 전에 멈춘다.

    LiveOrderLimitExceeded 를 상속해 상한 초과(종료코드 10) 경로를 그대로 쓴다. 매도는
    현금을 쓰지 않지만, --nav 와 계좌가 어긋난 계획에서 매도가 계좌 규모를 넘어설 수 있어
    '이번 실행이 계좌에 가하는 최대 변화'를 상한으로 둔다.
    """

    def __init__(self, message: str, *, cap_usd: float, total_usd: float, nav_usd: float):
        super().__init__(message, limit_krw=cap_usd, total_krw=total_usd, usd=total_usd,
                         rate=0.0)
        self.cap_usd = cap_usd
        self.nav_usd = nav_usd


def _field(order: Any, name: str, default: float = 0.0) -> float:
    """Order 객체와 dict(로그 레코드)를 같이 받기 위한 접근자."""
    value = order.get(name) if isinstance(order, dict) else getattr(order, name, None)
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def side_of(order: Any) -> str:
    value = order.get("side") if isinstance(order, dict) else getattr(order, "side", "")
    return str(value or "")


def buy_requirement_usd(orders: Iterable[Any]) -> float:
    """계획의 총 매수 소요 USD = 매수 주문대금 합 + 매수 수수료 합.

    매도 주문은 넣지 않는다(매도 대금으로 매수 한도를 늘리지 않는다).
    """
    total = 0.0
    for o in orders:
        if side_of(o) == "buy":
            total += _field(o, "est_amount") + _field(o, "est_fee")
    return total


def krw_of_usd(usd: float, rate: float) -> float:
    return float(usd) * float(rate)


def limit_krw_of(cfg: Any) -> float:
    """적용 상한(원). 설정값이 코드 상한을 넘으면 코드 상한으로 자른다."""
    try:
        configured = float(cfg.max_live_order_krw)
    except (AttributeError, TypeError, ValueError):
        configured = KRW_HARD_CAP
    return min(configured, KRW_HARD_CAP)


def rate_of(cfg: Any) -> float:
    try:
        return float(cfg.usd_krw_rate)
    except (AttributeError, TypeError, ValueError):
        return DEFAULT_USD_KRW


def check_live_buy_cap(cfg: Any, orders: Iterable[Any]) -> dict:
    """계획 전체의 매수 소요가 원화 상한 이내인지 확인한다. 넘으면 LiveOrderLimitExceeded."""
    order_list = list(orders)
    usd = buy_requirement_usd(order_list)
    rate = rate_of(cfg)
    limit = limit_krw_of(cfg)
    total_krw = krw_of_usd(usd, rate)
    info = {
        "usd": round(usd, 4),
        "rate": rate,
        "krw": round(total_krw, 2),
        "limit_krw": limit,
        "buy_orders": sum(1 for o in order_list if side_of(o) == "buy"),
        "orders": len(order_list),
    }
    if total_krw > limit + _EPS:
        raise LiveOrderLimitExceeded(
            f"실전 매수 소요 ${usd:,.2f} × {rate:,.2f}원/달러 = {total_krw:,.0f}원 > "
            f"상한 {limit:,.0f}원. 주문을 한 건도 보내지 않았습니다(매도 포함).",
            limit_krw=limit, total_krw=total_krw, usd=usd, rate=rate,
        )
    return info


def sell_proceeds_usd(orders: Iterable[Any]) -> float:
    """계획의 총 매도 대금 USD = 매도 주문대금 합 + 매도 수수료 합."""
    total = 0.0
    for o in orders:
        if side_of(o) == "sell":
            total += _field(o, "est_amount") + _field(o, "est_fee")
    return total


def nav_holdings_mismatch(holdings: Mapping[str, int] | None, prices: Mapping[str, float],
                          nav: float, strategy_tickers: Iterable[str], *,
                          tolerance: float = NAV_TOLERANCE) -> dict | None:
    """계좌 실제 보유가 계획의 분모(--nav)와 맞는지 본다. 맞으면 None.

    계획의 분모는 --nav(테스트 자본)이고 분자는 **계좌의 실제 평가액**이다. 둘이 어긋나면
    '목표 − 현재' 음수가 커지고 그 음수가 그대로 매도 주문이 된다(F-02: 상한 밖 매도).
    그래서 전략 종목 밖 보유(stray)가 있거나 보유 평가액이 NAV×1.05 를 넘으면 불일치로 본다.
    보유가 비어 있으면(신규 계좌·--holdings 미지정) 판단할 것이 없으므로 통과시킨다.
    """
    held = {tk: int(q) for tk, q in (holdings or {}).items() if int(q) > 0}
    if not held:
        return None
    wanted = {str(tk) for tk in strategy_tickers}
    stray = {tk: q for tk, q in held.items() if tk not in wanted}
    held_usd = sum(q * float(prices.get(tk, 0.0) or 0.0) for tk, q in held.items())
    ratio = (held_usd / nav) if nav else 0.0
    if not stray and held_usd <= float(nav) * (1.0 + float(tolerance)) + _EPS:
        return None
    return {
        "held_usd": round(held_usd, 2),
        "nav_usd": round(float(nav), 2),
        "ratio": round(ratio, 4),
        "tolerance": float(tolerance),
        "stray": stray,
        "holdings": held,
    }


def live_sell_cap_usd(cfg: Any, nav_usd: float) -> dict:
    """실전 매도 대금 상한(USD) = max(원화 상한×2 ÷ 환율, NAV×1.2)."""
    rate = rate_of(cfg)
    limit = limit_krw_of(cfg)
    by_krw = (limit * LIVE_SELL_CAP_KRW_MULT) / rate
    by_nav = float(nav_usd) * LIVE_SELL_CAP_NAV_MULT
    return {
        "cap_usd": round(max(by_krw, by_nav), 2),
        "by_krw_usd": round(by_krw, 2),
        "by_nav_usd": round(by_nav, 2),
        "rate": rate,
        "limit_krw": limit,
    }


def check_live_sell_cap(cfg: Any, orders: Iterable[Any], *, nav_usd: float) -> dict:
    """계획 전체의 매도 대금이 매도 상한 이내인지 확인한다. 넘으면 LiveSellLimitExceeded."""
    order_list = list(orders)
    total = sell_proceeds_usd(order_list)
    info = live_sell_cap_usd(cfg, nav_usd)
    info.update({
        "usd": round(total, 2),
        "sell_orders": sum(1 for o in order_list if side_of(o) == "sell"),
        "orders": len(order_list),
    })
    if total > info["cap_usd"] + _EPS:
        raise LiveSellLimitExceeded(
            f"실전 매도 대금 ${total:,.2f} 가 매도 상한 ${info['cap_usd']:,.2f}"
            f"(원화 상한×2 ${info['by_krw_usd']:,.2f} / NAV×1.2 ${info['by_nav_usd']:,.2f})를"
            f" 넘습니다. 주문을 한 건도 보내지 않았습니다(매수 포함).",
            cap_usd=info["cap_usd"], total_usd=total, nav_usd=float(nav_usd),
        )
    return info


def check_single_live_order(cfg: Any, side: str, ticker: str, qty: int, price: float,
                            commission: float = 0.0, *, rate: float | None = None) -> float:
    """주문 1건의 금액(수수료 포함)을 원화로 환산해 상한과 비교한다.

    매도는 현금을 쓰지 않으므로 건별 상한을 적용하지 않는다(0.0 반환).
    계획 단위 검사는 매도까지 포함해 계획 전체를 멈추는 쪽으로 동작한다.
    """
    if side != "buy":
        return 0.0
    r = rate_of(cfg) if rate is None else float(rate)
    gross_usd = float(qty) * float(price) * (1.0 + float(commission))
    krw = krw_of_usd(gross_usd, r)
    limit = limit_krw_of(cfg)
    if krw > limit + _EPS:
        raise LiveOrderLimitExceeded(
            f"실전 주문 1건이 상한을 넘습니다: {side} {ticker} {qty}주 @ ${price:,.2f}"
            f" = ${gross_usd:,.2f} × {r:,.2f}원/달러 = {krw:,.0f}원 > 상한 {limit:,.0f}원.",
            limit_krw=limit, total_krw=krw, usd=gross_usd, rate=r,
        )
    return krw
