"""수집 공통 안전장치 — 일일 호출 카운터 · 체크포인트 · 스로틀 · 재시도 금지.

AF-G0의 백필은 하루에 수천 번 호출한다. 두 원천 모두 **일일 한도**가 있고
(KRX 키당 10,000회 / OpenDART 20,000회), 한도를 넘기면 그날의 나머지 수집이
통째로 죽는다. 조이 레드팀 C1·C2가 요구한 것을 한 파일에 모은다.

1. **일일 호출 카운터** — 80%에서 경고, 95%에서 **정지**. 카운터는 파일로
   남겨 실행이 끊겨도 같은 날 두 번 세지 않는다.
2. **체크포인트** — 완료한 작업 단위(날짜·데이터셋·시장)를 파일에 남긴다.
   중간에 죽어도 다음 실행이 그 단위를 건너뛴다. 매니페스트와 달리
   "휴장으로 확인된 날"처럼 **저장물이 없는 완료**도 기록할 수 있다.
3. **스로틀** — 기본 0.65초 간격. OpenDART는 분당 1,000회를 넘기면 IP가
   1시간 차단되고, KRX도 과도한 호출은 차단 사유다.
4. **재시도 금지** — ``020``(DART 일일 한도 초과)·``429``(KRX 일일 한도 초과)는
   **재시도하지 않는다**. 재시도는 결과를 바꾸지 않고 한도만 더 태운다.

여기의 클래스는 모두 시계·저장 경로를 주입받는다. 그래서 테스트가 실제 시각이나
실제 파일 없이 돌고, 어떤 시각에 실행해도 결과가 같다(F9).
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Callable, List, Mapping, Optional, Sequence, Set

try:  # KST·원자적 교체 재시도는 저장소 계층과 같은 정의를 쓴다
    from .store import KST, replace_with_retry
except ImportError:  # pragma: no cover - 직접 실행
    from datetime import timedelta, timezone

    from store import replace_with_retry  # 직접 실행 시 sys.path에 data/가 있다

    KST = timezone(timedelta(hours=9))

__all__ = [
    "DAILY_LIMITS",
    "DEFAULT_THROTTLE_SECONDS",
    "NO_RETRY_STATUS",
    "CallBudget",
    "CallBudgetExceeded",
    "Checkpoint",
    "Throttle",
    "retry_status_for",
]

#: 원천별 일일 호출 한도 [공표]. 개인 키 기준.
DAILY_LIMITS: Mapping[str, int] = {
    "KRX": 10_000,     # KRX Open API 약관 제8조④ — 키당 1일 10,000회, 초과 시 429
    "DART": 20_000,    # OpenDART — 개인 키 1일 20,000회(83종 합산), 초과 시 status=020
}

#: 조이 C7 권장값. KRX·DART 공통.
DEFAULT_THROTTLE_SECONDS = 0.65

#: 재시도하면 안 되는 상태 코드. 429는 "일일 한도 초과"라 재시도가 무의미하다.
NO_RETRY_STATUS = (429,)

#: 원천별 재시도 허용 상태 코드(5xx만). 429는 두 원천 모두 재시도하지 않는다.
_RETRY_5XX = (500, 502, 503, 504)


def retry_status_for(source: str) -> Sequence[int]:
    """``fetch_with_retry``에 넘길 재시도 상태 코드. 429는 빠져 있다."""

    if source.upper() not in DAILY_LIMITS:
        raise ValueError(f"알 수 없는 원천: {source!r} (가능: {', '.join(DAILY_LIMITS)})")
    return _RETRY_5XX


class CallBudgetExceeded(RuntimeError):
    """일일 호출 한도의 정지선(기본 95%)에 닿았다 — 그날 수집을 멈춘다."""

    def __init__(self, label: str, used: int, capacity: int, stop_ratio: float) -> None:
        self.label = label
        self.used = used
        self.capacity = capacity
        self.stop_ratio = stop_ratio
        super().__init__(
            f"{label} 일일 호출 {used}/{capacity}회 — 정지선 {stop_ratio:.0%}에 닿았다. "
            "오늘은 더 부르지 않는다(한도 초과는 429/020으로 그날 전체를 죽인다)."
        )


def _atomic_write_json(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        "wb", dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp", delete=False
    )
    try:
        with handle:
            handle.write((json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        replace_with_retry(handle.name, path)
    except BaseException:
        # 정리 중 Windows 잠금으로 unlink가 실패해도 원래 예외를 덮어쓰지 않는다.
        try:
            Path(handle.name).unlink(missing_ok=True)
        except OSError:
            pass
        raise


@dataclass
class CallBudget:
    """일일 호출 카운터. 80%에서 한 번 경고하고 95%에서 정지한다.

    ``state_path``를 주면 ``{label, day, used}``를 파일로 남긴다. 같은 날
    재실행하면 이어서 센다(다른 날짜 파일이면 0부터).
    """

    capacity: int
    label: str = "KRX"
    warn_ratio: float = 0.8
    stop_ratio: float = 0.95
    state_path: Optional[Path] = None
    day: Optional[date] = None
    used: int = field(default=0, init=False)
    warnings: List[str] = field(default_factory=list, init=False)
    _warned: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        if self.capacity <= 0:
            raise ValueError(f"capacity는 양수다: {self.capacity}")
        if not 0.0 < self.warn_ratio < self.stop_ratio <= 1.0:
            raise ValueError(
                f"문턱이 이상하다: warn={self.warn_ratio}, stop={self.stop_ratio} (0 < warn < stop <= 1)"
            )
        if self.state_path is not None:
            self.state_path = Path(self.state_path)
        self._sync_day()

    # -- 상태 -----------------------------------------------------------
    @property
    def today(self) -> date:
        return self.day if self.day is not None else datetime.now(KST).date()

    def _sync_day(self) -> None:
        """카운터 날짜가 바뀌면 0으로 돌린다(자정 리셋)."""

        day = self.today
        if self.state_path is None:
            return
        payload = self._load_state()
        if payload and payload.get("day") == day.isoformat() and payload.get("label") == self.label:
            self.used = int(payload.get("used", 0))
        elif payload:
            self.used = 0
            self._save_state()

    def _load_state(self) -> Optional[Mapping[str, object]]:
        if self.state_path is None or not self.state_path.exists():
            return None
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None
        return payload if isinstance(payload, dict) else None

    def _save_state(self) -> None:
        if self.state_path is None:
            return
        _atomic_write_json(
            self.state_path,
            {
                "label": self.label,
                "day": self.today.isoformat(),
                "used": self.used,
                "capacity": self.capacity,
                "updated_at": datetime.now(KST).isoformat(timespec="seconds"),
            },
        )

    # -- 사용 -----------------------------------------------------------
    @property
    def ratio(self) -> float:
        return self.used / self.capacity

    @property
    def remaining(self) -> int:
        return max(0, self.capacity - self.used)

    def would_exceed(self, count: int = 1) -> bool:
        return (self.used + count) > self.capacity

    def check(self) -> None:
        """정지선을 넘었으면 ``CallBudgetExceeded``."""

        if self.ratio >= self.stop_ratio:
            raise CallBudgetExceeded(self.label, self.used, self.capacity, self.stop_ratio)

    def note(self, count: int = 1) -> Optional[str]:
        """호출 ``count``회를 기록한다. 경고 문구가 새로 생기면 그 문자열을 돌려준다.

        **호출 전에** 부른다. 정지선(기본 95%)에 닿는 호출은 기록하지 않고
        ``CallBudgetExceeded``를 올린다 — 한도 초과(429/020)로 그날 전체를
        죽이는 것보다 그날을 멈추는 편이 낫다.
        """

        if count < 0:
            raise ValueError("count는 0 이상이다")
        if count == 0:
            return None
        prospective = self.used + count
        if prospective > self.capacity or prospective / self.capacity >= self.stop_ratio:
            raise CallBudgetExceeded(self.label, prospective, self.capacity, self.stop_ratio)
        self.used = prospective
        self._save_state()
        if self.ratio >= self.warn_ratio and not self._warned:
            self._warned = True
            message = (
                f"{self.label} 일일 호출 {self.used:,}/{self.capacity:,}회 ({self.ratio:.0%}) — "
                f"경고선 {self.warn_ratio:.0%}를 넘었다"
            )
            self.warnings.append(message)
            return message
        return None

    def as_dict(self) -> Mapping[str, object]:
        return {
            "label": self.label,
            "day": self.today.isoformat(),
            "used": self.used,
            "capacity": self.capacity,
            "ratio": round(self.ratio, 4),
        }


@dataclass
class Checkpoint:
    """완료한 작업 단위를 남기는 파일(JSON). 주입한 경로가 없으면 메모리에만 둔다."""

    path: Optional[Path] = None
    label: str = "backfill"
    done: Set[str] = field(default_factory=set)
    meta: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.path is not None:
            self.path = Path(self.path)
            self.load()

    # -- 파일 -----------------------------------------------------------
    def load(self) -> "Checkpoint":
        self.done.clear()
        if self.path is None or not self.path.exists():
            return self
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return self  # 깨진 체크포인트는 "없는 것"으로 본다(매니페스트가 1차 근거)
        if payload.get("label") != self.label:
            return self
        self.done = {str(unit) for unit in payload.get("done", [])}
        self.meta = dict(payload.get("meta", {}))
        return self

    def save(self) -> None:
        if self.path is None:
            return
        _atomic_write_json(
            self.path,
            {
                "label": self.label,
                "done": sorted(self.done),
                "meta": self.meta,
                "updated_at": datetime.now(KST).isoformat(timespec="seconds"),
            },
        )

    # -- 단위 -----------------------------------------------------------
    @staticmethod
    def unit(dataset: str, market: str, day: "str | date") -> str:
        return f"{dataset}/{market}/{str(day)[:10]}"

    def is_done(self, unit: str) -> bool:
        return unit in self.done

    def mark(self, *units: str, save: bool = True) -> None:
        before = len(self.done)
        self.done.update(str(unit) for unit in units)
        if save and len(self.done) != before:
            self.save()

    def mark_day(self, dataset: str, market: str, day: "str | date", *, save: bool = True) -> None:
        self.mark(self.unit(dataset, market, day), save=save)

    def unmark(self, *units: str, save: bool = True) -> None:
        """완료 표시를 지운다 — 저장물이 사라져 표시가 근거를 잃었을 때."""

        before = len(self.done)
        for unit in units:
            self.done.discard(str(unit))
        if save and len(self.done) != before:
            self.save()

    def unmark_prefix(self, prefix: str, *, save: bool = True) -> int:
        """``prefix``로 시작하는 표시를 모두 지우고 지운 개수를 돌려준다."""

        before = len(self.done)
        self.done = {unit for unit in self.done if not unit.startswith(prefix)}
        removed = before - len(self.done)
        if save and removed:
            self.save()
        return removed

    def clear(self, save: bool = True) -> None:
        self.done.clear()
        if save:
            self.save()

    def __len__(self) -> int:  # pragma: no cover - 표시용
        return len(self.done)


@dataclass
class Throttle:
    """호출 사이 최소 간격을 지킨다. 시계·sleep을 주입받아 테스트가 즉시 돈다."""

    interval: float = DEFAULT_THROTTLE_SECONDS
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    _last: Optional[float] = field(default=None, init=False)
    slept: float = field(default=0.0, init=False)

    def __post_init__(self) -> None:
        if self.interval < 0:
            raise ValueError(f"interval은 0 이상이다: {self.interval}")

    def wait(self) -> float:
        """필요하면 잠들고, 이번에 실제로 잔 시간을 돌려준다."""

        if self.interval <= 0:
            return 0.0
        now = self.clock()
        delay = 0.0
        if self._last is not None:
            delay = self.interval - (now - self._last)
            if delay > 0:
                self.sleep(delay)
                self.slept += delay
                now = self.clock()
            else:
                delay = 0.0
        self._last = now
        return delay

    def __call__(self) -> None:
        self.wait()


def budget_for(source: str, *, state_dir: Optional[Path] = None, day: Optional[date] = None) -> CallBudget:
    """원천별 기본 예산(한도·경고/정지 문턱). ``state_dir``을 주면 카운터를 파일로 남긴다."""

    label = source.upper()
    if label not in DAILY_LIMITS:
        raise ValueError(f"알 수 없는 원천: {source!r} (가능: {', '.join(DAILY_LIMITS)})")
    path = Path(state_dir) / f"call_counter_{label.lower()}.json" if state_dir is not None else None
    return CallBudget(capacity=DAILY_LIMITS[label], label=label, state_path=path, day=day)
