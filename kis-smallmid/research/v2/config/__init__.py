"""Parameter registry and hard validation.

Design rule taken from the v1 audit: a research engine must fail loudly on a
parameter outside its allowed range. v1 accepted ``--base``/``run(**kw)`` values
without a range check and silently clamped inside ``min()``/``max()`` chains,
which made "the stress mode never triggers" invisible.

``SPEC`` is the single source of truth. ``Config.from_dict`` refuses any key it
does not know and any value outside ``lo..hi`` (or the ``choices`` tuple).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

from ..errors import ConfigError

N = "num"      # int or float
I = "int"
S = "str"
B = "bool"
L = "list"

# key: (kind, default, lo, hi, unit, description)
SPEC: Dict[str, Tuple[Any, ...]] = {
    # ---- universe (U_*) -------------------------------------------------
    "U_MCAP_MIN": (N, 150_000_000_000, 100_000_000_000, 300_000_000_000, "KRW", "시총 하한"),
    "U_MCAP_MAX": (N, 2_000_000_000_000, 1_000_000_000_000, 3_000_000_000_000, "KRW", "시총 상한"),
    "U_ADV20_MIN": (N, 3_000_000_000, 1_000_000_000, 5_000_000_000, "KRW", "ADV20 하한"),
    "U_ADV20_MAX": (N, 50_000_000_000, 30_000_000_000, 100_000_000_000, "KRW", "ADV20 상한"),
    "U_PRICE_MIN": (N, 2_000, 1_000, 5_000, "KRW", "주가 하한"),
    "U_PRICE_MAX": (N, 200_000, 100_000, 300_000, "KRW", "주가 상한"),
    "U_LISTED_DAYS_MIN": (I, 60, 40, 120, "sessions", "상장 경과 거래일"),
    "U_ORDER_ADV_CAP": (N, 0.005, 0.003, 0.010, "ADV20 대비", "1회 주문 정책 상한"),
    "U_MIN_UNIVERSE": (I, 20, 10, 40, "codes", "유니버스 최소 크기"),
    "U_V3_OVERLAP_MAX": (N, 0.30, 0.20, 0.40, "ratio", "v3 상위60 교집합 상한"),
    "U_ALLOW_ETC": (B, False, None, None, "-", "태그 없는 종목 허용"),
    "U_SECTOR_BUCKETS": (L, ["SEC", "SFT", "PRT", "PWR"], None, None, "-", "필수 태그 버킷"),
    # ---- regime (M_*) ---------------------------------------------------
    "M_MA_LEN": (I, 60, 40, 120, "sessions", "지수 이평"),
    "M_HYST_DAYS": (I, 2, 1, 3, "sessions", "게이트 히스테리시스"),
    "M_EXIT_ON_BREAK": (B, False, None, None, "-", "게이트 이탈 시 전량 청산"),
    # ---- signals (S_*) --------------------------------------------------
    "S_PATTERNS_ON": (L, ["P1", "P2"], None, None, "-", "켜는 패턴"),
    "S_MA_FAST": (I, 5, 3, 10, "sessions", "단기 이평"),
    "S_MA_MID": (I, 20, 10, 30, "sessions", "중기 이평"),
    "S_MA_SLOW": (I, 60, 40, 120, "sessions", "장기 이평"),
    "S_VOL_MULT": (N, 1.3, 1.2, 1.5, "x", "P2 거래량 배수"),
    "S_P3_VOL_MULT": (N, 1.5, 1.3, 1.8, "x", "P3 거래량 배수"),
    "S_DAY_CHG_MAX": (N, 12.0, 10.0, 15.0, "%", "당일 등락 상한"),
    "S_CUM5_MAX": (N, 25.0, 20.0, 35.0, "%", "5일 누적 상승 상한"),
    "S_DEV20_MAX": (N, 30.0, 25.0, 45.0, "%", "MA20 이격 상한"),
    "S_RSI_MAX": (N, 78.0, 70.0, 85.0, "idx", "과매수 상한"),
    "S_VOL_SPIKE_MAX": (N, 8.0, 5.0, 12.0, "x", "거래량 폭증 상한"),
    "S_LIQ_RATIO_MIN": (N, 0.9, 0.7, 1.0, "x", "ADV20/60일중앙"),
    "S_AMOUNT_MIN": (N, 0.0, 0.0, 500_000_000_000, "KRW", "당일 거래대금 최소"),
    "S_AMOUNT_MULT": (N, 1.0, 1.0, 5.0, "x", "당일/ADV20 배수"),
    "S_ATR_MAX": (N, 1.0, 0.005, 1.0, "ratio", "ATR/종가 상한"),
    "S_BREAKOUT_WINDOW": (I, 20, 20, 250, "sessions", "돌파 기준 고가 창"),
    # ---- execution (E_*) ------------------------------------------------
    "E_GAP_UP_MAX": (N, 0.03, 0.01, 0.10, "ratio", "갭 상한"),
    "E_GAP_DOWN_MIN": (N, -0.03, -0.10, -0.01, "ratio", "갭 하한"),
    "E_PRICE_CAP_PREV": (N, 0.03, 0.01, 0.05, "ratio", "전일종가 대비 매수 상한"),
    "E_PRICE_CAP_OPEN": (N, 0.01, 0.005, 0.02, "ratio", "당일시가 대비 매수 상한"),
    "E_ENTRY_START": (S, "09:15", None, None, "HH:MM", "진입 개시"),
    "E_ENTRY_END": (S, "14:30", None, None, "HH:MM", "진입 마감"),
    "E_LIMIT_TICKS": (I, 2, 1, 2, "ticks", "지정가 틱"),
    "E_PARTICIPATION": (N, 0.5, 0.1, 1.0, "ADV20 대비", "부분체결 스트레스 참여율"),
    "E_ALLOW_SYNTHETIC_BOOK": (B, False, None, None, "-", "합성 호가 허용(결과에 표기)"),
    # ---- costs (B_*) ---------------------------------------------------
    "B_FEE": (N, 0.00015, 0.0001, 0.0003, "ratio", "편도 수수료"),
    "B_SLIP": (N, 0.0015, 0.001, 0.003, "ratio", "편도 슬리피지"),
    "B_TAX_BUMP": (N, 0.0, 0.0, 0.003, "ratio", "세율 스트레스 가산"),
    "B_TAX_MODE": (S, "yearly", None, None, "-", "yearly|spec"),
    "B_PARTIAL_STRESS": (B, False, None, None, "-", "0.5xADV 부분체결 스트레스"),
    # ---- risk (R_*) ----------------------------------------------------
    "R_RISK_PER_TRADE": (N, 0.01, 0.005, 0.015, "ratio", "건당 리스크"),
    "R_SIZE_MODE": (S, "risk", None, None, "-", "risk or E-16 fixed_pct"),
    "R_FIX_WEIGHT": (N, 0.12, 0.01, 0.20, "ratio", "E-16 target weight"),
    "R_POS_CAP": (N, 0.15, 0.10, 0.20, "ratio", "1회 주문 상한"),
    "R_MAX_POSITIONS": (I, 5, 4, 6, "codes", "동시 보유"),
    "R_SECTOR_MAX": (I, 2, 1, 2, "codes", "섹터당"),
    "R_CASH_MIN": (N, 0.25, 0.20, 0.35, "ratio", "현금 하한"),
    "R_DAILY_ENTRIES": (I, 2, 1, 3, "trades", "일 신규 진입"),
    "R_PORTFOLIO_HEAT_MAX": (N, 0.05, 0.04, 0.06, "ratio", "총 개방 리스크"),
    "R_DAILY_LOSS_STOP": (N, -0.020, -0.030, -0.010, "ratio", "일 손실 정지"),
    "R_WEEKLY_LOSS_STOP": (N, -0.040, -0.060, -0.030, "ratio", "주 손실 정지"),
    "R_STREAK_STOP": (I, 5, 4, 6, "losses", "연속 손실 정지"),
    "R_MDD_HARD": (N, -0.10, -0.15, -0.08, "ratio", "고점 대비 전면 정지"),
    "R_MDD_ENABLED": (B, True, None, None, "-", "MDD 전면 정지 사용(v1 잠금 대조군)"),
    "R_COOLDOWN_DAYS": (I, 0, 0, 5, "sessions", "연속손실 쿨다운"),
    # ---- exits (X_*) ---------------------------------------------------
    "X_SL_PCT": (N, 0.07, 0.025, 0.10, "ratio", "초기 손절"),
    "X_TP1_PCT": (N, 0.10, 0.05, 0.15, "ratio", "1차 익절"),
    "X_TP1_FRAC": (N, 0.5, 0.3, 0.5, "ratio", "1차 익절 수량"),
    "X_TRAIL_PCT": (N, 0.05, 0.02, 0.06, "ratio", "트레일링"),
    "X_TRAIL_START": (S, "after_tp1", None, None, "-", "after_tp1|always|off"),
    "X_MA_EXIT_LEN": (I, 20, 10, 30, "sessions", "추세 이탈 이평"),
    "X_MA_EXIT_DAYS": (I, 2, 1, 3, "sessions", "연속 이탈"),
    "X_TIME_DAYS": (I, 20, 5, 40, "sessions", "시간청산"),
    # ---- backtest (B_) -------------------------------------------------
    "B_START": (S, "2021-12-01", None, None, "date", "평가 시작"),
    "B_END": (S, "2026-11-30", None, None, "date", "평가 종료"),
    "B_WARMUP": (I, 320, 60, 400, "sessions", "워밍업 세션"),
    "B_FILL_MODE": (S, "next_open", None, None, "-", "next_open|next_close|min_1|min_5|book_shadow"),
    "B_SEED": (I, 42, 0, 2**31 - 1, "int", "결정론 시드"),
    "B_BASE": (N, 100_000_000, 1, 1e13, "KRW", "가상 원장 기준값(설정 주입)"),
    "B_MIN_TRADES": (I, 150, 100, 300, "trades", "표본 게이트"),
}

CHOICES = {
    "B_FILL_MODE": ("next_open", "next_close", "min_1", "min_5", "book_shadow"),
    "B_TAX_MODE": ("yearly", "spec"),
    "R_SIZE_MODE": ("risk", "fixed_pct"),
    "X_TRAIL_START": ("after_tp1", "always", "off"),
}


def _check_range(key: str, value: Any) -> Any:
    kind, _default, lo, hi, _unit, _desc = SPEC[key]
    if key in CHOICES:
        if value not in CHOICES[key]:
            raise ConfigError(f"{key}={value!r} not in {CHOICES[key]}")
        return value
    if kind is B:
        if not isinstance(value, bool):
            raise ConfigError(f"{key} must be bool, got {type(value).__name__}")
        return value
    if kind is L:
        if not isinstance(value, (list, tuple)):
            raise ConfigError(f"{key} must be a list")
        return list(value)
    if kind is S:
        if not isinstance(value, str):
            raise ConfigError(f"{key} must be str")
        return value
    if kind is I:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"{key} must be int, got {type(value).__name__}")
    else:  # N
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(f"{key} must be number, got {type(value).__name__}")
        value = float(value)
    if lo is not None and value < lo:
        raise ConfigError(f"{key}={value} below minimum {lo}")
    if hi is not None and value > hi:
        raise ConfigError(f"{key}={value} above maximum {hi}")
    return value


@dataclass(frozen=True)
class Config:
    """Immutable, validated parameter set."""

    values: Dict[str, Any]

    # -- construction ----------------------------------------------------
    @classmethod
    def default(cls, **overrides: Any) -> "Config":
        base = {k: v[1] for k, v in SPEC.items()}
        base.update(overrides)
        return cls.from_dict(base)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], *, strict: bool = True) -> "Config":
        unknown = set(data) - set(SPEC)
        if strict and unknown:
            raise ConfigError(f"unknown keys: {sorted(unknown)}")
        merged = {k: v[1] for k, v in SPEC.items()}
        merged.update({k: v for k, v in data.items() if k in SPEC})
        checked = {k: _check_range(k, v) for k, v in merged.items()}
        return cls(checked)

    @classmethod
    def from_json(cls, path: str | Path) -> "Config":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_dict(raw)

    @classmethod
    def overlay(cls, base: "Config", **overrides: Any) -> "Config":
        merged = dict(base.values)
        merged.update(overrides)
        return cls.from_dict(merged)

    # -- access ----------------------------------------------------------
    def __getitem__(self, key: str) -> Any:
        try:
            return self.values[key]
        except KeyError:
            raise ConfigError(f"unknown key {key}") from None

    def get(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)

    def as_dict(self) -> Dict[str, Any]:
        return dict(self.values)

    def subset(self, keys: Iterable[str]) -> Dict[str, Any]:
        return {k: self.values[k] for k in keys}

    def fingerprint(self) -> str:
        blob = json.dumps(self.values, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]

    def fill_mode(self) -> str:
        return self.values["B_FILL_MODE"]

    def to_json(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.values, indent=2, ensure_ascii=False), encoding="utf-8")
        return p


DEFAULT = Config.default()
