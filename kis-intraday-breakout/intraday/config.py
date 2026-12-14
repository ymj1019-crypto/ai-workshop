"""설정 로딩과 하드캡 — 장중 트랙은 스윙 트랙(`kis-protina-curiox/`)과 **같은 한도를 공유**한다.

안전선의 정의를 이 파일 하나에 모은다.

* `HARD_CAP_PER_SYMBOL_KRW` = 400,000 — 종목당 절대 상한(올릴 수 없다).
* `HARD_CAP_TOTAL_KRW` = 800,000 — 2종목 합산 절대 상한(올릴 수 없다).
  두 트랙이 이 한도를 **합산으로** 나눠 쓴다(설계 §3.3 A안).
* 잠금 3조건(`KIS_ENV`·`DRY_RUN`·`ALLOW_LIVE`)은 **환경변수에서만** 읽는다.
  파일의 `dry_run=false` 는 잠금을 열지 못하고 설정 오류(2)로 멈춘다.
  환경변수 `DRY_RUN=false` 는 설정으로는 읽히지만 실행 단계에서 v0 가 막는다(종료코드 9) —
  v0 에는 실주문 경로가 없으므로 "열렸는데 안 보낸다"가 아니라 "아예 시작하지 않는다".
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Mapping

from .gates import (DEFAULT_PREV_CLOSE_TOLERANCE_PCT, MARKET_FILTER_WINDOW, BlackoutWindow,
                    as_date)

# ---------------------------------------------------------------- 상수
HARD_CAP_PER_SYMBOL_KRW = 400_000        # 종목당 절대 상한. 올릴 수 없다.
HARD_CAP_TOTAL_KRW = 800_000             # 2종목 합산 절대 상한. 올릴 수 없다.
DEFAULT_MAX_PER_SYMBOL_KRW = 400_000
DEFAULT_MAX_TOTAL_KRW = 800_000
SYMBOLS: dict[str, str] = {
    "468530": "프로티나",
    "445680": "큐리옥스바이오시스템즈",
}
MARKET_INDEX_SYMBOL = "^KQ11"            # 코스닥(업종 1001)
SESSIONS_PER_DAY = 390                   # 09:00~15:30 = 390분. RVOL 시간가중 분모.
TRUTHY = {"1", "true", "yes", "y", "on"}
FALSY = {"0", "false", "no", "n", "off"}
_MIN_CAP_KRW = 100_000

# 이벤트 블랙아웃 기본 달력 — 레드팀 §5 C1(학회·임상·데이터 발표 D−5~D+2 신규 금지).
#   프로티나 AET 2026: 학회 2026-12-13~16 → 금지 2026-12-07~2026-12-18.
#   이 창은 **진입을 막지 않는다**(설계 §2.5 에 없는 규칙이므로). 사건에 `blackout` 태그로 남겨
#   그 기간 표본을 성과 집계에서 분리한다. 실제로 막을지는 실전 승격 때 사람이 정한다.
DEFAULT_BLACKOUTS: tuple[BlackoutWindow, ...] = (
    BlackoutWindow(name="AET 2026 (프로티나 학회 12/13~16)", start="2026-12-07", end="2026-12-18",
                   note="계약 공시가 아닌 BD 활동 — D−5~D+2 신규 금지 권고(레드팀 §5 C1)"),
)


class ConfigError(ValueError):
    """설정이 안전선을 넘었거나 형식이 틀렸다 — 실행하지 않는다(종료코드 2)."""


def symbol_name(code: str) -> str:
    return SYMBOLS.get(str(code), str(code))


def require_symbol(symbol: str) -> str:
    """화이트리스트(468530·445680) 밖 종목은 조회·계획 모두 거부한다."""
    code = str(symbol).strip()
    if code not in SYMBOLS:
        raise ConfigError(f"화이트리스트 밖 종목입니다: {code!r} — {', '.join(SYMBOLS)} 만 허용합니다.")
    return code


def _as_bool(value: Any, *, name: str, default: bool) -> bool:
    """참/거짓 해석 — **빈 값은 거짓이 아니라 설정 오류**로 거부한다.

    `DRY_RUN=`(빈 값)을 거짓(=실전)으로 읽으면 잠금이 뜻하지 않게 열린다. 모호한 값은
    어느 쪽으로도 해석하지 않고 실행을 멈춘다.
    """
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if not text:
        raise ConfigError(
            f"{name} 이 빈 값입니다 — 참/거짓을 명시하세요(1/0, true/false). "
            "빈 값을 거짓으로 해석하면 DRY_RUN= 이 실전으로 열립니다."
        )
    if text in TRUTHY:
        return True
    if text in FALSY:
        return False
    raise ConfigError(f"{name} 값이 참/거짓이 아닙니다: {value!r}")


def _as_float(value: Any, *, name: str, default: float) -> float:
    if value is None:
        return float(default)
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name} 값이 숫자가 아닙니다: {value!r}") from exc
    if number != number or number in (float("inf"), float("-inf")):
        raise ConfigError(f"{name} 값이 유한수가 아닙니다: {value!r}")
    return number


def _as_int(value: Any, *, name: str, default: int) -> int:
    if value is None:
        return int(default)
    try:
        number = int(float(value))
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name} 값이 정수가 아닙니다: {value!r}") from exc
    return number


def _as_krw(value: Any, *, name: str, default: float, hard_cap: float) -> float:
    amount = _as_float(value, name=name, default=default)
    if amount > hard_cap:
        raise ConfigError(
            f"{name} = {amount:,.0f}원 — 하드캡 {hard_cap:,.0f}원을 넘을 수 없습니다. "
            "이 트랙은 스윙 트랙과 같은 40만/80만 한도를 공유하며, 상한을 올리는 대신 "
            "다른 트랙을 따로 만드세요."
        )
    if amount < _MIN_CAP_KRW:
        raise ConfigError(f"{name} = {amount:,.0f}원 — 최소 {_MIN_CAP_KRW:,.0f}원 이상이어야 합니다.")
    return float(amount)


def _as_hhmm(value: Any, *, name: str, default: str) -> str:
    """'09:05' 또는 '0905' → 'HH:MM'. 장 시간(08:00~20:00) 밖 값은 거부한다."""
    text = str(value if value is not None else default).strip().replace(":", "")
    if len(text) != 4 or not text.isdigit():
        raise ConfigError(f"{name} 은 'HH:MM' 형식이어야 합니다: {value!r}")
    hour, minute = int(text[:2]), int(text[2:])
    if not (0 <= minute < 60) or not (8 <= hour <= 20):
        raise ConfigError(f"{name} 이 장 시간 범위를 벗어났습니다: {value!r}")
    return f"{hour:02d}:{minute:02d}"


# ---------------------------------------------------------------- 설정 묶음
@dataclass
class EntryConfig:
    """진입 C1~C9 (설계 §2.4). 퍼센트는 '0.8 = 0.8%' 로 적는다."""

    rvol_min: float = 3.0                 # C1 (09:30 이후)
    rvol_min_open: float = 5.0            # C1 (09:30 이전)
    open_rvol_until: str = "09:30"        # C1 경계 시각
    turnover_window_min: int = 3          # C2 창
    turnover_ratio_min: float = 3.0       # C2 배수
    breakout_buffer_pct: float = 0.3      # C4-A (시가 × 1.003)
    pullback_min_pct: float = 0.8         # C5/F3 눌림 깊이
    pullback_lookback_min: int = 20       # C5 탐색 구간
    max_change_pct: float = 10.0          # C6 상한
    require_above_ma5: bool = True        # C7
    max_spread_ticks: int = 3             # C8
    session_start: str = "09:05"          # C9 시작
    last_entry: str = "14:30"             # C9 마지막 신호
    buy_buffer_pct: float = 0.3           # 매수 지정가 = min(ask1, 1분종가 × 1.003)


@dataclass
class ChaseConfig:
    """추격 방지 F1~F7 (설계 §2.5)."""

    max_change_pct: float = 10.0          # F1 당일 등락 상한(초과 시 그날 영구 금지)
    high_band_pct: float = 0.1            # F2 P ≥ H × (1 − 0.1%)
    up_streak_min: int = 3                # F2 직전 3분 연속 상승
    pullback_min_pct: float = 0.8         # F3 고점 근처 금지
    open_guard_start: str = "09:00"       # F4
    open_guard_end: str = "09:05"         # F4
    vi_cooldown_min: int = 30             # F5
    vi_max_per_day: int = 2               # F5
    halt_empty_bars: int = 3              # F6 (1분봉 3개 연속 무체결)
    ask_qty_multiple: float = 3.0         # F7 매도1호가 잔량 ≥ 주문수량×3


@dataclass
class ExitConfig:
    """청산 E1~E7 (설계 §3.1). 위에서 먼저 닿는 것이 이긴다."""

    stop_pct: float = 1.2                 # E1
    ref_break_pct: float = 0.3            # E2 (돌파 기준선 × 0.997)
    vwap_break_bars: int = 2              # E3 (1분봉 연속 2개)
    tp1_pct: float = 1.8                  # E4
    tp1_fraction: float = 0.5             # E4 절반
    trail_start_pct: float = 2.5          # E5 진입
    trail_gap_pct: float = 0.8            # E5 고점 −0.8%
    momentum_timeout_min: int = 20        # E6
    momentum_min_pct: float = 0.5         # E6
    flat_start: str = "15:15"             # E7
    flat_end: str = "15:20"               # E7(세션 종료)
    exit_widen_ticks: int = 2             # 매도 미체결 재호가 폭
    exit_repost_seconds: int = 30         # 매도 재호가 주기
    exit_max_attempts: int = 3            # 매도 재호가 횟수


@dataclass
class LimitConfig:
    """서킷브레이커 S1~S5 (설계 §3.4)."""

    max_entries_per_day: int = 3          # S1
    max_per_symbol: int = 2               # S1
    max_consecutive_stops: int = 2        # S2
    max_daily_loss_pct: float = 2.0       # S3 (80만 원 × 2% = 16,000원)
    stall_seconds: int = 3                # S5 (웹소켓/시세 무수신)
    quote_fail_limit: int = 3             # S5 (조회 연속 실패)


@dataclass
class OrderConfig:
    ord_dvsn: str = "00"                  # 지정가 고정(시장가 금지)
    max_spread_ticks: int = 3             # C8/F7
    min_order_qty: int = 1


@dataclass
class CostConfig:
    """거래비용 — 설계 §4.1·§4.5 의 상수. 2026년 세율·계좌 수수료는 실전 전 재확인 필요."""

    commission_pct: float = 0.015     # 위탁 수수료(매수·매도 각각)
    tax_pct: float = 0.15             # 거래세(매도만)
    slippage_ticks: int = 1           # 체결 슬리피지 가정(틱)


@dataclass
class GateConfig:
    """게이트 상태 태깅·보수 판정(레드팀 지적 3·4번). **진입을 막는 값이 아니라 판정 기준**이다.

    * `market_filter_window` — 코스닥 60일선 창(일봉 개수).
    * `prev_close_tolerance_pct` — KIS 전일 종가와 네이버 일봉이 이 폭을 넘게 갈리면
      보수 판정(낮은 값 채택 + 그날 그 종목 진입 차단, 실패코드 `D1`).
    * `index_market` — 네이버 지수 일봉의 symbol 파라미터.
    """

    market_filter_window: int = MARKET_FILTER_WINDOW
    prev_close_tolerance_pct: float = DEFAULT_PREV_CLOSE_TOLERANCE_PCT
    index_market: str = "KOSDAQ"
    index_code: str = "1001"          # KIS 지수 TR(FHKUP03500100)의 FID_INPUT_ISCD


@dataclass
class Config:
    market_symbol: str = MARKET_INDEX_SYMBOL
    env: str = "paper"
    dry_run: bool = True
    allow_live: bool = False
    max_per_symbol_krw: float = float(DEFAULT_MAX_PER_SYMBOL_KRW)
    max_total_krw: float = float(DEFAULT_MAX_TOTAL_KRW)
    state_dir: str = "state"
    log_dir: str = "logs"
    sample_dir: str = "sample"
    swing_state_dir: str = "../kis-protina-curiox/state"
    shared_lock_dir: str = "state"        # v0 섀도 기본값은 자기 state/ (스윙 락을 점유하지 않는다)
    base_dir: str = ""                    # 상대경로 해석 기준(비우면 이 패키지의 부모)
    blackouts: list[BlackoutWindow] = field(
        default_factory=lambda: list(DEFAULT_BLACKOUTS))   # 이벤트 블랙아웃 달력
    entry: EntryConfig = field(default_factory=EntryConfig)
    chase: ChaseConfig = field(default_factory=ChaseConfig)
    exit: ExitConfig = field(default_factory=ExitConfig)
    limits: LimitConfig = field(default_factory=LimitConfig)
    orders: OrderConfig = field(default_factory=OrderConfig)
    costs: CostConfig = field(default_factory=CostConfig)
    gates: GateConfig = field(default_factory=GateConfig)

    # ------------------------------------------------------------ 파생값
    @property
    def symbols(self) -> tuple[str, ...]:
        return tuple(SYMBOLS)

    @property
    def effective_per_symbol_cap(self) -> float:
        return min(self.max_per_symbol_krw, HARD_CAP_PER_SYMBOL_KRW)

    @property
    def effective_total_cap(self) -> float:
        return min(self.max_total_krw, HARD_CAP_TOTAL_KRW)

    @property
    def daily_loss_limit_krw(self) -> float:
        """S3 의 원화 한도 — 80만 원 × 2.0% = 16,000원(설계 §3.4)."""
        return self.effective_total_cap * self.limits.max_daily_loss_pct / 100.0

    def is_live(self) -> bool:
        """3중 잠금이 모두 열린 상태. v0 는 이 값과 무관하게 실행을 막는다."""
        return self.env == "live" and self.dry_run is False and self.allow_live is True

    def resolve(self, path: str | os.PathLike) -> Path:
        """설정의 상대 경로를 이 트랙 디렉터리 기준으로 편다."""
        candidate = Path(path)
        if candidate.is_absolute():
            return candidate
        base = Path(self.base_dir) if self.base_dir else Path(__file__).resolve().parent.parent
        return (base / candidate).resolve()

    @property
    def state_path(self) -> Path:
        return self.resolve(self.state_dir)

    @property
    def log_path(self) -> Path:
        return self.resolve(self.log_dir)

    @property
    def sample_path(self) -> Path:
        return self.resolve(self.sample_dir)

    @property
    def swing_state_path(self) -> Path:
        return self.resolve(self.swing_state_dir)

    @property
    def shared_lock_path(self) -> Path:
        return self.resolve(self.shared_lock_dir)

    def to_dict(self) -> dict:
        data = asdict(self)
        data.update({
            "symbols": list(self.symbols),
            "effective_per_symbol_cap": self.effective_per_symbol_cap,
            "effective_total_cap": self.effective_total_cap,
            "daily_loss_limit_krw": self.daily_loss_limit_krw,
            "is_live": self.is_live(),
            "shadow_only": True,
        })
        return data
# ---------------------------------------------------------------- 검증
def _validate_gates(gates: GateConfig) -> None:
    if not 20 <= int(gates.market_filter_window) <= 250:
        raise ConfigError("gates.market_filter_window 는 20~250 사이여야 합니다.")
    if not 0.0 <= float(gates.prev_close_tolerance_pct) <= 5.0:
        raise ConfigError("gates.prev_close_tolerance_pct 는 0~5(%) 사이여야 합니다.")
    for key in ("index_market", "index_code"):
        if not str(getattr(gates, key)).strip():
            raise ConfigError(f"gates.{key} 는 빈 값일 수 없습니다.")


def _parse_blackouts(raw: Any) -> list[BlackoutWindow]:
    """`blackouts` 목록을 검증해 `BlackoutWindow` 로 만든다(날짜·순서·알 수 없는 키)."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ConfigError("blackouts 는 목록이어야 합니다.")
    windows: list[BlackoutWindow] = []
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise ConfigError(f"blackouts[{index}] 는 객체여야 합니다.")
        unknown = set(item) - {"name", "start", "end", "note"}
        if unknown:
            raise ConfigError(f"blackouts[{index}] 에 알 수 없는 키가 있습니다: "
                              f"{', '.join(sorted(unknown))}")
        start, end = as_date(item.get("start")), as_date(item.get("end"))
        for label, value in (("start", start), ("end", end)):
            if len(value) != 10 or value[4] != "-" or value[7] != "-":
                raise ConfigError(f"blackouts[{index}].{label} 는 YYYY-MM-DD 형식이어야 합니다: "
                                  f"{item.get(label)!r}")
        if start > end:
            raise ConfigError(f"blackouts[{index}] 의 start 가 end 보다 늦습니다: {start} > {end}")
        windows.append(BlackoutWindow(name=str(item.get("name") or f"blackout-{index}"),
                                      start=start, end=end,
                                      note=str(item.get("note") or "")))
    return windows


def _validate_entry(entry: EntryConfig) -> None:
    ranges = {
        "rvol_min": (0.0, 100.0), "rvol_min_open": (0.0, 100.0),
        "turnover_ratio_min": (0.0, 100.0), "breakout_buffer_pct": (0.0, 10.0),
        "pullback_min_pct": (0.1, 10.0), "max_change_pct": (0.0, 30.0),
        "buy_buffer_pct": (0.0, 3.0),
    }
    for key, (low, high) in ranges.items():
        value = float(getattr(entry, key))
        if not low <= value <= high:
            raise ConfigError(f"entry.{key} = {value:g} — 허용 범위 {low:g}~{high:g} 를 벗어났습니다"
                              "(퍼센트는 0.8 = 0.8% 로 적으세요)")
    for key in ("turnover_window_min", "pullback_lookback_min", "max_spread_ticks"):
        if int(getattr(entry, key)) < 1:
            raise ConfigError(f"entry.{key} 는 1 이상이어야 합니다.")
    if entry.rvol_min_open < entry.rvol_min:
        raise ConfigError("entry.rvol_min_open 은 entry.rvol_min 이상이어야 합니다(개장 구간이 더 엄격).")
    if entry.pullback_lookback_min > 120:
        raise ConfigError("entry.pullback_lookback_min 은 120분 이하여야 합니다.")


def _validate_chase(chase: ChaseConfig) -> None:
    ranges = {
        "max_change_pct": (0.0, 30.0), "high_band_pct": (0.0, 5.0),
        "pullback_min_pct": (0.1, 10.0), "ask_qty_multiple": (0.0, 100.0),
    }
    for key, (low, high) in ranges.items():
        value = float(getattr(chase, key))
        if not low <= value <= high:
            raise ConfigError(f"chase.{key} = {value:g} — 허용 범위 {low:g}~{high:g} 를 벗어났습니다")
    for key in ("up_streak_min", "vi_cooldown_min", "vi_max_per_day", "halt_empty_bars"):
        if int(getattr(chase, key)) < 1:
            raise ConfigError(f"chase.{key} 는 1 이상이어야 합니다.")


def _validate_exit(cfg: ExitConfig) -> None:
    ranges = {
        "stop_pct": (0.2, 5.0), "ref_break_pct": (0.0, 5.0), "tp1_pct": (0.2, 10.0),
        "trail_start_pct": (0.0, 10.0), "trail_gap_pct": (0.1, 5.0),
        "momentum_min_pct": (0.0, 5.0),
    }
    for key, (low, high) in ranges.items():
        value = float(getattr(cfg, key))
        if not low <= value <= high:
            raise ConfigError(f"exit.{key} = {value:g} — 허용 범위 {low:g}~{high:g} 를 벗어났습니다")
    if not 0 < cfg.tp1_fraction <= 1:
        raise ConfigError("exit.tp1_fraction 은 0~1 사이여야 합니다.")
    if cfg.trail_start_pct < cfg.tp1_pct:
        raise ConfigError("exit.trail_start_pct 는 exit.tp1_pct 이상이어야 합니다(절반 익절 뒤 트레일).")
    if cfg.momentum_timeout_min < 1:
        raise ConfigError("exit.momentum_timeout_min 은 1 이상이어야 합니다.")
    if cfg.exit_max_attempts < 1:
        raise ConfigError("exit.exit_max_attempts 는 1 이상이어야 합니다.")


def _validate_limits(limits: LimitConfig) -> None:
    if limits.max_entries_per_day < 1:
        raise ConfigError("limits.max_entries_per_day 는 1 이상이어야 합니다.")
    if limits.max_per_symbol < 1:
        raise ConfigError("limits.max_per_symbol 은 1 이상이어야 합니다.")
    if limits.max_per_symbol > limits.max_entries_per_day:
        raise ConfigError("limits.max_per_symbol 은 max_entries_per_day 이하여야 합니다.")
    if limits.max_consecutive_stops < 1:
        raise ConfigError("limits.max_consecutive_stops 는 1 이상이어야 합니다.")
    if not 0 < limits.max_daily_loss_pct <= 10:
        raise ConfigError("limits.max_daily_loss_pct 는 0보다 크고 10 이하여야 합니다.")
    if limits.stall_seconds < 1 or limits.quote_fail_limit < 1:
        raise ConfigError("limits.stall_seconds·quote_fail_limit 은 1 이상이어야 합니다.")


def _validate_orders(orders: OrderConfig) -> None:
    if orders.ord_dvsn != "00":
        raise ConfigError("주문구분은 지정가(00)만 허용합니다 — 시장가 금지를 코드로 고정합니다.")
    if orders.max_spread_ticks < 1:
        raise ConfigError("orders.max_spread_ticks 는 1 이상이어야 합니다.")
    if orders.min_order_qty < 1:
        raise ConfigError("orders.min_order_qty 는 1 이상이어야 합니다.")


def _merge(dataclass_type, base, raw: Mapping[str, Any], *, prefix: str):
    """dataclass 기본값 위에 JSON 값을 덮어쓴다(형은 기본값의 형을 따른다)."""
    data = asdict(base)
    for key, value in (raw or {}).items():
        if key not in data:
            raise ConfigError(f"알 수 없는 설정 키입니다: {prefix}.{key}")
        current = data[key]
        name = f"{prefix}.{key}"
        if isinstance(current, bool):
            data[key] = _as_bool(value, name=name, default=current)
        elif isinstance(current, int):
            data[key] = _as_int(value, name=name, default=current)
        elif isinstance(current, float):
            data[key] = _as_float(value, name=name, default=current)
        else:
            data[key] = str(value)
    return dataclass_type(**data)


def load_config(path: str | os.PathLike | None = None,
                env: Mapping[str, str] | None = None) -> Config:
    """config.json + 환경변수를 합쳐 Config 를 만든다(환경변수가 우선).

    잠금 3조건은 **환경변수에서만** 읽는다. 파일의 `env`·`allow_live` 는 무시하고,
    파일이 `dry_run=false` 로 잠금을 열려 하면 조용히 넘기지 않고 설정 오류(2)로 멈춘다.
    """
    environ = os.environ if env is None else env
    cfg = Config()

    if path is not None:
        file_path = Path(path)
        if file_path.exists():
            try:
                raw = json.loads(file_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise ConfigError(f"설정 파일 JSON 오류: {file_path}: {exc}") from exc
            if not isinstance(raw, dict):
                raise ConfigError("설정 파일 최상위는 객체여야 합니다.")
            cfg.base_dir = str(file_path.resolve().parent)
            cfg.market_symbol = str(raw.get("market_symbol", cfg.market_symbol))
            cfg.max_per_symbol_krw = _as_krw(
                raw.get("max_per_symbol_krw"), name="max_per_symbol_krw",
                default=cfg.max_per_symbol_krw, hard_cap=HARD_CAP_PER_SYMBOL_KRW)
            cfg.max_total_krw = _as_krw(
                raw.get("max_total_krw"), name="max_total_krw",
                default=cfg.max_total_krw, hard_cap=HARD_CAP_TOTAL_KRW)
            for key in ("state_dir", "log_dir", "sample_dir", "swing_state_dir", "shared_lock_dir"):
                if key in raw:
                    setattr(cfg, key, str(raw[key]))
            if "dry_run" in raw and _as_bool(raw.get("dry_run"), name="dry_run", default=True) is False:
                raise ConfigError(
                    "config.json 의 dry_run=false 는 잠금을 열지 못합니다 — 실전은 환경변수로만: "
                    "KIS_ENV=live · DRY_RUN=false · ALLOW_LIVE=true (셋 다). v0 는 그 셋이 모두 "
                    "맞아도 실주문을 보내지 않습니다(섀도 전용)."
                )
            cfg.entry = _merge(EntryConfig, cfg.entry, raw.get("entry", {}) or {}, prefix="entry")
            cfg.chase = _merge(ChaseConfig, cfg.chase, raw.get("chase", {}) or {}, prefix="chase")
            cfg.exit = _merge(ExitConfig, cfg.exit, raw.get("exit", {}) or {}, prefix="exit")
            cfg.limits = _merge(LimitConfig, cfg.limits, raw.get("limits", {}) or {}, prefix="limits")
            cfg.orders = _merge(OrderConfig, cfg.orders, raw.get("orders", {}) or {}, prefix="orders")
            cfg.costs = _merge(CostConfig, cfg.costs, raw.get("costs", {}) or {}, prefix="costs")
            cfg.gates = _merge(GateConfig, cfg.gates, raw.get("gates", {}) or {}, prefix="gates")
            if "blackouts" in raw:
                cfg.blackouts = _parse_blackouts(raw.get("blackouts"))
        elif str(environ.get("INTRADAY_CONFIG_STRICT", "")).strip().lower() in TRUTHY:
            raise ConfigError(f"설정 파일이 없습니다: {file_path}")

    cfg.entry.open_rvol_until = _as_hhmm(cfg.entry.open_rvol_until, name="entry.open_rvol_until",
                                         default="09:30")
    cfg.entry.session_start = _as_hhmm(cfg.entry.session_start, name="entry.session_start",
                                       default="09:05")
    cfg.entry.last_entry = _as_hhmm(cfg.entry.last_entry, name="entry.last_entry", default="14:30")
    cfg.chase.open_guard_start = _as_hhmm(cfg.chase.open_guard_start, name="chase.open_guard_start",
                                          default="09:00")
    cfg.chase.open_guard_end = _as_hhmm(cfg.chase.open_guard_end, name="chase.open_guard_end",
                                        default="09:05")
    cfg.exit.flat_start = _as_hhmm(cfg.exit.flat_start, name="exit.flat_start", default="15:15")
    cfg.exit.flat_end = _as_hhmm(cfg.exit.flat_end, name="exit.flat_end", default="15:20")

    _validate_entry(cfg.entry)
    _validate_chase(cfg.chase)
    _validate_exit(cfg.exit)
    _validate_limits(cfg.limits)
    _validate_orders(cfg.orders)
    _validate_gates(cfg.gates)
    if not 0 <= cfg.costs.commission_pct <= 1:
        raise ConfigError("costs.commission_pct 는 0~1(%) 사이여야 합니다.")
    if not 0 <= cfg.costs.tax_pct <= 2:
        raise ConfigError("costs.tax_pct 는 0~2(%) 사이여야 합니다.")
    if cfg.costs.slippage_ticks < 0 or cfg.costs.slippage_ticks > 10:
        raise ConfigError("costs.slippage_ticks 는 0~10 사이여야 합니다.")

    if cfg.exit.flat_start >= cfg.exit.flat_end:
        raise ConfigError("exit.flat_start 는 exit.flat_end 보다 이른 시각이어야 합니다.")
    if cfg.entry.session_start >= cfg.entry.last_entry:
        raise ConfigError("entry.session_start 는 entry.last_entry 보다 이른 시각이어야 합니다.")

    if "KIS_ENV" in environ:
        cfg.env = str(environ["KIS_ENV"]).strip().lower() or "paper"
    if cfg.env not in ("paper", "live"):
        raise ConfigError(f"KIS_ENV 는 paper 또는 live 입니다: {cfg.env!r}")

    if "DRY_RUN" in environ:
        cfg.dry_run = _as_bool(environ.get("DRY_RUN"), name="DRY_RUN", default=cfg.dry_run)
    cfg.allow_live = _as_bool(environ.get("ALLOW_LIVE"), name="ALLOW_LIVE", default=False)

    if "MAX_PER_SYMBOL_KRW" in environ:
        cfg.max_per_symbol_krw = _as_krw(environ["MAX_PER_SYMBOL_KRW"], name="MAX_PER_SYMBOL_KRW",
                                         default=cfg.max_per_symbol_krw,
                                         hard_cap=HARD_CAP_PER_SYMBOL_KRW)
    if "MAX_TOTAL_KRW" in environ:
        cfg.max_total_krw = _as_krw(environ["MAX_TOTAL_KRW"], name="MAX_TOTAL_KRW",
                                    default=cfg.max_total_krw, hard_cap=HARD_CAP_TOTAL_KRW)
    if "INTRADAY_SWING_STATE_DIR" in environ:
        cfg.swing_state_dir = str(environ["INTRADAY_SWING_STATE_DIR"])
    return cfg
