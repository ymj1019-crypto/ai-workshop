"""실시간 섀도 실행 — `watch --once|--loop --source shadow|kis`.

두 소스 모두 **조회만** 한다.

* `shadow` — 네이버 공개 분봉(인증 없음). 호가가 없어 C8(스프레드)·F7(잔량)은 가정값으로
  통과시키고, RVOL·VWAP·돌파·눌림·청산은 실제 분봉으로 판정한다. 집 PC 첫 실행에서
  자격증명 없이 파이프라인을 확인할 때 쓴다.
* `kis` — KIS REST 현재가·1분봉·일봉. 스프레드·호가잔량·`vi_cls_code`·`trht_yn` 까지 실제값.

하루 안에서 다시 돌려도 같은 봉을 두 번 처리하지 않는다(`progress-{day}.json`). 공유 락이
이미 있으면 그 종목은 진입하지 않으므로(종료코드 12) 재실행이 주문을 겹쳐 만들지도 않는다.

v0 는 섀도이므로 여기서 만드는 체결은 **모의 체결**이다. 주문을 보내는 코드는 없다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from .bars1m import Bar
from .clock import fmt, now_kst, today_kst
from .config import Config, symbol_name
from .engine import DayContext, Engine
from .feed_naver import SymbolSample, daily_stats
from .feed_rest import Quote, RestFeed
from .shadow import ShadowLog
from .state import Store


class ShadowFeed(Protocol):
    name: str

    def quote(self, symbol: str) -> Quote | None: ...
    def minute_bars(self, symbol: str) -> list[Bar]: ...
    def daily_rows(self, symbol: str) -> list[dict]: ...


@dataclass
class NaverShadowFeed:
    """네이버 공개 시세 피드 — 호가가 없다(스프레드·잔량 미검증)."""

    symbols: tuple[str, ...]
    opener: object | None = None
    name: str = "shadow(naver)"
    cache_seconds: int = 20
    _samples: dict[str, SymbolSample] = field(default_factory=dict)
    _fetched_at: float = 0.0

    def refresh(self, *, force: bool = False) -> None:
        import time
        if not force and self._samples and time.time() - self._fetched_at < self.cache_seconds:
            return
        from .feed_naver import fetch_sample
        self._samples = {symbol: fetch_sample(symbol, opener=self.opener)
                         for symbol in self.symbols}
        self._fetched_at = time.time()

    def _sample(self, symbol: str) -> SymbolSample:
        if symbol not in self._samples:
            # refresh() 가 받지 않은 종목이라도 창구가 부르면 그 자리에서 받는다.
            from .feed_naver import fetch_sample
            self._samples[symbol] = fetch_sample(symbol, opener=self.opener)
        return self._samples[symbol]

    def quote(self, symbol: str) -> Quote | None:
        return None  # 호가 없음

    def minute_bars(self, symbol: str) -> list[Bar]:
        sample = self._sample(symbol)
        dates = sample.dates()
        return sample.bars(dates[-1]) if dates else []

    def daily_rows(self, symbol: str) -> list[dict]:
        return list(self._sample(symbol).daily)


@dataclass
class KisShadowFeed:
    """KIS REST 피드 — 현재가·1분봉·일봉을 조회만 한다(주문 메서드 없음)."""

    cfg: Config
    feed: RestFeed
    name: str = "kis(rest)"

    def quote(self, symbol: str) -> Quote | None:
        return self.feed.quote(symbol)

    def minute_bars(self, symbol: str) -> list[Bar]:
        return self.feed.minute_bars_paged(symbol)

    def daily_rows(self, symbol: str) -> list[dict]:
        today = now_kst().date()
        start = today.replace(year=today.year - 1).strftime("%Y%m%d")
        return self.feed.daily_bars(symbol, start, today.strftime("%Y%m%d"))


@dataclass
class ShadowRun:
    day: str
    events: list[dict] = field(default_factory=list)
    summary: dict = field(default_factory=dict)
    processed: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"day": self.day, "summary": self.summary, "processed": self.processed,
                "events": len(self.events)}


def _contexts(cfg: Config, feed: ShadowFeed, day: str) -> dict[str, DayContext]:
    contexts: dict[str, DayContext] = {}
    for symbol in cfg.symbols:
        rows = feed.daily_rows(symbol)
        stats = daily_stats(rows, day)
        bars = feed.minute_bars(symbol)
        quote = feed.quote(symbol)
        day_open = 0.0
        for row in rows:
            if str(row.get("date")) == str(day):
                day_open = float(row.get("open") or 0.0)
                break
        if day_open <= 0 and quote is not None:
            day_open = float(quote.open)
        if day_open <= 0 and bars:
            day_open = float(bars[0].open)
        vi_triggers = 1 if (quote is not None and quote.vi_code not in ("", "0")) else 0
        contexts[symbol] = DayContext(
            symbol=symbol, date=day, prev_close=stats.prev_close, prev_high=stats.prev_high,
            avg_volume_20=stats.avg_volume_20, avg_turnover_20=stats.avg_turnover_20,
            ma5=stats.ma5, day_open=day_open, vi_triggers=vi_triggers,
            halted=bool(quote.halted) if quote is not None else False)
    return contexts


def run_once(cfg: Config, feed: ShadowFeed, store: Store, log: ShadowLog, *,
             day: str | None = None, drop_forming: bool = True,
             spread_ticks: int = 1) -> ShadowRun:
    """지금까지의 봉을 한 번 훑는다. 이미 처리한 봉은 건너뛴다."""
    day = str(day or today_kst())
    store.ensure()
    contexts = _contexts(cfg, feed, day)
    progress = store.load_progress(day)
    circuit = store.load_circuit(day)
    engine = Engine(cfg, store, circuit=circuit, day=day)
    engine.start_day(day, contexts)

    run = ShadowRun(day=day)
    streams: list[tuple[int, str, Bar]] = []
    for symbol in cfg.symbols:
        bars = feed.minute_bars(symbol)
        if drop_forming:
            current = now_kst()
            now_hhmm = current.hour * 100 + current.minute
            bars = [bar for bar in bars if int(bar.hhmm) < now_hhmm]
        last = int(progress.get(symbol, 0))
        streams.extend((bar.hhmm, symbol, bar) for bar in bars if int(bar.hhmm) > last)
    streams.sort(key=lambda item: (item[0], item[1]))

    for hhmm, symbol, bar in streams:
        quote = feed.quote(symbol)
        events = engine.on_bar(
            symbol, bar, spread_ticks=spread_ticks,
            ask1_qty=(quote.ask1_qty if quote is not None else 0),
            quote_price=(float(quote.last) if quote is not None else None),
            ask1=(float(quote.ask1) if quote is not None else 0.0))
        for event in events:
            log.write(event)
            run.events.append(event)
        progress[symbol] = max(int(progress.get(symbol, 0)), int(hhmm))
        run.processed[symbol] = progress[symbol]

    for event in engine.finish_day():
        log.write(event)
        run.events.append(event)
    store.save_progress(day, progress)
    store.save_circuit(engine.circuit)
    run.summary = engine.summary()
    run.summary["feed"] = feed.name
    run.summary["notice"] = "v0 REST 섀도 — 모의 체결(실주문 0건)"
    store.write_summary(day, run.summary)
    return run


def describe(run: ShadowRun) -> str:
    circuit = run.summary.get("circuit") or {}
    trades = run.summary.get("trades") or []
    lines = [f"[섀도 {run.day}] 봉 {sum(1 for _ in run.processed)}종목 · "
             f"이벤트 {len(run.events)}건 · 피드 {run.summary.get('feed', '?')}"]
    if circuit:
        lines.append(f"  진입 {circuit.get('entries', 0)}회 · 손절 {circuit.get('stops', 0)} · "
                     f"실현 {circuit.get('realized_krw', 0):+,}원 · "
                     f"중단 {circuit.get('halt_reason') or '없음'}")
    for trade in trades:
        lines.append(f"  거래 {symbol_name(trade['symbol'])} "
                     f"{fmt(trade['entry_hhmm'])}→{fmt(trade['exit_hhmm'])} "
                     f"{trade['net_pct']:+.2f}% ({trade['kind']})")
    open_positions = run.summary.get("open") or {}
    for symbol, position in open_positions.items():
        lines.append(f"  보유 {symbol_name(symbol)} {position.get('remaining_qty')}주 @"
                     f"{position.get('entry_price'):,.0f}")
    if not trades and not open_positions:
        lines.append("  거래 0건 — 이 시간대에는 C1~C9 를 모두 만족한 1분이 없었습니다.")
    return "\n".join(lines)
