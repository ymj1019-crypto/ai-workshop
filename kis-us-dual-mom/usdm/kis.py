"""한국투자증권 해외주식(미국) OpenAPI 클라이언트 — 모의투자(VTS) 우선.

TR·URL·제약은 data/reports/taboi-us-kis-api-spec-20261205.md (KIS 전체문서
20261205 배포판 대조) 기준이다. 이 파일은 **호출 래퍼**이며, 주문은 아래 두 경우에만 나간다.
  - KIS_ENV=paper + runner 의 --send (모의 주문)
  - KIS_ENV=live + ALLOW_LIVE=true + --send (실전 2중 잠금) — 다만 주문 1건 금액이
    원화 상한(usdm/guard.py, 기본 1,000,000원)을 넘으면 여기서도 LiveOrderLimitExceeded 로 멈춘다.

모의투자 제약 요약
  - 주문은 지정가(00)만. 미국 매수 TR VTTT1002U / 매도 VTTT1001U(문서 내 VTTT1006U 혼재)
    → 매도만 'TR 미지원/없음' 성격의 오류에서 1회 교차 시도(일반 거부는 재전송 금지)
  - 현재가상세·분봉·미체결·기간손익·주간거래·복수종목시세: 모의 미지원
  - REST 유량 모의 초당 1건(실전 18건)
  - 소수점 주문 없음(1주 정수)
  - 잔고는 NASD/NYSE/AMEX 세 거래소를 모두 조회해 합친다(한 곳만 보면 SGOV 등 누락)
  - 일봉 xymd는 YYYYMMDD 원문 → YYYY-MM-DD로 정규화해 돌려준다(전략의 월 판정과 같은 형식)
"""
from __future__ import annotations

import datetime as dt
import math
import time
from dataclasses import dataclass, field
from typing import Mapping

from .config import Config
from .guard import LiveOrderLimitExceeded, check_single_live_order  # noqa: F401 (재노출)

# KIS 해외주식 주문·잔고용 거래소 코드(모의에서 쓰는 세 개). 시세 코드(NAS/NYS/AMS)와 다르다.
OVERSEAS_EXCHANGES = ("NASD", "NYSE", "AMEX")

# 기간별시세(HHDFS76240000) 페이지네이션 상한.
DAILY_PAGE_HINT = 100   # 문서상 1회 최대 건수 — 이보다 적게 오면 그 이전 데이터가 없다
DAILY_MAX_CALLS = 20    # 한 종목당 최대 호출(무한 루프·유량 폭주 방지). 300거래일이면 3~4회면 충분

HOST = {
    "paper": "https://openapivts.koreainvestment.com:29443",
    "live": "https://openapi.koreainvestment.com:9443",
}

TR = {
    # 시세 (모의 동일)
    "price": {"paper": "HHDFS00000300", "live": "HHDFS00000300"},
    "dailyprice": {"paper": "HHDFS76240000", "live": "HHDFS76240000"},
    # 계좌
    "balance": {"paper": "VTTS3012R", "live": "TTTS3012R"},
    "present_balance": {"paper": "VTRP6504R", "live": "CTRP6504R"},
    "psamount": {"paper": "VTTS3007R", "live": "TTTS3007R"},
    "ccnl": {"paper": "VTTS3035R", "live": "TTTS3035R"},
    # 주문 — 모의 매도는 VTTT1001U(표) / VTTT1006U(본문) 불일치가 있어 교차 시도한다.
    "order_buy": {"paper": "VTTT1002U", "live": "TTTT1002U"},
    "order_sell": {"paper": "VTTT1001U", "live": "TTTT1006U"},
    "order_sell_alt": {"paper": "VTTT1006U", "live": "TTTT1006U"},
    "order_cancel": {"paper": "VTTT1004U", "live": "TTTT1004U"},
}

PATH = {
    "price": "/uapi/overseas-price/v1/quotations/price",
    "dailyprice": "/uapi/overseas-price/v1/quotations/dailyprice",
    "balance": "/uapi/overseas-stock/v1/trading/inquire-balance",
    "present_balance": "/uapi/overseas-stock/v1/trading/inquire-present-balance",
    "psamount": "/uapi/overseas-stock/v1/trading/inquire-psamount",
    "ccnl": "/uapi/overseas-stock/v1/trading/inquire-ccnl",
    "order": "/uapi/overseas-stock/v1/trading/order",
    "order_cancel": "/uapi/overseas-stock/v1/trading/order-rvsecncl",
}


class KISError(RuntimeError):
    def __init__(self, msg: str, *, rt_cd: str = "", msg_cd: str = "", body: dict | None = None,
                 transport: bool = False):
        super().__init__(msg)
        self.rt_cd = rt_cd
        self.msg_cd = msg_cd
        self.body = body or {}
        # transport=True: 요청이 서버에 닿았는지 알 수 없는 실패(타임아웃·연결 끊김·DNS).
        # '거부'와 구분해야 전송 루프가 남은 주문을 보내지 않고 멈출 수 있다(F-01).
        self.transport = transport


def _request(call, *args, **kwargs):
    """requests 호출을 KISError 로 감싼다 — 네트워크 예외로 트레이스백을 내며 죽지 않게.

    트레이스백으로 프로세스가 죽으면 이미 브로커에 접수된 주문이 락도 로그도 없이 남는다
    (F-01). 여기서 transport=True 로 표시해, 전송 루프가 '거부 1건'이 아니라
    '결과 미확인 — 전송 중단'으로 다룰 수 있게 한다.
    """
    import requests

    try:
        return call(*args, **kwargs)
    except requests.RequestException as e:
        raise KISError(f"네트워크 오류({type(e).__name__}): {e}", transport=True) from e


# 매도 TR 교차 시도는 'TR 자체를 쓸 수 없다'는 성격의 응답에서만 한다.
# 일반 주문 거부(잔고 부족·호가 오류·장시간 외·유량 초과)에서 재전송하면 같은 주문이 두 번 나갈 수 있다.
TR_UNSUPPORTED_MARKERS = (
    "미지원", "지원하지 않", "제공하지 않", "찾을 수 없", "존재하지 않", "없는 tr",
    "not supported", "not found", "notfound", "invalid tr", "undefined tr",
)


def tr_unsupported(res: dict) -> bool:
    """응답이 TR 미지원/부재 성격인지 판정한다(문구 기반, 보수적으로).

    조건: 실패(rt_cd≠0)이면서 ①'TR' 언급이 있고 ②미지원·없음·not found 계열 문구가 함께 있을 때.
    한쪽만으로는 참이 되지 않게 해, '모의투자에서는 시장가를 지원하지 않습니다' 같은
    일반 거부에 반응하지 않도록 했다.
    """
    if str(res.get("rt_cd")) == "0":
        return False
    parts = [str(res.get("msg_cd", "")), str(res.get("msg1", ""))]
    body = res.get("body")
    if isinstance(body, dict):
        parts += [str(body.get("msg_cd", "")), str(body.get("msg1", "")), str(body.get("raw", ""))]
    elif body is not None:
        parts.append(str(body))
    text = " ".join(parts).lower()
    if "tr" not in text:
        return False
    return any(m in text for m in TR_UNSUPPORTED_MARKERS)


def iso_date(raw: object) -> str:
    """KIS 날짜 표기를 YYYY-MM-DD로 만든다. xymd는 YYYYMMDD, ctx 등은 이미 ISO일 수 있다."""
    d = str(raw or "").strip()
    if len(d) == 8 and d.isdigit():
        return f"{d[:4]}-{d[4:6]}-{d[6:]}"
    return d


class LiveTradingBlocked(KISError):
    """실전 주문 전송 차단.

    KIS_ENV=live 에서 --send 를 받아도 ALLOW_LIVE=true(그리고 DRY_RUN=false)가 함께
    켜지지 않으면 이 예외로 즉시 중단한다. runner 는 종료코드 9로 끝난다.
    """


# 매수가능금액(inquire-psamount, TTTS3007R / VTTS3007R) 응답에서 USD 금액으로 읽는 필드.
# 한국투자 문서·FAQ 기준: 통합증거금 신청계좌는 '통합' 기준 금액을 쓰라고 안내한다.
#  - echm_af_ord_psbl_amt  환전이후주문가능금액(통합증거금) — 1순위
#  - frcr_ord_psbl_amt1    외화주문가능금액1(통합증거금)
#  - ord_psbl_frcr_amt     주문가능외화금액
#  - ovrs_ord_psbl_amt     해외주문가능금액(외화 전용 — 통합증거금 계좌에서 $0으로 오는 필드)
PSAMOUNT_FOREIGN_AMOUNT = ("ovrs_ord_psbl_amt", "ord_psbl_frcr_amt")
PSAMOUNT_FOREIGN_QTY = ("max_ord_psbl_qty",)
PSAMOUNT_INTEGRATED_AMOUNT = ("echm_af_ord_psbl_amt", "frcr_ord_psbl_amt1")
PSAMOUNT_INTEGRATED_QTY = ("ovrs_max_ord_psbl_qty",)
BASIS_FOREIGN = "외화 기준"
BASIS_INTEGRATED = "통합증거금 기준"

# 적용 금액을 고르는 순서(1순위 = 통합증거금 기준 주문가능 외화금액).
PSAMOUNT_APPLIED_PRIORITY = (
    ("echm_af_ord_psbl_amt", BASIS_INTEGRATED),
    ("frcr_ord_psbl_amt1", BASIS_INTEGRATED),
    ("ord_psbl_frcr_amt", BASIS_FOREIGN),
    ("ovrs_ord_psbl_amt", BASIS_FOREIGN),
)
# 집 PC에서 실제 응답과 대조할 수 있게 남기는 필드 목록(모르는 필드는 무시).
PSAMOUNT_KNOWN_FIELDS = tuple(n for n, _ in PSAMOUNT_APPLIED_PRIORITY) + (
    "max_ord_psbl_qty", "ovrs_max_ord_psbl_qty", "ord_psbl_qty",
    "sll_ruse_psbl_amt", "tr_crcy_cd", "exrt",
)


def parse_usd_amount(value: object) -> float | None:
    """금액 필드를 안전하게 실수로 — 문자열·콤마·'$'·공백·빈값·None 을 모두 받는다.

    읽지 못한 값은 None(모름)으로 돌려준다. 0 과 구분해야 '필드가 없음'과
    '금액이 0'을 다르게 볼 수 있다.
    """
    if value is None or isinstance(value, bool):
        return None
    s = str(value).strip().replace(",", "").replace("$", "").replace(" ", "")
    if not s:
        return None
    try:
        v = float(s)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


@dataclass(frozen=True)
class BuyingPower:
    """매수가능금액 응답 해석 결과(표시·경고·전송 전 확인용).

    foreign_usd    외화 기준으로 쓸 수 있는 USD(외화 전용 필드, 없거나 0이면 None)
    integrated_usd 통합증거금 기준으로 쓸 수 있는 USD(없거나 0이면 None)
    applied_usd    우선순위(echm_af → frcr_ord_psbl_amt1 → ord_psbl_frcr_amt → ovrs_ord_psbl_amt)로
                   처음 읽힌 금액 — 실제로 쓸 수 있는 USD
    basis          적용 금액의 기준("외화 기준"/"통합증거금 기준"/"")
    source         적용 금액을 읽은 필드명(수량×단가로 계산했으면 그 표기)
    currency       응답의 거래통화코드(tr_crcy_cd)
    fields         응답에 있던 아는 필드의 원문 값(집 PC에서 실제 응답과 대조용)
    """

    foreign_usd: float | None
    integrated_usd: float | None
    applied_usd: float
    basis: str = ""
    source: str = ""
    currency: str = ""
    fields: dict = field(default_factory=dict)


def _first_amount(output: Mapping, names: tuple[str, ...]) -> tuple[float | None, str]:
    """후보 필드를 순서대로 보고 처음 읽히는(>0) 금액과 그 필드명. 없으면 (None, "")."""
    for name in names:
        v = parse_usd_amount(output.get(name))
        if v is not None and v > 0:
            return v, name
    return None, ""


def _first_qty(output: Mapping, names: tuple[str, ...], *, price: float) -> tuple[float | None, str]:
    """금액 필드가 비었을 때 수량 필드 × 주문단가로 USD 금액을 보정한다(절사된 수량이라 과소평가 = 안전)."""
    if price <= 0:
        return None, ""
    for name in names:
        q = parse_usd_amount(output.get(name))
        if q is not None and q > 0:
            return q * price, f"{name}×{price:,.2f}"
    return None, ""


def parse_buying_power(output: Mapping | None, *, price: float = 0.0) -> BuyingPower:
    """`psamount()` 응답(output)을 정규화해 '적용할 USD 금액'과 그 출처를 돌려준다.

    통합증거금 계좌는 외화 전용 필드(ovrs_ord_psbl_amt)가 $0으로 오고 통합 필드에만 금액이
    찍힌다(실전 조회 확인). 그래서 **1순위 `echm_af_ord_psbl_amt`(통합증거금 기준 주문가능
    외화금액)** → `frcr_ord_psbl_amt1` → `ord_psbl_frcr_amt` → `ovrs_ord_psbl_amt` 순으로 읽고,
    처음 값이 있는 필드를 적용값으로 쓴다. 금액 필드가 모두 비었으면 수량×단가로 보정한다.
    어느 쪽에도 쓸 수 있는 금액이 없으면 applied_usd=0, basis=""(확인 불가)로 돌려준다.
    """
    out: Mapping = output or {}
    foreign, f_src = _first_amount(out, PSAMOUNT_FOREIGN_AMOUNT)
    if foreign is None:
        foreign, f_src = _first_qty(out, PSAMOUNT_FOREIGN_QTY, price=price)
    integrated, i_src = _first_amount(out, PSAMOUNT_INTEGRATED_AMOUNT)
    if integrated is None:
        integrated, i_src = _first_qty(out, PSAMOUNT_INTEGRATED_QTY, price=price)

    applied, basis, source = 0.0, "", ""
    for name, name_basis in PSAMOUNT_APPLIED_PRIORITY:
        v = parse_usd_amount(out.get(name))
        if v is not None and v > 0:
            applied, basis, source = v, name_basis, name
            break
    if not source:                      # 금액 필드가 모두 비었음 → 수량×단가 보정값으로
        if integrated is not None and (foreign is None or integrated >= foreign):
            applied, basis, source = integrated, BASIS_INTEGRATED, i_src
        elif foreign is not None:
            applied, basis, source = foreign, BASIS_FOREIGN, f_src

    seen = {k: str(out.get(k)) for k in PSAMOUNT_KNOWN_FIELDS if k in out}
    return BuyingPower(foreign_usd=foreign, integrated_usd=integrated, applied_usd=applied,
                       basis=basis, source=source,
                       currency=str(out.get("tr_crcy_cd") or "").strip(), fields=seen)


@dataclass
class Quote:
    symbol: str
    last: float
    base: float
    zdiv: int
    ordy: str


class KISClient:
    def __init__(self, cfg: Config, *, timeout: float = 10.0):
        self.cfg = cfg
        self.timeout = timeout
        self._token: str | None = None
        self._token_at: float = 0.0
        self._last_call: float = 0.0

    # ---------------------------------------------------------------- 공통
    @property
    def host(self) -> str:
        return HOST[self.cfg.env]

    def _tr(self, name: str) -> str:
        return TR[name][self.cfg.env]

    def _throttle(self) -> None:
        # 모의 초당 1건. 실전도 이 초안은 5건/초 상한으로 보수적으로 둔다.
        gap = 1.1 if self.cfg.env == "paper" else 0.2
        wait = gap - (time.time() - self._last_call)
        if wait > 0:
            time.sleep(wait)
        self._last_call = time.time()

    def _headers(self, tr_id: str) -> dict:
        if not self.cfg.account.app_key:
            raise KISError("KIS_APP_KEY 환경변수가 없습니다. 모의투자용 앱키를 .env에 넣으세요.")
        return {
            "content-type": "application/json; charset=utf-8",
            "authorization": f"Bearer {self.token()}",
            "appkey": self.cfg.account.app_key,
            "appsecret": self.cfg.account.app_secret,
            "tr_id": tr_id,
            "custtype": "P",
        }

    def token(self) -> str:
        """접근토큰(24시간). 파일 캐시 대신 프로세스 캐시만 쓴다. 초당 1건 제한."""
        if self._token and time.time() - self._token_at < 3600 * 12:
            return self._token
        import requests

        self._throttle()
        body = {
            "grant_type": "client_credentials",
            "appkey": self.cfg.account.app_key,
            "appsecret": self.cfg.account.app_secret,
        }
        r = _request(requests.post, f"{self.host}/oauth2/tokenP", json=body, timeout=self.timeout)
        if r.status_code != 200:
            raise KISError(f"토큰 발급 실패 HTTP {r.status_code}", body=_safe_json(r))
        self._token = r.json().get("access_token", "")
        self._token_at = time.time()
        return self._token

    def _get(self, path: str, tr_id: str, params: dict) -> dict:
        import requests

        self._throttle()
        r = _request(requests.get, f"{self.host}{path}", headers=self._headers(tr_id),
                     params=params, timeout=self.timeout)
        body = _safe_json(r)
        if r.status_code != 200:
            raise KISError(f"HTTP {r.status_code} {path}", body=body)
        if str(body.get("rt_cd")) not in ("0", ""):
            raise KISError(f"{body.get('msg_cd')} {body.get('msg1')}", rt_cd=str(body.get("rt_cd")),
                           msg_cd=str(body.get("msg_cd")), body=body)
        return body

    def _post(self, path: str, tr_id: str, body: dict) -> dict:
        import requests

        self._throttle()
        r = _request(requests.post, f"{self.host}{path}", headers=self._headers(tr_id),
                     json=body, timeout=self.timeout)
        js = _safe_json(r)
        if r.status_code != 200:
            raise KISError(f"HTTP {r.status_code} {path}", body=js)
        return js  # 주문은 rt_cd를 호출부에서 판정(부분 실패 로그)

    # ---------------------------------------------------------------- 시세
    def quote(self, excd: str, symbol: str) -> Quote:
        """현재체결가. excd = NAS/NYS/AMS (시세 코드는 주문 코드와 다르다)."""
        b = self._get(PATH["price"], self._tr("price"), {"AUTH": "", "EXCD": excd, "SYMB": symbol})
        o = b.get("output", {})
        return Quote(symbol, float(o.get("last", 0) or 0), float(o.get("base", 0) or 0),
                     int(o.get("zdiv", 2) or 2), str(o.get("ordy", "")))

    @staticmethod
    def _prev_bymd(iso: str) -> str:
        """YYYY-MM-DD → 하루 전 YYYYMMDD(BYMD 형식). 읽지 못하면 빈 문자열."""
        try:
            return (dt.date.fromisoformat(str(iso)) - dt.timedelta(days=1)).strftime("%Y%m%d")
        except (TypeError, ValueError):
            return ""

    def daily(self, excd: str, symbol: str, *, sessions: int = 300, bymd: str = "",
              max_calls: int = DAILY_MAX_CALLS) -> list[tuple[str, float]]:
        """기간별시세(수정주가 MODP=1) — BYMD(조회 기준일)를 과거로 밀며 sessions개를 모은다.

        실응답은 1회 최대 100건인데 ctx_area_fk100/nk100(KEYB) 연속키가 비어 오는
        경우가 있어 KEYB만 믿으면 100행에서 멈춘다(모멘텀 252거래일 부족). 그래서
        이 페이지의 가장 오래된 날짜 **하루 전**을 다음 BYMD로 삼아 이어 조회한다.
        KEYB가 오면 그 방식(같은 BYMD + KEYB)을 먼저 쓰고, 비면 BYMD로 넘어간다.

        bymd 는 첫 호출의 기준일이다(KIS 형식 YYYYMMDD, 빈 값이면 최근부터).
        반환 날짜는 항상 YYYY-MM-DD다. KIS 응답의 xymd는 YYYYMMDD라 그대로 쓰면
        strategy의 d[:7]/today[:7] 월 판정과 어긋나 월말 신호일을 못 찾는다(버그1).
        같은 날짜가 두 번 오면 마지막 값을 남긴다(dict 병합).

        부분 실패 정책: **첫 페이지(가장 최근) 실패는 KISError 로 올린다** — 최근 시세가
        없으면 신호 자체가 틀어진다. **두 번째 페이지부터의 실패는 이미 모은 만큼 돌려주고**
        호출부가 길이를 보고 판정한다(모자라면 전략이 '모멘텀 계산 불가'로 멈춘다).
        무한 루프 방지: max_calls 상한 + '새 날짜가 늘지 않으면 중단'.
        유량 제한은 기존 _get → _throttle 경로를 그대로 탄다(추가 sleep 없음).
        """
        out: dict[str, float] = {}
        keyb = ""
        cursor = bymd
        calls = 0
        while len(out) < sessions and calls < max_calls:
            calls += 1
            params = {"AUTH": "", "EXCD": excd, "SYMB": symbol, "GUBN": "0", "BYMD": cursor, "MODP": "1"}
            if keyb:
                params["KEYB"] = keyb
            was_keyb = bool(keyb)
            try:
                b = self._get(PATH["dailyprice"], self._tr("dailyprice"), params)
            except KISError:
                if calls == 1:
                    raise          # 최근 페이지 실패 = 신호를 만들 수 없다
                break              # 이후 페이지 실패 = 모은 만큼으로 반환(호출부 판정)
            rows = b.get("output2") or []
            if not rows:
                break
            dates: list[str] = []
            added = 0
            for row in rows:
                d = iso_date(row.get("xymd", ""))
                try:
                    c = float(row.get("clos") or 0)
                except (TypeError, ValueError):
                    continue
                if d and c > 0:
                    dates.append(d)
                    if d not in out:
                        added += 1
                    out[d] = c
            if not dates:
                break
            nxt = str(b.get("ctx_area_fk100") or b.get("ctx_area_nk100") or "").strip()
            if nxt and added:
                keyb = nxt                     # KEYB 연속조회 우선(같은 BYMD)
                continue
            keyb = ""
            cursor = self._prev_bymd(min(dates))
            if not added:
                if was_keyb and cursor:
                    continue                   # KEYB가 같은 페이지만 돌려줌 → BYMD로 넘어간다
                break                          # BYMD 페이지에서 새 날짜 없음 = 더 오래된 데이터 없음
            if not cursor or len(rows) < DAILY_PAGE_HINT:
                break                          # 한 페이지가 100건 미만 = 그 이전 데이터 없음
        return sorted(out.items())[-sessions:]

    # ---------------------------------------------------------------- 계좌
    def present_balance(self, *, wcrc: str = "02", natn: str = "840") -> dict:
        """체결기준현재잔고. 모의는 output3(외화평가총액)만 정상 출력."""
        return self._get(PATH["present_balance"], self._tr("present_balance"), {
            "CANO": self.cfg.account.cano,
            "ACNT_PRDT_CD": self.cfg.account.acnt_prdt_cd,
            "WCRC_FRCR_DVSN_CD": wcrc,
            "NATN_CD": natn,
            "TR_MKET_CD": "00",
            "INQR_DVSN_CD": "00",
        })

    def nav_usd(self) -> float:
        """총자산(달러). output3.tot_asst_amt. 필드가 비면 예외 → 호출부에서 override 사용."""
        b = self.present_balance()
        out3 = b.get("output3") or {}
        for k in ("tot_asst_amt", "frcr_evlu_tota", "tot_dncl_amt"):
            v = out3.get(k)
            if v not in (None, ""):
                try:
                    return float(v)
                except ValueError:
                    continue
        raise KISError("총자산(tot_asst_amt) 필드를 읽지 못했습니다. --nav 로 지정하세요.", body=b)

    def holdings(self, excg: str | None = None) -> dict[str, int]:
        """해외주식 잔고 → {티커: 보유수량}.

        excg=None이면 NASD/NYSE/AMEX 세 거래소를 모두 조회해 합친다. 한 거래소만 보면
        다른 거래소 상장 ETF(SGOV 등)가 빠져 현재 비중이 0으로 계산되고, 그만큼
        불필요한 매수가 계획된다. 같은 티커가 두 조회에 나오면 한 번만 센다(중복 제거).
        어느 한 거래소라도 조회에 실패하면 예외를 그대로 올린다 — 일부만 읽은 잔고로
        주문을 계획하면 비중이 틀어진다.
        """
        exchanges = [excg] if excg else list(OVERSEAS_EXCHANGES)
        out: dict[str, int] = {}
        for ex in exchanges:
            for tk, q in self._holdings_one(ex).items():
                out[tk] = max(out.get(tk, 0), q)
        return out

    def _holdings_one(self, excg: str) -> dict[str, int]:
        b = self._get(PATH["balance"], self._tr("balance"), {
            "CANO": self.cfg.account.cano,
            "ACNT_PRDT_CD": self.cfg.account.acnt_prdt_cd,
            "OVRS_EXCG_CD": excg,
            "TR_CRCY_CD": "USD",
            "CTX_AREA_FK200": "",
            "CTX_AREA_NK200": "",
        })
        out: dict[str, int] = {}
        for row in b.get("output1") or []:
            tk = str(row.get("ovrs_pdno", "")).strip()
            try:
                q = int(float(row.get("ovrs_cblc_qty") or 0))
            except (TypeError, ValueError):
                q = 0
            if tk and q > 0:
                out[tk] = out.get(tk, 0) + q
        return out

    def psamount(self, ticker: str, price: float, excg: str = "NASD") -> dict:
        """매수가능금액. 외화 기준(ovrs_ord_psbl_amt/max_ord_psbl_qty)과
        통합 기준(frcr_ord_psbl_amt1/ovrs_max_ord_psbl_qty)을 함께 돌려준다."""
        b = self._get(PATH["psamount"], self._tr("psamount"), {
            "CANO": self.cfg.account.cano,
            "ACNT_PRDT_CD": self.cfg.account.acnt_prdt_cd,
            "OVRS_EXCG_CD": excg,
            "OVRS_ORD_UNPR": f"{price:.2f}",
            "ITEM_CD": ticker,
        })
        return b.get("output") or {}

    def ccnl(self, start: str, end: str = "") -> list[dict]:
        """주문체결내역(대사용). odno·ft_ord_qty·ft_ccld_qty·nccs_qty·prcs_stat_name."""
        b = self._get(PATH["ccnl"], self._tr("ccnl"), {
            "CANO": self.cfg.account.cano,
            "ACNT_PRDT_CD": self.cfg.account.acnt_prdt_cd,
            "PDNO": "%",
            "ORD_STRT_DT": start,
            "ORD_END_DT": end or start,
            "SLL_BUY_DVSN_CD": "00",
            "CCLD_NCCS_DVSN": "00",
            "OVRS_EXCG_CD": "%",
            "SORT_SQN": "DS",
            "ORD_DT": "",
            "ORD_GNO_BRNO": "",
            "ODNO": "",
            "CTX_AREA_FK200": "",
            "CTX_AREA_NK200": "",
        })
        return b.get("output") or []

    # ---------------------------------------------------------------- 주문
    def order(self, side: str, ticker: str, qty: int, price: float, excg: str) -> dict:
        """지정가 주문. 실전은 2중 잠금과 원화 상한을 통과해야 한다."""
        self._guard_live_order(side, ticker, qty, price)
        body = {
            "CANO": self.cfg.account.cano,
            "ACNT_PRDT_CD": self.cfg.account.acnt_prdt_cd,
            "OVRS_EXCG_CD": excg,
            "PDNO": ticker,
            "ORD_QTY": str(int(qty)),
            "OVRS_ORD_UNPR": f"{price:.2f}" if price >= 1 else f"{price:.4f}",
            "SLL_TYPE": "00" if side == "sell" else "",
            "ORD_SVR_DVSN_CD": "0",
            "ORD_DVSN": "00",      # 지정가만
        }
        tr = self._tr("order_buy") if side == "buy" else self._tr("order_sell")
        res = self._order_call(tr, body)
        if side == "sell" and str(res.get("rt_cd")) != "0" and tr_unsupported(res):
            # 문서 내 TR 불일치(VTTT1001U vs VTTT1006U) 대비 1회 교차 시도.
            # TR 미지원/없음 성격일 때만 — 잔고 부족·호가·장시간 외 같은 일반 거부에서는
            # 같은 주문을 두 번 보내지 않는다.
            alt = self._tr("order_sell_alt")
            if alt != tr:
                res = self._order_call(alt, body)
                res.setdefault("tr_alt", alt)
        res.setdefault("tr_id", tr)
        return res

    def _guard_live_order(self, side: str, ticker: str, qty: int, price: float) -> None:
        """실전 주문 직전 관문 — ①ALLOW_LIVE 잠금 ②주문 1건 원화 상한.

        runner 가 계획 단위로 먼저 막지만, 이 클라이언트를 직접 쓰는 호출부가 생겨도
        실전 주문이 잠금·상한을 우회하지 못하게 여기서 한 번 더 본다.
        모의(paper)는 그대로 통과한다.
        """
        if self.cfg.env != "live":
            return
        if not self.cfg.allow_live:
            raise LiveTradingBlocked(
                "실전 주문 전송은 ALLOW_LIVE=true 를 함께 켜야 합니다(KIS_ENV=live 2중 잠금)."
                " 모의투자는 KIS_ENV=paper 로 실행하세요.")
        check_single_live_order(
            self.cfg, side, ticker, qty, price,
            commission=float(self.cfg.fees.get("commission", 0.0)),
        )

    def _order_call(self, tr_id: str, body: dict) -> dict:
        """주문 1회 호출. HTTP 오류도 '거부' 응답으로 바꿔 호출부가 한 모양으로 판정하게 한다.

        다만 **결과를 모르는** 네트워크 실패(transport)는 '거부'로 바꾸지 않고 그대로 올린다.
        거부로 바꾸면 호출부가 다음 주문을 계속 보내, 접수됐을 수도 있는 주문 위에 또 주문한다.
        """
        try:
            return self._post(PATH["order"], tr_id, body)
        except KISError as e:
            if getattr(e, "transport", False):
                raise
            return {"rt_cd": e.rt_cd or "1", "msg_cd": e.msg_cd, "msg1": str(e), "body": e.body}


def _safe_json(r) -> dict:
    try:
        js = r.json()
        return js if isinstance(js, dict) else {"raw": js}
    except Exception:
        return {"raw": getattr(r, "text", "")[:400]}
