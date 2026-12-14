#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kis-intraday-breakout 실행기 — 프로티나(468530)·큐리옥스(445680) **장중 급등·돌파 전용 트랙 v0**.

v0 = **REST 섀도**. 실주문 코드가 없다(주문 TR·주문 경로·주문 본문 생성 함수 0개).

    python3 kis-intraday-breakout/runner.py doctor
    python3 kis-intraday-breakout/runner.py fetch                      # 네이버 분봉 → sample/
    python3 kis-intraday-breakout/runner.py rehearsal                  # 8거래일 규칙 리허설(G0)
    python3 kis-intraday-breakout/runner.py rehearsal --simulated      # 인조 거래일 리허설
    python3 kis-intraday-breakout/runner.py watch --once --source shadow
    python3 kis-intraday-breakout/runner.py watch --loop --source kis --interval 60
    python3 kis-intraday-breakout/runner.py report

종료코드는 `intraday/errors.py` 표(스윙 트랙 표 + 20·21).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from intraday import MODE_NOTICE, TRACK, __version__  # noqa: E402
from intraday import clock  # noqa: E402
from intraday import config as config_mod  # noqa: E402
from intraday import errors, feed_naver, guard, replay, simulator, watch  # noqa: E402
from intraday.clock import now_kst, today_kst  # noqa: E402
from intraday.config import SYMBOLS, Config, ConfigError, symbol_name  # noqa: E402
from intraday.shadow import ShadowLog, summarize  # noqa: E402
from intraday.sleeve import read_swing_exposure  # noqa: E402
from intraday.state import Store  # noqa: E402

DEFAULT_CONFIG = _HERE / "config.example.json"


# ---------------------------------------------------------------- 공통
def load(cfg_path: str | None = None) -> Config:
    """설정 파일을 읽는다. 경로를 줬는데 없으면 조용히 기본값으로 떨어지지 않고 설정 오류."""
    if cfg_path:
        path = Path(cfg_path)
        if not path.exists():
            raise ConfigError(f"설정 파일이 없습니다: {path}")
        cfg = config_mod.load_config(path)
    else:
        cfg = config_mod.load_config(DEFAULT_CONFIG if DEFAULT_CONFIG.exists() else None)
    if not cfg.base_dir:
        cfg.base_dir = str(_HERE)
    return cfg


def _print_rehearsal(result: replay.RehearsalResult) -> None:
    totals = result.totals()
    print(f"\n[리허설] {totals['days']}거래일 · 봉 {totals['bars']:,}개 · "
          f"신호 {totals['signals']}건 · 진입 {totals['entries']}건 · 완결 거래 {totals['trades']}건")
    if totals["trades"]:
        print(f"  승률 {totals['win_rate']}% · 평균 익절 {totals['avg_win_pct']:+.2f}% · "
              f"평균 손절 {totals['avg_loss_pct']:+.2f}% · 손익비 {totals['payoff_ratio']} · "
              f"비용 후 건당 {totals['avg_net_pct']:+.2f}% · 합계 {totals['net_krw']:+,}원")
        print(f"  최대 연속 손절 {totals['max_consecutive_stops']}회 · "
              f"15:20 미청산 {totals['open_left']}건 · 신호→진입 {totals['conversion_pct']}%")
    else:
        print("  완결 거래 0건 — 이 표본에서는 C1~C9 를 모두 만족한 1분이 없었습니다.")
    print("  차단 사유(대표): " + ", ".join(f"{k} {v}" for k, v in
                                      list(totals["reasons"].items())[:8]))
    print("  조건 미충족(전체): " + ", ".join(f"{k} {v}" for k, v in
                                        list(totals["codes"].items())[:10]))
    buckets = totals.get("buckets") or {}
    if buckets:
        print("  게이트별 표본: " + " · ".join(
            f"{name} {info['days']}일/{info['entries']}건/{info['net_krw']:+,}원"
            for name, info in buckets.items()))
    for note in result.notes:
        print(f"  · {note}")


# ---------------------------------------------------------------- 명령
def cmd_doctor(cfg: Config, args) -> int:
    guard.v0_shadow_gate(cfg, cli_live=bool(getattr(args, "live", False)))
    print(f"kis-intraday-breakout {__version__} ({TRACK})")
    print(guard.mode_line(cfg))
    print(f"  종목 {', '.join(f'{code}:{name}' for code, name in SYMBOLS.items())}")
    print(f"  상한 종목당 {cfg.effective_per_symbol_cap:,.0f}원 · 합산 {cfg.effective_total_cap:,.0f}원 "
          f"(하드캡 {config_mod.HARD_CAP_PER_SYMBOL_KRW:,.0f}/{config_mod.HARD_CAP_TOTAL_KRW:,.0f})")
    print(f"  일일 손실 한도 {cfg.daily_loss_limit_krw:,.0f}원 "
          f"({cfg.limits.max_daily_loss_pct:g}%) · 진입 {cfg.limits.max_entries_per_day}회 · "
          f"연속 손절 {cfg.limits.max_consecutive_stops}회")
    print(f"  청산 손절 −{cfg.exit.stop_pct:g}% · 1차 +{cfg.exit.tp1_pct:g}% 절반 · "
          f"트레일 +{cfg.exit.trail_start_pct:g}%/{cfg.exit.trail_gap_pct:g}% · "
          f"정리 {cfg.exit.flat_start}~{cfg.exit.flat_end}")
    print(f"  상태 {cfg.state_path}")
    print(f"  로그 {cfg.log_path}")
    print(f"  스윙 state(읽기전용) {cfg.swing_state_path} "
          f"{'있음' if cfg.swing_state_path.exists() else '없음'}")
    print(f"  공유 락 위치 {cfg.shared_lock_path}")
    print(f"  게이트: 코스닥 {cfg.gates.index_market} {cfg.gates.market_filter_window}일선 태깅"
          "(설계상 진입 필수 아님) · 전일 종가 대조 허용 ±"
          f"{cfg.gates.prev_close_tolerance_pct:g}%")
    index_path = _index_sample_path(cfg)
    print(f"  지수 일봉 샘플 {index_path} "
          f"{'있음' if index_path.exists() else '없음 → 시장 필터 UNKNOWN'}")
    for window in cfg.blackouts:
        print(f"  블랙아웃 {window.name}: {window.start}~{window.end}")
    if cfg.shared_lock_path != cfg.state_path:
        print("  ! 공유 락이 이 트랙의 state/ 밖을 가리킵니다 — 섀도 실행도 그 위치의 락을 "
              "점유하므로, 스윙 트랙의 실주문을 막을 수 있습니다(실전 단계에서만 쓰세요).")
    exposure = read_swing_exposure(cfg.swing_state_path, cfg.symbols, today_kst())
    print(f"  스윙 사용액(읽기전용 계산) {exposure.total:,.0f}원 "
          f"{exposure.to_dict()['by_symbol']}")
    for warning in exposure.warnings:
        print(f"  ! {warning}")
    print(f"  실주문 코드: 없음 (v0 섀도 — {MODE_NOTICE})")
    return errors.EXIT_OK


def _index_sample_path(cfg: Config) -> Path:
    """지수 일봉 샘플 경로 — `market_symbol`(`^KQ11`) → `sample/KQ11.json`."""
    return cfg.sample_path / f"{str(cfg.market_symbol).lstrip('^')}.json"


def cmd_fetch(cfg: Config, args) -> int:
    guard.v0_shadow_gate(cfg, cli_live=bool(getattr(args, "live", False)))
    cfg.sample_path.mkdir(parents=True, exist_ok=True)
    for symbol in cfg.symbols:
        sample = feed_naver.fetch_sample(symbol, start=args.start, end=args.end or None)
        path = feed_naver.save_sample(sample, cfg.sample_path / f"{symbol}.json")
        print(f"[저장] {symbol_name(symbol)}({symbol}) {len(sample.days)}거래일 · "
              f"일봉 {len(sample.daily)}행 → {path}")
    rows = feed_naver.fetch_index_daily(start=args.index_start, end=args.end or None,
                                        market=cfg.gates.index_market)
    index_path = feed_naver.save_index_rows(rows, _index_sample_path(cfg),
                                           market=cfg.gates.index_market)
    print(f"[저장] {cfg.gates.index_market} 지수 일봉 {len(rows)}행 → {index_path}")
    return errors.EXIT_OK


def cmd_rehearsal(cfg: Config, args) -> int:
    guard.v0_shadow_gate(cfg, cli_live=bool(getattr(args, "live", False)))
    if args.simulated:
        samples = simulator.make_pair("all")
        print("[리허설] 인조 거래일(시험용) — 이기는 날 / 손절 나는 날 / F1 로 막히는 날")
    else:
        samples = {}
        for symbol in cfg.symbols:
            path = cfg.sample_path / f"{symbol}.json"
            if not path.exists():
                print(f"[오류] 샘플이 없습니다: {path} — 먼저 `runner.py fetch` 를 실행하세요.")
                return errors.EXIT_CONFIG
            samples[symbol] = feed_naver.load_sample(path)
        print("[리허설] 네이버 분봉 재생 — 성과 평가가 아니라 규칙 동작 확인(G0)입니다.")
    dates = [d.strip() for d in (args.dates or "").split(",") if d.strip()] or None
    stamp = now_kst().strftime("%Y%m%d-%H%M%S")
    label = "인조 분봉(시험용)" if args.simulated else "네이버 분봉"
    index_path = _index_sample_path(cfg)
    market_rows = feed_naver.load_index_rows(index_path)
    result = replay.run_rehearsal(cfg, samples, dates=dates, spread_ticks=args.spread_ticks,
                                  log_dir=cfg.log_path, stamp=stamp, source_label=label,
                                  market_rows=market_rows,
                                  index_source=(str(index_path) if market_rows else ""),
                                  verbose=args.verbose)
    _print_rehearsal(result)
    suffix = "simulated" if args.simulated else "naver"
    out = cfg.log_path / f"rehearsal-{suffix}-{stamp}-summary.json"
    cfg.log_path.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[저장] {out}")
    return errors.EXIT_OK


def cmd_watch(cfg: Config, args) -> int:
    guard.v0_shadow_gate(cfg, cli_live=bool(getattr(args, "live", False)))
    store = Store(cfg.state_path).ensure()
    day = args.date or today_kst()

    if args.source == "kis":
        from intraday import feed_rest
        feed = watch.KisShadowFeed(cfg=cfg, feed=feed_rest.build_feed(cfg))
    else:
        feed = watch.NaverShadowFeed(symbols=cfg.symbols, index_path=_index_sample_path(cfg))

    log = ShadowLog(cfg.log_path, day, prefix="shadow")
    print(guard.mode_line(cfg))
    if cfg.shared_lock_path != cfg.state_path:
        print("[주의] 공유 락이 이 트랙의 state/ 밖에 있습니다 — 섀도 실행도 그 락을 점유해 "
              "스윙 트랙의 실주문을 막을 수 있습니다. 실전 단계에서만 쓰세요.")
    print(f"[감시] {day} · 소스 {feed.name} · 주기 {args.interval}s · {'단발' if args.once else '반복'}")

    while True:
        if isinstance(feed, watch.NaverShadowFeed):
            feed.refresh()
        run = watch.run_once(cfg, feed, store, log, day=day,
                             spread_ticks=args.spread_ticks)
        print(watch.describe(run))
        if args.once:
            break
        if not args.force and not clock.in_session():
            print("[종료] 장 시간(09:00~15:30 KST)이 아닙니다. --force 로 무시할 수 있습니다.")
            break
        time.sleep(max(5, int(args.interval)))
    return errors.EXIT_OK


def cmd_report(cfg: Config, args) -> int:
    day = args.date or today_kst()
    log = ShadowLog(cfg.log_path, day, prefix="shadow")
    summary = summarize(log.read())
    print(f"[보고] {day} 섀도 로그 {log.path}")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    stored = Store(cfg.state_path).read_summary(day)
    if stored:
        print("[저장 요약] " + json.dumps(stored.get("circuit", {}), ensure_ascii=False))
    return errors.EXIT_OK


# ---------------------------------------------------------------- 파서
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kis-intraday-breakout",
        description="장중 급등·돌파 트랙 v0 (REST 섀도, 실주문 0건)")
    parser.add_argument("--config", default=None, help="설정 파일(기본 config.example.json)")
    parser.add_argument("--live", action="store_true",
                        help="실주문 요청 — v0 는 이 요청을 받으면 시작하지 않습니다(종료코드 9)")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("doctor", help="설정·안전선·경로 점검")

    fetch = sub.add_parser("fetch", help="네이버 분봉·일봉을 sample/ 로 저장")
    fetch.add_argument("--start", default="20260901")
    fetch.add_argument("--end", default="")
    fetch.add_argument("--index-start", default="20260101",
                       help="지수 일봉 시작일(60일선 계산에 60거래일 이상 필요)")

    rehearsal = sub.add_parser("rehearsal", help="1분봉 재생 리허설(G0)")
    rehearsal.add_argument("--dates", default="", help="쉼표 구분 날짜(YYYY-MM-DD)")
    rehearsal.add_argument("--simulated", action="store_true", help="인조 거래일로 재생")
    rehearsal.add_argument("--spread-ticks", type=int, default=1,
                           help="호가가 없을 때 가정할 스프레드(틱)")
    rehearsal.add_argument("--verbose", action="store_true")

    watch_p = sub.add_parser("watch", help="실시간 섀도(조회 전용)")
    watch_p.add_argument("--source", choices=("shadow", "kis"), default="shadow")
    watch_p.add_argument("--once", action="store_true")
    watch_p.add_argument("--loop", action="store_true")
    watch_p.add_argument("--interval", type=int, default=60)
    watch_p.add_argument("--date", default="")
    watch_p.add_argument("--force", action="store_true", help="장 시간이 아니어도 계속")
    watch_p.add_argument("--spread-ticks", type=int, default=1)

    report = sub.add_parser("report", help="섀도 로그 요약")
    report.add_argument("--date", default="")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return errors.EXIT_CONFIG
    if getattr(args, "live", False):
        # 설정을 읽기 전에 막는다 — 설정 파일이 깨져 있어도 실주문 요청은 거부한다.
        try:
            cfg = load(args.config)
        except ConfigError as exc:
            print(f"[설정 오류] {exc}")
            return errors.EXIT_CONFIG
        print(f"[차단] --live 는 v0 에서 허용되지 않습니다 — {guard.V0_NOTICE}")
        return errors.EXIT_LIVE_BLOCKED
    try:
        cfg = load(args.config)
    except ConfigError as exc:
        print(f"[설정 오류] {exc} (종료코드 {errors.EXIT_CONFIG})")
        return errors.EXIT_CONFIG
    handler = {"doctor": cmd_doctor, "fetch": cmd_fetch, "rehearsal": cmd_rehearsal,
               "watch": cmd_watch, "report": cmd_report}[args.command]
    try:
        return handler(cfg, args)
    except errors.Blocked as exc:
        print(f"[차단] {exc.message} (종료코드 {exc.code})")
        return exc.code


if __name__ == "__main__":
    raise SystemExit(main())
