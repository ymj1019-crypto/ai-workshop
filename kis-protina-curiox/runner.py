#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kis-protina-curiox 실행기 — 코스닥 바이오 5종목 전용
(프로티나 468530 · 큐리옥스 445680 · 에이프릴바이오 397030 · 오름테라퓨틱 475830 · 리가켐바이오 141080).

두 가지 실행 모드
  * **섀도/계획(기본)**: `DRY_RUN=true`(기본) · `ALLOW_LIVE` 없음 → 주문 0건.
    KIS 전송 어댑터를 **만들지 않는다**(로컬 sample JSON 또는 읽기 전용 조회만).
  * **실전 자동**: `KIS_ENV=live` + `DRY_RUN=false` + `ALLOW_LIVE=true` **셋 다**일 때만
    `HttpTransport` 를 주입한다. 그때도 종목 화이트리스트·종목당 40만/합산 80만 하드캡·
    당일 락(`O_CREAT|O_EXCL`)·일일 건수/금액·갭/슬리피지/유동성 가드가 그대로 앞에서 막는다.
    실주문은 `--source live`(실시간 시세)에서만 나간다 — 샘플 데이터로는 주문하지 않는다.

  python3 kis-protina-curiox/runner.py portfolio
  python3 kis-protina-curiox/runner.py plan --symbol 445680
  python3 kis-protina-curiox/runner.py eval --save
  python3 kis-protina-curiox/runner.py send --source live        # 잠금 닫힘 → 종료코드 9
  python3 kis-protina-curiox/runner.py watch --source live       # 장중 자동 감시
  python3 kis-protina-curiox/runner.py watch --once --source live

종료코드는 README 표 참고.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import replace
from datetime import time as dtime
from pathlib import Path
from typing import Sequence

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from protina_curiox import feed as feed_mod, guards, kis, plan as planner, risk, signals, state as state_mod  # noqa: E402
from protina_curiox.config import (  # noqa: E402
    HARD_CAP_TOTAL_KRW,
    OBSERVE_ONLY_SYMBOLS,
    SYMBOLS,
    Config,
    ConfigError,
    load_config,
    symbol_name,
)
from protina_curiox.indicators import Bar, BarError, atr_series, ma_series  # noqa: E402
from protina_curiox.kis import KisClient, NoTransport  # noqa: E402

# 기본 오프라인 샘플은 저장소에 실제 파일이 있는 종목만 쓴다(새 3종목 샘플은 아직 없음 → NO_DATA 로
# 표시되고, 실데이터는 `--source live` 로 조회한다). 화이트리스트 자체는 SYMBOLS 5종목 전부다.
DEFAULT_PRICES = [str(_HERE / "sample" / f"{code}_20261210.json")
                  for code in SYMBOLS if (_HERE / "sample" / f"{code}_20261210.json").exists()]
DEFAULT_MARKET = str(_HERE / "sample" / "kosdaq_20261210.json")

SHADOW_NOTICE = "섀도/계획 전용 (주문 전송 미연결, DRY_RUN=true)"
LIVE_NOTICE = "실전 자동매매 (KIS_ENV=live · DRY_RUN=false · ALLOW_LIVE=true · 지정가 00)"
NO_CREDS_NOTICE = ("실전 잠금은 열렸지만 KIS 자격증명이 없습니다 — 주문 0건 "
                   "(KIS_APP_KEY·KIS_APP_SECRET·KIS_CANO)")
SOURCE_GUARD_NOTICE = "실주문은 실시간 데이터(--source live)에서만 가능합니다 — 주문 0건"

SESSION_START = dtime(9, 5)
SESSION_END = dtime(15, 20)


class SetupError(RuntimeError):
    """실행 준비 실패(자격증명·데이터 소스) — 주문 0건으로 멈춘다."""

    def __init__(self, message: str, code: int = guards.EXIT_CONFIG):
        super().__init__(message)
        self.message = message
        self.code = code


def run_mode(cfg: Config) -> str:
    """출력·JSON 에 실을 모드 이름."""
    return "live" if guards.live_gate(cfg).open else "shadow"


def mode_notice(cfg: Config) -> str:
    return LIVE_NOTICE if guards.live_gate(cfg).open else SHADOW_NOTICE


def print_mode(cfg: Config) -> None:
    print(f"[모드] {mode_notice(cfg)}")


# ---------------------------------------------------------------- 시간
def in_session(now=None) -> bool:
    """평일 09:05~15:20(KST) 안인가. 공휴일은 달력으로 알 수 없어 데이터·주문 가드가 막는다."""
    moment = now or kis.now_kst()
    if moment.weekday() >= 5:
        return False
    return SESSION_START <= moment.timetz().replace(tzinfo=None) <= SESSION_END


# ---------------------------------------------------------------- 입력
def load_bars(path: str) -> tuple[str, list[Bar]]:
    return feed_mod.load_bars_file(path)


def build_feed(cfg: Config, args, *, client: KisClient | None = None):
    """데이터 소스 선택 — `--source live` 면 KIS 조회(읽기 전용), 아니면 로컬 sample."""
    source = getattr(args, "source", "sample")
    if source == "live":
        if client is None or client.transport is None:
            creds = kis.Credentials.from_env()
            if not creds.complete:
                raise SetupError(
                    "실시간 조회에는 KIS 자격증명이 필요합니다: "
                    f"{creds.describe_missing()} (.env 또는 환경변수)"
                )
            transport = kis.build_transport(cfg, creds, state_dir=cfg.state_dir)
            client = kis.build_client(cfg, creds, transport=transport)
        if getattr(args, "as_of", None):
            print("[안내] --as-of 는 실시간 모드에서 무시합니다(오늘 기준 조회).")
        return feed_mod.LiveFeed(client, cfg, sessions=getattr(args, "sessions", 200) or 200)
    return feed_mod.SampleFeed(list(args.prices), args.market, as_of=args.as_of)


def load_sources(cfg: Config, args, feed_obj=None) -> tuple[dict[str, list[Bar]], list[Bar]]:
    feed_obj = feed_obj or build_feed(cfg, args)
    return feed_obj.load(cfg)


def exposure_of(cfg: Config, prices: dict[str, list[Bar]]) -> tuple[dict[str, float], float]:
    """보유 평가액(종목별)과 합계. 최근 종가가 없으면 평균단가로 평가한다."""
    store = state_mod.Store(cfg.state_dir)
    per: dict[str, float] = {}
    for code, position in store.load_positions(cfg.symbols).items():
        bars = prices.get(code) or []
        mark = bars[-1].close if bars else position.avg_price
        per[code] = position.qty * mark
    return per, sum(per.values())


def _evaluate_entry(code: str, bars: Sequence[Bar], market: Sequence[Bar], cfg: Config,
                    *, allow_breakout: bool, day: str) -> signals.EntryDecision:
    """원래 판정은 계산하고, 섀도 관찰 종목의 진입 신호만 관찰 상태로 바꾼다."""
    decision = signals.evaluate_entry(bars, market, cfg, allow_breakout=allow_breakout, day=day)
    decision.reasons.setdefault("symbol", code)
    if code in OBSERVE_ONLY_SYMBOLS and decision.enter:
        return replace(decision, status="OBSERVE_ONLY",
                       reasons={**decision.reasons, "original_status": decision.status,
                                "original_kind": decision.kind})
    return decision


# ---------------------------------------------------------------- 출력
def _entry_label(code: str) -> str:
    """진입 출력에 쓰는 종목명과 관찰 전용 표시."""
    label = f"{symbol_name(code)}({code})"
    return f"{label} [섀도 관찰 전용]" if code in OBSERVE_ONLY_SYMBOLS else label


def _entry_status(decision: signals.EntryDecision) -> str:
    """관찰 상태에는 원래 진입 신호 종류도 표시한다."""
    if decision.status == "OBSERVE_ONLY":
        return f"{decision.status} ({decision.kind})"
    return decision.status


def print_plan(cfg: Config, decision, entry_plan, *, budget: float | None = None) -> None:
    snap = decision.snapshot
    code = entry_plan.symbol if entry_plan else (decision.reasons.get("symbol") or "")
    label = _entry_label(code)
    if snap is None:
        print(f"=== {label} 진입 계획 — {decision.status} ===")
    else:
        print(f"=== {label} 진입 계획 — 기준일 {snap.date} ===")
        print(f"종가 {snap.close:,.0f}원 · MA5 {snap.ma5:,.0f} · MA20 {snap.ma20:,.0f} · "
              f"MA60 {snap.ma60:,.0f} (이격 {snap.gap_ma20_pct:+.2f}%)")
        print(f"ATR14 {snap.atr14:,.0f} ({snap.atr14_pct:.2f}%) · RSI14 {snap.rsi14:.1f} · "
              f"20일 평균 거래대금 {snap.avg_turnover_20 / 1e8:,.1f}억")
    market = decision.market
    if not cfg.entry.require_market_filter:
        print("시장 필터: 끔(A안) — 아래 판정은 시장 필터 없이 계산한 값입니다")
    elif market:
        print(f"시장 필터 {market.index_symbol}: {market.note} → {'통과' if market.ok else '차단'}")
    print(f"판정: {decision.status} ({decision.kind or '-'})")
    if decision.status == "OBSERVE_ONLY":
        print("계획 없음 — 섀도 관찰 전용 종목입니다.")
        return
    if not decision.enter or entry_plan is None:
        print("계획 없음 — 오늘은 진입 조건이 아닙니다(신호 대기).")
        return
    print()
    for tranche in entry_plan.tranches:
        print(f"  {tranche.label:<20} {tranche.limit_price:>8,}원 × {tranche.qty:>3}주 = "
              f"{tranche.amount:>10,}원")
        print(f"    └ {tranche.trigger}")
    print(f"  합계 {entry_plan.total_qty}주 / {entry_plan.total_amount:,}원 "
          f"(평균 {entry_plan.avg_price:,}원) — 이번 예산 {budget:,.0f}원" if budget
          else f"  합계 {entry_plan.total_qty}주 / {entry_plan.total_amount:,}원")
    print(f"  손절 {entry_plan.stop_price:,}원 ({-entry_plan.stop_pct:.1f}%) · "
          f"1R {entry_plan.r_unit:,}원 · 최대손실 {entry_plan.max_loss_krw:,}원")
    print(f"  +1R 본절 {entry_plan.breakeven_price:,}원 · +2R 절반익절 {entry_plan.take_profit_price:,}원")
    for note in entry_plan.notes:
        print(f"  · {note}")


def print_portfolio(cfg: Config, decisions: dict, positions: dict, exposure: dict,
                    total_exposure: float) -> None:
    print(f"=== {len(cfg.symbols)}종목 현황 — {cfg.cap_mode} 모드 (종목당 상한 {cfg.effective_per_symbol_cap:,.0f}원 / "
          f"합산 상한 {cfg.effective_total_cap:,.0f}원) ===")
    for code in cfg.symbols:
        decision = decisions.get(code)
        position = positions.get(code)
        snap = decision.snapshot if decision else None
        price = f"{snap.close:,.0f}원" if snap else "-"
        gap = f"{snap.gap_ma20_pct:+.1f}%" if snap else "-"
        atr = f"{snap.atr14_pct:.1f}%" if snap else "-"
        status = _entry_status(decision) if decision else "NO_DATA"
        qty = f"{position.qty}주" if position else "0주"
        print(f"- {_entry_label(code)} 종가 {price} · MA20이격 {gap} · ATR14 {atr} · "
              f"신호 {status} · 보유 {qty} · 평가 {exposure.get(code, 0):,.0f}원")
    room = max(0.0, cfg.effective_total_cap - total_exposure)
    print(f"합산 노출 {total_exposure:,.0f}원 / 상한 {cfg.effective_total_cap:,.0f}원 "
          f"(여유 {room:,.0f}원)")


def print_position(cfg: Config, code: str, position, bars: list[Bar]) -> None:
    if position is None:
        print(f"{symbol_name(code)}({code}): 보유 없음")
        return
    last = bars[-1] if bars else None
    print(f"{symbol_name(code)}({code}): {position.entry_date} 진입 {position.qty}주 "
          f"평균 {position.avg_price:,.0f}원 · 손절 {position.stop_price:,.0f}원 "
          f"({position.stop_distance_pct:+.1f}%) · {position.days_held}일")
    if last:
        print(f"   평가 {last.close:,.0f}원 → {position.r_multiple(last.close):+.2f}R "
              f"({(last.close / position.avg_price - 1) * 100:+.2f}%)")
    if position.pending_exit:
        print(f"   예약 청산: {position.pending_exit} (다음 거래일 시가)")


# ---------------------------------------------------------------- 주문 실행(공용)
def _live_transport(cfg: Config, creds: kis.Credentials):
    """잠금이 열렸을 때만 HttpTransport. 자격증명이 없으면 None(주문 0건)."""
    if not creds.complete:
        return None
    return kis.build_transport(cfg, creds, state_dir=cfg.state_dir)


def _quote_guards(cfg: Config, decision, entry_plan, quote: kis.Quote) -> None:
    """실주문 직전 시세 대조 — 갭 취소·슬리피지·스프레드. 하나라도 어긋나면 주문하지 않는다."""
    if quote.ask1 <= 0 or quote.bid1 <= 0 or quote.bid1 > quote.ask1:
        raise guards.PlanInvalid(
            f"최우선 호가가 비어 있거나 역전되어 진입 주문을 하지 않습니다"
            f"(매수 {quote.bid1:,}원 / 매도 {quote.ask1:,}원)."
        )
    guards.check_gap(decision.signal_close, quote.last,
                     up_pct=cfg.entry.gap_up_cancel_pct,
                     down_pct=cfg.entry.gap_down_cancel_pct)
    tick = planner.tick_size(max(1, entry_plan.tranches[0].limit_price))
    allowed_spread = tick * cfg.orders.max_spread_ticks
    if quote.spread > allowed_spread:
        raise guards.PlanInvalid(
            f"스프레드 {quote.spread:,}원 > {cfg.orders.max_spread_ticks}틱({allowed_spread:,}원) "
            f"— 호가가 얇아 주문하지 않습니다({quote.bid1:,}/{quote.ask1:,})."
        )


def _tranches_of(entry_plan) -> list[dict]:
    """계획의 분할 내역을 포지션 파일에 남길 dict 목록으로."""
    out: list[dict] = []
    for tranche in entry_plan.tranches:
        if hasattr(tranche, "to_dict"):
            out.append(tranche.to_dict())
        else:
            out.append({"label": getattr(tranche, "label", ""),
                        "limit_price": getattr(tranche, "limit_price", 0),
                        "qty": getattr(tranche, "qty", 0),
                        "amount": getattr(tranche, "amount", 0)})
    return out


def _position_from_fills(cfg: Config, day: str, code: str, decision, entry_plan,
                         fills: Sequence[dict]):
    """체결(접수)된 분할 건들 → Position.

    평균단가는 **실제로 나간 건들의 금액/수량**으로 계산한다(1차만 체결되면 1차 가격이 평단가다).
    손절가는 화면에 보여 준 계획 값 그대로 쓰고, 1R 은 그 평단가에서 손절가까지의 거리로 둔다.
    """
    qty = int(sum(int(f.get("qty") or 0) for f in fills))
    amount = float(sum(float(f.get("amount") or 0) for f in fills))
    if qty <= 0 or amount <= 0:
        raise ValueError("체결 내역이 비어 있습니다 — 포지션을 만들 수 없습니다.")
    avg_price = amount / qty
    plan_qty = int(getattr(entry_plan, "total_qty", 0) or 0)
    plan_amount = float(getattr(entry_plan, "total_amount", 0.0) or 0.0)
    plan_avg = float(getattr(entry_plan, "avg_price", 0.0) or 0.0)
    if plan_avg > 0 and qty == plan_qty and plan_amount > 0 and abs(amount - plan_amount) < 1:
        avg_price = plan_avg            # 전 분할 체결 — 계획서에 보여 준 평균단가를 그대로
    tranches = _tranches_of(entry_plan)
    plan_stop = float(getattr(entry_plan, "stop_price", 0.0) or 0.0)
    if 0 < plan_stop < avg_price:
        distance = (avg_price - plan_stop) / avg_price
        return risk.Position(symbol=code, entry_date=day, qty=qty, avg_price=avg_price,
                             initial_stop_pct=distance, stop_price=plan_stop,
                             r_unit=avg_price * distance, highest_close=avg_price,
                             tranches=tranches, last_date=day)
    snapshot = getattr(decision, "snapshot", None)
    atr14 = float(getattr(snapshot, "atr14", 0.0) or 0.0)
    return risk.new_position(symbol=code, entry_date=day, entry_price=avg_price, qty=qty,
                             atr14=atr14, cfg=cfg, tranches=tranches)


def _is_partial_of(existing, day: str, code: str, entry_plan) -> bool:
    """오늘 이 계획의 앞 분할 건이 만든 포지션인가 — 그때만 이어 붙인다(남의 파일은 건드리지 않는다)."""
    return (str(existing.entry_date) == str(day) and str(existing.symbol) == str(code)
            and list(existing.tranches or []) == _tranches_of(entry_plan))


def _record_fills(cfg: Config, store: state_mod.Store, day: str, code: str, decision,
                  entry_plan, fills: Sequence[dict]):
    """[부분체결] 체결(접수)분을 **건마다** 포지션 파일에 원자적으로 누적 기록한다.

    매수 전송이 전부 끝난 뒤에만 파일을 쓰면, 1차가 접수되고 2차가 거절·미확인·가드 차단으로
    끝나는 순간 1차 체결분이 장부에서 사라진다. 그러면 `exposure_of` 가 0으로 보고 합산 상한을
    다시 열어 주고, 다음 실행에서 같은 종목을 또 사며, 손절·추적·절반익절이 아예 돌지 않는다.
    그래서 전송 1건이 접수될 때마다 이 함수로 장부를 갱신한다(dry_run 에서는 아무것도 쓰지 않는다).

    반환: 기록한 Position(덮어쓰지 않고 경고만 한 경우 기존 Position), 쓸 것이 없으면 None.
    """
    if not fills or not guards.live_gate(cfg).open:
        return None
    existing = store.load_position(code)
    if existing is not None and not _is_partial_of(existing, day, code, entry_plan):
        print(f"  [경고] {symbol_name(code)}({code}) 포지션 파일이 이미 있습니다"
              f"({existing.qty}주) — 덮어쓰지 않습니다. 수량·단가를 직접 대조하세요.")
        return existing
    position = _position_from_fills(cfg, day, code, decision, entry_plan, fills)
    if existing is not None:           # 같은 계획의 앞 분할 건이 만든 파일 — 수량·평단만 이어 붙인다
        position.actions = list(existing.actions)
        position.half_sold = bool(existing.half_sold)
        position.days_held = int(existing.days_held)
        position.last_date = str(existing.last_date or position.last_date)
        position.below_ma_days = int(existing.below_ma_days)
        position.pending_exit = existing.pending_exit
        position.highest_close = max(float(existing.highest_close), position.highest_close)
    store.save_position(position)
    verb = "갱신" if existing is not None else "저장"
    print(f"  포지션 {verb} {symbol_name(code)}({code}) {position.qty}주 "
          f"평균 {position.avg_price:,.0f}원 · 손절 {position.stop_price:,.0f}원 "
          f"({position.stop_distance_pct:+.1f}%) → {store.position_path(code).name}")
    return position


def _abort_send(store: state_mod.Store, lock, sent_qty: int, reason: str) -> None:
    """전송 도중 중단 — 이미 접수된 건이 있으면 락을 'partial'로 남긴다(같은 계획 재전송 금지).

    한 건도 안 나갔을 때만 락을 푼다. 나간 건이 있으면 남겨서 같은 종목의 다른 계획이
    같은 날 이어서 나가는 일을 막는다(장부 키 중복 검사와 별개의 두 번째 층).
    """
    if sent_qty > 0:
        store.mark_lock(lock, "partial", reason)
    else:
        store.release_lock(lock)


def _send_buys(cfg: Config, store: state_mod.Store, day: str, client: KisClient,
               plans: Sequence[tuple], total_exposure: float, feed_obj) -> int:
    """계획 목록을 분할 주문으로 전송한다. 락·중복·상한·시세 가드를 모두 통과해야 나간다."""
    daily = store.daily_totals(day)
    guards.check_daily_count(cfg, today_count=daily.count,
                             adding=sum(len(p.tranches) for _c, _d, p in plans))
    guards.check_cap(daily.amount_krw + sum(p.total_amount for _c, _d, p in plans),
                     cap_krw=cfg.effective_total_cap, what="당일 누적 주문금액",
                     hard_cap=HARD_CAP_TOTAL_KRW)
    sent_total = 0.0
    # total_exposure 는 **모든 계획**이 반영된 값이다. 주문 1건의 합산 확인에는
    # "이미 보낸 계획 + 보유"만 넣어야 한다(아니면 같은 계획을 두 번 세어 정상 주문을 막는다).
    committed = max(0.0, float(total_exposure) - sum(p.total_amount for _c, _d, p in plans))
    for code, decision, entry_plan in plans:
        key = f"{code}-{entry_plan.signal_date}-{entry_plan.total_qty}"
        if store.has_order_key(day, key):
            print(f"  {symbol_name(code)}({code}): 오늘 같은 계획({key})이 이미 전송됐습니다 — 건너뜀.")
            continue
        quote = feed_obj.quote(code)
        _quote_guards(cfg, decision, entry_plan, quote)
        lock = store.acquire_lock(day, f"send-{code}",
                                  note=f"{code} 분할매수 {entry_plan.total_qty}주")
        sent_qty = 0
        sent_fills: list[dict] = []
        try:
            for tranche in entry_plan.tranches:
                guards.check_slippage(decision.signal_close, tranche.limit_price,
                                      max_pct=cfg.orders.max_slippage_pct)
                guards.check_liquidity_order(tranche.amount,
                                             avg_turnover_krw=decision.snapshot.avg_turnover_20,
                                             share=cfg.entry.liquidity_order_share)
                try:
                    response = client.place_order(
                        symbol=code, side="buy", qty=tranche.qty,
                        price=tranche.limit_price, amount_krw=tranche.amount,
                        dry_run=False, used_total_krw=committed)
                except NoTransport:
                    store.record_order(day, {"key": key, "symbol": code, "label": tranche.label,
                                             "amount_krw": tranche.amount, "dry_run": True,
                                             "state": "blocked_no_transport"})
                    _abort_send(store, lock, sent_qty, "전송 어댑터 없음")
                    print("[차단] 전송 어댑터가 없습니다 — 주문 0건. "
                          "KIS 자격증명과 실시간 데이터(--source live)를 확인하세요.")
                    return guards.EXIT_TRANSPORT_UNKNOWN
                odno = str((response or {}).get("output", {}).get("ODNO", ""))
                store.record_order(day, {"key": key, "symbol": code, "label": tranche.label,
                                         "side": "buy", "amount_krw": tranche.amount,
                                         "price_krw": tranche.limit_price, "qty": tranche.qty,
                                         "dry_run": False, "state": "sent", "odno": odno})
                sent_total += tranche.amount
                print(f"  전송 {symbol_name(code)}({code}) {tranche.label} "
                      f"{tranche.qty}주 @{tranche.limit_price:,}원")
                if (response or {}).get("dry_run"):   # dry-run 응답은 수량으로 세지 않는다
                    continue
                sent_qty += int(tranche.qty)
                sent_fills.append({"label": tranche.label, "limit_price": tranche.limit_price,
                                   "qty": int(tranche.qty), "amount": float(tranche.amount),
                                   "odno": odno})
                # [부분체결] 분할 1건이라도 접수되면 **즉시** 포지션 파일에 누적 기록한다.
                # 2차가 거절·미확인·가드 차단으로 끝나도 1차 체결분이 장부에서 사라지지 않게.
                try:
                    _record_fills(cfg, store, day, code, decision, entry_plan, sent_fills)
                except (OSError, ValueError) as exc:
                    store.mark_lock(lock, "partial", f"포지션 저장 실패: {exc}")
                    print(f"[오류] {symbol_name(code)}({code}) 주문 {sent_qty}주는 나갔지만 포지션 "
                          f"파일 저장에 실패했습니다: {exc} — state/ 를 직접 확인하세요.")
                    return guards.EXIT_CONFIG
            store.mark_lock(lock, "sent", f"{sent_qty}주")
            committed += entry_plan.total_amount      # 실제로 보낸 계획만 누적
        except kis.OrderRejected as exc:
            store.record_order(day, {"key": key, "symbol": code, "state": "rejected",
                                     "reason": str(exc)})
            _abort_send(store, lock, sent_qty, f"분할 {sent_qty}주만 접수된 뒤 거부: {exc}")
            carried = (f" — 이미 접수된 {sent_qty}주는 포지션 장부에 기록했습니다"
                       if sent_qty else "")
            print(f"[거부] {symbol_name(code)}({code}) {exc} — 남은 주문을 보내지 않습니다{carried}.")
            return exc.code
        except kis.KISError as exc:
            if exc.transport:
                store.record_order(day, {"key": key, "symbol": code, "state": "unknown",
                                         "reason": str(exc)})
                store.mark_lock(lock, "partial", str(exc))
                carried = (f" — 이미 접수된 {sent_qty}주는 포지션 장부에 기록해 두었습니다"
                           if sent_qty else "")
                print(f"[미확인] {symbol_name(code)}({code}) 전송 결과 미확인: {exc}{carried} — "
                      "락을 남기고 멈춥니다(다시 보내지 않습니다).")
                return guards.EXIT_TRANSPORT_UNKNOWN
            store.record_order(day, {"key": key, "symbol": code, "state": "rejected",
                                     "reason": str(exc)})
            _abort_send(store, lock, sent_qty, f"분할 {sent_qty}주만 접수된 뒤 거부: {exc}")
            print(f"[거부] {symbol_name(code)}({code}) {exc}")
            return guards.EXIT_PLAN_INVALID
        except guards.GuardBlocked as exc:
            _abort_send(store, lock, sent_qty, str(exc))
            if sent_qty:
                print(f"[차단] {symbol_name(code)}({code}) {exc} — 이미 접수된 {sent_qty}주는 "
                      "포지션 장부에 기록했습니다.")
            raise
        except Exception as exc:  # 결과 미확인 — 락을 남겨 다음 실행을 막는다
            store.mark_lock(lock, "partial", str(exc))
            raise
    print(f"완료 — 보낸 금액 {sent_total:,.0f}원")
    return guards.EXIT_OK


def _send_exit(cfg: Config, store: state_mod.Store, day: str, client: KisClient,
               code: str, position, *, qty: int, reason: str, quote: kis.Quote) -> int:
    """리스크 청산 1건. 종목당 하루 1회(락) — 같은 청산을 반복 전송하지 않는다."""
    if qty <= 0:
        return guards.EXIT_OK
    key = f"exit-{code}-{reason}-{day}"
    if store.has_order_key(day, key):
        print(f"  {symbol_name(code)}({code}): 오늘 {reason} 청산 주문이 이미 전송됐습니다 — 건너뜀.")
        return guards.EXIT_OK
    price = planner.round_to_tick(max(1, quote.bid1 or quote.last), "down")
    lock = store.acquire_lock(day, f"exit-{code}-{reason}", note=f"{code} 청산 {qty}주 ({reason})")
    try:
        response = client.place_order(symbol=code, side="sell", qty=qty, price=price,
                                      dry_run=False)
        store.record_order(day, {"key": key, "symbol": code, "side": "sell", "label": reason,
                                 "qty": qty, "price_krw": price,
                                 "amount_krw": qty * price, "dry_run": False, "state": "sent",
                                 "odno": str((response or {}).get("output", {}).get("ODNO", ""))})
        store.mark_lock(lock, "sent", f"{qty}주")
        # 손절·추세·시간 청산은 '전송됨'으로 표시해 같은 청산을 반복 전송하지 않는다.
        # 절반 익절은 남은 수량을 계속 관리해야 하므로 표시하지 않는다(당일 키로 중복만 막음).
        if reason != "take_profit":
            position.pending_exit = f"watch_{reason}_sent"
            store.save_position(position)
        print(f"  청산 전송 {symbol_name(code)}({code}) {reason} {qty}주 @{price:,}원 "
              f"(체결은 증권사 앱에서 확인)")
        return guards.EXIT_OK
    except kis.OrderRejected as exc:
        store.record_order(day, {"key": key, "symbol": code, "side": "sell",
                                 "state": "rejected", "reason": str(exc)})
        store.release_lock(lock)
        print(f"[거부] {symbol_name(code)}({code}) 청산 {exc}")
        return exc.code
    except kis.KISError as exc:
        if exc.transport:
            store.record_order(day, {"key": key, "symbol": code, "side": "sell",
                                     "state": "unknown", "reason": str(exc)})
            store.mark_lock(lock, "partial", str(exc))
            print(f"[미확인] {symbol_name(code)}({code}) 청산 전송 결과 미확인: {exc}")
            return guards.EXIT_TRANSPORT_UNKNOWN
        store.record_order(day, {"key": key, "symbol": code, "side": "sell",
                                 "state": "rejected", "reason": str(exc)})
        store.release_lock(lock)
        print(f"[거부] {symbol_name(code)}({code}) 청산 {exc}")
        return guards.EXIT_PLAN_INVALID
    except guards.GuardBlocked:
        store.release_lock(lock)
        raise


# ---------------------------------------------------------------- 명령
def cmd_plan(cfg: Config, args) -> int:
    print_mode(cfg)
    prices, market = load_sources(cfg, args)
    if cfg.entry.require_market_filter and not market:
        print("[안내] 지수 파일이 없으면 시장 필터를 켤 수 없습니다(--no-market-filter).", file=sys.stderr)
        return guards.EXIT_CONFIG
    exposure, total_exposure = exposure_of(cfg, prices)
    worst = guards.EXIT_OK
    day = getattr(args, "day", None) or state_mod.today_kst()
    targets = [args.symbol] if getattr(args, "symbol", None) else list(cfg.symbols)
    for code in targets:
        guards.require_symbol(cfg, code)
        bars = prices.get(code)
        if not bars:
            if code in OBSERVE_ONLY_SYMBOLS:
                print(f"{_entry_label(code)}: NO_DATA")
            continue
        decision = _evaluate_entry(code, bars, market, cfg, allow_breakout=args.allow_breakout, day=day)
        budget = 0.0
        if code not in OBSERVE_ONLY_SYMBOLS:
            own = exposure.get(code, 0.0)
            budget = min(max(0.0, cfg.effective_per_symbol_cap - own),
                         guards.remaining_total_budget(cfg, total_exposure))
        entry_plan = None
        if decision.enter:
            entry_plan = planner.build_entry_plan(
                cfg, decision.snapshot, mode=args.mode, symbol=code,
                available_krw=budget, reference_price=decision.signal_close)
        print_plan(cfg, decision, entry_plan, budget=budget if entry_plan else None)
        if args.json:
            print(json.dumps({"mode": run_mode(cfg), "notice": mode_notice(cfg),
                              "decision": decision.to_dict(),
                              "plan": entry_plan.to_dict() if entry_plan else None,
                              "budget_krw": budget}, ensure_ascii=False, indent=2))
        if not decision.enter and worst == guards.EXIT_OK:
            worst = {"BLOCKED_MARKET": guards.EXIT_MARKET_FILTER,
                     "BLOCKED_LIQUIDITY": guards.EXIT_CAP_EXCEEDED,
                     "BLOCKED_OVERHEAT": guards.EXIT_PLAN_INVALID,
                     "BLOCKED_BLACKOUT": guards.EXIT_PLAN_INVALID,
                     "BLOCKED_SURGE": guards.EXIT_PLAN_INVALID}.get(decision.status, guards.EXIT_OK)
        print()
    return worst if args.strict else guards.EXIT_OK


def cmd_portfolio(cfg: Config, args) -> int:
    print_mode(cfg)
    prices, market = load_sources(cfg, args)
    day = getattr(args, "day", None) or state_mod.today_kst()
    decisions = {code: _evaluate_entry(code, prices[code], market, cfg,
                                       allow_breakout=args.allow_breakout, day=day)
                 for code in cfg.symbols if prices.get(code)}
    store = state_mod.Store(cfg.state_dir)
    positions = store.load_positions(cfg.symbols)
    exposure, total = exposure_of(cfg, prices)
    print_portfolio(cfg, decisions, positions, exposure, total)
    if positions:
        print()
        for code, position in positions.items():
            print_position(cfg, code, position, prices.get(code, []))
    return guards.EXIT_OK


def cmd_status(cfg: Config, args) -> int:
    print_mode(cfg)
    prices, _market = load_sources(cfg, args)
    store = state_mod.Store(cfg.state_dir)
    positions = store.load_positions(cfg.symbols)
    if not positions:
        print("보유 포지션 없음")
        return guards.EXIT_OK
    for code, position in positions.items():
        print_position(cfg, code, position, prices.get(code, []))
    exposure, total = exposure_of(cfg, prices)
    print(f"합산 노출 {total:,.0f}원 / 상한 {cfg.effective_total_cap:,.0f}원")
    return guards.EXIT_OK


def cmd_eval(cfg: Config, args) -> int:
    print_mode(cfg)
    prices, _market = load_sources(cfg, args)
    store = state_mod.Store(cfg.state_dir)
    for code in cfg.symbols:
        position = store.load_position(code)
        bars = prices.get(code) or []
        if position is None or not bars:
            continue
        ma20 = ma_series(bars, cfg.risk.trend_exit_ma)
        atr = atr_series(bars, 14)
        actions, updated = risk.evaluate_series(position, bars, ma20, atr, cfg)
        print(f"=== {symbol_name(code)}({code}) 상태머신 ===")
        for action in actions:
            price = f"{action.price:,.0f}원" if action.price else "-"
            print(f"{action.date} {action.kind:<12} {action.qty:>3}주 {price:>10} · {action.note}")
        if not actions:
            print("이번 구간에 발생한 액션이 없습니다(보유 유지).")
        if args.save:
            if updated.qty <= 0:
                store.clear_position(code)
                print(f"[저장] {code} 청산 완료 — 포지션 파일 삭제")
            else:
                store.save_position(updated)
                print(f"[저장] {store.position_path(code)}")
    if not args.save:
        print("[드라이런] 상태를 저장하지 않았습니다 — 저장하려면 --save")
    return guards.EXIT_OK


def cmd_send(cfg: Config, args) -> int:
    creds = kis.Credentials.from_env()
    transport = None
    if guards.live_gate(cfg).open:
        transport = _live_transport(cfg, creds)
    client = kis.build_client(cfg, creds, transport=transport)
    feed_obj = build_feed(cfg, args, client=client if args.source == "live" else None)
    prices, market = feed_obj.load(cfg)
    exposure, total_exposure = exposure_of(cfg, prices)
    store = state_mod.Store(cfg.state_dir)
    day = args.day or state_mod.today_kst()
    gate = guards.live_gate(cfg)
    targets = [code for code in cfg.symbols if prices.get(code) or code in OBSERVE_ONLY_SYMBOLS]
    if args.symbol:
        guards.require_symbol(cfg, args.symbol)
        targets = [args.symbol]
    print(f"=== 전송 준비 — {day} · 잠금 {gate.reason()} · "
          f"합산 노출 {total_exposure:,.0f}/{cfg.effective_total_cap:,.0f}원 ===")
    print_mode(cfg)

    plans: list[tuple[str, object, object]] = []
    for code in targets:
        if code not in OBSERVE_ONLY_SYMBOLS and store.load_position(code) is not None:
            # 1종목 1포지션 — 이미 보유 중이면 추가 매수 계획을 만들지 않는다(watch 와 같은 규칙).
            print(f"{symbol_name(code)}({code}): 이미 보유 중 — 추가 매수 없음(1종목 1포지션)")
            continue
        if code in OBSERVE_ONLY_SYMBOLS and not prices.get(code):
            print(f"{_entry_label(code)}: NO_DATA")
            continue
        decision = _evaluate_entry(code, prices[code], market, cfg, allow_breakout=args.allow_breakout, day=day)
        if not decision.enter:
            print(f"{_entry_label(code)}: {_entry_status(decision)} — 계획 없음")
            continue
        budget = min(max(0.0, cfg.effective_per_symbol_cap - exposure.get(code, 0.0)),
                     guards.remaining_total_budget(cfg, total_exposure))
        entry_plan = planner.build_entry_plan(cfg, decision.snapshot, mode=args.mode, symbol=code,
                                              available_krw=budget,
                                              reference_price=decision.signal_close)
        guards.require_caps(cfg, symbol=code, plan_amount_krw=entry_plan.total_amount,
                            used_total_krw=total_exposure)
        total_exposure += entry_plan.total_amount      # 다음 종목은 이 금액을 빼고 본다
        print_plan(cfg, decision, entry_plan, budget=budget)
        plans.append((code, decision, entry_plan))

    if not plans:
        print("오늘 계획이 없습니다(주문 0건).")
        return guards.EXIT_OK

    if not gate.open:
        for code, _decision, entry_plan in plans:
            for tranche in entry_plan.tranches:
                payload = client.place_order(symbol=code, side="buy", qty=tranche.qty,
                                             price=tranche.limit_price, amount_krw=tranche.amount,
                                             dry_run=True)
                payload["mode"] = run_mode(cfg)
                payload["notice"] = mode_notice(cfg)
                print(f"  payload {payload['tr_id']} {payload['body']}")
        print("[차단] 실주문 경로로 들어가지 않았습니다(주문 0건). "
              "KIS_ENV=live · DRY_RUN=false · ALLOW_LIVE=true 를 모두 갖춰야 전송합니다.")
        return guards.EXIT_LIVE_BLOCKED

    # ---- 실주문 경로: 잠금은 열렸다. 데이터가 실시간인지·자격증명이 있는지 먼저 본다.
    if args.source != "live":
        print(f"[차단] {SOURCE_GUARD_NOTICE} (--source {args.source} 는 계획/샘플 데이터)")
        return guards.EXIT_QUOTE_FAILED
    if transport is None:
        for code, _decision, entry_plan in plans:
            for tranche in entry_plan.tranches:
                payload = client.place_order(symbol=code, side="buy", qty=tranche.qty,
                                             price=tranche.limit_price, amount_krw=tranche.amount,
                                             dry_run=True)
                print(f"  payload {payload['tr_id']} {payload['body']}")
        print(f"[차단] {NO_CREDS_NOTICE}")
        return guards.EXIT_TRANSPORT_UNKNOWN
    # send 경로에는 watch 루프의 세션 검사가 따로 없다 — 실주문 직전에 장 시간(평일 09:05~15:20)을
    # 다시 확인해 주말·장외 주문 시도를 막는다.
    moment = kis.now_kst()
    if not in_session(moment):
        print(f"[차단] 장 시간(평일 09:05~15:20 KST)이 아닙니다({moment:%Y-%m-%d %H:%M}) — "
              "실주문을 보내지 않습니다(주문 0건).")
        return guards.EXIT_OUTSIDE_SESSION
    return _send_buys(cfg, store, day, client, plans, total_exposure, feed_obj)


# ---------------------------------------------------------------- 장중 자동 감시
def _advance_risk(cfg: Config, position, bars: list[Bar]):
    """확정 일봉으로 손절·본절·추적·절반익절·추세/시간청산 상태를 전진시킨다."""
    ma20 = ma_series(bars, cfg.risk.trend_exit_ma)
    atr = atr_series(bars, 14)
    return risk.evaluate_series(position, bars, ma20, atr, cfg)


# 확정 일봉 상태머신이 '수량 0'으로 끝내는 액션 → 실매도 사유.
_CLOSING_KINDS = {"stop": "stop", "gap_stop": "stop",
                  "trend_exit": "trend_exit", "time_exit": "time_exit"}


def _closing_action(actions) -> object | None:
    """수량을 0으로 만든 마지막 액션(손절·갭손절·예약청산 시가체결)."""
    for action in reversed(list(actions)):
        if action.kind in _CLOSING_KINDS and action.qty > 0:
            return action
    return None


def watch_once(cfg: Config, args, feed_obj, *, client: KisClient, now=None) -> int:
    """감시 1주기 — 보유 종목은 청산/리스크, 미보유 종목은 진입 신호를 본다."""
    moment = now or kis.now_kst()
    gate = guards.live_gate(cfg)
    day = args.day or state_mod.today_kst()
    store = state_mod.Store(cfg.state_dir)
    print(f"=== 감시 {moment:%Y-%m-%d %H:%M:%S} · 잠금 {gate.reason()} · source={args.source} ===")
    if hasattr(feed_obj, "refresh"):
        feed_obj.refresh()                 # 시세는 주기마다 다시 읽는다(봉은 하루 1회)
    prices, market = feed_obj.load(cfg)
    positions = store.load_positions(cfg.symbols)
    live = gate.open and transport_ready(client, cfg) and args.source == "live"
    worst = guards.EXIT_OK

    # 1) 보유 종목 — 확정 봉으로 상태 전진 + 장중 손절·예약 청산
    for code in cfg.symbols:
        position = positions.get(code)
        bars = prices.get(code) or []
        if position is None or not bars:
            continue
        if str(position.pending_exit or "").startswith("watch_"):
            # 이미 청산 주문을 보낸 포지션이면 상태머신을 더 돌리지 않는다(봉이 들어와도
            # 'watch_...' 을 다음 날 시가 청산 예약으로 오해하면 안 된다).
            print(f"{symbol_name(code)}({code}): 청산 주문 전송됨({position.pending_exit}) — "
                  "체결 확인 후 `eval --save` 로 정리합니다.")
            continue
        actions, advanced = _advance_risk(cfg, position, bars)
        closed = advanced.qty <= 0
        # [높음 3] 상태머신이 수량을 줄였어도(절반익절) 주문 성공 전에는 장부에 반영하지 않는다.
        # 거부된 주문을 '판 것'으로 장부가 기억하면 다시는 그 수량을 팔지 못한다.
        # 막힌 전량청산은 봉 진행(last_date·days_held)도 확정하지 않는다 — 그래야 다음 주기에
        # 같은 손절 신호가 다시 나오고, 시세·전송 실패로 청산을 놓치는 일이 없다.
        if closed:
            carry = replace(advanced, qty=int(position.qty),
                            half_sold=bool(position.half_sold),
                            last_date=str(position.last_date),
                            days_held=int(position.days_held))
        elif advanced.qty < position.qty:
            carry = replace(advanced, qty=int(position.qty),
                            half_sold=bool(position.half_sold))
        else:
            carry = advanced
        position = carry
        store.save_position(position)          # 손절가·추적·거래일만 먼저 저장
        try:
            quote = feed_obj.quote(code)
        except (guards.GuardBlocked, kis.KISError) as exc:
            print(f"[오류] {symbol_name(code)}({code}) 시세 조회 실패: {exc} — 이 종목만 건너뜁니다.")
            if worst == guards.EXIT_OK:
                worst = getattr(exc, "code", guards.EXIT_QUOTE_FAILED)
            continue
        reason, qty = None, 0
        if closed:
            # [치명 2] 일봉 손절·예약청산도 **실매도 주문**으로 나간다. 주문 없이 파일만 지우면
            # 장부상으로는 팔렸는데 증권사에는 그대로 남아 다음 사이클에 다시 사는 일이 생긴다.
            action = _closing_action(actions)
            reason = _CLOSING_KINDS.get(action.kind, "stop") if action else "stop"
            qty = int(position.qty)
        elif quote.last <= position.stop_price:
            reason, qty = "stop", int(position.qty)
        elif position.pending_exit in ("trend_exit", "time_exit"):
            reason, qty = position.pending_exit, int(position.qty)
        else:
            for action in actions:
                if action.kind == "take_profit" and advanced.qty < position.qty:
                    reason, qty = "take_profit", int(position.qty - advanced.qty)
                    break
        if reason is None or qty <= 0:
            print(f"{symbol_name(code)}({code}): 보유 {position.qty}주 · 현재 {quote.last:,}원 · "
                  f"손절 {position.stop_price:,.0f}원 — 유지")
            continue
        print(f"{symbol_name(code)}({code}): 청산 신호 {reason} {qty}주 "
              f"(현재 {quote.last:,}원 / 손절 {position.stop_price:,.0f}원)")
        if not live:
            print("  잠금 닫힘 또는 실시간 아님 — 주문 0건(계획만 표시).")
            worst = guards.EXIT_LIVE_BLOCKED if worst == guards.EXIT_OK else worst
            continue
        try:
            code_result = _send_exit(cfg, store, day, client, code, position, qty=qty,
                                     reason=reason, quote=quote)
        except (guards.GuardBlocked, kis.KISError) as exc:
            # [중간 9] 한 종목의 락 점유 실패(이미 전송됨)·미확인 예외가 감시 전체를 멈추지 않게 한다.
            print(f"[오류] {symbol_name(code)}({code}) 청산 전송 건너뜀: {getattr(exc, 'message', exc)}")
            if worst == guards.EXIT_OK:
                worst = getattr(exc, "code", guards.EXIT_PLAN_INVALID)
            continue
        if code_result == guards.EXIT_OK and reason == "take_profit":
            # [높음 3] 전송 성공 뒤에만 수량 감소·절반 매도 표시를 장부에 반영한다.
            store.save_position(replace(position, qty=max(0, position.qty - qty), half_sold=True))
        if code_result != guards.EXIT_OK and worst == guards.EXIT_OK:
            worst = code_result

    # 2) 미보유 종목의 진입 신호와 섀도 관찰 종목의 판정
    plans: list[tuple] = []
    exposure, total_exposure = exposure_of(cfg, prices)
    for code in cfg.symbols:
        if code not in OBSERVE_ONLY_SYMBOLS and store.load_position(code) is not None:
            continue                       # 보유 중이면 추가 매수 없음(1종목 1포지션)
        bars = prices.get(code) or []
        if not bars:
            if code in OBSERVE_ONLY_SYMBOLS:
                print(f"{_entry_label(code)}: NO_DATA")
            continue
        decision = _evaluate_entry(code, bars, market, cfg, allow_breakout=args.allow_breakout, day=day)
        if not decision.enter:
            message = "계획 없음" if code in OBSERVE_ONLY_SYMBOLS else "신호 대기"
            print(f"{_entry_label(code)}: {_entry_status(decision)} — {message}")
            continue
        budget = min(max(0.0, cfg.effective_per_symbol_cap - exposure.get(code, 0.0)),
                     guards.remaining_total_budget(cfg, total_exposure))
        entry_plan = planner.build_entry_plan(cfg, decision.snapshot, mode=args.mode, symbol=code,
                                              available_krw=budget,
                                              reference_price=decision.signal_close)
        guards.require_caps(cfg, symbol=code, plan_amount_krw=entry_plan.total_amount,
                            used_total_krw=total_exposure)
        total_exposure += entry_plan.total_amount
        print_plan(cfg, decision, entry_plan, budget=budget)
        plans.append((code, decision, entry_plan))

    if not plans:
        return worst
    if not live:
        print(f"청산/진입 계획 {len(plans)}건 — 잠금 닫힘 또는 샘플 데이터: 주문 0건.")
        return guards.EXIT_LIVE_BLOCKED if worst == guards.EXIT_OK else worst
    code_result = _send_buys(cfg, store, day, client, plans, total_exposure, feed_obj)
    return code_result if worst == guards.EXIT_OK else worst


def transport_ready(client: KisClient, cfg: Config) -> bool:
    """실주문 가능한 클라이언트인가 — 전송 어댑터 + 잠금. (watch 판정용)"""
    return client.transport is not None and guards.live_gate(cfg).open


def cmd_watch(cfg: Config, args) -> int:
    print_mode(cfg)
    creds = kis.Credentials.from_env()
    transport = None
    if guards.live_gate(cfg).open:
        transport = _live_transport(cfg, creds)
        if transport is None:
            print(f"[안내] {NO_CREDS_NOTICE} — 감시만 하고 주문은 보내지 않습니다.")
    client = kis.build_client(cfg, creds, transport=transport)
    if guards.live_gate(cfg).open and args.source != "live":
        print(f"[안내] {SOURCE_GUARD_NOTICE} — 감시만 합니다.")
    feed_obj = build_feed(cfg, args, client=client)

    interval = max(10, int(args.interval))
    limit = int(args.iterations or 0)
    cycles = 0
    last_code = guards.EXIT_OK
    while True:
        moment = kis.now_kst()
        if not args.force and not in_session(moment):
            if moment.timetz().replace(tzinfo=None) > SESSION_END:
                print(f"[종료] {moment:%H:%M} 장 마감(15:20) 이후 — 감시를 끝냅니다.")
                return last_code if args.once else guards.EXIT_OK
            wait = min(interval, 300)
            print(f"[대기] {moment:%H:%M} 장중(09:05~15:20) 아님 — {wait}초 후 재확인")
            if args.once:
                return guards.EXIT_OK
            time.sleep(wait)
            continue
        cycles += 1
        try:
            result = watch_once(cfg, args, feed_obj, client=client, now=moment)
            if result != guards.EXIT_OK:
                last_code = result
        except guards.GuardBlocked as exc:
            print(f"[차단] {exc.message}")
            last_code = exc.code
        except (kis.KISError, BarError) as exc:
            print(f"[오류] {exc}")
            last_code = guards.EXIT_QUOTE_FAILED
        if args.once or (limit and cycles >= limit):
            return last_code if args.once else guards.EXIT_OK
        try:
            time.sleep(interval)
        except KeyboardInterrupt:
            print("[종료] 사용자 중단(Ctrl+C)")
            return guards.EXIT_OK


# ---------------------------------------------------------------- 실전 CLI 가드
LIVE_BLOCKED_FLAGS = (("no_market_filter", "--no-market-filter"),
                      ("allow_breakout", "--allow-breakout"))


def live_intent(cfg: Config) -> bool:
    """실전 의도인가 — `DRY_RUN=false`(잠금 일부만 충족) 또는 실주문 잠금이 열린 상태."""
    return cfg.dry_run is False or guards.live_gate(cfg).open


def enforce_live_cli_guards(cfg: Config, args, *, default_config: str | None = None) -> None:
    """[높음 4] 실전 모드에서 CLI 인자로 안전선을 우회하지 못하게 막는다.

    * `--day`    : 오늘(KST)만. 다른 날짜는 당일 락·장부를 비켜 가 중복 주문을 연다.
    * `--config` : 기본 `config.json` 만. 남의 state_dir·설정으로 갈아타지 못하게 한다.
    * `--no-market-filter`·`--allow-breakout` : 거부(설정 파일로만 바꾼다).
    * `--force`  : 거부. 장 시간(평일 09:05~15:20 KST) 밖 감시를 강제 실행해 주말·장외 주문
                   경로로 들어가는 것을 막는다.

    섀도/계획 실행(DRY_RUN=true, 잠금 닫힘)은 그대로 쓸 수 있다 — 재현·검증이 그 모드의 일이다.
    """
    if not live_intent(cfg):
        return
    if getattr(args, "force", False):
        raise ConfigError(
            "실전 모드에서는 --force 를 쓸 수 없습니다 — 평일 09:05~15:20(KST) 장 시간 밖에 "
            "감시를 강제 실행하면 주말·장외 주문 시도 경로가 열립니다."
        )
    today = state_mod.today_kst()
    day = getattr(args, "day", None)
    if day and str(day) != today:
        raise ConfigError(
            f"실전 모드에서는 --day 로 다른 날짜를 지정할 수 없습니다(오늘 {today}만): {day!r} — "
            "당일 락·장부를 비켜 가면 같은 주문이 두 번 나갈 수 있습니다."
        )
    given = getattr(args, "config", None)
    allowed = default_config or str(_HERE / "config.json")
    if given and Path(given).expanduser().resolve() != Path(allowed).expanduser().resolve():
        raise ConfigError(
            f"실전 모드에서는 --config 로 다른 설정 파일을 쓸 수 없습니다(기본 {allowed} 만): "
            f"{given!r} — state_dir·한도를 바꿔치기해 당일 락과 상한을 피할 수 있습니다."
        )
    for name, flag in LIVE_BLOCKED_FLAGS:
        if getattr(args, name, False):
            raise ConfigError(
                f"실전 모드에서는 {flag} 를 쓸 수 없습니다 — 시장 필터·돌파 진입은 config.json 으로만 바꿉니다."
            )


# ---------------------------------------------------------------- CLI
COMMANDS = ("plan", "portfolio", "status", "eval", "send", "watch")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kis-protina-curiox",
                                     description="코스닥 바이오 5종목 전용 계획기/실행기")
    parser.add_argument("--config", default=str(_HERE / "config.json"), help="config.json 경로")
    sub = parser.add_subparsers(dest="command")

    def common(p):
        p.add_argument("--prices", action="append", default=None,
                       help="일봉 JSON 경로(여러 번 지정 가능, 기본: sample 보유 종목)")
        p.add_argument("--market", default=DEFAULT_MARKET, help="코스닥 지수 일봉 JSON")
        p.add_argument("--source", default="sample", choices=["sample", "live"],
                       help="데이터 소스 — sample(기본, 오프라인) 또는 live(KIS 조회)")
        p.add_argument("--sessions", type=int, default=200, help="실시간 일봉 조회 목표 봉 수")
        p.add_argument("--as-of", default=None, help="이 날짜까지만 사용(YYYY-MM-DD, 샘플 전용)")
        p.add_argument("--mode", default="ladder", choices=["ladder", "confirm"])
        p.add_argument("--allow-breakout", action="store_true", help="20일 돌파 진입도 허용(기본 OFF)")
        p.add_argument("--no-market-filter", action="store_true", help="B안 시장 필터 끔")
        p.add_argument("--json", action="store_true", help="JSON 출력 추가")

    p_plan = sub.add_parser("plan", help="종목별 진입 계획")
    common(p_plan)
    p_plan.add_argument("--day", default=None, help="영업일(기본: KST 오늘)")
    p_plan.add_argument("--symbol", default=None, help="이 종목만")
    p_plan.add_argument("--strict", action="store_true", help="차단 시에도 종료코드 반환")
    p_plan.set_defaults(func=cmd_plan)

    p_port = sub.add_parser("portfolio", help="5종목 현황 한 화면")
    common(p_port)
    p_port.add_argument("--day", default=None, help="영업일(기본: KST 오늘)")
    p_port.set_defaults(func=cmd_portfolio)

    p_status = sub.add_parser("status", help="보유 상태")
    common(p_status)
    p_status.set_defaults(func=cmd_status)

    p_eval = sub.add_parser("eval", help="보유 상태머신 평가")
    common(p_eval)
    p_eval.add_argument("--save", action="store_true", help="결과를 state/position-*.json 에 저장")
    p_eval.set_defaults(func=cmd_eval)

    p_send = sub.add_parser("send", help="주문 payload 생성/전송(2중 잠금 필요)")
    common(p_send)
    p_send.add_argument("--symbol", default=None, help="이 종목만 전송")
    p_send.add_argument("--day", default=None, help="영업일(기본: KST 오늘)")
    p_send.set_defaults(func=cmd_send)

    p_watch = sub.add_parser("watch", help="장중 자동 감시(진입·청산) + 실주문")
    common(p_watch)
    p_watch.add_argument("--interval", type=int, default=60, help="주기 초(기본 60, 최소 10)")
    p_watch.add_argument("--iterations", type=int, default=0, help="주기 횟수(0=장 마감까지)")
    p_watch.add_argument("--once", action="store_true", help="1주기만 실행(수동 점검)")
    p_watch.add_argument("--force", action="store_true", help="장 시간 밖이어도 1주기 실행")
    p_watch.add_argument("--day", default=None, help="영업일(기본: KST 오늘)")
    p_watch.set_defaults(func=cmd_watch)
    return parser


def _with_default_command(argv: list[str]) -> list[str]:
    if any(token in COMMANDS for token in argv):
        return argv
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--config" and index + 1 < len(argv):
            index += 2
        elif token.startswith("--config="):
            index += 1
        else:
            break
    return argv[:index] + ["portfolio"] + argv[index:]


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    raw = list(argv if argv is not None else sys.argv[1:])
    args = parser.parse_args(_with_default_command(raw))
    if getattr(args, "prices", None) is None:
        args.prices = list(DEFAULT_PRICES)
    try:
        cfg = load_config(args.config if Path(args.config).exists() else None)
        enforce_live_cli_guards(cfg, args)
    except ConfigError as exc:
        print(f"[오류] {exc}", file=sys.stderr)
        return guards.EXIT_CONFIG
    if getattr(args, "no_market_filter", False):
        cfg.entry.require_market_filter = False
    try:
        return args.func(cfg, args)
    except SetupError as exc:
        print(f"[오류] {exc.message}", file=sys.stderr)
        return exc.code
    except guards.GuardBlocked as exc:
        print(f"[차단] {exc.message}", file=sys.stderr)
        return exc.code
    except kis.OrderRejected as exc:
        print(f"[거부] {exc}", file=sys.stderr)
        return exc.code
    except kis.KISError as exc:
        print(f"[오류] {exc}", file=sys.stderr)
        return guards.EXIT_TRANSPORT_UNKNOWN if exc.transport else guards.EXIT_QUOTE_FAILED
    except (BarError, NoTransport) as exc:
        print(f"[오류] {exc}", file=sys.stderr)
        return guards.EXIT_QUOTE_FAILED
    except SystemExit as exc:
        return int(exc.code or guards.EXIT_CONFIG)


if __name__ == "__main__":
    sys.exit(main())
