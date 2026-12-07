#!/usr/bin/env python3
"""kis-bridge Drive → 미니앱 데이터 폴더 동기화 (미니앱 백엔드 밖에서 실행).

왜 따로 있나
  미니앱 백엔드는 gog 의 파일 쓰기(`gog ... --out`)를 할 수 없다(런타임 규칙:
  백엔드는 읽기만 한다). 그래서 Drive 에서 파일을 내려받는 일은 백엔드 밖에서
  도는 이 스크립트가 맡고, 백엔드(app.py)는 `gog drive ls` 로 최신 파일을 확인한
  뒤 이 스크립트가 받아 둔 사본(`<데이터 폴더>/kis-bridge/`)을 읽는다.

하는 일
  1) `gog drive ls` 로 kis-bridge/kr-shadow·us-paper 의 최신 파일을 찾는다.
  2) `gog drive download` 로 데이터 폴더에 받고 manifest(파일 id·수정시각)를 남긴다.
  3) 파싱 결과를 `<데이터 폴더>/kis_bridge_cache.json` 에 바로 써서, 앱이 다음
     요청에서 곧바로 새 값을 보게 한다.

실행
  python3 sync_bridge.py                       # 기본: 미니앱 데이터 폴더
  python3 sync_bridge.py --data-dir ../data    # 다른 데이터 폴더
  python3 sync_bridge.py --print-json          # 결과 JSON 만 출력(스크립트용)

종료 코드
  0  동기화 성공(kr-shadow 로그를 읽었거나 us-paper 를 반영)
  1  실패(사유는 stderr·JSON errors 에 남는다)
  2  인자 오류
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import app as st  # noqa: E402

MINI_APP_ID = "aec2823a-56f1-4277-b59a-98904f054425"
DEFAULT_DATA_DIR = Path("/workspace") / ".mini-apps" / MINI_APP_ID / "data"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Google Drive kis-bridge 파일을 미니앱 데이터 폴더로 동기화한다.")
    parser.add_argument("--data-dir", default=os.environ.get("STOCK_TRACKER_DATA_DIR")
                        or str(DEFAULT_DATA_DIR),
                        help="미니앱 데이터 폴더 (기본: %(default)s)")
    parser.add_argument("--print-json", action="store_true", help="결과 JSON 만 출력")
    parser.add_argument("--quiet", action="store_true", help="성공 시 아무것도 출력하지 않음")
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir).expanduser()
    st.DATA_DIR = data_dir  # 캐시·사본 경로를 이 폴더 기준으로

    result = st.sync_kis_bridge(force=True)
    kr = result.get("kr_shadow") or {}
    us = result.get("us_paper") or {}
    parsed = kr.get("parsed") if isinstance(kr.get("parsed"), dict) else {}
    us_parsed = us.get("parsed") if isinstance(us.get("parsed"), dict) else {}

    summary = {
        "ok": bool(result.get("ok")) and (bool(parsed) or bool(us_parsed.get("summary"))),
        "data_dir": str(data_dir),
        "errors": result.get("errors") or [],
        "kr_shadow": {
            "file": kr.get("file"),
            "modified": kr.get("modified"),
            "stale": bool(kr.get("stale")),
            "events": parsed.get("events"),
            "scans": parsed.get("scans"),
            "last_at": parsed.get("last_at"),
            "last_event": parsed.get("last_event"),
            "dry_run": parsed.get("dry_run"),
        },
        "us_paper": {
            "files": us.get("files"),
            "file": us.get("file"),
            "stale": bool(us.get("stale")),
            "applied": bool(us_parsed.get("summary")),
        },
    }

    if args.print_json:
        print(json.dumps(summary, ensure_ascii=False))
    elif not args.quiet:
        if summary["ok"]:
            print(f"kis-bridge 동기화 완료: {summary['kr_shadow']['file']} "
                  f"(이벤트 {summary['kr_shadow']['events']}, 스캔 {summary['kr_shadow']['scans']}, "
                  f"마지막 {summary['kr_shadow']['last_at']})")
            if summary["us_paper"]["file"]:
                print(f"  us-paper: {summary['us_paper']['file']} 반영={summary['us_paper']['applied']}")
        else:
            print("kis-bridge 동기화 실패: " + "; ".join(summary["errors"] or ["사유 없음"]),
                  file=sys.stderr)
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
