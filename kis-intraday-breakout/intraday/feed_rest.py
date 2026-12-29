"""KIS REST **조회 전용** 어댑터 — 현재가·호가, 당일 1분봉 `FHKST03010200`, 일봉.

v0 는 웹소켓 없이 REST 만 쓴다(표준 라이브러리 `urllib`). 이 모듈에는 **주문 경로가 없다**:

* `READ_ONLY_TRS` 화이트리스트 밖의 TR 은 `transport` 가 거부한다.
* 본문(body)을 가진 호출은 거부한다 — 조회는 전부 GET 이다.
* 토큰은 만들지 않는다(POST 없음). `KIS_ACCESS_TOKEN` 환경변수, 또는 스윙 트랙이 발급해
  `state/token_cache.json` 에 남긴 토큰을 **읽기만** 해 쓴다(만료 전일 때만).

그래서 "실주문 transport 미연결"은 설정이 아니라 **코드 구조**로 보장된다.
"""
from __future__ import annotations

import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .bars1m import Bar
from .config import Config, require_symbol, require_universe_symbol
from .errors import LiveBlocked, QuoteFailed

# ---------------------------------------------------------------- TR·경로
TR_PRICE = "FHKST01010100"
TR_BOOK = "FHKST01010200"
TR_MINUTE = "FHKST03010200"
TR_DAILY = "FHKST03010100"
TR_INDEX_DAILY = "FHKUP03500100"
# 순위분석(시장 전체 스캐너) — 조회 전용 GET. 주문 TR·경로는 추가하지 않는다.
TR_RANK_VOLUME = "FHPST01710000"       # 거래대금/거래량 순위 (volume-rank)
TR_RANK_FLUCTUATION = "FHPST01700000"  # 등락률 순위 (fluctuation)
TR_RANK_VOLUME_POWER = "FHPST01680000"  # 체결강도 상위 (volume-power) — 선택(PR #43 Stage0 5콜)

PATH_PRICE = "/uapi/domestic-stock/v1/quotations/inquire-price"
PATH_BOOK = "/uapi/domestic-stock/v1/quotations/inquire-asking-price-exp-ccn"
PATH_MINUTE = "/uapi/domestic-stock/v1/quotations/inquire-time-itemchartprice"
PATH_DAILY = "/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice"
PATH_INDEX_DAILY = "/uapi/domestic-stock/v1/quotations/inquire-daily-indexchartprice"
PATH_RANK_VOLUME = "/uapi/domestic-stock/v1/quotations/volume-rank"
PATH_RANK_FLUCTUATION = "/uapi/domestic-stock/v1/ranking/fluctuation"
PATH_RANK_VOLUME_POWER = "/uapi/domestic-stock/v1/ranking/volume-power"

READ_ONLY_TRS = frozenset({TR_PRICE, TR_BOOK, TR_MINUTE, TR_DAILY, TR_INDEX_DAILY,
                           TR_RANK_VOLUME, TR_RANK_FLUCTUATION, TR_RANK_VOLUME_POWER})
READ_ONLY_PATHS = frozenset({PATH_PRICE, PATH_BOOK, PATH_MINUTE, PATH_DAILY, PATH_INDEX_DAILY,
                             PATH_RANK_VOLUME, PATH_RANK_FLUCTUATION,
                             PATH_RANK_VOLUME_POWER})

BASE_URL_LIVE = "https://openapi.koreainvestment.com:9443"
BASE_URL_PAPER = "https://openapivts.koreainvestment.com:29443"

TOKEN_SAFETY_MARGIN_S = 600

# 지수 일봉(FHKUP03500100)은 한 번에 최대 50건(거래일)만 준다. 코스닥 60일선(MA60)은 그날 이전 확정
# 일봉이 60개 이상 필요하므로(2026-12-24 실호출: 50행 중 유효 49거래일 → MA60 UNKNOWN), 날짜 범위를
# 과거로 밀며 반복 조회해 거래일 100개(여유분 포함)를 목표로 모은다. 최대 4회로 제한한다.
INDEX_DAILY_TARGET_SESSIONS = 100
INDEX_DAILY_MAX_PAGES = 4
INDEX_DAILY_PAGE_ROWS = 50

# 재시도 가능한 오류 코드·HTTP 상태(스캐너 백오프가 판정한다)
RETRY_MSG_CODES = frozenset({"EGW00201", "EGW00300"})


class KisCallError(QuoteFailed):
    """KIS 조회 호출 오류 — 재시도 판정용 msg_cd·http_status 를 함께 싣는다."""

    def __init__(self, message: str, *, msg_cd: str = "", http_status: int = 200):
        super().__init__(message)
        self.msg_cd = str(msg_cd or "")
        self.http_status = int(http_status or 200)

    @property
    def retryable(self) -> bool:
        code = self.msg_cd.upper()
        return (code in RETRY_MSG_CODES or self.http_status == 429
                or self.http_status >= 500)


# ---------------------------------------------------------------- 파라미터
def price_params(symbol: str) -> dict:
    return {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": str(symbol)}


def minute_params(symbol: str, hour: str = "153000") -> dict:
    """1분봉 조회 파라미터. `hour` 는 조회를 끝낼 시각(HHMMSS) — 1회 최대 30건이다."""
    return {"FID_ETC_CLS_CODE": "1", "FID_COND_MRKT_DIV_CODE": "J",
            "FID_INPUT_ISCD": str(symbol), "FID_INPUT_HOUR_1": str(hour),
            "FID_PW_DATA_INCU_YN": "N", "FID_FAKE_TICK_INCU_YN": ""}


def daily_params(symbol: str, start: str, end: str, *, adjusted: bool = True) -> dict:
    return {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": str(symbol),
            "FID_INPUT_DATE_1": str(start), "FID_INPUT_DATE_2": str(end),
            "FID_PERIOD_DIV_CODE": "D", "FID_ORG_ADJ_PRC": "0" if adjusted else "1"}


def index_params(start: str, end: str, *, index_code: str = "1001") -> dict:
    """국내주식업종기간별시세(일/주/월/년) `FHKUP03500100` 파라미터(공식 「v1_국내주식-021」).

    공식 Query Parameter 는 5개다 — 시장(U)·업종코드·시작일자·종료일자·기간(D). 종목 일봉
    (`FID_ORG_ADJ_PRC`)은 이 API 문서에 없는 칸이라 보내지 않는다.
    """
    return {"FID_COND_MRKT_DIV_CODE": "U", "FID_INPUT_ISCD": str(index_code),
            "FID_INPUT_DATE_1": str(start), "FID_INPUT_DATE_2": str(end),
            "FID_PERIOD_DIV_CODE": "D"}


def _iso_date(value: Any) -> str:
    """'20261211' → '2026-12-11'. 이미 ISO 형식이면 그대로 둔다."""
    text = str(value or "").strip()
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return text


def _previous_yyyymmdd(iso_date: str) -> str:
    """'2026-12-11' → '20261210'. 해석할 수 없으면 빈 문자열."""
    try:
        return (date.fromisoformat(str(iso_date)) - timedelta(days=1)).strftime("%Y%m%d")
    except ValueError:
        return ""


# ---------------------------------------------------------------- 응답 해석
def _num(value: Any, default: float = 0.0) -> float:
    try:
        if value in (None, ""):
            return default
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class Quote:
    symbol: str
    last: int
    open: int = 0
    high: int = 0
    low: int = 0
    ask1: int = 0
    bid1: int = 0
    ask1_qty: int = 0
    bid1_qty: int = 0
    volume: int = 0
    turnover: float = 0.0
    change_pct: float = 0.0
    vi_code: str = ""
    halted: bool = False
    # `stck_sdpr`(주식 기준가) — 원래는 직전 거래일 종가, 권리락·배당락일에는 조정된 기준가다.
    # 등락률(prdy_ctrt)·F1 경계의 기준이므로 일봉의 직전 거래일 종가(stck_clpr)과 대조한다.
    prev_close: int = 0

    @property
    def vi_active(self) -> bool:
        """VI 미발동 코드와 VI 정보가 없는 소스의 기본값만 통과한다."""
        return self.vi_code not in ("N", "")

    @property
    def spread(self) -> int:
        return max(0, int(self.ask1) - int(self.bid1))

    def to_dict(self) -> dict:
        return {"symbol": self.symbol, "last": self.last, "open": self.open, "high": self.high,
                "low": self.low, "ask1": self.ask1, "bid1": self.bid1,
                "ask1_qty": self.ask1_qty, "volume": self.volume,
                "turnover": round(self.turnover), "change_pct": self.change_pct,
                "vi_code": self.vi_code, "halted": self.halted,
                "prev_close": self.prev_close}


def parse_quote(symbol: str, envelope: Mapping[str, Any]) -> Quote:
    """inquire-price 응답 → Quote. 필수 값이 비면 QuoteFailed(진입 판정 생략)."""
    if str(envelope.get("rt_cd")) != "0":
        raise KisCallError(f"현재가 조회 실패({symbol}) rt_cd={envelope.get('rt_cd')} "
                           f"msg={envelope.get('msg1')}",
                           msg_cd=str(envelope.get("msg_cd") or ""))
    out = envelope.get("output") or {}
    if not isinstance(out, Mapping):
        raise QuoteFailed(f"현재가 응답 형식이 아닙니다({symbol})")
    last = int(_num(out.get("stck_prpr")))
    if last <= 0:
        raise QuoteFailed(f"현재가가 0입니다({symbol}) — 거래정지·응답 오류")
    vi_code = out.get("vi_cls_code")
    status = str(out.get("iscd_stat_cls_code") or "").strip()
    return Quote(
        symbol=str(symbol), last=last,
        open=int(_num(out.get("stck_oprc"))), high=int(_num(out.get("stck_hgpr"))),
        low=int(_num(out.get("stck_lwpr"))),
        volume=int(_num(out.get("acml_vol"))), turnover=_num(out.get("acml_tr_pbmn")),
        change_pct=_num(out.get("prdy_ctrt")),
        vi_code=str(vi_code) if vi_code is not None and str(vi_code).strip() else "UNKNOWN",
        halted=out.get("temp_stop_yn") != "N" or status in ("", "58"),
        prev_close=int(_num(out.get("stck_sdpr"))),
    )


def parse_book(symbol: str, envelope: Mapping[str, Any]) -> dict[str, int]:
    """호가 응답에서 최우선 매도·매수 가격과 잔량을 읽는다."""
    if str(envelope.get("rt_cd")) != "0":
        raise KisCallError(f"호가 조회 실패({symbol}) rt_cd={envelope.get('rt_cd')} "
                           f"msg={envelope.get('msg1')}",
                           msg_cd=str(envelope.get("msg_cd") or ""))
    out = envelope.get("output1")
    if not isinstance(out, Mapping):
        raise QuoteFailed(f"호가 응답 형식이 아닙니다({symbol})")
    fields = {"ask1": "askp1", "bid1": "bidp1",
              "ask1_qty": "askp_rsqn1", "bid1_qty": "bidp_rsqn1"}
    book = {}
    for name, key in fields.items():
        value = _num(out.get(key), float("nan"))
        if not math.isfinite(value) or value < 0:
            raise QuoteFailed(f"호가 필드가 없거나 유효하지 않습니다({symbol}, {key})")
        book[name] = int(value)
    return book


def parse_minute_bars(symbol: str, envelope: Mapping[str, Any]) -> list[Bar]:
    """inquiry-time-itemchartprice 응답 → 봉 목록(오름차순). KIS 는 최신이 앞에 온다.

    체결 시각 필드는 공식 문서상 `stck_cntg_hour`(주식 체결 시간, HHMMSS)다. 구 코드는
    오타로 `stck_cntg_hotc` 를 읽어 **실호출에서 행은 받고도 봉이 0개**였다(2026-12-24).
    예전 fixture 호환을 위해 `stck_cntg_hotc` 도 받아 준다.
    같은 분(시각)이 중복이면 먼저 온 행(최신 응답)을 남긴다.
    """
    if str(envelope.get("rt_cd")) != "0":
        raise KisCallError(f"1분봉 조회 실패({symbol}) rt_cd={envelope.get('rt_cd')} "
                           f"msg={envelope.get('msg1')}",
                           msg_cd=str(envelope.get("msg_cd") or ""))
    rows = envelope.get("output2") or []
    if not isinstance(rows, Iterable):
        raise QuoteFailed(f"1분봉 응답 형식이 아닙니다({symbol})")
    bars: dict[int, Bar] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        stamp = str(row.get("stck_cntg_hour") or row.get("stck_cntg_hotc") or "").strip()
        if len(stamp) < 4 or not stamp[:4].isdigit():
            continue
        hhmm = int(stamp[:4])
        close = _num(row.get("stck_prpr"))
        if close <= 0:
            continue
        if hhmm in bars:
            continue                     # 같은 분 중복 — 먼저 온(최신) 행을 남긴다
        bars[hhmm] = Bar(hhmm=hhmm, open=_num(row.get("stck_oprc"), close),
                         high=_num(row.get("stck_hgpr"), close),
                         low=_num(row.get("stck_lwpr"), close), close=close,
                         volume=int(_num(row.get("cntg_vol"))),
                         cum_volume=int(_num(row.get("acml_vol"))),
                         cum_turnover=_num(row.get("acml_tr_pbmn")))
    return [bars[key] for key in sorted(bars)]


def _daily_date(value: Any) -> str:
    """'20261211' → '2026-12-11'. 형식이 다르면 원문을 그대로 둔다."""
    text = str(value or "").strip()
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return text


def parse_daily_rows(envelope: Mapping[str, Any], *, symbol: str = "") -> list[dict]:
    """일봉 응답 → **네이버 파서와 같은 키**의 오름차순 행 목록.

    반환 키는 `{date, open, high, low, close, volume}` 이다 — `feed_naver.parse_daily_payload`
    와 **정확히 같은 모양**이어야 한다. 레드팀 지적 1번: 예전에는 KIS 원본 키
    (`stck_bsop_date`·`stck_clpr`, 날짜 `YYYYMMDD`)를 그대로 돌려줘서, `daily_stats` 가
    `row["date"]`·`row["close"]` 를 못 찾아 **전일 종가 0 → 등락률 계산 불가 → 항상 차단**됐다.

    빈 날짜 행(자리표시자)·종가 0 행은 버린다.
    """
    if str(envelope.get("rt_cd")) != "0":
        raise KisCallError(f"일봉 조회 실패({symbol}) rt_cd={envelope.get('rt_cd')} "
                           f"msg={envelope.get('msg1')}",
                           msg_cd=str(envelope.get("msg_cd") or ""))
    rows: list[dict] = []
    for raw in envelope.get("output2") or []:
        if not isinstance(raw, Mapping):
            continue
        date = _daily_date(raw.get("stck_bsop_date"))
        close = _num(raw.get("stck_clpr"))
        if not date or close <= 0:
            continue
        rows.append({"date": date,
                     "open": _num(raw.get("stck_oprc"), close),
                     "high": _num(raw.get("stck_hgpr"), close),
                     "low": _num(raw.get("stck_lwpr"), close),
                     "close": close,
                     "volume": int(_num(raw.get("acml_vol")))})
    rows.sort(key=lambda row: str(row["date"]))
    return rows


def parse_index_rows(envelope: Mapping[str, Any], *, symbol: str = "") -> list[dict]:
    """지수 일봉 응답(`FHKUP03500100`) → `{date, close}` 오름차순 목록.

    코스닥 60일선 필터의 입력이다(레드팀 지적 4번). 지수 일봉은 종목 일봉과 필드 이름이
    달라서(`bstp_nmix_*`) 두 이름을 모두 받아 준다. **실호출 미검증** — 토큰이 있는 집 PC에서
    `watch --once --source kis` 로 한 번 확인해야 한다(README §한계).
    """
    if str(envelope.get("rt_cd")) != "0":
        raise KisCallError(f"지수 일봉 조회 실패({symbol}) rt_cd={envelope.get('rt_cd')} "
                           f"msg={envelope.get('msg1')}",
                           msg_cd=str(envelope.get("msg_cd") or ""))
    rows: list[dict] = []
    for raw in envelope.get("output2") or []:
        if not isinstance(raw, Mapping):
            continue
        date = _daily_date(raw.get("stck_bsop_date"))
        close = _num(raw.get("bstp_nmix_prpr", raw.get("stck_clpr")))
        if not date or close <= 0:
            continue
        rows.append({"date": date, "close": close})
    rows.sort(key=lambda row: str(row["date"]))
    return rows


# ---------------------------------------------------------------- 토큰(읽기 전용)
def token_from_env(environ: Mapping[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    return str(env.get("KIS_ACCESS_TOKEN") or "").strip()


def token_from_swing_cache(swing_state_dir: str | Path, *,
                           now: float | None = None) -> str:
    """스윙 트랙이 발급해 둔 토큰을 **읽기만** 한다(만료 10분 전부터는 쓰지 않는다).

    이 트랙은 토큰을 발급(POST)하지 않는다. 캐시를 쓰거나 못 쓰면 `--source kis` 는
    자격증명 없음으로 멈춘다(fail-closed).
    """
    path = Path(swing_state_dir) / "token_cache.json"
    if not path.exists():
        return ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    token = str(data.get("access_token") or "").strip()
    try:
        expires_at = float(data.get("expires_at") or 0)
    except (TypeError, ValueError):
        return ""
    current = time.time() if now is None else float(now)
    if not token or expires_at <= current + TOKEN_SAFETY_MARGIN_S:
        return ""
    return token


def token_cache_needs_refresh(swing_state_dir: str | Path, *,
                              now: float | None = None) -> bool:
    """스윙 토큰 캐시가 만료 임박(안전 여유 10분 이내)인가 — 재로드 훅 판단용."""
    path = Path(swing_state_dir) / "token_cache.json"
    if not path.exists():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        expires_at = float(data.get("expires_at") or 0)
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return False
    current = time.time() if now is None else float(now)
    return expires_at > 0 and expires_at <= current + TOKEN_SAFETY_MARGIN_S


def token_cache_expires_at(swing_state_dir: str | Path) -> float:
    """스윙 토큰 캐시의 만료 시각(epoch). 없거나 깨졌으면 0."""
    path = Path(swing_state_dir) / "token_cache.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return float(data.get("expires_at") or 0)
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return 0.0


# ---------------------------------------------------------------- 전송(조회 전용)
class ReadOnlyTransport:
    """GET 만 보내는 전송기. TR·경로 화이트리스트를 벗어나면 `LiveBlocked`."""

    def __init__(self, *, app_key: str = "", app_secret: str = "", access_token: str = "",
                 timeout: float = 5.0,
                 opener: Callable[..., Any] | None = None,
                 token_reloader: Callable[[], str] | None = None,
                 token_check: Callable[[], bool] | None = None,
                 max_token_reloads: int = 2):
        self.app_key = app_key
        self.app_secret = app_secret
        self.access_token = access_token
        self.timeout = float(timeout)
        self._opener = opener or urllib.request.urlopen
        self.token_reloader = token_reloader
        self.token_check = token_check
        self.max_token_reloads = max(0, int(max_token_reloads))
        self.token_reloads = 0

    def _reload_token(self, *, allowed: int) -> bool:
        """토큰 재로드 훅 — env·스윙 토큰 캐시를 다시 읽는다(발급 POST 없음)."""
        if self.token_reloader is None or allowed <= 0:
            return False
        try:
            token = str(self.token_reloader() or "").strip()
        except Exception:  # noqa: BLE001 — 재로드 실패는 기존 토큰으로 계속/오류 분류
            return False
        if not token:
            return False
        self.access_token = token
        self.token_reloads += 1
        return True

    def __call__(self, base_url: str, path: str, tr_id: str,
                 params: Mapping[str, Any] | None = None, body: Any = None) -> dict:
        if body is not None:
            raise LiveBlocked(
                "본문이 있는 호출은 거부합니다 — 이 트랙은 조회(GET)만 보냅니다"
                f"(path={path}, tr_id={tr_id})."
            )
        if tr_id not in READ_ONLY_TRS or path not in READ_ONLY_PATHS:
            raise LiveBlocked(
                f"조회 화이트리스트 밖 호출입니다: tr_id={tr_id!r} path={path!r} — "
                "주문 TR 은 v0 에 존재하지 않습니다."
            )
        query = urllib.parse.urlencode({k: v for k, v in (params or {}).items()})
        url = f"{base_url}{path}?{query}" if query else f"{base_url}{path}"
        reloads_left = self.max_token_reloads
        refreshed_early = False
        while True:
            if not self.access_token:
                if self._reload_token(allowed=reloads_left):
                    reloads_left -= 1
                else:
                    raise QuoteFailed("KIS 접근토큰이 없습니다 — KIS_ACCESS_TOKEN 또는 스윙 토큰 캐시가 필요합니다.")
            # 만료 임박(캐시 10분 여유) 이면 호출 전에 한 번 조용히 재로드
            if not refreshed_early and self.token_check is not None and reloads_left > 0:
                refreshed_early = True
                try:
                    if self.token_check():
                        if self._reload_token(allowed=reloads_left):
                            reloads_left -= 1
                except Exception:  # noqa: BLE001 — 점검 실패는 조회를 막지 않는다
                    pass
            headers = {"authorization": f"Bearer {self.access_token}", "appkey": self.app_key,
                       "appsecret": self.app_secret, "tr_id": tr_id, "custtype": "P",
                       "Accept": "application/json"}
            request = urllib.request.Request(url, headers=headers, method="GET")
            try:
                with self._opener(request, timeout=self.timeout) as response:
                    payload = response.read()
            except urllib.error.HTTPError as exc:  # URLError 하위 — 먼저 잡아 상태코드를 남긴다
                status = int(exc.code or 0)
                if status == 401:
                    if self._reload_token(allowed=reloads_left):
                        reloads_left -= 1
                        continue
                    raise KisCallError(
                        f"KIS 조회 인증 오류 401 — 토큰 재로드 실패(접근토큰 만료 추정, 스윙 캐시 갱신 필요)",
                        msg_cd="EGW00123", http_status=401) from exc
                raise KisCallError(f"KIS 조회 HTTP 오류 {exc.code}: {exc.reason}",
                                   http_status=status) from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:  # type: ignore[attr-defined]
                raise QuoteFailed(f"KIS 조회 전송 오류: {exc}") from exc
            try:
                data = json.loads(payload.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise QuoteFailed(f"KIS 응답이 JSON 이 아닙니다: {exc}") from exc
            if not isinstance(data, dict):
                raise QuoteFailed("KIS 응답 형식이 아닙니다.")
            msg_cd = str(data.get("msg_cd") or "").upper()
            if msg_cd == "EGW00123":
                if self._reload_token(allowed=reloads_left):
                    reloads_left -= 1
                    continue
                raise KisCallError(
                    f"KIS 접근토큰 만료(EGW00123) — 토큰 재로드 실패(msg={data.get('msg1')})",
                    msg_cd=msg_cd)
            return data


def _hhmm_of(value: str) -> int:
    text = str(value).replace(":", "")
    return int(text[:4]) if text.isdigit() else 900


@dataclass
class RestFeed:
    """조회 전용 피드 — `quote`·`minute_bars`·`daily_bars` 만 있다(주문 메서드 없음)."""

    cfg: Config
    transport: Any
    base_url: str = BASE_URL_LIVE

    def _call(self, path: str, tr_id: str, params: Mapping[str, Any]) -> dict:
        return self.transport(self.base_url, path, tr_id, params, None)

    def _require(self, symbol: str) -> str:
        """유니버스 게이트 — static 이면 기존 화이트리스트 그대로, scanner 면 당일 감시목록까지."""
        if self.cfg is not None:
            return require_universe_symbol(self.cfg, symbol)
        return require_symbol(symbol)

    def price(self, symbol: str) -> Quote:
        self._require(symbol)
        return parse_quote(symbol, self._call(PATH_PRICE, TR_PRICE, price_params(symbol)))

    def book(self, symbol: str) -> dict[str, int]:
        self._require(symbol)
        return parse_book(symbol, self._call(PATH_BOOK, TR_BOOK, price_params(symbol)))

    def quote(self, symbol: str) -> Quote:
        return replace(self.price(symbol), **self.book(symbol))

    def minute_bars(self, symbol: str, hour: str = "153000") -> list[Bar]:
        self._require(symbol)
        return parse_minute_bars(symbol, self._call(PATH_MINUTE, TR_MINUTE,
                                                    minute_params(symbol, hour)))

    def minute_bars_since(self, symbol: str, after_hhmm: int = 0, *, hour: str = "153000",
                          max_calls: int = 4, floor: str = "0900") -> list[Bar]:
        """**증분** 1분봉 — `after_hhmm` 이후 봉만 모은다(스캐너 감시용, 1콜이 보통).

        기존 `minute_bars_paged` 는 하루 치를 매번 거슬러 올라간다. 이 함수는 현재 시각
        (`hour`)부터 페이지를 내려가며 마지막 처리 봉(`after_hhmm`)에 닿으면 멈춘다.
        장 시작 직후·오래 끊긴 뒤에만 추가 페이지가 나간다(최대 `max_calls`).
        """
        threshold = max(int(after_hhmm), _hhmm_of(floor) - 1)
        collected: dict[int, Bar] = {}
        stamp = str(hour)
        previous_oldest: int | None = None
        for _ in range(max(1, int(max_calls))):
            page = [bar for bar in self.minute_bars(symbol, stamp) if bar.hhmm <= _hhmm_of(stamp)]
            if not page:
                break
            oldest = min(bar.hhmm for bar in page)
            for bar in page:
                if int(bar.hhmm) > threshold:
                    collected[bar.hhmm] = bar
            if oldest <= threshold + 1:
                break
            if previous_oldest is not None and oldest >= previous_oldest:
                break                        # 같은 페이지 반복 — 무한 호출 방지
            previous_oldest = oldest
            stamp = f"{oldest // 100:02d}{oldest % 100:02d}00"
        return [collected[key] for key in sorted(collected)]

    def minute_bars_paged(self, symbol: str, *, hour: str = "153000", max_calls: int = 14,
                          floor: str = "0900") -> list[Bar]:
        """당일 1분봉을 **거슬러 올라가며** 모은다(1회 최대 30건 제한 대응).

        `FHKST03010200` 은 호출당 30건만 주고 전일 분봉을 주지 않는다. 그래서 가장 오래된
        봉의 시각을 `FID_INPUT_HOUR_1` 로 다시 넣어 하루 시작까지 걸어 올라간다.
        응답이 더 이상 과거로 안 가면(같은 페이지) 거기서 멈춘다 — 무한 호출 방지.
        """
        collected: dict[int, Bar] = {}
        stamp = str(hour)
        floor_hhmm = _hhmm_of(floor)
        for _ in range(max(1, int(max_calls))):
            page = [bar for bar in self.minute_bars(symbol, stamp) if bar.hhmm <= _hhmm_of(stamp)]
            if not page:
                break
            before = min(collected) if collected else 9999
            for bar in page:
                collected[bar.hhmm] = bar
            oldest = min(collected)
            if oldest <= floor_hhmm or oldest >= before:
                break
            stamp = f"{oldest // 100:02d}{oldest % 100:02d}00"
        return [collected[key] for key in sorted(collected)]

    def daily_bars(self, symbol: str, start: str, end: str) -> list[dict]:
        """종목 일봉 — 반환 키는 네이버 파서와 같다(`date/open/high/low/close/volume`)."""
        self._require(symbol)
        return parse_daily_rows(self._call(PATH_DAILY, TR_DAILY,
                                          daily_params(symbol, start, end)), symbol=symbol)

    def rank_volume(self, params: Mapping[str, Any]) -> dict:
        """거래대금/거래량 순위 원본 응답(GET, 조회 전용). 시장 단위 조회라 종목 게이트 없음."""
        return self._call(PATH_RANK_VOLUME, TR_RANK_VOLUME, params)

    def rank_fluctuation(self, params: Mapping[str, Any]) -> dict:
        """등락률 순위 원본 응답(GET, 조회 전용)."""
        return self._call(PATH_RANK_FLUCTUATION, TR_RANK_FLUCTUATION, params)

    def rank_volume_power(self, params: Mapping[str, Any]) -> dict:
        """체결강도 상위 원본 응답(GET, 조회 전용 — 기본 꺼짐, volume_power=true 일 때만)."""
        return self._call(PATH_RANK_VOLUME_POWER, TR_RANK_VOLUME_POWER, params)

    def index_daily(self, start: str, end: str, *, index_code: str = "1001",
                    target_sessions: int = INDEX_DAILY_TARGET_SESSIONS,
                    max_pages: int = INDEX_DAILY_MAX_PAGES) -> list[dict]:
        """지수 일봉(기본 코스닥 1001) — 시장 필터(MA60) 상태 계산용 조회 전용 호출.

        `FHKUP03500100` 은 한 번에 최대 50건만 준다. 2026-12-24 실호출에서는 1년 범위를 한 번
        불렀더니 50행(유효 49거래일)만 와서 `MA60 UNKNOWN` 이 됐다. 그래서 첫 응답의 가장 오래된
        행의 **전날**을 종료일로 다시 조회하며 과거로 밀어 거래일을 모은다. 날짜별 중복은 제거하고
        오름차순으로 돌려준다. 다음 중 하나면 멈춘다 — ① `target_sessions`(기본 100거래일) 도달
        ② `max_pages`(기본 4회) 소진 ③ 응답이 비었거나 새 날짜가 없음 ④ 시작일(`start`) 경계 도달
        ⑤ 종료일이 뒤로 움직이지 않음(무한 호출 방지). 호출은 전부 같은 transport 로 나가므로
        유량 제한(PacedTransport)을 그대로 따른다.
        """
        start_s, end_s = str(start), str(end)
        start_iso = _iso_date(start_s)
        target = max(1, int(target_sessions))
        pages = max(1, int(max_pages))
        merged: dict[str, float] = {}
        cursor_end = end_s
        for _ in range(pages):
            rows = parse_index_rows(self._call(PATH_INDEX_DAILY, TR_INDEX_DAILY,
                                               index_params(start_s, cursor_end,
                                                            index_code=index_code)),
                                    symbol=index_code)
            if not rows:
                break
            added = 0
            for row in rows:
                key = str(row["date"])
                if key not in merged:
                    merged[key] = float(row["close"])
                    added += 1
            if len(merged) >= target:
                break
            earliest = min(str(row["date"]) for row in rows)
            if start_iso and earliest <= start_iso:
                break                    # 시작 경계까지 닿음 — 더 과거는 요청 범위 밖
            previous_end = cursor_end
            cursor_end = _previous_yyyymmdd(earliest)
            if added == 0 or not cursor_end or cursor_end >= previous_end:
                break                    # 새 날짜 없음·종료일이 뒤로 안 감 — 무한 호출 방지
        return [{"date": key, "close": merged[key]} for key in sorted(merged)]


def build_feed(cfg: Config, *, environ: Mapping[str, str] | None = None,
               opener: Callable[..., Any] | None = None, pacer=None,
               live_domain: bool = False) -> RestFeed:
    """환경변수 + 스윙 토큰 캐시(읽기 전용)로 조회 피드를 만든다. 토큰이 없으면 QuoteFailed.

    토큰 재로드 훅(뮤즈 P0 #4): 장중 401·`EGW00123`(토큰 만료)이나 만료 임박(10분 이내)이
    보이면 env·스윙 토큰 캐시 파일을 **다시 읽어**(발급 POST 없음) 1회 재시도한다. 그래도
    실패하면 `KisCallError(msg_cd="EGW00123")` 로 오류를 분류해 내보낸다(스캔은 직전 감시
    목록 유지, 감시 루프는 종료코드 14 로 fail-closed).
    """
    env = os.environ if environ is None else environ
    token = token_from_env(env) or token_from_swing_cache(cfg.swing_state_path)
    if not token:
        raise QuoteFailed(
            "KIS 접근토큰이 없습니다 — KIS_ACCESS_TOKEN 을 설정하거나, 스윙 트랙이 발급한 "
            f"토큰 캐시({cfg.swing_state_path / 'token_cache.json'})가 유효해야 합니다. "
            "v0 는 토큰을 발급하지 않습니다(주문·인증 POST 없음)."
        )

    def reload_token() -> str:
        return token_from_env(env) or token_from_swing_cache(cfg.swing_state_path)

    def check_token() -> bool:
        if token_from_env(env):
            return False
        return token_cache_needs_refresh(cfg.swing_state_path)

    transport = ReadOnlyTransport(app_key=str(env.get("KIS_APP_KEY") or ""),
                                  app_secret=str(env.get("KIS_APP_SECRET") or ""),
                                  access_token=token, opener=opener,
                                  token_reloader=reload_token, token_check=check_token)
    if pacer is not None:
        from .ratelimit import PacedTransport
        transport = PacedTransport(transport, pacer)
    # 순위 API 는 모의투자 미지원 → 스캐너는 실전 도메인 **조회 전용**으로만 호출한다
    # (live_domain=True. 실주문 잠금은 guard.v0_shadow_gate 가 그대로 막는다).
    base_url = BASE_URL_LIVE if (live_domain or cfg.env == "live") else BASE_URL_PAPER
    return RestFeed(cfg=cfg, transport=transport, base_url=base_url)
