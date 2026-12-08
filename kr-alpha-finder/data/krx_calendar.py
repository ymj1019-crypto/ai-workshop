"""KRX 거래일 캘린더 — 검증된 휴장일 표와 "빈 응답"의 3분기 판정.

왜 코드 자산인가
----------------
KRX Open API는 **거래일 캘린더를 제공하지 않는다**(FAQ "제공하지 않는 자료"에
명시). 그래서 이 수집기는 휴장을 "빈 응답"으로만 알 수 있었고, 그 결과
**당일 데이터가 아직 게시 전인 상태(익영업일 08:00 이전)** 에 실행하면 거래일이
휴장으로 기록됐다(조이 AF-G0 레드팀 F3). 진짜 장애(200 + 빈 배열)도 같이
조용히 넘어갔다. 그래서 휴장표를 **코드 자산**(``krx_calendar_data.json``)으로
내장하고, 빈 응답을 다음 세 갈래로 나눈다.

===============  ==========================================================
``HOLIDAY``      표에 있는 휴장일 — 저장하지 않는다(정상).
``PENDING``      거래일이지만 **직전 거래일 데이터가 아직 게시 전** — 기다린다.
``FAULT``        거래일인데 게시 시각이 지났는데 비었다 / 달력에 없는 날이다
                 → **오류로 승격**한다(조용히 휴장으로 만들지 않는다).
===============  ==========================================================

``PENDING``의 정의는 "오늘"이 아니라 **"그 날의 데이터가 아직 게시 전"** 이다.
게시 규칙은 KRX FAQ 그대로 **다음 영업일 08:00 KST** 이므로, 금요일 데이터의
게시 시한은 월요일 08:00이다. 시각은 호출자가 주입한다(기본 검사에서 벽시계를
읽지 않는다 → 테스트가 밤에만 깨지지 않는다, F9).

표의 근거와 범위
----------------
- **2026년**: 평일 휴장 17일 전체(거래일 244일). 독립 마캡 226세션
  (2026-01-02~12-03)과 양방향 차집합 0으로 교차검증됐다(조이 §2.3).
- **2025-12**: 거래소 연말 일정 공지(99303, 2025-12-18)의 12/25·12/31.
- **2015~2024와 2025-01~11**: 검증된 표가 **없다**. 이 구간의 빈 응답은
  ``FAULT``(달력 미보장)로 승격한다 — 추정으로 휴장일을 채우지 않는다.
  G0-L 게이트 L1(11년분 휴장표)이 풀릴 때 ``coverage``·``holidays``에
  **출처와 함께** 추가하면 코드는 그대로 돈다.

출처는 전부 데이터 파일의 ``sources``에 URL로 남아 있고, 각 휴장일이 어느
출처인지 ``source`` 키로 가리킨다.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, time as clock, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Tuple

__all__ = [
    "KstCalendar",
    "KrxCalendar",
    "Coverage",
    "Holiday",
    "EmptyResponse",
    "HOLIDAY",
    "PENDING",
    "FAULT",
    "WEEKEND",
    "TRADING",
    "UNKNOWN",
    "KST",
    "default_calendar",
]

KST = timezone(timedelta(hours=9))
DATA_PATH = Path(__file__).resolve().parent / "krx_calendar_data.json"

#: 하루의 성격. ``UNKNOWN``은 **달력이 보장하지 않는 날**이다(휴장일 수도,
#: 거래일 수도 있다 — 빈 응답을 휴장으로 확정하지 않는다).
WEEKEND = "WEEKEND"
HOLIDAY = "HOLIDAY"
TRADING = "TRADING"
UNKNOWN = "UNKNOWN"

#: 빈 응답의 3분기.
PENDING = "PENDING"
FAULT = "FAULT"

PUBLISH_TIME_DEFAULT = clock(8, 0)


@dataclass(frozen=True)
class Holiday:
    day: date
    reason: str
    source: str


@dataclass(frozen=True)
class Coverage:
    """달력이 보장하는 구간. ``state``는 ``full`` 또는 ``partial``."""

    start: date
    end: date
    state: str
    note: str = ""
    source: str = ""

    def contains(self, day: date) -> bool:
        return self.start <= day <= self.end


@dataclass(frozen=True)
class EmptyResponse:
    """빈 응답 판정 결과. ``kind``는 ``HOLIDAY``/``PENDING``/``FAULT``/``WEEKEND``."""

    kind: str
    day: date
    reason: str

    @property
    def is_holiday(self) -> bool:
        return self.kind == HOLIDAY

    @property
    def is_pending(self) -> bool:
        return self.kind == PENDING

    @property
    def is_fault(self) -> bool:
        return self.kind == FAULT

    def __str__(self) -> str:  # pragma: no cover - 표시용
        return f"{self.day.isoformat()} {self.kind}: {self.reason}"


def _parse_day(value: "str | date") -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value).strip()[:10])


def _parse_clock(value: str) -> clock:
    hour, minute = (int(part) for part in str(value).split(":")[:2])
    return clock(hour, minute)


def _as_kst(value: Optional[datetime]) -> datetime:
    """naive 시각은 KST로 해석한다(이 저장소의 모든 시각은 KST 기준)."""

    if value is None:
        return datetime.now(KST)
    if value.tzinfo is None:
        return value.replace(tzinfo=KST)
    return value.astimezone(KST)


class KrxCalendar:
    """휴장표 + 게시 시각 규칙. 인스턴스는 불변이고 스레드에서 안전하다."""

    def __init__(self, payload: Mapping[str, object]) -> None:
        self.schema = str(payload.get("schema", ""))
        self.updated_at = str(payload.get("updated_at", ""))
        sources = payload.get("sources") or {}
        self.sources: Dict[str, str] = {str(k): str(v) for k, v in dict(sources).items()}

        publish = dict(payload.get("publication") or {})
        self.publish_time = _parse_clock(str(publish.get("publish_time", "08:00")))
        self.publish_rule = str(publish.get("rule", ""))
        self.publish_source = str(publish.get("source", ""))

        self._holidays: Dict[date, Holiday] = {}
        for item in payload.get("holidays") or []:
            entry = dict(item)  # type: ignore[arg-type]
            day = _parse_day(entry["date"])
            self._holidays[day] = Holiday(
                day=day,
                reason=str(entry.get("reason", "")),
                source=str(entry.get("source", "")),
            )

        self.coverage: Tuple[Coverage, ...] = tuple(
            Coverage(
                start=_parse_day(item["from"]),          # type: ignore[index]
                end=_parse_day(item["to"]),              # type: ignore[index]
                state=str(item.get("state", "full")),    # type: ignore[union-attr]
                note=str(item.get("note", "")),          # type: ignore[union-attr]
                source=str(item.get("source", "")),      # type: ignore[union-attr]
            )
            for item in payload.get("coverage") or []
        )
        self._special_days: Dict[date, Dict[str, str]] = {}
        for item in payload.get("special_days") or []:
            entry = dict(item)  # type: ignore[arg-type]
            day = _parse_day(entry["date"])
            self._special_days[day] = {str(k): str(v) for k, v in entry.items() if k != "date"}
        self.not_covered: Mapping[str, object] = dict(payload.get("not_covered") or {})

    # ------------------------------------------------------------------
    # 구성
    # ------------------------------------------------------------------
    @classmethod
    def load(cls, path: "str | Path | None" = None) -> "KrxCalendar":
        target = Path(path) if path is not None else DATA_PATH
        return cls(json.loads(target.read_text(encoding="utf-8")))

    def __repr__(self) -> str:  # pragma: no cover - 표시용
        return (
            f"KrxCalendar(holidays={len(self._holidays)}, "
            f"coverage={[(c.start.isoformat(), c.end.isoformat(), c.state) for c in self.coverage]})"
        )

    # ------------------------------------------------------------------
    # 날짜 판정
    # ------------------------------------------------------------------
    @property
    def holidays(self) -> Tuple[Holiday, ...]:
        return tuple(self._holidays[day] for day in sorted(self._holidays))

    def holiday(self, day: "str | date") -> Optional[Holiday]:
        return self._holidays.get(_parse_day(day))

    def is_weekend(self, day: "str | date") -> bool:
        return _parse_day(day).weekday() >= 5

    def is_holiday(self, day: "str | date") -> bool:
        return _parse_day(day) in self._holidays

    def is_covered(self, day: "str | date") -> bool:
        target = _parse_day(day)
        return any(span.contains(target) for span in self.coverage)

    def status(self, day: "str | date") -> str:
        """``WEEKEND`` / ``HOLIDAY`` / ``TRADING`` / ``UNKNOWN``."""

        target = _parse_day(day)
        if target.weekday() >= 5:
            return WEEKEND
        if target in self._holidays:
            return HOLIDAY
        if self.is_covered(target):
            return TRADING
        return UNKNOWN

    def is_trading_day(self, day: "str | date") -> Optional[bool]:
        """거래일이면 ``True``, 휴장·주말이면 ``False``, **모르면** ``None``."""

        kind = self.status(day)
        if kind == UNKNOWN:
            return None
        return kind == TRADING

    # ------------------------------------------------------------------
    # 게시 시각 (익영업일 08:00)
    # ------------------------------------------------------------------
    def is_published(self, day: "str | date", now: Optional[datetime] = None) -> bool:
        return _as_kst(now) >= self.publication_deadline(day)

    def publication_deadline(self, day: "str | date") -> datetime:
        """그 날의 데이터가 게시됐다고 볼 수 있는 시각 = **다음 거래일 08:00 KST**."""

        target = _parse_day(day)
        return datetime.combine(self.next_trading_day(target), self.publish_time, tzinfo=KST)

    def next_trading_day(self, day: "str | date", *, limit: int = 20) -> date:
        """다음 거래일. 달력이 보장하지 않는 구간은 **주말만** 건너뛴다(보수적 근사)."""

        cursor = _parse_day(day)
        for _ in range(limit):
            cursor += timedelta(days=1)
            if cursor.weekday() >= 5:
                continue
            if cursor in self._holidays:
                continue
            return cursor
        raise ValueError(f"다음 거래일을 찾지 못했다: {day}")

    def classify_empty(self, day: "str | date", now: Optional[datetime] = None) -> EmptyResponse:
        """빈 응답 하나를 ``HOLIDAY`` / ``PENDING`` / ``FAULT`` 로 나눈다.

        - 표에 있는 휴장일 → ``HOLIDAY`` (정상)
        - 거래일이고 게시 시한(익영업일 08:00) 전 → ``PENDING`` (기다린다)
        - 거래일인데 게시 시한이 지났다 → ``FAULT`` (데이터 구멍)
        - 달력에 없는 날 → ``FAULT`` (휴장으로 확정할 근거가 없다)
        """

        target = _parse_day(day)
        kind = self.status(target)
        if kind == WEEKEND:
            return EmptyResponse(WEEKEND, target, "주말 — 호출 대상이 아니다")
        if kind == HOLIDAY:
            holiday = self._holidays[target]
            return EmptyResponse(HOLIDAY, target, f"휴장표 확인: {holiday.reason}")
        moment = _as_kst(now)
        if kind == UNKNOWN:
            return EmptyResponse(
                FAULT,
                target,
                "달력 미보장 — 이 날이 휴장인지 확정할 표가 없다(추정으로 휴장 처리하지 않는다)",
            )
        deadline = self.publication_deadline(target)
        if moment < deadline:
            return EmptyResponse(
                PENDING,
                target,
                f"게시 전 — 직전 거래일 데이터는 {deadline.isoformat(timespec='minutes')} 이후 게시된다",
            )
        return EmptyResponse(
            FAULT,
            target,
            f"거래일인데 데이터가 없다 — 게시 시한 {deadline.isoformat(timespec='minutes')} 이 지났다",
        )

    # ------------------------------------------------------------------
    # 범위 집계 (dry-run 계획·검증용)
    # ------------------------------------------------------------------
    def describe_range(self, start: "str | date", end: "str | date") -> Dict[str, object]:
        """구간의 주말·휴장·거래일·달력미보장 일수."""

        first, last = _parse_day(start), _parse_day(end)
        if last < first:
            raise ValueError(f"끝 날짜가 시작보다 빠르다: {first} > {last}")
        weekends: List[date] = []
        holidays: List[date] = []
        trading: List[date] = []
        unknown: List[date] = []
        cursor = first
        while cursor <= last:
            kind = self.status(cursor)
            if kind == WEEKEND:
                weekends.append(cursor)
            elif kind == HOLIDAY:
                holidays.append(cursor)
            elif kind == TRADING:
                trading.append(cursor)
            else:
                unknown.append(cursor)
            cursor += timedelta(days=1)
        return {
            "start": first,
            "end": last,
            "weekends": weekends,
            "holidays": holidays,
            "trading_days": trading,
            "unknown_days": unknown,
        }

    def trading_days(self, start: "str | date", end: "str | date") -> List[date]:
        """확정 거래일만. 달력 미보장 날짜는 **포함하지 않는다**(``unknown_days``로 따로)."""

        return list(self.describe_range(start, end)["trading_days"])  # type: ignore[arg-type]

    def unknown_days(self, start: "str | date", end: "str | date") -> List[date]:
        return list(self.describe_range(start, end)["unknown_days"])  # type: ignore[arg-type]

    def special_days(self, start: "str | date", end: "str | date") -> List[Dict[str, str]]:
        first, last = _parse_day(start), _parse_day(end)
        result: List[Dict[str, str]] = []
        for day in sorted(self._special_days):
            if first <= day <= last:
                result.append({"date": day.isoformat(), **self._special_days[day]})
        return result

    def source_lines(self, days: Iterable["str | date"] | None = None) -> List[str]:
        """휴장일별 근거 한 줄(보고·로그용). ``days``를 주면 그 날짜만."""

        if days is None:
            picked = self.holidays
        else:
            wanted = {_parse_day(day) for day in days}
            picked = tuple(holiday for holiday in self.holidays if holiday.day in wanted)
        return [
            f"{holiday.day.isoformat()} {holiday.reason} [{holiday.source}] "
            f"{self.sources.get(holiday.source, '')}".strip()
            for holiday in picked
        ]


#: 과거 이름(문서·보고서에서 ``krx_calendar``로 부른다).
KstCalendar = KrxCalendar


@lru_cache(maxsize=1)
def default_calendar() -> KrxCalendar:
    """패키지에 내장된 표(기본 인스턴스). 파일을 읽는 비용은 한 번뿐이다."""

    return KrxCalendar.load()
