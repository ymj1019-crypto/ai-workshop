#!/usr/bin/env python3
"""미국장 A 65/35 실행기 — 모의투자(VTS) 기본, 실전은 2중 잠금 + 100만 원 상한.

사용 예
  # 1) 오프라인 드라이런(주문 없음). 신호·목표비중·주문계획만 계산
  python runner.py --plan --prices sample/prices_20261204.json --nav 7500

  # 2) 모의계좌에서 일봉·잔고·총자산을 실제로 조회(주문 없음)
  python runner.py --plan --fetch

  # 3) 모의 주문 전송 — DRY_RUN=false 이고 KIS_ENV=paper 일 때만
  DRY_RUN=false python runner.py --send --fetch

  # 4) 실전 주문 전송 — 2중 잠금(ALLOW_LIVE=true) + 원화 상한 통과가 필요
  DRY_RUN=false ALLOW_LIVE=true python runner.py --send --fetch

  # 5) 체결 대사
  python runner.py --reconcile 20261208

안전장치
  - 기본값은 DRY_RUN=true. --send 는 DRY_RUN=false 를 요구한다(종료코드 3).
  - KIS_ENV=live 에서 --send 는 ALLOW_LIVE=true 가 함께 켜지지 않으면
    LiveTradingBlocked 로 즉시 중단(종료코드 9). ALLOW_LIVE 는 env 로만 켜진다.
  - 실전 매수 소요(매수대금+수수료) × 환율이 원화 상한(기본·절대 1,000,000원)을 넘으면
    주문을 한 건도 보내지 않고 중단한다(종료코드 10). 매도 포함 계획 전체가 멈춘다.
  - 주문구분은 지정가(00) 고정, 소수점 없음, 매도 먼저 → 매수.
  - 매도 주문이 1건이라도 거부되면 남은 매수 주문은 보내지 않는다(종료코드 4).
    매도 대금을 전제로 잡힌 매수 예산이 없어진 상태라, 보내면 현금을 넘는 매수가 나간다.
  - 잔고는 NASD/NYSE/AMEX 세 거래소를 합쳐 읽는다(SGOV 같은 다른 거래소 상장 ETF 누락 방지).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

from usdm import strategy
from usdm.config import load_config
from usdm.guard import LiveOrderLimitExceeded, check_live_buy_cap
from usdm.kis import KISClient, KISError, LiveTradingBlocked
from usdm.plan import plan_orders

ROOT = Path(__file__).resolve().parent
KST = dt.timezone(dt.timedelta(hours=9))

EXIT_DATA = 2        # 가격·NAV·신호일이 없어 계획을 못 만듬
EXIT_DRY_RUN = 3     # --send 인데 DRY_RUN=true
EXIT_SELL_FAILED = 4 # 매도 거부로 매수 중단
EXIT_LIVE_LOCK = 9   # 실전 잠금(ALLOW_LIVE 미설정/거짓)
EXIT_LIVE_CAP = 10   # 실전 매수 소요가 원화 상한 초과


def now_kst() -> dt.datetime:
    return dt.datetime.now(KST)


def load_prices_file(path: str) -> dict[str, list[tuple[str, float]]]:
    """{"SPY": [["2026-12-04", 728.08], ...], ...} 형식."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if "tickers" in raw:
        raw = raw["tickers"]
    return {tk: sorted((str(d), float(v)) for d, v in rows) for tk, rows in raw.items()}


def fetch_prices(cfg, client: KISClient, tickers: list[str], sessions: int) -> dict:
    quote_ex = cfg.raw.get("quote_exchange", {})
    out = {}
    for tk in tickers:
        excd = quote_ex.get(tk, "NAS")
        out[tk] = client.daily(excd, tk, sessions=sessions)
    return out


def last_prices(prices: dict, fallback: dict[str, float]) -> dict[str, float]:
    out = dict(fallback)
    for tk, series in prices.items():
        if series:
            out[tk] = series[-1][1]
    return out


def print_plan(res: dict, ctx: dict) -> None:
    print(f"\n=== 신호 {ctx['signal_date']} · {ctx['as_of']} 기준 ===")
    for tk, v in ctx["m12"].items():
        print(f"  M12 {tk:5s} {v*100:8.2f}%" if v is not None else f"  M12 {tk:5s}      n/a")
    print(f"  위험자산: {ctx['risk']}  ({ctx['reason']})")
    print(f"  목표(실행 티커): {', '.join(f'{k} {v*100:.1f}%' for k, v in ctx['targets_raw'].items())}")
    print(f"  밴드 적용 후:    {', '.join(f'{k} {v*100:.1f}%' for k, v in ctx['banded'].items())}")
    print(f"  NAV ${res['nav']:,.2f} · 현금 ${res['cash_before']:,.2f}")
    if res["orders"]:
        print("  주문(매도 먼저):")
        for o in res["orders"]:
            print(f"   {o.side:4s} {o.ticker:5s} {o.qty:4d}주  지정가 ${o.limit_price:,.2f}"
                  f"  ≈${o.est_amount:,.2f}  수수료 ${o.est_fee:,.2f}  [{o.exchange}·{o.ord_dvsn}]"
                  f"  (티켓 {o.ticket})")
    else:
        print("  주문 없음(밴드 안 또는 차이 미미)")
    print(f"  예상 매도대금 ${res['sell_proceeds']:,.2f} · 매수금액 ${res['buy_spend']:,.2f}"
          f" · 비용 ${res['est_fees']:,.2f} · 주문후 현금 ${res['cash_after']:,.2f}")
    print(f"  사후 비중(체결 가정): {res['projected_weights']}")


def send_orders(client, orders, *, out=print) -> list[dict]:
    """매도 → 매수 순서로 전송하고 1건씩 기록한다.

    매도가 한 건이라도 거부되면 그 뒤의 매수는 보내지 않는다. 계획의 매수 예산은
    매도 정산대금을 포함해 잡히므로, 매도가 실패한 채 매수를 보내면 현금 범위를 넘는
    주문이 나가고 의도한 비중과 반대 방향의 포지션이 남는다. 매도 실패 시 남은 매수는
    'skipped' 로 기록만 하고, 사람이 --reconcile 로 매도 상태를 확인한 뒤 다시 계획한다.
    """
    sent: list[dict] = []
    sell_failed = False
    for o in orders:
        if o.side == "buy" and sell_failed:
            sent.append({"order": o.as_dict(), "ok": False, "skipped": True,
                         "odno": "", "msg": "매도 주문 실패로 매수 중단", "resp": {}})
            out(f"  건너뜀: {o.side} {o.ticker} {o.qty}주 @ {o.limit_price:.2f} — 앞선 매도 실패")
            continue
        try:
            body = client.order(o.side, o.ticker, o.qty, o.limit_price, o.exchange)
        except LiveTradingBlocked:
            raise
        except KISError as e:
            body = {"rt_cd": "1", "msg_cd": e.msg_cd, "msg1": str(e), "body": e.body}
        ok = str(body.get("rt_cd")) == "0"
        sent.append({"order": o.as_dict(), "ok": ok, "odno": (body.get("output") or {}).get("ODNO", ""),
                     "msg": body.get("msg1", ""), "resp": body})
        out(f"  {'접수' if ok else '거부'}: {o.side} {o.ticker} {o.qty}주 @ {o.limit_price:.2f}"
            f" → {sent[-1]['odno'] or sent[-1]['msg']}")
        if o.side == "sell" and not ok:
            sell_failed = True
    return sent


def signal_calendar(prices: dict, universe, fallbacks) -> list[tuple[str, float]]:
    """신호일(월말 거래일)을 셀 기준 일봉.

    신호 유니버스 첫 종목 → 방어/완충 → 남은 종목 순서로 찾는다. 기본 신호가
    SPYM/QQQM 이므로 'SPY 일봉 고정'은 쓰지 않는다(SPY 없이도 돌아가야 한다).
    월말 거래일 달력은 같은 거래소에 상장된 ETF라면 서로 같다.
    """
    for tk in [*universe, *fallbacks]:
        series = prices.get(tk)
        if series:
            return series
    for tk in sorted(prices):
        if prices[tk]:
            return prices[tk]
    return []


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="US dual-momentum A65/35 paper runner")
    p.add_argument("--config", default=str(ROOT / "config.json"))
    p.add_argument("--env", choices=["paper", "live"], default=None, help="KIS_ENV override")
    p.add_argument("--prices", default="", help="오프라인 가격 JSON")
    p.add_argument("--fetch", action="store_true", help="KIS에서 일봉·잔고 조회(모의 앱키 필요)")
    p.add_argument("--nav", type=float, default=None, help="NAV(USD) 직접 지정")
    p.add_argument("--holdings", default="", help='보유 {"SPYM": 12} JSON (오프라인용)')
    p.add_argument("--as-of", default="", help="기준일(YYYY-MM-DD). 기본: 가격 데이터 마지막 날")
    p.add_argument("--plan", action="store_true", help="계획 계산(기본 동작)")
    p.add_argument("--send", action="store_true", help="모의 주문 전송(DRY_RUN=false 필요)")
    p.add_argument("--reconcile", default="", help="주문체결내역 대사 기준일(YYYYMMDD)")
    p.add_argument("--logdir", default=str(ROOT / "logs"))
    args = p.parse_args(argv)

    cfg = load_config(args.config, env=args.env)
    logdir = Path(args.logdir)
    logdir.mkdir(parents=True, exist_ok=True)
    stamp = now_kst().strftime("%Y-%m-%dT%H:%M:%S%z")

    if args.reconcile:
        return do_reconcile(cfg, args.reconcile, logdir)

    # ---- 가격 -----------------------------------------------------------
    prices: dict[str, list[tuple[str, float]]] = {}
    client = None
    if args.fetch:
        client = KISClient(cfg)
        need = sorted(set(cfg.strategy["signal_universe"]) | {cfg.strategy["defensive"],
                       cfg.raw["strategy"]["buffer"]} | {cfg.alias(t) for t in cfg.strategy["signal_universe"]}
                      | set(cfg.raw.get("quote_exchange", {})))
        prices = fetch_prices(cfg, client, need, sessions=max(300, int(cfg.strategy["lookback_sessions"]) + 30))
    if args.prices:
        prices.update(load_prices_file(args.prices))
    if not prices:
        print("가격 데이터가 없습니다. --prices FILE 또는 --fetch 를 주세요.", file=sys.stderr)
        return EXIT_DATA

    # ---- 신호 -----------------------------------------------------------
    sig = cfg.strategy
    cal = signal_calendar(prices, sig["signal_universe"], [sig["defensive"], sig["buffer"]])
    if not cal:
        print("신호 기준 일봉이 없어 신호일을 정할 수 없습니다.", file=sys.stderr)
        return EXIT_DATA
    signal_date = args.as_of or strategy.last_completed_month_end(cal, today=now_kst().date().isoformat())
    if not signal_date:
        print("완결된 월말 거래일을 찾지 못했습니다.", file=sys.stderr)
        return EXIT_DATA
    if signal_date not in {d for d, _ in cal}:
        print(f"{signal_date}는 신호 기준 일봉({sig['signal_universe'][0]})의 거래일이 아닙니다."
              " --as-of 를 거래일로 주세요.", file=sys.stderr)
        return EXIT_DATA

    pick = strategy.pick_risk(prices, signal_date,
                              risk_universe=tuple(sig["signal_universe"]),
                              defensive=sig["defensive"],
                              lookback=int(sig["lookback_sessions"]))
    if pick["risk"] is None:
        print("모멘텀 계산 불가(252거래일 이력 부족).", file=sys.stderr)
        return EXIT_DATA
    targets = strategy.target_weights(pick["risk"], float(sig["risk_ratio"]),
                                      sig["buffer"], sig["execution_alias"])
    aliased = {cfg.alias(tk): w for tk, w in targets.items()}

    # ---- 잔고·NAV --------------------------------------------------------
    holdings: dict[str, int] = {}
    if args.holdings:
        holdings = {k: int(v) for k, v in json.loads(args.holdings).items() if int(v) > 0}
    nav = args.nav or cfg.raw.get("nav_usd_override")
    if client is not None:
        if not holdings:
            holdings = client.holdings()   # NASD/NYSE/AMEX 세 거래소 합산
        if not nav:
            nav = client.nav_usd()
    if not nav:
        print("NAV를 알 수 없습니다. --nav USD 또는 KIS_NAV_USD 를 주세요.", file=sys.stderr)
        return EXIT_DATA

    last = last_prices(prices, {})
    for tk in set(holdings) | set(aliased):
        if tk not in last:
            print(f"{tk} 현재가가 없습니다(가격 파일에 마지막 종가 포함 필요).", file=sys.stderr)
            return EXIT_DATA

    current_w = {tk: (holdings.get(tk, 0) * last[tk]) / nav for tk in set(holdings) | set(aliased)}
    banded = strategy.apply_band(aliased, current_w, band=float(sig["band"]))

    res = plan_orders(
        banded, holdings, last, nav,
        exchange_of=cfg.exchange_of,
        fees=cfg.fees,
        cushion=float(cfg.orders["price_cushion"]),
        ticket_usd=float(cfg.orders["ticket_usd"]),
        split_tickets=bool(cfg.orders["split_tickets"]),
        min_drift_usd=float(cfg.raw.get("min_drift_usd", 0.0)),
    )

    ctx = {
        "as_of": sorted({d for s in prices.values() for d, _ in s})[-1],
        "signal_date": signal_date,
        "m12": pick["m12"],
        "risk": pick["risk"],
        "reason": pick["reason"],
        "targets_raw": aliased,
        "banded": banded,
        "current_weights": {k: round(v, 4) for k, v in current_w.items()},
    }
    print_plan(res, ctx)

    # 실전이면 계획 단계에서부터 상한을 계산해 보여 준다(--send 전에 미리 알 수 있게).
    # 여기서 넘으면 --send 에서 전송 전에 차단한다(매도 포함 계획 전체).
    cap_info, cap_error = None, None
    if cfg.env == "live" and res["orders"]:
        try:
            cap_info = check_live_buy_cap(cfg, res["orders"])
        except LiveOrderLimitExceeded as e:
            cap_error = e
            if not args.send:      # --send 면 아래 전송 단계에서 같은 예외로 차단된다
                print(f"  ⚠ 실전 상한 초과: {e}")
                print(f"  이 계획은 --send 에서 전송 전 차단됩니다(종료코드 {EXIT_LIVE_CAP}).")
        else:
            print(f"  실전 상한: 매수 소요 ${cap_info['usd']:,.2f} × {cap_info['rate']:,.2f}원/달러"
                  f" = {cap_info['krw']:,.0f}원 / 상한 {cap_info['limit_krw']:,.0f}원 — 통과"
                  f" (매수 {cap_info['buy_orders']}건 / 전체 {cap_info['orders']}건)")

    record = {
        "at": stamp, "env": cfg.env, "dry_run": cfg.dry_run, "nav": nav,
        "signal_date": signal_date, "risk": pick["risk"], "m12": pick["m12"],
        "targets": aliased, "banded": banded, "holdings": holdings, "prices": last,
        "orders": [o.as_dict() for o in res["orders"]],
        "est": {k: res[k] for k in ("sell_proceeds", "buy_spend", "est_fees", "cash_after")},
        "projected_weights": res["projected_weights"],
    }
    plan_file = logdir / f"{now_kst():%Y-%m-%d}-plan.jsonl"
    with plan_file.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    print(f"\n계획 로그: {plan_file}")

    if not args.send:
        print("DRY_RUN: 주문을 보내지 않았습니다.")
        return 0

    # ---- 전송 -----------------------------------------------------------
    # 2중 잠금: 실전은 ALLOW_LIVE 가 함께 켜져야 한다(env 전용 스위치).
    if cfg.env == "live" and not cfg.allow_live:
        raise LiveTradingBlocked(
            "KIS_ENV=live 실전 전송은 ALLOW_LIVE=true 를 함께 켜야 합니다(2중 잠금)."
            " 모의투자는 KIS_ENV=paper 로 실행하세요.")
    if cfg.dry_run:
        print("--send 를 받았지만 DRY_RUN=true 입니다. DRY_RUN=false 로 실행해야 전송합니다.", file=sys.stderr)
        return EXIT_DRY_RUN
    if cfg.env == "live":
        # 100만 원 상한 — 주문을 한 건도 보내기 전에 계획 전체를 본다.
        for note in cfg.notes:
            print(f"설정 안내: {note}", file=sys.stderr)
        if cap_error is not None:
            raise cap_error
    if client is None:
        client = KISClient(cfg)
    sent = send_orders(client, res["orders"])
    order_file = logdir / f"{now_kst():%Y-%m-%d}-orders.jsonl"
    with order_file.open("a", encoding="utf-8") as f:
        for s in sent:
            f.write(json.dumps({"at": now_kst().isoformat(), **s}, ensure_ascii=False) + "\n")
    print(f"주문 로그: {order_file}")
    print("접수(rt_cd=0)는 체결이 아닙니다. --reconcile 로 체결을 확인하세요.")
    failed_sells = [s for s in sent if s["order"]["side"] == "sell" and not s["ok"]]
    skipped_buys = [s for s in sent if s.get("skipped")]
    if failed_sells:
        print(f"\n⚠ 매도 {len(failed_sells)}건이 거부되었습니다. 매수 {len(skipped_buys)}건은 보내지 않았습니다."
              f"\n  --reconcile 로 매도 상태를 확인한 뒤 다시 --plan 으로 계획하세요.", file=sys.stderr)
        return EXIT_SELL_FAILED
    return 0


def do_reconcile(cfg, day: str, logdir: Path) -> int:
    """주문체결내역으로 접수→체결 상태를 확인한다."""
    client = KISClient(cfg)
    rows = client.ccnl(day)
    out = []
    for r in rows:
        out.append({"odno": r.get("odno"), "ticker": r.get("pdno"), "side": r.get("sll_buy_dvsn_cd_name"),
                    "ordered": r.get("ft_ord_qty"), "filled": r.get("ft_ccld_qty"),
                    "unfilled": r.get("nccs_qty"), "avg_price": r.get("ft_ccld_unpr3"),
                    "status": r.get("prcs_stat_name"), "reason": r.get("rjct_rson_name")})
    f = logdir / f"{day}-reconcile.json"
    f.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    for r in out:
        print(f"{r['odno']} {r['ticker']} {r['side']} 주문{r['ordered']} 체결{r['filled']}"
              f" 미체결{r['unfilled']} {r['status']}")
    print(f"대사 결과: {f}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except LiveTradingBlocked as e:
        print(f"차단: {e}", file=sys.stderr)
        sys.exit(EXIT_LIVE_LOCK)
    except LiveOrderLimitExceeded as e:
        print(f"차단: {e}", file=sys.stderr)
        sys.exit(EXIT_LIVE_CAP)
