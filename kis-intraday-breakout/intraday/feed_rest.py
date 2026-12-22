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
from .config import Config, require_symbol, require_universe_symbol
from .errors import LiveBlocked, QuoteFailed

# ---------------------------------------------------------------- TR·경로
TR_PRICE = "FHKST01010100"
TR_MINUTE = "FHKST03010200"
TR_DAILY = "FHKST03010100"
TR_INDEX_DAILY = "FHKUP03500100"
# 순위분석(시장 전체 스캐너) — 조회 전용 GET. 주문 TR·경로는 추가하지 않는다.
TR_RANK_VOLUME = "FHPST01710000"       # 거래대금/거래량 순위 (volume-rank)
TR_RANK_FLUCTUATION = "FHPST01700000"  # 등락률 순위 (fluctuation)
TR_RANK_VOLUME_POWER = "FHPST01680000"  # 체결강도 상위 (volume-power) — 선택(PR #43 Stage0 5콜)

PATH_PRICE = "/uapi/domestic-stock/v1/quotations/inquire-price"
PATH_MINUTE = "/uapi/domestic-stock/v1/quotations/inquire-time-itemchartprice"
PATH_DAILY = "/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice"
PATH_INDEX_DAILY = "/uapi/domestic-stock/v1/quotations/inquire-daily-indexchartprice"
PATH_RANK_VOLUME = "/uapi/domestic-stock/v1/quotations/volume-rank"
PATH_RANK_FLUCTUATION = "/uapi/domestic-stock/v1/ranking/fluctuation"
PATH_RANK_VOLUME_POWER = "/uapi/domestic-stock/v1/ranking/volume-power"

READ_ONLY_TRS = frozenset({TR_PRICE, TR_MINUTE, TR_DAILY, TR_INDEX_DAILY,
                           TR_RANK_VOLUME, TR_RANK_FLUCTUATION, TR_RANK_VOLUME_POWER})
READ_ONLY_PATHS = frozenset({PATH_PRICE, PATH_MINUTE, PATH_DAILY, PATH_INDEX_DAILY,
                             PATH_RANK_VOLUME, PATH_RANK_FLUCTUATION,
                             PATH_RANK_VOLUME_POWER})

BASE_URL_LIVE = "https://openapi.koreainvestment.com:9443"
BASE_URL_PAPER = "https://openapivts.koreainvestment.com:29443"

TOKEN_SAFETY_MARGIN_S = 600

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
        raise KisCallError(f"현재가 조회 실패({symbol}) rt_cd={envelope.get('rt_cd')} "
                           f"msg={envelope.get('msg1')}",
                           msg_cd=str(envelope.get("msg_cd") or ""))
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

    def quote(self, symbol: str) -> Quote:
        self._require(symbol)
        return parse_quote(symbol, self._call(PATH_PRICE, TR_PRICE, price_params(symbol)))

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
            page = self.minute_bars(symbol, stamp)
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

    def index_daily(self, start: str, end: str, *, index_code: str = "1001") -> list[dict]:
        """지수 일봉(기본 코스닥 1001) — 시장 필터 상태 계산용 조회 전용 호출."""
        return parse_index_rows(self._call(PATH_INDEX_DAILY, TR_INDEX_DAILY,
                                           index_params(start, end, index_code=index_code)),
                                symbol=index_code)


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
