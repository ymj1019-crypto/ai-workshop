#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v3 스캐너 — KIS 순위 API 파라미터·유량 제어·오류 분기·L1/L2 필터.

이 모듈은 **네트워크를 직접 호출하지 않습니다.** 집 PC의 실행기(auto_trader)가
REST 호출을 감쌀 때 쓰는 계산·정책만 모아 둔 모듈이며, 표준 라이브러리만 씁니다.
그래서 단위 테스트에서 가짜 함수만 주입하면 실제 API 없이 전부 검증할 수 있습니다.

포함
  1) 순위 API 파라미터 빌더 — 거래대금순위(FHPST01710000), 등락률순위(FHPST01700000),
     체결강도순위(FHPST01680000). 5~6콜로 장중 후보를 만드는 L2 스캔용.
  2) TokenBucket — 앱키 단위 유량 제어(실전 14/s·burst 3, 신규 2/s·burst 1, 모의 1/s).
  3) 오류 분류 — EGW00201(초당 초과)·EGW00300(라우팅)·HTTP 429/5xx는 지수 백오프+지터,
     EGW00123(토큰 만료)은 토큰 재발급, MCA05918(조회 결과 없음)은 **정상 빈 목록**.
  4) TokenManager — EGW00123 대응 Single-flight. 동시에 여러 호출이 만료를 만나도
     1회만 발급하고, 직전 발급 60초 이내면 쿨다운을 기다립니다(무한 루프 방지 상한 1회).
  5) OrderRetryGuard — 주문 타임아웃·5xx 재전송 **전에** 당일 주문체결조회로 접수 여부를
     확인해 중복 체결을 막습니다.
  6) L1/L2 필터 — 가격 5,000~150,000원, 상한가 근처(+25% 이상) 제외, 유동성·상장일 필터,
     여러 순위 소스의 합집합·중복 가산.

주의
  - 순위 API 파라미터는 공식 예제 저장소(koreainvestment/open-trading-api,
    `examples_llm/domestic_stock/{volume_rank,fluctuation,volume_power}`) 규격에 맞췄습니다
    (2026-12-24 확인 — PR #59의 `kis-intraday-breakout/intraday/scanner.py`와 같은 규격).
  - `FID_TRGT_EXLS_CLS_CODE`(10자리 제외 코드)의 자릿수 순서는 공식 예제 도큐스트링 기준으로
    1 투자위험/경고/주의 · 2 관리종목 · 3 정리매매 · 4 불성실공시 · 5 우선주 · 6 거래정지 ·
    7 ETF · 8 ETN · 9 신용주문불가 · 10 SPAC 입니다. 기본값 `0000001101`은 7·8·10번째
    (ETF·ETN·SPAC)만 1로 둔 **현금 전용 정책**(9 신용주문불가 제외 안 함)이며, PR #59의
    `0000001111`과는 9번째 비트 하나만 다릅니다. 실호출 대조는 아직 이 값 그대로입니다
    (2026-12-05 점점 `run_check` 거래대금 순위 1회에서 30건 수신).
  - 유량·한도는 2026-12-04 확인 기준입니다. 정책이 바뀌면 RATE_PROFILES만 고치면 됩니다.
"""
from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass
from typing import Optional

# ---------------- KIS 엔드포인트·TR ----------------
KIS_BASE_URL = "https://openapi.koreainvestment.com:9443"

TR_VOLUME_RANK = "FHPST01710000"     # 거래량/거래대금 순위 (volume-rank)
TR_FLUCTUATION = "FHPST01700000"     # 등락률 순위 (fluctuation)
TR_VOLUME_POWER = "FHPST01680000"    # 체결강도 상위 (volume-power)

PATH_VOLUME_RANK = "/uapi/domestic-stock/v1/quotations/volume-rank"
PATH_FLUCTUATION = "/uapi/domestic-stock/v1/ranking/fluctuation"
PATH_VOLUME_POWER = "/uapi/domestic-stock/v1/ranking/volume-power"

MARKET_KOSPI = "0001"
MARKET_KOSDAQ = "1001"
MARKET_ALL = "0000"

# L1/L2 기본 필터 값 (설계 기준 가정치)
PRICE_MIN = 5_000
PRICE_MAX = 150_000
MAX_CHANGE_PCT = 25.0          # 상한가(+30%) 근처는 다음 날 갭·VI 위험이 커서 제외
MIN_TURNOVER_EOK = 50.0        # 20일 평균 거래대금 50억 원
MIN_HISTORY_DAYS = 60          # 상장·거래 이력 60거래일

# 대상 제외 구분 코드(10자리, 제외할 자리에 1) — 공식 예제 저장소 도큐스트링 기준 자리 순서:
#   1 투자위험/경고/주의, 2 관리종목, 3 정리매매, 4 불성실공시, 5 우선주, 6 거래정지,
#   7 ETF, 8 ETN, 9 신용주문불가, 10 SPAC
# `0000001101` = 7 ETF · 8 ETN · 10 SPAC 제외, 9 신용주문불가는 제외하지 않음.
# v3는 현금 전용(신용 주문 없음)이라 9번째 비트는 의미가 없어 0으로 둔다 — PR #59(인트라데이)의
# `0000001111`(9 신용주문불가까지 제외)과의 차이는 이 9번째 비트 하나뿐인 **의도적 정책 차이**다.
EXCLUDE_CODE_DEFAULT = "0000001101"

# 공식 예제 규격 상수 (2026-12-24 koreainvestment/open-trading-api 확인)
# 등락률 순위(FHPST01700000): FID_RANK_SORT_CLS_CODE 길이 2 — "0": 상승율순.
# 4자리 "0000" 은 2026-12-24 집 PC 실호출에서
# `OPSQ2002 ERROR INVALID INPUT_FILED_SIZE [FID_RANK_SORT_CLS_CODE] [4]` 로 거절됐다.
FLUCTUATION_RANK_SORT_UP = "0"
# 공식 문서가 0:전체 만 정의하는 칸 — 등락률 순위의 FID_INPUT_CNT_1·FID_TRGT_CLS_CODE·
# FID_DIV_CLS_CODE, 체결강도 상위의 FID_TRGT_CLS_CODE·FID_TRGT_EXLS_CLS_CODE.
RANK_TRGT_ALL = "0"


def _volume_floor(min_volume):
    """`FID_VOL_CNT`(거래량 ~ 하한, 주) — 0 이면 공란(전체 거래량)."""
    floor = int(min_volume)
    if floor < 0:
        raise ValueError("min_volume은 0 이상이어야 합니다.")
    return str(floor) if floor > 0 else ""


# ---------------- 1) 순위 API 파라미터 빌더 ----------------
def volume_rank_params(market=MARKET_KOSPI, *, limit=30, sort="value",
                       price_min=PRICE_MIN, price_max=PRICE_MAX,
                       exclude_code=EXCLUDE_CODE_DEFAULT,
                       apply_price_filter=True, min_volume=0):
    """거래대금 순위(FHPST01710000) 파라미터 — 공식 「거래량순위[v1_국내주식-047]」.

    sort="value"  → FID_BLNG_CLS_CODE=3 (거래금액순, 주력)
    sort="growth" → FID_BLNG_CLS_CODE=1 (거래증가율순, 보조 트리거)
    apply_price_filter=False면 가격 하한·상한을 공란으로 보내고 로컬에서 거릅니다.

    `FID_VOL_CNT` 는 **거래량 하한(주)** 이며 전체 대상일 때는 공란입니다. 예전에는 후보 수
    상한 `limit`(30)을 넣어 "최소 거래량 30주" 필터가 됐습니다. 이제 `min_volume`(기본 0 =
    공란)을 보내고 후보 수 상한은 호출부가 로컬에서 거릅니다. `limit` 인자는 기존 호출부
    호환용으로 남겨 둡니다(요청 파라미터에는 쓰지 않음).
    * `FID_TRGT_CLS_CODE` — 9자리 비트열(증거금 30/40/50/60/100%, 신용보증금 30/40/50/60%) `111111111`.
    * `FID_TRGT_EXLS_CLS_CODE` — 10자리 비트열, 기본 `exclude_code`(ETF·ETN·SPAC 제외).
    """
    if sort not in ("value", "growth"):
        raise ValueError("sort는 'value' 또는 'growth'입니다.")
    return {
        "FID_COND_MRKT_DIV_CODE": "J",
        "FID_COND_SCR_DIV_CODE": "20171",
        "FID_INPUT_ISCD": market,
        "FID_DIV_CLS_CODE": "1",                 # 보통주
        "FID_BLNG_CLS_CODE": "3" if sort == "value" else "1",
        "FID_TRGT_CLS_CODE": "111111111",
        "FID_TRGT_EXLS_CLS_CODE": exclude_code,
        "FID_INPUT_PRICE_1": str(int(price_min)) if apply_price_filter else "",
        "FID_INPUT_PRICE_2": str(int(price_max)) if apply_price_filter else "",
        "FID_VOL_CNT": _volume_floor(min_volume),
        "FID_INPUT_DATE_1": "",
    }


def fluctuation_params(market=MARKET_KOSPI, *, limit=30, rate_min=0.0, rate_max=MAX_CHANGE_PCT,
                       price_min=PRICE_MIN, price_max=PRICE_MAX,
                       exclude_code=EXCLUDE_CODE_DEFAULT):
    """등락률 순위(FHPST01700000) 파라미터 — 공식 「국내주식 등락률 순위[v1_국내주식-088]」.

    * `FID_RANK_SORT_CLS_CODE` — 공식 길이 2, `"0"` 상승율순(1 하락율순 2 시가대비상승율
      3 시가대비하락율 4 변동율). 4자리 `"0000"` 은 실호출에서 OPSQ2002 로 거절됐습니다.
    * `FID_PRC_CLS_CODE="1"` — **전일 종가 대비**(0 저가 대비). 기본값 0에 두면 의도한
      정렬이 아니므로 반드시 1로 고정합니다.
    * `FID_INPUT_CNT_1="0"` — 공식 예제 값(전체). 응답은 한 번에 최대 30건입니다.
      `limit` 인자는 기존 호출부 호환용으로 남겨 둡니다(요청 파라미터에는 쓰지 않음).
    * `FID_TRGT_CLS_CODE`·`FID_DIV_CLS_CODE` — 공식 문서가 `0:전체` 만 정의하는 칸.
    * `FID_VOL_CNT=""` — 전체 거래량. `FID_RSFL_RATE1/2` — 등락률 하한/상한(%).
    * `FID_TRGT_EXLS_CLS_CODE` — `exclude_code`(거래량순위와 같은 10자리 비트열).
    """
    return {
        "FID_COND_MRKT_DIV_CODE": "J",
        "FID_COND_SCR_DIV_CODE": "20170",
        "FID_INPUT_ISCD": market,
        "FID_RANK_SORT_CLS_CODE": FLUCTUATION_RANK_SORT_UP,
        "FID_INPUT_CNT_1": RANK_TRGT_ALL,
        "FID_RSFL_RATE1": "%.2f" % float(rate_min),
        "FID_RSFL_RATE2": "%.2f" % float(rate_max),
        "FID_PRC_CLS_CODE": "1",
        "FID_INPUT_PRICE_1": str(int(price_min)),
        "FID_INPUT_PRICE_2": str(int(price_max)),
        "FID_VOL_CNT": "",
        "FID_TRGT_CLS_CODE": RANK_TRGT_ALL,
        "FID_TRGT_EXLS_CLS_CODE": exclude_code,
        "FID_DIV_CLS_CODE": RANK_TRGT_ALL,
    }


def volume_power_params(market=MARKET_ALL, *, limit=30,
                        price_min=PRICE_MIN, price_max=PRICE_MAX,
                        div_cls_code="1", min_volume=0):
    """체결강도 상위(FHPST01680000) 파라미터 — 공식 「국내주식 체결강도 상위[v1_국내주식-101]」.

    공식 파라미터 9개: 시장·화면(20168)·종목코드·분류(`FID_DIV_CLS_CODE`, 기본 1 보통주 —
    거래량순위와 같은 분류)·가격1/2·거래량(`FID_VOL_CNT`, 거래량 ~)·대상·제외(둘 다 `0:전체`).
    예전 요청에는 규격 밖 `FID_INPUT_CNT_1` 이 들어가고 `FID_VOL_CNT`·`FID_DIV_CLS_CODE`·
    대상/제외가 빠져 있었습니다(OPSQ2002 잠재 원인). `limit` 인자는 기존 호출부 호환용으로
    남겨 둡니다(요청 파라미터에는 쓰지 않음).
    """
    return {
        "FID_COND_MRKT_DIV_CODE": "J",
        "FID_COND_SCR_DIV_CODE": "20168",
        "FID_INPUT_ISCD": market,
        "FID_DIV_CLS_CODE": str(div_cls_code),
        "FID_INPUT_PRICE_1": str(int(price_min)),
        "FID_INPUT_PRICE_2": str(int(price_max)),
        "FID_VOL_CNT": _volume_floor(min_volume),
        "FID_TRGT_CLS_CODE": RANK_TRGT_ALL,
        "FID_TRGT_EXLS_CLS_CODE": RANK_TRGT_ALL,
    }


def scan_requests(markets=(MARKET_KOSPI, MARKET_KOSDAQ), *, limit=30,
                  include_strength=True, include_growth=False):
    """장중 1회 스캔에 보낼 (TR ID, 경로, 파라미터) 목록. 4~6콜을 넘지 않게 만듭니다."""
    reqs = []
    for m in markets:
        reqs.append((TR_VOLUME_RANK, PATH_VOLUME_RANK, volume_rank_params(m, limit=limit)))
    if include_growth:
        reqs.append((TR_VOLUME_RANK, PATH_VOLUME_RANK,
                     volume_rank_params(MARKET_KOSPI, limit=limit, sort="growth")))
    for m in markets:
        reqs.append((TR_FLUCTUATION, PATH_FLUCTUATION, fluctuation_params(m, limit=limit)))
    if include_strength:
        reqs.append((TR_VOLUME_POWER, PATH_VOLUME_POWER, volume_power_params(MARKET_ALL, limit=limit)))
    return reqs


# ---------------- 2) 유량 제어 ----------------
# 프로파일: (초당 토큰, 버스트)
RATE_PROFILES = {
    "live": (14.0, 3),    # 실전 18/s에서 20% 여유
    "new3d": (2.0, 1),    # 신규 신청 후 3일 (초당 3건에서 여유)
    "paper": (1.0, 1),    # 모의 1/s
}


class TokenBucket:
    """앱키 하나에 붙는 단일 지점 유량 제한기.

    rate(초당 토큰), burst(순간 허용)를 지키며 acquire()가 필요하면 잠들었다 깹니다.
    clock/sleeper를 주입할 수 있어 단위 테스트에서 시간을 가짜로 흘려보낼 수 있습니다.
    """

    def __init__(self, rate=14.0, burst=3, clock=None, sleeper=None):
        if rate <= 0:
            raise ValueError("rate는 0보다 커야 합니다.")
        if burst <= 0:
            raise ValueError("burst는 0보다 커야 합니다.")
        self.rate = float(rate)
        self.burst = float(burst)
        self._clock = clock or time.monotonic
        self._sleep = sleeper or time.sleep
        self._tokens = float(burst)
        self._last = self._clock()

    def _refill(self):
        now = self._clock()
        elapsed = now - self._last
        if elapsed > 0:
            self._tokens = min(self.burst, self._tokens + elapsed * self.rate)
            self._last = now

    def try_acquire(self, tokens=1):
        """기다리지 않고 즉시 가능한지 확인합니다."""
        if tokens > self.burst:
            raise ValueError("burst보다 큰 토큰은 한 번에 받을 수 없습니다.")
        self._refill()
        if self._tokens >= tokens:
            self._tokens -= tokens
            return True
        return False

    def acquire(self, tokens=1):
        """토큰을 얻을 때까지 기다립니다. 실제로 기다린 총 시간(초)을 돌려줍니다."""
        if tokens > self.burst:
            raise ValueError("burst보다 큰 토큰은 한 번에 받을 수 없습니다.")
        waited = 0.0
        while True:
            self._refill()
            if self._tokens >= tokens:
                self._tokens -= tokens
                return waited
            need = (tokens - self._tokens) / self.rate
            if need <= 0:
                need = 1.0 / self.rate
            self._sleep(need)
            waited += need


def bucket_for_profile(profile="live", clock=None, sleeper=None):
    """프로파일 이름으로 TokenBucket을 만듭니다. 모르는 이름이면 ValueError."""
    if profile not in RATE_PROFILES:
        raise ValueError("알 수 없는 유량 프로파일: %r" % (profile,))
    rate, burst = RATE_PROFILES[profile]
    return TokenBucket(rate=rate, burst=burst, clock=clock, sleeper=sleeper)


# ---------------- 3) 오류 분류·재시도 ----------------
class KisError(Exception):
    """KIS 응답 오류(또는 HTTP 오류)를 담는 기본 예외."""

    def __init__(self, msg_cd="", msg="", http_status=200):
        self.msg_cd = msg_cd
        self.msg = msg
        self.http_status = http_status
        super().__init__("%s %s (HTTP %s)" % (msg_cd, msg, http_status))


class RetryableKisError(KisError):
    """같은 요청을 잠시 뒤 다시 보내면 될 수 있는 오류(EGW00201·EGW00300·429·5xx)."""


class TokenExpiredKisError(KisError):
    """접근토큰 만료(EGW00123). 토큰을 새로 발급받은 뒤 1회만 재시도합니다."""


RETRY_CODES = {"EGW00201", "EGW00300"}
TOKEN_CODES = {"EGW00123"}
EMPTY_CODES = {"MCA05918"}


def classify_response(payload, http_status=200):
    """응답을 'ok'/'empty'/'retry'/'token'/'error'로 분류합니다.

    - HTTP 429 또는 5xx → 'retry'
    - msg_cd가 MCA05918(조회 결과 없음) → 'empty' (정상, 빈 목록으로 처리)
    - 본문이 비었거나 dict가 아니거나 rt_cd가 없으면 'ok'가 아니라 'error'
      (빈 응답·필드 누락을 성공으로 읽지 않는다 — fail-closed)
    - rt_cd == '0' → 'ok'
    - EGW00201/EGW00300 → 'retry', EGW00123 → 'token', 그 밖은 'error'
    """
    if http_status == 429 or http_status >= 500:
        return "retry"
    if not isinstance(payload, dict) or not payload:
        return "error"
    msg_cd = str(payload.get("msg_cd", "") or "")
    if msg_cd in EMPTY_CODES:
        return "empty"
    if msg_cd in RETRY_CODES:
        return "retry"
    if msg_cd in TOKEN_CODES:
        return "token"
    rt_cd = payload.get("rt_cd")
    if rt_cd is None or str(rt_cd).strip() == "":
        # rt_cd 누락/빈 값 — 빈 응답을 'rt_cd 기본값 0(ok)' 으로 오분류하던 경로
        return "error"
    if str(rt_cd).strip() == "0":
        return "ok"
    return "error"


def check_response(payload, http_status=200):
    """분류 결과를 돌려주고, 실패면 알맞은 예외를 던집니다. 'ok'/'empty'는 그대로."""
    kind = classify_response(payload, http_status)
    if kind in ("ok", "empty"):
        return kind
    data = payload if isinstance(payload, dict) else {}
    msg_cd = str(data.get("msg_cd", "") or "")
    msg = str(data.get("msg1", "") or data.get("msg", "") or "")
    if kind == "retry":
        raise RetryableKisError(msg_cd, msg, http_status)
    if kind == "token":
        raise TokenExpiredKisError(msg_cd, msg, http_status)
    raise KisError(msg_cd, msg, http_status)


def backoff_delay(attempt, cap=5.0, rand=None):
    """지수 백오프 + 지터. attempt는 0부터.

    min(cap, (2**attempt) * 0.15) + uniform(0, 0.15)
    """
    r = rand or random
    return min(cap, (2 ** attempt) * 0.15) + r.uniform(0, 0.15)


class RetryPolicy:
    """재시도 정책.

    - RetryableKisError(EGW00201·EGW00300·429·5xx): 지수 백오프 후 최대 max_retries회 재시도.
    - TokenExpiredKisError(EGW00123): 토큰을 **1회만** 재발급하고 재시도. 재발급은
      TokenManager가 Single-flight로 처리하므로 동시 호출이 겹쳐도 발급은 한 번입니다.
    - EGW00201에서는 토큰을 건드리지 않습니다(만료가 아닌 유량 초과).
    """

    def __init__(self, max_retries=2, cap=5.0, sleeper=None, rand=None, on_retry=None):
        if max_retries < 0:
            raise ValueError("max_retries는 0 이상입니다.")
        self.max_retries = int(max_retries)
        self.cap = cap
        self._sleep = sleeper or time.sleep
        self._rand = rand
        self._on_retry = on_retry
        self.retry_delays = []          # 테스트·로그용 기록

    def run(self, fn, *, token_manager=None, max_token_refreshes=1):
        attempt = 0
        refreshes = 0
        while True:
            observed = token_manager.current_token() if token_manager is not None else None
            try:
                return fn()
            except TokenExpiredKisError:
                if token_manager is None or refreshes >= max_token_refreshes:
                    raise
                refreshes += 1
                if self._on_retry:
                    self._on_retry("token", 0)
                token_manager.refresh_for(observed)
                continue
            except RetryableKisError:
                if attempt >= self.max_retries:
                    raise
                delay = backoff_delay(attempt, self.cap, self._rand)
                self.retry_delays.append(delay)
                if self._on_retry:
                    self._on_retry("retry", delay)
                self._sleep(delay)
                attempt += 1
                continue


# ---------------- 4) 토큰 단일 발급 ----------------
class TokenManager:
    """접근토큰 캐시 + Single-flight 재발급.

    issuer는 인자 없이 호출되어 새 토큰 문자열을 돌려주는 함수입니다(실제 네트워크는
    실행기가 주입). EGW00123이 여러 스레드에서 동시에 나도 **한 번만** 발급합니다.
    직전 발급으로부터 min_interval_sec(기본 60초)이 지나지 않았으면 그만큼 기다립니다.
    """

    def __init__(self, issuer, *, min_interval_sec=60.0, clock=None, sleeper=None):
        self._issuer = issuer
        self._min_interval = float(min_interval_sec)
        self._clock = clock or time.monotonic
        self._sleep = sleeper or time.sleep
        self._lock = threading.Lock()
        self._token = None
        self._issued_at = None
        self.issuer_calls = 0
        self.cooldown_waits = []        # 테스트·로그용 기록

    def current_token(self):
        with self._lock:
            return self._token

    def ensure(self):
        """토큰이 없으면 발급하고, 있으면 그대로 돌려줍니다."""
        with self._lock:
            if self._token is None:
                return self._issue_locked()
            return self._token

    def refresh_for(self, observed_token):
        """만료를 발견한 호출이 **자기가 쓴 토큰**을 넘겨 재발급을 요청합니다.

        그 사이 다른 호출이 이미 새 토큰을 받았다면(현재 토큰 != 관측 토큰) 발급하지 않고
        새 토큰을 그대로 돌려줍니다. 이중 확인(double-check)으로 Single-flight를 만듭니다.
        """
        with self._lock:
            if self._token is not None and self._token != observed_token:
                return self._token
            return self._issue_locked()

    def _issue_locked(self):
        now = self._clock()
        if self._issued_at is not None:
            elapsed = now - self._issued_at
            if elapsed < self._min_interval:
                wait = self._min_interval - elapsed
                self.cooldown_waits.append(wait)
                self._sleep(wait)
                now = self._clock()
        token = self._issuer()
        self.issuer_calls += 1
        self._token = token
        self._issued_at = self._clock()
        return token


# ---------------- 5) 주문 재전송 가드 ----------------
@dataclass
class OrderAttempt:
    ok: bool
    result: object = None
    resends: int = 0
    reconciled: bool = False        # 타임아웃 뒤 조회로 '이미 접수' 확인
    last_error: object = None


class OrderRetryGuard:
    """주문 타임아웃·5xx 재전송 전에 당일 주문체결조회로 접수 여부를 확인합니다.

    lookup_fn()은 '이미 접수된 주문이 있는가'를 bool로 돌려주는 함수입니다.
    - True  → 재전송하지 않고 reconciled=True로 끝냅니다(중복 체결 방지).
    - False → 미접수이므로 1회 재전송합니다(최대 max_resends회).
    """

    def __init__(self, max_resends=2, sleeper=None, rand=None):
        self.max_resends = int(max_resends)
        self._sleep = sleeper or time.sleep
        self._rand = rand

    @staticmethod
    def _retryable(exc):
        if isinstance(exc, (TimeoutError, ConnectionError)):
            return True
        status = getattr(exc, "http_status", None)
        return status == 429 or (isinstance(status, int) and status >= 500)

    def submit(self, order_fn, lookup_fn):
        resends = 0
        attempt = 0
        while True:
            try:
                return OrderAttempt(ok=True, result=order_fn(), resends=resends)
            except Exception as exc:  # noqa: BLE001 - 분류 후 재던짐
                if not self._retryable(exc):
                    raise
                if lookup_fn():
                    return OrderAttempt(ok=True, result=None, resends=resends,
                                        reconciled=True, last_error=exc)
                if resends >= self.max_resends:
                    raise
                resends += 1
                self._sleep(backoff_delay(attempt, rand=self._rand))
                attempt += 1


# ---------------- 6) L1/L2 필터 ----------------
@dataclass
class FilterParams:
    price_min: int = PRICE_MIN
    price_max: int = PRICE_MAX
    max_change_pct: float = MAX_CHANGE_PCT
    min_change_pct: Optional[float] = None  # None이면 하한 없음(자료에 따라 -15% 옵션)
    min_turnover_eok: float = MIN_TURNOVER_EOK
    min_history_days: int = MIN_HISTORY_DAYS


def l1_pass(price, avg_turnover_eok, history_days, change_pct=None, params=None):
    """L1 장전 필터. (통과 여부, 사유)를 돌려줍니다.

    가격 5,000~150,000원 / 20일 평균 거래대금 50억 원 이상 / 상장 60거래일 이상 /
    당일 등락률 +25% 이상(상한가 근처) 제외. change_pct=None이면 등락률 검사를 건너뜁니다.
    """
    p = params or FilterParams()
    if price is None or price <= 0:
        return False, "가격 없음"
    if price < p.price_min:
        return False, "가격 미달(%d원 < %d원)" % (price, p.price_min)
    if price > p.price_max:
        return False, "가격 초과(%d원 > %d원)" % (price, p.price_max)
    if history_days is not None and history_days < p.min_history_days:
        return False, "상장 이력 부족(%s일 < %s일)" % (history_days, p.min_history_days)
    if avg_turnover_eok is None or avg_turnover_eok < p.min_turnover_eok:
        return False, "유동성 미달(%s억 < %s억)" % (avg_turnover_eok, p.min_turnover_eok)
    if change_pct is not None:
        if change_pct >= p.max_change_pct:
            return False, "상한가 근처 제외(%+.2f%% >= %+.2f%%)" % (change_pct, p.max_change_pct)
        if p.min_change_pct is not None and change_pct <= p.min_change_pct:
            return False, "급락 제외(%+.2f%% <= %+.2f%%)" % (change_pct, p.min_change_pct)
    return True, "통과"


def l2_pass(price, change_pct=None, params=None):
    """L2 장중 필터 — 순위 API 응답에 유동성 통계가 없을 때 쓰는 가격·등락률만 검사."""
    p = params or FilterParams()
    if price is None or price <= 0:
        return False, "가격 없음"
    if price < p.price_min or price > p.price_max:
        return False, "가격대 이탈(%d원)" % price
    if change_pct is not None and change_pct >= p.max_change_pct:
        return False, "상한가 근처 제외(%+.2f%%)" % change_pct
    if change_pct is not None and p.min_change_pct is not None and change_pct <= p.min_change_pct:
        return False, "급락 제외(%+.2f%%)" % change_pct
    return True, "통과"


def merge_candidates(rank_rows_by_source):
    """여러 순위 소스 응답을 합집합으로 합치고, 중복 등장 횟수를 'sources'에 남깁니다.

    rank_rows_by_source: {"거래대금": [{"code":..., "name":..., "price":..., "change_pct":...}, ...],
                          "등락률": [...], "체결강도": [...]}
    같은 종목이 3개 소스 모두에 잡히면 강한 후보로 봅니다.
    """
    merged = {}
    for source, rows in rank_rows_by_source.items():
        for row in rows or []:
            code = str(row.get("code", "")).strip()
            if not code:
                continue
            if code not in merged:
                merged[code] = dict(row)
                merged[code]["code"] = code
                merged[code]["sources"] = []
            elif merged[code].get("price") in (None, 0) and row.get("price"):
                merged[code]["price"] = row["price"]
            if source not in merged[code]["sources"]:
                merged[code]["sources"].append(source)
    return list(merged.values())


def rank_candidates(candidates):
    """중복 소스 수 → 거래대금 → 등락률 순으로 정렬합니다(감시 풀 우선순위)."""
    def key(c):
        return (-len(c.get("sources", [])),
                -(c.get("turnover_eok") or 0.0),
                -(c.get("change_pct") or 0.0))
    return sorted(candidates, key=key)
