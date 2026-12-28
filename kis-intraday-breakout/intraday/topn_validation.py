"""Top-1 집중 vs Top-2 균등 vs Top-3 균등 — 오프라인 배분 비교 검증.

목적
  외부에 공유된 "단타 Top-1 집중이 Top-2·Top-3 균등보다 낫다"는 20거래일 백테스트를
  우리 스캐너(`kis-intraday-breakout`)의 **같은 진입·청산 규칙** 위에서, 공개·무인증
  데이터로 확인해 본다. **성과를 주장하는 모듈이 아니다** — 표본이 짧으면 짧다고 그대로
  드러내는 것이 목적이다(표본 한계는 `run_validation` 결과의 `limitations` 에 남긴다).

비교 정의 (가능한 범위와 제약)
  * **Top-N = 동시 보유 슬롯 N개, 슬롯 균등 배분.**
    - Top-1(집중): 슬롯 1개 — 한 종목에 시드 전액(참고) / 종목당 40만(안전선).
    - Top-2(균등): 슬롯 2개 — 시드/2 씩.
    - Top-3(균등): 슬롯 3개 — 시드/3 씩.
  * **Top-N 선정 규칙(룩어헤드 없음)**: 슬롯이 비어 있을 때 신호가 서면(진입 판정 `ok`)
    진입한다. **같은 분에 복수 종목 신호가 겹치면** 그 시점까지의 RVOL(1차)·3분 거래대금
    비율(2차)·종목코드 순으로 정렬해 남은 슬롯만큼 위에서 채운다. 슬롯이 꽉 차면 뒤 신호는
    건너뛴다(보유 중 교체 없음 — 미래 신호를 모르고는 교체 시점을 정할 수 없다).
  * 외부 백테스트의 "Top-1"처럼 **그날의 최고 점수 신호 하나를 고르는 방식은 룩어헤드 없이
    구현할 수 없다**(그날 나중에 올 신호를 미리 알아야 한다). 그래서 "슬롯 N개 균등 배분"으로
    정의한다. 이 정의 차이 때문에 외부 수치와 직접 비교하지 않는다.
  * 시드 기준 2종을 병기한다.
      1) `reference_500k` — 참고 시드 50만 원(외부 비교 기준): Top-1 50만 / Top-2 25만씩 /
         Top-3 166,666원씩.
      2) `safety_800k` — 우리 기본 안전선(종목당 40만·합산 80만): 배분 =
         min(40만, 80만/N) → Top-1 40만 / Top-2 40만씩 / Top-3 266,666원씩.
  * 비용 민감도 3단계(왕복, 진입·청산 notional 에 각 절반씩 적용):
      0.21%(참고 비교용) / 0.35%(현실 기본 — 거래세 0.20% + 수수료 + 슬리피지) / 0.50%(보수).

진입·청산 규칙은 프로덕션과 같은 순수 함수를 그대로 쓴다
  `entry.evaluate`(C1~C9·F1~F7) · `exit_rules`(E1~E7) · `limits.CircuitBreaker`(S1~S4) ·
  `gates`(시장 필터·블랙아웃·전일 종가) · `bars1m.MinuteState`(VWAP·RVOL·눌림). 호가가 없는
  공개 분봉이라 프로덕션 리허설과 동일하게 `spread_ticks=1` 가정, `ask1_qty=0`(F7 통과),
  VI·거래정지 미제공(0/False)으로 둔다.

룩어헤드 차단 근거 (코드)
  1. 각 종목 `MinuteState` 에는 **그 분까지** 들어온 봉만 누적한다(`add` 가 시각 역행을 거부).
  2. 신호는 t분 봉 마감 뒤 판정하고 **체결은 t+1분 봉에서만** 시도한다(프로덕션 `Engine` 과
     같은 규칙). t+1분 봉의 시가/저가만 체결 판정에 쓴다.
  3. 전일 종가·전일 고가·5일선·20일 평균은 **date < 당일** 인 일봉만 쓴다(`daily_stats`).
     당일 값은 09:00 에 고정된 `open` 만 쓴다(가장 이른 신호 09:05 보다 앞선 값).
  4. 같은 분 복수 신호의 순위 점수는 **그 분까지의** RVOL·거래대금 비율만 쓴다(신호 `EntryContext`
     에서 그대로 가져온다).
  5. 슬롯 배정은 같은 분의 모든 종목 봉을 처리한 **뒤** 후보를 모아 정렬한다 — 한 종목의 봉이
     같은 분 다른 종목의 봉보다 먼저 처리되는 순서 편향이 없다.
"""
from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Sequence

from .bars1m import Bar, MinuteState, avg_minute_turnover, rvol, turnover_ratio
from .clock import fmt, now_kst, to_hhmm
from .config import Config, load_config, symbol_market, symbol_name
from .engine import DayContext
from .entry import EntryContext, EntryDecision, Failure, evaluate as evaluate_entry, want_qty
from .exit_rules import (ExitDecision, ExitMarket, Position, advance, apply_exit,
                         evaluate_exit, new_position)
from .feed_naver import SymbolSample, daily_stats, load_index_rows, load_sample
from .gates import (BUCKET_NORMAL, DayGates, build_day_gates, gates_for_market,
                    invalid_sample_reason, resolve_prev_close)
from .limits import CircuitBreaker, STOP_KINDS  # noqa: F401  (문서·테스트 참조)
from .ticks import tick_size

COST_LEVELS_PCT: tuple[float, ...] = (0.21, 0.35, 0.50)
POLICIES: dict[str, tuple[str, int]] = {
    "top1": ("Top-1 집중", 1),
    "top2": ("Top-2 균등", 2),
    "top3": ("Top-3 균등", 3),
}
DEFAULT_SPREAD_TICKS = 1
METHOD_VERSION = "topn-validation-v1"


@dataclass(frozen=True)
class CapitalBasis:
    """시드 기준 하나 — 시드·종목당 상한·합산 상한."""

    key: str
    label: str
    seed_krw: float
    per_symbol_cap_krw: float | None = None
    total_cap_krw: float | None = None

    def alloc_for(self, slots: int) -> float:
        """슬롯 하나에 배분할 금액(원 단위 내림)."""
        amount = float(self.seed_krw) / float(slots)
        if self.per_symbol_cap_krw is not None:
            amount = min(amount, float(self.per_symbol_cap_krw))
        if self.total_cap_krw is not None:
            amount = min(amount, float(self.total_cap_krw) / float(slots))
        return float(int(amount))

    def to_dict(self) -> dict:
        return {"key": self.key, "label": self.label, "seed_krw": round(self.seed_krw),
                "per_symbol_cap_krw": (round(self.per_symbol_cap_krw)
                                       if self.per_symbol_cap_krw is not None else None),
                "total_cap_krw": (round(self.total_cap_krw)
                                  if self.total_cap_krw is not None else None)}


BASES: tuple[CapitalBasis, ...] = (
    CapitalBasis("reference_500k", "참고 시드 50만 원", 500_000.0),
    CapitalBasis("safety_800k", "기본 안전선(종목당 40만·합산 80만)", 800_000.0,
                 per_symbol_cap_krw=400_000.0, total_cap_krw=800_000.0),
)


# ---------------------------------------------------------------- 자료 구조
@dataclass
class _Pending:
    symbol: str
    decision: EntryDecision
    qty: int
    limit_price: int
    score_rvol: float
    score_turnover: float
    alloc_krw: float
    signal_hhmm: int
    log_index: int = -1

    def rank_key(self) -> tuple:
        # RVOL 내림차순 → 거래대금 비율 내림차순 → 종목코드 오름차순
        return (-float(self.score_rvol), -float(self.score_turnover), str(self.symbol))


@dataclass
class _Runtime:
    symbol: str
    context: object | None = None          # DayContext
    state: MinuteState = field(default_factory=MinuteState)
    day_open: float = 0.0
    ban: dict | None = None
    pending: _Pending | None = None
    position: Position | None = None
    position_meta: dict = field(default_factory=dict)


@dataclass
class _Portfolio:
    seed_krw: float
    cash: float
    peak_equity: float
    mdd_krw: float = 0.0
    mdd_pct: float = 0.0
    equity_curve: list[dict] = field(default_factory=list)
    trades: list[dict] = field(default_factory=list)
    daily: list[dict] = field(default_factory=list)


# ---------------------------------------------------------------- 샘플 로딩
def load_snapshot(sample_dir: str | Path) -> tuple[dict[str, SymbolSample], list[dict], dict]:
    """`sample/topn-YYYYMMDD/` → (종목 샘플, 지수 일봉, snapshot.json)."""
    base = Path(sample_dir)
    if not base.exists():
        raise FileNotFoundError(f"스냅샷 디렉터리가 없습니다: {base}")
    meta_path = base / "snapshot.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    symbols = list((meta.get("universe") or {}).get("symbols") or [])
    if not symbols:
        symbols = sorted(path.stem for path in base.glob("*.json")
                         if path.stem not in ("snapshot", "KQ11"))
    samples = {code: load_sample(base / f"{code}.json") for code in symbols
               if (base / f"{code}.json").exists()}
    index_rows = load_index_rows(base / "KQ11.json")
    return samples, index_rows, meta


def make_legacy_samples(snapshot_samples: Mapping[str, SymbolSample],
                        sample_dir: str | Path) -> dict[str, SymbolSample]:
    """기존 `sample/{468530,445680}.json` 의 분봉에 스냅샷의 **검증 일봉(Yahoo)** 을 붙인다.

    기존 샘플의 네이버 일봉 종가는 정규장 15:30 종가와 어긋난다(§snapshot.json 검증).
    분봉(12/04~12/14)은 그대로 두고 일봉만 정규장 종가로 교체해 12/04~12/14 를 재검증한다.
    """
    base = Path(sample_dir)
    out: dict[str, SymbolSample] = {}
    for code in ("468530", "445680"):
        path = base / f"{code}.json"
        if not path.exists() or code not in snapshot_samples:
            continue
        sample = load_sample(path)
        sample.daily = list(snapshot_samples[code].daily)
        sample.source = "naver fchart minute(기존 sample/) + yahoo chart daily(검증 일봉으로 교체)"
        out[code] = sample
    return out


# ---------------------------------------------------------------- 하루 시뮬레이션
def _day_open(sample: SymbolSample, date: str, bars: list[Bar]) -> float:
    """당일 시가 — 그날 일봉의 open 만 쓴다(09:00 고정, 룩어헤드 없음)."""
    for row in sample.daily:
        if str(row.get("date")) == str(date):
            return float(row.get("open") or 0.0)
    return float(bars[0].open) if bars else 0.0


def _apply_day_blocks(rt: _Runtime, decision: EntryDecision) -> EntryDecision:
    """F1(당일 +10% 초과) 영구 금지·D1(전일 종가 불일치)을 진입 판정에 반영한다."""
    extras: list[Failure] = []
    if rt.ban is not None:
        extras.append(Failure(code="F1", kind="ban",
                              detail=(f"당일 {float(rt.ban.get('change_pct') or 0):+.2f}% 초과"
                                      f"({fmt(int(rt.ban.get('hhmm') or 0))}) — 당일 영구 금지")))
    ctx = rt.context
    if ctx is not None and getattr(ctx, "prev_close_conflict", False):
        extras.append(Failure(code="D1", kind="ban", detail="전일 종가 소스 불일치 — 진입 차단"))
    if not extras:
        return decision
    known = set(decision.codes())
    failures = tuple(decision.failures) + tuple(f for f in extras if f.code not in known)
    return EntryDecision(symbol=decision.symbol, hhmm=decision.hhmm, price=decision.price,
                         ok=False, failures=failures, breakout_kind=decision.breakout_kind,
                         breakout_ref=decision.breakout_ref, limit_price=decision.limit_price,
                         permanent_ban=decision.permanent_ban or any(f.code == "F1" for f in extras),
                         checks=decision.checks)


def _build_entry_context(cfg: Config, rt: _Runtime, bar: Bar, *, spread_ticks: int,
                         alloc_krw: float) -> EntryContext:
    ctx = rt.context
    state = rt.state
    price = float(bar.close)
    day_open = rt.day_open or float(getattr(ctx, "day_open", 0.0) or 0.0)
    avg_minute = avg_minute_turnover(float(getattr(ctx, "avg_turnover_20", 0.0) or 0.0))
    qty_guess = want_qty(alloc_krw, price, cfg.orders.min_order_qty)
    return EntryContext(
        symbol=rt.symbol, hhmm=int(bar.hhmm), price=price, day_open=float(day_open),
        day_high=state.day_high, prev_close=float(getattr(ctx, "prev_close", 0.0) or 0.0),
        prev_high=float(getattr(ctx, "prev_high", 0.0) or 0.0), vwap=state.vwap(),
        vwap_slope=state.vwap_slope(5), minute_close=float(bar.close),
        high10=state.high_last(10),
        rvol_value=rvol(state.day_volume, float(getattr(ctx, "avg_volume_20", 0.0) or 0.0),
                        bar.hhmm),
        turnover_ratio=turnover_ratio(state, avg_minute, cfg.entry.turnover_window_min),
        spread_ticks=int(spread_ticks), ask1_qty=0, want_qty=int(qty_guess),
        ma5=float(getattr(ctx, "ma5", 0.0) or 0.0),
        pullback=state.pullback(cfg.entry.pullback_lookback_min, cfg.entry.pullback_min_pct),
        up_streak=state.up_streak(), vi_triggers=0, vi_last_hhmm=None, halted=False,
        empty_streak=state.empty_streak(), ask1=0.0,
    )


def _simulate_day(cfg: Config, samples: Mapping[str, SymbolSample], date: str,
                  portfolio: _Portfolio, *, slots: int, alloc_krw: float, cost_pct: float,
                  spread_ticks: int, index_rows: Sequence[Mapping[str, object]],
                  index_source: str) -> dict:
    """하루를 분 단위로 재생한다. portfolio(cash·equity·trades)를 갱신하고 일별 요약을 돌려준다."""
    half_rate = float(cost_pct) / 100.0 / 2.0
    day = {
        "date": date, "signals_ok": 0, "accepted": 0, "fills": 0, "trades": 0,
        "skipped_slot_full": 0, "skipped_circuit": 0, "no_budget": 0, "no_fill": 0,
        "pending_dropped": 0, "open_left": 0, "gross_krw": 0.0, "cost_krw": 0.0,
        "net_krw": 0.0, "bars": 0, "signals": [],
    }
    gates: DayGates = build_day_gates(date, index_rows, windows=cfg.blackouts,
                                      window=cfg.gates.market_filter_window,
                                      index_source=index_source)
    invalid_reason = invalid_sample_reason(date)
    day["sample_bucket"] = gates.sample_bucket
    day["invalid_reason"] = invalid_reason
    day["market_filter"] = gates.market.state
    day["market_close"] = round(gates.market.close, 2)
    day["market_ma60"] = round(gates.market.ma60, 2)
    day["market_sessions"] = gates.market.sessions
    day["blackout"] = bool(gates.blackout.active)
    day["blackout_name"] = gates.blackout.name
    day["symbol_buckets"] = {}

    runtimes: dict[str, _Runtime] = {}
    streams: list[tuple[int, str, Bar]] = []
    for symbol, sample in samples.items():
        bars = sample.bars(date)
        if not bars:
            continue
        stats = daily_stats(sample.daily, date)
        day_open = _day_open(sample, date, bars)
        check = resolve_prev_close(sample.daily, None, date,
                                   tolerance_pct=cfg.gates.prev_close_tolerance_pct,
                                   primary_source="verified_daily")
        symbol_gates = gates_for_market(gates, symbol_market(symbol))
        day["symbol_buckets"][symbol] = symbol_gates.sample_bucket
        context = DayContext(
            symbol=symbol, date=date,
            prev_close=check.prev_close if check.prev_close > 0 else stats.prev_close,
            prev_high=stats.prev_high, avg_volume_20=stats.avg_volume_20,
            avg_turnover_20=stats.avg_turnover_20, ma5=stats.ma5, day_open=day_open,
            gates=symbol_gates, prev_close_source=check.source or "verified_daily",
            prev_close_alt=check.secondary_close, prev_close_agreement=check.agreement,
            prev_close_conflict=check.conflict, cross_check=check.cross_check)
        runtimes[symbol] = _Runtime(symbol=symbol, context=context, day_open=day_open)
        streams.extend((int(bar.hhmm), symbol, bar) for bar in bars)
    if not runtimes:
        return day

    circuit = CircuitBreaker(day=date)
    last_price: dict[str, float] = {}
    # 같은 분끼리 묶는다 (시각, 종목) 오름차순 — 프로덕션 리플레이와 같은 순서
    streams.sort(key=lambda item: (item[0], item[1]))
    by_minute: list[tuple[int, list[tuple[str, Bar]]]] = []
    for hhmm, symbol, bar in streams:
        if by_minute and by_minute[-1][0] == hhmm:
            by_minute[-1][1].append((symbol, bar))
        else:
            by_minute.append((hhmm, [(symbol, bar)]))
    day["bars"] = len(streams)

    flat_start = to_hhmm(cfg.exit.flat_start)

    def occupied() -> set[str]:
        return {s for s, rt in runtimes.items()
                if rt.position is not None or rt.pending is not None}

    for hhmm, items in by_minute:
        candidates: list[tuple[_Pending, _Runtime]] = []
        for symbol, bar in items:
            rt = runtimes[symbol]
            ctx = rt.context
            rt.state.add(bar)
            last_price[symbol] = float(bar.close)

            # 0) F1(+10% 초과) 감시 — 봉의 고가·종가로 본다(보수). 한 번 넘으면 그날 영구 금지.
            if ctx is not None and float(ctx.prev_close) > 0:
                price_high = max(float(bar.high or 0.0), float(bar.close or 0.0))
                change = (price_high / float(ctx.prev_close) - 1.0) * 100.0
                if change > float(cfg.chase.max_change_pct) + 1e-9 and rt.ban is None:
                    rt.ban = {"hhmm": int(bar.hhmm), "price": round(price_high, 2),
                              "prev_close": float(ctx.prev_close),
                              "change_pct": round(change, 3)}

            # 1) 전 봉에서 낸 신호의 체결 시도 (t+1분 봉에서만)
            filled_this_bar = False
            pending = rt.pending
            if pending is not None:
                rt.pending = None
                limit = float(pending.limit_price)
                reference = float(bar.open or bar.close)
                tick = tick_size(bar.open or bar.close)
                if float(bar.low) > limit or reference <= 0:
                    day["no_fill"] += 1
                    if 0 <= int(pending.log_index) < len(day["signals"]):
                        day["signals"][pending.log_index]["status"] = "no_fill"
                else:
                    fill_price = min(limit, reference + tick)
                    rt.position = new_position(
                        symbol, date, qty=pending.qty, entry_price=fill_price,
                        entry_hhmm=int(bar.hhmm),
                        breakout_kind=pending.decision.breakout_kind or "",
                        breakout_ref=pending.decision.breakout_ref, cfg=cfg)
                    rt.position_meta = {
                        "alloc_krw": pending.alloc_krw, "signal_hhmm": pending.signal_hhmm,
                        "score_rvol": round(float(pending.score_rvol), 3),
                        "score_turnover_ratio": round(float(pending.score_turnover), 3),
                        "signal_day_change_pct": round(
                            (float(pending.decision.price) / float(ctx.prev_close) - 1.0) * 100.0,
                            3) if ctx is not None and float(ctx.prev_close) > 0 else None,
                        "breakout_kind": pending.decision.breakout_kind or "",
                    }
                    portfolio.cash -= fill_price * pending.qty
                    circuit.record_entry(symbol)
                    day["fills"] += 1
                    filled_this_bar = True
                    if 0 <= int(pending.log_index) < len(day["signals"]):
                        day["signals"][pending.log_index].update({
                            "status": "filled", "fill_hhmm": int(bar.hhmm),
                            "fill_price": round(fill_price, 2), "fill_qty": int(pending.qty)})

            # 2) 보유 청산 (E1~E7) — 부분 청산 포함
            exited_now = False
            exit_this_bar = False
            if rt.position is not None and rt.position.remaining_qty > 0:
                exit_events = _check_exit(cfg, rt, bar, circuit, portfolio, half_rate,
                                          force_flat=False)
                exited_now = any(event["remaining"] <= 0 for event in exit_events)
                exit_this_bar = bool(exit_events)
                if exit_events:
                    day["gross_krw"] += sum(event["gross_krw"] for event in exit_events)
                    day["cost_krw"] += sum(event["cost_krw"] for event in exit_events)
                    day["net_krw"] += sum(event["net_krw"] for event in exit_events)

            # 3) 신규 진입 판정 — 포지션·대기 없고 이번 봉에 체결·전량 청산하지 않았을 때만
            if (rt.position is None and rt.pending is None and not filled_this_bar
                    and not exited_now):
                if ctx is None or float(ctx.prev_close) <= 0:
                    pass
                else:
                    entry_ctx = _build_entry_context(cfg, rt, bar, spread_ticks=spread_ticks,
                                                     alloc_krw=alloc_krw)
                    decision = evaluate_entry(entry_ctx, cfg)
                    decision = _apply_day_blocks(rt, decision)
                    if decision.ok:
                        day["signals_ok"] += 1
                        log_index = len(day["signals"])
                        day["signals"].append({
                            "hhmm": int(bar.hhmm), "symbol": symbol,
                            "rvol": round(float(entry_ctx.rvol_value), 3),
                            "turnover_ratio": round(float(entry_ctx.turnover_ratio), 3),
                            "day_change_pct": round(entry_ctx.day_change_pct, 3),
                            "breakout_kind": decision.breakout_kind,
                            "limit_price": int(decision.limit_price), "qty": int(
                                want_qty(alloc_krw, decision.limit_price, cfg.orders.min_order_qty)),
                            "status": "candidate"})
                        candidates.append((_Pending(
                            symbol=symbol, decision=decision,
                            qty=want_qty(alloc_krw, decision.limit_price,
                                         cfg.orders.min_order_qty),
                            limit_price=int(decision.limit_price),
                            score_rvol=float(entry_ctx.rvol_value),
                            score_turnover=float(entry_ctx.turnover_ratio),
                            alloc_krw=float(alloc_krw), signal_hhmm=int(bar.hhmm),
                            log_index=log_index), rt))

            # 4) 15:15 정리 — 이번 봉에 이미 청산 이벤트가 없을 때만 강제 청산(E7)
            if (rt.position is not None and rt.position.remaining_qty > 0
                    and int(bar.hhmm) >= flat_start and not exit_this_bar):
                exit_events = _check_exit(cfg, rt, bar, circuit, portfolio, half_rate,
                                          force_flat=True)
                if exit_events:
                    day["gross_krw"] += sum(event["gross_krw"] for event in exit_events)
                    day["cost_krw"] += sum(event["cost_krw"] for event in exit_events)
                    day["net_krw"] += sum(event["net_krw"] for event in exit_events)

        # --- 같은 분 후보를 슬롯·서킷 순으로 수락 (룩어헤드 없음: 그 분까지의 점수만 사용)
        if candidates:
            candidates.sort(key=lambda item: item[0].rank_key())
            for pending, rt in candidates:
                log_row = day["signals"][pending.log_index]
                allowed, reason = circuit.check_new_entry(pending.symbol, hhmm, cfg)
                if not allowed:
                    day["skipped_circuit"] += 1
                    log_row["status"] = f"rejected_circuit:{reason}"
                    continue
                if len(occupied()) >= int(slots):
                    day["skipped_slot_full"] += 1
                    log_row["status"] = "rejected_slot_full"
                    continue
                if pending.qty <= 0 or pending.limit_price <= 0:
                    day["no_budget"] += 1
                    log_row["status"] = "rejected_no_budget"
                    continue
                rt.pending = pending
                log_row["status"] = "accepted"
                day["accepted"] += 1

        # --- 분 단위 평가 자산 (포지션은 그 분 종가로 평가)
        equity = portfolio.cash
        for symbol, rt in runtimes.items():
            if rt.position is not None and rt.position.remaining_qty > 0:
                equity += rt.position.remaining_qty * float(last_price.get(symbol, 0.0))
        _mark_equity(portfolio, hhmm, date, equity)

    # --- 마감: 남은 대기 신호는 버린다(프로덕션 finish_day 와 같다)
    for rt in runtimes.values():
        if rt.pending is not None:
            if 0 <= int(rt.pending.log_index) < len(day["signals"]):
                day["signals"][rt.pending.log_index]["status"] = "pending_dropped"
            rt.pending = None
            day["pending_dropped"] += 1
        if rt.position is not None and rt.position.remaining_qty > 0:
            day["open_left"] += 1

    day["net_krw"] = round(day["net_krw"], 1)
    day["gross_krw"] = round(day["gross_krw"], 1)
    day["cost_krw"] = round(day["cost_krw"], 1)
    day["end_equity"] = round(portfolio.cash, 1)
    day["end_equity_mark"] = round(portfolio.cash + sum(
        rt.position.remaining_qty * float(last_price.get(symbol, 0.0))
        for symbol, rt in runtimes.items()
        if rt.position is not None and rt.position.remaining_qty > 0), 1)
    portfolio.daily.append(day)
    return day


def _check_exit(cfg: Config, rt: _Runtime, bar: Bar, circuit: CircuitBreaker,
                portfolio: _Portfolio, half_rate: float, *, force_flat: bool) -> list[dict]:
    """프로덕션 `Engine._check_exit` 를 비용 모델만 바꿔 옮긴 것. 체결은 모의다."""
    position = rt.position
    if position is None or position.remaining_qty <= 0:
        return []
    state = rt.state
    market = ExitMarket(hhmm=int(bar.hhmm), price=float(bar.close), vwap=state.vwap(),
                        vwap_below_streak=state.vwap_below_streak())
    position = advance(position, market, cfg)
    decision = evaluate_exit(position, market, cfg)
    if decision is None and force_flat:
        decision = ExitDecision("E7", position.remaining_qty, "강제 정리(봉 종료)", priority=7)
    if decision is None:
        rt.position = position
        return []

    price = float(decision.price_hint or market.price)
    price = min(price, market.price)
    qty = int(min(decision.qty, position.remaining_qty))
    gross = (price - position.entry_price) * qty
    cost = (position.entry_price + price) * qty * half_rate
    net = gross - cost
    pnl_leg_pct = (price / position.entry_price - 1.0) * 100.0

    position = apply_exit(position, decision, price, bar.hhmm)
    position.net_krw += net
    if position.actions:
        # 방금 추가된 청산 다리(leg)에 비용·순손익을 남긴다 — 거래 요약에 쓴다.
        position.actions[-1].update({"gross_krw": round(gross, 2), "cost_krw": round(cost, 2),
                                     "net_krw": round(net, 2)})
    circuit.record_exit(decision.kind, net)
    portfolio.cash += price * qty - cost

    event = {"type": "exit", "date": rt.context.date if rt.context else "",
             "hhmm": int(bar.hhmm), "symbol": rt.symbol, "kind": decision.kind, "qty": qty,
             "price": round(price, 2), "pnl_pct": round(pnl_leg_pct, 3),
             "gross_krw": round(gross, 2), "cost_krw": round(cost, 2),
             "net_krw": round(net, 2), "remaining": int(position.remaining_qty),
             "reason": decision.reason}
    rt.position = position

    if position.remaining_qty <= 0:
        _close_trade(rt, portfolio, event)
        rt.position = None
        rt.position_meta = {}
    return [event]


def _close_trade(rt: _Runtime, portfolio: _Portfolio, last_event: dict) -> None:
    """전량 청산된 포지션 → 완결 거래 1건으로 기록한다(portfolio.trades)."""
    position = rt.position
    meta = rt.position_meta
    actions = list(position.actions)
    qty_total = int(position.qty)
    avg_exit = (sum(float(a["price"]) * int(a["qty"]) for a in actions) / qty_total
                if qty_total > 0 else 0.0)
    gross = sum(float(a.get("gross_krw", 0.0)) for a in actions)
    cost = sum(float(a.get("cost_krw", 0.0)) for a in actions)
    net = sum(float(a.get("net_krw", 0.0)) for a in actions)
    if abs(net - float(position.net_krw)) > 0.05:
        # 방어: 다리 합과 포지션 누적 net 이 어긋나면 다리 합을 쓴다.
        net = float(position.net_krw)
    trade = {
        "date": rt.context.date if rt.context else "",
        "symbol": rt.symbol, "name": symbol_name(rt.symbol),
        "entry_hhmm": int(position.entry_hhmm), "exit_hhmm": int(last_event["hhmm"]),
        "qty": qty_total, "entry_price": round(float(position.entry_price), 2),
        "avg_exit_price": round(float(avg_exit), 2),
        "net_krw": round(net, 2),
        "net_pct": round(net / (position.entry_price * qty_total) * 100.0, 3)
        if qty_total > 0 else 0.0,
        "gross_krw": round(gross, 2), "cost_krw": round(cost, 2),
        "kinds": [str(a.get("kind")) for a in actions],
        "breakout_kind": position.breakout_kind,
        "score_rvol": meta.get("score_rvol"),
        "score_turnover_ratio": meta.get("score_turnover_ratio"),
        "signal_hhmm": meta.get("signal_hhmm"),
        "signal_day_change_pct": meta.get("signal_day_change_pct"),
        "sample_bucket": rt.context.gates.sample_bucket
        if rt.context is not None and rt.context.gates is not None else "",
        "day_bucket": None,   # 호출부에서 채운다
        "alloc_krw": meta.get("alloc_krw"),
    }
    trade["win"] = float(trade["net_krw"]) > 0
    portfolio.trades.append(trade)


def _mark_equity(portfolio: _Portfolio, hhmm: int, date: str, equity: float) -> None:
    portfolio.peak_equity = max(portfolio.peak_equity, equity)
    drawdown = portfolio.peak_equity - equity
    if drawdown > portfolio.mdd_krw:
        portfolio.mdd_krw = drawdown
    if portfolio.peak_equity > 0:
        pct = drawdown / portfolio.peak_equity * 100.0
        if pct > portfolio.mdd_pct:
            portfolio.mdd_pct = pct
    portfolio.equity_curve.append({"date": date, "hhmm": hhmm, "equity": round(equity, 1)})


# ---------------------------------------------------------------- 정책 하나 실행
def simulate_policy(cfg: Config, samples: Mapping[str, SymbolSample],
                    index_rows: Sequence[Mapping[str, object]], *,
                    basis: CapitalBasis, policy: str, cost_pct: float,
                    dates: Sequence[str] | None = None, spread_ticks: int = DEFAULT_SPREAD_TICKS,
                    index_source: str = "") -> dict:
    """정책 하나(Top-N, 시드 기준, 비용 수준)를 전체 표본에 실행하고 지표를 돌려준다."""
    if policy not in POLICIES:
        raise ValueError(f"알 수 없는 정책: {policy}")
    label, slots = POLICIES[policy]
    alloc_krw = basis.alloc_for(slots)
    all_dates = sorted({date for sample in samples.values() for date in sample.days})
    if dates:
        wanted = {str(date) for date in dates}
        all_dates = [date for date in all_dates if date in wanted]

    portfolio = _Portfolio(seed_krw=float(basis.seed_krw), cash=float(basis.seed_krw),
                           peak_equity=float(basis.seed_krw))
    for date in all_dates:
        before_trades = len(portfolio.trades)
        day = _simulate_day(cfg, samples, date, portfolio, slots=slots, alloc_krw=alloc_krw,
                            cost_pct=cost_pct, spread_ticks=spread_ticks,
                            index_rows=index_rows, index_source=index_source)
        # 그날 완결된 거래에 일별 표본 분류를 붙인다
        for trade in portfolio.trades[before_trades:]:
            trade["day_bucket"] = day.get("sample_bucket")
            trade["day_invalid_reason"] = day.get("invalid_reason", "")
        day["trades"] = len(portfolio.trades) - before_trades

    trades = portfolio.trades
    wins = [t for t in trades if float(t["net_krw"]) > 0]
    losses = [t for t in trades if float(t["net_krw"]) <= 0]
    gross = sum(float(t["gross_krw"]) for t in trades)
    net = sum(float(t["net_krw"]) for t in trades)
    cost = gross - net
    seed = float(basis.seed_krw)
    final_balance = seed + net
    valid_trades = [t for t in trades if not t.get("day_invalid_reason")]
    normal_trades = [t for t in trades
                     if not t.get("day_invalid_reason")
                     and t.get("day_bucket") == BUCKET_NORMAL
                     and t.get("sample_bucket") == BUCKET_NORMAL]
    skipped_day_dates = [day["date"] for day in portfolio.daily if day.get("invalid_reason")]

    totals = {
        "trades": len(trades), "wins": len(wins), "losses": len(losses),
        "win_rate_pct": round(len(wins) / len(trades) * 100.0, 1) if trades else None,
        "gross_krw": round(gross, 1), "cost_krw": round(cost, 1), "net_krw": round(net, 1),
        "return_pct": round(net / seed * 100.0, 3) if seed > 0 else None,
        "final_balance_krw": round(final_balance, 1),
        "mdd_krw": round(portfolio.mdd_krw, 1),
        "mdd_pct": round(portfolio.mdd_pct, 3),
        "avg_net_pct": round(sum(float(t["net_pct"]) for t in trades) / len(trades), 3)
        if trades else None,
        "best_trade_pct": round(max((float(t["net_pct"]) for t in trades), default=0.0), 3),
        "worst_trade_pct": round(min((float(t["net_pct"]) for t in trades), default=0.0), 3),
        "valid_trades": len(valid_trades),
        "normal_only": {
            "trades": len(normal_trades),
            "wins": sum(1 for t in normal_trades if float(t["net_krw"]) > 0),
            "win_rate_pct": round(sum(1 for t in normal_trades
                                      if float(t["net_krw"]) > 0) / len(normal_trades) * 100.0, 1)
            if normal_trades else None,
            "net_krw": round(sum(float(t["net_krw"]) for t in normal_trades), 1),
            "avg_net_pct": round(sum(float(t["net_pct"]) for t in normal_trades)
                                 / len(normal_trades), 3) if normal_trades else None,
            "final_balance_krw": round(seed + sum(float(t["net_krw"]) for t in normal_trades), 1),
        },
    }
    day_totals = {
        "signals_ok": sum(day["signals_ok"] for day in portfolio.daily),
        "accepted": sum(day["accepted"] for day in portfolio.daily),
        "fills": sum(day["fills"] for day in portfolio.daily),
        "skipped_slot_full": sum(day["skipped_slot_full"] for day in portfolio.daily),
        "skipped_circuit": sum(day["skipped_circuit"] for day in portfolio.daily),
        "no_budget": sum(day["no_budget"] for day in portfolio.daily),
        "no_fill": sum(day["no_fill"] for day in portfolio.daily),
        "pending_dropped": sum(day["pending_dropped"] for day in portfolio.daily),
        "open_left": sum(day["open_left"] for day in portfolio.daily),
        "bars": sum(day["bars"] for day in portfolio.daily),
    }
    return {
        "basis": basis.key, "basis_label": basis.label, "policy": policy,
        "policy_label": label, "slots": slots, "alloc_krw": round(alloc_krw, 1),
        "seed_krw": round(seed, 1), "cost_pct": float(cost_pct),
        "dates": list(all_dates), "days": len(all_dates),
        "trades": trades, "totals": totals, "counts": day_totals,
        "daily": portfolio.daily,
        "equity_curve_len": len(portfolio.equity_curve),
        "skipped_days_invalid": skipped_day_dates,
    }


# ---------------------------------------------------------------- 전체 실행
def run_validation(cfg: Config, samples: Mapping[str, SymbolSample],
                   index_rows: Sequence[Mapping[str, object]], *,
                   cost_levels_pct: Sequence[float] = COST_LEVELS_PCT,
                   bases: Sequence[CapitalBasis] = BASES,
                   policies: Sequence[str] | None = None,
                   dates: Sequence[str] | None = None,
                   spread_ticks: int = DEFAULT_SPREAD_TICKS,
                   index_source: str = "") -> dict:
    """모든 (시드 기준 × 정책 × 비용 수준) 조합을 실행하고 결과 묶음을 돌려준다."""
    chosen = tuple(policies) if policies else tuple(POLICIES)
    bad = [name for name in chosen if name not in POLICIES]
    if bad:
        raise ValueError(f"알 수 없는 정책: {bad}")
    runs: list[dict] = []
    for basis in bases:
        for policy in chosen:
            for cost_pct in cost_levels_pct:
                runs.append(simulate_policy(
                    cfg, samples, index_rows, basis=basis, policy=policy,
                    cost_pct=float(cost_pct), dates=dates, spread_ticks=spread_ticks,
                    index_source=index_source))
    dates_all = sorted({date for sample in samples.values() for date in sample.days})
    if dates:
        dates_all = [date for date in dates_all if str(date) in {str(d) for d in dates}]
    symbols = sorted(samples)
    limitations = _limitations(runs, samples, dates_all, chosen)
    return {
        "method_version": METHOD_VERSION,
        "generated_at": now_kst().isoformat(timespec="seconds"),
        "dates": dates_all,
        "days": len(dates_all),
        "policies": list(chosen),
        "symbols": [{"symbol": code, "name": symbol_name(code),
                     "market": symbol_market(code), "source": samples[code].source,
                     "minute_days": len(samples[code].days),
                     "daily_rows": len(samples[code].daily)}
                    for code in symbols],
        "bases": [basis.to_dict() for basis in bases],
        "cost_levels_pct": [float(c) for c in cost_levels_pct],
        "spread_ticks": int(spread_ticks),
        "runs": runs,
        "limitations": limitations,
    }


def _limitations(runs: list[dict], samples: Mapping[str, SymbolSample],
                 dates: Sequence[str], policies: Sequence[str] = ()) -> dict:
    """표본 한계를 결과에 명시적으로 남긴다 — 성과로 오해되지 않게."""
    any_run = runs[0] if runs else {}
    trades = any_run.get("trades") or []
    same_minute_competition = sum(1 for run in runs
                                  if run.get("counts", {}).get("skipped_slot_full", 0) > 0)
    per_day_symbols: dict[str, set[str]] = {}
    for trade in trades:
        per_day_symbols.setdefault(str(trade.get("date")), set()).add(str(trade.get("symbol")))
    multi_symbol_days = sum(1 for symbols in per_day_symbols.values() if len(symbols) > 1)
    notes = [f"거래일 {len(dates)}일 — 외부 비교 대상 20거래일 미만이다."]
    if len(samples) < 3:
        notes.append(f"종목 {len(samples)}개 — Top-3 비교 불가(3종목 미만). "
                     "Top-1·Top-2 비교만 유효하다.")
    else:
        note = (f"종목 {len(samples)}개 — Top-3 는 {len(samples)}종목 전체 균등과 동치"
                "(선택의 여지 없음).")
        if "034020" in samples:
            note += " 034020 은 코스피 대형주로 다른 두 종목(코스닥)과 시장·유동성이 다르다."
        notes.append(note)
    notes.append(
        "같은 분 복수 종목 신호 경합: " + ("발생" if same_minute_competition else "0회") +
        f" · 같은 날 복수 종목 체결: {multi_symbol_days}일 — "
        "슬롯 부족으로 신호를 건너뛴 적이 없으면 세 정책은 같은 거래에 배분 크기만 다르다.")
    notes.append("표본이 짧아 승률·수익률·MDD 차이는 통계적 판별이 아니라 기계적 배분 크기 차이다.")
    return {
        "under_20_days": len(dates) < 20,
        "symbol_count": len(samples),
        "top3_comparable": len(samples) >= 3 and "top3" in tuple(policies or POLICIES),
        "top3_is_all_symbols": len(samples) <= 3,
        "same_minute_slot_competition_runs": same_minute_competition,
        "multi_symbol_trade_days": multi_symbol_days,
        "notes": notes,
    }


# ---------------------------------------------------------------- 요약 출력
def markdown_tables(result: dict, *, basis_key: str | None = None) -> str:
    """결과 묶음 → Markdown 표(시드 기준 × 비용 수준 × 정책)."""
    lines: list[str] = []
    for basis in result["bases"]:
        if basis_key and basis["key"] != basis_key:
            continue
        lines.append(f"\n### {basis['label']} (시드 {basis['seed_krw']:,.0f}원)\n")
        header = ("| 비용(왕복) | 정책 | 배분/슬롯 | 거래 | 승률 | 누적 수익 | 누적 수익률 | "
                  "MDD | 최종 잔고 |\n|---|---|---:|---:|---:|---:|---:|---:|---:|")
        lines.append(header)
        for cost in result["cost_levels_pct"]:
            for policy in result.get("policies") or list(POLICIES):
                run = next((item for item in result["runs"]
                            if item["basis"] == basis["key"] and item["policy"] == policy
                            and abs(item["cost_pct"] - cost) < 1e-9), None)
                if run is None:
                    continue
                t = run["totals"]
                win_rate = f"{t['win_rate_pct']:.1f}%" if t["win_rate_pct"] is not None else "—"
                ret = f"{t['return_pct']:+.3f}%" if t["return_pct"] is not None else "—"
                lines.append(
                    f"| {cost:.2f}%p | {run['policy_label']} | {run['alloc_krw']:,.0f}원 | "
                    f"{t['trades']} | {win_rate} | {t['net_krw']:+,.0f}원 | {ret} | "
                    f"{t['mdd_krw']:,.0f}원 ({t['mdd_pct']:.3f}%) | {t['final_balance_krw']:,.0f}원 |")
    return "\n".join(lines)


def _print_summary(result: dict) -> None:
    print(f"[Top-N 검증] {result['method_version']} · {result['dates'][0]}~{result['dates'][-1]} "
          f"· {result['days']}거래일 · {len(result['symbols'])}종목")
    print(markdown_tables(result))
    lim = result["limitations"]
    print("\n[표본 한계]")
    for note in lim["notes"]:
        print("  -", note)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Top-1 집중 vs Top-2 균등 vs Top-3 균등 — 오프라인 배분 비교 검증")
    parser.add_argument("--sample-dir", default=str(
        Path(__file__).resolve().parent.parent / "sample" / "topn-20261224"))
    parser.add_argument("--out", default="", help="전체 결과 JSON 저장 경로")
    parser.add_argument("--markdown-out", default="", help="요약 표 Markdown 저장 경로")
    parser.add_argument("--dates", default="", help="쉼표 구분 날짜 부분집합(YYYY-MM-DD,...)")
    parser.add_argument("--spread-ticks", type=int, default=DEFAULT_SPREAD_TICKS)
    parser.add_argument("--include-legacy", action="store_true",
                        help="기존 sample/(12/04~12/14, 2종목)도 검증 일봉으로 재검증")
    parser.add_argument("--legacy-sample-dir", default=str(
        Path(__file__).resolve().parent.parent / "sample"))
    args = parser.parse_args(argv)

    cfg = load_config(None, {})
    samples, index_rows, meta = load_snapshot(args.sample_dir)
    dates = [item.strip() for item in str(args.dates).split(",") if item.strip()] or None
    index_source = str(Path(args.sample_dir) / "KQ11.json")
    result = run_validation(cfg, samples, index_rows, dates=dates,
                            spread_ticks=args.spread_ticks, index_source=index_source)
    result["sample_dir"] = str(args.sample_dir)
    result["snapshot_meta"] = meta
    if args.include_legacy:
        legacy_samples = make_legacy_samples(samples, args.legacy_sample_dir)
        if legacy_samples:
            # 2종목이라 Top-3(3슬롯·시드/3)는 비교 대상이 아니다 — Top-1·Top-2 만 실행한다.
            legacy = run_validation(cfg, legacy_samples, index_rows,
                                    policies=("top1", "top2"),
                                    spread_ticks=args.spread_ticks,
                                    index_source=index_source)
            legacy["sample_dir"] = str(args.legacy_sample_dir)
            result["legacy"] = legacy

    _print_summary(result)
    if args.include_legacy and result.get("legacy"):
        print("\n[기존 표본 재검증(12/04~12/14, 2종목 — Top-3 불가)]")
        _print_summary(result["legacy"])
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n[저장] {out_path}")
    if args.markdown_out:
        md_path = Path(args.markdown_out)
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md = markdown_tables(result) + "\n"
        if result.get("legacy"):
            md += "\n## 기존 표본(12/04~12/14, 2종목)\n" + markdown_tables(result["legacy"]) + "\n"
        md_path.write_text(md, encoding="utf-8")
        print(f"[저장] {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
