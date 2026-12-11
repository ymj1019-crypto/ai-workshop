#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kis-protina-curiox 실행기 — 프로티나(468530) + 큐리옥스바이오시스템즈(445680) 2종목 전용.

이 실행기는 **섀도/계획 전용 (주문 전송 미연결, DRY_RUN=true)** 이다.
기본 실행은 **계획만** 낸다(DRY_RUN=true, ALLOW_LIVE 미설정). KIS 를 호출하지 않고
로컬 일봉 JSON 만 읽으므로, 테스트와 기본 CLI 실행에서 실호출·실주문은 0회다.
전송 어댑터(HttpTransport)는 runner 가 주입하지 않으므로, 어떤 설정으로도 주문은 나가지 않고
종료코드 16 으로 멈춘다(2중 잠금이 열려 있지 않으면 종료코드 9).

  python3 kis-protina-curiox/runner.py portfolio            # 두 종목 한 화면
  python3 kis-protina-curiox/runner.py plan --symbol 445680
  python3 kis-protina-curiox/runner.py eval --save
  python3 kis-protina-curiox/runner.py send                 # 잠금 닫힘 → 종료코드 9

종료코드는 README 표 참고.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from protina_curiox import guards, plan as planner, risk, signals, state as state_mod  # noqa: E402
from protina_curiox.config import (  # noqa: E402
    HARD_CAP_TOTAL_KRW,
    SYMBOLS,
    Config,
    ConfigError,
    load_config,
    symbol_name,
)
from protina_curiox.indicators import Bar, BarError, atr_series, ma_series, snapshot  # noqa: E402
from protina_curiox.kis import KisClient, NoTransport  # noqa: E402

DEFAULT_PRICES = [str(_HERE / "sample" / f"{code}_20261210.json") for code in SYMBOLS]
DEFAULT_MARKET = str(_HERE / "sample" / "kosdaq_20261210.json")

SHADOW_NOTICE = "섀도/계획 전용 (주문 전송 미연결, DRY_RUN=true)"
UNWIRED_NOTICE = ("실주문 설정 감지 — 이 실행기는 전송 어댑터를 주입하지 않습니다 "
                  "(주문 전송 미연결, 주문 0건·종료코드 16)")


def run_mode(cfg: Config) -> str:
    """출력·JSON 에 실을 모드 이름. 기본은 shadow."""
    return "live-unwired" if guards.live_gate(cfg).open else "shadow"


def mode_notice(cfg: Config) -> str:
    """모드 문구 — 기본은 섀도/계획 전용, 잠금이 열렸다면 '전송 미연결' 경고."""
    return UNWIRED_NOTICE if guards.live_gate(cfg).open else SHADOW_NOTICE


def print_mode(cfg: Config) -> None:
    print(f"[모드] {mode_notice(cfg)}")


# ---------------------------------------------------------------- 입력
def load_bars(path: str) -> tuple[str, list[Bar]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "bars" not in data:
        raise SystemExit(f"[오류] 일봉 파일 형식 오류: {path}")
    bars = [Bar(date=str(r["date"]), open=float(r["open"]), high=float(r["high"]),
                low=float(r["low"]), close=float(r["close"]), volume=float(r.get("volume", 0)))
            for r in data["bars"]]
    return str(data.get("symbol", "")), bars


def _trim(bars: list[Bar], as_of: str | None) -> list[Bar]:
    return [b for b in bars if b.date <= as_of] if as_of else bars


def load_sources(args) -> tuple[dict[str, list[Bar]], list[Bar]]:
    prices: dict[str, list[Bar]] = {}
    for path in args.prices:
        code, bars = load_bars(path)
        if code not in SYMBOLS:
            raise SystemExit(f"[오류] 지원하지 않는 종목입니다: {code} ({path})")
        prices[code] = _trim(bars, args.as_of)
    market: list[Bar] = []
    if args.market:
        _sym, market = load_bars(args.market)
        market = _trim(market, args.as_of)
    return prices, market


def exposure_of(cfg: Config, prices: dict[str, list[Bar]]) -> tuple[dict[str, float], float]:
    """보유 평가액(종목별)과 합계. 최근 종가가 없으면 평균단가로 평가한다."""
    store = state_mod.Store(cfg.state_dir)
    per: dict[str, float] = {}
    for code, position in store.load_positions(cfg.symbols).items():
        bars = prices.get(code) or []
        mark = bars[-1].close if bars else position.avg_price
        per[code] = position.qty * mark
    return per, sum(per.values())


# ---------------------------------------------------------------- 출력
def print_plan(cfg: Config, decision, entry_plan, *, budget: float | None = None) -> None:
    snap = decision.snapshot
    code = entry_plan.symbol if entry_plan else (decision.reasons.get("symbol") or "")
    print(f"=== {symbol_name(code)}({code}) 진입 계획 — 기준일 {snap.date} ===")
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
    print(f"=== 2종목 현황 — {cfg.cap_mode} 모드 (종목당 상한 {cfg.effective_per_symbol_cap:,.0f}원 / "
          f"합산 상한 {cfg.effective_total_cap:,.0f}원) ===")
    for code in cfg.symbols:
        decision = decisions.get(code)
        position = positions.get(code)
        snap = decision.snapshot if decision else None
        price = f"{snap.close:,.0f}원" if snap else "-"
        gap = f"{snap.gap_ma20_pct:+.1f}%" if snap else "-"
        atr = f"{snap.atr14_pct:.1f}%" if snap else "-"
        status = decision.status if decision else "NO_DATA"
        qty = f"{position.qty}주" if position else "0주"
        print(f"- {symbol_name(code)}({code}) 종가 {price} · MA20이격 {gap} · ATR14 {atr} · "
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


# ---------------------------------------------------------------- 명령
def cmd_plan(cfg: Config, args) -> int:
    print_mode(cfg)
    prices, market = load_sources(args)
    if cfg.entry.require_market_filter and not market:
        print("[안내] 지수 파일이 없으면 시장 필터를 켤 수 없습니다(--no-market-filter).", file=sys.stderr)
        return guards.EXIT_CONFIG
    exposure, total_exposure = exposure_of(cfg, prices)
    positions = state_mod.Store(cfg.state_dir).load_positions(cfg.symbols)
    worst = guards.EXIT_OK
    targets = [args.symbol] if getattr(args, "symbol", None) else list(cfg.symbols)
    for code in targets:
        guards.require_symbol(cfg, code)
        bars = prices.get(code)
        if not bars:
            continue
        decision = signals.evaluate_entry(bars, market, cfg, allow_breakout=args.allow_breakout)
        decision.reasons.setdefault("symbol", code)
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
                     "BLOCKED_OVERHEAT": guards.EXIT_PLAN_INVALID}.get(decision.status, guards.EXIT_OK)
        print()
    _ = positions
    return worst if args.strict else guards.EXIT_OK


def cmd_portfolio(cfg: Config, args) -> int:
    print_mode(cfg)
    prices, market = load_sources(args)
    decisions = {code: signals.evaluate_entry(prices[code], market, cfg, allow_breakout=args.allow_breakout)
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
    prices, _market = load_sources(args)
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
    prices, _market = load_sources(args)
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
    prices, market = load_sources(args)
    exposure, total_exposure = exposure_of(cfg, prices)
    store = state_mod.Store(cfg.state_dir)
    day = args.day or state_mod.today_kst()
    gate = guards.live_gate(cfg)
    targets = [code for code in cfg.symbols if prices.get(code)]
    if args.symbol:
        guards.require_symbol(cfg, args.symbol)
        targets = [args.symbol]
    print(f"=== 전송 준비 — {day} · 잠금 {gate.reason()} · "
          f"합산 노출 {total_exposure:,.0f}/{cfg.effective_total_cap:,.0f}원 ===")
    print_mode(cfg)

    plans: list[tuple[str, object]] = []
    for code in targets:
        decision = signals.evaluate_entry(prices[code], market, cfg, allow_breakout=args.allow_breakout)
        if not decision.enter:
            print(f"{symbol_name(code)}({code}): {decision.status} — 계획 없음")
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
        plans.append((code, entry_plan))

    if not plans:
        print("오늘 계획이 없습니다(주문 0건).")
        return guards.EXIT_OK

    client = KisClient(cfg)
    if not gate.open:
        for code, entry_plan in plans:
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

    # ---- 실주문 경로
    daily = store.daily_totals(day)
    guards.check_daily_count(cfg, today_count=daily.count,
                             adding=sum(len(p.tranches) for _c, p in plans))
    guards.check_cap(daily.amount_krw + sum(p.total_amount for _c, p in plans),
                     cap_krw=cfg.effective_total_cap, what="당일 누적 주문금액",
                     hard_cap=HARD_CAP_TOTAL_KRW)
    sent_total = 0.0
    for code, entry_plan in plans:
        key = f"{code}-{entry_plan.signal_date}-{entry_plan.total_qty}"
        if store.has_order_key(day, key):
            raise guards.DuplicateBlocked(f"오늘 같은 계획({key})이 이미 전송됐습니다(종료코드 12).")
        lock = store.acquire_lock(day, f"send-{code}",
                                  note=f"{code} 분할매수 {entry_plan.total_qty}주")
        try:
            for tranche in entry_plan.tranches:
                try:
                    client.place_order(symbol=code, side="buy", qty=tranche.qty,
                                       price=tranche.limit_price, amount_krw=tranche.amount,
                                       dry_run=False, used_total_krw=total_exposure)
                except NoTransport:
                    store.record_order(day, {"key": key, "symbol": code, "label": tranche.label,
                                             "amount_krw": tranche.amount, "dry_run": True,
                                             "state": "blocked_no_transport"})
                    store.release_lock(lock)
                    print("[차단] 전송 어댑터가 없습니다 — 주문 0건. "
                          "집 PC 실행기에서 HttpTransport 를 주입해야 전송됩니다.")
                    return guards.EXIT_TRANSPORT_UNKNOWN
                store.record_order(day, {"key": key, "symbol": code, "label": tranche.label,
                                         "amount_krw": tranche.amount, "dry_run": False,
                                         "state": "sent"})
                sent_total += tranche.amount
                print(f"  전송 {code} {tranche.label} {tranche.qty}주 @{tranche.limit_price:,}원")
            store.mark_lock(lock, "sent", f"{entry_plan.total_qty}주")
        except guards.GuardBlocked:
            store.release_lock(lock)
            raise
        except Exception as exc:  # 결과 미확인 — 락을 남겨 다음 실행을 막는다
            store.mark_lock(lock, "partial", str(exc))
            raise
    print(f"완료 — 보낸 금액 {sent_total:,.0f}원")
    return guards.EXIT_OK


# ---------------------------------------------------------------- CLI
COMMANDS = ("plan", "portfolio", "status", "eval", "send")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kis-protina-curiox",
                                     description="프로티나·큐리옥스 2종목 전용 계획기")
    parser.add_argument("--config", default=str(_HERE / "config.json"), help="config.json 경로")
    sub = parser.add_subparsers(dest="command")

    def common(p):
        p.add_argument("--prices", action="append", default=None,
                       help="일봉 JSON 경로(여러 번 지정 가능, 기본: sample 2종목)")
        p.add_argument("--market", default=DEFAULT_MARKET, help="코스닥 지수 일봉 JSON")
        p.add_argument("--as-of", default=None, help="이 날짜까지만 사용(YYYY-MM-DD)")
        p.add_argument("--mode", default="ladder", choices=["ladder", "confirm"])
        p.add_argument("--allow-breakout", action="store_true", help="20일 돌파 진입도 허용(기본 OFF)")
        p.add_argument("--no-market-filter", action="store_true", help="B안 시장 필터 끔")
        p.add_argument("--json", action="store_true", help="JSON 출력 추가")

    p_plan = sub.add_parser("plan", help="종목별 진입 계획")
    common(p_plan)
    p_plan.add_argument("--symbol", default=None, help="이 종목만")
    p_plan.add_argument("--strict", action="store_true", help="차단 시에도 종료코드 반환")
    p_plan.set_defaults(func=cmd_plan)

    p_port = sub.add_parser("portfolio", help="2종목 현황 한 화면")
    common(p_port)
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
    except ConfigError as exc:
        print(f"[오류] {exc}", file=sys.stderr)
        return guards.EXIT_CONFIG
    if getattr(args, "no_market_filter", False):
        cfg.entry.require_market_filter = False
    try:
        return args.func(cfg, args)
    except guards.GuardBlocked as exc:
        print(f"[차단] {exc.message}", file=sys.stderr)
        return exc.code
    except (BarError, NoTransport) as exc:
        print(f"[오류] {exc}", file=sys.stderr)
        return guards.EXIT_QUOTE_FAILED
    except SystemExit as exc:
        return int(exc.code or guards.EXIT_CONFIG)


if __name__ == "__main__":
    sys.exit(main())
