"""설정 로딩과 2중 잠금 판정 — 코스닥 바이오 5종목 전용.

화이트리스트(코스닥): 프로티나(468530) · 큐리옥스바이오시스템즈(445680) ·
에이프릴바이오(397030) · 오름테라퓨틱(475830) · 리가켐바이오(141080).
다섯 종목 모두 코스닥이라 시장 필터(^KQ11 MA60)가 공통으로 적용된다.

이 프로그램은 **섀도/계획 전용 (주문 전송 미연결, DRY_RUN=true)** 이다.

안전선의 정의는 이 파일 하나에 모은다.

  * `HARD_CAP_PER_SYMBOL_KRW` = 400,000 — **종목당 절대 상한**.
    400만 원 슬리브의 1회 2% 리스크 규칙(프로티나 42.8만·큐리옥스 36.4만)에 맞춰
    종목당 40만 원 이하로 확정했다.
  * `HARD_CAP_TOTAL_KRW` = 800,000 — **합산 절대 상한**. 종목이 2개에서 5개로 늘어도
    이 값은 **올리지 않는다**(2종목 시절 종목당 40만 × 2값 그대로). 설정·환경변수로 올릴 수
    없고 내릴 수만 있다. 넘는 설정은 조용히 깎지 않고 거부한다.
    1주 가격이 40만 원을 넘어 1주도 못 사는 종목은 기존처럼 `PlanInvalid`로 계획을 만들지 않는다.
  * `MAX_PER_SYMBOL_KRW`·`MAX_TOTAL_KRW` 는 서로 독립이다.
      - 종목당 40만 원 모드(기본): `per=400,000, total=800,000`
      - 합산 40만 원 모드: `per=400,000, total=400,000`
  * `dry_run` 기본 True, `ALLOW_LIVE` 는 **환경변수로만**.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, asdict
from datetime import date
from pathlib import Path
from typing import Any, Mapping

# ---------------------------------------------------------------- 상수
HARD_CAP_PER_SYMBOL_KRW = 400_000        # 종목당 절대 상한. 올릴 수 없다.
HARD_CAP_TOTAL_KRW = 800_000             # 합산 절대 상한(5종목이 돼도 유지). 올릴 수 없다.
DEFAULT_MAX_PER_SYMBOL_KRW = 400_000
DEFAULT_MAX_TOTAL_KRW = 800_000          # 기본은 '종목당 40만 · 합산 80만' (종목 수와 무관)
# 코스닥 화이트리스트 5종목 — 전부 코스닥이라 시장 필터(^KQ11)가 공통 적용된다.
SYMBOLS: dict[str, str] = {
    "468530": "프로티나",
    "445680": "큐리옥스바이오시스템즈",
    "397030": "에이프릴바이오",
    "475830": "오름테라퓨틱",
    "141080": "리가켐바이오",
}
# 종목별 게이트 검토 전까지 코드에서 고정하는 진입 범위.
ENTRY_SYMBOLS = ("468530", "445680")
OBSERVE_ONLY_SYMBOLS = ("397030", "475830", "141080")
MARKET_INDEX_SYMBOL = "^KQ11"
TRUTHY = {"1", "true", "yes", "y", "on"}
# 빈 문자열("")은 여기에 넣지 않는다 — 빈 값은 '거짓'이 아니라 설정 오류다(아래 _as_bool).
FALSY = {"0", "false", "no", "n", "off"}

_MIN_CAP_KRW = 100_000                   # 이보다 작으면 정수주 1주도 못 사는 설정 오류로 본다.


class ConfigError(ValueError):
    """설정이 안전선을 넘었거나 형식이 틀렸다 — 실행하지 않는다(종료코드 2)."""


def symbol_name(code: str) -> str:
    return SYMBOLS.get(str(code), str(code))


def _as_bool(value: Any, *, name: str, default: bool) -> bool:
    """참/거짓 해석 — **빈 값은 거짓이 아니라 설정 오류**로 거부한다.

    `DRY_RUN=`(빈 값)을 거짓(=실전)으로 읽으면 잠금이 뜻하지 않게 열린다. shell 에서
    `DRY_RUN=$SOMETHING` 이 빈 값으로 풀리는 사고가 정확히 그 경로이므로, 모호한 값은
    실전/섀도 어느 쪽으로도 해석하지 않고 실행을 멈춘다.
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


def _as_krw(value: Any, *, name: str, default: float, hard_cap: float) -> float:
    if value is None:
        return float(default)
    try:
        amount = float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name} 값이 숫자가 아닙니다: {value!r}") from exc
    if amount != amount or amount in (float("inf"), float("-inf")):
        raise ConfigError(f"{name} 값이 유한수가 아닙니다: {value!r}")
    if amount > hard_cap:
        raise ConfigError(
            f"{name} = {amount:,.0f}원 — 하드캡 {hard_cap:,.0f}원을 넘을 수 없습니다. "
            "이 프로그램은 5종목 전용이며, 상한을 올리는 대신 다른 트랙을 따로 만드세요."
        )
    if amount < _MIN_CAP_KRW:
        raise ConfigError(f"{name} = {amount:,.0f}원 — 최소 {_MIN_CAP_KRW:,.0f}원 이상이어야 합니다.")
    return amount


@dataclass
class RiskConfig:
    """mugeuk-protina-1y-watchlist-20261207.md §2.4 명세와 같은 값."""

    stop_atr_mult: float = 2.0
    stop_min_pct: float = 0.08
    stop_max_pct: float = 0.22
    breakeven_r: float = 1.0
    trail_start_r: float = 1.5
    trail_atr_mult: float = 2.5
    take_profit_r: float = 2.0
    take_profit_fraction: float = 0.5
    time_exit_days: int = 20
    trend_exit_ma: int = 20
    trend_exit_days: int = 2


@dataclass
class EntryConfig:
    """진입 조건(눌림 재돌파)과 과열 필터."""

    require_market_filter: bool = True
    market_ma: int = 60
    pullback_ma_fast: int = 5
    pullback_ma_slow: int = 20
    pullback_lookback_days: int = 2
    max_change_pct: float = 12.0
    min_change_pct: float = -3.0
    overheat_max_change_pct: float = 15.0
    overheat_max_5d_pct: float = 35.0
    overheat_max_ma20_gap_pct: float = 45.0
    overheat_max_rsi: float = 80.0
    gap_up_cancel_pct: float = 6.0
    gap_down_cancel_pct: float = 5.0
    liquidity_min_eok: float = 30.0
    liquidity_order_share: float = 0.005
    ma20_band_pct: float = 5.0
    surge_block_pct: float = 10.0
    market_confirm_days: int = 2


@dataclass
class OrderConfig:
    ord_dvsn: str = "00"
    price_cushion_pct: float = 0.005
    max_slippage_pct: float = 0.006
    max_spread_ticks: int = 3
    tranche_weights: list[float] = field(default_factory=lambda: [0.6, 0.4])
    max_daily_orders: int = 6


@dataclass(frozen=True)
class Blackout:
    """신규 진입을 막는 이벤트 기간. 시작일과 종료일을 포함한다."""

    name: str
    start: str
    end: str
    note: str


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
    risk: RiskConfig = field(default_factory=RiskConfig)
    entry: EntryConfig = field(default_factory=EntryConfig)
    orders: OrderConfig = field(default_factory=OrderConfig)
    blackouts: list[Blackout] = field(default_factory=list)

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
    def cap_mode(self) -> str:
        """합산 상한이 종목당 상한 이하이면 '합산 제한' 모드(=합산 40만 원 방식)."""
        return ("total_binding" if self.effective_total_cap <= self.effective_per_symbol_cap
                else "per_symbol")

    def is_live(self) -> bool:
        return self.env == "live" and self.dry_run is False and self.allow_live is True

    def to_dict(self) -> dict:
        data = asdict(self)
        data["symbols"] = list(self.symbols)
        data["effective_per_symbol_cap"] = self.effective_per_symbol_cap
        data["effective_total_cap"] = self.effective_total_cap
        data["cap_mode"] = self.cap_mode
        data["is_live"] = self.is_live()
        return data


def _risk_from(raw: Mapping[str, Any], base: RiskConfig) -> RiskConfig:
    data = asdict(base)
    for key in data:
        if key in raw:
            value = raw[key]
            try:
                data[key] = float(value) if isinstance(data[key], float) else int(value)
            except (TypeError, ValueError) as exc:
                raise ConfigError(f"risk.{key} 값이 숫자가 아닙니다: {value!r}") from exc
    risk = RiskConfig(**data)
    if not 0 < risk.stop_min_pct < risk.stop_max_pct < 1:
        raise ConfigError("risk.stop_min_pct < risk.stop_max_pct 이고 둘 다 0~1 사이여야 합니다.")
    if not 0 < risk.take_profit_fraction <= 1:
        raise ConfigError("risk.take_profit_fraction 은 0~1 사이여야 합니다.")
    if risk.time_exit_days < 1:
        raise ConfigError("risk.time_exit_days 는 1 이상이어야 합니다.")
    return risk


# 진입 조건 값의 허용 범위[높음 4]. 단위 착각(6% → 0.06)·오타(600)·음수로 진입 조건과
# 과열 필터가 뒤집히는 것을 설정 단계에서 막는다. 퍼센트는 '6.0 = 6%' 로 적는다.
_ENTRY_RANGES: dict[str, tuple[float, float]] = {
    "ma20_band_pct": (0.0, 5.0),
    "max_change_pct": (-50.0, 50.0),
    "min_change_pct": (-50.0, 50.0),
    "overheat_max_change_pct": (0.0, 100.0),
    "overheat_max_5d_pct": (0.0, 300.0),
    "overheat_max_ma20_gap_pct": (0.0, 300.0),
    "overheat_max_rsi": (0.0, 100.0),
    "gap_up_cancel_pct": (0.0, 30.0),
    "gap_down_cancel_pct": (0.0, 30.0),
    "liquidity_min_eok": (0.0, 100_000.0),
}
_ENTRY_POSITIVE_INTS = ("market_ma", "pullback_ma_fast", "pullback_ma_slow",
                        "pullback_lookback_days")


def _validate_entry(entry: EntryConfig) -> None:
    """진입 조건의 범위·순서 검증. 설정 오류는 조용히 보정하지 않고 거부한다."""
    for key, (low, high) in _ENTRY_RANGES.items():
        value = float(getattr(entry, key))
        if not low <= value <= high:
            hint = "(퍼센트 단위로 적으세요: 6% → 6.0)" if key.endswith("_pct") else ""
            raise ConfigError(
                f"entry.{key} = {value:g} — 허용 범위 {low:g}~{high:g} 를 벗어났습니다{hint}"
            )
    if not 0 < entry.surge_block_pct <= 10.0:
        raise ConfigError("entry.surge_block_pct 는 0보다 크고 10 이하여야 합니다.")
    if entry.market_confirm_days < 2:
        raise ConfigError("entry.market_confirm_days 는 2 이상이어야 합니다.")
    for key in _ENTRY_POSITIVE_INTS:
        if int(getattr(entry, key)) < 1:
            raise ConfigError(f"entry.{key} 는 1 이상이어야 합니다: {getattr(entry, key)!r}")
    if entry.min_change_pct >= entry.max_change_pct:
        raise ConfigError("entry.min_change_pct 는 entry.max_change_pct 보다 작아야 합니다.")
    if entry.pullback_ma_fast >= entry.pullback_ma_slow:
        raise ConfigError("entry.pullback_ma_fast 는 entry.pullback_ma_slow 보다 작아야 합니다.")
    if not 0 < entry.liquidity_order_share <= 0.01:
        raise ConfigError("entry.liquidity_order_share 는 0보다 크고 0.01 이하여야 합니다.")


def _entry_from(raw: Mapping[str, Any], base: EntryConfig) -> EntryConfig:
    data = asdict(base)
    for key in data:
        if key in raw:
            value = raw[key]
            if isinstance(data[key], bool):
                data[key] = _as_bool(value, name=f"entry.{key}", default=data[key])
            elif isinstance(data[key], int):
                try:
                    data[key] = int(value)
                    if key == "market_confirm_days" and isinstance(value, float) and value != data[key]:
                        raise ValueError(value)
                except (TypeError, ValueError, OverflowError) as exc:
                    raise ConfigError(f"entry.{key} 값이 정수가 아닙니다: {value!r}") from exc
            else:
                try:
                    data[key] = float(value)
                except (TypeError, ValueError, OverflowError) as exc:
                    raise ConfigError(f"entry.{key} 값이 숫자가 아닙니다: {value!r}") from exc
    entry = EntryConfig(**data)
    _validate_entry(entry)
    return entry


def validate_day(value: Any, *, name: str) -> str:
    """실제 달력 날짜인지 확인하고 YYYY-MM-DD 형식만 허용한다."""
    try:
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise ValueError(value)
    except ValueError as exc:
        raise ConfigError(f"{name} 은 YYYY-MM-DD 날짜여야 합니다: {value!r}") from exc
    return value


def _blackouts_from(raw: Any) -> list[Blackout]:
    """이벤트 목록의 필드와 날짜 범위를 검증한다."""
    if not isinstance(raw, list):
        raise ConfigError("blackouts 는 목록이어야 합니다.")
    windows = []
    for i, item in enumerate(raw):
        label = f"blackouts[{i}]"
        if (not isinstance(item, dict) or not isinstance(item.get("name"), str)
                or not item["name"].strip() or not isinstance(item.get("note"), str)):
            raise ConfigError(f"{label} 에 이름(name)과 메모(note) 문자열이 필요합니다.")
        start = validate_day(item.get("start"), name=f"{label}.start")
        end = validate_day(item.get("end"), name=f"{label}.end")
        if start > end:
            raise ConfigError(f"{label} 의 시작일이 종료일보다 늦습니다: {start} > {end}")
        windows.append(Blackout(item["name"], start, end, item["note"]))
    return windows


def _orders_from(raw: Mapping[str, Any], base: OrderConfig) -> OrderConfig:
    data = asdict(base)
    for key in ("ord_dvsn", "price_cushion_pct", "max_slippage_pct",
                "max_spread_ticks", "tranche_weights", "max_daily_orders"):
        if key in raw:
            data[key] = raw[key]
    try:
        data["price_cushion_pct"] = float(data["price_cushion_pct"])
        data["max_slippage_pct"] = float(data["max_slippage_pct"])
        data["max_spread_ticks"] = int(data["max_spread_ticks"])
        data["max_daily_orders"] = int(data["max_daily_orders"])
        data["tranche_weights"] = [float(x) for x in data["tranche_weights"]]
    except (TypeError, ValueError) as exc:
        raise ConfigError("orders 설정 형식이 잘못되었습니다.") from exc
    orders = OrderConfig(**data)
    if orders.ord_dvsn != "00":
        raise ConfigError("주문구분은 지정가(00)만 허용합니다 — 시장가 금지를 코드로 고정합니다.")
    if not 1 <= len(orders.tranche_weights) <= 3:
        raise ConfigError("분할 매수는 1~3차까지만 허용합니다.")
    if any(w <= 0 for w in orders.tranche_weights):
        raise ConfigError("분할 가중치는 모두 0보다 커야 합니다.")
    total = sum(orders.tranche_weights)
    if abs(total - 1.0) > 1e-6:
        raise ConfigError(f"분할 가중치 합이 1이어야 합니다(현재 {total}).")
    if orders.max_daily_orders < 1:
        raise ConfigError("orders.max_daily_orders 는 1 이상이어야 합니다.")
    if orders.max_slippage_pct < 0 or orders.max_slippage_pct > 0.03:
        raise ConfigError("orders.max_slippage_pct 는 0~0.03 사이여야 합니다.")
    return orders


def load_config(path: str | os.PathLike | None = None,
                env: Mapping[str, str] | None = None) -> Config:
    """config.json + 환경변수를 합쳐 Config 를 만든다(환경변수가 우선).

    3중 잠금(`KIS_ENV`·`DRY_RUN`·`ALLOW_LIVE`)은 **환경변수에서만** 읽는다[높음 7].
    파일의 `env`·`allow_live` 는 무시하고, 파일이 `dry_run=false` 로 잠금을 열려 하면
    조용히 넘기지 않고 설정 오류로 멈춘다(섀도로 떨어져 조용히 도는 것보다 낫다).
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
            cfg.market_symbol = str(raw.get("market_symbol", cfg.market_symbol))
            cfg.max_per_symbol_krw = _as_krw(
                raw.get("max_per_symbol_krw"), name="max_per_symbol_krw",
                default=cfg.max_per_symbol_krw, hard_cap=HARD_CAP_PER_SYMBOL_KRW)
            cfg.max_total_krw = _as_krw(
                raw.get("max_total_krw"), name="max_total_krw",
                default=cfg.max_total_krw, hard_cap=HARD_CAP_TOTAL_KRW)
            cfg.state_dir = str(raw.get("state_dir", cfg.state_dir))
            cfg.log_dir = str(raw.get("log_dir", cfg.log_dir))
            # 잠금은 파일에서 열 수 없다[높음 7]. 섀도쪽(dry_run=true)은 허용하되,
            # 실전쪽(dry_run=false)은 환경변수(DRY_RUN)로만 열 수 있다.
            if "dry_run" in raw and _as_bool(raw.get("dry_run"), name="dry_run", default=True) is False:
                raise ConfigError(
                    "config.json 의 dry_run=false 는 잠금을 열지 못합니다 — 실전은 환경변수로만: "
                    "KIS_ENV=live · DRY_RUN=false · ALLOW_LIVE=true (셋 다)."
                )
            cfg.risk = _risk_from(raw.get("risk", {}) or {}, cfg.risk)
            cfg.entry = _entry_from(raw.get("entry", {}) or {}, cfg.entry)
            cfg.orders = _orders_from(raw.get("orders", {}) or {}, cfg.orders)
            cfg.blackouts = _blackouts_from(raw.get("blackouts", []))
        elif str(environ.get("PROTINA_CONFIG_STRICT", "")).strip().lower() in TRUTHY:
            raise ConfigError(f"설정 파일이 없습니다: {file_path}")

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
    if "PROTINA_MAX_PER_SYMBOL_KRW" in environ:  # 예전 이름 호환
        cfg.max_per_symbol_krw = _as_krw(environ["PROTINA_MAX_PER_SYMBOL_KRW"],
                                         name="PROTINA_MAX_PER_SYMBOL_KRW",
                                         default=cfg.max_per_symbol_krw,
                                         hard_cap=HARD_CAP_PER_SYMBOL_KRW)
    if "MAX_TOTAL_KRW" in environ:
        cfg.max_total_krw = _as_krw(environ["MAX_TOTAL_KRW"], name="MAX_TOTAL_KRW",
                                    default=cfg.max_total_krw,
                                    hard_cap=HARD_CAP_TOTAL_KRW)
    return cfg
