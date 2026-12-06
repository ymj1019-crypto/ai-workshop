"""설정 로딩.

비밀값(APP KEY/SECRET/계좌번호)은 저장소에 두지 않는다. 환경변수 또는 저장소 밖
.env 파일에서만 읽는다.

환경 모드
  KIS_ENV=paper  → 모의투자 도메인(openapivts) + 모의 TR
  KIS_ENV=live   → 실전 도메인. **이 초안은 실전 주문 전송을 코드에서 차단한다.**

신호 티커
  기본 signal_universe는 실행 티커와 같은 SPYM/QQQM이다(점점 5년 백테스트 기준).
  SPY/QQQ 같은 지수 ETF 가격으로 신호를 내고 싶으면 config.json에서
  {"strategy": {"signal_universe": ["QQQ", "SPY"]}} 로 바꾸면 된다(주문은 alias가 SPYM/QQQM으로 바꿔 준다).
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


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
}


def deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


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
    return Config(raw=raw, env=mode, account=acct, path=str(cfg_path) if cfg_path else None)
