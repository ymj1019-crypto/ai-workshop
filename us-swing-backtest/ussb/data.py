"""Yahoo Finance 일봉(OHLCV) 로더 + 로컬 캐시.

- 네트워크가 있으면 Yahoo chart API에서 받아 `data/cache/{TICKER}.json`에 저장한다.
- `offline=True`면 캐시만 읽는다(네트워크 0회). 테스트·집 PC 오프라인 실행용.
- CSV 디렉터리(`{TICKER}.csv`, Date,Open,High,Low,Close,Adj Close,Volume)도 읽는다.

조정 가격: ``factor = adj_close / close``를 시가·고가·저가에 곱해 배당·분할을
시계열 전체에 반영한다(설계 §8.2 재현 명세).
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
USER_AGENT = "Mozilla/5.0 (compatible; ussb-research/1.0)"
CACHE_VERSION = 1


class DataError(RuntimeError):
    """데이터 조회·캐시 실패."""


@dataclass(frozen=True, slots=True)
class Bar:
    date: str          # ISO 'YYYY-MM-DD' (거래일)
    open: float        # 조정 시가
    high: float
    low: float
    close: float
    adj_close: float   # 조정 종가(배당 재투자)
    volume: float

    def as_list(self) -> list:
        return [self.date, self.open, self.high, self.low, self.close, self.adj_close, self.volume]


# ────────────────────────────────────────────────────────────────
# 파싱
# ────────────────────────────────────────────────────────────────
def parse_chart(payload: dict, ticker: str) -> list[Bar]:
    """Yahoo chart JSON → Bar 목록. 결측(OHLC None) 봉은 버린다."""
    chart = payload.get("chart") or {}
    if chart.get("error"):
        raise DataError(f"{ticker}: Yahoo 오류 {chart['error']}")
    results = chart.get("result") or []
    if not results:
        raise DataError(f"{ticker}: 결과 없음")
    res = results[0]
    stamps = res.get("timestamp") or []
    quote = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    adj_block = ((res.get("indicators") or {}).get("adjclose") or [{}])[0]
    adj = adj_block.get("adjclose") or []
    opens = quote.get("open") or []
    highs = quote.get("high") or []
    lows = quote.get("low") or []
    closes = quote.get("close") or []
    volumes = quote.get("volume") or []

    bars: list[Bar] = []
    for i, ts in enumerate(stamps):
        try:
            o, h, l, c = opens[i], highs[i], lows[i], closes[i]
        except IndexError:
            continue
        if None in (o, h, l, c) or c in (0, 0.0):
            continue
        a = adj[i] if i < len(adj) and adj[i] is not None else c
        factor = a / c
        d = dt.datetime.fromtimestamp(ts, dt.timezone.utc).date().isoformat()
        v = volumes[i] if i < len(volumes) and volumes[i] is not None else 0.0
        bars.append(
            Bar(
                date=d,
                open=o * factor,
                high=h * factor,
                low=l * factor,
                close=c * factor,
                adj_close=a,
                volume=float(v),
            )
        )
    if not bars:
        raise DataError(f"{ticker}: 유효 봉 0개")
    bars.sort(key=lambda b: b.date)
    return bars


def _cache_path(cache_dir: str, ticker: str) -> str:
    return os.path.join(cache_dir, f"{ticker.upper()}.json")


def _read_cache(cache_dir: str, ticker: str) -> dict | None:
    path = _cache_path(cache_dir, ticker)
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None
    if payload.get("version") != CACHE_VERSION:
        return None
    return payload


def _write_cache(cache_dir: str, ticker: str, start: str, end: str, bars: list[Bar]) -> None:
    os.makedirs(cache_dir, exist_ok=True)
    payload = {
        "version": CACHE_VERSION,
        "ticker": ticker.upper(),
        "requested": {"start": start, "end": end},
        "fetched_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "bars": [b.as_list() for b in bars],
    }
    path = _cache_path(cache_dir, ticker)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
    os.replace(tmp, path)


def _bars_from_payload(payload: dict) -> list[Bar]:
    out = []
    for row in payload.get("bars") or []:
        out.append(Bar(date=row[0], open=row[1], high=row[2], low=row[3],
                       close=row[4], adj_close=row[5], volume=row[6]))
    return out


def _http_get_json(url: str, timeout: int = 30, retries: int = 3) -> dict:
    last: Exception | None = None
    for attempt in range(retries):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError) as exc:
            last = exc
            if isinstance(exc, urllib.error.HTTPError) and exc.code in (400, 404):
                break  # 재시도 무의미(없는 티커)
            time.sleep(1.5 * (attempt + 1))
    raise DataError(f"Yahoo 요청 실패: {url} ({last})")


def fetch_yahoo(
    ticker: str,
    start: str,
    end: str,
    cache_dir: str | None = "data/cache",
    offline: bool = False,
    force: bool = False,
) -> list[Bar]:
    """일봉 조회. 캐시가 요청 구간을 덮으면 네트워크를 쓰지 않는다."""
    start, end = str(start), str(end)
    cached = _read_cache(cache_dir, ticker) if cache_dir else None
    if cached and not force:
        bars = _bars_from_payload(cached)
        if bars and bars[0].date <= start and bars[-1].date >= _last_known(end, bars[-1].date):
            return [b for b in bars if start <= b.date <= end]

    if offline:
        if cached:
            bars = _bars_from_payload(cached)
            return [b for b in bars if start <= b.date <= end]
        raise DataError(
            f"{ticker}: 오프라인 모드인데 캐시가 없다. 온라인에서 한 번 `python3 -m ussb fetch`를 실행하라."
        )

    p1 = _to_epoch(start)
    p2 = _to_epoch(end) + 86400
    query = urllib.parse.urlencode(
        {"period1": p1, "period2": p2, "interval": "1d", "events": "div,split", "includeAdjustedClose": "true"}
    )
    url = YAHOO_URL.format(ticker=urllib.parse.quote(ticker)) + "?" + query
    payload = _http_get_json(url)
    bars = parse_chart(payload, ticker)
    if cache_dir:
        _write_cache(cache_dir, ticker, start, end, bars)
    return [b for b in bars if start <= b.date <= end]


def _last_known(end: str, last_bar: str) -> str:
    """'오늘'까지 요청했을 때 캐시가 충분한지 판정하는 보조값(주말·휴장 감안 4일)."""
    e = dt.date.fromisoformat(end)
    return (e - dt.timedelta(days=4)).isoformat() if end >= dt.date.today().isoformat() else end


def _to_epoch(date_str: str) -> int:
    d = dt.date.fromisoformat(date_str)
    return int(dt.datetime(d.year, d.month, d.day, tzinfo=dt.timezone.utc).timestamp())


def load_csv(ticker: str, path: str) -> list[Bar]:
    """`{TICKER}.csv`(Date,Open,High,Low,Close,Adj Close,Volume) 로더."""
    bars: list[Bar] = []
    with open(path, "r", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            key = {k.strip().lower(): (v or "").strip() for k, v in row.items()}
            if not key.get("date"):
                continue
            try:
                c = float(key["close"])
            except (KeyError, ValueError):
                continue
            a = float(key.get("adj close") or key.get("adj_close") or c)
            f = a / c if c else 1.0
            bars.append(
                Bar(
                    date=key["date"][:10],
                    open=float(key.get("open") or c) * f,
                    high=float(key.get("high") or c) * f,
                    low=float(key.get("low") or c) * f,
                    close=c * f,
                    adj_close=a,
                    volume=float(key.get("volume") or 0.0),
                )
            )
    if not bars:
        raise DataError(f"{path}: 유효 행 0개")
    bars.sort(key=lambda b: b.date)
    return bars


# ────────────────────────────────────────────────────────────────
# 가격 장부
# ────────────────────────────────────────────────────────────────
class PriceBook:
    """티커별 일봉 + 공통 거래일 달력."""

    def __init__(self, series: dict[str, list[Bar]], proxies: dict[str, str] | None = None):
        self.series: dict[str, list[Bar]] = {
            tk: sorted(bars, key=lambda b: b.date) for tk, bars in series.items() if bars
        }
        self._idx: dict[str, dict[str, int]] = {
            tk: {b.date: i for i, b in enumerate(bars)} for tk, bars in self.series.items()
        }
        dates = sorted({b.date for bars in self.series.values() for b in bars})
        self.calendar: list[str] = dates
        self._cal_idx = {d: i for i, d in enumerate(dates)}
        self.proxies: dict[str, str] = dict(proxies or {})
        self.synthetic: dict[str, str] = {}  # ticker -> 대체가 끝나는 날(이 날 이전은 프록시)

    # 조회 ---------------------------------------------------------
    def tickers(self) -> list[str]:
        return sorted(self.series)

    def bars(self, ticker: str) -> list[Bar]:
        return self.series.get(ticker, [])

    def bar(self, ticker: str, date: str) -> Bar | None:
        i = self._idx.get(ticker, {}).get(date)
        return self.series[ticker][i] if i is not None else None

    def close(self, ticker: str, date: str) -> float | None:
        b = self.bar(ticker, date)
        return b.close if b else None

    def closes(self, ticker: str, date: str, n: int) -> list[float]:
        """date(포함)까지 마지막 n개 종가. 데이터가 모자라면 빈 리스트."""
        i = self._idx.get(ticker, {}).get(date)
        if i is None or i + 1 < n:
            return []
        return [b.close for b in self.series[ticker][i + 1 - n: i + 1]]

    def bars_upto(self, ticker: str, date: str, n: int) -> list[Bar]:
        i = self._idx.get(ticker, {}).get(date)
        if i is None or i + 1 < n:
            return []
        return self.series[ticker][i + 1 - n: i + 1]

    def first_date(self, ticker: str) -> str | None:
        bars = self.series.get(ticker)
        return bars[0].date if bars else None

    def month_ends(self, ref: str = "SPY") -> list[str]:
        ref_bars = self.series.get(ref) or []
        dates = [b.date for b in ref_bars] if ref_bars else self.calendar
        out: list[str] = []
        for i, d in enumerate(dates):
            if i == len(dates) - 1 or dates[i + 1][:7] != d[:7]:
                out.append(d)
        return out

    def month_end_before(self, date: str, ref: str = "SPY") -> str | None:
        prev = None
        for d in self.month_ends(ref):
            if d >= date:
                break
            prev = d
        return prev

    def trading_days(self, start: str | None = None, end: str | None = None) -> list[str]:
        return [d for d in self.calendar if (start is None or d >= start) and (end is None or d <= end)]

    def require(self, *tickers: str) -> None:
        missing = [t for t in tickers if t not in self.series]
        if missing:
            raise DataError(f"가격 데이터 없음: {', '.join(missing)}")

    # 프록시(상장 전 구간 대체) ------------------------------------
    def with_proxies(self, mapping: dict[str, str]) -> "PriceBook":
        return apply_proxies(self, mapping)


def apply_proxies(book: PriceBook, mapping: dict[str, str]) -> PriceBook:
    """상장 전 구간을 신호 티커(프록시)의 조정 주가로 잇는다.

    예: QQQM(2020-10-13 상장)은 그 이전을 QQQ로, SGOV(2020-06-01)는 BIL로 잇는다.
    이음새 비율은 QQQM 첫 거래일 종가 ÷ 같은 날 QQQ 종가로 고정해, 두 자산의
    가격 수준 차이만 흡수하고 이후 수익률은 프록시를 그대로 따른다. 이 처리는
    **상장 전 구간의 수익률을 프록시 자산 것으로 대체**하므로 리포트에 명시한다.
    """
    series = {tk: list(bars) for tk, bars in book.series.items()}
    synthetic: dict[str, str] = {}
    for ticker, proxy in mapping.items():
        own = series.get(ticker)
        src = series.get(proxy)
        if not own or not src:
            continue
        first_own = own[0].date
        ref = next((b for b in src if b.date == first_own), None)
        if ref is None or ref.close <= 0:
            continue
        ratio = own[0].close / ref.close
        pre = [
            Bar(
                date=b.date,
                open=b.open * ratio,
                high=b.high * ratio,
                low=b.low * ratio,
                close=b.close * ratio,
                adj_close=b.adj_close * ratio,
                volume=b.volume,
            )
            for b in src
            if b.date < first_own
        ]
        if pre:
            series[ticker] = pre + own
            synthetic[ticker] = first_own
    out = PriceBook(series, proxies=dict(mapping))
    out.synthetic = synthetic
    return out


def load_book(
    tickers: list[str],
    start: str,
    end: str,
    cache_dir: str | None = "data/cache",
    offline: bool = False,
    csv_dir: str | None = None,
    force: bool = False,
    log=print,
) -> PriceBook:
    series: dict[str, list[Bar]] = {}
    for tk in tickers:
        if csv_dir and os.path.exists(os.path.join(csv_dir, f"{tk}.csv")):
            bars = load_csv(tk, os.path.join(csv_dir, f"{tk}.csv"))
        else:
            try:
                bars = fetch_yahoo(tk, start, end, cache_dir=cache_dir, offline=offline, force=force)
            except DataError as exc:
                log(f"[warn] {tk}: {exc}")
                continue
        bars = [b for b in bars if start <= b.date <= end]
        if bars:
            series[tk] = bars
        else:
            log(f"[warn] {tk}: {start}~{end} 구간 봉 없음")
    if not series:
        raise DataError("로드된 가격이 없다")
    return PriceBook(series)
