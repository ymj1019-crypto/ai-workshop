"""시각 도우미 — 판정은 **KST 고정**이고 표기는 `HHMM` 정수다.

1분봉·세션 판정은 초 단위가 필요 없어 `HHMM`(09:05 → 905) 정수로 다룬다. 문자열 비교보다
빠르고, `09:05` vs `905` 혼동은 이 모듈 밖으로 새지 않는다.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
SESSION_OPEN = 900        # 09:00
SESSION_CLOSE = 1530      # 15:30


def now_kst() -> datetime:
    return datetime.now(KST)


def today_kst() -> str:
    return now_kst().date().isoformat()


def to_hhmm(value: str | int) -> int:
    """'09:05'·'0905'·905 → 905."""
    if isinstance(value, int):
        return int(value)
    text = str(value).strip().replace(":", "")
    if not text.isdigit():
        raise ValueError(f"시각 형식이 아닙니다: {value!r}")
    return int(text)


def fmt(hhmm: int) -> str:
    """905 → '09:05'."""
    value = int(hhmm)
    return f"{value // 100:02d}:{value % 100:02d}"


def minutes(hhmm: int) -> int:
    """09:00 기준 경과 분(음수는 0)."""
    value = int(hhmm)
    return max(0, (value // 100) * 60 + (value % 100) - 9 * 60)


def from_minutes(count: int) -> int:
    """09:00 기준 경과 분 → HHMM."""
    count = max(0, int(count))
    return (9 + count // 60) * 100 + (count % 60)


def add_minutes(hhmm: int, delta: int) -> int:
    return from_minutes(minutes(hhmm) + int(delta))


def diff_minutes(later: int, earlier: int) -> int:
    return minutes(later) - minutes(earlier)


def elapsed_fraction(hhmm: int) -> float:
    """RVOL 시간가중 분모 — `max(경과분/390, 0.05)` (설계 §2.4 C1, 부록 A)."""
    return max(minutes(hhmm) / 390.0, 0.05)


def in_window(hhmm: int, start: int, end: int) -> bool:
    """start ≤ hhmm ≤ end (양끝 포함)."""
    return int(start) <= int(hhmm) <= int(end)


def is_weekday(moment: datetime | None = None) -> bool:
    return (moment or now_kst()).weekday() < 5


def in_session(moment: datetime | None = None) -> bool:
    """평일 09:00~15:30(KST) 안인가. 공휴일은 달력으로 알 수 없어 조회 가드가 막는다."""
    moment = moment or now_kst()
    if moment.weekday() >= 5:
        return False
    value = moment.hour * 100 + moment.minute
    return SESSION_OPEN <= value <= SESSION_CLOSE
