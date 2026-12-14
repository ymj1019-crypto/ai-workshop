"""샘플 섀도 시뮬레이터 — 실제 분봉이 아니라 **규칙이 끝까지 도는지** 보는 인조 거래일.

왜 필요한가: 네이버 8거래일로는 기본 파라미터에서 신호가 거의 나오지 않는다(2026-12-14 확인).
그러면 진입·절반익절·트레일·손절 코드가 한 번도 실행되지 않은 채 "리허설 통과"가 된다.
그래서 ① 이기는 날 ② 손절 나는 날 ③ F1(+10% 초과)로 종일 막히는 날 세 가지를 만들어
엔진·청산·서킷 경로를 실제로 지나가게 한다.

이 데이터는 **시험용**이다. 성과·기대수익의 근거가 아니다(설계 §4.1).
"""
from __future__ import annotations

from .bars1m import Bar
from .feed_naver import SymbolSample
from .config import symbol_name

BASE_PRICE = 70_000.0
AVG_DAILY_VOLUME = 100_000.0          # 20일 평균
PRIOR_DAYS = 25


def _series(rows: list[tuple[int, float, int]], prev_close: float) -> list[Bar]:
    bars: list[Bar] = []
    previous = float(prev_close)
    cum = 0
    for hhmm, price, volume in rows:
        cum += int(volume)
        bars.append(Bar(hhmm=int(hhmm), open=previous, high=float(price), low=float(price),
                        close=float(price), volume=int(volume), cum_volume=cum))
        previous = float(price)
    return bars


def _win_day() -> list[tuple[int, float, int]]:
    """09:22 재돌파 진입 → +1.98% 절반 → +2.94% 뒤 트레일 이탈."""
    rows = [
        (900, 70_300, 3_800),
        (901, 70_400, 1_800), (902, 70_600, 1_600), (903, 70_900, 2_200),
        (904, 71_200, 2_400), (905, 71_500, 2_400), (906, 71_900, 2_200),
        (907, 72_200, 2_100), (908, 72_500, 1_900), (909, 72_800, 1_800),
        (910, 72_600, 1_300), (911, 72_300, 1_000), (912, 72_000, 900),
        (913, 71_700, 800), (914, 71_600, 700), (915, 71_500, 650),
        (916, 71_650, 750), (917, 71_800, 900), (918, 72_000, 1_050),
        (919, 72_300, 1_350), (920, 72_600, 1_500), (921, 73_000, 2_400),
        (922, 72_950, 1_650),
        (923, 73_100, 2_400), (924, 73_400, 2_200), (925, 73_800, 2_000),
        (926, 74_200, 1_900), (927, 74_500, 1_800), (928, 74_900, 1_700),
        (929, 75_200, 1_600), (930, 75_000, 1_500), (931, 75_300, 1_400),
        (932, 75_600, 1_300), (933, 75_800, 1_200), (934, 76_000, 1_100),
        (935, 75_900, 900), (936, 75_700, 800), (937, 75_600, 700),
        (938, 75_400, 700), (939, 75_300, 650), (940, 75_250, 600),
        (941, 75_200, 600), (942, 75_150, 550), (943, 75_100, 500),
        (944, 75_150, 500), (945, 75_200, 500),
    ]
    hhmm = 946
    price = 75_200
    while hhmm <= 1530:
        rows.append((hhmm, price, 400))
        hhmm += 1
    return rows


def _stop_day() -> list[tuple[int, float, int]]:
    """같은 09:22 진입 → 4분 만에 −1.2% 손절."""
    rows = _win_day()[:23]            # 09:00~09:22 동일
    rows += [
        (923, 73_050, 2_300),
        (924, 72_700, 2_000),
        (925, 72_300, 1_900),
        (926, 72_150, 1_700),
        (927, 72_000, 1_500),
        (928, 71_800, 1_300),
    ]
    hhmm = 929
    price = 71_800
    while hhmm <= 1530:
        rows.append((hhmm, price, 400))
        hhmm += 1
    return rows


def _f1_day() -> list[tuple[int, float, int]]:
    """시가 +10% 갭 → F1 로 그날 진입 영구 금지(전날 종가 71,800 기준 +10.4%)."""
    rows = [
        (900, 79_200, 6_000),
        (901, 79_300, 2_500), (902, 79_500, 2_200), (903, 79_800, 2_000),
        (904, 80_000, 1_900), (905, 79_700, 1_800), (906, 79_500, 1_700),
        (907, 79_300, 1_500), (908, 79_500, 1_400), (909, 79_800, 1_300),
        (910, 80_100, 1_200), (911, 80_300, 1_100), (912, 80_000, 1_000),
        (913, 79_800, 1_000), (914, 79_600, 1_100), (915, 79_900, 1_200),
        (916, 80_200, 1_300), (917, 80_400, 1_400),
    ]
    hhmm = 918
    price = 80_400
    while hhmm <= 1530:
        rows.append((hhmm, price, 500))
        hhmm += 1
    return rows


def _prior_daily(to_date: str) -> list[dict]:
    """20일 평균·5일선이 안정적으로 잡히도록 평평한 과거 일봉을 만든다."""
    from datetime import date, timedelta
    end = date.fromisoformat(to_date)
    rows: list[dict] = []
    cursor = end
    while len(rows) < PRIOR_DAYS:
        cursor -= timedelta(days=1)
        if cursor.weekday() >= 5:
            continue
        rows.append({"date": cursor.isoformat(), "open": BASE_PRICE, "high": 71_000.0,
                     "low": 69_000.0, "close": BASE_PRICE, "volume": int(AVG_DAILY_VOLUME)})
    return list(reversed(rows))


SCENARIOS = {
    "win": ("2026-12-01", _win_day, 70_000.0, 72_000.0),
    "stop": ("2026-12-02", _stop_day, 70_000.0, 72_000.0),
    "f1": ("2026-12-03", _f1_day, 71_800.0, 72_500.0),
}


def make_sample(scenario: str = "all", *, symbol: str = "468530") -> SymbolSample:
    """시나리오 하나 또는 전부('all')를 담은 `SymbolSample`."""
    keys = list(SCENARIOS) if scenario == "all" else [scenario]
    if any(key not in SCENARIOS for key in keys):
        raise KeyError(f"알 수 없는 시나리오: {scenario} (가능: {', '.join(SCENARIOS)})")
    days: dict[str, list[Bar]] = {}
    daily: list[dict] = []
    daily.extend(_prior_daily(SCENARIOS[keys[0]][0]))
    for key in keys:
        date, builder, prev_close, prev_high = SCENARIOS[key]
        rows = builder()
        days[date] = _series(rows, prev_close)
        daily = [row for row in daily if row["date"] != date]
        daily.append({"date": date, "open": rows[0][1], "high": max(r[1] for r in rows),
                      "low": min(r[1] for r in rows), "close": rows[-1][1],
                      "volume": sum(r[2] for r in rows)})
    daily.sort(key=lambda row: row["date"])
    return SymbolSample(symbol=symbol, name=symbol_name(symbol),
                        source="simulator(시험용 인조 분봉)",
                        fetched_at="", days=days, daily=daily)


def make_pair(scenario: str = "all") -> dict[str, SymbolSample]:
    """2종목 샘플. 두 번째 종목(큐리옥스)은 C7(5일선)에서 걸리는지 보려고 낮게 둔다."""
    primary = make_sample(scenario, symbol="468530")
    other = make_sample(scenario, symbol="445680")
    for date, bars in other.days.items():
        other.days[date] = [Bar(hhmm=b.hhmm, open=b.open * 0.6, high=b.high * 0.6,
                                low=b.low * 0.6, close=b.close * 0.6, volume=b.volume,
                                cum_volume=b.cum_volume) for b in bars]
    for row in other.daily:
        for key in ("open", "high", "low", "close"):
            row[key] = float(row[key]) * 0.6
    return {"468530": primary, "445680": other}
