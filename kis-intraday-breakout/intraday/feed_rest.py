"""KIS REST **조회 전용** 어댑터 — 현재가 `FHKST01010100`, 당일 1분봉 `FHKST03010200`, 일봉.

v0 는 웹소켓 없이 REST 만 쓴다(표준 라이브러리 `urllib`). 이 모듈에는 **주문 경로가 없다**:

* `READ_ONLY_TRS` 화이트리스트 밖의 TR 은 `transport` 가 거부한다.
* 본문(body)을 가진 호출은 거부한다 — 조회는 전부 GET 이다.
* 토큰은 만들지 않는다(POST 없음). `KIS_ACCESS_TOKEN` 환경변수, 또는 스윙 트랙이 발급해
  `state/token_cache.json` 에 남긴 토큰을 **읽기만** 해 쓴다(만료 전일 때만).

그래서 "실주문 transport 미연결"은 설정이 아니라 **코드 구조**로 보장된다.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .bars1m import Bar
from .config import Config, require_symbol
from .errors import LiveBlocked, QuoteFailed

# ---------------------------------------------------------------- TR·경로
TR_PRICE = "FHKST01010100"
TR_MINUTE = "FHKST03010200"
TR_DAILY = "FHKST03010100"
TR_INDEX_DAILY = "FHKUP03500100"

PATH_PRICE = "/uapi/domestic-stock/v1/quotations/inquire-price"
PATH_MINUTE = "/uapi/domestic-stock/v1/quotations/inquire-time-itemchartprice"
PATH_DAILY = "/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice"
PATH_INDEX_DAILY = "/uapi/domestic-stock/v1/quotations/inquire-daily-indexchartprice"

READ_ONLY_TRS = frozenset({TR_PRICE, TR_MINUTE, TR_DAILY, TR_INDEX_DAILY})
READ_ONLY_PATHS = frozenset({PATH_PRICE, PATH_MINUTE, PATH_DAILY, PATH_INDEX_DAILY})

BASE_URL_LIVE = "https://openapi.koreainvestment.com:9443"
BASE_URL_PAPER = "https://openapivts.koreainvestment.com:29443"

TOKEN_SAFETY_MARGIN_S = 600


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
    return {"FID_COND_MRKT_DIV_CODE": "U", "FID_INPUT_ISCD": str(index_code),
            "FID_INPUT_DATE_1": str(start), "FID_INPUT_DATE_2": str(end),
            "FID_PERIOD_DIV_CODE": "D", "FID_ORG_ADJ_PRC": "1"}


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

    @property
    def spread(self) -> int:
        return max(0, int(self.ask1) - int(self.bid1))

    def to_dict(self) -> dict:
        return {"symbol": self.symbol, "last": self.last, "open": self.open, "high": self.high,
                "low": self.low, "ask1": self.ask1, "bid1": self.bid1,
                "ask1_qty": self.ask1_qty, "volume": self.volume,
                "turnover": round(self.turnover), "change_pct": self.change_pct,
                "vi_code": self.vi_code, "halted": self.halted}


def parse_quote(symbol: str, envelope: Mapping[str, Any]) -> Quote:
    """inquire-price 응답 → Quote. 필수 값이 비면 QuoteFailed(진입 판정 생략)."""
    if str(envelope.get("rt_cd")) != "0":
        raise QuoteFailed(f"현재가 조회 실패({symbol}) rt_cd={envelope.get('rt_cd')} "
                          f"msg={envelope.get('msg1')}")
    out = envelope.get("output") or {}
    if not isinstance(out, Mapping):
        raise QuoteFailed(f"현재가 응답 형식이 아닙니다({symbol})")
    last = int(_num(out.get("stck_prpr")))
    if last <= 0:
        raise QuoteFailed(f"현재가가 0입니다({symbol}) — 거래정지·응답 오류")
    return Quote(
        symbol=str(symbol), last=last,
        open=int(_num(out.get("stck_oprc"))), high=int(_num(out.get("stck_hgpr"))),
        low=int(_num(out.get("stck_lwpr"))),
        ask1=int(_num(out.get("askp1"))), bid1=int(_num(out.get("bidp1"))),
        ask1_qty=int(_num(out.get("askp_rsqn1"))), bid1_qty=int(_num(out.get("bidp_rsqn1"))),
        volume=int(_num(out.get("acml_vol"))), turnover=_num(out.get("acml_tr_pbmn")),
        change_pct=_num(out.get("prdy_ctrt")),
        vi_code=str(out.get("vi_cls_code") or ""),
        halted=str(out.get("trht_yn") or "").upper() == "Y",
    )


def parse_minute_bars(symbol: str, envelope: Mapping[str, Any]) -> list[Bar]:
    """inquiry-time-itemchartprice 응답 → 봉 목록(오름차순). KIS 는 최신이 앞에 온다."""
    if str(envelope.get("rt_cd")) != "0":
        raise QuoteFailed(f"1분봉 조회 실패({symbol}) rt_cd={envelope.get('rt_cd')} "
                          f"msg={envelope.get('msg1')}")
    rows = envelope.get("output2") or []
    if not isinstance(rows, Iterable):
        raise QuoteFailed(f"1분봉 응답 형식이 아닙니다({symbol})")
    bars: dict[int, Bar] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        stamp = str(row.get("stck_cntg_hotc") or "").strip()
        if len(stamp) < 4 or not stamp[:4].isdigit():
            continue
        hhmm = int(stamp[:4])
        close = _num(row.get("stck_prpr"))
        if close <= 0:
            continue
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
        raise QuoteFailed(f"일봉 조회 실패({symbol}) rt_cd={envelope.get('rt_cd')} "
                          f"msg={envelope.get('msg1')}")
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
        raise QuoteFailed(f"지수 일봉 조회 실패({symbol}) rt_cd={envelope.get('rt_cd')} "
                          f"msg={envelope.get('msg1')}")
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


# ---------------------------------------------------------------- 전송(조회 전용)
class ReadOnlyTransport:
    """GET 만 보내는 전송기. TR·경로 화이트리스트를 벗어나면 `LiveBlocked`."""

    def __init__(self, *, app_key: str = "", app_secret: str = "", access_token: str = "",
                 timeout: float = 5.0,
                 opener: Callable[..., Any] | None = None):
        self.app_key = app_key
        self.app_secret = app_secret
        self.access_token = access_token
        self.timeout = float(timeout)
        self._opener = opener or urllib.request.urlopen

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
        if not self.access_token:
            raise QuoteFailed("KIS 접근토큰이 없습니다 — KIS_ACCESS_TOKEN 또는 스윙 토큰 캐시가 필요합니다.")
        query = urllib.parse.urlencode({k: v for k, v in (params or {}).items()})
        url = f"{base_url}{path}?{query}" if query else f"{base_url}{path}"
        headers = {"authorization": f"Bearer {self.access_token}", "appkey": self.app_key,
                   "appsecret": self.app_secret, "tr_id": tr_id, "custtype": "P",
                   "Accept": "application/json"}
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with self._opener(request, timeout=self.timeout) as response:
                payload = response.read()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:  # type: ignore[attr-defined]
            raise QuoteFailed(f"KIS 조회 전송 오류: {exc}") from exc
        try:
            data = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise QuoteFailed(f"KIS 응답이 JSON 이 아닙니다: {exc}") from exc
        if not isinstance(data, dict):
            raise QuoteFailed("KIS 응답 형식이 아닙니다.")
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

    def quote(self, symbol: str) -> Quote:
        require_symbol(symbol)
        return parse_quote(symbol, self._call(PATH_PRICE, TR_PRICE, price_params(symbol)))

    def minute_bars(self, symbol: str, hour: str = "153000") -> list[Bar]:
        require_symbol(symbol)
        return parse_minute_bars(symbol, self._call(PATH_MINUTE, TR_MINUTE,
                                                    minute_params(symbol, hour)))

    def minute_bars_paged(self, symbol: str, *, max_calls: int = 14,
                          floor: str = "0900") -> list[Bar]:
        """당일 1분봉을 **거슬러 올라가며** 모은다(1회 최대 30건 제한 대응).

        `FHKST03010200` 은 호출당 30건만 주고 전일 분봉을 주지 않는다. 그래서 가장 오래된
        봉의 시각을 `FID_INPUT_HOUR_1` 로 다시 넣어 하루 시작까지 걸어 올라간다.
        응답이 더 이상 과거로 안 가면(같은 페이지) 거기서 멈춘다 — 무한 호출 방지.
        """
        collected: dict[int, Bar] = {}
        stamp = "153000"
        floor_hhmm = _hhmm_of(floor)
        for _ in range(max(1, int(max_calls))):
            page = self.minute_bars(symbol, stamp)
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
        require_symbol(symbol)
        return parse_daily_rows(self._call(PATH_DAILY, TR_DAILY,
                                          daily_params(symbol, start, end)), symbol=symbol)

    def index_daily(self, start: str, end: str, *, index_code: str = "1001") -> list[dict]:
        """지수 일봉(기본 코스닥 1001) — 시장 필터 상태 계산용 조회 전용 호출."""
        return parse_index_rows(self._call(PATH_INDEX_DAILY, TR_INDEX_DAILY,
                                           index_params(start, end, index_code=index_code)),
                                symbol=index_code)


def build_feed(cfg: Config, *, environ: Mapping[str, str] | None = None,
               opener: Callable[..., Any] | None = None) -> RestFeed:
    """환경변수 + 스윙 토큰 캐시(읽기 전용)로 조회 피드를 만든다. 토큰이 없으면 QuoteFailed."""
    env = os.environ if environ is None else environ
    token = token_from_env(env) or token_from_swing_cache(cfg.swing_state_path)
    if not token:
        raise QuoteFailed(
            "KIS 접근토큰이 없습니다 — KIS_ACCESS_TOKEN 을 설정하거나, 스윙 트랙이 발급한 "
            f"토큰 캐시({cfg.swing_state_path / 'token_cache.json'})가 유효해야 합니다. "
            "v0 는 토큰을 발급하지 않습니다(주문·인증 POST 없음)."
        )
    transport = ReadOnlyTransport(app_key=str(env.get("KIS_APP_KEY") or ""),
                                  app_secret=str(env.get("KIS_APP_SECRET") or ""),
                                  access_token=token, opener=opener)
    base_url = BASE_URL_LIVE if cfg.env == "live" else BASE_URL_PAPER
    return RestFeed(cfg=cfg, transport=transport, base_url=base_url)
