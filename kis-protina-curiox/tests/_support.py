"""테스트 공통 — 저장소 루트의 kis-protina 를 import 경로에 넣고, 합성 봉을 만든다."""
from __future__ import annotations

import sys
from pathlib import Path

# MA5·MA20과 기존 분할 주문 금액을 유지하면서 밴드를 통과하도록 끝부분을 조정한 봉.
ENTRY_FIXTURE = str(Path(__file__).with_name("pr41_entry_fixture.json"))

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from protina_curiox.indicators import Bar  # noqa: E402


def series(closes, *, start="2026-01-01", high_pad=0.0, low_pad=0.0, volume=100_000):
    """종가 목록 → 일봉 목록. 날짜는 평일을 건너뛰지 않고 하루씩 올린다(지표 검증용)."""
    import datetime
    day = datetime.date.fromisoformat(start)
    bars = []
    for close in closes:
        bars.append(Bar(date=day.isoformat(), open=float(close),
                        high=float(close) * (1 + high_pad), low=float(close) * (1 - low_pad),
                        close=float(close), volume=volume))
        day += datetime.timedelta(days=1)
    return bars


def bar(date, *, open_, high, low, close, volume=100_000):
    return Bar(date=date, open=float(open_), high=float(high), low=float(low),
               close=float(close), volume=volume)
