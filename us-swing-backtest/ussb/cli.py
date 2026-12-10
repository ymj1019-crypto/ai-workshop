"""CLI — 수집(fetch) · 백테스트(run) · 전체(all).

예)
    python3 -m ussb fetch --years 10
    python3 -m ussb run  --years 10 --capital 680
    python3 -m ussb all  --years 5  --offline

안전선: 이 명령은 주문 API를 호출하지 않는다. 네트워크는 Yahoo 일봉 GET뿐이다.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys

from .costs import BASE, CostModel
from .data import DataError, PriceBook, load_book
from .engine import BacktestResult, RunConfig, run
from .metrics import Metrics, slice_result, summarize, yearly_returns
from .robustness import (
    GateThresholds,
    block_bootstrap_ci,
    cliff_ratio,
    evaluate_gates,
    gate_summary,
    joy_r1_audit,
    pbo_cscv,
    sign_retention,
)
from .strategies import (
    LOW_PRICE_UNIVERSE,
    Blend,
    BuyHold,
    CoreA65,
    LowPriceSwing,
    MomentumC1,
    RegimeSatellite,
)

DATA_TICKERS = [
    "SPY", "QQQ", "QQQM", "SPYM", "SGOV", "BIL", "IEF", "SSO", "TQQQ", "QLD",
] + list(LOW_PRICE_UNIVERSE)

PROXIES = {"QQQM": "QQQ", "SGOV": "BIL"}


# ────────────────────────────────────────────────────────────────
# 후보 정의
# ────────────────────────────────────────────────────────────────
def main_candidates() -> list[tuple[str, object]]:
    """비교 대상 4계열(+참고 벤치마크). 각 항목은 (이름, 전략 팩토리)."""
    return [
        ("A 65/35", lambda: CoreA65()),
        ("C1 k=없음", lambda: MomentumC1(trail_atr=0.0)),
        ("C1 k=6.0", lambda: MomentumC1(trail_atr=6.0, name="C1 k=6.0")),
        ("C1 k=4.5", lambda: MomentumC1(trail_atr=4.5, name="C1 k=4.5")),
        ("A70 + C1(6.0) 30", lambda: Blend(
            "A70 + C1(6.0) 30",
            [(0.70, CoreA65(band=0.0, name="core")), (0.30, MomentumC1(trail_atr=6.0, name="c1"))],
        )),
        ("A90 + C1(6.0) 10", lambda: Blend(
            "A90 + C1(6.0) 10",
            [(0.90, CoreA65(band=0.0, name="core")), (0.10, MomentumC1(trail_atr=6.0, name="c1"))],
        )),
        ("A90 + SSO 10", lambda: Blend(
            "A90 + SSO 10",
            [(0.90, CoreA65(band=0.0, name="core")), (0.10, RegimeSatellite(ticker="SSO"))],
        )),
        ("A80 + SSO 20", lambda: Blend(
            "A80 + SSO 20",
            [(0.80, CoreA65(band=0.0, name="core")), (0.20, RegimeSatellite(ticker="SSO"))],
        )),
        ("A85 + QLD 15", lambda: Blend(
            "A85 + QLD 15",
            [(0.85, CoreA65(band=0.0, name="core")), (0.15, RegimeSatellite(ticker="QLD"))],
        )),
        ("A90 + TQQQ 10", lambda: Blend(
            "A90 + TQQQ 10",
            [(0.90, CoreA65(band=0.0, name="core")), (0.10, RegimeSatellite(ticker="TQQQ"))],
        )),
        ("저단가 ETF 스윙", lambda: LowPriceSwing()),
        ("매수보유 SPY", lambda: BuyHold("SPY")),
        ("매수보유 QQQ", lambda: BuyHold("QQQ")),
    ]


CANDIDATE_KEYS = [
    "A 65/35", "C1 k=없음", "C1 k=6.0", "C1 k=4.5", "A70 + C1(6.0) 30",
    "A90 + C1(6.0) 10", "A90 + SSO 10", "A80 + SSO 20", "A85 + QLD 15",
    "A90 + TQQQ 10", "저단가 ETF 스윙",
]


def stress_models(base: CostModel) -> dict[str, CostModel]:
    return {
        "비용 2배": base.doubled(),
        "스트레스(수수료 .375·슬리피지 .15)": base.stress(),
        "슬리피지 3배": CostModel(name="slip-3x", commission=base.commission,
                              sec_fee_sell=base.sec_fee_sell, slippage=base.slippage * 3),
    }


# ────────────────────────────────────────────────────────────────
# 실행
# ────────────────────────────────────────────────────────────────
def default_dates(years: float, end: str | None) -> tuple[str, str, str]:
    end = end or dt.date.today().isoformat()
    e = dt.date.fromisoformat(end)
    start = e.replace(year=e.year - int(years)) if int(years) else e
    fetch_start = (start - dt.timedelta(days=420)).isoformat()
    return fetch_start, start.isoformat(), end


def build_book(args) -> PriceBook:
    fetch_start, start, end = default_dates(args.years, args.end)
    if args.start:
        start = args.start
        fetch_start = (dt.date.fromisoformat(start) - dt.timedelta(days=420)).isoformat()
    args._fetch_start, args._start, args._end = fetch_start, start, end
    book = load_book(
        DATA_TICKERS, fetch_start, end,
        cache_dir=args.cache, offline=args.offline, csv_dir=args.csv, force=args.force,
        log=lambda m: print(m, file=sys.stderr),
    )
    proxies = {} if args.no_proxy else PROXIES
    args._raw_first = {tk: book.bars(tk)[0].date for tk in book.tickers()}
    if proxies:
        book = book.with_proxies(proxies)
    return book


def simulate(book: PriceBook, factory, name: str, cfg: RunConfig, start: str, end: str) -> BacktestResult:
    strat = factory()
    res = run(book, strat, cfg, start=start, end=end)
    res.name = name
    return res


def cmd_fetch(args) -> int:
    fetch_start, start, end = default_dates(args.years, args.end)
    if args.start:
        start = args.start
        fetch_start = (dt.date.fromisoformat(start) - dt.timedelta(days=420)).isoformat()
    print(f"[fetch] {fetch_start} ~ {end} · {len(DATA_TICKERS)}개 티커 → {args.cache}")
    book = load_book(DATA_TICKERS, fetch_start, end, cache_dir=args.cache,
                     offline=False, csv_dir=args.csv, force=args.force, log=print)
    for tk in book.tickers():
        bars = book.bars(tk)
        print(f"  {tk:5s} {len(bars):5d}봉  {bars[0].date} → {bars[-1].date}")
    return 0


def cmd_run(args) -> int:
    book = build_book(args)
    start, end = args._start, args._end
    print(f"[run] 평가 {start} ~ {end} · 자본 ${args.capital:.0f} · "
          f"비용 {BASE.roundtrip * 100:.3f}% 왕복 · 정수주 {'아니오' if args.fractional else '예'}")

    cfg = RunConfig(capital=args.capital, costs=BASE, fractional=args.fractional,
                    min_trade_usd=args.min_trade_usd)

    results: dict[str, BacktestResult] = {}
    for name, factory in main_candidates():
        res = simulate(book, factory, name, cfg, start, end)
        results[name] = res
        m = summarize(res)
        print(f"  {name:20s} CAGR {m.cagr * 100:7.2f}%  MDD {m.mdd * 100:7.2f}%  "
              f"Sharpe {m.sharpe:5.2f}  매도 {m.sells:3d}건  비용 {m.annual_cost_pct:4.2f}%/년")

    base_m = summarize(results["A 65/35"])

    # 분할·스트레스·분수주
    split_ratio = args.split_ratio
    first, last = results["A 65/35"].start, results["A 65/35"].end
    d0 = dt.date.fromisoformat(first)
    d1 = dt.date.fromisoformat(last)
    split_date = (d0 + (d1 - d0) * split_ratio).isoformat()
    if args.oos_start:
        split_date = args.oos_start

    models = stress_models(BASE)
    detail: dict[str, dict] = {}
    for name in CANDIDATE_KEYS:
        res = results[name]
        oos = summarize(slice_result(res, split_date, None))
        ins = summarize(slice_result(res, None, split_date))
        stress: dict[str, Metrics] = {}
        raw_stress: dict[str, BacktestResult] = {}
        for label, model in models.items():
            r = simulate(book, dict(main_candidates())[name], name, RunConfig(
                capital=args.capital, costs=model, fractional=False, min_trade_usd=args.min_trade_usd),
                start, end)
            raw_stress[label] = r
            stress[label] = summarize(r)
        frac = simulate(book, dict(main_candidates())[name], name, RunConfig(
            capital=args.capital, costs=BASE, fractional=True, min_trade_usd=args.min_trade_usd), start, end)
        gates = evaluate_gates(base_m, summarize(res), oos, stress["스트레스(수수료 .375·슬리피지 .15)"],
                               GateThresholds())
        joy = joy_r1_audit(res, raw_stress["비용 2배"],
                           raw_stress["슬리피지 3배"], frac)
        detail[name] = {
            "result": res,
            "metrics": summarize(res),
            "is": ins,
            "oos": oos,
            "stress": {k: v for k, v in stress.items()},
            "fractional": summarize(frac),
            "gates": gates,
            "gate_summary": gate_summary(gates),
            "joy": joy,
            "yearly": yearly_returns(res),
            "frac_result": frac,
            "oos_ci": block_bootstrap_ci(_daily_rets(slice_result(res, split_date, None))),
        }
        print(f"  [검증] {name:20s} 게이트 {gate_summary(gates)}  OOS CAGR {oos.cagr * 100:6.2f}%  "
              f"정수주차이 {(summarize(res).cagr - summarize(frac).cagr) * 100:5.2f}%p")

    # 민감도 격자
    sens = {
        "C1 트레일 k": _grid(book, cfg, start, end, [
            ("없음", lambda: MomentumC1(trail_atr=0.0, name="C1")),
            ("8.0", lambda: MomentumC1(trail_atr=8.0, name="C1")),
            ("6.0", lambda: MomentumC1(trail_atr=6.0, name="C1")),
            ("4.5", lambda: MomentumC1(trail_atr=4.5, name="C1")),
            ("3.5", lambda: MomentumC1(trail_atr=3.5, name="C1")),
            ("2.5", lambda: MomentumC1(trail_atr=2.5, name="C1")),
        ]),
        "A 밴드": _grid(book, cfg, start, end, [
            ("0.00", lambda: CoreA65(band=0.0, name="A")),
            ("0.03", lambda: CoreA65(band=0.03, name="A")),
            ("0.05", lambda: CoreA65(band=0.05, name="A")),
            ("0.10", lambda: CoreA65(band=0.10, name="A")),
        ]),
        "저단가 ETF(돌파일·트레일ATR)": _grid(book, cfg, start, end, [
            ("20·4.0", lambda: LowPriceSwing(lookback_donchian=20, trail_atr=4.0, name="LP")),
            ("20·3.0", lambda: LowPriceSwing(lookback_donchian=20, trail_atr=3.0, name="LP")),
            ("20·5.0", lambda: LowPriceSwing(lookback_donchian=20, trail_atr=5.0, name="LP")),
            ("10·4.0", lambda: LowPriceSwing(lookback_donchian=10, trail_atr=4.0, name="LP")),
            ("30·4.0", lambda: LowPriceSwing(lookback_donchian=30, trail_atr=4.0, name="LP")),
        ]),
    }
    for label, rows in sens.items():
        rows["_sign_retention"] = sign_retention([r["cagr"] for r in rows["rows"]])
        rows["sign_retention"] = rows["_sign_retention"]
        rows["cliff"] = cliff_ratio([r["cagr"] for r in rows["rows"]])

    pbo = pbo_cscv([r["returns"] for r in sens["C1 트레일 k"]["rows"]])

    study = {
        "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "meta": {
            "eval_start": results["A 65/35"].start,
            "eval_end": results["A 65/35"].end,
            "data_start": args._fetch_start,
            "capital": args.capital,
            "cost_name": BASE.name,
            "roundtrip": BASE.roundtrip,
            "commission_roundtrip": BASE.commission_roundtrip,
            "slippage_side": BASE.slippage,
            "fractional": args.fractional,
            "min_trade_usd": args.min_trade_usd,
            "split_date": split_date,
            "split_ratio": split_ratio,
            "tickers": book.tickers(),
            "proxies": {tk: {"proxy": PROXIES.get(tk, ""), "until": d0}
                        for tk, d0 in (book.synthetic or {}).items()},
            "raw_first": getattr(args, "_raw_first", {}),
            "offline": args.offline,
            "years": args.years,
        },
        "detail": detail,
        "base": base_m,
        "benchmarks": {n: summarize(results[n]) for n in ("매수보유 SPY", "매수보유 QQQ") if n in results},
        "sensitivity": sens,
        "pbo": pbo,
        "book_dates": {tk: (book.bars(tk)[0].date, book.bars(tk)[-1].date) for tk in book.tickers()},
    }

    _print_summary(study)
    _write_outputs(study, args)
    return 0


def _daily_rets(res: BacktestResult) -> list[float]:
    eq = [v for _, v in res.equity]
    return [eq[i] / eq[i - 1] - 1.0 for i in range(1, len(eq)) if eq[i - 1] > 0]


def _grid(book, cfg, start, end, items) -> dict:
    rows = []
    for label, factory in items:
        res = simulate(book, factory, label, cfg, start, end)
        m = summarize(res)
        rows.append({
            "label": label, "cagr": m.cagr, "mdd": m.mdd, "sharpe": m.sharpe,
            "sells": m.sells, "cost": m.annual_cost_pct, "final": m.final,
            "returns": _daily_rets(res),
        })
    return {"rows": rows}


def _print_summary(study: dict) -> None:
    print("\n=== 요약 ===")
    print(f"기간 {study['meta']['eval_start']} ~ {study['meta']['eval_end']} · "
          f"자본 ${study['meta']['capital']:.0f} · 왕복 {study['meta']['roundtrip'] * 100:.3f}%")
    for name, d in study["detail"].items():
        m = d["metrics"]
        print(f"{name:22s} {m.cagr * 100:7.2f}%  MDD {m.mdd * 100:7.2f}%  샤프 {m.sharpe:5.2f}  "
              f"게이트 {d['gate_summary']:>4s}  최종 ${m.final:8.2f}")


# ────────────────────────────────────────────────────────────────
# 출력
# ────────────────────────────────────────────────────────────────
def _jsonable(obj):
    if isinstance(obj, Metrics):
        return obj.as_row()
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items() if not isinstance(v, BacktestResult)}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, float):
        return None if obj != obj or obj in (float("inf"), float("-inf")) else obj
    return obj


def _write_outputs(study: dict, args) -> None:
    from .report import render_markdown

    os.makedirs(args.out_dir, exist_ok=True)
    tag = args.tag or dt.date.today().strftime("%Y%m%d")
    md_path = os.path.join(args.out_dir, f"us-swing-backtest-{tag}.md")
    json_path = os.path.join(args.out_dir, f"us-swing-backtest-{tag}.json")

    md = render_markdown(study)
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write(md)

    payload = _jsonable({
        "generated_at": study["generated_at"],
        "meta": study["meta"],
        "base": study["base"],
        "candidates": {name: {
            "metrics": d["metrics"], "is": d["is"], "oos": d["oos"],
            "stress": d["stress"], "fractional": d["fractional"],
            "gates": d["gates"], "gate_summary": d["gate_summary"],
            "joy": d["joy"], "yearly": d["yearly"], "oos_ci": d["oos_ci"],
        } for name, d in study["detail"].items()},
        "sensitivity": {k: {"rows": [{kk: vv for kk, vv in r.items() if kk != "returns"}
                                    for r in v["rows"]],
                            "sign_retention": v.get("sign_retention"),
                            "cliff": v.get("cliff")} for k, v in study["sensitivity"].items()},
        "pbo_c1_grid": study["pbo"],
        "benchmarks": study.get("benchmarks", {}),
        "book_periods": study["book_dates"],
    })
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2, default=str)
    print(f"\n[out] {md_path}")
    print(f"[out] {json_path}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ussb", description="미장 오프라인 스윙 백테스트 시뮬레이터")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("--years", type=float, default=10.0, help="평가 기간(년). 5년 일봉도 지원")
        sp.add_argument("--start", default=None, help="평가 시작일(YYYY-MM-DD). 기본 오늘-N년")
        sp.add_argument("--end", default=None, help="평가 종료일. 기본 오늘")
        sp.add_argument("--cache", default="data/cache", help="로컬 캐시 디렉터리")
        sp.add_argument("--csv", default=None, help="CSV 디렉터리({TICKER}.csv)")
        sp.add_argument("--offline", action="store_true", help="캐시만 사용(네트워크 0회)")
        sp.add_argument("--force", action="store_true", help="캐시를 무시하고 다시 받기")
        sp.add_argument("--tag", default=None, help="출력 파일 접미사")
        sp.add_argument("--no-proxy", action="store_true", help="상장 전 구간 대체(프록시) 끄기")

    f = sub.add_parser("fetch", help="일봉 수집만")
    common(f)
    f.set_defaults(func=cmd_fetch)

    r = sub.add_parser("run", help="백테스트 실행 + 리포트")
    common(r)
    r.add_argument("--capital", type=float, default=680.0)
    r.add_argument("--fractional", action="store_true", help="분수주 모형(기본은 정수주)")
    r.add_argument("--min-trade-usd", type=float, default=0.0)
    r.add_argument("--split-ratio", type=float, default=0.6, help="IS/OOS 분할 비율(기본 0.6)")
    r.add_argument("--oos-start", default=None, help="OOS 시작일을 직접 지정")
    r.add_argument("--out-dir", default="reports")
    r.set_defaults(func=cmd_run)

    a = sub.add_parser("all", help="수집 후 실행")
    common(a)
    a.add_argument("--capital", type=float, default=680.0)
    a.add_argument("--fractional", action="store_true")
    a.add_argument("--min-trade-usd", type=float, default=0.0)
    a.add_argument("--split-ratio", type=float, default=0.6)
    a.add_argument("--oos-start", default=None)
    a.add_argument("--out-dir", default="reports")
    a.set_defaults(func=lambda args: (cmd_fetch(args), cmd_run(args))[1])
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except DataError as exc:
        print(f"[data] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
