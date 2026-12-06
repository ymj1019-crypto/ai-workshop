"""한국투자증권 해외주식(미국) OpenAPI 클라이언트 — 모의투자(VTS) 우선.

TR·URL·제약은 data/reports/taboi-us-kis-api-spec-20261205.md (KIS 전체문서
20261205 배포판 대조) 기준이다. 이 파일은 **호출 래퍼**일 뿐이며, 이 초안은
실제 주문을 보내지 않는다(runner의 --send + KIS_ENV=paper 에서만).

모의투자 제약 요약
  - 주문은 지정가(00)만. 미국 매수 TR VTTT1002U / 매도 VTTT1001U(문서 내 VTTT1006U 혼재 → 교차 시도)
  - 현재가상세·분봉·미체결·기간손익·주간거래·복수종목시세: 모의 미지원
  - REST 유량 모의 초당 1건(실전 18건)
  - 소수점 주문 없음(1주 정수)
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from .config import Config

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
    def __init__(self, msg: str, *, rt_cd: str = "", msg_cd: str = "", body: dict | None = None):
        super().__init__(msg)
        self.rt_cd = rt_cd
        self.msg_cd = msg_cd
        self.body = body or {}


class LiveTradingBlocked(KISError):
    """실전 주문 전송 차단. 이 초안은 모의투자 1개월 테스트 전용이다."""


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
        r = requests.post(f"{self.host}/oauth2/tokenP", json=body, timeout=self.timeout)
        if r.status_code != 200:
            raise KISError(f"토큰 발급 실패 HTTP {r.status_code}", body=_safe_json(r))
        self._token = r.json().get("access_token", "")
        self._token_at = time.time()
        return self._token

    def _get(self, path: str, tr_id: str, params: dict) -> dict:
        import requests

        self._throttle()
        r = requests.get(f"{self.host}{path}", headers=self._headers(tr_id), params=params, timeout=self.timeout)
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
        r = requests.post(f"{self.host}{path}", headers=self._headers(tr_id), json=body, timeout=self.timeout)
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

    def daily(self, excd: str, symbol: str, *, sessions: int = 300, bymd: str = "") -> list[tuple[str, float]]:
        """기간별시세(수정주가 MODP=1). 1회 100건 → KEYB로 이어받아 sessions개를 모은다."""
        out: list[tuple[str, float]] = []
        keyb = ""
        guard = 0
        while len(out) < sessions and guard < 12:
            guard += 1
            params = {"AUTH": "", "EXCD": excd, "SYMB": symbol, "GUBN": "0", "BYMD": bymd, "MODP": "1"}
            if keyb:
                params["KEYB"] = keyb
            b = self._get(PATH["dailyprice"], self._tr("dailyprice"), params)
            rows = b.get("output2") or []
            if not rows:
                break
            for row in rows:
                d = str(row.get("xymd", ""))
                try:
                    c = float(row.get("clos") or 0)
                except ValueError:
                    continue
                if d and c > 0:
                    out.append((d, c))
            keyb = b.get("ctx_area_fk100") or b.get("ctx_area_nk100") or ""
            if not keyb or len(rows) < 100:
                break
        out.sort(key=lambda x: x[0])
        return out[-sessions:]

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

    def holdings(self, excg: str = "NASD") -> dict[str, int]:
        """해외주식 잔고 → {티커: 보유수량}. 모의 excg는 NASD/NYSE/AMEX만."""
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
            except ValueError:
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
        """지정가 주문. 실전은 코드 수준에서 차단한다."""
        if self.cfg.env != "paper":
            raise LiveTradingBlocked("실전 주문 전송은 이 초안에서 차단되어 있습니다(KIS_ENV=paper 전용).")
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
        res = self._post(PATH["order"], tr, body)
        if side == "sell" and str(res.get("rt_cd")) != "0":
            # 문서 내 TR 불일치(VTTT1001U vs VTTT1006U) 대비 1회 교차 시도
            alt = self._tr("order_sell_alt")
            if alt != tr:
                res = self._post(PATH["order"], alt, body)
        return res


def _safe_json(r) -> dict:
    try:
        js = r.json()
        return js if isinstance(js, dict) else {"raw": js}
    except Exception:
        return {"raw": getattr(r, "text", "")[:400]}
