#!/usr/bin/env python3
"""Top-1/2/3 배분 비교 검증용 공개 데이터 스냅샷 생성기 (KIS 호출 0회).

공개·무인증 소스만 쓴다.

* 1분봉 — 네이버 fchart minute (`fchart.stock.naver.com`, 세션 09:00~15:30 만 저장).
  네이버는 **최근 7거래일**만 준다(그 이상은 count 를 늘려도 동일).
* 일봉 — Yahoo Finance chart daily (`query1.finance.yahoo.com`).
  **왜 네이버 일봉이 아니라 Yahoo 인가**: 네이버 `siseJson` 일봉의 `종가`는 정규장 15:30
  종가가 아니라 넥스트레이드(시간외) 19:59 종가와 일치했다(2026-12-24 확인, 21개 종목일 중
  15개에서 정규장 종가와 0.3% 이상 차이). 이 트랙은 09:00~15:30 정규장만 모의하므로
  전일 종가·전일 고가·5일선·20일 평균은 **정규장 종가**로 계산해야 한다. Yahoo 일봉
  종가는 같은 1분봉의 15:30 종가와 21/21 일치했다.
* 지수 일봉 — 네이버 `siseJson` KOSDAQ (지수에는 시간외가 없다 — Yahoo ^KQ11 과 0.00% 일치).

유니버스는 표본 기간 이전에 저장소에 고정된 전체 고정 감시 목록이다:
`universe.static_symbols`(468530 프로티나, 445680 큐리옥스) + `FIXED_WATCH_SYMBOLS` 허용
(034020 두산에너빌리티) = 3종목. 종목을 사후에 고르지 않는다(룩어헤드 없음).

사용:

    python3 kis-intraday-breakout/tools/fetch_topn_snapshot.py \
        --out kis-intraday-breakout/sample/topn-20261224

장중에 실행하면 오늘 봉이 미완성이다 — 15:35 KST 이후에만 실행한다(아니면 거부).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import urllib.request
from pathlib import Path

TRACK_DIR = Path(__file__).resolve().parent.parent
if str(TRACK_DIR) not in sys.path:
    sys.path.insert(0, str(TRACK_DIR))

from intraday import feed_naver  # noqa: E402
from intraday.clock import now_kst  # noqa: E402
from intraday.config import symbol_market, symbol_name  # noqa: E402

KST = dt.timezone(dt.timedelta(hours=9))
USER_AGENT = "Mozilla/5.0 (kis-intraday-breakout topn-validation)"
# 유니버스: base 설정의 고정 감시 전체(정적 2 + 고정 추가 1) — 표본 이전부터 코드·설정에 고정.
UNIVERSE = {
    "468530": "KQ",     # 프로티나 (KOSDAQ)
    "445680": "KQ",     # 큐리옥스바이오시스템즈 (KOSDAQ)
    "034020": "KS",     # 두산에너빌리티 (KOSPI)
}
YAHOO_URL = ("https://query1.finance.yahoo.com/v8/finance/chart/{symbol}.{suffix}"
             "?interval=1d&range={range_}")
YAHOO_RANGE = "6mo"


def fetch_yahoo_daily(symbol: str, suffix: str, *, range_: str = YAHOO_RANGE) -> list[dict]:
    """Yahoo 일봉 → 오름차순 `[{date, open, high, low, close, volume}]`."""
    url = YAHOO_URL.format(symbol=symbol, suffix=suffix, range_=range_)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=20) as response:
        payload = json.loads(response.read().decode("utf-8"))
    result = payload["chart"]["result"][0]
    stamps = result["timestamp"]
    quote = result["indicators"]["quote"][0]
    rows: list[dict] = []
    for index, stamp in enumerate(stamps):
        values = {key: quote[key][index] for key in ("open", "high", "low", "close", "volume")}
        if any(value is None for value in values.values()):
            continue
        date = dt.datetime.fromtimestamp(stamp, KST).strftime("%Y-%m-%d")
        rows.append({"date": date, "open": float(values["open"]), "high": float(values["high"]),
                     "low": float(values["low"]), "close": float(values["close"]),
                     "volume": int(values["volume"])})
    rows.sort(key=lambda row: row["date"])
    return rows


def _close_on(rows: list[dict], date: str) -> float:
    for row in rows:
        if str(row.get("date")) == str(date):
            return float(row.get("close") or 0.0)
    return 0.0


def build(out_dir: Path, *, enforce_closed: bool = True) -> dict:
    now = now_kst()
    if enforce_closed and now.weekday() < 5 and now.strftime("%H%M") < "1535":
        raise SystemExit("[거부] 장중입니다 — 15:35 KST 이후에 실행하세요(오늘 봉 미완성 방지).")
    out_dir.mkdir(parents=True, exist_ok=True)
    fetched_at = now.strftime("%Y-%m-%d %H:%M KST")

    samples: dict[str, dict] = {}
    verification: dict[str, dict] = {}
    naver_discrepancies: list[dict] = []

    for symbol, suffix in UNIVERSE.items():
        sample = feed_naver.fetch_sample(symbol, start="20260101",
                                         end=now.strftime("%Y%m%d"))
        naver_daily = list(sample.daily)
        yahoo_rows = fetch_yahoo_daily(symbol, suffix)
        # --- 전일 종가 소스 검증: 1분봉 15:30 종가 == Yahoo 일봉 종가 (겹치는 날짜 전수)
        checked = matched = 0
        max_close_diff = 0.0
        for date, bars in sorted(sample.days.items()):
            close_1530 = float(bars[-1].close) if bars else 0.0
            yahoo_close = _close_on(yahoo_rows, date)
            if close_1530 <= 0 or yahoo_close <= 0:
                continue
            checked += 1
            diff_pct = abs(close_1530 - yahoo_close) / yahoo_close * 100.0
            max_close_diff = max(max_close_diff, diff_pct)
            if diff_pct < 1e-6:
                matched += 1
        # --- 네이버 일봉 종가(Yahoo와의 차이 기록 — 시간외(넥스트레이드) 종가 혼입 확인용)
        for date in sorted(sample.days):
            nv_close = _close_on(naver_daily, date)
            yahoo_close = _close_on(yahoo_rows, date)
            if nv_close <= 0 or yahoo_close <= 0:
                continue
            diff_pct = (nv_close - yahoo_close) / yahoo_close * 100.0
            naver_discrepancies.append({"symbol": symbol, "date": date,
                                        "naver_close": nv_close, "regular_close": yahoo_close,
                                        "diff_pct": round(diff_pct, 3)})
        over_tolerance = [item for item in naver_discrepancies
                          if item["symbol"] == symbol and abs(item["diff_pct"]) > 0.3]
        verification[symbol] = {
            "close_1530_vs_yahoo": {"checked": checked, "exact": matched,
                                    "max_diff_pct": round(max_close_diff, 6)},
            "naver_daily_close_vs_regular": {
                "checked": sum(1 for item in naver_discrepancies if item["symbol"] == symbol),
                "over_0_3pct": len(over_tolerance),
                "max_abs_diff_pct": max((abs(item["diff_pct"]) for item in naver_discrepancies
                                         if item["symbol"] == symbol), default=0.0),
            },
        }
        if checked == 0 or matched != checked:
            raise SystemExit(f"[중단] {symbol}: 1분봉 15:30 종가와 Yahoo 일봉 종가가 "
                             f"{checked}일 중 {matched}일만 일치합니다 — 소스 확인 필요.")

        sample.daily = yahoo_rows
        sample.source = ("naver fchart minute(09:00~15:30) + yahoo chart daily"
                         " (15:30 종가 일치 검증)")
        sample.fetched_at = fetched_at
        path = feed_naver.save_sample(sample, out_dir / f"{symbol}.json")
        samples[symbol] = {"name": symbol_name(symbol), "market": symbol_market(symbol),
                           "days": sorted(sample.days), "bars": {
                               date: len(bars) for date, bars in sorted(sample.days.items())},
                           "daily_rows": len(yahoo_rows),
                           "daily_range": [yahoo_rows[0]["date"], yahoo_rows[-1]["date"]],
                           "path": path.name}

    index_rows = feed_naver.fetch_index_daily(start="20250101", end=now.strftime("%Y%m%d"),
                                              market="KOSDAQ")
    index_path = feed_naver.save_index_rows(index_rows, out_dir / "KQ11.json",
                                            fetched_at=fetched_at)
    days = sorted({date for item in samples.values() for date in item["days"]})
    total_over = sum(1 for item in naver_discrepancies if abs(item["diff_pct"]) > 0.3)

    meta = {
        "snapshot_id": out_dir.name,
        "created_at": fetched_at,
        "purpose": "Top-1 집중 vs Top-2 균등 vs Top-3 균등 배분 비교 검증용 공개 데이터",
        "kis_calls": 0,
        "universe": {
            "rule": ("표본 기간 이전에 저장소에 고정된 전체 고정 감시 목록 — "
                     "universe.static_symbols(468530,445680) + FIXED_WATCH_SYMBOLS(034020). "
                     "사후 선택 없음(룩어헤드 없음)."),
            "symbols": list(UNIVERSE),
        },
        "dates": days,
        "minute": {
            "source": "naver fchart minute (공개·무인증)",
            "url": feed_naver.MINUTE_URL,
            "session": "09:00~15:30 정규장만 (15:40~19:59 시간외(넥스트레이드) 봉은 파서가 제외)",
            "days_available": "최근 7거래일 (count 를 늘려도 7일 고정)",
            "fetched_at": fetched_at,
        },
        "daily": {
            "source": "Yahoo Finance chart daily (공개·무인증)",
            "url": YAHOO_URL.format(symbol="<코드>", suffix="KQ|KS", range_=YAHOO_RANGE),
            "fetched_at": fetched_at,
            "note": ("네이버 siseJson 일봉 종가는 정규장 15:30 종가가 아니라 시간외(넥스트레이드) "
                     "종가와 일치했다 → 정규장만 모의하는 이 트랙의 전일 종가로 쓰지 않고 Yahoo "
                     "일봉(1분봉 15:30 종가와 21/21 일치)으로 대체했다. 원본 네이버 일봉과의 차이는 "
                     "아래 verification 에 남긴다."),
        },
        "index": {
            "source": "naver siseJson daily KOSDAQ (지수)",
            "market": "KOSDAQ", "rows": len(index_rows),
            "range": [index_rows[0]["date"], index_rows[-1]["date"]] if index_rows else [],
            "path": index_path.name,
        },
        "symbols": samples,
        "verification": {
            "by_symbol": verification,
            "naver_daily_vs_regular": {
                "checked": len(naver_discrepancies),
                "over_0_3pct": total_over,
                "examples": [item for item in naver_discrepancies
                             if abs(item["diff_pct"]) > 0.3][:6],
            },
        },
    }
    (out_dir / "snapshot.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2),
                                           encoding="utf-8")
    return meta


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Top-1/2/3 검증용 공개 데이터 스냅샷 생성")
    parser.add_argument("--out", default=str(TRACK_DIR / "sample" / "topn-20261224"))
    parser.add_argument("--allow-intraday", action="store_true",
                        help="장중에도 강제 실행(권장하지 않음 — 오늘 봉 미완성)")
    args = parser.parse_args(argv)
    meta = build(Path(args.out), enforce_closed=not args.allow_intraday)
    print(f"[저장] {args.out} · {len(meta['dates'])}거래일 {', '.join(meta['dates'])}")
    for symbol, item in meta["symbols"].items():
        print(f"  {symbol} {item['name']}({item['market']}): 분봉 {len(item['days'])}일 · "
              f"일봉 {item['daily_rows']}행")
    print(f"  전일 종가 검증: 네이버 일봉 대비 0.3% 초과 "
          f"{meta['verification']['naver_daily_vs_regular']['over_0_3pct']}/"
          f"{meta['verification']['naver_daily_vs_regular']['checked']} 종목일")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
