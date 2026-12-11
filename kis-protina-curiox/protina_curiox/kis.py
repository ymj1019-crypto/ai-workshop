"""KIS 국내주식 어댑터 — REST payload 생성과 전송을 분리한다.

구조
  * `build_*` 함수는 **dict 만 만든다**. 네트워크·인증·시간에 의존하지 않으므로 단위테스트가
    payload 를 그대로 검증할 수 있다(이 프로그램에서 가장 자주 틀리는 부분이 TR ID·필드명).
  * `KisClient` 는 `transport` 콜러블을 주입받는다. transport 가 None 이면 **어떤 네트워크도
    일어나지 않고** `NoTransport` 로 멈춘다. 기본 실행(`--plan`)은 이 상태로 돈다.
  * `HttpTransport` 만 urllib 를 쓰고, import 도 호출 시점에 한다. 모듈 import 만으로는
    소켓이 열리지 않는다.
  * `place_order` 는 보내기 직전에 종목·2중 잠금·하드캡을 **다시** 본다(runner 를 거치지 않는
    호출부도 막기 위한 두 번째 층). 이 프로그램은 섀도/계획 전용 (주문 전송 미연결, DRY_RUN=true)이며
    runner 는 transport 를 주입하지 않는다.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .config import HARD_CAP_PER_SYMBOL_KRW, HARD_CAP_TOTAL_KRW, Config
from .guards import (
    CapExceeded,
    LiveBlocked,
    QuoteFailed,
    check_cap,
    live_gate,
    require_live,
    require_symbol,
)

BASE_URL_PAPER = "https://openapivts.koreainvestment.com:29443"
BASE_URL_LIVE = "https://openapi.koreainvestment.com:9443"

PATH_PRICE = "/uapi/domestic-stock/v1/quotations/inquire-price"
TR_PRICE = "FHKST01010100"
PATH_DAILY = "/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice"
TR_DAILY = "FHKST03010100"
PATH_ORDER = "/uapi/domestic-stock/v1/trading/order-cash"
TR_ORDER_BUY = "TTTC0802U"
TR_ORDER_SELL = "TTTC0801U"
PATH_BALANCE = "/uapi/domestic-stock/v1/trading/inquire-balance"
TR_BALANCE = "TTTC8434R"

ORD_DVSN_LIMIT = "00"


class NoTransport(RuntimeError):
    """전송 어댑터가 주입되지 않았다 — 계획 모드에서는 정상이다."""


class KISError(RuntimeError):
    def __init__(self, message: str, *, transport: bool = False, payload: Any = None):
        super().__init__(message)
        self.transport = transport
        self.payload = payload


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


def order_tr_id(side: str) -> str:
    if side == "buy":
        return TR_ORDER_BUY
    if side == "sell":
        return TR_ORDER_SELL
    raise ValueError("side 는 buy 또는 sell 입니다.")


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


def parse_price(symbol: str, envelope: Mapping[str, Any]) -> Quote:
    """inquire-price 응답 → Quote. 필드가 비면 QuoteFailed(계획을 만들지 않는다)."""
    if envelope.get("rt_cd") != "0":
        raise QuoteFailed(f"시세 조회 실패 rt_cd={envelope.get('rt_cd')} msg={envelope.get('msg1')}")
    out = envelope.get("output") or {}
    try:
        return Quote(symbol=str(symbol), last=int(out["stck_prpr"]),
                     ask1=int(out["askp1"]), bid1=int(out["bidp1"]),
                     volume=int(out.get("acml_vol") or 0),
                     vi_code=str(out.get("vi_cls_code") or ""))
    except (KeyError, TypeError, ValueError) as exc:
        raise QuoteFailed(f"시세 응답에 필요한 필드가 없습니다: {exc}") from exc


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

    # ------------------------------------------------------------ 조회
    def _call(self, path: str, tr_id: str, params: Mapping[str, Any] | None = None,
              body: Any = None) -> dict:
        if self.transport is None:
            raise NoTransport(
                "전송 어댑터가 없습니다 — 이 실행은 계획/드라이런이며 KIS 를 호출하지 않습니다."
            )
        try:
            return self.transport(self.base_url, path, tr_id, params, body)
        except (TimeoutError, OSError) as exc:
            raise KISError(f"KIS 전송 오류: {exc}", transport=True) from exc
        except json.JSONDecodeError as exc:
            raise KISError(f"KIS 응답이 JSON 이 아닙니다: {exc}", transport=True) from exc

    def quote(self, symbol: str) -> Quote:
        require_symbol(self.cfg, symbol)
        envelope = self._call(PATH_PRICE, TR_PRICE, price_params(symbol))
        return parse_price(symbol, envelope)

    def daily_bars(self, symbol: str, start: str, end: str) -> list[dict]:
        require_symbol(self.cfg, symbol)
        envelope = self._call(PATH_DAILY, TR_DAILY, daily_params(symbol, start, end))
        if envelope.get("rt_cd") != "0":
            raise QuoteFailed(f"일봉 조회 실패: {envelope.get('msg1')}")
        return list(envelope.get("output2") or [])

    # ------------------------------------------------------------ 주문
    def place_order(self, *, symbol: str, side: str, qty: int, price: int,
                    amount_krw: float | None = None,
                    ord_dvsn: str = ORD_DVSN_LIMIT, dry_run: bool = True,
                    used_total_krw: float = 0.0) -> dict:
        """주문 1건. dry_run 이면 payload 만 돌려주고 전송하지 않는다.

        전송 전 검사(순서 고정)
          1) 종목 가드(468530 고정)
          2) 2중 잠금 — KIS_ENV=live + DRY_RUN=false + ALLOW_LIVE=true
          3) 하드캡(주문 1건 금액 ≤ 400,000원, 합산 ≤ 800,000원)
          4) 주문구분 지정가(00)
        """
        require_symbol(self.cfg, symbol)
        body = order_body(cano=self.cano, acnt_prdt_cd=self.acnt_prdt_cd, symbol=symbol,
                          qty=qty, price=price, ord_dvsn=ord_dvsn)
        tr_id = order_tr_id(side)
        money = float(amount_krw) if amount_krw is not None else float(qty) * float(price)
        headers = auth_headers(app_key=self.app_key or "-", app_secret=self.app_secret or "-",
                               access_token=self.access_token or "-", tr_id=tr_id)
        payload = {"path": PATH_ORDER, "tr_id": tr_id, "body": body, "headers": headers,
                   "amount_krw": money, "symbol": symbol}

        if dry_run or not self.cfg.is_live():
            gate = live_gate(self.cfg)
            payload["dry_run"] = True
            payload["blocked_reason"] = gate.reason()
            return payload

        require_live(self.cfg)
        check_cap(money, cap_krw=self.cfg.effective_per_symbol_cap, what="주문 1건",
                  hard_cap=HARD_CAP_PER_SYMBOL_KRW)
        check_cap(used_total_krw + money, cap_krw=self.cfg.effective_total_cap,
                  what="주문 1건(합산)", hard_cap=HARD_CAP_TOTAL_KRW)
        payload["dry_run"] = False
        return self._call(PATH_ORDER, tr_id, None, body)


def live_client(cfg: Config, *, transport: Transport | None = None) -> KisClient:
    """실주문 클라이언트 생성. 잠금이 닫혀 있으면 만들지 않는다(fail-closed)."""
    gate = live_gate(cfg)
    if not gate.open:
        raise LiveBlocked(f"실주문 클라이언트 생성 거부 — {gate.reason()}")
    if transport is None:
        raise NoTransport("실주문에는 전송 어댑터가 필요합니다.")
    return KisClient(cfg, transport=transport)


class HttpTransport:
    """urllib 기반 실제 전송. **실주문 경로에서만** 생성한다."""

    def __init__(self, *, app_key: str, app_secret: str, access_token: str,
                 timeout: float = 5.0):
        self.app_key = app_key
        self.app_secret = app_secret
        self.access_token = access_token
        self.timeout = timeout

    def __call__(self, base_url: str, path: str, tr_id: str,
                 params: Mapping[str, Any] | None, body: Any) -> dict:
        import urllib.parse
        import urllib.request

        url = base_url + path
        method = "POST" if body is not None else "GET"
        data = None
        if params:
            url = url + "?" + urllib.parse.urlencode(params)
        headers = auth_headers(app_key=self.app_key, app_secret=self.app_secret,
                              access_token=self.access_token, tr_id=tr_id)
        if body is not None:
            data = json.dumps(body).encode("utf-8")
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
            return json.loads(response.read().decode("utf-8"))
