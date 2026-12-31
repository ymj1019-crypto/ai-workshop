"""실시간 섀도 실행 — `watch --once|--loop --source shadow|kis`.

두 소스 모두 **조회만** 한다.

* `shadow` — 네이버 공개 분봉(인증 없음). 호가가 없어 C8(스프레드)·F7(잔량)은 가정값으로
  통과시키고, RVOL·VWAP·돌파·눌림·청산은 실제 분봉으로 판정한다. 집 PC 첫 실행에서
  자격증명 없이 파이프라인을 확인할 때 쓴다.
* `kis` — KIS REST 현재가·호가·1분봉·일봉. 현재가 응답으로 VI와 거래정지를 판정한다.

하루 안에서 다시 돌려도 같은 봉을 두 번 처리하지 않는다(`progress-{day}.json`). 공유 락이
이미 있으면 그 종목은 진입하지 않으므로(종료코드 12) 재실행이 주문을 겹쳐 만들지도 않는다.

게이트·전일 종가(레드팀 지적 3·4번)
  * 시장 필터는 코스닥 지수 일봉(`sample/KQ11.json` 또는 KIS 지수 TR)으로 계산해 사건에 태그만 남긴다.
  * 전일 종가는 `daily_source`(kis/naver)를 주 소스로 쓰고 `cross_daily` 와 대조한다. 불일치는 `D1`.
  * F1(+10% 초과) 영구 금지는 `Engine` 이 `state/bans-{day}.json` 으로 이어받는다.

v0 는 섀도이므로 여기서 만드는 체결은 **모의 체결**이다. 주문을 보내는 코드는 없다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from .bars1m import Bar
from .clock import SESSION_CLOSE, fmt, now_kst
from .config import Config, symbol_market, symbol_name
from .engine import DayContext, Engine, PendingEntry
from .feed_naver import SymbolSample, daily_stats, load_index_rows
from .feed_rest import (INDEX_DAILY_MAX_PAGES, INDEX_DAILY_PAGE_ROWS, INDEX_DAILY_TARGET_SESSIONS,
                        Quote, RestFeed)
from .gates import build_day_gates, gates_for_market, resolve_prev_close
from .shadow import ShadowLog
from .state import Store


class ShadowFeed(Protocol):
    name: str

    def quote(self, symbol: str) -> Quote | None: ...
    def minute_bars(self, symbol: str) -> list[Bar]: ...
    def daily_rows(self, symbol: str) -> list[dict]: ...
    def cross_daily(self, symbol: str) -> list[dict]: ...
    def market_rows(self) -> list[dict]: ...


@dataclass
class NaverShadowFeed:
    """네이버 공개 시세 피드 — 호가가 없다(스프레드·잔량 미검증).

    일봉이 곧 네이버 소스이므로 대조할 부 소스가 없다(`cross_daily` 는 빈 목록 →
    `prev_close_agreement="single_source"`). 지수 일봉은 `fetch` 가 저장한
    `sample/{index}.json` 을 읽는다(없으면 시장 필터 `UNKNOWN`).
    """

    symbols: tuple[str, ...]
    opener: object | None = None
    name: str = "shadow(naver)"
    daily_source: str = "naver"
    index_path: object | None = None          # sample/KQ11.json (없으면 필터 UNKNOWN)
    cache_seconds: int = 20
    _samples: dict[str, SymbolSample] = field(default_factory=dict)
    _fetched_at: float = 0.0
    _index_rows: list[dict] = field(default_factory=list)
    _index_loaded: bool = False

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

    def cross_daily(self, symbol: str) -> list[dict]:
        return []      # 같은 소스라 대조하지 않는다

    def market_rows(self) -> list[dict]:
        if not self._index_loaded:
            self._index_rows = load_index_rows(self.index_path) if self.index_path else []
            self._index_loaded = True
        return list(self._index_rows)


@dataclass
class KisShadowFeed:
    """KIS REST 피드 — 현재가·1분봉·일봉을 조회만 한다(주문 메서드 없음).

    전일 종가는 **KIS 실값**을 쓰고(레드팀 지적 3번), 네이버 15:30 정규장 종가를 부 소스로 대조한다.
    지수 일봉은 시장 필터(코스닥 60일선) 계산에 쓴다.
    """

    cfg: Config
    feed: RestFeed
    name: str = "kis(rest)"
    daily_source: str = "kis"
    cross_source: str = "naver_regular_close"
    cross_enabled: bool = True
    _index_rows: list[dict] = field(default_factory=list)
    _index_loaded: bool = False
    _minute_cache: dict[str, tuple[float, list[Bar]]] = field(default_factory=dict)
    _minute_last: dict[str, int] = field(default_factory=dict)
    minute_cache_seconds: float = 20.0

    def begin_cycle(self) -> None:
        """한 감시 주기 시작 — 다음 봉 조회는 증분으로 새로 받게 캐시 시각만 무효화한다."""
        self._minute_cache = {key: (-1e18, value[1])
                              for key, value in self._minute_cache.items()}

    def quote(self, symbol: str) -> Quote | None:
        return self.feed.quote(symbol)

    def minute_bars(self, symbol: str) -> list[Bar]:
        current = now_kst()
        hhmm = current.hour * 100 + current.minute
        if hhmm < 900:
            return []
        hour = min(current.strftime("%H%M%S"), "153000")
        if self.cfg is None or not getattr(self.cfg, "is_scanner", False):
            return [bar for bar in self.feed.minute_bars_paged(symbol, hour=hour) if bar.hhmm <= hhmm]
        # 스캐너 감시 모드(뮤즈·무극이 지적: 하루 치 재페이지 금지):
        # 주기 첫 조회는 마지막 봉 이후만 증분 1콜, 같은 주기 두 번째 호출은 메모 캐시(0콜).
        import time
        now = time.monotonic()
        hit = self._minute_cache.get(symbol)
        if hit is not None and now - hit[0] < float(self.minute_cache_seconds):
            return [bar for bar in hit[1] if bar.hhmm <= hhmm]
        last = int(self._minute_last.get(symbol, 0))
        if last <= 0:
            fresh = self.feed.minute_bars_paged(symbol, hour=hour, max_calls=14)
        else:
            fresh = self.feed.minute_bars_since(symbol, after_hhmm=last, hour=hour,
                                                max_calls=4)
        merged = {int(bar.hhmm): bar for bar in (hit[1] if hit else ())}
        for bar in fresh:
            merged[int(bar.hhmm)] = bar
        bars = [merged[key] for key in sorted(merged) if key <= hhmm]
        self._minute_cache[symbol] = (now, bars)
        self._minute_last[symbol] = max((bar.hhmm for bar in bars if bar.hhmm < hhmm), default=last)
        return list(bars)

    def daily_rows(self, symbol: str) -> list[dict]:
        today = now_kst().date()
        start = today.replace(year=today.year - 1).strftime("%Y%m%d")
        end = today.strftime("%Y%m%d")
        if self.cfg is not None and getattr(self.cfg, "is_scanner", False):
            # 스캐너 감시 모드: 일봉 1일 1캐시 — 분마다 같은 일봉을 다시 받지 않는다
            from .scanner import cached_daily_rows
            rows, _fetched = cached_daily_rows(
                self.cfg.scanner_cache_path, today.isoformat(), symbol,
                lambda: self.feed.daily_bars(symbol, start, end))
            return rows
        return self.feed.daily_bars(symbol, start, end)

    def cross_daily(self, symbol: str) -> list[dict]:
        """대조용 네이버 15:30 정규장 종가. 조회 실패 시 빈 목록."""
        if not self.cross_enabled:
            return []
        from .feed_naver import fetch_regular_closes
        from .errors import QuoteFailed
        try:
            return fetch_regular_closes(symbol)
        except QuoteFailed:
            return []

    def market_rows(self) -> list[dict]:
        if not self._index_loaded:
            today = now_kst().date()
            start = today.replace(year=today.year - 1).strftime("%Y%m%d")
            # 지수 일봉 1회 최대 50건 → 60일선 창 + 여유분을 채우도록 과거로 밀며 반복 조회한다.
            window = int(getattr(getattr(self.cfg, "gates", None), "market_filter_window", 60) or 60)
            target = max(INDEX_DAILY_TARGET_SESSIONS, window + 20)
            pages = max(INDEX_DAILY_MAX_PAGES, (target + INDEX_DAILY_PAGE_ROWS - 1) // INDEX_DAILY_PAGE_ROWS + 1)
            try:
                self._index_rows = self.feed.index_daily(
                    start, today.strftime("%Y%m%d"), index_code=self.cfg.gates.index_code,
                    target_sessions=target, max_pages=pages)
            except Exception:      # 지수 조회 실패는 필터 UNKNOWN 으로 남긴다(진입을 막지 않음)
                self._index_rows = []
            self._index_loaded = True
        return list(self._index_rows)


@dataclass
class ShadowRun:
    day: str
    events: list[dict] = field(default_factory=list)
    summary: dict = field(default_factory=dict)
    processed: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"day": self.day, "summary": self.summary, "processed": self.processed,
                "events": len(self.events)}


def _contexts(cfg: Config, feed: ShadowFeed, day: str, *,
              bars_by_symbol: dict[str, list[Bar]] | None = None,
              quote_symbols: set[str] | None = None) -> dict[str, DayContext]:
    contexts: dict[str, DayContext] = {}
    gates = build_day_gates(
        day, getattr(feed, "market_rows", lambda: [])(),
        windows=cfg.blackouts, window=cfg.gates.market_filter_window,
        index_source=str(getattr(feed, "name", "")))
    primary_source = str(getattr(feed, "daily_source", ""))
    for symbol in cfg.symbols:
        rows = feed.daily_rows(symbol)
        stats = daily_stats(rows, day)
        bars = feed.minute_bars(symbol) if bars_by_symbol is None else bars_by_symbol[symbol]
        quote = feed.quote(symbol) if quote_symbols is None or symbol in quote_symbols else None
        cross = (
            None if primary_source == "naver"
            else getattr(feed, "cross_daily", lambda _symbol: None)(symbol)
        )
        check = resolve_prev_close(rows, cross, day,
                                   tolerance_pct=cfg.gates.prev_close_tolerance_pct,
                                   primary_source=primary_source or "kis",
                                   secondary_source=str(getattr(feed, "cross_source", "naver")))
        day_open = 0.0
        for row in rows:
            if str(row.get("date")) == str(day):
                day_open = float(row.get("open") or 0.0)
                break
        if day_open <= 0 and quote is not None:
            day_open = float(quote.open)
        if day_open <= 0 and bars:
            day_open = float(bars[0].open)
        vi_active = quote is not None and quote.vi_active
        vi_last_hhmm = int(now_kst().strftime("%H%M")) if vi_active else None
        # 종목 시장별 게이트 태그 — 코스피(034020)에는 코스닥 60일선 필터를 오적용하지 않는다.
        symbol_gates = gates_for_market(gates, symbol_market(symbol))
        contexts[symbol] = DayContext(
            symbol=symbol, date=day,
            prev_close=check.prev_close if check.prev_close > 0 else stats.prev_close,
            prev_high=stats.prev_high,
            avg_volume_20=stats.avg_volume_20, avg_turnover_20=stats.avg_turnover_20,
            ma5=stats.ma5, day_open=day_open, vi_triggers=int(vi_active),
            vi_last_hhmm=vi_last_hhmm,
            halted=bool(quote.halted) if quote is not None else False,
            gates=symbol_gates, prev_close_source=check.source or primary_source,
            prev_close_alt=check.secondary_close,
            prev_close_agreement=check.agreement,
            prev_close_conflict=check.conflict, cross_check=check.cross_check,
            prev_close_alt_date=check.secondary_date)
    return contexts


def run_once(cfg: Config, feed: ShadowFeed, store: Store, log: ShadowLog, *,
             day: str | None = None, drop_forming: bool = True,
             spread_ticks: int = 1) -> ShadowRun:
    """처리한 봉으로 누적값을 복원하고 새 봉만 판정한다."""
    started = now_kst()
    today = started.date().isoformat()
    day = str(day or today)
    session_closed = day == today and started.hour * 100 + started.minute > SESSION_CLOSE
    store.ensure()
    progress = store.load_progress(day)
    circuit = store.load_circuit(day)
    pending, trades = store.load_loop(day)

    bars_by_symbol = {symbol: feed.minute_bars(symbol) for symbol in cfg.symbols}
    streams: list[tuple[int, str, Bar]] = []
    for symbol, bars in bars_by_symbol.items():
        if drop_forming:
            current = now_kst()
            now_hhmm = current.hour * 100 + current.minute
            bars = [bar for bar in bars if int(bar.hhmm) < now_hhmm]
        streams.extend((bar.hhmm, symbol, bar) for bar in bars)
    streams.sort(key=lambda item: (item[0], item[1]))
    quote_symbols = {symbol for hhmm, symbol, _ in streams if hhmm > progress.get(symbol, 0)}
    contexts = _contexts(cfg, feed, day, bars_by_symbol=bars_by_symbol, quote_symbols=quote_symbols)
    engine = Engine(cfg, store, circuit=circuit, day=day)
    engine.start_day(day, contexts)
    engine.trades.extend(trades)
    run = ShadowRun(day=day)
    for symbol, data in pending.items():
        entry = PendingEntry.from_loop_dict(data)
        if symbol not in contexts:
            reason = "NO_CONTEXT"
        elif symbol in engine.positions:
            reason = "ALREADY_HELD"
        elif entry is None:
            reason = "INVALID_PENDING"
        elif entry.decision.symbol != symbol:
            reason = "SYMBOL_MISMATCH"
        elif entry.decision.hhmm != progress.get(symbol):
            reason = "PROGRESS_MISMATCH"
        elif store.load_position(symbol) is not None:
            reason = "ALREADY_HELD"
        else:
            engine.pending[symbol] = entry
            continue

        decision = data.get("decision") if isinstance(data, dict) else None
        hhmm = decision.get("hhmm") if isinstance(decision, dict) else None
        if type(hhmm) is not int or not 0 <= hhmm <= 2359 or hhmm % 100 >= 60:
            hhmm = None
        event = engine.pending_drop_event(symbol, hhmm, reason)
        log.write(event)
        run.events.append(event)

    try:
        for hhmm, symbol, bar in streams:
            if hhmm <= progress.get(symbol, 0):
                engine.warm(symbol, bar)
                continue
            quote = feed.quote(symbol)
            events = engine.on_bar(
                symbol, bar, spread_ticks=spread_ticks,
                ask1_qty=(quote.ask1_qty if quote is not None else 0),
                quote_price=(float(quote.last) if quote is not None else None),
                ask1=(float(quote.ask1) if quote is not None else 0.0))
            progress[symbol] = int(hhmm)
            run.processed[symbol] = progress[symbol]
            for event in events:
                log.write(event)
                run.events.append(event)

        completed = [progress[symbol] for symbol in contexts if symbol in progress]
        if session_closed or (completed and min(completed) >= SESSION_CLOSE):
            for event in engine.finish_day():
                log.write(event)
                run.events.append(event)
    finally:
        store.save_progress(day, progress)
        store.save_circuit(engine.circuit)
        store.save_loop(day, {symbol: entry.to_loop_dict() for symbol, entry in engine.pending.items()},
                        engine.trades)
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
