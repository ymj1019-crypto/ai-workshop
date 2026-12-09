"""설정 로딩.

비밀값(APP KEY/SECRET/계좌번호)은 저장소에 두지 않는다. 환경변수 또는 저장소 밖
.env 파일에서만 읽는다.

환경 모드
  KIS_ENV=paper  → 모의투자 도메인(openapivts) + 모의 TR
  KIS_ENV=live   → 실전 도메인. 주문 전송은 **2중 잠금**을 함께 켜야만 열린다.
                   ALLOW_LIVE=true (env 전용) + DRY_RUN=false + --send,
                   그리고 총 매수 소요가 원화 상한(기본 1,000,000원) 이내여야 한다.
                   자세한 계산·차단은 usdm/guard.py.

실전 금액 설정
  ALLOW_LIVE          true/1/yes 만 참. **env 로만** 켜진다(config.json 값은 무시 = 안전한 쪽).
  MAX_LIVE_ORDER_KRW  원화 상한(기본·절대 상한 1,000,000원). 낮추는 것만 가능.
  USD_KRW_RATE        원화 환산 환율. 없거나 이상하면 보수적 기본 1,450원/달러.

신호 티커
  기본 signal_universe는 실행 티커와 같은 SPYM/QQQM이다(점점 5년 백테스트 기준).
  SPY/QQQ 같은 지수 ETF 가격으로 신호를 내고 싶으면 config.json에서
  {"strategy": {"signal_universe": ["QQQ", "SPY"]}} 로 바꾸면 된다(주문은 alias가 SPYM/QQQM으로 바꿔 준다).
"""
from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


# 실전 주문 잠금·금액 상한 — 코드에 박은 값. 설정으로 올릴 수 없다.
HARD_MAX_LIVE_ORDER_KRW = 1_000_000      # 절대 상한(원)
DEFAULT_USD_KRW_RATE = 1450.0            # 보수적 기본 환율(원/달러)
USD_KRW_SANE_RANGE = (500.0, 5000.0)     # 이 밖의 환율은 오설정으로 본다
ALLOW_LIVE_VALUES = ("true", "1", "yes")


DEFAULT_CONFIG: dict[str, Any] = {
    "mode": "paper",
    "dry_run": True,
    "strategy": {
        # A 65/35 (무극이 설계 §7.2·§7.3)
        "risk_ratio": 0.65,
        "band": 0.05,
        "lookback_sessions": 252,
        # 신호 티커 기본값은 실제 주문 티커와 같게 둔다(점점 5년 백테스트 기준).
        # 지수 가격으로 판단하려면 ["QQQ", "SPY"] 로 바꾼다(주문은 alias로 SPYM/QQQM).
        "signal_universe": ["QQQM", "SPYM"],
        "defensive": "IEF",
        "buffer": "SGOV",
        "execution_alias": {
            "SPY": "SPYM",
            "QQQ": "QQQM",
            "IEF": "IEF",
            "SGOV": "SGOV",
            "BIL": "BIL",
        },
    },
    "orders": {
        "ord_dvsn": "00",            # 모의투자 지정가 전용
        "price_cushion": 0.005,       # 지정가 여유폭 (매수 +0.5%, 매도 -0.5%)
        "ticket_usd": 700.0,          # 설계 §7.6 1회 주문 티켓
        "split_tickets": True,        # 같은 종가 분할 가정
        "exchange": {
            # 주문용 거래소 코드는 시세 코드(NAS/NYS/AMS)와 다르다.
            # SPY·SPYM은 NYSE Arca 상장 → KIS 주문 코드 매핑은 첫 주문에서 확인 필요.
            "SPY": "AMEX",
            "SPYM": "AMEX",
            "QQQ": "NASD",
            "QQQM": "NASD",
            "IEF": "NASD",
            "SGOV": "NYSE",
            "BIL": "AMEX",
        },
    },
    "quote_exchange": {
        # 일봉·현재가 조회용 시세 코드(주문용과 다르다). SPY·SPYM은 NYSE Arca → AMS.
        "SPY": "AMS",
        "SPYM": "AMS",
        "QQQ": "NAS",
        "QQQM": "NAS",
        "IEF": "NAS",
        "SGOV": "NYS",
        "BIL": "AMS",
    },
    "fees": {
        "commission": 0.0025,        # 미국주식 온라인 위탁 0.25% (매수·매도 각각)
        "sec_fee_sell": 0.0000206,   # SEC Section 31, 매도만 ($20.60/백만 달러)
        "taf_per_share_sell": 0.0,   # 2026-10-01~12-31 한시 0원, 2027-01-01 재개($0.000195/주)
    },
    "min_drift_usd": 25.0,           # 이보다 작은 달러 차이는 주문하지 않는다(1주 오차 흡수)
    "nav_usd_override": None,
    "max_live_order_krw": HARD_MAX_LIVE_ORDER_KRW,   # 실전 1회 실행 매수 소요 원화 상한
    "usd_krw_rate": DEFAULT_USD_KRW_RATE,            # 원화 환산 환율
}


def deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def parse_allow_live(value: object) -> bool:
    """ALLOW_LIVE 해석 — true/1/yes 만 참. 미설정·그 외 값은 모두 거짓(차단)."""
    return str("" if value is None else value).strip().lower() in ALLOW_LIVE_VALUES


def parse_krw_amount(value: object, *, default: float = HARD_MAX_LIVE_ORDER_KRW,
                     ceiling: float = HARD_MAX_LIVE_ORDER_KRW) -> float:
    """원화 상한 해석 — 숫자가 아니거나 0 이하면 기본값, 코드 상한을 넘으면 상한으로 자른다."""
    try:
        v = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(v) or v <= 0:
        return float(default)
    return min(v, float(ceiling))


def parse_usd_krw_rate(value: object, *, default: float = DEFAULT_USD_KRW_RATE) -> float:
    """환율 해석 — 없거나 상식 범위(500~5,000원/달러) 밖이면 보수적 기본값을 쓴다.

    상한 계산에서 환율을 작게 잡으면 같은 달러가 더 적은 원화로 계산되어 상한이 풀린다.
    그래서 읽지 못한 값은 낮은 쪽이 아니라 기본값(1,450)으로 되돌린다.
    """
    try:
        v = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return float(default)
    lo, hi = USD_KRW_SANE_RANGE
    if not math.isfinite(v) or not (lo <= v <= hi):
        return float(default)
    return v


def _num(value: object) -> float | None:
    try:
        v = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


@dataclass
class Account:
    app_key: str = ""
    app_secret: str = ""
    cano: str = ""
    acnt_prdt_cd: str = "01"

    @property
    def masked(self) -> str:
        tail = self.cano[-2:] if self.cano else "??"
        return f"****{tail}-{self.acnt_prdt_cd}"


@dataclass
class Config:
    raw: dict = field(default_factory=lambda: dict(DEFAULT_CONFIG))
    env: str = "paper"          # paper | live
    account: Account = field(default_factory=Account)
    path: str | None = None
    notes: list[str] = field(default_factory=list)   # 설정값 보정 안내(실행 로그용)

    # 편의 접근자 ------------------------------------------------------------
    @property
    def dry_run(self) -> bool:
        return bool(self.raw.get("dry_run", True))

    @property
    def mode(self) -> str:
        return str(self.raw.get("mode", "paper"))

    @property
    def strategy(self) -> dict:
        return self.raw["strategy"]

    @property
    def orders(self) -> dict:
        return self.raw["orders"]

    @property
    def fees(self) -> dict:
        return self.raw["fees"]

    @property
    def allow_live(self) -> bool:
        """실전 전송 허용 스위치. env ALLOW_LIVE 로만 켜진다(load_config 참조)."""
        return parse_allow_live(self.raw.get("allow_live"))

    @property
    def max_live_order_krw(self) -> float:
        """실전 1회 실행의 매수 소요 원화 상한. 코드 상한(1,000,000원)을 넘지 않는다."""
        return parse_krw_amount(self.raw.get("max_live_order_krw"))

    @property
    def usd_krw_rate(self) -> float:
        """원화 환산 환율(원/달러). 이상값이면 보수적 기본값."""
        return parse_usd_krw_rate(self.raw.get("usd_krw_rate"))

    def exchange_of(self, ticker: str) -> str:
        return self.orders["exchange"].get(ticker, "NASD")

    def alias(self, ticker: str) -> str:
        return self.strategy["execution_alias"].get(ticker, ticker)


def load_config(path: str | os.PathLike | None = None, env: str | None = None) -> Config:
    """config.example.json 과 같은 형식의 파일을 읽고 기본값과 병합한다."""
    raw = json.loads(json.dumps(DEFAULT_CONFIG))  # deep copy
    cfg_path = Path(path) if path else None
    if cfg_path and cfg_path.exists():
        raw = deep_merge(raw, json.loads(cfg_path.read_text(encoding="utf-8")))

    mode = env or os.environ.get("KIS_ENV") or raw.get("mode", "paper")
    if mode not in ("paper", "live"):
        raise ValueError(f"KIS_ENV는 paper 또는 live 여야 합니다: {mode!r}")
    raw["mode"] = mode

    acct = Account(
        app_key=os.environ.get("KIS_APP_KEY", ""),
        app_secret=os.environ.get("KIS_APP_SECRET", ""),
        cano=os.environ.get("KIS_CANO", ""),
        acnt_prdt_cd=os.environ.get("KIS_ACNT_PRDT_CD", "01"),
    )
    if os.environ.get("KIS_NAV_USD"):
        raw["nav_usd_override"] = float(os.environ["KIS_NAV_USD"])
    if os.environ.get("DRY_RUN"):
        raw["dry_run"] = os.environ["DRY_RUN"].strip().lower() not in ("0", "false", "no")

    # 실전 잠금 스위치는 env 전용이다. config.json 의 allow_live 는 믿지 않는다(파일 복사로 열리지 않게).
    raw["allow_live"] = parse_allow_live(os.environ.get("ALLOW_LIVE"))
    notes: list[str] = []

    given_cap = os.environ.get("MAX_LIVE_ORDER_KRW")
    if given_cap is not None:
        # 읽지 못한 env 값이 설정 파일의 더 낮은 상한을 되레 올리지 않게, 현재 값을 기본으로 쓴다.
        cap = parse_krw_amount(given_cap, default=parse_krw_amount(raw.get("max_live_order_krw")))
        raw["max_live_order_krw"] = cap
        given_num = _num(given_cap)
        if given_num is None or given_num <= 0:
            notes.append(f"MAX_LIVE_ORDER_KRW={given_cap!r} 를 읽지 못해 {cap:,.0f}원 상한을 씁니다.")
        elif given_num > HARD_MAX_LIVE_ORDER_KRW:
            notes.append(f"MAX_LIVE_ORDER_KRW={given_num:,.0f}원은 코드 상한을 넘어 "
                         f"{cap:,.0f}원으로 제한했습니다.")

    given_rate = os.environ.get("USD_KRW_RATE")
    if given_rate is not None:
        rate = parse_usd_krw_rate(given_rate, default=parse_usd_krw_rate(raw.get("usd_krw_rate")))
        raw["usd_krw_rate"] = rate
        given_num = _num(given_rate)
        lo, hi = USD_KRW_SANE_RANGE
        if given_num is None or not (lo <= given_num <= hi):
            notes.append(f"USD_KRW_RATE={given_rate!r} 가 상식 범위({lo:,.0f}~{hi:,.0f})를 벗어나 "
                         f"보수적 기본 {rate:,.2f}원/달러로 계산합니다.")

    return Config(raw=raw, env=mode, account=acct, path=str(cfg_path) if cfg_path else None,
                  notes=notes)
