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

from .clock import now_kst, today_kst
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
# 고정 감시 추가 허용 목록 — 기본 static 화이트리스트(SYMBOLS 2종목)와 별도다.
# `universe.fixed_watch_symbols` 로 명시해야만 감시 종목에 들어가며(기본 []), 기본 설정은 그대로 2종목이다.
# 034020 두산에너빌리티: **코스피·기계** — 코스닥 60일선 필터(^KQ11 MA60)를 적용하지 않는다
# (gates.gates_for_market 가 market_filter=NOT_APPLICABLE 로 태그).
FIXED_WATCH_SYMBOLS: dict[str, str] = {
    "034020": "두산에너빌리티",
}
# 종목별 시장 — 코스닥이 아닌 종목에 코스닥 지수 필터를 오적용하지 않기 위한 표.
# 표에 없는 종목(스캐너 동적 종목 등)은 기존 동작 그대로 KOSDAQ 으로 본다.
SYMBOL_MARKETS: dict[str, str] = {
    "468530": "KOSDAQ",
    "445680": "KOSDAQ",
    "034020": "KOSPI",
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
    code = str(code)
    return SYMBOLS.get(code) or FIXED_WATCH_SYMBOLS.get(code) or code


def symbol_market(code: str) -> str:
    """종목 시장 — KOSDAQ | KOSPI. 표에 없으면 기존 동작대로 KOSDAQ."""
    return SYMBOL_MARKETS.get(str(code), "KOSDAQ")


def require_symbol(symbol: str) -> str:
    """화이트리스트(468530·445680) 밖 종목은 조회·계획 모두 거부한다."""
    code = str(symbol).strip()
    if code not in SYMBOLS:
        raise ConfigError(f"화이트리스트 밖 종목입니다: {code!r} — {', '.join(SYMBOLS)} 만 허용합니다.")
    return code


def require_universe_symbol(cfg: "Config | None", symbol: str, day: str | None = None) -> str:
    """유니버스 게이트 — 기본 static 은 기존 화이트리스트(468530·445680)와 **완전히 같다**.

    * cfg 가 없으면 기존 화이트리스트 2종목만 허용한다.
    * 그 밖에는 `cfg.allowed_symbols(day)` — 정적 2종목 ∪ 설정된 `fixed_watch_symbols`
      (예: 034020 두산에너빌리티) ∪ (scanner 모드면) 당일 감시목록·S0 후보 — 만 허용한다.
      목록 밖 종목은 계속 `ConfigError` 로 거부한다.
    """
    code = str(symbol).strip()
    if cfg is None:
        return require_symbol(code)
    if code in cfg.allowed_symbols(day):
        return code
    extra = ", ".join(cfg.universe.fixed_watch_symbols) or "없음"
    if cfg.is_scanner:
        raise ConfigError(
            f"당일 스캐너 감시목록 밖 종목입니다: {code!r} — scanner 모드에서도 정적 화이트리스트"
            f"(468530·445680)·고정 감시({extra}) 또는 당일 스캐너 산출물"
            f"(watch-{{day}}.json·candidates-{{day}}.json)에 있는 종목만 조회합니다: {day or today_kst()}"
        )
    raise ConfigError(
        f"화이트리스트 밖 종목입니다: {code!r} — 정적 화이트리스트(468530·445680)와 설정된 고정 감시"
        f"({extra})만 허용합니다."
    )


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
    """거래비용 — 설계 §4.1·§4.5 의 상수. 계좌 수수료는 실전 전 재확인 필요."""

    commission_pct: float = 0.015     # 위탁 수수료(매수·매도 각각)
    tax_pct: float = 0.20             # 거래세(매도만) — 2026년 세율(증권거래세법 시행령 대통령령 제36001호, 2026-01-01 시행)
    slippage_ticks: int = 1           # 체결 슬리피지 가정(틱)


# ---------------------------------------------------------------- 스캐너·API 기본값
SCANNER_MODES = ("static", "scanner")
SCANNER_SOURCES = ("value_rank", "fluctuation")
HARD_WATCH_TOP_N = 100           # 당일 감시목록 상한(PR #43 확장 K=100 대비, 기본 5)
HARD_S1_CANDIDATE_CAP = 150      # 한 사이클 S1 상세 조회 상한(PR #43 Stage1 통과분 대비, 기본 30)
HARD_SCANNER_RATE_PER_SEC = 8.0  # PR #43 스캐너 자체 상한 8/s (변경 전 4/s로 시작)
DEFAULT_EXCLUDE_NAMES = ("스팩", "SPAC", "KODEX", "TIGER", "ACE", "KOSEF", "HANARO", "SOL",
                         "KBSTAR", "RISE", "TIMEFOLIO", "ARIRANG",
                         # 뮤즈 권고: 리츠·선박투자·인프라투자 등 누수 보강
                         "리츠", "REIT", "선박투자", "인프라투자", "ETN")
# (초당 토큰, 버스트) — kis-trader-v3/scanner.py RATE_PROFILES 와 같은 체계 + live_share
API_RATE_PROFILES: dict[str, tuple[float, int]] = {
    "scanner_4": (4.0, 2),       # PR #43 초기 1~2주 스캐너 4/s·burst 2 — **기본값**
    "scanner_8": (8.0, 2),       # PR #43 스캐너 자체 상한 8/s·burst 2 (4주 무오류 후)
    "live_share": (4.0, 2),      # 하위 호환 이름(scanner_4 와 동일)
    "live": (14.0, 3),           # 실전 18/s 에서 20% 여유 (scanner 모드에서는 8/s 상한 검증)
    "new3d": (2.0, 1),           # 신청 후 3일(3/s 에서 여유)
    "paper": (1.0, 1),           # 모의 1/s
}
HARD_MAX_RATE_PER_SEC = 18.0     # KIS 실전 공지 상한(18건/초) — 넘길 수 없다
HARD_MIN_SPACING_MS = 100        # KIS 권고 100~150ms
DEFAULT_AUTOMATION_RATE_PER_SEC = 12.0   # PR #43 자동화 전체 캡 12/s·burst 3
DEFAULT_RESERVE_RATE_PER_SEC = 1.5       # 기존 트랙·주문·수동·재시도 예비


@dataclass
class ScannerConfig:
    """시장 전체 스캐너 임계값 — 전부 설정으로 노출(이조이·무극이·뮤즈 검토를 1줄로 반영)."""

    sources: list[str] = field(default_factory=lambda: ["value_rank", "fluctuation"])
    volume_power: bool = False        # True → 체결강도 상위 FHPST01680000 1콜 추가(PR #43 Stage0 5콜)
    extra_volume_sorts: list[str] = field(default_factory=list)  # 거래량순위 추가 정렬(예 ["1","4"]: 거래증가율·평균거래금액회전율)
    market_codes: list[str] = field(default_factory=lambda: ["0000"])
    scan_interval_sec: int = 180
    filter_interval_sec: int = 15
    rank_sort_volume: str = "3"       # FID_BLNG_CLS_CODE(3=거래금액순)
    rank_sort_fluctuation: str = "1"  # FID_PRC_CLS_CODE(1=전일 종가 대비)
    top_n: int = 5                    # S1 통과 상위 N → watch-{day}.json
    s1_candidate_cap: int = 30        # 한 사이클에 S1 상세 조회할 최대 후보 수
    watch_ttl_min: int = 20           # 감시목록 hysteresis 수명(분)
    min_change_pct: float = 1.0
    max_change_pct: float = 10.0
    min_price: int = 5_000
    max_price: int = 150_000
    min_turnover_krw: float = 3_000_000_000       # 당일 누적 거래대금 하한 30억
    min_avg_turnover_krw: float = 3_000_000_000   # 20일 평균 거래대금 하한 30억
    rvol_prefilter_min: float = 1.5
    min_volume: int = 0               # acml_vol 하한(0=끔)
    min_history_days: int = 60
    div_cls_code: str = "1"
    trgt_exls_code: str = "0000001111"     # 거래량순위 제외 비트열 공식 10자리 — ETF·ETN·신용주문불가·SPAC 제외(문서 「v1_국내주식-047」)
    exclude_names: list[str] = field(default_factory=lambda: list(DEFAULT_EXCLUDE_NAMES))
    exclude_codes: list[str] = field(default_factory=list)
    exclude_code_prefixes: list[str] = field(default_factory=lambda: ["5", "9"])
    exclude_preferred_suffixes: list[str] = field(default_factory=lambda: ["5", "7", "9"])
    cache_dir: str = "state/scanner"
    scan_start: str = "09:05"
    scan_end: str = "15:20"
    watch_file_ttl_min: int = 60       # watch-{day}.json 생성 시각 신선도 상한(분)
    # 뮤즈 레드팀 권고(옵션) — 기본값은 기존 동작 유지
    min_turnover_time_weighted: bool = False   # True → 30억 × 경과분/390 (하한 별도)
    min_turnover_floor_krw: float = 500_000_000
    max_gap_pct: float = 0.0           # 0=끔. >0 이면 시초 갭(시가/전일종가−1) 상한 %


@dataclass
class UniverseConfig:
    """유니버스 스위치 — 기본 static(기존 2종목 화이트리스트 동작 100% 불변).

    * `static_symbols` — 기존 화이트리스트(기본 468530·445680). 2종목 밖으로 늘릴 수 없다.
    * `fixed_watch_symbols` — **고정 감시 추가 목록**(기본 []). `FIXED_WATCH_SYMBOLS`(현재 034020
      두산에너빌리티 코스피·기계)에 있는 종목만 넣을 수 있다. 기본값이 비어 있어 기본 static
      종목·동작은 그대로다. 예시 설정은 `config.doosan.json`.
    """

    mode: str = "static"              # static | scanner
    static_symbols: list[str] = field(default_factory=lambda: list(SYMBOLS))
    fixed_watch_symbols: list[str] = field(default_factory=list)
    scanner: ScannerConfig = field(default_factory=ScannerConfig)


@dataclass
class ApiConfig:
    """KIS REST 유량 — 기본 live_share 6/s·burst 2·최소 간격 120ms."""

    profile: str = "scanner_4"
    rate_per_sec: float = 4.0
    burst: int = 2
    min_spacing_ms: int = 120
    max_retries: int = 3
    backoff_cap_s: float = 5.0
    cooldown_s: float = 1.0
    # 스캔(3분)·감시(1분 정밀) 버킷 분리 — 합 ≤ rate_per_sec. 감시 우선 예약(뮤즈 P0 #2).
    # PR #43 초기 4/s: 감시 3/s + 스캔 1/s (확장 8/s: 감시 6/s + 스캔 2/s)
    watch_rate_per_sec: float = 3.0
    scan_rate_per_sec: float = 1.0
    cooldown_file: str = "state/scanner/cooldown.json"   # EGW00201 전역 쿨다운 공유 파일
    # PR #43 자동화 범위(이 트랙 밖의 다른 트랙 포함) — 검증·문서용
    automation_rate_per_sec: float = DEFAULT_AUTOMATION_RATE_PER_SEC
    automation_burst: int = 3
    reserve_rate_per_sec: float = DEFAULT_RESERVE_RATE_PER_SEC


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
    swing_exposure_strict: bool = True    # True = 스윙 노출 불명(누락·손상·읽기 실패·비정상 값) 시 합산 캡 fail-closed (기본·실전 필수)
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
    universe: UniverseConfig = field(default_factory=UniverseConfig)
    api: ApiConfig = field(default_factory=ApiConfig)

    # ------------------------------------------------------------ 파생값
    @property
    def is_scanner(self) -> bool:
        return self.universe.mode == "scanner"

    @property
    def symbols(self) -> tuple[str, ...]:
        """감시 종목 — 정적 화이트리스트 + 설정된 고정 감시(+ scanner 모드면 당일 감시목록).

        기본값(`fixed_watch_symbols=[]`, mode=static)에서는 기존 2종목 그대로다.
        """
        fixed = tuple(code for code in self.universe.fixed_watch_symbols
                      if code not in self.universe.static_symbols)
        base = tuple(self.universe.static_symbols) + fixed
        if not self.is_scanner:
            return base
        extra = tuple(code for code in self.watch_symbols() if code not in base)
        return base + extra

    @property
    def scanner_cache_path(self) -> Path:
        return self.resolve(self.universe.scanner.cache_dir)

    def watchlist_path(self, day: str | None = None) -> Path:
        day = str(day or today_kst())
        return self.scanner_cache_path / f"watch-{day}.json"

    def candidates_path(self, day: str | None = None) -> Path:
        day = str(day or today_kst())
        return self.scanner_cache_path / f"candidates-{day}.json"

    def watch_symbols(self, day: str | None = None) -> tuple[str, ...]:
        """scanner 모드의 당일 감시목록 — producer·generated_at(TTL)·SHA-256 검증 통과분만.

        검증 실패(훼손·만료·producer 불일치)·파일 없음 → 빈 튜플(fail-closed)이고
        `state/scanner/watch-rejected-{day}.jsonl` 에 경고를 남긴다(뮤즈 P0 #3).
        """
        if not self.is_scanner:
            return ()
        from .scanner import WATCHLIST_PRODUCER, load_watchlist   # 순환 import 방지
        resolved_day = str(day or today_kst())
        listing = load_watchlist(
            self.watchlist_path(resolved_day), day=resolved_day, max_top_n=HARD_WATCH_TOP_N,
            producer=WATCHLIST_PRODUCER, now=now_kst(),
            ttl_min=int(self.universe.scanner.watch_file_ttl_min),
            error_log=self.scanner_cache_path / f"watch-rejected-{resolved_day}.jsonl")
        if listing is None or not listing.valid:
            return ()
        return tuple(listing.symbols)

    def candidate_symbols(self, day: str | None = None) -> tuple[str, ...]:
        """scanner 모드 S1 단계가 상세 조회하는 S0 후보(해시 검증 통과분만)."""
        if not self.is_scanner:
            return ()
        from .scanner import WATCHLIST_PRODUCER, load_candidate_symbols
        return load_candidate_symbols(self.candidates_path(day), day=day,
                                      producer=WATCHLIST_PRODUCER)

    def allowed_symbols(self, day: str | None = None) -> set[str]:
        """허용 집합 — 정적 화이트리스트 ∪ 고정 감시 ∪ (scanner 모드) 당일 감시목록·S0 후보."""
        allow = set(self.universe.static_symbols) | set(self.universe.fixed_watch_symbols)
        if self.is_scanner:
            allow |= set(self.watch_symbols(day))
            allow |= set(self.candidate_symbols(day))
        return allow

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


# ---------------------------------------------------------------- 스캐너·API 설정 해석
def _str_list(value: Any, *, name: str, default: list[str]) -> list[str]:
    if value is None:
        return list(default)
    if not isinstance(value, (list, tuple)):
        raise ConfigError(f"{name} 는 목록이어야 합니다: {value!r}")
    out: list[str] = []
    for index, item in enumerate(value):
        if isinstance(item, (Mapping, list, tuple)):
            raise ConfigError(f"{name}[{index}] 는 문자열이어야 합니다.")
        text = str(item).strip()
        if not text:
            raise ConfigError(f"{name}[{index}] 가 빈 값입니다.")
        out.append(text)
    return out


def _parse_scanner(raw: Any) -> ScannerConfig:
    base = ScannerConfig()
    if raw is None:
        return base
    if not isinstance(raw, Mapping):
        raise ConfigError("universe.scanner 는 객체여야 합니다.")
    allowed = {"sources", "volume_power", "market_codes", "scan_interval_sec",
               "filter_interval_sec", "rank_sort", "rank_sort_volume", "rank_sort_fluctuation",
               "top_n", "s1_candidate_cap", "watch_ttl_min", "min_change_pct", "max_change_pct",
               "min_price", "max_price", "min_turnover_krw", "min_avg_turnover_krw",
               "rvol_prefilter_min", "min_volume", "min_history_days", "div_cls_code",
               "trgt_exls_code", "exclude_names", "exclude_codes", "exclude_code_prefixes",
               "exclude_preferred_suffixes", "cache_dir", "scan_start", "scan_end",
               "watch_file_ttl_min", "min_turnover_time_weighted", "min_turnover_floor_krw",
               "max_gap_pct", "extra_volume_sorts"}
    unknown = set(raw) - allowed
    if unknown:
        raise ConfigError(f"universe.scanner 에 알 수 없는 키가 있습니다: {', '.join(sorted(unknown))}")

    scanner = ScannerConfig(
        sources=_str_list(raw.get("sources"), name="universe.scanner.sources",
                          default=base.sources),
        volume_power=_as_bool(raw.get("volume_power"), name="universe.scanner.volume_power",
                              default=base.volume_power),
        extra_volume_sorts=_str_list(raw.get("extra_volume_sorts"),
                                     name="universe.scanner.extra_volume_sorts",
                                     default=base.extra_volume_sorts),
        market_codes=_str_list(raw.get("market_codes"), name="universe.scanner.market_codes",
                               default=base.market_codes),
        scan_interval_sec=_as_int(raw.get("scan_interval_sec"),
                                  name="universe.scanner.scan_interval_sec",
                                  default=base.scan_interval_sec),
        filter_interval_sec=_as_int(raw.get("filter_interval_sec"),
                                    name="universe.scanner.filter_interval_sec",
                                    default=base.filter_interval_sec),
        rank_sort_volume=str(raw.get("rank_sort_volume", base.rank_sort_volume)).strip(),
        rank_sort_fluctuation=str(raw.get("rank_sort_fluctuation",
                                          base.rank_sort_fluctuation)).strip(),
        top_n=_as_int(raw.get("top_n"), name="universe.scanner.top_n", default=base.top_n),
        s1_candidate_cap=_as_int(raw.get("s1_candidate_cap"),
                                 name="universe.scanner.s1_candidate_cap",
                                 default=base.s1_candidate_cap),
        watch_ttl_min=_as_int(raw.get("watch_ttl_min"), name="universe.scanner.watch_ttl_min",
                              default=base.watch_ttl_min),
        min_change_pct=_as_float(raw.get("min_change_pct"),
                                 name="universe.scanner.min_change_pct",
                                 default=base.min_change_pct),
        max_change_pct=_as_float(raw.get("max_change_pct"),
                                 name="universe.scanner.max_change_pct",
                                 default=base.max_change_pct),
        min_price=_as_int(raw.get("min_price"), name="universe.scanner.min_price",
                          default=base.min_price),
        max_price=_as_int(raw.get("max_price"), name="universe.scanner.max_price",
                          default=base.max_price),
        min_turnover_krw=_as_float(raw.get("min_turnover_krw"),
                                   name="universe.scanner.min_turnover_krw",
                                   default=base.min_turnover_krw),
        min_avg_turnover_krw=_as_float(raw.get("min_avg_turnover_krw"),
                                       name="universe.scanner.min_avg_turnover_krw",
                                       default=base.min_avg_turnover_krw),
        rvol_prefilter_min=_as_float(raw.get("rvol_prefilter_min"),
                                     name="universe.scanner.rvol_prefilter_min",
                                     default=base.rvol_prefilter_min),
        min_volume=_as_int(raw.get("min_volume"), name="universe.scanner.min_volume",
                           default=base.min_volume),
        min_history_days=_as_int(raw.get("min_history_days"),
                                 name="universe.scanner.min_history_days",
                                 default=base.min_history_days),
        div_cls_code=str(raw.get("div_cls_code", base.div_cls_code)).strip(),
        trgt_exls_code=str(raw.get("trgt_exls_code", base.trgt_exls_code)).strip(),
        exclude_names=_str_list(raw.get("exclude_names"),
                                name="universe.scanner.exclude_names",
                                default=base.exclude_names),
        exclude_codes=_str_list(raw.get("exclude_codes"),
                                name="universe.scanner.exclude_codes",
                                default=base.exclude_codes),
        exclude_code_prefixes=_str_list(raw.get("exclude_code_prefixes"),
                                        name="universe.scanner.exclude_code_prefixes",
                                        default=base.exclude_code_prefixes),
        exclude_preferred_suffixes=_str_list(raw.get("exclude_preferred_suffixes"),
                                             name="universe.scanner.exclude_preferred_suffixes",
                                             default=base.exclude_preferred_suffixes),
        cache_dir=str(raw.get("cache_dir", base.cache_dir)).strip(),
        scan_start=str(raw.get("scan_start", base.scan_start)).strip(),
        scan_end=str(raw.get("scan_end", base.scan_end)).strip(),
        watch_file_ttl_min=_as_int(raw.get("watch_file_ttl_min"),
                                   name="universe.scanner.watch_file_ttl_min",
                                   default=base.watch_file_ttl_min),
        min_turnover_time_weighted=_as_bool(raw.get("min_turnover_time_weighted"),
                                            name="universe.scanner.min_turnover_time_weighted",
                                            default=base.min_turnover_time_weighted),
        min_turnover_floor_krw=_as_float(raw.get("min_turnover_floor_krw"),
                                         name="universe.scanner.min_turnover_floor_krw",
                                         default=base.min_turnover_floor_krw),
        max_gap_pct=_as_float(raw.get("max_gap_pct"),
                              name="universe.scanner.max_gap_pct", default=base.max_gap_pct),
    )
    rank_sort = raw.get("rank_sort")
    if rank_sort is not None:
        if not isinstance(rank_sort, Mapping):
            raise ConfigError("universe.scanner.rank_sort 는 객체여야 합니다.")
        extra = set(rank_sort) - {"volume", "fluctuation"}
        if extra:
            raise ConfigError("universe.scanner.rank_sort 에 알 수 없는 키가 있습니다: "
                              + ", ".join(sorted(extra)))
        if "volume" in rank_sort:
            scanner.rank_sort_volume = str(rank_sort["volume"]).strip()
        if "fluctuation" in rank_sort:
            scanner.rank_sort_fluctuation = str(rank_sort["fluctuation"]).strip()
    # 중복 제거(순서 유지)
    scanner.sources = list(dict.fromkeys(scanner.sources))
    scanner.market_codes = list(dict.fromkeys(scanner.market_codes))
    scanner.extra_volume_sorts = list(dict.fromkeys(scanner.extra_volume_sorts))
    return scanner


def _parse_universe(raw: Any) -> UniverseConfig:
    base = UniverseConfig()
    if raw is None:
        return base
    if not isinstance(raw, Mapping):
        raise ConfigError("universe 는 객체여야 합니다.")
    unknown = set(raw) - {"mode", "static_symbols", "fixed_watch_symbols", "scanner"}
    if unknown:
        raise ConfigError(f"universe 에 알 수 없는 키가 있습니다: {', '.join(sorted(unknown))}")
    mode = str(raw.get("mode", base.mode)).strip().lower()
    if mode not in SCANNER_MODES:
        raise ConfigError(f"universe.mode 는 {' 또는 '.join(SCANNER_MODES)} 여야 합니다: {mode!r}")
    static_symbols = [str(code).strip() for code in _str_list(
        raw.get("static_symbols"), name="universe.static_symbols", default=base.static_symbols)]
    fixed_watch = [str(code).strip() for code in _str_list(
        raw.get("fixed_watch_symbols"), name="universe.fixed_watch_symbols",
        default=base.fixed_watch_symbols)]
    return UniverseConfig(mode=mode, static_symbols=list(dict.fromkeys(static_symbols)),
                          fixed_watch_symbols=list(dict.fromkeys(fixed_watch)),
                          scanner=_parse_scanner(raw.get("scanner")))


def _parse_api(raw: Any) -> ApiConfig:
    base = ApiConfig()
    if raw is None:
        return base
    if not isinstance(raw, Mapping):
        raise ConfigError("api 는 객체여야 합니다.")
    allowed = {"profile", "rate_per_sec", "burst", "min_spacing_ms", "max_retries",
               "backoff_cap_s", "cooldown_s", "watch_rate_per_sec", "scan_rate_per_sec",
               "cooldown_file", "automation_rate_per_sec", "automation_burst",
               "reserve_rate_per_sec"}
    unknown = set(raw) - allowed
    if unknown:
        raise ConfigError(f"api 에 알 수 없는 키가 있습니다: {', '.join(sorted(unknown))}")
    profile = str(raw.get("profile", base.profile)).strip().lower()
    if profile not in API_RATE_PROFILES:
        raise ConfigError(f"api.profile 은 {'·'.join(API_RATE_PROFILES)} 중 하나여야 합니다: {profile!r}")
    profile_rate, profile_burst = API_RATE_PROFILES[profile]
    rate = _as_float(raw.get("rate_per_sec"), name="api.rate_per_sec", default=profile_rate)
    # 프로파일이 정해지면 감시 2/3 · 스캔 1/3 로 나눠 예약한다(기본 live_share 6/s → 4/s·2/s).
    # 명시한 watch/scan 값이 있으면 그쪽이 우선한다.
    watch_default = round(rate * 0.75, 3)
    scan_default = round(rate - watch_default, 3)
    return ApiConfig(
        profile=profile,
        rate_per_sec=rate,
        burst=_as_int(raw.get("burst"), name="api.burst", default=profile_burst),
        min_spacing_ms=_as_int(raw.get("min_spacing_ms"), name="api.min_spacing_ms",
                               default=base.min_spacing_ms),
        max_retries=_as_int(raw.get("max_retries"), name="api.max_retries",
                            default=base.max_retries),
        backoff_cap_s=_as_float(raw.get("backoff_cap_s"), name="api.backoff_cap_s",
                                default=base.backoff_cap_s),
        cooldown_s=_as_float(raw.get("cooldown_s"), name="api.cooldown_s",
                             default=base.cooldown_s),
        watch_rate_per_sec=_as_float(raw.get("watch_rate_per_sec"),
                                     name="api.watch_rate_per_sec", default=watch_default),
        scan_rate_per_sec=_as_float(raw.get("scan_rate_per_sec"),
                                    name="api.scan_rate_per_sec", default=scan_default),
        cooldown_file=str(raw.get("cooldown_file", base.cooldown_file)).strip(),
        automation_rate_per_sec=_as_float(raw.get("automation_rate_per_sec"),
                                          name="api.automation_rate_per_sec",
                                          default=base.automation_rate_per_sec),
        automation_burst=_as_int(raw.get("automation_burst"), name="api.automation_burst",
                                 default=base.automation_burst),
        reserve_rate_per_sec=_as_float(raw.get("reserve_rate_per_sec"),
                                       name="api.reserve_rate_per_sec",
                                       default=base.reserve_rate_per_sec),
    )


def _validate_universe(universe: UniverseConfig) -> None:
    if universe.mode not in SCANNER_MODES:
        raise ConfigError(f"universe.mode 가 알 수 없습니다: {universe.mode!r}")
    if not universe.static_symbols:
        raise ConfigError("universe.static_symbols 는 비어 있을 수 없습니다.")
    outside = [code for code in universe.static_symbols if code not in SYMBOLS]
    if outside:
        raise ConfigError(
            f"universe.static_symbols 에 화이트리스트 밖 종목이 있습니다: {', '.join(outside)} — "
            "정적 화이트리스트는 468530·445680 밖으로 늘릴 수 없습니다(동적 종목은 scanner 모드의 "
            "당일 감시목록으로만)."
        )
    bad_fixed = [code for code in universe.fixed_watch_symbols if code not in FIXED_WATCH_SYMBOLS]
    if bad_fixed:
        raise ConfigError(
            f"universe.fixed_watch_symbols 에 고정 감시 허용 목록 밖 종목이 있습니다: "
            f"{', '.join(bad_fixed)} — 허용: {', '.join(f'{c}({n})' for c, n in FIXED_WATCH_SYMBOLS.items())}"
            " (그 밖의 종목은 scanner 모드의 당일 감시목록으로만)."
        )
    scanner = universe.scanner
    if not scanner.sources:
        raise ConfigError("universe.scanner.sources 는 비어 있을 수 없습니다.")
    bad_sources = [name for name in scanner.sources if name not in SCANNER_SOURCES]
    if bad_sources:
        raise ConfigError(f"universe.scanner.sources 에 알 수 없는 소스가 있습니다: "
                          f"{', '.join(bad_sources)} — 허용: {', '.join(SCANNER_SOURCES)}")
    if scanner.volume_power and "value_rank" not in scanner.sources:
        # 체결강도 단독도 가능하지만 보통 거래대금·등락률과 함께 쓴다 — 막지 않고 통과.
        pass
    for sort in scanner.extra_volume_sorts:
        if not sort.isdigit():
            raise ConfigError(f"universe.scanner.extra_volume_sorts 값이 숫자가 아닙니다: {sort!r}")
    if scanner.volume_power or scanner.extra_volume_sorts:
        if "value_rank" not in scanner.sources:
            raise ConfigError("extra_volume_sorts·volume_power 는 sources 에 value_rank 가 "
                              "있을 때만 의미가 있습니다.")
    if not scanner.market_codes:
        raise ConfigError("universe.scanner.market_codes 는 비어 있을 수 없습니다.")
    for code in scanner.market_codes:
        if not code.isdigit() or not 1 <= len(code) <= 4:
            raise ConfigError(f"universe.scanner.market_codes 값이 시장 코드 형식이 아닙니다: {code!r}")
    if scanner.scan_interval_sec < 10:
        raise ConfigError("universe.scanner.scan_interval_sec 는 10초 이상이어야 합니다.")
    if scanner.filter_interval_sec < 1:
        raise ConfigError("universe.scanner.filter_interval_sec 는 1초 이상이어야 합니다.")
    if not 1 <= scanner.top_n <= HARD_WATCH_TOP_N:
        raise ConfigError(f"universe.scanner.top_n 은 1~{HARD_WATCH_TOP_N} 이어야 합니다 "
                          f"(기본 5, 호출량 보호 상한 {HARD_WATCH_TOP_N}).")
    if not 1 <= scanner.s1_candidate_cap <= HARD_S1_CANDIDATE_CAP:
        raise ConfigError(f"universe.scanner.s1_candidate_cap 은 1~{HARD_S1_CANDIDATE_CAP} 이어야 합니다.")
    if not 0 <= scanner.watch_ttl_min <= 120:
        raise ConfigError("universe.scanner.watch_ttl_min 은 0~120 분이어야 합니다.")
    if not 0.0 <= scanner.min_change_pct < scanner.max_change_pct <= 30.0:
        raise ConfigError("universe.scanner.min_change_pct < max_change_pct (0~30%) 여야 합니다.")
    if not 0 < scanner.min_price < scanner.max_price:
        raise ConfigError("universe.scanner.min_price < max_price (양수) 여야 합니다.")
    if scanner.min_turnover_krw < 0 or scanner.min_avg_turnover_krw < 0:
        raise ConfigError("universe.scanner 유동성 하한은 0 이상이어야 합니다.")
    if not 0 < scanner.rvol_prefilter_min <= 100:
        raise ConfigError("universe.scanner.rvol_prefilter_min 은 0보다 크고 100 이하여야 합니다.")
    if scanner.min_volume < 0:
        raise ConfigError("universe.scanner.min_volume 은 0 이상이어야 합니다.")
    if not 0 <= scanner.min_history_days <= 250:
        raise ConfigError("universe.scanner.min_history_days 는 0~250 이어야 합니다.")
    if not scanner.div_cls_code:
        raise ConfigError("universe.scanner.div_cls_code 는 빈 값일 수 없습니다.")
    if not scanner.trgt_exls_code or not scanner.trgt_exls_code.isdigit():
        raise ConfigError("universe.scanner.trgt_exls_code 는 숫자 문자열이어야 합니다"
                          "(자릿수는 실호출로 확인 — 6자리·10자리·12자리 주장 공존).")
    for i, name in enumerate(scanner.exclude_names):
        if not name.strip():
            raise ConfigError(f"universe.scanner.exclude_names[{i}] 가 빈 값입니다.")
    for code in scanner.exclude_codes:
        if not (len(code) == 6 and code.isdigit()):
            raise ConfigError(f"universe.scanner.exclude_codes 값은 6자리 종목코드여야 합니다: {code!r}")
    for prefix in scanner.exclude_code_prefixes:
        if not prefix.isdigit():
            raise ConfigError(f"universe.scanner.exclude_code_prefixes 값이 숫자가 아닙니다: {prefix!r}")
    for suffix in scanner.exclude_preferred_suffixes:
        if not suffix.isdigit():
            raise ConfigError(f"universe.scanner.exclude_preferred_suffixes 값이 숫자가 아닙니다: {suffix!r}")
    if not scanner.cache_dir:
        raise ConfigError("universe.scanner.cache_dir 는 빈 값일 수 없습니다.")
    if not 1 <= scanner.watch_file_ttl_min <= 600:
        raise ConfigError("universe.scanner.watch_file_ttl_min 은 1~600 분이어야 합니다.")
    if scanner.min_turnover_floor_krw < 0:
        raise ConfigError("universe.scanner.min_turnover_floor_krw 는 0 이상이어야 합니다.")
    if not 0.0 <= scanner.max_gap_pct <= 30.0:
        raise ConfigError("universe.scanner.max_gap_pct 는 0~30(%) 이어야 합니다(0=끔).")


def _validate_api(api: ApiConfig) -> None:
    if api.profile not in API_RATE_PROFILES:
        raise ConfigError(f"api.profile 이 알 수 없습니다: {api.profile!r}")
    if not 0 < api.rate_per_sec <= HARD_MAX_RATE_PER_SEC:
        raise ConfigError(f"api.rate_per_sec 는 0보다 크고 {HARD_MAX_RATE_PER_SEC:g} 이하여야 합니다 "
                          "(KIS 실전 공지 18건/초 상한).")
    if not 1 <= api.burst <= 5:
        raise ConfigError("api.burst 는 1~5 이어야 합니다.")
    if not HARD_MIN_SPACING_MS <= api.min_spacing_ms <= 5_000:
        raise ConfigError(f"api.min_spacing_ms 는 {HARD_MIN_SPACING_MS}~5000 이어야 합니다 "
                          "(KIS 권고 100~150ms).")
    if not 0 <= api.max_retries <= 5:
        raise ConfigError("api.max_retries 는 0~5 이어야 합니다.")
    if not 0.5 <= api.backoff_cap_s <= 30.0:
        raise ConfigError("api.backoff_cap_s 는 0.5~30 초여야 합니다.")
    if not 0.0 <= api.cooldown_s <= 10.0:
        raise ConfigError("api.cooldown_s 는 0~10 초여야 합니다.")
    if not 0 < api.watch_rate_per_sec <= HARD_MAX_RATE_PER_SEC:
        raise ConfigError("api.watch_rate_per_sec 는 0보다 크고 상한 이하여야 합니다.")
    if not 0 < api.scan_rate_per_sec <= HARD_MAX_RATE_PER_SEC:
        raise ConfigError("api.scan_rate_per_sec 는 0보다 크고 상한 이하여야 합니다.")
    if api.watch_rate_per_sec + api.scan_rate_per_sec > api.rate_per_sec + 1e-9:
        raise ConfigError(
            f"api.watch_rate_per_sec({api.watch_rate_per_sec:g}) + "
            f"api.scan_rate_per_sec({api.scan_rate_per_sec:g}) 가 "
            f"api.rate_per_sec({api.rate_per_sec:g}) 를 넘습니다 — 감시·스캔 버킷 합은 "
            "전체 유량 한도 이하여야 합니다.")
    if not api.cooldown_file:
        raise ConfigError("api.cooldown_file 은 빈 값일 수 없습니다.")
    if not 0 < api.automation_rate_per_sec <= HARD_MAX_RATE_PER_SEC:
        raise ConfigError("api.automation_rate_per_sec 는 0보다 크고 18 이하여야 합니다.")
    if not 1 <= api.automation_burst <= 5:
        raise ConfigError("api.automation_burst 는 1~5 이어야 합니다.")
    if not 0 <= api.reserve_rate_per_sec < api.automation_rate_per_sec:
        raise ConfigError("api.reserve_rate_per_sec 는 0 이상이고 자동화 전체 한도 미만이어야 합니다.")
    if api.rate_per_sec > api.automation_rate_per_sec - api.reserve_rate_per_sec + 1e-9:
        raise ConfigError(
            f"api.rate_per_sec({api.rate_per_sec:g}) 가 자동화 전체 "
            f"{api.automation_rate_per_sec:g}/s − 예비 {api.reserve_rate_per_sec:g}/s 를 넘습니다.")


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
            if "swing_exposure_strict" in raw:
                cfg.swing_exposure_strict = _as_bool(raw.get("swing_exposure_strict"),
                                                     name="swing_exposure_strict",
                                                     default=cfg.swing_exposure_strict)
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
            cfg.universe = _parse_universe(raw.get("universe"))
            cfg.api = _parse_api(raw.get("api"))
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
    cfg.universe.scanner.scan_start = _as_hhmm(cfg.universe.scanner.scan_start,
                                               name="universe.scanner.scan_start", default="09:05")
    cfg.universe.scanner.scan_end = _as_hhmm(cfg.universe.scanner.scan_end,
                                             name="universe.scanner.scan_end", default="15:20")

    _validate_entry(cfg.entry)
    _validate_chase(cfg.chase)
    _validate_exit(cfg.exit)
    _validate_limits(cfg.limits)
    _validate_orders(cfg.orders)
    _validate_gates(cfg.gates)
    _validate_universe(cfg.universe)
    _validate_api(cfg.api)
    if cfg.universe.mode == "scanner" and cfg.api.rate_per_sec > HARD_SCANNER_RATE_PER_SEC + 1e-9:
        raise ConfigError(
            f"api.rate_per_sec({cfg.api.rate_per_sec:g}) 이 스캐너 자체 상한 "
            f"{HARD_SCANNER_RATE_PER_SEC:g}/s 를 넘습니다 — 스캔·감시 합은 4/s(초기) 또는 "
            "8/s(4주 무오류 후) 이하여야 합니다(PR #43).")
    if cfg.universe.scanner.scan_start >= cfg.universe.scanner.scan_end:
        raise ConfigError("universe.scanner.scan_start 는 scan_end 보다 이른 시각이어야 합니다.")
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
    if "INTRADAY_SHARED_LOCK_DIR" in environ:
        value = str(environ["INTRADAY_SHARED_LOCK_DIR"]).strip()
        if value:
            cfg.shared_lock_dir = value
    if "INTRADAY_SWING_EXPOSURE_STRICT" in environ:
        # 단조 강화만 허용한다 — env 의 false/0 이 설정 파일·기본값의 true 를 하향 완화하지 못한다.
        env_strict = _as_bool(environ.get("INTRADAY_SWING_EXPOSURE_STRICT"),
                              name="INTRADAY_SWING_EXPOSURE_STRICT",
                              default=cfg.swing_exposure_strict)
        cfg.swing_exposure_strict = bool(cfg.swing_exposure_strict or env_strict)
    return cfg
