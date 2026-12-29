"""KIS 국내주식 어댑터 — REST payload 생성과 전송을 분리한다.

구조
  * `build_*`·`*_params` 함수는 **dict 만 만든다**. 네트워크·인증·시간에 의존하지 않으므로
    단위테스트가 payload 를 그대로 검증할 수 있다(이 프로그램에서 가장 자주 틀리는 부분이 TR ID·필드명).
  * `KisClient` 는 `transport` 콜러블을 주입받는다. transport 가 None 이면 **어떤 네트워크도
    일어나지 않고** `NoTransport` 로 멈춘다. 기본 실행(`--plan`)은 이 상태로 돈다.
  * `HttpTransport` 만 urllib 를 쓰고, import 도 호출 시점에 한다. 모듈 import 만으로는
    소켓이 열리지 않는다.
  * 접근토큰은 `TokenProvider` 가 발급·캐시한다(`state/token_cache.json`, `.gitignore`). 토큰 발급은
    앱키당 분당 1회 제한이 있어 파일 캐시가 없으면 재시작마다 1분을 기다리게 된다.
  * `place_order` 는 보내기 직전에 종목·2중 잠금·하드캡을 **다시** 본다(runner 를 거치지 않는
    호출부도 막기 위한 두 번째 층). 매수에만 금액 상한을 적용한다 — 매도(리스크 청산)는
    상한에 막히면 손실이 커지므로 막지 않는다.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from .config import HARD_CAP_PER_SYMBOL_KRW, HARD_CAP_TOTAL_KRW, OBSERVE_ONLY_SYMBOLS, Config
from .guards import (
    EXIT_PLAN_INVALID,
    LiveBlocked,
    QuoteFailed,
    SymbolGuardBlocked,
    check_cap,
    live_gate,
    require_live,
    require_symbol,
)

BASE_URL_PAPER = "https://openapivts.koreainvestment.com:29443"
BASE_URL_LIVE = "https://openapi.koreainvestment.com:9443"

PATH_PRICE = "/uapi/domestic-stock/v1/quotations/inquire-price"
TR_PRICE = "FHKST01010100"
PATH_BOOK = "/uapi/domestic-stock/v1/quotations/inquire-asking-price-exp-ccn"
TR_BOOK = "FHKST01010200"
PATH_DAILY = "/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice"
TR_DAILY = "FHKST03010100"
PATH_INDEX_DAILY = "/uapi/domestic-stock/v1/quotations/inquire-daily-indexchartprice"
TR_INDEX_DAILY = "FHKUP03500100"
PATH_ORDER = "/uapi/domestic-stock/v1/trading/order-cash"
TR_ORDER_BUY = "TTTC0802U"
TR_ORDER_SELL = "TTTC0801U"
TR_ORDER_BUY_PAPER = "VTTC0802U"
TR_ORDER_SELL_PAPER = "VTTC0801U"
PATH_BALANCE = "/uapi/domestic-stock/v1/trading/inquire-balance"
TR_BALANCE = "TTTC8434R"
PATH_TOKEN = "/oauth2/tokenP"

ORD_DVSN_LIMIT = "00"

# 1회 호출 최대 건수(한국투자 문서): 국내주식 일봉 100건 · 업종 일봉 50건.
DAILY_PAGE = 100
INDEX_PAGE = 50
# 토큰 만료 5분 전에 미리 갱신한다(장중 만료로 주문이 끊기지 않게).
TOKEN_SAFETY_MARGIN_S = 300
CUST_TYPE = "P"

# 코스닥 종합지수 ^KQ11 ↔ KIS 업종코드 1001(코스피 0001, 코스피200 2001).
INDEX_CODES = {
    "^KQ11": "1001", "KQ11": "1001", "1001": "1001",
    "^KS11": "0001", "KS11": "0001", "0001": "0001",
    "2001": "2001",
}
KST = timezone(timedelta(hours=9))


class NoTransport(RuntimeError):
    """전송 어댑터가 주입되지 않았다 — 계획 모드에서는 정상이다."""


class KISError(RuntimeError):
    """KIS 호출 실패. transport=True 면 요청이 서버에 닿았는지 알 수 없다(결과 미확인)."""

    def __init__(self, message: str, *, transport: bool = False, payload: Any = None):
        super().__init__(message)
        self.transport = transport
        self.payload = payload


class OrderRejected(KISError):
    """KIS 가 주문을 **거부**했다(rt_cd≠0). 접수되지 않았으므로 재전송 판단은 호출부 몫이다."""

    def __init__(self, message: str, *, payload: Any = None):
        super().__init__(message, transport=False, payload=payload)
        self.code = EXIT_PLAN_INVALID


# ---------------------------------------------------------------- 시간
def now_kst() -> datetime:
    return datetime.now(KST)


def _ymd(value: date) -> str:
    return value.strftime("%Y%m%d")


# ---------------------------------------------------------------- payload
def price_params(symbol: str) -> dict:
    return {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": str(symbol)}


def daily_params(symbol: str, start: str, end: str, *, adjusted: bool = True) -> dict:
    """일봉 조회. 날짜는 YYYYMMDD, adjusted=True 면 수정주가(FID_ORG_ADJ_PRC=0)."""
    for value in (start, end):
        if len(value) != 8 or not value.isdigit():
            raise ValueError(f"날짜는 YYYYMMDD 8자리입니다: {value!r}")
    return {
        "FID_COND_MRKT_DIV_CODE": "J",
        "FID_INPUT_ISCD": str(symbol),
        "FID_INPUT_DATE_1": start,
        "FID_INPUT_DATE_2": end,
        "FID_PERIOD_DIV_CODE": "D",
        "FID_ORG_ADJ_PRC": "0" if adjusted else "1",
    }


def index_code_for(market_symbol: str) -> str:
    """`^KQ11` 같은 지수 표기를 KIS 업종코드로. 모르는 표기는 조용히 넘기지 않는다."""
    code = INDEX_CODES.get(str(market_symbol).strip().upper())
    if not code:
        raise QuoteFailed(
            f"지원하지 않는 지수입니다: {market_symbol!r} "
            f"(지원: {', '.join(sorted(set(INDEX_CODES)))} → KIS 업종코드)"
        )
    return code


def index_params(market_symbol: str, start: str, end: str) -> dict:
    """업종 일봉(FHKUP03500100). FID_COND_MRKT_DIV_CODE=U(업종)."""
    for value in (start, end):
        if len(value) != 8 or not value.isdigit():
            raise ValueError(f"날짜는 YYYYMMDD 8자리입니다: {value!r}")
    return {
        "FID_COND_MRKT_DIV_CODE": "U",
        "FID_INPUT_ISCD": index_code_for(market_symbol),
        "FID_INPUT_DATE_1": start,
        "FID_INPUT_DATE_2": end,
        "FID_PERIOD_DIV_CODE": "D",
    }


def order_body(*, cano: str, acnt_prdt_cd: str, symbol: str, qty: int,
               price: int, ord_dvsn: str = ORD_DVSN_LIMIT) -> dict:
    if ord_dvsn != ORD_DVSN_LIMIT:
        raise ValueError("시장가 주문은 이 프로그램에서 금지입니다(지정가 00만 허용).")
    if qty <= 0:
        raise ValueError("주문 수량은 1주 이상입니다.")
    if price <= 0:
        raise ValueError("지정가가 0 이하입니다.")
    if not str(symbol).isdigit() or len(str(symbol)) != 6:
        raise ValueError(f"종목코드는 6자리 숫자입니다: {symbol!r}")
    return {
        "CANO": str(cano),
        "ACNT_PRDT_CD": str(acnt_prdt_cd),
        "PDNO": str(symbol),
        "ORD_DVSN": ord_dvsn,
        "ORD_QTY": str(int(qty)),
        "ORD_UNPR": str(int(price)),
    }


def order_tr_id(side: str, env: str = "live") -> str:
    """주문 TR — 실전 TTTC0802U/0801U, 모의 VTTC0802U/0801U."""
    if side not in ("buy", "sell"):
        raise ValueError("side 는 buy 또는 sell 입니다.")
    paper = str(env).strip().lower() == "paper"
    if side == "buy":
        return TR_ORDER_BUY_PAPER if paper else TR_ORDER_BUY
    return TR_ORDER_SELL_PAPER if paper else TR_ORDER_SELL


def auth_headers(*, app_key: str, app_secret: str, access_token: str, tr_id: str,
                 cust_type: str = "") -> dict:
    if not app_key or not app_secret or not access_token:
        raise ValueError("앱키·시크릿·접근토큰은 비어 있을 수 없습니다.")
    headers = {
        "content-type": "application/json; charset=utf-8",
        "authorization": f"Bearer {access_token}",
        "appkey": app_key,
        "appsecret": app_secret,
        "tr_id": tr_id,
    }
    if cust_type:
        headers["custtype"] = cust_type
    return headers


@dataclass
class Quote:
    symbol: str
    last: int
    ask1: int
    bid1: int
    volume: int
    vi_code: str = ""

    @property
    def spread(self) -> int:
        return max(0, self.ask1 - self.bid1)


def parse_price(symbol: str, price_envelope: Mapping[str, Any],
                book_envelope: Mapping[str, Any]) -> Quote:
    """현재가 응답의 output 과 호가 응답의 output1 을 합쳐 Quote 를 만든다."""
    for kind, envelope in (("시세", price_envelope), ("호가", book_envelope)):
        if str(envelope.get("rt_cd")) != "0":
            raise QuoteFailed(f"{kind} 조회 실패 rt_cd={envelope.get('rt_cd')} msg={envelope.get('msg1')}")
    try:
        price = price_envelope["output"]
        book = book_envelope["output1"]
        values = (price["stck_prpr"], book["askp1"], book["bidp1"], price["acml_vol"])
        numbers = [float(str(value)) for value in values]
        if any(number < 0 for number in numbers):
            raise ValueError("음수 시세 필드")
        last, ask1, bid1, volume = map(int, numbers)
        return Quote(symbol=str(symbol), last=last, ask1=ask1, bid1=bid1, volume=volume,
                     vi_code=str(price.get("vi_cls_code") or ""))
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise QuoteFailed(f"시세 응답 필드가 누락되었거나 잘못되었습니다: {exc}") from exc


# ---------------------------------------------------------------- 자격증명
@dataclass(frozen=True)
class Credentials:
    """KIS 앱키·계좌. 값은 **환경변수/.env** 에서만 읽는다(config.json 금지)."""

    app_key: str = ""
    app_secret: str = ""
    cano: str = ""
    acnt_prdt_cd: str = "01"

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "Credentials":
        import os
        env = os.environ if environ is None else environ
        return cls(
            app_key=str(env.get("KIS_APP_KEY", "") or "").strip(),
            app_secret=str(env.get("KIS_APP_SECRET", "") or "").strip(),
            cano=str(env.get("KIS_CANO", "") or "").strip(),
            acnt_prdt_cd=str(env.get("KIS_ACNT_PRDT_CD", "") or "01").strip() or "01",
        )

    @property
    def missing(self) -> list[str]:
        names = []
        if not self.app_key:
            names.append("KIS_APP_KEY")
        if not self.app_secret:
            names.append("KIS_APP_SECRET")
        if not self.cano:
            names.append("KIS_CANO")
        if not self.acnt_prdt_cd:
            names.append("KIS_ACNT_PRDT_CD")
        return names

    @property
    def complete(self) -> bool:
        return not self.missing

    def describe_missing(self) -> str:
        return "·".join(self.missing)


# ---------------------------------------------------------------- 토큰
def _fingerprint(base_url: str, app_key: str) -> str:
    """캐시 파일에 앱키 원문을 남기지 않기 위한 짧은 지문."""
    return hashlib.sha256(f"{base_url}|{app_key}".encode("utf-8")).hexdigest()[:16]


class TokenCache:
    """접근토큰 파일 캐시(`state/token_cache.json`). 앱키 원문 대신 지문만 저장한다."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def load(self, *, base_url: str, app_key: str,
             now: float | None = None) -> tuple[str, float] | None:
        if not self.path.exists():
            return None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if str(data.get("fingerprint") or "") != _fingerprint(base_url, app_key):
            return None
        token = str(data.get("access_token") or "")
        try:
            expires_at = float(data.get("expires_at") or 0)
        except (TypeError, ValueError):
            return None
        current = time.time() if now is None else float(now)
        if not token or expires_at <= current + TOKEN_SAFETY_MARGIN_S:
            return None
        return token, expires_at

    def save(self, *, base_url: str, app_key: str, token: str, expires_at: float) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "fingerprint": _fingerprint(base_url, app_key),
            "base_url": base_url,
            "access_token": token,
            "expires_at": float(expires_at),
            "issued_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        # 토큰 파일은 소유자만 읽을 수 있게(0600) — POSIX. Windows 에서는 읽기전용 비트만 의미.
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(self.path)

    def clear(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


@dataclass
class TokenResponse:
    access_token: str
    expires_at: float


def parse_token_response(payload: Mapping[str, Any], *, now: float | None = None) -> TokenResponse:
    """tokenP 응답 → (토큰, 만료 epoch). 만료 표기가 없으면 12시간으로 보수적으로 본다."""
    token = str(payload.get("access_token") or "").strip()
    if not token:
        raise KISError(f"토큰 응답에 access_token 이 없습니다: {payload}")
    current = time.time() if now is None else float(now)
    expires_at = current + 12 * 3600
    raw_in = payload.get("expires_in")
    if raw_in not in (None, ""):
        try:
            expires_at = current + float(raw_in)
        except (TypeError, ValueError):
            pass
    else:
        stamp = str(payload.get("access_token_token_expired") or "").strip()
        if stamp:
            try:
                parsed = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").replace(tzinfo=KST)
                expires_at = parsed.timestamp()
            except ValueError:
                pass
    return TokenResponse(token, expires_at)


def _urlopen_json(method: str, url: str, headers: Mapping[str, str],
                  data: bytes | None, timeout: float) -> tuple[int, Any]:
    """기본 HTTP 실행기 — 테스트는 같은 모양의 콜러블을 주입한다."""
    import urllib.error
    import urllib.request

    request = urllib.request.Request(url, data=data, headers=dict(headers), method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            raw = response.read().decode("utf-8")
            return int(getattr(response, "status", 200)), json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:      # 4xx·5xx 도 본문을 읽어 판정한다
        raw = exc.read().decode("utf-8", "replace") if hasattr(exc, "read") else ""
        try:
            return int(exc.code), json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return int(exc.code), {"raw": raw[:400]}


class TokenProvider:
    """접근토큰 발급·캐시. 파일 캐시 → 없으면 발급(앱키당 분당 1회 제한 고려)."""

    def __init__(self, *, base_url: str, app_key: str, app_secret: str,
                 cache: TokenCache | None = None, timeout: float = 5.0,
                 opener: Callable[..., tuple[int, Any]] | None = None,
                 clock: Callable[[], float] = time.time):
        self.base_url = base_url
        self.app_key = app_key
        self.app_secret = app_secret
        self.cache = cache
        self.timeout = timeout
        self._opener = opener
        self._clock = clock
        self._token = ""
        self._expires_at = 0.0
        self.issuances = 0        # 테스트·로그용 — 실제 발급 횟수

    @property
    def opener(self) -> Callable[..., tuple[int, Any]]:
        return self._opener or _urlopen_json

    def token(self) -> str:
        if self._token and self._expires_at > self._clock() + TOKEN_SAFETY_MARGIN_S:
            return self._token
        if self.cache is not None:
            cached = self.cache.load(base_url=self.base_url, app_key=self.app_key,
                                     now=self._clock())
            if cached:
                self._token, self._expires_at = cached
                return self._token
        self._issue()
        return self._token

    def invalidate(self) -> None:
        self._token = ""
        self._expires_at = 0.0
        if self.cache is not None:
            self.cache.clear()

    def _issue(self) -> None:
        body = json.dumps({"grant_type": "client_credentials", "appkey": self.app_key,
                           "appsecret": self.app_secret}).encode("utf-8")
        headers = {"content-type": "application/json; charset=utf-8"}
        try:
            status, payload = self.opener("POST", self.base_url + PATH_TOKEN, headers, body,
                                          self.timeout)
        except (TimeoutError, OSError) as exc:
            raise KISError(f"토큰 발급 전송 오류: {exc}", transport=True) from exc
        if int(status) != 200 or not isinstance(payload, Mapping):
            raise KISError(f"토큰 발급 실패 HTTP {status}: {payload}", payload=payload)
        response = parse_token_response(payload, now=self._clock())
        self._token = response.access_token
        self._expires_at = response.expires_at
        self.issuances += 1
        if self.cache is not None:
            self.cache.save(base_url=self.base_url, app_key=self.app_key,
                            token=self._token, expires_at=self._expires_at)


# ---------------------------------------------------------------- client
Transport = Callable[[str, str, str, Mapping[str, Any] | None, Any], dict]


class KisClient:
    """전송 어댑터를 주입받는 클라이언트. transport 가 없으면 네트워크 0회."""

    def __init__(self, cfg: Config, *, transport: Transport | None = None,
                 cano: str = "", acnt_prdt_cd: str = "", app_key: str = "",
                 app_secret: str = "", access_token: str = ""):
        self.cfg = cfg
        self.transport = transport
        self.cano = cano
        self.acnt_prdt_cd = acnt_prdt_cd
        self.app_key = app_key
        self.app_secret = app_secret
        self.access_token = access_token

    @property
    def base_url(self) -> str:
        return BASE_URL_LIVE if self.cfg.env == "live" else BASE_URL_PAPER

    def tr_order(self, side: str) -> str:
        """이 계좌 구분(paper/live)에 맞는 주문 TR."""
        return order_tr_id(side, env=self.cfg.env)

    # ------------------------------------------------------------ 조회
    def _call(self, path: str, tr_id: str, params: Mapping[str, Any] | None = None,
              body: Any = None) -> dict:
        if self.transport is None:
            raise NoTransport(
                "전송 어댑터가 없습니다 — 이 실행은 계획/드라이런이며 KIS 를 호출하지 않습니다."
            )
        try:
            result = self.transport(self.base_url, path, tr_id, params, body)
        except (TimeoutError, OSError) as exc:
            raise KISError(f"KIS 전송 오류: {exc}", transport=True) from exc
        except json.JSONDecodeError as exc:
            raise KISError(f"KIS 응답이 JSON 이 아닙니다: {exc}", transport=True) from exc
        if not isinstance(result, dict):
            raise KISError(f"KIS 응답 형식이 아닙니다: {type(result).__name__}", transport=True)
        return result

    def quote(self, symbol: str) -> Quote:
        require_symbol(self.cfg, symbol)
        params = price_params(symbol)
        price_envelope = self._call(PATH_PRICE, TR_PRICE, params)
        book_envelope = self._call(PATH_BOOK, TR_BOOK, params)
        return parse_price(symbol, price_envelope, book_envelope)

    def daily_bars(self, symbol: str, start: str, end: str) -> list[dict]:
        require_symbol(self.cfg, symbol)
        envelope = self._call(PATH_DAILY, TR_DAILY, daily_params(symbol, start, end))
        if envelope.get("rt_cd") != "0":
            raise QuoteFailed(f"일봉 조회 실패: {envelope.get('msg1')}")
        return list(envelope.get("output2") or [])

    def daily_bars_paged(self, symbol: str, *, sessions: int = 200,
                         end: date | None = None, max_calls: int = 8) -> list[dict]:
        """일봉을 최근 `sessions`개 목표로 모은다(1회 100건 제한 → 종료일을 과거로 밀며 재조회).

        빈 날짜 행(`stck_bsop_date` 없음)은 버린다 — 구간을 채우려고 오는 자리표시자다.
        한 페이지라도 rt_cd≠0 이면 `QuoteFailed`(fail-closed).
        """
        require_symbol(self.cfg, symbol)
        end_date = end or now_kst().date()
        start_date = end_date - timedelta(days=int(sessions * 1.7) + 10)
        cur_end = end_date
        rows: dict[str, dict] = {}
        for _ in range(max_calls):
            envelope = self._call(PATH_DAILY, TR_DAILY,
                                  daily_params(symbol, _ymd(start_date), _ymd(cur_end)))
            if str(envelope.get("rt_cd")) != "0":
                raise QuoteFailed(
                    f"일봉 조회 실패({symbol}) rt_cd={envelope.get('rt_cd')} "
                    f"msg={envelope.get('msg_cd')} {envelope.get('msg1')}"
                )
            page = [r for r in (envelope.get("output2") or [])
                    if str(r.get("stck_bsop_date") or "").strip()]
            if not page:
                break
            for row in page:
                rows[str(row["stck_bsop_date"])] = row
            oldest = min(str(r["stck_bsop_date"]) for r in page)
            if len(page) < DAILY_PAGE or oldest <= _ymd(start_date):
                break
            cur_end = datetime.strptime(oldest, "%Y%m%d").date() - timedelta(days=1)
        return sorted(rows.values(), key=lambda r: str(r["stck_bsop_date"]))

    def index_bars(self, market_symbol: str | None = None, *, sessions: int = 90,
                   end: date | None = None, max_calls: int = 6) -> list[dict]:
        """코스닥(^KQ11=업종 1001) 일봉. 1회 50건 제한 → 같은 방식으로 페이지를 넘긴다."""
        symbol = market_symbol or self.cfg.market_symbol
        end_date = end or now_kst().date()
        start_date = end_date - timedelta(days=int(sessions * 1.8) + 10)
        cur_end = end_date
        rows: dict[str, dict] = {}
        for _ in range(max_calls):
            envelope = self._call(PATH_INDEX_DAILY, TR_INDEX_DAILY,
                                  index_params(symbol, _ymd(start_date), _ymd(cur_end)))
            if str(envelope.get("rt_cd")) != "0":
                raise QuoteFailed(
                    f"지수 일봉 조회 실패({symbol}) rt_cd={envelope.get('rt_cd')} "
                    f"msg={envelope.get('msg_cd')} {envelope.get('msg1')}"
                )
            page = [r for r in (envelope.get("output2") or [])
                    if str(r.get("stck_bsop_date") or "").strip()]
            if not page:
                break
            for row in page:
                rows[str(row["stck_bsop_date"])] = row
            oldest = min(str(r["stck_bsop_date"]) for r in page)
            if len(page) < INDEX_PAGE or oldest <= _ymd(start_date):
                break
            cur_end = datetime.strptime(oldest, "%Y%m%d").date() - timedelta(days=1)
        return sorted(rows.values(), key=lambda r: str(r["stck_bsop_date"]))

    # ------------------------------------------------------------ 주문
    def place_order(self, *, symbol: str, side: str, qty: int, price: int,
                    amount_krw: float | None = None,
                    ord_dvsn: str = ORD_DVSN_LIMIT, dry_run: bool = True,
                    used_total_krw: float = 0.0) -> dict:
        """주문 1건. dry_run 이면 payload 만 돌려주고 전송하지 않는다.

        전송 전 검사(순서 고정)
          1) 종목 가드(화이트리스트 · 섀도 관찰 전용 매수 차단)
          2) 2중 잠금 — KIS_ENV=live + DRY_RUN=false + ALLOW_LIVE=true
          3) 하드캡(매수만): 주문 1건 금액 ≤ 400,000원, 합산 ≤ 800,000원
          4) 주문구분 지정가(00)
        매도는 3)을 적용하지 않는다 — 리스크 청산이 매수 상한에 막히면 안 된다.
        """
        require_symbol(self.cfg, symbol)
        if side == "buy" and symbol in OBSERVE_ONLY_SYMBOLS:
            raise SymbolGuardBlocked(f"{symbol} [섀도 관찰 전용] — 매수할 수 없습니다.")
        body = order_body(cano=self.cano, acnt_prdt_cd=self.acnt_prdt_cd, symbol=symbol,
                          qty=qty, price=price, ord_dvsn=ord_dvsn)
        tr_id = self.tr_order(side)
        money = float(amount_krw) if amount_krw is not None else float(qty) * float(price)
        headers = auth_headers(app_key=self.app_key or "-", app_secret=self.app_secret or "-",
                               access_token=self.access_token or "-", tr_id=tr_id)
        payload = {"path": PATH_ORDER, "tr_id": tr_id, "body": body, "headers": headers,
                   "amount_krw": money, "symbol": symbol, "side": side}

        if dry_run or not self.cfg.is_live():
            gate = live_gate(self.cfg)
            payload["dry_run"] = True
            payload["blocked_reason"] = gate.reason()
            return payload

        require_live(self.cfg)
        if side == "buy":
            check_cap(money, cap_krw=self.cfg.effective_per_symbol_cap, what="주문 1건",
                      hard_cap=HARD_CAP_PER_SYMBOL_KRW)
            check_cap(used_total_krw + money, cap_krw=self.cfg.effective_total_cap,
                      what="주문 1건(합산)", hard_cap=HARD_CAP_TOTAL_KRW)
        payload["dry_run"] = False
        response = self._call(PATH_ORDER, tr_id, None, body)
        if str(response.get("rt_cd")) != "0":
            # rt_cd≠0 = KIS 가 확정 거부(접수되지 않음) → 락을 풀어도 되는 유일한 실패다.
            # HTTP 비-200·타임아웃은 여기 오지 않고 `KISError(transport=True)` 로 빠져 락을 유지한다.
            raise OrderRejected(
                f"KIS 주문 거부 {response.get('msg_cd')} {response.get('msg1')}",
                payload=response,
            )
        response.setdefault("rt_cd", "0")
        response.setdefault("tr_id", tr_id)
        return response


def live_client(cfg: Config, *, transport: Transport | None = None) -> KisClient:
    """실주문 클라이언트 생성. 잠금이 닫혀 있으면 만들지 않는다(fail-closed)."""
    gate = live_gate(cfg)
    if not gate.open:
        raise LiveBlocked(f"실주문 클라이언트 생성 거부 — {gate.reason()}")
    if transport is None:
        raise NoTransport("실주문에는 전송 어댑터가 필요합니다.")
    return KisClient(cfg, transport=transport)


class HttpTransport:
    """urllib 기반 실제 전송. **실주문 경로에서만** runner 가 주입한다.

    GET(시세·일봉)은 401/만료 응답에서 토큰을 한 번 갱신해 재시도한다. **주문(POST)은 재시도하지
    않는다** — 접수됐는지 모르는 주문을 다시 보내면 두 번 체결될 수 있다.
    """

    def __init__(self, *, app_key: str, app_secret: str, access_token: str = "",
                 token_provider: TokenProvider | None = None, timeout: float = 5.0,
                 opener: Callable[..., tuple[int, Any]] | None = None,
                 cust_type: str = CUST_TYPE):
        self.app_key = app_key
        self.app_secret = app_secret
        self.access_token = access_token
        self.token_provider = token_provider
        self.timeout = timeout
        self._opener = opener
        self.cust_type = cust_type

    @property
    def opener(self) -> Callable[..., tuple[int, Any]]:
        return self._opener or _urlopen_json

    def token(self) -> str:
        if self.token_provider is not None:
            return self.token_provider.token()
        return self.access_token

    def __call__(self, base_url: str, path: str, tr_id: str,
                 params: Mapping[str, Any] | None, body: Any) -> dict:
        import urllib.parse

        method = "POST" if body is not None else "GET"
        url = base_url + path
        if params:
            url = url + "?" + urllib.parse.urlencode(dict(params))
        data = json.dumps(body).encode("utf-8") if body is not None else None

        attempts = 0
        while True:
            headers = auth_headers(app_key=self.app_key, app_secret=self.app_secret,
                                   access_token=self.token(), tr_id=tr_id,
                                   cust_type=self.cust_type)
            try:
                status, payload = self.opener(method, url, headers, data, self.timeout)
            except (TimeoutError, OSError) as exc:
                raise KISError(f"KIS 전송 오류: {exc}", transport=True) from exc
            if int(status) == 200 and isinstance(payload, dict):
                return payload
            message = ""
            if isinstance(payload, Mapping):
                message = f"{payload.get('msg_cd', '')} {payload.get('msg1', '')}".strip()
            auth_expired = int(status) == 401 or (
                isinstance(payload, Mapping) and str(payload.get("msg_cd", "")) == "EGW00121"
            )
            if auth_expired and body is None and attempts == 0 and self.token_provider is not None:
                self.token_provider.invalidate()      # 만료·무효 토큰 → 1회만 갱신
                attempts += 1
                continue
            # 주문(POST)의 비-200 응답은 **접수 여부 미확인**이다[높음 6]. 500·게이트웨이 오류는
            # 주문이 서버에 닿아 처리됐을 수도 있으므로 transport=True 로 표시해 호출부가
            # 락을 유지하고 재전송하지 않게 한다. 조회(GET)는 상태를 바꾸지 않으므로 그대로 둔다.
            raise KISError(f"KIS HTTP {status} {message}".strip(),
                           transport=(body is not None), payload=payload)


def build_transport(cfg: Config, credentials: Credentials, *, state_dir: str | Path,
                    timeout: float = 5.0,
                    opener: Callable[..., tuple[int, Any]] | None = None,
                    cache: TokenCache | None = None) -> HttpTransport:
    """자격증명이 완비됐을 때만 HttpTransport 를 만든다(없으면 ConfigError).

    잠금(2중)은 여기서 보지 않는다 — 조회(읽기)는 잠금 없이도 정당하고, 주문은
    `KisClient.place_order` 와 runner 가 각각 다시 막는다.
    """
    from .config import ConfigError

    if not credentials.complete:
        raise ConfigError(
            f"KIS 자격증명이 없습니다: {credentials.describe_missing()} — .env 또는 환경변수로 넣으세요."
        )
    base_url = BASE_URL_LIVE if cfg.env == "live" else BASE_URL_PAPER
    token_cache = cache if cache is not None else TokenCache(Path(state_dir) / "token_cache.json")
    provider = TokenProvider(base_url=base_url, app_key=credentials.app_key,
                             app_secret=credentials.app_secret, cache=token_cache,
                             timeout=timeout, opener=opener)
    return HttpTransport(app_key=credentials.app_key, app_secret=credentials.app_secret,
                         token_provider=provider, timeout=timeout, opener=opener)


def build_client(cfg: Config, credentials: Credentials, *, transport: Transport | None) -> KisClient:
    """자격증명·전송 어댑터를 묶은 클라이언트. transport=None 이면 조회도 하지 않는다."""
    return KisClient(cfg, transport=transport, cano=credentials.cano,
                     acnt_prdt_cd=credentials.acnt_prdt_cd,
                     app_key=credentials.app_key, app_secret=credentials.app_secret)

