"""데이터 공급자 — 로컬 `sample/` JSON 과 KIS OpenAPI 를 **같은 모양**(Bar 목록)으로 만든다.

runner 의 모든 명령은 이 인터페이스만 본다. 그래서
  * 단위테스트는 `SampleFeed`(또는 가짜 피드)로 네트워크 없이 완결되고,
  * 실전 실행은 `LiveFeed` 로 같은 코드를 그대로 쓴다.

장중에 받은 **오늘 봉은 확정 종가가 아니다.** 신호·지표는 15:30 이후 확정 봉만 쓴다
(`trim_unconfirmed`). 이 규칙을 어기면 재현되지 않는 신호로 주문이 나간다.
"""
from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .config import SYMBOLS, Config
from .guards import MarketFilterBlocked, QuoteFailed, require_symbol
from .indicators import Bar, validate_bars
from .kis import KISError, KisClient, Quote, now_kst

# 스냅샷(MA60·ATR14·RSI14·20일 거래대금)을 만들려면 61봉이 필요하다.
MIN_BARS = 61
# MA60과 연속 확인에 필요한 봉을 여유 있게 조회한다.
MIN_INDEX_BARS = 60
CLOSE_CONFIRM = time(15, 30)      # 정규장 종가 확정 시각(KST)


def previous_session_date(today: date) -> date:
    """`today` 의 직전 평일(월~금). 휴장일 달력은 없어 주말만 건너뛴다."""
    ref = today - timedelta(days=1)
    while ref.weekday() >= 5:
        ref -= timedelta(days=1)
    return ref


def expected_last_bar_date(now: datetime | None = None) -> str:
    """지금 시점에 마지막 **확정** 일봉이 가져야 하는 날짜(직전 평일, YYYY-MM-DD)."""
    moment = now or now_kst()
    return previous_session_date(moment.date()).isoformat()


def ensure_fresh_bars(bars: Sequence[Bar], *, now: datetime | None = None,
                      what: str = "일봉") -> list[Bar]:
    """마지막 확정 봉이 직전 거래일(직전 평일)인지 확인한다 — 오래된 봉으로 신호·주문하지 않는다.

    휴장일 달력이 없어 휴장 다음 날은 보수적으로 막힐 수 있다(fail-closed). 봉은 그대로 돌려준다.
    """
    if not bars:
        raise QuoteFailed(f"{what} 이 비어 있습니다 — 봉 신선도 확인 불가(종료코드 14).")
    expected = expected_last_bar_date(now)
    last = str(bars[-1].date)
    if last != expected:
        raise QuoteFailed(
            f"{what} 마지막 확정 봉이 {last} 입니다 — 직전 거래일 {expected} 기준으로 "
            "오래되었거나 비정상입니다(신선도 가드, 종료코드 14)."
        )
    return list(bars)


# ---------------------------------------------------------------- 정규화
def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    try:
        number = float(text)
    except (TypeError, ValueError):
        return None
    return number if number == number else None


def _iso(raw: Any) -> str:
    """YYYYMMDD → YYYY-MM-DD. 이미 ISO 면 그대로."""
    text = str(raw or "").strip()
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return text


def normalize_daily_rows(rows: Iterable[Mapping[str, Any]], *,
                         symbol: str = "") -> list[Bar]:
    """국내주식 일봉(FHKST03010100) output2 → Bar(오름차순·중복 제거)."""
    return _normalize(rows, {
        "date": "stck_bsop_date", "open": "stck_oprc", "high": "stck_hgpr",
        "low": "stck_lwpr", "close": "stck_clpr", "volume": "acml_vol",
    }, what=f"일봉{(' ' + symbol) if symbol else ''}")


def normalize_index_rows(rows: Iterable[Mapping[str, Any]], *,
                         symbol: str = "") -> list[Bar]:
    """업종 일봉(FHKUP03500100) output2 → Bar. 필드명이 `bstp_nmix_*` 다."""
    return _normalize(rows, {
        "date": "stck_bsop_date", "open": "bstp_nmix_oprc", "high": "bstp_nmix_hgpr",
        "low": "bstp_nmix_lwpr", "close": "bstp_nmix_prpr", "volume": "acml_vol",
    }, what=f"지수 일봉{(' ' + symbol) if symbol else ''}")


def _normalize(rows: Iterable[Mapping[str, Any]], fields: Mapping[str, str], *,
               what: str) -> list[Bar]:
    """행을 Bar 로. 날짜 없음·0 이하 가격·고가<저가 행은 **버린다**(그 행 때문에 전체를 버리지 않음).

    대신 호출부가 봉 수를 보고 `MIN_BARS` 미만이면 fail-closed 로 멈춘다.
    """
    by_date: dict[str, Bar] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        day = _iso(row.get(fields["date"]))
        values = {key: _num(row.get(name)) for key, name in fields.items() if key != "date"}
        if len(day) != 10 or day[4] != "-" or day[7] != "-":
            continue
        open_, high, low, close = (values["open"], values["high"], values["low"], values["close"])
        volume = values["volume"] or 0.0
        if None in (open_, high, low, close):
            continue
        if min(open_, high, low, close) <= 0 or high < low or volume < 0:
            continue
        by_date[day] = Bar(date=day, open=open_, high=high, low=low, close=close, volume=volume)
    bars = sorted(by_date.values(), key=lambda b: b.date)
    if not bars:
        raise QuoteFailed(f"{what} 응답에 쓸 수 있는 봉이 없습니다.")
    return bars


def trim_unconfirmed(bars: Sequence[Bar], now: datetime | None = None) -> list[Bar]:
    """오늘 봉이 아직 확정 전(평일 15:30 이전)이면 버린다.

    장 마감 후·주말에는 오늘(또는 마지막) 봉이 확정값이므로 그대로 둔다.
    """
    moment = now or now_kst()
    if moment.weekday() >= 5 or moment.timetz().replace(tzinfo=None) >= CLOSE_CONFIRM:
        return list(bars)
    today = moment.date().isoformat()
    return [b for b in bars if b.date < today]


# ---------------------------------------------------------------- 로컬 샘플
def load_bars_file(path: str) -> tuple[str, list[Bar]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "bars" not in data:
        raise SystemExit(f"[오류] 일봉 파일 형식 오류: {path}")
    bars = [Bar(date=str(r["date"]), open=float(r["open"]), high=float(r["high"]),
                low=float(r["low"]), close=float(r["close"]), volume=float(r.get("volume", 0)))
            for r in data["bars"]]
    return str(data.get("symbol", "")), bars


class SampleFeed:
    """`sample/` JSON — 네트워크 0회. as_of 로 그 날짜까지만 쓴다(재현용)."""

    def __init__(self, prices: Sequence[str], market: str = "", *, as_of: str | None = None):
        self.prices = list(prices)
        self.market = market
        self.as_of = as_of
        self._prices: dict[str, list[Bar]] = {}
        self._market: list[Bar] = []

    def _trim(self, bars: list[Bar]) -> list[Bar]:
        return [b for b in bars if b.date <= self.as_of] if self.as_of else bars

    def bars(self, symbol: str) -> list[Bar]:
        if symbol not in self._prices:
            data = json.loads(Path(self._path_of(symbol)).read_text(encoding="utf-8"))
            code = str(data.get("symbol", ""))
            if code not in SYMBOLS:
                raise SystemExit(f"[오류] 지원하지 않는 종목입니다: {code}")
            bars = self._trim([Bar(date=str(r["date"]), open=float(r["open"]),
                                  high=float(r["high"]), low=float(r["low"]),
                                  close=float(r["close"]), volume=float(r.get("volume", 0)))
                              for r in data["bars"]])
            self._prices[code] = bars
        return self._prices[symbol]

    def _path_of(self, symbol: str) -> str:
        for path in self.prices:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            if str(data.get("symbol", "")) == symbol:
                return path
        raise SystemExit(f"[오류] {symbol} 일봉 파일이 없습니다(--prices).")

    def index_bars(self) -> list[Bar]:
        if not self._market and self.market:
            _symbol, bars = load_bars_file(self.market)
            self._market = self._trim(bars)
        return self._market

    def quote(self, symbol: str) -> Quote:
        bars = self.bars(symbol)
        if not bars:
            raise QuoteFailed(f"{symbol} 일봉이 비어 있습니다.")
        last = int(bars[-1].close)
        return Quote(symbol=symbol, last=last, ask1=last, bid1=last,
                     volume=int(bars[-1].volume))

    def load(self, cfg: Config | None = None) -> tuple[dict[str, list[Bar]], list[Bar]]:
        cfg = cfg or Config()
        prices = {code: self.bars(code) for code in cfg.symbols if self._has(code)}
        market = self.index_bars()
        if cfg.entry.require_market_filter and not market:
            raise MarketFilterBlocked("지수 일봉 파일이 없습니다 — 신규 진입 차단(종료코드 5).")
        return prices, market

    def _has(self, symbol: str) -> bool:
        try:
            self._path_of(symbol)
            return True
        except SystemExit:
            return False


# ---------------------------------------------------------------- KIS 실시간
class LiveFeed:
    """KIS OpenAPI 실시간 데이터. 봉은 **확정된 일봉만**, 시세는 현재가."""

    def __init__(self, client: KisClient, cfg: Config, *, sessions: int = 200):
        self.client = client
        self.cfg = cfg
        self.sessions = sessions
        self._prices: dict[str, list[Bar]] = {}
        self._market: list[Bar] | None = None
        self._quotes: dict[str, Quote] = {}

    def bars(self, symbol: str) -> list[Bar]:
        require_symbol(self.cfg, symbol)
        if symbol not in self._prices:
            rows = self.client.daily_bars_paged(symbol, sessions=self.sessions)
            bars = trim_unconfirmed(normalize_daily_rows(rows, symbol=symbol))
            try:
                validate_bars(bars, need=MIN_BARS)
            except ValueError as exc:
                raise QuoteFailed(
                    f"{symbol} 일봉 {len(bars)}개 — 최소 {MIN_BARS}개가 필요합니다({exc})."
                ) from exc
            ensure_fresh_bars(bars, what=f"{symbol} 일봉")
            self._prices[symbol] = bars
        return self._prices[symbol]

    def index_bars(self) -> list[Bar]:
        if self._market is None:
            entry = self.cfg.entry
            sessions = max(MIN_INDEX_BARS + 20,
                           max(MIN_INDEX_BARS, entry.market_ma) + entry.market_confirm_days)
            rows = self.client.index_bars(self.cfg.market_symbol, sessions=sessions)
            market = trim_unconfirmed(normalize_index_rows(
                rows, symbol=self.cfg.market_symbol))
            if market:
                ensure_fresh_bars(market, what="지수 일봉")
            self._market = market
        return self._market

    def quote(self, symbol: str) -> Quote:
        if symbol not in self._quotes:
            self._quotes[symbol] = self.client.quote(symbol)
        return self._quotes[symbol]

    def refresh(self) -> None:
        """한 주기 안에서 시세를 다시 읽는다(봉은 하루 1회면 충분)."""
        self._quotes.clear()

    def load(self, cfg: Config | None = None) -> tuple[dict[str, list[Bar]], list[Bar]]:
        cfg = cfg or self.cfg
        prices = {code: self.bars(code) for code in cfg.symbols}
        try:
            market = self.index_bars()
        except (QuoteFailed, KISError) as exc:
            if cfg.entry.require_market_filter:
                raise MarketFilterBlocked(
                    f"코스닥 지수 일봉을 받지 못했습니다 — 신규 진입 차단(fail-closed): {exc}"
                ) from exc
            market = []
        if cfg.entry.require_market_filter:
            try:
                validate_bars(market, need=MIN_INDEX_BARS)
            except ValueError as exc:
                raise MarketFilterBlocked(
                    f"코스닥 지수 봉이 부족합니다({len(market)}개) — 신규 진입 차단: {exc}"
                ) from exc
        return prices, market


def bars_for(rows: Sequence[Mapping[str, Any]], kind: str, *, symbol: str = "") -> list[Bar]:
    """kind='stock'|'index' 편의 함수(테스트·스크립트)."""
    if kind == "index":
        return normalize_index_rows(rows, symbol=symbol)
    return normalize_daily_rows(rows, symbol=symbol)


_ = (date, timedelta)  # 날짜 계산 참조 유지
