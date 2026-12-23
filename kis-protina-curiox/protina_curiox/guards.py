"""가드 — 실주문 경로로 들어가기 전에 통과해야 하는 검사들.

여기 있는 함수는 **네트워크를 쓰지 않는다**. 그래서 단위테스트에서 전부 검증할 수 있고,
"가드를 통과했다"는 사실과 "주문이 나갔다"는 사실을 코드에서 분리할 수 있다.

두 겹으로 본다
  1) 계획 단위(plan 전체) — runner 가 주문을 만들기 전에.
  2) 주문 1건 단위(kis.KisClient.place_order) — runner 를 거치지 않는 호출부도 막기 위해.

종료코드는 README §종료코드 표와 같다.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from .config import (
    HARD_CAP_PER_SYMBOL_KRW,
    HARD_CAP_TOTAL_KRW,
    SYMBOLS,
    Config,
    symbol_name,
)

# ---------------------------------------------------------------- 종료코드
EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_DRY_RUN_REQUIRED = 3
EXIT_SYMBOL_GUARD = 4
EXIT_MARKET_FILTER = 5
EXIT_DAILY_COUNT = 6
EXIT_LIVE_BLOCKED = 9
EXIT_CAP_EXCEEDED = 10
EXIT_DUPLICATE = 12
EXIT_PLAN_INVALID = 13
EXIT_QUOTE_FAILED = 14
EXIT_TRANSPORT_UNKNOWN = 16
EXIT_OUTSIDE_SESSION = 17      # 평일 09:05~15:20(KST) 밖 실주문 send 거부

_EPS = 1e-6  # 경계값(정확히 상한)은 통과시킨다


class GuardBlocked(RuntimeError):
    """가드가 막았다 — 주문은 한 건도 나가지 않는다."""

    code = EXIT_CONFIG

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class LiveBlocked(GuardBlocked):
    """2중 잠금 미충족 — KIS_ENV=live + DRY_RUN=false + ALLOW_LIVE=true 가 아니다."""

    code = EXIT_LIVE_BLOCKED


class SymbolGuardBlocked(GuardBlocked):
    """이 프로그램의 화이트리스트(코스닥 5종목) 밖 종목이다."""

    code = EXIT_SYMBOL_GUARD


class MarketFilterBlocked(GuardBlocked):
    """코스닥 지수가 60일선 아래 — 신규 롱 진입 금지(B안)."""

    code = EXIT_MARKET_FILTER


class CapExceeded(GuardBlocked):
    """종목당 40만 원·합산 80만 원 하드캡 또는 일일 주문금액 상한 초과."""

    code = EXIT_CAP_EXCEEDED


class DailyCountExceeded(GuardBlocked):
    """당일 주문 건수 상한 초과."""

    code = EXIT_DAILY_COUNT


class DuplicateBlocked(GuardBlocked):
    """당일 중복 주문(락/장부에 이미 있음)."""

    code = EXIT_DUPLICATE


class PlanInvalid(GuardBlocked):
    code = EXIT_PLAN_INVALID


class DryRunRequired(GuardBlocked):
    """DRY_RUN 이 켜져 있다 — --send 는 DRY_RUN=false 에서만."""

    code = EXIT_DRY_RUN_REQUIRED


class QuoteFailed(GuardBlocked):
    code = EXIT_QUOTE_FAILED


# ---------------------------------------------------------------- 2중 잠금
@dataclass(frozen=True)
class LiveGate:
    live_env: bool
    dry_run_off: bool
    allow_live: bool

    @property
    def open(self) -> bool:
        return self.live_env and self.dry_run_off and self.allow_live

    def reason(self) -> str:
        if self.open:
            return "통과"
        missing = []
        if not self.live_env:
            missing.append("KIS_ENV=live")
        if not self.dry_run_off:
            missing.append("DRY_RUN=false")
        if not self.allow_live:
            missing.append("ALLOW_LIVE=true(환경변수)")
        return "미충족: " + " · ".join(missing)


def live_gate(cfg: Config) -> LiveGate:
    return LiveGate(live_env=cfg.env == "live", dry_run_off=cfg.dry_run is False,
                    allow_live=cfg.allow_live is True)


def require_live(cfg: Config) -> None:
    """실주문 경로 진입 조건을 강제한다. 하나라도 빠지면 LiveBlocked."""
    gate = live_gate(cfg)
    if not gate.open:
        raise LiveBlocked(
            f"실주문 차단 — 2중 잠금 {gate.reason()}. 기본값(DRY_RUN=true, ALLOW_LIVE 미설정)에서는 "
            "주문이 나가지 않습니다."
        )


def require_dry_run_off(cfg: Config) -> None:
    if cfg.dry_run is not False:
        raise DryRunRequired(
            "DRY_RUN 이 켜져 있습니다 — 주문 전송에는 DRY_RUN=false 가 필요합니다(종료코드 3)."
        )


# ---------------------------------------------------------------- 종목·금액
def require_symbol(cfg: Config, symbol: str) -> None:
    """화이트리스트 5종목 고정 — 목록에 없으면 조회도 주문도 하지 않는다."""
    if str(symbol) not in SYMBOLS:
        raise SymbolGuardBlocked(
            f"종목 가드 — 이 프로그램은 {', '.join(f'{c}({n})' for c, n in SYMBOLS.items())} "
            f"{len(SYMBOLS)}종목 전용입니다. 요청: {symbol}"
        )


def symbol_label(symbol: str) -> str:
    return f"{symbol_name(symbol)}({symbol})"


def check_cap(amount_krw: float, *, cap_krw: float, what: str, hard_cap: float) -> None:
    """한 건(또는 계획 전체)이 상한을 넘으면 막는다. 상한 자체도 하드캡으로 다시 자른다."""
    limit = min(float(cap_krw), float(hard_cap))
    if float(amount_krw) > limit + _EPS:
        raise CapExceeded(
            f"{what} {float(amount_krw):,.0f}원 > 상한 {limit:,.0f}원 "
            f"(하드캡 {hard_cap:,.0f}원) — 주문하지 않습니다."
        )


def check_per_symbol_cap(cfg: Config, amount_krw: float, *, what: str = "계획 총 매수대금") -> None:
    check_cap(amount_krw, cap_krw=cfg.effective_per_symbol_cap, what=what,
              hard_cap=HARD_CAP_PER_SYMBOL_KRW)


def check_total_cap(cfg: Config, amount_krw: float, *, what: str = "5종목 합산 매수대금") -> None:
    """합산 상한. 한 종목 계획이라도 **기존 보유 + 이번 계획**으로 본다."""
    check_cap(amount_krw, cap_krw=cfg.effective_total_cap, what=what,
              hard_cap=HARD_CAP_TOTAL_KRW)


def remaining_total_budget(cfg: Config, used_total_krw: float) -> float:
    """합산 상한에서 이미 쓴 금액을 뺀 여유. 음수면 0."""
    return max(0.0, cfg.effective_total_cap - max(0.0, float(used_total_krw)))


def require_caps(cfg: Config, *, symbol: str, plan_amount_krw: float,
                 used_total_krw: float = 0.0) -> None:
    """한 종목 계획을 **종목당 상한**과 **합산 상한**에 동시에 대조한다.

    예) per=400,000 · total=400,000 에서 A종목 300,000 보유 → B종목 여유는 100,000.
        per=400,000 · total=800,000 이면 B종목도 400,000까지 가능.
    """
    require_symbol(cfg, symbol)
    check_per_symbol_cap(cfg, plan_amount_krw, what=f"{symbol_label(symbol)} 계획")
    check_total_cap(cfg, used_total_krw + plan_amount_krw, what="합산(보유+계획)")


def check_daily_count(cfg: Config, *, today_count: int, adding: int = 1) -> None:
    if today_count + adding > cfg.orders.max_daily_orders:
        raise DailyCountExceeded(
            f"당일 주문 건수 {today_count + adding}건 > 상한 {cfg.orders.max_daily_orders}건 — "
            "오늘은 더 보내지 않습니다(종료코드 6)."
        )


def check_liquidity_order(amount_krw: float, *, avg_turnover_krw: float,
                          share: float) -> None:
    """1회 주문이 20일 평균 거래대금의 0.5%를 넘으면 체결 슬리피지가 커진다."""
    if avg_turnover_krw <= 0:
        raise QuoteFailed("20일 평균 거래대금이 0입니다 — 유동성 확인 불가(종료코드 14).")
    limit = avg_turnover_krw * share
    if amount_krw > limit + _EPS:
        raise CapExceeded(
            f"1회 주문 {amount_krw:,.0f}원 > 일평균 거래대금의 {share:.2%}({limit:,.0f}원) — "
            "수량을 줄이세요(유동성 가드)."
        )


def check_gap(signal_close: float, fill_open: float, *, up_pct: float, down_pct: float) -> None:
    """신호 종가 대비 체결 시가 갭이 범위를 벗어나면 그날 진입을 취소한다."""
    if signal_close <= 0:
        raise PlanInvalid("신호 종가가 0 이하입니다.")
    change = (fill_open / signal_close - 1.0) * 100.0
    if change > up_pct + _EPS:
        raise PlanInvalid(f"갭 상승 {change:+.2f}% > +{up_pct}% — 추격하지 않고 오늘 진입을 취소합니다.")
    if change < -down_pct - _EPS:
        raise PlanInvalid(f"갭 하락 {change:+.2f}% < -{down_pct}% — 악재성 갭으로 보고 진입을 취소합니다.")


def check_slippage(expected_price: float, limit_price: float, *, max_pct: float) -> None:
    """지정가가 기준가 대비 너무 비싸면 주문하지 않는다(지정가 미체결로 끝나도 추격 금지)."""
    if expected_price <= 0:
        raise PlanInvalid("기준가가 0 이하입니다.")
    slip = limit_price / expected_price - 1.0
    if slip > max_pct + _EPS:
        raise PlanInvalid(
            f"지정가 {limit_price:,.0f}원이 기준가 {expected_price:,.0f}원 대비 {slip:+.2%} — "
            f"슬리피지 상한 {max_pct:.2%} 초과로 주문하지 않습니다."
        )
