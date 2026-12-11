#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""집 PC 상시 실행기 — `runner.py watch` 를 감싸 로그를 남기고, 비정상 종료면 다시 띄운다.

  python3 kis-protina-curiox/run_loop.py --source live --interval 60
  python3 kis-protina-curiox/run_loop.py --source live --once      # 1주기 점검

* 환경변수는 `<이 폴더>/.env` 가 있으면 읽는다(이미 설정된 값은 덮지 않는다).
* 출력은 `logs/watch-YYYYMMDD.log` 에도 남긴다.
* `watch` 가 정상 종료(0)하면 여기서도 끝난다 — 보통 장 마감(15:20) 이후다.
  비정상 종료(차단·오류)면 `--restart-delay` 초 뒤 다시 시작한다.
* **주문 여부는 runner 의 2중 잠금이 결정한다.** 이 파일은 잠금을 열지 않는다.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import runner  # noqa: E402


def load_env_file(path: Path) -> list[str]:
    """`.env` → os.environ. 이미 있는 값은 건드리지 않는다. 적용한 이름 목록을 돌려준다."""
    applied: list[str] = []
    if not path.exists():
        return applied
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip()
        value = value.strip().strip('"').strip("'")
        if not name or name in os.environ:
            continue
        os.environ[name] = value
        applied.append(name)
    return applied


class Tee:
    """stdout 을 콘솔과 로그 파일에 동시에 쓴다."""

    def __init__(self, stream, handle):
        self.stream = stream
        self.handle = handle

    def write(self, text):
        self.stream.write(text)
        self.handle.write(text)
        self.handle.flush()

    def flush(self):
        self.stream.flush()
        self.handle.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="kis-protina-curiox-run-loop",
                                     description="장중 자동 감시 상시 실행기")
    parser.add_argument("--config", default=str(_HERE / "config.json"))
    parser.add_argument("--source", default="live", choices=["sample", "live"])
    parser.add_argument("--interval", type=int, default=60)
    parser.add_argument("--iterations", type=int, default=0, help="주기 횟수(0=장 마감까지)")
    parser.add_argument("--once", action="store_true", help="1주기만")
    parser.add_argument("--force", action="store_true", help="장 시간 밖이어도 실행")
    parser.add_argument("--restart-delay", type=int, default=60, help="비정상 종료 후 대기 초")
    parser.add_argument("--max-restarts", type=int, default=3)
    parser.add_argument("--as-of", default=None, help="샘플 소스에서 기준일 제한")
    parser.add_argument("--no-market-filter", action="store_true", help="시장 필터 끔(점검용)")
    parser.add_argument("--no-env-file", action="store_true")
    args = parser.parse_args(argv)

    if not args.no_env_file:
        applied = load_env_file(_HERE / ".env")
        if applied:
            print(f"[환경] .env 에서 {len(applied)}개 값을 읽었습니다: {', '.join(applied)}")

    log_dir = _HERE / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"watch-{datetime.now():%Y%m%d}.log"
    with log_path.open("a", encoding="utf-8") as handle:
        stdout = sys.stdout
        sys.stdout = Tee(stdout, handle)
        try:
            print(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} run_loop 시작 "
                  f"(source={args.source}) =====")
            restarts = 0
            while True:
                watch_argv = ["--config", args.config, "watch", "--source", args.source,
                              "--interval", str(args.interval)]
                if args.once:
                    watch_argv.append("--once")
                if args.iterations:
                    watch_argv += ["--iterations", str(args.iterations)]
                if args.force:
                    watch_argv.append("--force")
                if args.as_of:
                    watch_argv += ["--as-of", args.as_of]
                if args.no_market_filter:
                    watch_argv.append("--no-market-filter")
                code = runner.main(watch_argv)
                if args.once:
                    # 1주기 점검 — 잠금 닫힘(9)은 정상(주문 0건)이므로 재시작하지 않는다.
                    print(f"[종료] watch 1주기 종료코드 {code}")
                    return 0 if code in (0, 9) else code
                if code == 0:
                    print(f"[종료] watch 정상 종료(0) — run_loop 를 끝냅니다. 로그: {log_path}")
                    return 0
                restarts += 1
                if restarts > args.max_restarts:
                    print(f"[종료] 비정상 종료({code})가 {restarts}회 — 재시작 한도 도달.")
                    return code
                print(f"[재시작] watch 종료코드 {code} — {args.restart_delay}초 뒤 다시 시작 "
                      f"({restarts}/{args.max_restarts})")
                time.sleep(max(5, args.restart_delay))
        finally:
            sys.stdout = stdout


if __name__ == "__main__":
    sys.exit(main())
