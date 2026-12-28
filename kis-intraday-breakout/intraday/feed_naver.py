"""네이버 분봉 리허설 피드 — 공개 시세로 8거래일 1분봉을 받아 `sample/` 에 저장하고 재생한다.

쓰는 곳: G0 규칙 리허설(설계 §4.6). **성과 평가용이 아니다** — 네이버가 주는 분봉은 8거래일치
(약 3,100봉)뿐이고, OHLC 도 없다(종가·누적거래량만). 그래서

* 봉의 시가는 직전 봉 종가, 고가·저가는 종가로 둔다 → 장중 터치 판정이 **늦어지는 쪽**으로 기운다.
* VWAP 은 `종가 × 분당 거래량` 으로 근사한다(실제 체결단가 분포와 차이).
* 시간외(15:30 이후) 봉은 버리고 09:00~15:30 만 쓴다.

파일 형식(`sample/{symbol}.json`)

```json
{"symbol": "468530", "name": "프로티나", "source": "...", "fetched_at": "...",
 "days": {"2026-12-04": [[900, 64600, 3733], ...]},          // [HHMM, 종가, 누적거래량]
 "daily": [{"date": "2026-11-14", "open": .., "high": .., "low": .., "close": .., "volume": ..}]}
```
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from .bars1m import Bar
from .clock import SESSION_CLOSE, SESSION_OPEN, now_kst
from .config import symbol_name
from .errors import QuoteFailed

MINUTE_URL = "https://fchart.stock.naver.com/sise.nhn?symbol={symbol}&timeframe=minute&count=2000&requestType=0"
DAILY_URL = ("https://api.finance.naver.com/siseJson.naver?symbol={symbol}"
             "&requestType=1&startTime={start}&endTime={end}&timeframe=day")
USER_AGENT = "Mozilla/5.0 (kis-intraday-breakout rehearsal)"
INDEX_MARKET = "KOSDAQ"          # 네이버 지수 일봉의 symbol 파라미터(코스닥)

_ITEM_RE = re.compile(r'data="([^"]+)"')
_DAILY_ROW_RE = re.compile(
    r'\["(\d{8})",\s*([\d.]+),\s*([\d.]+),\s*([\d.]+),\s*([\d.]+),\s*(\d+)')


def _bars_from_rows(rows: list[list[int]]) -> list[Bar]:
    """[[HHMM, 종가, 누적거래량], ...] → 봉 목록. 분당 거래량은 누적의 차분이다."""
    bars: list[Bar] = []
    prev_cum = 0
    prev_close: float | None = None
    for row in rows:
        hhmm, close, cum = int(row[0]), float(row[1]), int(row[2])
        volume = max(0, cum - prev_cum) if prev_cum else cum
        prev_cum = cum
        open_price = prev_close if prev_close is not None else close
        bars.append(Bar(hhmm=hhmm, open=open_price, high=close, low=close, close=close,
                        volume=volume, cum_volume=cum))
        prev_close = close
    return bars


@dataclass
class SymbolSample:
    symbol: str
    name: str = ""
    source: str = ""
    fetched_at: str = ""
    days: dict[str, list[Bar]] = field(default_factory=dict)
    daily: list[dict] = field(default_factory=list)

    def dates(self) -> list[str]:
        return sorted(self.days)

    def bars(self, date: str) -> list[Bar]:
        return list(self.days.get(str(date), []))

    def to_dict(self) -> dict:
        return {"symbol": self.symbol, "name": self.name, "source": self.source,
                "fetched_at": self.fetched_at,
                "days": {date: [[b.hhmm, b.close, b.cum_volume] for b in bars]
                         for date, bars in self.days.items()},
                "daily": self.daily}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SymbolSample":
        days = {str(date): _bars_from_rows(list(rows))
                for date, rows in (data.get("days") or {}).items()}
        return cls(symbol=str(data.get("symbol", "")), name=str(data.get("name", "")),
                   source=str(data.get("source", "")), fetched_at=str(data.get("fetched_at", "")),
                   days=days, daily=list(data.get("daily") or []))


def parse_minute_payload(text: str, symbol: str) -> dict[str, list[list[int]]]:
    """네이버 분봉 XML → {'YYYY-MM-DD': [[HHMM, close, cum_volume], ...]} (세션 안만)."""
    days: dict[str, dict[int, list[int]]] = {}
    for raw in _ITEM_RE.findall(text):
        fields = raw.split("|")
        if len(fields) < 6:
            continue
        stamp = fields[0]
        if len(stamp) < 12 or not stamp.isdigit():
            continue
        date = f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}"
        hhmm = int(stamp[8:12])
        if not (SESSION_OPEN <= hhmm <= SESSION_CLOSE):
            continue
        try:
            close = int(float(fields[4]))
            cum = int(float(fields[5]))
        except (TypeError, ValueError, OverflowError):
            continue
        if close <= 0:
            continue
        days.setdefault(date, {})[hhmm] = [hhmm, close, cum]
    return {date: [rows[key] for key in sorted(rows)] for date, rows in days.items()}


def regular_close_rows(days: Mapping[str, list[list[int]]]) -> list[dict]:
    """날짜별 분봉에서 15:30 봉의 종가만 뽑아 날짜 오름차순으로 돌려준다."""
    return [{"date": date, "close": close}
            for date in sorted(days) for hhmm, close, _ in days[date]
            if hhmm == SESSION_CLOSE]


def parse_daily_payload(text: str) -> list[dict]:
    """네이버 일봉 JSONP 비슷한 텍스트 → 오름차순 일봉 목록."""
    rows: list[dict] = []
    for match in _DAILY_ROW_RE.finditer(text):
        date, open_, high, low, close, volume = match.groups()
        rows.append({"date": f"{date[:4]}-{date[4:6]}-{date[6:8]}",
                     "open": float(open_), "high": float(high), "low": float(low),
                     "close": float(close), "volume": int(volume)})
    return sorted(rows, key=lambda r: r["date"])


def _http_get(url: str, *, opener: Callable[..., Any] | None = None, timeout: float = 10.0) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(request, timeout=timeout) as response:
            payload = response.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise QuoteFailed(f"네이버 시세를 받지 못했습니다: {url} ({exc})") from exc
    for encoding in ("utf-8", "euc-kr", "cp949"):
        try:
            return payload.decode(encoding)
        except UnicodeDecodeError:
            continue
    return payload.decode("utf-8", errors="replace")


def build_sample(symbol: str, minute_text: str, daily_text: str, *,
                 fetched_at: str | None = None, source: str = "naver") -> SymbolSample:
    days = parse_minute_payload(minute_text, symbol)
    if not days:
        raise QuoteFailed(f"분봉을 해석하지 못했습니다({symbol})")
    daily = parse_daily_payload(daily_text)
    closes = {row["date"]: row["close"] for row in regular_close_rows(days)}
    for row in daily:
        if row["date"] in closes:
            row["close"] = float(closes[row["date"]])
    return SymbolSample(symbol=str(symbol), name=symbol_name(symbol),
                        source=f"{source} · fchart minute + siseJson daily",
                        fetched_at=fetched_at or now_kst().strftime("%Y-%m-%d %H:%M KST"),
                        days={date: _bars_from_rows(rows) for date, rows in days.items()},
                        daily=daily)


def fetch_sample(symbol: str, *, start: str = "20260901", end: str | None = None,
                 opener: Callable[..., Any] | None = None) -> SymbolSample:
    """네이버에서 분봉·일봉을 받아 `SymbolSample` 로 만든다(공개 시세, 인증 불필요)."""
    end = end or now_kst().strftime("%Y%m%d")
    minute_text = _http_get(MINUTE_URL.format(symbol=symbol), opener=opener)
    daily_text = _http_get(DAILY_URL.format(symbol=symbol, start=start, end=end), opener=opener)
    return build_sample(symbol, minute_text, daily_text)


def fetch_regular_closes(symbol: str, *, opener: Callable[..., Any] | None = None) -> list[dict]:
    """네이버 분봉을 받아 15:30 정규장 종가를 돌려준다."""
    text = _http_get(MINUTE_URL.format(symbol=symbol), opener=opener)
    days = parse_minute_payload(text, symbol)
    if not days:
        raise QuoteFailed(f"분봉을 해석하지 못했습니다({symbol})")
    return regular_close_rows(days)


def fetch_daily(symbol: str, *, start: str = "20260901", end: str | None = None,
                opener: Callable[..., Any] | None = None) -> list[dict]:
    """네이버 siseJson 일봉만 받는다(종가에 넥스트레이드 시간외 거래가 반영될 수 있다)."""
    end = end or now_kst().strftime("%Y%m%d")
    text = _http_get(DAILY_URL.format(symbol=symbol, start=start, end=end), opener=opener)
    return parse_daily_payload(text)


def fetch_index_daily(*, start: str = "20260101", end: str | None = None,
                      market: str = INDEX_MARKET,
                      opener: Callable[..., Any] | None = None) -> list[dict]:
    """코스닥 지수 일봉 — 시장 필터(60일선)의 입력(레드팀 지적 4번).

    네이버 `siseJson` 은 지수도 같은 형식으로 준다(`symbol=KOSDAQ`).
    """
    end = end or now_kst().strftime("%Y%m%d")
    text = _http_get(DAILY_URL.format(symbol=market, start=start, end=end), opener=opener)
    return parse_daily_payload(text)


def save_index_rows(rows: list[dict], path: str | Path, *,
                    market: str = INDEX_MARKET, fetched_at: str | None = None) -> Path:
    """지수 일봉을 `sample/{지수}.json` 으로 저장한다(리허설 재현용)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {"market": market, "source": "naver · siseJson daily(지수)",
               "fetched_at": fetched_at or now_kst().strftime("%Y-%m-%d %H:%M KST"),
               "rows": list(rows)}
    target.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                      encoding="utf-8")
    return target


def load_index_rows(path: str | Path) -> list[dict]:
    """저장한 지수 일봉을 읽는다. 파일이 없거나 깨졌으면 빈 목록(필터 `UNKNOWN`)."""
    source = Path(path)
    if not source.exists():
        return []
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    rows = data.get("rows") if isinstance(data, dict) else data
    return [row for row in (rows or []) if isinstance(row, dict)]


def save_sample(sample: SymbolSample, path: str | Path) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(sample.to_dict(), ensure_ascii=False, separators=(",", ":")),
                      encoding="utf-8")
    return target


def load_sample(path: str | Path) -> SymbolSample:
    return SymbolSample.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


@dataclass(frozen=True)
class DailyStats:
    """전일 확정 일봉까지로 계산한 값(L5 — 오늘 봉은 쓰지 않는다)."""

    date: str
    prev_close: float = 0.0
    prev_high: float = 0.0
    prev_low: float = 0.0
    avg_volume_20: float = 0.0
    avg_turnover_20: float = 0.0
    ma5: float = 0.0
    sessions: int = 0

    def to_dict(self) -> dict:
        return {"date": self.date, "prev_close": self.prev_close, "prev_high": self.prev_high,
                "prev_low": self.prev_low, "avg_volume_20": round(self.avg_volume_20),
                "avg_turnover_20": round(self.avg_turnover_20), "ma5": round(self.ma5, 2),
                "sessions": self.sessions}


def daily_stats(daily: list[dict], date: str) -> DailyStats:
    """`date` 이전(확정) 일봉만으로 전일 종가·전일 고가·20일 평균·5일선을 계산한다."""
    prior = [row for row in daily if str(row.get("date")) < str(date)]
    if not prior:
        return DailyStats(date=str(date))
    last = prior[-1]
    window20 = prior[-20:]
    window5 = prior[-5:]
    avg_volume = sum(float(r.get("volume") or 0) for r in window20) / len(window20)
    avg_turnover = sum(float(r.get("close") or 0) * float(r.get("volume") or 0)
                       for r in window20) / len(window20)
    ma5 = sum(float(r.get("close") or 0) for r in window5) / len(window5)
    return DailyStats(date=str(date), prev_close=float(last.get("close") or 0),
                      prev_high=float(last.get("high") or 0), prev_low=float(last.get("low") or 0),
                      avg_volume_20=avg_volume, avg_turnover_20=avg_turnover, ma5=ma5,
                      sessions=len(prior))
