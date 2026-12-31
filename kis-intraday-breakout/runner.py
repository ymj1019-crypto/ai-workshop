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
from datetime import date, datetime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from intraday import MODE_NOTICE, TRACK, __version__  # noqa: E402
from intraday import clock  # noqa: E402
from intraday import config as config_mod  # noqa: E402
from intraday import errors, feed_naver, guard, replay, scanner, simulator, watch  # noqa: E402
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
    print(f"  종목 {', '.join(f'{code}:{symbol_name(code)}' for code in cfg.symbols)}"
          + (f" (고정 감시 {', '.join(cfg.universe.fixed_watch_symbols)})"
             if cfg.universe.fixed_watch_symbols else ""))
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
    if cfg.swing_exposure_strict:
        print("  스윙 노출 fail-closed 켜짐 — 스윙 노출 불명이면 합산 캡 예산 0·신규 진입 보류")
    else:
        print("  ! 스윙 노출 fail-closed 꺼짐 — fail-open(스윙 노출 불명을 0원으로 계산) · 실전 불가")
        print("  ! 실전 불가: swing_exposure_strict=false 는 합산 80만 캡이 깨질 수 있는 fail-open 상태입니다. "
              "설정 파일의 swing_exposure_strict 를 true 로 되돌리세요(환경변수 INTRADAY_SWING_EXPOSURE_STRICT 는 강화만 가능).")
    print(f"  공유 락 위치 환경변수 INTRADAY_SHARED_LOCK_DIR 로 분리 가능 "
          f"(현재 {'기본값' if str(cfg.shared_lock_dir) == 'state' else '지정됨'})")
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
    if cfg.swing_exposure_strict and not exposure.ok:
        print("  ! 스윙 노출 불명 — fail-closed 로 신규 진입 예산은 0입니다.")
    if not cfg.swing_exposure_strict:
        print("  ! 스윙 노출 fail-open 상태로 doctor 통과 — 실전 승격 불가(위 경고 확인).")
    print(f"  유니버스 모드: {cfg.universe.mode} (정적 {', '.join(cfg.universe.static_symbols)})"
          + (" · scanner 당일 감시목록 허용" if cfg.is_scanner else " · 화이트리스트 고정"))
    if cfg.is_scanner:
        sc = cfg.universe.scanner
        print(f"  스캐너: 소스 {','.join(sc.sources)} · 시장 {','.join(sc.market_codes)} · "
              f"상위 {sc.top_n} · 스캔 {sc.scan_interval_sec}s · RVOL≥{sc.rvol_prefilter_min:g} · "
              f"등락 {sc.min_change_pct:g}~{sc.max_change_pct:g}% · 거래대금≥{sc.min_turnover_krw:,.0f}원")
        watch_symbols = cfg.watch_symbols(today_kst())
        listing = scanner.load_watchlist(
            cfg.watchlist_path(today_kst()), day=today_kst(),
            max_top_n=config_mod.HARD_WATCH_TOP_N, producer=scanner.WATCHLIST_PRODUCER,
            now=now_kst(), ttl_min=sc.watch_file_ttl_min)
        state = ("없음" if listing is None else
                 (f"유효 {len(listing.symbols)}종목" if listing.valid else f"거부({listing.error})"))
        print(f"  당일 감시목록: {state} · 허용 {len(watch_symbols)}종목 → {cfg.watchlist_path(today_kst())}")
    # 동시 실행 잠금 상태(뮤즈 P0 #5)
    lock_status = Store(cfg.state_path).run_lock_status()
    print(f"  동시 실행 잠금({cfg.state_path / 'run.lock'}): "
          + (f"기록 PID {lock_status.get('pid')} · 모드 {lock_status.get('mode')}"
             if lock_status else "기록 없음"))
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
    universe_arg = str(getattr(args, "universe", "") or "").strip().lower()
    if universe_arg:
        if universe_arg not in config_mod.SCANNER_MODES:
            raise ConfigError(f"--universe 는 static 또는 scanner 입니다: {universe_arg!r}")
        cfg.universe.mode = universe_arg
    guard.v0_shadow_gate(cfg, cli_live=bool(getattr(args, "live", False)))
    store = Store(cfg.state_path).ensure()
    day = args.date or today_kst()
    mode = "scanner" if cfg.is_scanner else "static"

    with store.run_lock(mode, note="watch"):
        if args.source == "kis":
            from intraday import feed_rest, ratelimit
            pacer = None
            if cfg.is_scanner:
                # 감시 우선 예약 버킷(뮤즈 P0 #2) — 스캔 버킷(2/s)과 따로 4/s 를 쓴다
                watch_pacer, _scan = ratelimit.make_pacers(
                    cfg.api, cooldown_file=cfg.resolve(cfg.api.cooldown_file))
                pacer = watch_pacer
            feed = watch.KisShadowFeed(cfg=cfg, feed=feed_rest.build_feed(cfg, pacer=pacer))
        else:
            feed = watch.NaverShadowFeed(symbols=cfg.symbols, index_path=_index_sample_path(cfg))

        log = ShadowLog(cfg.log_path, day, prefix="shadow")
        print(guard.mode_line(cfg))
        print(f"[유니버스] {cfg.universe.mode} · 종목 {', '.join(cfg.symbols) or '없음'}")
        if cfg.shared_lock_path != cfg.state_path:
            print("[주의] 공유 락이 이 트랙의 state/ 밖에 있습니다 — 섀도 실행도 그 락을 점유해 "
                  "스윙 트랙의 실주문을 막을 수 있습니다. 실전 단계에서만 쓰세요.")
        print(f"[감시] {day} · 소스 {feed.name} · 주기 {args.interval}s · {'단발' if args.once else '반복'}")

        while True:
            cycle_started = now_kst()
            if isinstance(feed, watch.NaverShadowFeed):
                feed.refresh()
            if hasattr(feed, "begin_cycle"):
                feed.begin_cycle()
            run = watch.run_once(cfg, feed, store, log, day=day,
                                 spread_ticks=args.spread_ticks)
            print(watch.describe(run))
            if args.once:
                break
            # If this cycle crossed the close, let the next one fetch the completed close bar.
            if not args.force and not clock.in_session() and not clock.in_session(cycle_started):
                print("[종료] 장 시간(09:00~15:30 KST)이 아닙니다. --force 로 무시할 수 있습니다.")
                break
            time.sleep(max(5, int(args.interval)))
    return errors.EXIT_OK


def _scanner_provider(cfg: Config, args):
    """`--source fixture|kis` 에 맞는 스캐너 데이터 소스를 만든다(네트워크는 kis 만)."""
    if args.source == "fixture":
        fixture_path = Path(args.fixture) if args.fixture else (cfg.sample_path / "scanner-fixture.json")
        if not fixture_path.exists():
            raise errors.ConfigBlocked(f"fixture 파일이 없습니다: {fixture_path}")
        return scanner.FixtureProvider(scanner.load_fixture(fixture_path))
    from intraday import feed_rest
    # 순위 API 는 모의 미지원 → 실전 도메인 조회 전용으로 배선(주문 경로 없음, DRY_RUN 잠금 유지)
    feed = feed_rest.build_feed(cfg, live_domain=True)
    return scanner.KisScannerProvider(cfg, feed)


def _in_scan_window(cfg: Config) -> bool:
    if not clock.is_weekday():
        return False
    moment = now_kst()
    hhmm = moment.hour * 100 + moment.minute
    sc = cfg.universe.scanner
    return clock.in_window(hhmm, clock.to_hhmm(sc.scan_start), clock.to_hhmm(sc.scan_end))


def cmd_scan(cfg: Config, args) -> int:
    """시장 전체 스캐너 — `scan --once --source fixture|kis` / `scan --loop`."""
    guard.v0_shadow_gate(cfg, cli_live=bool(getattr(args, "live", False)))
    day = str(args.date or today_kst())
    provider = _scanner_provider(cfg, args)
    base_interval = int(args.interval) if int(getattr(args, "interval", 0) or 0) > 0 \
        else int(cfg.universe.scanner.scan_interval_sec)
    if not cfg.is_scanner:
        print("[안내] universe.mode=static — watch 파일은 만들어지지만 감시 허용 집합에는 "
              "반영되지 않습니다(scanner 모드에서만 허용).")
    rate_limit_streak = 0
    last_result = None
    clock_fn = None
    if args.date or args.hhmm:
        base = now_kst()
        fixed_day = date.fromisoformat(day) if args.date else base.date()
        fixed_hhmm = int(args.hhmm) if args.hhmm else (base.hour * 100 + base.minute)
        fixed_moment = datetime(fixed_day.year, fixed_day.month, fixed_day.day,
                                fixed_hhmm // 100, fixed_hhmm % 100, tzinfo=clock.KST)
        clock_fn = lambda: fixed_moment
    # 스캔 루프는 감시 루프(state/run.lock)와 **함께** 돌 수 있어야 한다(설계 §3.2·§4.2).
    # 스캔은 progress·circuit 을 건드리지 않고 state/scanner/ 만 쓰므로, 캐시 전용 잠금
    # (state/scanner/run.lock)으로 스캔 프로세스 중복만 막는다. 감시 루프끼리(static vs
    # scanner)는 state/run.lock 이 막는다.
    scan_store = Store(cfg.scanner_cache_path).ensure()
    with scan_store.run_lock("scan-cache", note="scan"):
        print(guard.mode_line(cfg))
        scanner_obj = scanner.Scanner(cfg, provider, clock_fn=clock_fn)
        while True:
            result = scanner_obj.run_cycle(day=day,
                                           hhmm=(int(args.hhmm) if args.hhmm else None))
            last_result = result
            print(scanner.describe(result))
            if args.once:
                break
            if result.api_error_kind == "rate_limit":
                rate_limit_streak += 1
            else:
                rate_limit_streak = 0
            interval = base_interval
            if rate_limit_streak > 0:
                # EGW00201 수신 → 다음 스캔 간격을 최대 3배까지 늘린다(뮤즈 권고)
                interval = min(base_interval * 3,
                               int(base_interval * (2 ** rate_limit_streak)))
                print(f"[간격 연장] EGW00201/429 수신 {rate_limit_streak}회 연속 — "
                      f"다음 스캔까지 {interval}s")
            if args.force is False and not _in_scan_window(cfg):
                print(f"[종료] 스캔 시간창({cfg.universe.scanner.scan_start}~"
                      f"{cfg.universe.scanner.scan_end} KST 평일)이 아닙니다. "
                      "--force 로 무시할 수 있습니다.")
                break
            time.sleep(max(10, interval))
    if last_result is not None and last_result.api_error:
        return errors.EXIT_QUOTE_FAILED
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
    watch_p.add_argument("--universe", choices=("static", "scanner"), default="",
                         help="유니버스 모드 덮어쓰기(생략 시 설정값)")

    scan_p = sub.add_parser("scan", help="시장 전체 급등·돌파 스캐너(조회 전용)")
    scan_p.add_argument("--once", action="store_true", help="한 사이클만")
    scan_p.add_argument("--loop", action="store_true", help="스캔 루프(기본 간격 180초)")
    scan_p.add_argument("--source", choices=("fixture", "kis"), default="fixture")
    scan_p.add_argument("--fixture", default="", help="fixture JSON 경로(기본 sample/scanner-fixture.json)")
    scan_p.add_argument("--date", default="", help="YYYY-MM-DD (기본 오늘)")
    scan_p.add_argument("--hhmm", type=int, default=0, help="기준 시각 HHMM 고정(검증·테스트용)")
    scan_p.add_argument("--interval", type=int, default=0, help="루프 간격(초, 0=설정값)")
    scan_p.add_argument("--force", action="store_true", help="스캔 시간창이 아니어도 계속")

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
               "watch": cmd_watch, "scan": cmd_scan, "report": cmd_report}[args.command]
    try:
        return handler(cfg, args)
    except errors.Blocked as exc:
        print(f"[차단] {exc.message} (종료코드 {exc.code})")
        return exc.code


if __name__ == "__main__":
    raise SystemExit(main())
