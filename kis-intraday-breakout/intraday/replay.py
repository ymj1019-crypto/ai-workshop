"""1분봉 재생 리허설(G0) — 룩어헤드 없이 하루를 분 단위로 다시 돌린다.

게이트 G0(설계 §4.4)의 질문은 **"규칙이 의도대로 도는가"** 하나다: 신호가 서면 진입하고,
F1 이 서면 그날 끝까지 막히고, 15:15 에 잔량이 0이 되는가. 성과 평가가 아니다 — 네이버
분봉은 8거래일치뿐이고 OHLC 도 없다(§4.1).

재생 규칙
  * 봉 순서는 `(시각, 종목)` 오름차순. 같은 분의 두 종목은 서로의 봉을 보지 못한다.
  * 신호는 t분 봉 마감 후, 체결은 t+1분 시가(없으면 종가)에서만 시도한다(`engine`).
  * 전일 종가·전일 고가·20일 평균·5일선은 **전일까지 확정 일봉**으로만 계산한다(L5).
  * 당일 시가는 그날 일봉의 `open` 만 쓴다(09:00 에 고정된 값). 당일 고가·저가·종가는 쓰지 않는다.
  * 호가가 없는 소스라 C8(스프레드)·F7(잔량)은 `spread_ticks` 가정값으로 통과시킨다 — 미검증 항목.

집계 분리(레드팀 지적 4번)
  * 각 날짜에 그날의 게이트 태그(`market_filter`·`blackout`·`sample_bucket`)를 붙이고,
    `totals()["buckets"]` 에서 **정상 통과 / 필터·블랙아웃 / 미검증** 표본을 갈라 센다.
  * 무효 표본(전일 종가 소스 불일치로 판정이 뒤집힌 날)은 `invalid_reason` 을 달고
    `totals()["valid"]`·`"normal_only"` 에서 빠진다. 원본 집계는 그대로 남긴다.
"""
from __future__ import annotations

import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .bars1m import Bar
from .clock import fmt
from .config import Config, symbol_market, symbol_name
from .engine import DayContext, Engine
from .feed_naver import DailyStats, SymbolSample, daily_stats
from .gates import BUCKET_NORMAL, SAMPLE_BUCKETS, build_day_gates, gates_for_market, \
    invalid_sample_reason, resolve_prev_close
from .limits import STOP_KINDS, CircuitBreaker
from .shadow import ShadowLog
from .state import Store


def _source_tag(sample: SymbolSample) -> str:
    """샘플 일봉의 출처 태그 — 전일 종가가 어느 소스에서 왔는지 사건에 남긴다."""
    text = str(sample.source or "").lower()
    if "naver" in text or "네이버" in text:
        return "naver"
    if "simulator" in text or "시뮬" in text or "인조" in text:
        return "simulated"
    return "sample"


@dataclass
class DayResult:
    date: str
    bars: int = 0
    signals: int = 0
    entries: list[dict] = field(default_factory=list)
    exits: list[dict] = field(default_factory=list)
    trades: list[dict] = field(default_factory=list)
    reasons: dict[str, int] = field(default_factory=dict)
    codes: dict[str, int] = field(default_factory=dict)
    net_krw: float = 0.0
    halt_reason: str | None = None
    open_left: int = 0
    context: dict = field(default_factory=dict)
    gates: dict = field(default_factory=dict)          # 그날의 시장 필터·블랙아웃 상태
    bucket: str = ""                                    # normal | restricted | unverified
    invalid_reason: str = ""                            # 무효 표본 사유(있으면 집계 제외)

    def to_dict(self) -> dict:
        return {"date": self.date, "bars": self.bars, "signals": self.signals,
                "entries": len(self.entries), "exits": len(self.exits),
                "trades": self.trades, "reasons": self.reasons, "codes": self.codes,
                "net_krw": round(self.net_krw), "halt_reason": self.halt_reason,
                "open_left": self.open_left, "context": self.context,
                "gates": self.gates, "sample_bucket": self.bucket,
                "invalid_reason": self.invalid_reason}


@dataclass
class RehearsalResult:
    dates: list[str] = field(default_factory=list)
    days: list[DayResult] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    sources: dict[str, dict] = field(default_factory=dict)

    # ------------------------------------------------------------ 집계
    @property
    def trades(self) -> list[dict]:
        return [trade for day in self.days for trade in day.trades]

    def totals(self) -> dict:
        """전체 집계 + 게이트별·유효 표본 분리 집계(레드팀 지적 4번).

        * 기본 키(기존과 동일) — **전체 표본** 기준(무효 표본 포함). 호환을 위해 그대로 둔다.
        * `buckets` — `normal`/`restricted`/`unverified` 별 집계. 성과를 읽을 때는 `normal` 만 본다.
        * `valid` — 무효 표본(전일 종가 소스 불일치 등)을 뺀 집계.
        * `normal_only` — 정상 통과 + 유효 표본만. **승격 판단은 이 칸으로 한다.**
        * `invalid_samples` — 뺀 날짜와 사유(지우지 않고 남긴다).
        """
        payload = _aggregate(self.days)
        payload["buckets"] = {bucket: _aggregate([day for day in self.days if day.bucket == bucket])
                              for bucket in (*SAMPLE_BUCKETS, "unknown")
                              if any(day.bucket == bucket for day in self.days)}
        payload["valid"] = _aggregate([day for day in self.days if not day.invalid_reason])
        payload["normal_only"] = _aggregate([day for day in self.days
                                             if day.bucket == BUCKET_NORMAL
                                             and not day.invalid_reason])
        payload["invalid_samples"] = [{"date": day.date, "reason": day.invalid_reason}
                                      for day in self.days if day.invalid_reason]
        return payload

    def to_dict(self) -> dict:
        return {"dates": self.dates, "days": [day.to_dict() for day in self.days],
                "totals": self.totals(), "notes": self.notes, "sources": self.sources}


def _aggregate(days: list[DayResult]) -> dict:
    """하루 결과 목록 → 지표 묶음(전체·부분집합 모두 같은 함수로 센다)."""
    trades = [trade for day in days for trade in day.trades]
    wins = [t for t in trades if float(t.get("net_krw", 0)) > 0]
    losses = [t for t in trades if float(t.get("net_krw", 0)) <= 0]
    avg_win = sum(float(t["net_pct"]) for t in wins) / len(wins) if wins else 0.0
    avg_loss = sum(float(t["net_pct"]) for t in losses) / len(losses) if losses else 0.0
    net = sum(float(t.get("net_krw", 0)) for t in trades)
    entries = sum(len(day.entries) for day in days)
    signals = sum(day.signals for day in days)
    reasons: dict[str, int] = {}
    codes: dict[str, int] = {}
    for day in days:
        for key, value in day.reasons.items():
            reasons[key] = reasons.get(key, 0) + value
        for key, value in day.codes.items():
            codes[key] = codes.get(key, 0) + value
    return {
        "days": len(days),
        "bars": sum(day.bars for day in days),
        "signals": signals,
        "entries": entries,
        "trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / len(trades) * 100, 1) if trades else None,
        "avg_win_pct": round(avg_win, 3),
        "avg_loss_pct": round(avg_loss, 3),
        "payoff_ratio": round(abs(avg_win / avg_loss), 2) if avg_loss else None,
        "avg_net_pct": round(sum(float(t["net_pct"]) for t in trades) / len(trades), 3)
        if trades else None,
        "net_krw": round(net),
        "conversion_pct": round(entries / signals * 100, 1) if signals else None,
        "open_left": sum(day.open_left for day in days),
        "max_consecutive_stops": _max_consecutive_stops(trades),
        "reasons": dict(sorted(reasons.items(), key=lambda kv: -kv[1])),
        "codes": dict(sorted(codes.items(), key=lambda kv: -kv[1])),
    }


def _max_consecutive_stops(trades: list[dict]) -> int:
    """M7 — 손절(E1/E2/E3/E6)이 몇 번까지 연속으로 나왔는가(전 구간 최대)."""
    worst = current = 0
    for trade in trades:
        if str(trade.get("kind")) in STOP_KINDS and float(trade.get("net_krw", 0)) <= 0:
            current += 1
            worst = max(worst, current)
        else:
            current = 0
    return worst


def _day_open(sample: SymbolSample, date: str, bars: list[Bar]) -> float:
    for row in sample.daily:
        if str(row.get("date")) == str(date):
            return float(row.get("open") or 0.0)
    return float(bars[0].open) if bars else 0.0


def run_rehearsal(cfg: Config, samples: dict[str, SymbolSample], *, dates: list[str] | None = None,
                  state_dir: str | Path | None = None, spread_ticks: int = 1,
                  log_dir: str | Path | None = None, stamp: str = "",
                  source_label: str = "네이버 분봉", market_rows: list[dict] | None = None,
                  index_source: str = "", verbose: bool = False) -> RehearsalResult:
    """샘플(2종목)을 날짜 순으로 재생한다. `state_dir` 를 주지 않으면 임시 디렉터리를 쓴다.

    `market_rows` 는 코스닥 지수 일봉(`sample/KQ11.json`)이다 — 없으면 시장 필터는 `UNKNOWN`
    이고 그 표본은 **정상 통과로 세지 않는다**(`buckets["unverified"]`).
    """
    result = RehearsalResult()
    for symbol, sample in samples.items():
        result.sources[symbol] = {"name": sample.name or symbol_name(symbol),
                                  "source": sample.source, "fetched_at": sample.fetched_at,
                                  "days": len(sample.days), "daily_rows": len(sample.daily)}

    all_dates = sorted({date for sample in samples.values() for date in sample.days})
    if dates:
        wanted = set(dates)
        all_dates = [date for date in all_dates if date in wanted]
    if not all_dates:
        result.notes.append("샘플에 거래일이 없습니다.")
        return result

    temp: tempfile.TemporaryDirectory | None = None
    if state_dir is None:
        temp = tempfile.TemporaryDirectory(prefix="intraday-rehearsal-")
        state_dir = temp.name
    store = Store(state_dir).ensure()
    log = (ShadowLog(log_dir, stamp or "latest", prefix="rehearsal")
           if log_dir else None)

    try:
        for date in all_dates:
            day = _run_day(cfg, samples, date, store, spread_ticks=spread_ticks, log=log,
                           market_rows=market_rows or [], index_source=index_source,
                           verbose=verbose)
            result.days.append(day)
            result.dates.append(date)
    finally:
        if temp is not None:
            temp.cleanup()
    result.notes.append(
        f"{source_label} 데이터는 종가·누적거래량만 준다 — 시가는 직전 종가, 고가·저가는 종가로 근사했다"
        "(장중 터치 판정이 늦어지는 쪽).")
    result.notes.append(
        f"호가가 없어 C8(스프레드)·F7(잔량)은 {spread_ticks}틱 가정으로 통과시켰다 — 실시간 "
        "섀도(watch --source kis)에서만 검증된다.")
    result.notes.append("표본이 짧아 승률·손익비는 성과가 아니라 **규칙 동작 확인**이다(설계 §4.1).")
    result.notes.extend(_gate_notes(result, market_rows or []))
    return result


def _gate_notes(result: RehearsalResult, market_rows: list[dict]) -> list[str]:
    """게이트·표본 분리 안내 — 읽는 사람이 표를 잘못 읽지 않게 결과에 같은 말을 남긴다."""
    notes: list[str] = []
    if market_rows:
        notes.append(f"코스닥 지수 일봉 {len(market_rows)}행으로 60일선 필터 상태를 계산했다"
                     "(sample/KQ11.json).")
    else:
        notes.append("지수 일봉이 없어 시장 필터는 `UNKNOWN` 이다 — 그 표본은 **정상 통과로 세지 "
                     "않는다**(unverified).")
    totals = result.totals()
    normal = totals.get("normal_only") or {}
    notes.append(f"정상 통과 + 유효 표본만: {normal.get('trades', 0)}건 · "
                 f"{normal.get('net_krw', 0):+,}원 — 승격 판단은 이 칸으로 한다.")
    for item in totals.get("invalid_samples") or []:
        notes.append(f"무효 표본 {item['date']}: {item['reason']}")
    return notes


def _run_day(cfg: Config, samples: dict[str, SymbolSample], date: str, store: Store, *,
             spread_ticks: int, log: ShadowLog | None, market_rows: list[dict] | None = None,
             index_source: str = "", verbose: bool = False) -> DayResult:
    day = DayResult(date=date)
    gates = build_day_gates(date, market_rows or [], windows=cfg.blackouts,
                            window=cfg.gates.market_filter_window, index_source=index_source)
    day.gates = gates.to_dict()
    day.bucket = gates.sample_bucket
    day.invalid_reason = invalid_sample_reason(date)
    contexts: dict[str, DayContext] = {}
    streams: list[tuple[int, str, Bar]] = []

    for symbol, sample in samples.items():
        bars = sample.bars(date)
        if not bars:
            continue
        stats: DailyStats = daily_stats(sample.daily, date)
        day_open = _day_open(sample, date, bars)
        check = resolve_prev_close(sample.daily, None, date,
                                   tolerance_pct=cfg.gates.prev_close_tolerance_pct,
                                   primary_source=_source_tag(sample))
        # 종목 시장별 게이트 태그 — 코스피 종목에는 코스닥 60일선 필터를 오적용하지 않는다.
        symbol_gates = gates_for_market(gates, symbol_market(symbol))
        contexts[symbol] = DayContext(
            symbol=symbol, date=date,
            prev_close=check.prev_close if check.prev_close > 0 else stats.prev_close,
            prev_high=stats.prev_high,
            avg_volume_20=stats.avg_volume_20, avg_turnover_20=stats.avg_turnover_20,
            ma5=stats.ma5, day_open=day_open, gates=symbol_gates,
            prev_close_source=check.source or _source_tag(sample),
            prev_close_alt=check.secondary_close, prev_close_agreement=check.agreement,
            prev_close_conflict=check.conflict, cross_check=check.cross_check)
        day.context[symbol] = {"stats": stats.to_dict(), "day_open": day_open,
                               "bars": len(bars), "prev_close_check": check.to_dict()}
        streams.extend((bar.hhmm, symbol, bar) for bar in bars)

    if not contexts:
        return day
    streams.sort(key=lambda item: (item[0], item[1]))
    day.bars = len(streams)

    engine = Engine(cfg, store, circuit=CircuitBreaker(day=date), day=date,
                    lock_dir=store.dir)
    engine.start_day(date, contexts)

    for hhmm, symbol, bar in streams:
        for event in engine.on_bar(symbol, bar, spread_ticks=spread_ticks):
            if log is not None:
                log.write(event)
            kind = event.get("type")
            if kind == "minute":
                reason = str(event.get("reason"))
                day.reasons[reason] = day.reasons.get(reason, 0) + 1
                for code in event.get("codes") or []:
                    day.codes[str(code)] = day.codes.get(str(code), 0) + 1
                if reason == "SIGNAL":
                    day.signals += 1
            elif kind == "entry":
                day.entries.append(event)
                if verbose:
                    print(f"  [{date} {fmt(hhmm)}] 진입 {symbol_name(symbol)} "
                          f"{event['qty']}주 @{event['price']:,.0f} "
                          f"(돌파 {event.get('breakout_kind')} {event.get('breakout_ref'):,.0f}, "
                          f"손절 {event.get('stop'):,.0f})")
            elif kind == "exit":
                day.exits.append(event)
                if verbose:
                    print(f"  [{date} {fmt(hhmm)}] 청산 {symbol_name(symbol)} "
                          f"{event['kind']} {event['qty']}주 @{event['price']:,.0f} "
                          f"({event['pnl_pct']:+.2f}%, {event['net_krw']:+,.0f}원)")

    for event in engine.finish_day():
        if log is not None:
            log.write(event)

    day.trades = list(engine.trades)
    day.net_krw = float(engine.circuit.realized_krw)
    day.halt_reason = engine.circuit.halt_reason
    day.open_left = len(engine.open_positions())
    store.save_circuit(engine.circuit)
    if log is not None:
        log.write({"type": "day_summary", **day.to_dict()})
    return day
