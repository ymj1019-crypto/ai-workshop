"""
'주식 시세·가상추적' 미니앱 백엔드 (Flask).

하는 일
  1) 가상 포트폴리오(현금·보유 종목·평단·수량)를 JSON 파일 하나에 읽고 쓴다.
  2) 공개 시세를 조회해 프런트(미니앱)에 돌려준다.
  3) 포트폴리오 파일에 기록된 값만으로 세 트랙(미국 A 65/35 · 한국장 v3 섀도 ·
     프로티나 8종목)의 현재 상태를 계산해 함께 돌려준다.
  4) GET /api/load 는 피클이 첫 화면에 넣는 window.initialData 용이다(시각 필드 없음).
  5) Google Drive kis-bridge 폴더의 최신 섀도 로그(kr-shadow/`kr-shadow-YYYY-MM-DD.jsonl`,
     us-paper/)를 gog 읽기 전용 호출로 읽어 트랙 상태에 자동 반영한다(아래 'kis-bridge 동기화').

원칙
  - 실제 계좌·매매 코드를 읽지 않는다. 이 앱이 아는 것은 portfolio.json 과, 파일이
    없을 때 첫 화면을 채우는 시드(SEED_PORTFOLIO) 뿐이다.
  - 기록되지 않은 값은 지어내지 않고 null + source "unset" 으로 표시한다.
  - 시세는 소스가 준 값을 그대로 쓴다(임의 보정 없음). 실패는 실패로 알린다.

kis-bridge 동기화 (Google Drive)
  - 집 PC의 한국장 섀도 프로그램이 `kis-bridge/kr-shadow` 에 올리는 일별
    `kr-shadow-YYYY-MM-DD.jsonl`(한 줄에 한 이벤트)과 `kis-bridge/us-paper`
    폴더의 요약 파일을 `gog --readonly drive ls|download` 로 읽는다.
  - 한 번 동기화할 때 gog 호출은 최대 4회(폴더별 ls 1 + download 1)이고, 결과를
    DATA_DIR/kis_bridge_cache.json 에 남겨 TTL(기본 300초) 동안 재사용한다.
    같은 파일(file_id + modifiedTime)이면 다시 내려받지 않는다.
  - gog 실패·시간 초과는 예외를 밖으로 내보내지 않는다. 직전 캐시 → 시드 순으로
    응답하고 /api/load 는 항상 200 이다.
  - /api/load 에는 Drive 내용에서 나온 값만 넣는다. 동기화 시각·오류 같은
    매번 바뀌는 값은 캐시 파일과 /api/health 에만 남긴다.

시세 소스 (이조이 검증, 2026-12-07)
  - 국내 주식(6자리 숫자 코드): 네이버 polling API
    https://polling.finance.naver.com/api/realtime/domestic/stock/{코드},{코드}
    → datas[] 의 closePriceRaw / compareToPreviousClosePriceRaw /
      fluctuationsRatioRaw / marketStatus / stockName
  - 미국 ETF 등 티커: Yahoo Finance chart API
    https://query1.finance.yahoo.com/v8/finance/chart/{티커}?interval=1d&range=1d
    (User-Agent 필수, query1 이 막히면 query2 로 재시도)
    → chart.result[0].meta 의 regularMarketPrice / chartPreviousClose /
      regularMarketChangePercent
  - 코드 6자리 숫자는 네이버, 그 외는 Yahoo 로 라우팅한다(CompositeProvider).
  - 소스를 바꾸려면 QuoteProvider 를 상속한 클래스를 만들고
    build_quote_provider() 에서 그 클래스를 돌려주면 된다.
  - 키·토큰은 환경변수로만 받는다. 값은 코드/저장소에 쓰지 않는다.

환경변수 (이름만; 값은 커밋하지 않는다)
  PORT, HOST                     실행 포트/바인드 주소
  STOCK_TRACKER_DATA_DIR         포트폴리오 JSON 폴더 (기본: 현재 작업 디렉터리의 data/)
  STOCK_TRACKER_QUOTE_PROVIDER   auto(기본) | unconfigured | sample
  STOCK_TRACKER_QUOTE_TTL        시세 캐시 TTL 초 (기본 20)
  STOCK_TRACKER_QUOTE_TIMEOUT    시세 요청 타임아웃 초 (기본 4)
  STOCK_TRACKER_YAHOO_HOST       Yahoo 호스트 override (기본 query1 → query2)
  STOCK_TRACKER_QUOTE_API_KEY    다른 소스로 교체할 때 키를 담을 이름(예시)
  STOCK_TRACKER_KIS_BRIDGE       kis-bridge 동기화 on/off (기본 1, "0" 이면 끔)
  STOCK_TRACKER_KIS_SYNC_TTL     kis-bridge 캐시 TTL 초 (기본 300)
  STOCK_TRACKER_KIS_SYNC_RETRY   동기화 실패 뒤 재시도 최소 간격 초 (기본 60)
  STOCK_TRACKER_KIS_SYNC_BUDGET  한 요청에서 동기화에 쓸 최대 시간 초 (기본 7.5)
  STOCK_TRACKER_KIS_LS_TIMEOUT   gog drive ls 타임아웃 초 (기본 4)
  STOCK_TRACKER_KIS_DL_TIMEOUT   gog drive download 타임아웃 초 (기본 6)
  STOCK_TRACKER_GOG_BIN          gog 실행 파일 경로 (기본 PATH 의 gog)

실행
  pip install -r requirements.txt
  python app.py                    # http://127.0.0.1:5000
  PORT=8080 python app.py
  HOST=0.0.0.0 python app.py       # 같은 네트워크의 휴대폰에서 접속할 때
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, request, send_from_directory

# ---------------------------------------------------------------------------
# 기본 설정
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
# 피클 미니앱 백엔드는 요청마다 새로 시작되고 현재 작업 디렉터리가 곧 이 앱의
# 데이터 폴더다. 그래서 __file__ 옆이 아니라 os.getcwd() 아래 data/ 를 쓴다.
DATA_DIR = Path(os.environ.get("STOCK_TRACKER_DATA_DIR") or (Path.cwd() / "data")).resolve()
PORTFOLIO_FILE = DATA_DIR / "portfolio.json"

APP_NAME = "stock-tracker"
APP_VERSION = "0.4.0"
KST = timezone(timedelta(hours=9))

QUOTE_TTL_SECONDS = int(os.environ.get("STOCK_TRACKER_QUOTE_TTL", "20"))
QUOTE_TIMEOUT_SECONDS = float(os.environ.get("STOCK_TRACKER_QUOTE_TIMEOUT", "4"))
MAX_CODES_PER_REQUEST = 30
MAX_POSITIONS = 100
MAX_BODY_BYTES = 256 * 1024

CODE_RE = re.compile(r"^[0-9A-Za-z.\-]{1,12}$")
DOMESTIC_RE = re.compile(r"^[0-9]{6}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CURRENCIES = {"KRW", "USD"}

TRACK_IDS = ("us_a_65_35", "kr_v3_shadow", "protina_8")
TRACK_LABELS = {
    "us_a_65_35": "미국 A 65/35",
    "kr_v3_shadow": "한국장 v3 섀도",
    "protina_8": "프로티나 8종목",
}

# 전략 규칙에서 고정된 값(기록이 없을 때 규칙값으로 채우고 source "rule" 로 표시)
US_A_TARGET_RISKY = 0.65
US_A_TARGET_SAFE = 0.35
US_A_BAND_PP = 5.0
US_A_SAFE_ASSET = "SGOV"
KR_V3_STOP_PCT = -7.0
KR_V3_TAKE_PROFIT_PCT = 20.0
KR_V3_EXIT_DAYS = 60
PROTINA_EXIT_DAYS = 20

UA = "Mozilla/5.0 (compatible; stock-tracker-miniapp/0.4; +https://github.com/ymj1019-crypto/ai-workshop)"

# --- Google Drive kis-bridge (집 PC ↔ 오이 브리지) --------------------------
# 실제 계좌·주문과는 무관한 읽기 전용 파일 경로만 갖는다.
KIS_BRIDGE_ROOT_FOLDER = "1-TqJULDG5zB-5IswwdG4TDZl2Y4IzZvv"
KIS_BRIDGE_FOLDERS = {
    "kr_shadow": "1CTQ_QuUCk-MrGdd_khy7EGQlNJzVfcgB",
    "us_paper": "1-FtJQm4_pnid5ZvO4qS5l-FAtuldbjnb",
}
BRIDGE_SYNC_TTL_SECONDS = int(os.environ.get("STOCK_TRACKER_KIS_SYNC_TTL", "300"))
BRIDGE_RETRY_SECONDS = int(os.environ.get("STOCK_TRACKER_KIS_SYNC_RETRY", "60"))
BRIDGE_TIME_BUDGET_SECONDS = float(os.environ.get("STOCK_TRACKER_KIS_SYNC_BUDGET", "7.5"))
BRIDGE_LS_TIMEOUT_SECONDS = float(os.environ.get("STOCK_TRACKER_KIS_LS_TIMEOUT", "4"))
BRIDGE_DOWNLOAD_TIMEOUT_SECONDS = float(os.environ.get("STOCK_TRACKER_KIS_DL_TIMEOUT", "6"))
BRIDGE_MAX_FILE_BYTES = 4 * 1024 * 1024
BRIDGE_MAX_ROWS = 20000
GOG_BIN = os.environ.get("STOCK_TRACKER_GOG_BIN", "gog")
WORKSPACE_ROOT = Path(os.environ.get("STOCK_TRACKER_WORKSPACE_ROOT") or "/workspace")

log = logging.getLogger(APP_NAME)

# ---------------------------------------------------------------------------
# 첫 화면 시드 (2026-12-07 KST 기록)
#   portfolio.json 이 아직 없을 때만 이 값으로 화면을 채운다(파일로 저장하지 않는다).
#   실제 상황만 적는다: 미국 A 65/35는 모의 계좌·앱키 발급 전이라 보유 0,
#   국장 v3 섀도는 DRY_RUN=true 로 12/7 75회 스캔·실주문 0건, 프로티나 8종목은
#   모의·섀도 전용 관심종목이다. 기록되지 않은 값은 비워 둔다.
# ---------------------------------------------------------------------------

SEED_PORTFOLIO: dict[str, Any] = {
    "currency": "KRW",
    "cash": 0,
    "positions": [],
    "updated_at": "2026-12-07T15:35:00+09:00",
    "tracks": {
        "us_a_65_35": {
            "status": "ready",
            "selected_asset": "SPYM",
            "safe_asset": "SGOV",
            "signal_month": "2026-12",
            "target_risky_weight": 0.65,
            "target_safe_weight": 0.35,
            "band_pp": 5,
            "next_decision_date": "2026-12-31",
            "cash": 7500,
            "currency": "USD",
            "note": "12월 M12 신호 SPYM · 목표 65:35 · 모의계좌 발급 전",
        },
        "kr_v3_shadow": {
            "dry_run": True,
            "kill_switch_passed": True,
            "kill_switch_reason": "정상",
            "as_of": "2026-12-07T15:35:00+09:00",
            "signals": {
                "A": {"signal": "none", "no_entry_reason": "12/7 75회 스캔 · 진입 0 · 실주문 0건"},
                "B": {"signal": "none", "no_entry_reason": "12/7 75회 스캔 · 진입 0 · 실주문 0건"},
                "C": {"signal": "none", "no_entry_reason": "C_reference_regime_blocked"},
            },
        },
        "protina_8": {
            "mode": "shadow",
            "market": {"kosdaq_close": 707.27, "kosdaq_ma60": 761.8},
            "exit_days": 20,
            "watchlist": [
                {"code": "468530", "name": "프로티나", "market": "KOSDAQ", "close": 63400,
                 "atr14_pct": 10.43, "turnover_krw": 16300000000, "note": "기준 종목. 20일 거래대금 163억"},
                {"code": "950160", "name": "코오롱티슈진", "market": "KOSDAQ", "close": 12680,
                 "atr14_pct": 12.52, "turnover_krw": 11500000000, "note": "최고 변동성. 하한가 이력, 손절폭 22% 빈발"},
                {"code": "226950", "name": "올릭스", "market": "KOSDAQ", "close": 109700,
                 "atr14_pct": 9.94, "turnover_krw": 20200000000, "note": "ATR 9.94, 20일 거래대금 202억"},
                {"code": "310210", "name": "보로노이", "market": "KOSDAQ", "close": 150500,
                 "atr14_pct": 9.35, "turnover_krw": 13600000000, "note": "ATR 9.35, 20일 거래대금 136억"},
                {"code": "290650", "name": "셀리드", "market": "KOSDAQ", "close": 21600,
                 "atr14_pct": 8.91, "turnover_krw": 9800000000, "note": "유동성 경계(20일 98억). 슬리피지 재확인"},
                {"code": "141080", "name": "리가켐바이오", "market": "KOSDAQ", "close": 63600,
                 "atr14_pct": 8.3, "turnover_krw": 18800000000, "note": "ATR 8.30으로 손절폭이 좁은 편"},
                {"code": "298380", "name": "에이비엘바이오", "market": "KOSDAQ", "close": 44300,
                 "atr14_pct": 8.11, "turnover_krw": 20000000000, "note": "ATR 8.11로 규칙 하한 근접"},
                {"code": "086520", "name": "에코프로", "market": "KOSDAQ", "close": 70000,
                 "atr14_pct": 7.46, "turnover_krw": 54100000000, "note": "대형 유동성 대조군. ATR 8% 기준 미달"},
            ],
        },
    },
}
SEED_UPDATED_AT = SEED_PORTFOLIO["updated_at"]


# ---------------------------------------------------------------------------
# 작은 도구들
# ---------------------------------------------------------------------------


def iso_now() -> str:
    return datetime.now(KST).replace(microsecond=0).isoformat()


def today_kst() -> date:
    return datetime.now(KST).date()


def num(value: Any) -> int | float:
    """정수면 int, 아니면 소수 둘째 자리까지 float."""
    if isinstance(value, bool):
        raise ValueError("숫자가 아닙니다.")
    f = float(value)
    if not math.isfinite(f):
        raise ValueError("숫자가 아닙니다.")
    if f == int(f):
        return int(f)
    return round(f, 2)


def to_number(value: Any) -> float | None:
    """시세 응답 파싱용. '186,500' 같은 문자열도 숫자로. 실패하면 None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        f = float(value)
        return f if math.isfinite(f) else None
    text = str(value).strip().replace(",", "").replace("%", "")
    if not text:
        return None
    try:
        f = float(text)
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def clean_number(value: float | None) -> int | float | None:
    if value is None:
        return None
    return num(round(value, 2))


def exact_number(value: float | None) -> int | float | None:
    """시세 응답값용. 반올림하지 않고 소스가 준 값을 그대로 넘긴다."""
    if value is None:
        return None
    f = float(value)
    return int(f) if f == int(f) else f


def business_days_between(start: date, end: date) -> int:
    """평일(월~금) 기준 경과일. 한국장 공휴일은 반영하지 않는다(README 명시)."""
    if end <= start:
        return 0
    days = 0
    cursor = start
    guard = 0
    while cursor < end and guard < 4000:
        cursor += timedelta(days=1)
        guard += 1
        if cursor.weekday() < 5:
            days += 1
    return days


def last_weekday_of_month(day: date) -> date:
    nxt = date(day.year + (day.month == 12), (day.month % 12) + 1, 1)
    cursor = nxt - timedelta(days=1)
    while cursor.weekday() >= 5:
        cursor -= timedelta(days=1)
    return cursor


def parse_date(value: Any) -> date | None:
    if not isinstance(value, str) or not DATE_RE.match(value.strip()):
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def is_domestic_code(code: str) -> bool:
    return bool(DOMESTIC_RE.match(code))


# ---------------------------------------------------------------------------
# 시세 소스
# ---------------------------------------------------------------------------


class QuoteProviderNotConfigured(RuntimeError):
    pass


class QuoteProviderError(RuntimeError):
    pass


class QuoteProvider:
    """시세 소스 한 개를 감싸는 최소 인터페이스.

    fetch(codes) -> {코드: {name, price, change, change_pct, currency,
                          exchange, market_status, as_of, ...}}
    값은 소스가 준 그대로 넘긴다.
    """

    name = "unconfigured"
    configured = False
    last_errors: dict[str, str] = {}

    def fetch(self, codes: list[str]) -> dict[str, dict]:
        raise QuoteProviderNotConfigured("시세 소스가 설정되지 않았습니다.")


class UnconfiguredProvider(QuoteProvider):
    """소스 미확정 상태를 숨기지 않고 그대로 알리는 구현."""

    name = "unconfigured"
    configured = False


def _http_get_json(url: str, timeout: float) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": "application/json,text/plain,*/*",
            "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(2_000_000)
            charset = resp.headers.get_content_charset() or "utf-8"
    except urllib.error.HTTPError as exc:
        raise QuoteProviderError(f"HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise QuoteProviderError(f"연결 실패({type(exc).__name__})") from exc
    try:
        return json.loads(body.decode(charset, errors="replace"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise QuoteProviderError("응답이 JSON 이 아닙니다.") from exc


def _parse_naver_payload(payload: Any) -> dict[str, dict]:
    datas = payload.get("datas") if isinstance(payload, dict) else None
    if not isinstance(datas, list):
        raise QuoteProviderError("네이버 응답에 datas 가 없습니다.")
    quotes: dict[str, dict] = {}
    for item in datas:
        if not isinstance(item, dict):
            continue
        code = str(item.get("itemCode") or "").strip()
        raw_price = item.get("closePriceRaw")
        if raw_price is None:
            raw_price = item.get("closePrice")
        price = to_number(raw_price)
        if not code or price is None:
            continue
        exchange = item.get("stockExchangeType") or {}
        raw_change = item.get("compareToPreviousClosePriceRaw")
        if raw_change is None:
            raw_change = item.get("compareToPreviousClosePrice")
        raw_pct = item.get("fluctuationsRatioRaw")
        if raw_pct is None:
            raw_pct = item.get("fluctuationsRatio")
        quotes[code] = {
            "name": item.get("stockName") or code,
            "price": exact_number(price),
            "change": exact_number(to_number(raw_change)),
            "change_pct": exact_number(to_number(raw_pct)),
            "currency": "KRW",
            "exchange": exchange.get("name") if isinstance(exchange, dict) else None,
            "market_status": item.get("marketStatus"),
            "as_of": item.get("localTradedAt") or iso_now(),
            "source": "naver",
        }
    if not quotes:
        raise QuoteProviderError("네이버 응답에 쓸 수 있는 시세가 없습니다.")
    return quotes


def _parse_yahoo_payload(payload: Any, code: str) -> dict:
    chart = payload.get("chart") if isinstance(payload, dict) else None
    result = None
    if isinstance(chart, dict) and isinstance(chart.get("result"), list) and chart["result"]:
        result = chart["result"][0]
    meta = (result or {}).get("meta") if isinstance(result, dict) else None
    if not isinstance(meta, dict):
        raise QuoteProviderError("Yahoo 응답에 meta 가 없습니다.")
    price = to_number(meta.get("regularMarketPrice"))
    if price is None:
        raise QuoteProviderError("Yahoo 응답에 regularMarketPrice 가 없습니다.")
    prev = to_number(meta.get("chartPreviousClose"))
    if prev is None:
        prev = to_number(meta.get("previousClose"))
    pct = to_number(meta.get("regularMarketChangePercent"))
    change = None
    change_source = "unset"
    if prev is not None:
        change = round(price - prev, 4)
        change_source = "computed"
    pct_source = "provider" if pct is not None else ("computed" if prev else "unset")
    if pct is None and prev:
        pct = round((price - prev) / prev * 100.0, 4)
    stamp = to_number(meta.get("regularMarketTime"))
    as_of = iso_now()
    if stamp:
        try:
            as_of = datetime.fromtimestamp(stamp, tz=timezone.utc).astimezone(KST).isoformat()
        except (OverflowError, OSError, ValueError):
            pass
    return {
        "name": meta.get("symbol") or code,
        "price": exact_number(price),
        "change": exact_number(change),
        "change_pct": exact_number(pct),
        "currency": meta.get("currency") or "USD",
        "exchange": meta.get("fullExchangeName") or meta.get("exchangeName"),
        "market_status": meta.get("marketState"),
        "as_of": as_of,
        "change_source": change_source,
        "change_pct_source": pct_source,
        "source": "yahoo",
    }


class NaverProvider(QuoteProvider):
    """국내 주식: 네이버 polling API. 6자리 코드를 콤마로 묶어 한 번에 조회한다."""

    name = "naver"
    configured = True
    BASE = "https://polling.finance.naver.com/api/realtime/domestic/stock/%s"

    def __init__(self, timeout: float = QUOTE_TIMEOUT_SECONDS):
        self.timeout = timeout
        self.last_errors = {}

    def fetch(self, codes: list[str]) -> dict[str, dict]:
        self.last_errors = {}
        domestic = [c for c in codes if is_domestic_code(c)]
        if not domestic:
            return {}
        url = self.BASE % urllib.parse.quote(",".join(domestic), safe=",")
        payload = _http_get_json(url, self.timeout)
        return _parse_naver_payload(payload)


class YahooProvider(QuoteProvider):
    """미국 티커: Yahoo chart API. 1종목씩 조회하고 query1 → query2 순으로 재시도."""

    name = "yahoo"
    configured = True
    PATH = "/v8/finance/chart/%s?interval=1d&range=1d"

    def __init__(self, timeout: float = QUOTE_TIMEOUT_SECONDS, hosts: list[str] | None = None):
        self.timeout = timeout
        default = ["query1.finance.yahoo.com", "query2.finance.yahoo.com"]
        override = os.environ.get("STOCK_TRACKER_YAHOO_HOST")
        self.hosts = hosts or ([override] if override else default)
        self.last_errors = {}

    def fetch(self, codes: list[str]) -> dict[str, dict]:
        self.last_errors = {}
        quotes: dict[str, dict] = {}
        for code in codes:
            path = self.PATH % urllib.parse.quote(code, safe="")
            last: QuoteProviderError | None = None
            for host in self.hosts:
                try:
                    payload = _http_get_json(f"https://{host}{path}", self.timeout)
                    quotes[code] = _parse_yahoo_payload(payload, code)
                    last = None
                    break
                except QuoteProviderError as exc:
                    last = exc
                    log.warning("Yahoo %s 실패(%s): %s", code, host, exc)
            if last is not None:
                self.last_errors[code] = str(last)
        if codes and not quotes:
            reasons = sorted({v for v in self.last_errors.values() if v})
            raise QuoteProviderError("; ".join(reasons) or "Yahoo 응답이 비었습니다.")
        return quotes


class CompositeProvider(QuoteProvider):
    """6자리 숫자는 네이버, 그 외 티커는 Yahoo 로 나눠 보낸다."""

    name = "naver+yahoo"
    configured = True

    def __init__(self, domestic: QuoteProvider | None = None, foreign: QuoteProvider | None = None):
        self.domestic = domestic or NaverProvider()
        self.foreign = foreign or YahooProvider()
        self.last_errors = {}

    def fetch(self, codes: list[str]) -> dict[str, dict]:
        self.last_errors = {}
        out: dict[str, dict] = {}
        domestic = [c for c in codes if is_domestic_code(c)]
        foreign = [c for c in codes if not is_domestic_code(c)]
        if domestic:
            try:
                out.update(self.domestic.fetch(domestic))
            except QuoteProviderError as exc:
                for code in domestic:
                    self.last_errors[code] = str(exc)
        if foreign:
            try:
                out.update(self.foreign.fetch(foreign))
            except QuoteProviderError as exc:
                for code in foreign:
                    self.last_errors[code] = str(exc)
        for source in (self.domestic, self.foreign):
            self.last_errors.update(getattr(source, "last_errors", {}) or {})
        if codes and not out:
            reasons = sorted({v for v in self.last_errors.values() if v})
            raise QuoteProviderError("; ".join(reasons) or "시세 응답이 비었습니다.")
        return out


class SampleProvider(QuoteProvider):
    """개발·UI 확인용 가짜 시세. 실제 시세가 아니다(source: "sample")."""

    name = "sample"
    configured = True

    SAMPLE_NAMES = {
        "005930": "삼성전자",
        "000660": "SK하이닉스",
        "035420": "NAVER",
        "035720": "카카오",
        "005380": "현대차",
        "051910": "LG화학",
        "SPYM": "SPYM",
        "QQQM": "QQQM",
        "SGOV": "SGOV",
    }

    def fetch(self, codes: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        bucket = int(time.time() // 300)
        for code in codes:
            seed = hashlib.sha256(code.encode("utf-8")).digest()
            base = 3000 + (int.from_bytes(seed[:3], "big") % 437000)
            tick = hashlib.sha256(f"{code}:{bucket}".encode("utf-8")).digest()
            pct = ((int.from_bytes(tick[:2], "big") % 2001) - 1000) / 100.0
            out[code] = {
                "name": self.SAMPLE_NAMES.get(code, code),
                "price": exact_number(base * (1 + pct / 100.0)),
                "change": exact_number(base * pct / 100.0),
                "change_pct": round(pct, 2),
                "currency": "KRW" if is_domestic_code(code) else "USD",
                "exchange": "SAMPLE",
                "market_status": "SAMPLE",
                "as_of": iso_now(),
                "source": "sample",
            }
        return out


def build_quote_provider() -> QuoteProvider:
    choice = (os.environ.get("STOCK_TRACKER_QUOTE_PROVIDER") or "auto").strip().lower()
    if choice in ("", "auto", "default"):
        return CompositeProvider()
    if choice in ("unconfigured", "none", "off"):
        return UnconfiguredProvider()
    if choice == "sample":
        log.warning("샘플 시세 공급자를 사용합니다. 실제 시세가 아닙니다.")
        return SampleProvider()
    if choice == "naver":
        return NaverProvider()
    if choice == "yahoo":
        return YahooProvider()
    log.warning("알 수 없는 STOCK_TRACKER_QUOTE_PROVIDER=%r — auto 로 둡니다.", choice)
    return CompositeProvider()


# ---------------------------------------------------------------------------
# 종목별 TTL 캐시
# ---------------------------------------------------------------------------


class QuoteCache:
    def __init__(self, ttl_seconds: int = QUOTE_TTL_SECONDS):
        self.ttl = max(1, int(ttl_seconds))
        self._lock = threading.Lock()
        self._data: dict[str, tuple[float, dict]] = {}

    def split(self, codes: list[str]) -> tuple[dict[str, dict], list[str]]:
        now = time.time()
        fresh: dict[str, dict] = {}
        missing: list[str] = []
        with self._lock:
            for code in codes:
                item = self._data.get(code)
                if item and item[0] > now:
                    fresh[code] = dict(item[1], cached=True)
                else:
                    missing.append(code)
            for code in [c for c, (exp, _) in self._data.items() if exp <= now]:
                self._data.pop(code, None)
        return fresh, missing

    def store(self, quotes: dict[str, dict]) -> None:
        exp = time.time() + self.ttl
        with self._lock:
            for code, quote in quotes.items():
                self._data[code] = (exp, dict(quote, cached=False))

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)


# ---------------------------------------------------------------------------
# 포트폴리오 읽기/쓰기
# ---------------------------------------------------------------------------


def empty_portfolio() -> dict:
    return {"currency": "KRW", "cash": 0, "positions": [], "tracks": {}, "updated_at": None}


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    try:
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _sanitize_position(item: Any, idx: int) -> tuple[dict | None, list[str]]:
    errors: list[str] = []
    label = f"positions[{idx}]"
    if not isinstance(item, dict):
        return None, [f"{label} 는 객체여야 합니다."]
    code = str(item.get("code") or "").strip()
    if not CODE_RE.match(code):
        return None, [f"{label}.code 가 올바르지 않습니다(영숫자 1~12자)."]
    try:
        qty = num(item.get("qty"))
        if qty <= 0:
            raise ValueError
    except (TypeError, ValueError):
        return None, [f"{label}.qty 는 0보다 큰 숫자여야 합니다."]
    try:
        avg_price = num(item.get("avg_price", 0))
        if avg_price < 0:
            raise ValueError
    except (TypeError, ValueError):
        return None, [f"{label}.avg_price 는 0 이상의 숫자여야 합니다."]

    position: dict[str, Any] = {"code": code.upper(), "qty": qty, "avg_price": avg_price}

    name = item.get("name")
    if name is not None:
        position["name"] = str(name)[:40]

    track = item.get("track")
    if track is not None:
        track = str(track).strip()
        if track not in TRACK_IDS:
            errors.append(f"{label}.track 은 {', '.join(TRACK_IDS)} 중 하나여야 합니다.")
        else:
            position["track"] = track

    last_price = item.get("last_price")
    if last_price is not None:
        try:
            lp = num(last_price)
            if lp <= 0:
                raise ValueError
            position["last_price"] = lp
        except (TypeError, ValueError):
            errors.append(f"{label}.last_price 는 0보다 큰 숫자여야 합니다.")

    opened_at = item.get("opened_at")
    if opened_at is not None:
        if parse_date(opened_at) is None:
            errors.append(f"{label}.opened_at 은 YYYY-MM-DD 형식이어야 합니다.")
        else:
            position["opened_at"] = str(opened_at).strip()

    stop_price = item.get("stop_price")
    if stop_price is not None:
        try:
            sp = num(stop_price)
            if sp < 0:
                raise ValueError
            position["stop_price"] = sp
        except (TypeError, ValueError):
            errors.append(f"{label}.stop_price 는 0 이상의 숫자여야 합니다.")

    if errors:
        return None, errors
    return position, []


def _sanitize_signal(raw: Any) -> dict:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    signal = raw.get("signal")
    if signal is not None:
        out["signal"] = str(signal)[:40]
    reason = raw.get("no_entry_reason")
    if reason is not None:
        out["no_entry_reason"] = str(reason)[:120]
    return out


def _apply_track_money(block: dict, raw: dict, label: str, errors: list[str]) -> None:
    """트랙별 현금·통화(선택). 비중 계산은 이 두 값이 있을 때 가장 정확하다."""
    if raw.get("cash") is not None:
        try:
            cash = num(raw["cash"])
            if cash < 0:
                raise ValueError
            block["cash"] = cash
        except (TypeError, ValueError):
            errors.append(f"tracks.{label}.cash 는 0 이상의 숫자여야 합니다.")
    if raw.get("currency") is not None:
        currency = str(raw["currency"]).strip().upper()
        if currency not in CURRENCIES:
            errors.append(f"tracks.{label}.currency 는 KRW 또는 USD 여야 합니다.")
        else:
            block["currency"] = currency


def _sanitize_tracks(raw: Any) -> tuple[dict, list[str]]:
    errors: list[str] = []
    if raw is None:
        return {}, []
    if not isinstance(raw, dict):
        return {}, ["tracks 는 객체여야 합니다."]
    out: dict[str, dict] = {}

    us = raw.get("us_a_65_35")
    if isinstance(us, dict):
        block: dict[str, Any] = {}
        for key in ("status", "selected_asset", "safe_asset", "signal_month", "note"):
            if us.get(key) is not None:
                block[key] = str(us[key])[:40]
        for key in ("target_risky_weight", "target_safe_weight", "band_pp"):
            if us.get(key) is not None:
                try:
                    block[key] = num(us[key])
                except (TypeError, ValueError):
                    errors.append(f"tracks.us_a_65_35.{key} 는 숫자여야 합니다.")
        if us.get("next_decision_date") is not None:
            if parse_date(us.get("next_decision_date")) is None:
                errors.append("tracks.us_a_65_35.next_decision_date 는 YYYY-MM-DD 형식이어야 합니다.")
            else:
                block["next_decision_date"] = str(us["next_decision_date"])
        _apply_track_money(block, us, "us_a_65_35", errors)
        out["us_a_65_35"] = block

    kr = raw.get("kr_v3_shadow")
    if isinstance(kr, dict):
        block = {}
        if kr.get("dry_run") is not None:
            block["dry_run"] = bool(kr["dry_run"])
        if kr.get("kill_switch_passed") is not None:
            block["kill_switch_passed"] = bool(kr["kill_switch_passed"])
        if kr.get("kill_switch_reason") is not None:
            block["kill_switch_reason"] = str(kr["kill_switch_reason"])[:120]
        if kr.get("as_of") is not None:
            block["as_of"] = str(kr["as_of"])[:40]
        signals = kr.get("signals")
        if isinstance(signals, dict):
            block["signals"] = {k: _sanitize_signal(v) for k, v in signals.items()
                                if k in ("A", "B", "C")}
        _apply_track_money(block, kr, "kr_v3_shadow", errors)
        out["kr_v3_shadow"] = block

    pt = raw.get("protina_8")
    if isinstance(pt, dict):
        block = {}
        for key in ("mode", "note"):
            if pt.get(key) is not None:
                block[key] = str(pt[key])[:40]
        if pt.get("stock_alignment_passed") is not None:
            block["stock_alignment_passed"] = bool(pt["stock_alignment_passed"])
        if pt.get("overheat_passed") is not None:
            block["overheat_passed"] = bool(pt["overheat_passed"])
        if pt.get("exit_days") is not None:
            try:
                block["exit_days"] = int(num(pt["exit_days"]))
            except (TypeError, ValueError):
                errors.append("tracks.protina_8.exit_days 는 숫자여야 합니다.")
        market = pt.get("market")
        if isinstance(market, dict):
            m: dict[str, Any] = {}
            for key in ("kosdaq_close", "kosdaq_ma60"):
                if market.get(key) is not None:
                    try:
                        m[key] = num(market[key])
                    except (TypeError, ValueError):
                        errors.append(f"tracks.protina_8.market.{key} 는 숫자여야 합니다.")
            block["market"] = m
        if pt.get("as_of") is not None:
            block["as_of"] = str(pt["as_of"])[:40]
        watch = pt.get("watchlist")
        if isinstance(watch, list):
            items: list[dict[str, Any]] = []
            for raw_item in watch[:12]:
                if not isinstance(raw_item, dict):
                    continue
                code = str(raw_item.get("code") or "").strip()
                if not CODE_RE.match(code):
                    continue
                item: dict[str, Any] = {"code": code.upper()}
                for key in ("name", "market", "note"):
                    if raw_item.get(key) is not None:
                        item[key] = str(raw_item[key])[:80]
                for key in ("close", "atr14_pct", "turnover_krw"):
                    if raw_item.get(key) is not None:
                        try:
                            item[key] = num(raw_item[key])
                        except (TypeError, ValueError):
                            errors.append(f"tracks.protina_8.watchlist.{code}.{key} 는 숫자여야 합니다.")
                items.append(item)
            block["watchlist"] = items
        _apply_track_money(block, pt, "protina_8", errors)
        out["protina_8"] = block

    return out, errors


def _validate_portfolio(payload: Any) -> tuple[dict | None, list[str]]:
    errors: list[str] = []
    if not isinstance(payload, dict):
        return None, ["요청 본문은 JSON 객체여야 합니다."]

    currency = str(payload.get("currency") or "KRW").upper()
    if currency not in CURRENCIES:
        errors.append("currency 는 KRW 또는 USD 만 쓸 수 있습니다.")

    cash_raw = payload.get("cash", 0)
    try:
        cash = num(cash_raw)
        if cash < 0:
            errors.append("cash 는 0 이상이어야 합니다.")
    except (TypeError, ValueError):
        cash = 0
        errors.append("cash 는 숫자여야 합니다.")

    positions_raw = payload.get("positions", [])
    positions: list[dict] = []
    if not isinstance(positions_raw, list):
        errors.append("positions 는 배열이어야 합니다.")
    elif len(positions_raw) > MAX_POSITIONS:
        errors.append(f"positions 는 {MAX_POSITIONS}개를 넘을 수 없습니다.")
    else:
        seen: set[str] = set()
        for idx, item in enumerate(positions_raw):
            position, errs = _sanitize_position(item, idx)
            errors.extend(errs)
            if position is None:
                continue
            if position["code"] in seen:
                errors.append(f"positions[{idx}].code {position['code']} 가 중복되었습니다.")
                continue
            seen.add(position["code"])
            positions.append(position)

    tracks, track_errors = _sanitize_tracks(payload.get("tracks"))
    errors.extend(track_errors)

    if errors:
        return None, errors

    return {
        "currency": currency,
        "cash": cash,
        "positions": positions,
        "tracks": tracks,
        "updated_at": iso_now(),
    }, []


def _read_portfolio_dict(path: Path) -> dict:
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"포트폴리오 파일을 읽을 수 없습니다: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("포트폴리오 파일 형식이 올바르지 않습니다.")
    normalized, errors = _validate_portfolio(data)
    if errors:
        raise ValueError("포트폴리오 파일 형식이 올바르지 않습니다: " + "; ".join(errors))
    normalized["updated_at"] = data.get("updated_at") or normalized["updated_at"]
    return normalized


def load_portfolio(path: Path, seed: dict | None = None) -> tuple[dict, bool, bool]:
    """(portfolio, file_exists, seeded) 를 돌려준다.

    portfolio.json 이 없으면 시드(있으면)로 첫 화면을 채운다. 시드는 저장하지 않는다.
    저장은 POST /api/portfolio 로만 일어난다.
    """
    if not path.exists():
        if seed is not None:
            normalized, errors = _validate_portfolio(seed)
            if errors:
                log.warning("시드 포트폴리오가 올바르지 않습니다: %s", "; ".join(errors))
            elif normalized is not None:
                normalized["updated_at"] = seed.get("updated_at") or SEED_UPDATED_AT
                return normalized, False, True
        return empty_portfolio(), False, False
    return _read_portfolio_dict(path), True, False


_PORTFOLIO_LOCK = threading.Lock()


def save_portfolio(path: Path, payload: dict) -> dict:
    with _PORTFOLIO_LOCK:
        _atomic_write_json(path, payload)
    return payload


# ---------------------------------------------------------------------------
# Google Drive kis-bridge 동기화
#   집 PC의 한국장 섀도·미국 모의 기록을 Drive 에서 읽어 트랙 상태에 반영한다.
#   한 요청에 gog 호출은 최대 4회(폴더별 ls 1 + download 1), 결과는 캐시에 남긴다.
# ---------------------------------------------------------------------------


class BridgeSyncError(RuntimeError):
    pass


_BRIDGE_LOCK = threading.Lock()
_KR_TRACK_KEYS = ("entries", "exits", "wins", "open", "signals",
                  "cost_pct", "net_pct", "mdd_pct", "blocked_total")
_KR_TRACK_COUNTS = {"entries", "exits", "wins", "open", "signals", "blocked_total"}
_US_A_TEXT_FIELDS = ("status", "selected_asset", "safe_asset", "signal_month",
                     "next_decision_date")


def bridge_cache_path() -> Path:
    return DATA_DIR / "kis_bridge_cache.json"


def bridge_raw_dir() -> Path:
    return DATA_DIR / "kis-bridge"


def _clean_int(value: Any) -> int | None:
    number = to_number(value)
    return None if number is None else int(number)


def _gog_json(args: list[str], timeout: float) -> dict:
    """gog 를 읽기 전용으로 실행하고 결과 envelope 의 data 를 돌려준다."""
    budget = max(1.0, float(timeout))
    command = [GOG_BIN, "--readonly", *args]
    try:
        proc = subprocess.run(command, capture_output=True, text=True, timeout=budget)
    except FileNotFoundError as exc:
        raise BridgeSyncError("gog 실행 파일을 찾지 못했습니다") from exc
    except subprocess.TimeoutExpired as exc:
        raise BridgeSyncError(f"gog 응답이 {budget:.1f}초를 넘겼습니다") from exc
    except OSError as exc:
        raise BridgeSyncError(f"gog 실행 실패: {type(exc).__name__}") from exc
    if proc.returncode != 0:
        detail = ""
        for line in reversed(((proc.stderr or "") + "\n" + (proc.stdout or "")).strip().splitlines()):
            if line.strip():
                detail = line.strip()[:160]
                break
        raise BridgeSyncError(f"gog 종료 코드 {proc.returncode}" + (f": {detail}" if detail else ""))
    raw = (proc.stdout or "").strip()
    if not raw:
        raise BridgeSyncError("gog 응답이 비었습니다")
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise BridgeSyncError("gog 응답이 JSON 이 아닙니다") from exc
    if not isinstance(payload, dict):
        raise BridgeSyncError("gog 응답 형식이 올바르지 않습니다")
    if payload.get("ok") is False:
        raise BridgeSyncError(str(payload.get("message") or payload.get("code") or "gog 오류"))
    data = payload.get("data")
    return data if isinstance(data, dict) else {}


def _bridge_list(folder_id: str, timeout: float) -> list[dict]:
    data = _gog_json(["drive", "ls", "--parent", folder_id], timeout)
    files = data.get("files")
    if not isinstance(files, list):
        return []
    return [f for f in files if isinstance(f, dict) and f.get("id") and f.get("name")]


def _pick_latest_file(files: list[dict], suffixes: tuple[str, ...]) -> dict | None:
    for suffix in suffixes:
        candidates = [
            f for f in files
            if str(f.get("name") or "").lower().endswith(suffix)
            and not str(f.get("mimeType") or "").startswith("application/vnd.google-apps")
        ]
        if candidates:
            candidates.sort(key=lambda f: (str(f.get("modifiedTime") or ""), str(f.get("name"))))
            return candidates[-1]
    return None


def _day_from_name(name: str) -> str | None:
    match = re.search(r"(\d{4}-\d{2}-\d{2})", str(name or ""))
    return match.group(1) if match else None


def _bridge_download_dir() -> Path:
    """내려받을 폴더. gog 는 작업 공간 상대 경로만 받으므로 밖이면 작업 공간 아래로."""
    preferred = bridge_raw_dir()
    try:
        preferred.resolve().relative_to(WORKSPACE_ROOT)
        return preferred
    except (OSError, ValueError):
        return WORKSPACE_ROOT / "tmp" / "kis-bridge"


def _bridge_manifest_path() -> Path:
    return _bridge_download_dir() / "manifest.json"


def _read_bridge_manifest() -> dict:
    try:
        with _bridge_manifest_path().open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _manifest_entry(folder_key: str) -> dict:
    entry = _read_bridge_manifest().get(folder_key)
    return entry if isinstance(entry, dict) else {}


def _write_manifest_entry(folder_key: str, entry: dict) -> None:
    manifest = _read_bridge_manifest()
    manifest[folder_key] = entry
    try:
        _atomic_write_json_hidden(_bridge_manifest_path(), manifest)
    except OSError as exc:
        log.warning("kis-bridge manifest 를 쓰지 못했습니다: %s", exc)


def _atomic_write_json_hidden(path: Path, payload: dict) -> None:
    """manifest 처럼 잠금 없이 쓰는 작은 파일용(원자적 교체만 보장한다)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def _safe_bridge_name(raw: str) -> str:
    name = re.sub(r"[^0-9A-Za-z._-]+", "_", str(raw or ""))[:120]
    return name or "bridge-file"


def _bridge_download(folder_key: str, file_meta: dict, timeout: float) -> tuple[str, str]:
    """Drive 파일 하나를 DATA_DIR/kis-bridge 에 내려받고 manifest 를 남긴다.

    미니앱 백엔드에서는 런타임이 `gog ... --out`(파일 쓰기)을 거부하므로,
    그때는 BridgeSyncError 를 올리고 호출자가 이미 받아 둔 사본으로 물러난다.
    """
    name = _safe_bridge_name(file_meta.get("name"))
    raw_dir = _bridge_download_dir()
    try:
        raw_dir.mkdir(parents=True, exist_ok=True)
        target = raw_dir / name
        staging = raw_dir / f".{name}.part-{os.getpid()}"
        staging_rel = staging.resolve().relative_to(WORKSPACE_ROOT)
    except (OSError, ValueError) as exc:
        raise BridgeSyncError("내려받을 경로가 작업 공간 밖입니다") from exc
    _gog_json(["drive", "download", str(file_meta.get("id")), "--out", str(staging_rel)], timeout)
    if not staging.exists():
        raise BridgeSyncError("내려받은 파일이 없습니다")
    size = staging.stat().st_size
    if size > BRIDGE_MAX_FILE_BYTES:
        try:
            staging.unlink()
        except OSError:
            pass
        raise BridgeSyncError("파일이 너무 큽니다")
    try:
        text = staging.read_text(encoding="utf-8", errors="replace")
        os.replace(staging, target)
    except OSError as exc:
        raise BridgeSyncError("내려받은 파일을 읽지 못했습니다") from exc
    _write_manifest_entry(folder_key, {
        "file_id": file_meta.get("id"),
        "name": name,
        "modified": file_meta.get("modifiedTime"),
        "size": size,
        "staged_at": iso_now(),
    })
    return name, text


def _ensure_local_copy(folder_key: str, latest: dict, timeout: float) -> tuple[str, str, dict]:
    """(파일명, 본문, 상태) — 로컬 사본 우선, 없거나 낡았으면 download 시도.

    백엔드에서 download 가 거부되면(productively: 런타임 규칙) 이미 받아 둔 사본을
    stale=True 로 돌려주고, 사본조차 없을 때만 실패한다.
    """
    name = _safe_bridge_name(latest.get("name"))
    target = _bridge_download_dir() / name
    entry = _manifest_entry(folder_key)
    same = (entry.get("file_id") == latest.get("id")
            and entry.get("modified") == latest.get("modifiedTime")
            and target.exists())
    if same:
        try:
            return name, target.read_text(encoding="utf-8", errors="replace"), {"stale": False}
        except OSError as exc:
            raise BridgeSyncError("받아 둔 사본을 읽지 못했습니다") from exc
    try:
        downloaded_name, text = _bridge_download(folder_key, latest, timeout)
        return downloaded_name, text, {"stale": False}
    except BridgeSyncError as exc:
        if target.exists() and entry:
            try:
                text = target.read_text(encoding="utf-8", errors="replace")
            except OSError:
                raise exc from None
            return name, text, {"stale": True, "download_error": str(exc)[:120]}
        raise


def _json_rows(text: str) -> list[dict]:
    """jsonl 한 줄 한 줄, 또는 JSON 배열/객체 하나를 dict 목록으로."""
    stripped = (text or "").strip()
    if not stripped:
        return []
    rows: list[dict] = []
    try:
        whole = json.loads(stripped)
    except ValueError:
        whole = None
    if isinstance(whole, dict):
        for key in ("records", "rows", "events"):
            if isinstance(whole.get(key), list):
                return [r for r in whole[key] if isinstance(r, dict)][:BRIDGE_MAX_ROWS]
        return [whole]
    if isinstance(whole, list):
        return [r for r in whole if isinstance(r, dict)][:BRIDGE_MAX_ROWS]
    for line in stripped.splitlines()[:BRIDGE_MAX_ROWS]:
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _parse_kr_shadow(text: str, fallback_day: str | None = None) -> dict:
    """한국장 섀도 jsonl 에서 마지막 스캔·가상매매 집계와 이벤트 흐름을 뽑는다."""
    rows = _json_rows(text)
    if not rows:
        raise BridgeSyncError("로그에서 JSON 행을 찾지 못했습니다")

    event_counts: dict[str, int] = {}
    for row in rows:
        key = str(row.get("event") or "unknown")[:40]
        event_counts[key] = event_counts.get(key, 0) + 1

    last_scan = next((r for r in reversed(rows) if r.get("event") == "scan"), {})
    last_compare = next((r for r in reversed(rows) if r.get("event") == "paper_compare"), {})
    first_at = next((str(r["timestamp"]) for r in rows if r.get("timestamp")), None)
    last_at = next((str(r["timestamp"]) for r in reversed(rows) if r.get("timestamp")), None)

    raw_tracks = last_compare.get("tracks") if isinstance(last_compare.get("tracks"), dict) else {}
    tracks: dict[str, dict] = {}
    for label in ("A", "B", "B_arrival", "C"):
        item = raw_tracks.get(label)
        if not isinstance(item, dict):
            continue
        block: dict[str, Any] = {}
        for key in _KR_TRACK_KEYS:
            number = to_number(item.get(key))
            if number is None:
                continue
            block[key] = _clean_int(number) if key in _KR_TRACK_COUNTS else round(number, 2)
        tracks[label] = block

    # 로그가 종목·수량을 직접 남기는 경우(향후 entry/exit 이벤트)만 보유 후보로 모은다.
    positions: dict[str, dict] = {}
    for row in rows:
        code = str(row.get("code") or row.get("symbol") or "").strip()
        if not code or not CODE_RE.match(code):
            continue
        qty = to_number(row.get("qty") if row.get("qty") is not None else row.get("quantity"))
        if qty is None:
            continue
        entry: dict[str, Any] = {"code": code.upper(), "qty": num(qty)}
        name = row.get("name")
        if name:
            entry["name"] = str(name)[:40]
        for key, value in (("avg_price", row.get("avg_price") or row.get("entry_price")),
                           ("last_price", row.get("last_price") or row.get("price"))):
            number = to_number(value)
            if number is not None:
                entry[key] = num(number)
        track = row.get("track")
        if track in ("A", "B", "C"):
            entry["track"] = track
        if as_of := row.get("timestamp"):
            entry["as_of"] = str(as_of)[:40]
        positions[entry["code"]] = entry

    day = last_at[:10] if last_at and len(last_at) >= 10 else fallback_day
    dry_run = last_compare.get("dry_run")
    return {
        "day": day,
        "events": len(rows),
        "event_counts": event_counts,
        "scans": event_counts.get("scan", 0),
        "rank_rows": _clean_int(last_scan.get("rank_rows")),
        "mapped_stocks": _clean_int(last_scan.get("mapped_stocks")),
        "eligible_history": _clean_int(last_scan.get("eligible_history")),
        "mode": last_compare.get("mode") or last_scan.get("mode"),
        "dry_run": dry_run if isinstance(dry_run, bool) else None,
        "first_at": first_at,
        "last_at": last_at,
        "last_event": str(rows[-1].get("event") or "")[:40] or None,
        "tracks": tracks,
        "positions": list(positions.values())[:20],
    }


def _short_day(day: str | None) -> str:
    match = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", str(day or ""))
    if not match:
        return "최근"
    return f"{int(match.group(2))}/{int(match.group(3))}"


def _kr_bridge_signals(parsed: dict) -> dict[str, dict]:
    """로그 집계를 A/B/C 신호 기록 형식으로 옮긴다(기록에 없는 값은 만들지 않는다)."""
    tracks = parsed.get("tracks") if isinstance(parsed.get("tracks"), dict) else {}
    scans = int(parsed.get("scans") or 0)
    dry_run = parsed.get("dry_run")
    prefix = f"{_short_day(parsed.get('day'))} {scans}회 스캔"
    out: dict[str, dict] = {}
    for letter in ("A", "B", "C"):
        block = tracks.get(letter) if isinstance(tracks.get(letter), dict) else {}
        entries = int(block.get("entries") or 0)
        exits = int(block.get("exits") or 0)
        signals = int(block.get("signals") or 0)
        blocked = int(block.get("blocked_total") or 0)
        open_count = int(block.get("open") or 0)
        if entries > 0:
            signal = "enter"
        elif signals > 0:
            signal = "signal"
        else:
            signal = "none"
        parts = [prefix, f"진입 {entries}"]
        if exits or open_count:
            parts.append(f"청산 {exits} · 보유 {open_count}")
        if dry_run is True:
            parts.append("실주문 0건")
        reason = " · ".join(parts)
        if letter == "C" and entries == 0 and blocked > 0:
            # C 는 종목 조건 전에 지수 체제에서 막히며, blocked_total 이 그 수다.
            reason = "C_reference_regime_blocked"
        out[letter] = {"signal": signal, "no_entry_reason": reason}
    return out


def _first_value(rows: list[dict], aliases: tuple[str, ...]) -> Any:
    for row in reversed(rows):
        for alias in aliases:
            value = row.get(alias)
            if value not in (None, "", []):
                return value
    return None


def _weight_fraction(value: Any) -> float | None:
    number = to_number(value)
    if number is None or number < 0:
        return None
    if number > 1:
        number = number / 100.0
    return round(number, 4) if number <= 1 else None


def _parse_us_paper(text: str) -> dict:
    """us-paper 요약 파일에서 계좌·신호 요약만 고른다(형식을 모르므로 별칭으로 찾는다)."""
    rows = _json_rows(text)
    if not rows:
        raise BridgeSyncError("us-paper 파일에서 JSON 행을 찾지 못했습니다")

    summary: dict[str, Any] = {}
    cash = to_number(_first_value(rows, ("cash", "cash_usd", "cash_balance", "available_cash")))
    if cash is not None and cash >= 0:
        summary["cash"] = num(cash)
    currency = _first_value(rows, ("currency", "cash_currency"))
    if isinstance(currency, str) and currency.strip().upper() in CURRENCIES:
        summary["currency"] = currency.strip().upper()
    status = _first_value(rows, ("status", "mode", "phase"))
    if isinstance(status, str) and status.strip():
        summary["status"] = status.strip()[:40]
    for key, aliases in (
        ("selected_asset", ("selected_asset", "selected", "signal_asset", "risky_asset")),
        ("safe_asset", ("safe_asset", "defensive_asset")),
    ):
        value = _first_value(rows, aliases)
        if isinstance(value, str) and value.strip():
            summary[key] = value.strip().upper()[:12]
    month = _first_value(rows, ("signal_month", "signal_period", "month"))
    if isinstance(month, str) and re.match(r"^\d{4}-\d{2}$", month.strip()):
        summary["signal_month"] = month.strip()
    next_date = _first_value(rows, ("next_decision_date", "next_review", "next_rebalance"))
    if isinstance(next_date, str) and parse_date(next_date):
        summary["next_decision_date"] = next_date.strip()
    risky = _weight_fraction(_first_value(rows, ("target_risky_weight", "risky_weight", "target_risk")))
    safe = _weight_fraction(_first_value(rows, ("target_safe_weight", "safe_weight", "target_safe")))
    if risky is not None:
        summary["target_risky_weight"] = risky
    if safe is not None:
        summary["target_safe_weight"] = safe

    positions = 0
    for row in reversed(rows):
        for key in ("positions", "holdings", "portfolio"):
            value = row.get(key)
            if isinstance(value, list):
                positions = len([p for p in value if isinstance(p, dict)])
                break
        if positions:
            break

    return {"summary": summary, "positions": positions}


def _read_bridge_cache() -> dict | None:
    try:
        with bridge_cache_path().open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_bridge_cache(payload: dict) -> None:
    try:
        _atomic_write_json(bridge_cache_path(), payload)
    except OSError as exc:
        log.warning("kis-bridge 캐시를 쓰지 못했습니다: %s", exc)


def _bridge_cache_age(cache: dict | None) -> float | None:
    if not cache:
        return None
    try:
        return time.time() - float(cache.get("synced_epoch"))
    except (TypeError, ValueError, OverflowError):
        return None


def _bridge_cached_entry(previous: dict | None, key: str) -> dict | None:
    if not isinstance(previous, dict):
        return None
    value = previous.get(key)
    return value if isinstance(value, dict) else None


def _perform_bridge_sync(previous: dict | None) -> dict:
    """실제 gog 호출. 실패해도 예외를 올리지 않고 errors 에 남긴다."""
    started = time.monotonic()
    result: dict[str, Any] = {"version": 1, "errors": [], "kr_shadow": None, "us_paper": None}

    def remaining() -> float:
        return BRIDGE_TIME_BUDGET_SECONDS - (time.monotonic() - started)

    # 1) 한국장 섀도 로그(최신 1개)
    prev_kr = _bridge_cached_entry(previous, "kr_shadow")
    try:
        if remaining() < 1.5:
            raise BridgeSyncError("요청 시간이 부족해 건너뛰었습니다")
        files = _bridge_list(KIS_BRIDGE_FOLDERS["kr_shadow"], min(BRIDGE_LS_TIMEOUT_SECONDS, remaining()))
        latest = _pick_latest_file(files, (".jsonl", ".json"))
        if latest is None:
            result["kr_shadow"] = prev_kr
            result["errors"].append("kr-shadow: 로그 파일이 없습니다")
        elif (prev_kr and prev_kr.get("file_id") == latest.get("id")
              and prev_kr.get("modified") == latest.get("modifiedTime")
              and isinstance(prev_kr.get("parsed"), dict)):
            result["kr_shadow"] = prev_kr
        else:
            try:
                name, text, state = _ensure_local_copy(
                    "kr_shadow", latest, min(BRIDGE_DOWNLOAD_TIMEOUT_SECONDS, max(2.0, remaining())))
            except BridgeSyncError as exc:
                if prev_kr and isinstance(prev_kr.get("parsed"), dict):
                    result["kr_shadow"] = dict(prev_kr, stale=True,
                                              newer_file=latest.get("name"))
                    result["errors"].append(
                        f"kr-shadow: 새 파일 {latest.get('name')} 을(를) 내려받지 못해 "
                        f"이전 사본을 씁니다({exc})")
                else:
                    raise
            else:
                parsed = _parse_kr_shadow(text, fallback_day=_day_from_name(name))
                result["kr_shadow"] = {
                    "file_id": latest.get("id"),
                    "file": name,
                    "modified": latest.get("modifiedTime"),
                    "remote_modified": latest.get("modifiedTime"),
                    "stale": bool(state.get("stale")),
                    "parsed": parsed,
                }
                if state.get("stale"):
                    result["errors"].append(
                        "kr-shadow: Drive 파일이 더 새로우나 내려받을 수 없어 "
                        "받아 둔 사본을 썼습니다")
    except BridgeSyncError as exc:
        result["errors"].append(f"kr-shadow: {exc}")
        result["kr_shadow"] = prev_kr

    # 2) 미국 모의(파일이 있을 때만)
    prev_us = _bridge_cached_entry(previous, "us_paper")
    try:
        if remaining() < 1.5:
            raise BridgeSyncError("요청 시간이 부족해 건너뛰었습니다")
        files = _bridge_list(KIS_BRIDGE_FOLDERS["us_paper"], min(BRIDGE_LS_TIMEOUT_SECONDS, remaining()))
        latest = _pick_latest_file(files, (".jsonl", ".json"))
        if latest is None:
            result["us_paper"] = {
                "files": len(files), "file_id": None, "file": None,
                "modified": None, "parsed": None,
            }
        elif (prev_us and prev_us.get("file_id") == latest.get("id")
              and prev_us.get("modified") == latest.get("modifiedTime")):
            result["us_paper"] = dict(prev_us, files=len(files))
        else:
            try:
                name, text, state = _ensure_local_copy(
                    "us_paper", latest, min(BRIDGE_DOWNLOAD_TIMEOUT_SECONDS, max(2.0, remaining())))
            except BridgeSyncError as exc:
                if prev_us and isinstance(prev_us.get("parsed"), dict):
                    result["us_paper"] = dict(prev_us, files=len(files), stale=True,
                                              newer_file=latest.get("name"))
                    result["errors"].append(
                        f"us-paper: 새 파일 {latest.get('name')} 을(를) 내려받지 못해 "
                        f"이전 사본을 씁니다({exc})")
                else:
                    raise
            else:
                parsed = _parse_us_paper(text)
                result["us_paper"] = {
                    "files": len(files), "file_id": latest.get("id"), "file": name,
                    "modified": latest.get("modifiedTime"),
                    "remote_modified": latest.get("modifiedTime"),
                    "stale": bool(state.get("stale")), "parsed": parsed,
                }
                if state.get("stale"):
                    result["errors"].append(
                        "us-paper: Drive 파일이 더 새로우나 내려받을 수 없어 "
                        "받아 둔 사본을 썼습니다")
    except BridgeSyncError as exc:
        result["errors"].append(f"us-paper: {exc}")
        result["us_paper"] = prev_us

    result["ok"] = not result["errors"]
    return result


def sync_kis_bridge(force: bool = False) -> dict:
    """캐시(TTL) 안이면 캐시를, 아니면 Drive 를 읽어 갱신한 결과를 돌려준다."""
    cache = _read_bridge_cache()
    if not force:
        age = _bridge_cache_age(cache)
        if age is not None:
            if age < BRIDGE_SYNC_TTL_SECONDS:
                return cache  # type: ignore[return-value]
            if cache.get("errors") and age < BRIDGE_RETRY_SECONDS:
                return cache  # type: ignore[return-value]
    with _BRIDGE_LOCK:
        cache = _read_bridge_cache()
        if not force:
            age = _bridge_cache_age(cache)
            if age is not None and (age < BRIDGE_SYNC_TTL_SECONDS
                                    or (cache.get("errors") and age < BRIDGE_RETRY_SECONDS)):
                return cache  # type: ignore[return-value]
        result = _perform_bridge_sync(cache)
        result["synced_epoch"] = time.time()
        result["synced_at"] = iso_now()
        result["ttl_seconds"] = BRIDGE_SYNC_TTL_SECONDS
        _write_bridge_cache(result)
        return result


def _kr_bridge_meta(kr_entry: dict) -> dict:
    parsed = kr_entry.get("parsed") if isinstance(kr_entry.get("parsed"), dict) else {}
    return {
        "source": "google-drive:kis-bridge/kr-shadow",
        "file": kr_entry.get("file"),
        "modified": kr_entry.get("modified"),
        "day": parsed.get("day"),
        "events": parsed.get("events"),
        "scans": parsed.get("scans"),
        "rank_rows": parsed.get("rank_rows"),
        "mapped_stocks": parsed.get("mapped_stocks"),
        "eligible_history": parsed.get("eligible_history"),
        "mode": parsed.get("mode"),
        "dry_run": parsed.get("dry_run"),
        "last_event": parsed.get("last_event"),
        "last_at": parsed.get("last_at"),
        "stale": bool(kr_entry.get("stale")),
        "tracks": parsed.get("tracks") or {},
        "positions": parsed.get("positions") or [],
    }


def _bridge_view(cache: dict | None) -> dict:
    """동기화 결과 요약. Drive 내용에서 나온 값만 넣는다(동기화 시각 없음)."""
    cache = cache or {}
    kr = _bridge_cached_entry(cache, "kr_shadow") or {}
    us = _bridge_cached_entry(cache, "us_paper") or {}
    kr_parsed = kr.get("parsed") if isinstance(kr.get("parsed"), dict) else {}
    us_parsed = us.get("parsed") if isinstance(us.get("parsed"), dict) else {}
    return {
        "provider": "google-drive",
        "folder": "kis-bridge",
        "kr_shadow": {
            "file": kr.get("file"),
            "modified": kr.get("modified"),
            "day": kr_parsed.get("day"),
            "events": kr_parsed.get("events"),
            "scans": kr_parsed.get("scans"),
            "last_event": kr_parsed.get("last_event"),
            "last_at": kr_parsed.get("last_at"),
            "dry_run": kr_parsed.get("dry_run"),
            "stale": bool(kr.get("stale")),
        },
        "us_paper": {
            "files": us.get("files"),
            "file": us.get("file"),
            "modified": us.get("modified"),
            "applied": bool(us_parsed.get("summary")),
            "positions": us_parsed.get("positions"),
            "stale": bool(us.get("stale")),
        },
    }


def apply_bridge_to_portfolio(portfolio: dict, cache: dict | None) -> dict:
    """동기화 결과를 포트폴리오 사본의 트랙 블록에 반영하고 load 용 요약을 돌려준다.

    파일에 이미 기록된 값 중 로그가 다루지 않는 항목(킬스위치·현금 등)은 그대로 둔다.
    """
    if not isinstance(portfolio, dict):
        return _bridge_view(cache)
    tracks = portfolio.get("tracks")
    if not isinstance(tracks, dict):
        tracks = {}
        portfolio["tracks"] = tracks

    kr = _bridge_cached_entry(cache, "kr_shadow") or {}
    parsed = kr.get("parsed") if isinstance(kr.get("parsed"), dict) else {}
    if parsed:
        block = dict(tracks.get("kr_v3_shadow") or {})
        if parsed.get("dry_run") is not None:
            block["dry_run"] = bool(parsed["dry_run"])
        if parsed.get("last_at"):
            block["as_of"] = str(parsed["last_at"])[:40]
        signals: dict[str, Any] = {}
        existing = block.get("signals")
        if isinstance(existing, dict):
            signals.update({k: v for k, v in existing.items() if k in ("A", "B", "C")})
        signals.update(_kr_bridge_signals(parsed))
        block["signals"] = signals
        block["bridge"] = _kr_bridge_meta(kr)
        tracks["kr_v3_shadow"] = block

    us = _bridge_cached_entry(cache, "us_paper") or {}
    us_parsed = us.get("parsed") if isinstance(us.get("parsed"), dict) else {}
    summary = us_parsed.get("summary") if isinstance(us_parsed.get("summary"), dict) else {}
    if summary:
        block = dict(tracks.get("us_a_65_35") or {})
        for key in _US_A_TEXT_FIELDS:
            if key in summary:
                block[key] = summary[key]
        for key in ("cash", "currency", "target_risky_weight", "target_safe_weight"):
            if key in summary:
                block[key] = summary[key]
        block["bridge"] = {
            "source": "google-drive:kis-bridge/us-paper",
            "file": us.get("file"),
            "modified": us.get("modified"),
            "positions": us_parsed.get("positions"),
        }
        tracks["us_a_65_35"] = block

    return _bridge_view(cache)


# ---------------------------------------------------------------------------
# 트랙 상태 계산 (기록된 값 + 순수 계산만; 지어내지 않음)
# ---------------------------------------------------------------------------


def _track_positions(portfolio: dict, track_id: str) -> list[dict]:
    return [p for p in (portfolio.get("positions") or []) if p.get("track") == track_id]


def _currency_of(code: str) -> str:
    """6자리 숫자 코드는 원화, 그 외 티커는 달러로 본다(파일에 통화 필드가 없으므로)."""
    return "KRW" if is_domestic_code(code) else "USD"


_ACTIVE_KEYS = ("cash", "status", "selected_asset", "dry_run", "kill_switch_passed", "mode")


def _track_scope(portfolio: dict, track_id: str, raw: dict, default_currency: str | None = None) -> dict:
    """트랙 하나의 통화·현금·평가액.

    통화가 섞였거나, 가격이 빠진 종목이 있거나, 트랙 현금과 통화가 다르면
    total 을 None 으로 두고 이유를 남긴다(억지로 채우지 않는다).
    그 트랙에 대한 기록이 아예 없으면 0% 같은 값을 만들지 않고 total 을 비운다.
    """
    positions = _track_positions(portfolio, track_id)
    account_currency = str(portfolio.get("currency") or "KRW").upper()
    pos_currencies = {_currency_of(p["code"]) for p in positions}
    active = bool(positions) or any(raw.get(key) is not None for key in _ACTIVE_KEYS)

    declared = raw.get("currency")
    if declared:
        currency = str(declared).upper()
    elif len(pos_currencies) == 1:
        currency = next(iter(pos_currencies))
    elif default_currency:
        currency = default_currency.upper()
    else:
        currency = account_currency

    issue = None
    if len(pos_currencies) > 1:
        issue = "트랙 안에 통화가 섞여 있습니다"
    elif pos_currencies and currency not in pos_currencies:
        issue = f"트랙 통화({currency})와 종목 통화({next(iter(pos_currencies))})가 다릅니다"

    if raw.get("cash") is not None:
        cash = float(raw["cash"])
        cash_source = "recorded"
        cash_currency = str(raw.get("currency") or currency).upper()
    elif active:
        cash = float(portfolio.get("cash") or 0)
        cash_source = "account-fallback"
        cash_currency = account_currency
    else:
        cash = None
        cash_source = "unset"
        cash_currency = currency

    if not active:
        issue = issue or "이 트랙에 대한 기록이 없습니다"

    if cash is not None and cash_currency != currency:
        message = f"현금 통화({cash_currency})와 트랙 통화({currency})가 다릅니다"
        issue = f"{issue}; {message}" if issue else message

    unpriced = [p["code"] for p in positions if p.get("last_price") is None]
    total = None
    if not issue and not unpriced and cash is not None:
        total = cash + sum(float(p["qty"]) * float(p["last_price"]) for p in positions)
        if total <= 0:
            total = None
            issue = "평가액이 0 이하입니다"

    return {
        "positions": positions,
        "active": active,
        "currency": currency,
        "cash": cash,
        "cash_source": cash_source,
        "unpriced": unpriced,
        "total": total,
        "issue": issue,
    }


def _weight(value: float | None, total: float | None) -> float | None:
    if value is None or total is None or total <= 0:
        return None
    return round(value / total, 4)


def _us_a_track(portfolio: dict, raw: dict, today: date) -> dict:
    scope = _track_scope(portfolio, "us_a_65_35", raw, default_currency="USD")
    positions = scope["positions"]
    sources: dict[str, str] = {}
    unset: list[str] = []

    def record(path: str, ok: bool, src: str = "recorded") -> None:
        sources[path] = src if ok else "unset"
        if not ok:
            unset.append(path)

    status = raw.get("status")
    record("us_a_65_35.status", status is not None)
    selected = raw.get("selected_asset")
    record("us_a_65_35.selected_asset", selected is not None)
    signal_month = raw.get("signal_month")
    record("us_a_65_35.signal_month", signal_month is not None)

    safe_asset = raw.get("safe_asset") or US_A_SAFE_ASSET
    sources["us_a_65_35.safe_asset"] = "recorded" if raw.get("safe_asset") else "rule"

    target_risky = float(raw.get("target_risky_weight") or US_A_TARGET_RISKY)
    target_safe = float(raw.get("target_safe_weight") or US_A_TARGET_SAFE)
    band_pp = float(raw.get("band_pp") or US_A_BAND_PP)
    for key in ("target_risky_weight", "target_safe_weight", "band_pp"):
        sources[f"us_a_65_35.{key}"] = "recorded" if raw.get(key) is not None else "rule"

    total = scope["total"]
    reason = scope["issue"]
    # 모의 준비·일시정지 단계에서 보유가 없으면 65/35 밴드를 판정하지 않는다.
    # (현금만 있는 상태를 '리밸런싱 필요'로 보여 주면 아직 시작하지 않은 트랙을 오해하게 된다)
    ready_without_positions = not positions and str(status or "") in ("", "ready", "paused")
    if ready_without_positions:
        total = None
    if reason is None and total is None:
        if scope["unpriced"]:
            reason = "가격이 기록되지 않은 종목이 있습니다: " + ", ".join(scope["unpriced"])
        elif ready_without_positions:
            reason = "아직 모의 매매 기록이 없습니다(모의 준비)"
        else:
            reason = "평가액을 계산할 수 없습니다"

    safe_value = risky_value = None
    if reason is None:
        safe_codes = {str(safe_asset).upper()}
        safe_value = sum(float(p["qty"]) * float(p["last_price"])
                         for p in positions if p["code"] in safe_codes)
        risky_value = sum(float(p["qty"]) * float(p["last_price"])
                          for p in positions if p["code"] not in safe_codes)

    risky_weight = _weight(risky_value, total)
    safe_weight = _weight(safe_value, total)
    cash_weight = _weight(scope["cash"], total)
    for key, value in (("risky_weight", risky_weight), ("safe_weight", safe_weight),
                       ("cash_weight", cash_weight), ("total_value", total),
                       ("risky_value", clean_number(risky_value)),
                       ("safe_value", clean_number(safe_value))):
        path = f"us_a_65_35.current.{key}"
        sources[path] = "computed" if value is not None else "unset"
        if value is None:
            unset.append(path)

    drift_pp = None
    band_exceeded = None
    if risky_weight is not None:
        drift_pp = round((risky_weight - target_risky) * 100, 2)
        band_exceeded = abs(drift_pp) > band_pp
    for key, value in (("drift_pp", drift_pp), ("band_exceeded", band_exceeded)):
        sources[f"us_a_65_35.{key}"] = "computed" if value is not None else "unset"
        if value is None:
            unset.append(f"us_a_65_35.{key}")

    next_date = raw.get("next_decision_date")
    if next_date:
        next_source = "recorded"
    else:
        next_date = last_weekday_of_month(today).isoformat()
        next_source = "computed-last-weekday"
    sources["us_a_65_35.next_decision_date"] = next_source

    status_labels = {
        "ready": "모의 준비",
        "paper": "모의 기록 중",
        "shadow": "섀도",
        "paused": "일시정지",
        "done": "완료",
    }

    return {
        "id": "us_a_65_35",
        "label": TRACK_LABELS["us_a_65_35"],
        "badge": "목표 65 : 35",
        "status": status,
        "status_label": status_labels.get(str(status), "미설정") if status else "미설정",
        "selected_asset": selected,
        "safe_asset": safe_asset,
        "signal_month": signal_month,
        "currency": scope["currency"],
        "cash": clean_number(scope["cash"]),
        "cash_source": scope["cash_source"],
        "target": {"risky_weight": target_risky, "safe_weight": target_safe, "band_pp": band_pp},
        "current": {
            "risky_weight": risky_weight,
            "safe_weight": safe_weight,
            "cash_weight": cash_weight,
            "risky_value": clean_number(risky_value),
            "safe_value": clean_number(safe_value),
            "total_value": total,
        },
        "drift_pp": drift_pp,
        "band_exceeded": band_exceeded,
        "next_decision_date": next_date,
        "next_decision_date_source": next_source,
        "bridge": raw.get("bridge") if isinstance(raw.get("bridge"), dict) else None,
        "reason": reason,
        "sources": sources,
        "unset": unset,
    }


def _kr_v3_holdings(scope: dict, today: date) -> tuple[list[dict], list[str], dict[str, str]]:
    holdings: list[dict] = []
    unset: list[str] = []
    sources: dict[str, str] = {}
    for p in scope["positions"]:
        code = p["code"]
        avg = float(p["avg_price"])
        stop_price = round(avg * (1 + KR_V3_STOP_PCT / 100.0), 2)
        target_price = round(avg * (1 + KR_V3_TAKE_PROFIT_PCT / 100.0), 2)
        last_price = p.get("last_price")
        pnl_pct = None
        if last_price is not None and avg > 0:
            pnl_pct = round((float(last_price) - avg) / avg * 100, 2)
        else:
            unset.append(f"kr_v3_shadow.holdings.{code}.pnl_pct")
        sources[f"kr_v3_shadow.holdings.{code}.pnl_pct"] = "computed" if pnl_pct is not None else "unset"
        sources[f"kr_v3_shadow.holdings.{code}.stop_price"] = "rule"
        sources[f"kr_v3_shadow.holdings.{code}.take_profit_price"] = "rule"

        opened = parse_date(p.get("opened_at"))
        held_days = business_days_between(opened, today) if opened else None
        remaining = max(0, KR_V3_EXIT_DAYS - held_days) if held_days is not None else None
        if held_days is None:
            unset.append(f"kr_v3_shadow.holdings.{code}.held_business_days")
        sources[f"kr_v3_shadow.holdings.{code}.held_business_days"] = (
            "computed" if held_days is not None else "unset")

        holdings.append({
            "code": code,
            "name": p.get("name") or code,
            "qty": p["qty"],
            "avg_price": p["avg_price"],
            "last_price": last_price,
            "pnl_pct": pnl_pct,
            "stop_pct": KR_V3_STOP_PCT,
            "stop_price": clean_number(stop_price),
            "take_profit_pct": KR_V3_TAKE_PROFIT_PCT,
            "take_profit_price": clean_number(target_price),
            "opened_at": p.get("opened_at"),
            "held_business_days": held_days,
            "exit_rule_days": KR_V3_EXIT_DAYS,
            "exit_remaining_days": remaining,
            "exit_due": None if held_days is None else held_days >= KR_V3_EXIT_DAYS,
            "day_count_basis": "business-days-weekday-only",
        })
    return holdings, unset, sources


def _kr_v3_track(portfolio: dict, raw: dict, today: date) -> dict:
    scope = _track_scope(portfolio, "kr_v3_shadow", raw)
    sources: dict[str, str] = {}
    unset: list[str] = []

    def record(path: str, ok: bool) -> None:
        sources[path] = "recorded" if ok else "unset"
        if not ok:
            unset.append(path)

    dry_run = raw.get("dry_run")
    record("kr_v3_shadow.dry_run", dry_run is not None)
    kill_switch = raw.get("kill_switch_passed")
    record("kr_v3_shadow.kill_switch_passed", kill_switch is not None)
    as_of = raw.get("as_of")
    record("kr_v3_shadow.as_of", as_of is not None)

    cash_weight = _weight(scope["cash"], scope["total"])
    sources["kr_v3_shadow.cash_weight"] = "computed" if cash_weight is not None else "unset"
    if cash_weight is None:
        unset.append("kr_v3_shadow.cash_weight")

    raw_signals = raw.get("signals") if isinstance(raw.get("signals"), dict) else {}
    signals: dict[str, dict] = {}
    for letter in ("A", "B", "C"):
        item = raw_signals.get(letter)
        if isinstance(item, dict) and (item.get("signal") is not None
                                       or item.get("no_entry_reason") is not None):
            signals[letter] = {
                "signal": item.get("signal"),
                "no_entry_reason": item.get("no_entry_reason"),
                "source": "recorded",
            }
            sources[f"kr_v3_shadow.signals.{letter}"] = "recorded"
        else:
            signals[letter] = {"signal": None, "no_entry_reason": None, "source": "unset"}
            sources[f"kr_v3_shadow.signals.{letter}"] = "unset"
            unset.append(f"kr_v3_shadow.signals.{letter}")

    holdings, holding_unset, holding_sources = _kr_v3_holdings(scope, today)
    unset.extend(holding_unset)
    sources.update(holding_sources)

    if dry_run is True:
        badge = "DRY_RUN"
    elif dry_run is False:
        badge = "실주문"
    else:
        badge = "DRY_RUN 미확인"

    return {
        "id": "kr_v3_shadow",
        "label": TRACK_LABELS["kr_v3_shadow"],
        "badge": badge,
        "dry_run": dry_run,
        "kill_switch_passed": kill_switch,
        "kill_switch_reason": raw.get("kill_switch_reason"),
        "currency": scope["currency"],
        "cash": clean_number(scope["cash"]),
        "cash_source": scope["cash_source"],
        "cash_weight": cash_weight,
        "holdings": holdings,
        "signals": signals,
        "as_of": as_of,
        "bridge": raw.get("bridge") if isinstance(raw.get("bridge"), dict) else None,
        "reason": scope["issue"],
        "sources": sources,
        "unset": unset,
    }


def _protina_track(portfolio: dict, raw: dict, today: date) -> dict:
    scope = _track_scope(portfolio, "protina_8", raw)
    sources: dict[str, str] = {}
    unset: list[str] = []

    mode = raw.get("mode")
    sources["protina_8.mode"] = "recorded" if mode is not None else "unset"
    if mode is None:
        unset.append("protina_8.mode")

    market = raw.get("market") if isinstance(raw.get("market"), dict) else {}
    kosdaq_close = market.get("kosdaq_close")
    kosdaq_ma60 = market.get("kosdaq_ma60")
    market_pass = None
    if kosdaq_close is not None and kosdaq_ma60 is not None:
        market_pass = float(kosdaq_close) > float(kosdaq_ma60)
        sources["protina_8.filters.market.kosdaq_above_ma60"] = "computed"
    else:
        sources["protina_8.filters.market.kosdaq_above_ma60"] = "unset"
        unset.append("protina_8.filters.market.kosdaq_above_ma60")

    alignment = raw.get("stock_alignment_passed")
    sources["protina_8.filters.stock_alignment_passed"] = "recorded" if alignment is not None else "unset"
    if alignment is None:
        unset.append("protina_8.filters.stock_alignment_passed")

    overheat = raw.get("overheat_passed")
    sources["protina_8.filters.overheat_passed"] = "recorded" if overheat is not None else "unset"
    if overheat is None:
        unset.append("protina_8.filters.overheat_passed")

    exit_days = int(raw.get("exit_days") or PROTINA_EXIT_DAYS)
    sources["protina_8.exit_days"] = "recorded" if raw.get("exit_days") is not None else "rule"

    cash_weight = _weight(scope["cash"], scope["total"])
    sources["protina_8.cash_weight"] = "computed" if cash_weight is not None else "unset"
    if cash_weight is None:
        unset.append("protina_8.cash_weight")

    holdings: list[dict] = []
    for p in scope["positions"]:
        code = p["code"]
        avg = float(p["avg_price"])
        stop_price = p.get("stop_price")
        last_price = p.get("last_price")
        r_multiple = None
        if stop_price is not None and last_price is not None and avg > float(stop_price):
            risk = avg - float(stop_price)
            r_multiple = round((float(last_price) - avg) / risk, 2)
        sources[f"protina_8.holdings.{code}.r_multiple"] = "computed" if r_multiple is not None else "unset"
        if r_multiple is None:
            unset.append(f"protina_8.holdings.{code}.r_multiple")

        opened = parse_date(p.get("opened_at"))
        held_days = business_days_between(opened, today) if opened else None
        remaining = max(0, exit_days - held_days) if held_days is not None else None
        if held_days is None:
            unset.append(f"protina_8.holdings.{code}.held_business_days")
        sources[f"protina_8.holdings.{code}.held_business_days"] = (
            "computed" if held_days is not None else "unset")

        holdings.append({
            "code": code,
            "name": p.get("name") or code,
            "qty": p["qty"],
            "avg_price": p["avg_price"],
            "last_price": last_price,
            "stop_price": stop_price,
            "r_multiple": r_multiple,
            "breakeven_at_1r": None if r_multiple is None else r_multiple >= 1.0,
            "half_profit_at_2r": None if r_multiple is None else r_multiple >= 2.0,
            "opened_at": p.get("opened_at"),
            "held_business_days": held_days,
            "exit_rule_days": exit_days,
            "exit_remaining_days": remaining,
            "exit_due": None if held_days is None else held_days >= exit_days,
            "day_count_basis": "business-days-weekday-only",
        })

    mode_label = {"shadow": "섀도", "paper": "모의", "live": "실주문"}.get(str(mode), "미확인")

    watchlist: list[dict] = []
    for w in raw.get("watchlist") or []:
        if not isinstance(w, dict) or not w.get("code"):
            continue
        watchlist.append({
            "code": str(w["code"]),
            "name": w.get("name") or str(w["code"]),
            "market": w.get("market") or "KOSDAQ",
            "close": w.get("close"),
            "atr14_pct": w.get("atr14_pct"),
            "turnover_krw": w.get("turnover_krw"),
            "note": w.get("note") or "",
        })

    return {
        "id": "protina_8",
        "label": TRACK_LABELS["protina_8"],
        "badge": "모의·섀도 전용",
        "mode": mode,
        "mode_label": mode_label,
        "currency": scope["currency"],
        "cash": clean_number(scope["cash"]),
        "cash_source": scope["cash_source"],
        "filters": {
            "market": {
                "kosdaq_close": clean_number(kosdaq_close),
                "kosdaq_ma60": clean_number(kosdaq_ma60),
                "kosdaq_above_ma60": market_pass,
            },
            "stock_alignment_passed": alignment,
            "overheat_passed": overheat,
        },
        "cash_weight": cash_weight,
        "holdings": holdings,
        "watchlist": watchlist,
        "as_of": raw.get("as_of"),
        "reason": scope["issue"],
        "sources": sources,
        "unset": unset,
    }


def _account_summary(portfolio: dict) -> dict:
    """통화별 평가액만 낸다. 서로 다른 통화를 더한 '총액'은 만들지 않는다."""
    by_currency: dict[str, float] = {}
    unpriced: list[str] = []
    for p in portfolio.get("positions") or []:
        lp = p.get("last_price")
        if lp is None:
            unpriced.append(p["code"])
            continue
        currency = _currency_of(p["code"])
        by_currency[currency] = by_currency.get(currency, 0.0) + float(p["qty"]) * float(lp)
    return {
        "currency": str(portfolio.get("currency") or "KRW").upper(),
        "cash": clean_number(float(portfolio.get("cash") or 0)),
        "positions_value": {k: clean_number(v) for k, v in sorted(by_currency.items())},
        "unpriced_codes": unpriced,
        "source": "computed" if not unpriced else "partial",
    }


def build_track_states(portfolio: dict, today: date | None = None) -> dict:
    """portfolio.json 에 기록된 값 + 순수 계산만으로 세 트랙 상태를 만든다."""
    today = today or today_kst()
    tracks_raw = portfolio.get("tracks") if isinstance(portfolio.get("tracks"), dict) else {}

    def block(track_id: str) -> dict:
        value = tracks_raw.get(track_id)
        return value if isinstance(value, dict) else {}

    return {
        "us_a_65_35": _us_a_track(portfolio, block("us_a_65_35"), today),
        "kr_v3_shadow": _kr_v3_track(portfolio, block("kr_v3_shadow"), today),
        "protina_8": _protina_track(portfolio, block("protina_8"), today),
        "account": _account_summary(portfolio),
        "updated_at": portfolio.get("updated_at"),
    }


# ---------------------------------------------------------------------------
# 입력 파싱
# ---------------------------------------------------------------------------


def parse_codes(raw: str | None) -> tuple[list[str], list[str]]:
    codes: list[str] = []
    errors: list[str] = []
    for token in (raw or "").split(","):
        code = token.strip()
        if not code:
            continue
        if not CODE_RE.match(code):
            errors.append(f"종목코드 형식이 올바르지 않습니다: {code}")
            continue
        code = code.upper()
        if code not in codes:
            codes.append(code)
    if not codes and not errors:
        errors.append("codes 파라미터가 필요합니다. 예: /api/quote?codes=005930,000660")
    if len(codes) > MAX_CODES_PER_REQUEST:
        errors.append(f"한 번에 {MAX_CODES_PER_REQUEST}개까지 조회할 수 있습니다.")
    return codes, errors


# ---------------------------------------------------------------------------
# 안내 화면 (index.html 이 아직 없을 때)
# ---------------------------------------------------------------------------

NOTICE_HTML = """<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark">
<title>주식 시세·가상추적 · 백엔드</title>
<style>
  :root{--bg:#101114;--card:#191A1F;--line:#2A2C33;--tx:#F2F4F6;--tx2:#B0B8C1;--muted:#8B95A1;--blue:#3182F6;--blue2:#4E8FF9}
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--tx);font-family:Pretendard,-apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Noto Sans KR",system-ui,sans-serif;font-size:15px;line-height:1.6;-webkit-font-smoothing:antialiased}
  main{max-width:560px;margin:0 auto;padding:48px 20px 64px}
  .badge{display:inline-block;font-size:12px;font-weight:700;color:var(--blue2);background:rgba(49,130,246,.12);border:1px solid rgba(49,130,246,.28);border-radius:999px;padding:5px 10px}
  h1{font-size:22px;line-height:1.35;margin:14px 0 6px;letter-spacing:-.02em}
  p{color:var(--tx2);margin:0 0 12px}
  .card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px 18px;margin:18px 0}
  .card h2{font-size:13px;color:var(--muted);margin:0 0 8px;font-weight:700;letter-spacing:.02em}
  code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:13px;color:#C9D7FF;background:rgba(255,255,255,.05);border-radius:6px;padding:2px 6px}
  ul{margin:0;padding-left:18px;color:var(--tx2)}
  li{margin:6px 0}
  a{color:var(--blue2);text-decoration:none}
  .foot{margin-top:26px;font-size:12.5px;color:var(--muted)}
</style>
</head>
<body>
<main>
  <span class="badge">BACKEND · v%s</span>
  <h1>주식 시세·가상추적 백엔드가 실행 중입니다</h1>
  <p>아직 화면(<code>index.html</code>)이 이 폴더에 없습니다. 다크모드 UI 는 조이 PR 로 들어올 예정이고, 지금은 API 만 동작합니다.</p>

  <div class="card">
    <h2>API</h2>
    <ul>
      <li><a href="/api/portfolio">GET /api/portfolio</a> — 가상 포트폴리오 + 트랙 3종 상태</li>
      <li><code>POST /api/portfolio</code> — 가상 포트폴리오 저장</li>
      <li><a href="/api/quote?codes=005930,SPYM">GET /api/quote?codes=005930,SPYM</a> — 공개 시세 조회</li>
      <li><a href="/api/health">GET /api/health</a> — 상태·시세 소스 확인</li>
    </ul>
  </div>

  <div class="card">
    <h2>시세 소스</h2>
    <p style="margin:0">국내 6자리는 네이버 polling API, 그 외 티커는 Yahoo chart API 에서 받아옵니다. 값은 소스가 준 그대로이며, 실패하면 <code>ok: false</code> 와 사유를 돌려줍니다.</p>
  </div>

  <p class="foot">실제 주문·계좌 접속은 하지 않습니다. 모든 숫자는 가상 기록입니다.</p>
</main>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# 앱
# ---------------------------------------------------------------------------


def create_app(config: dict | None = None) -> Flask:
    app = Flask(__name__, static_folder=None)
    app.config.update(MAX_CONTENT_LENGTH=MAX_BODY_BYTES, JSON_SORT_KEYS=False)
    app.json.ensure_ascii = False
    if config:
        app.config.update(config)

    portfolio_file = Path(app.config.get("PORTFOLIO_FILE") or PORTFOLIO_FILE)
    seed_config = app.config.get("SEED_PORTFOLIO", SEED_PORTFOLIO)
    seed = seed_config if isinstance(seed_config, dict) and seed_config else None
    ttl = int(app.config.get("QUOTE_TTL_SECONDS") or QUOTE_TTL_SECONDS)
    provider = app.config.get("QUOTE_PROVIDER") or build_quote_provider()
    cache = QuoteCache(ttl)

    bridge_enabled = app.config.get("KIS_BRIDGE_ENABLED")
    if bridge_enabled is None:
        bridge_enabled = os.environ.get("STOCK_TRACKER_KIS_BRIDGE", "1").strip().lower() \
            not in ("0", "off", "false", "no", "")
    bridge_override = app.config.get("KIS_BRIDGE_SYNC")  # 테스트·대체용 콜러블

    app.extensions["stock_tracker"] = {
        "portfolio_file": portfolio_file,
        "quote_provider": provider,
        "quote_cache": cache,
    }

    # 미니앱 화면은 같은 오리진의 상대경로(api/...)로 부른다. 다른 오리진에서
    # 열어 보는 경우를 위해 읽기 응답에만 열어 두고, 의존성(flask-cors)은 쓰지 않는다.
    @app.after_request
    def allow_cors(response):  # noqa: ANN001
        response.headers.setdefault("Access-Control-Allow-Origin", "*")
        return response

    @app.route("/api/<path:_path>", methods=["OPTIONS"])
    def api_preflight(_path: str):
        response = app.make_response(("", 204))
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Accept, Content-Type"
        return response

    def api_error(status: int, message: str, **extra):
        body = {"ok": False, "error": message}
        body.update(extra)
        return jsonify(body), status

    @app.errorhandler(404)
    def handle_404(exc):  # noqa: ANN001
        if request.path.startswith("/api/"):
            return api_error(404, "없는 엔드포인트입니다.")
        return NOTICE_HTML_BODY, 404

    @app.errorhandler(405)
    def handle_405(exc):  # noqa: ANN001
        return api_error(405, "허용되지 않은 메서드입니다.")

    @app.errorhandler(413)
    def handle_413(exc):  # noqa: ANN001
        return api_error(413, "요청 본문이 너무 큽니다.")

    @app.errorhandler(500)
    def handle_500(exc):  # noqa: ANN001
        return api_error(500, "서버 내부 오류입니다.", source="server")

    # ----- 화면 -----

    @app.get("/")
    def index():
        index_file = BASE_DIR / "index.html"
        if index_file.exists():
            return send_from_directory(BASE_DIR, "index.html")
        return NOTICE_HTML_BODY

    @app.get("/healthz")
    def healthz():
        return jsonify({"ok": True})

    # ----- 포트폴리오 -----

    # ----- 초기 데이터 (피클 미니앱이 window.initialData 로 화면에 바로 건네준다) -----

    def bridge_sync_result() -> dict | None:
        """kis-bridge 동기화. 어떤 실패도 응답을 막지 않고 직전 캐시로 돌린다."""
        if not bridge_enabled:
            return None
        try:
            result = bridge_override() if callable(bridge_override) else sync_kis_bridge()
            return result if isinstance(result, dict) else None
        except Exception as exc:  # noqa: BLE001
            log.warning("kis-bridge 동기화를 건너뛰었습니다: %s", exc)
            return _read_bridge_cache()

    def portfolio_payload() -> dict:
        portfolio, exists, seeded = load_portfolio(portfolio_file, seed)
        bridge_cache = bridge_sync_result()
        if bridge_enabled:
            try:
                bridge = apply_bridge_to_portfolio(portfolio, bridge_cache)
            except Exception as exc:  # noqa: BLE001 - 반영 실패도 200 응답 유지
                log.warning("kis-bridge 반영에 실패했습니다: %s", exc)
                bridge = _bridge_view(bridge_cache)
        else:
            bridge = {"provider": "google-drive", "folder": "kis-bridge", "enabled": False}
        return {
            "ok": True,
            "exists": exists,
            "seeded": seeded,
            "portfolio": portfolio,
            "tracks": build_track_states(portfolio),
            "bridge": bridge,
        }

    @app.get("/api/load")
    def load_initial():
        # 매번 바뀌는 값(실행 시각·시세 시각)을 넣지 않는다. 그래야 앱이 저장해 둔
        # 초기 데이터와 비교해 필요할 때만 새로고침을 제안할 수 있다.
        try:
            return jsonify(portfolio_payload())
        except ValueError as exc:
            return api_error(500, str(exc), source="portfolio-file")

    @app.get("/api/portfolio")
    def get_portfolio():
        try:
            return jsonify(portfolio_payload())
        except ValueError as exc:
            return api_error(500, str(exc), source="portfolio-file")

    @app.post("/api/portfolio")
    def post_portfolio():
        payload = request.get_json(silent=True)
        if payload is None:
            return api_error(400, "JSON 본문이 필요합니다.", errors=["본문을 JSON 으로 보내주세요."])
        normalized, errors = _validate_portfolio(payload)
        if errors or normalized is None:
            return api_error(400, "포트폴리오 형식이 올바르지 않습니다.", errors=errors)
        try:
            saved = save_portfolio(portfolio_file, normalized)
        except OSError as exc:
            return api_error(500, f"포트폴리오를 저장하지 못했습니다: {exc}", source="portfolio-file")
        return jsonify({"ok": True, "portfolio": saved, "tracks": build_track_states(saved)})

    # ----- 시세 -----

    @app.get("/api/quote")
    def get_quote():
        codes, errors = parse_codes(request.args.get("codes"))
        if errors:
            return api_error(400, "요청이 올바르지 않습니다.", errors=errors)

        if not getattr(provider, "configured", False):
            return api_error(
                503,
                "시세 소스가 설정되지 않았습니다. QuoteProvider 구현을 붙이고 "
                "STOCK_TRACKER_QUOTE_PROVIDER 를 지정하면 켜집니다.",
                source=getattr(provider, "name", "unconfigured"),
                configured=False,
                ttl_seconds=ttl,
                quotes=[],
                errors=["시세 소스 미설정"],
            )

        cached, missing = cache.split(codes)
        errors = []
        fetched: dict[str, dict] = {}
        source = getattr(provider, "name", "unknown")

        if missing:
            try:
                fetched = provider.fetch(missing)
                if not isinstance(fetched, dict):
                    raise QuoteProviderError("시세 소스 응답 형식이 올바르지 않습니다.")
            except QuoteProviderNotConfigured:
                return api_error(503, "시세 소스가 아직 설정되지 않았습니다.",
                                 source=source, configured=False, ttl_seconds=ttl, quotes=[])
            except Exception as exc:  # noqa: BLE001 - 소스별 예외를 한 곳에서 처리
                log.warning("시세 조회 실패: %s", exc)
                return api_error(502, f"시세 소스를 호출하지 못했습니다: {exc}",
                                 source=source, configured=True, ttl_seconds=ttl, quotes=[])

            clean: dict[str, dict] = {}
            for code, quote in fetched.items():
                if not isinstance(quote, dict) or quote.get("price") is None:
                    errors.append(f"{code} 의 시세 응답이 올바르지 않습니다.")
                    continue
                item = dict(quote)
                item.update({"code": code, "cached": False})
                clean[code] = item
            cache.store(clean)
            fetched = clean

        deep_errors = getattr(provider, "last_errors", {}) or {}
        quotes = []
        for code in codes:
            quote = fetched.get(code) or cached.get(code)
            if quote is None:
                reason = deep_errors.get(code)
                errors.append(f"{code} 의 시세를 받지 못했습니다" + (f": {reason}" if reason else "."))
                continue
            quotes.append(dict(quote, code=code))

        return jsonify({
            "ok": True,
            "source": source,
            "configured": True,
            "ttl_seconds": ttl,
            "fetched_at": iso_now(),
            "quotes": quotes,
            "errors": errors,
        })

    @app.get("/api/health")
    def health():
        cached_bridge = _read_bridge_cache() if bridge_enabled else None
        kr_entry = _bridge_cached_entry(cached_bridge, "kr_shadow") or {}
        us_entry = _bridge_cached_entry(cached_bridge, "us_paper") or {}
        return jsonify({
            "ok": True,
            "app": APP_NAME,
            "version": APP_VERSION,
            "time": iso_now(),
            "quote_provider": getattr(provider, "name", "unknown"),
            "quote_configured": bool(getattr(provider, "configured", False)),
            "quote_ttl_seconds": ttl,
            "portfolio_file": str(portfolio_file),
            "portfolio_exists": portfolio_file.exists(),
            "index_html": (BASE_DIR / "index.html").exists(),
            "bridge": {
                "enabled": bool(bridge_enabled),
                "cache_file": str(bridge_cache_path()),
                "ttl_seconds": BRIDGE_SYNC_TTL_SECONDS,
                "synced_at": (cached_bridge or {}).get("synced_at"),
                "ok": (cached_bridge or {}).get("ok"),
                "errors": (cached_bridge or {}).get("errors") or [],
                "kr_shadow_file": kr_entry.get("file"),
                "kr_shadow_modified": kr_entry.get("modified"),
                "kr_shadow_stale": bool(kr_entry.get("stale")),
                "us_paper_files": us_entry.get("files"),
            },
        })

    return app


NOTICE_HTML_BODY = NOTICE_HTML % APP_VERSION

app = create_app()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "5000"))
    app.run(host=host, port=port, debug=False)
