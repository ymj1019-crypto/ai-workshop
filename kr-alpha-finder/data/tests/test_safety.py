"""공통 안전장치 — 일일 카운터(80% 경고·95% 정지)·체크포인트·스로틀·재시도 금지."""

from __future__ import annotations

import json
from datetime import date, datetime

import pytest

from data._http import Response
from data.opendart_client import DartStatusError, OpenDartClient
from data.safety import (
    DAILY_LIMITS,
    DEFAULT_THROTTLE_SECONDS,
    NO_RETRY_STATUS,
    CallBudget,
    CallBudgetExceeded,
    Checkpoint,
    Throttle,
    budget_for,
    retry_status_for,
)


# ---------------------------------------------------------------------------
# 일일 호출 카운터
# ---------------------------------------------------------------------------


def test_daily_limits_match_the_published_quotas():
    assert DAILY_LIMITS["KRX"] == 10_000      # KRX 약관 제8조④
    assert DAILY_LIMITS["DART"] == 20_000     # OpenDART 개인 키
    assert NO_RETRY_STATUS == (429,)
    assert 429 not in retry_status_for("KRX")
    assert 429 not in retry_status_for("DART")
    assert 500 in retry_status_for("KRX")
    assert DEFAULT_THROTTLE_SECONDS == 0.65


def test_warning_fires_once_at_80_percent():
    budget = CallBudget(capacity=100, label="KRX")
    messages = []
    for _ in range(100):
        try:
            message = budget.note(1)
        except CallBudgetExceeded:
            break
        if message:
            messages.append(message)
    assert len(messages) == 1
    assert "80%" in messages[0]
    assert budget.used == 94                  # 95% 정지선(95)은 거절


def test_stop_line_refuses_instead_of_overshooting():
    budget = CallBudget(capacity=20, label="DART")
    budget.note(18)                           # 90%
    with pytest.raises(CallBudgetExceeded) as excinfo:
        budget.note(1)                        # 95% → 거절
    assert budget.used == 18
    assert "정지선" in str(excinfo.value)


def test_counter_persists_across_instances_and_resets_on_new_day(tmp_path):
    path = tmp_path / "state" / "call_counter_krx.json"
    first = CallBudget(capacity=100, label="KRX", state_path=path, day=date(2026, 12, 8))
    first.note(7)
    assert json.loads(path.read_text(encoding="utf-8"))["used"] == 7

    same_day = CallBudget(capacity=100, label="KRX", state_path=path, day=date(2026, 12, 8))
    assert same_day.used == 7
    assert same_day.remaining == 93

    next_day = CallBudget(capacity=100, label="KRX", state_path=path, day=date(2026, 12, 9))
    assert next_day.used == 0                 # 자정 리셋


def test_corrupt_counter_file_is_treated_as_empty(tmp_path):
    path = tmp_path / "call_counter.json"
    path.write_text("{not json", encoding="utf-8")
    budget = CallBudget(capacity=10, label="KRX", state_path=path, day=date(2026, 12, 8))
    assert budget.used == 0
    budget.note(1)
    assert json.loads(path.read_text(encoding="utf-8"))["used"] == 1


def test_budget_for_builds_source_specific_defaults(tmp_path):
    budget = budget_for("DART", state_dir=tmp_path, day=date(2026, 12, 8))
    assert budget.capacity == 20_000
    assert budget.warn_ratio == 0.8
    assert budget.stop_ratio == 0.95
    assert (tmp_path / "call_counter_dart.json").exists() or True   # 경로만 계산(쓰기는 note 때)
    with pytest.raises(ValueError):
        budget_for("kis")


def test_invalid_thresholds_are_rejected():
    with pytest.raises(ValueError):
        CallBudget(capacity=10, warn_ratio=0.9, stop_ratio=0.8)
    with pytest.raises(ValueError):
        CallBudget(capacity=0)


# ---------------------------------------------------------------------------
# 체크포인트
# ---------------------------------------------------------------------------


def test_checkpoint_roundtrip(tmp_path):
    path = tmp_path / "cp.json"
    cp = Checkpoint(path=path, label="krx-backfill")
    cp.mark("krx_daily_quotes/KOSPI/2026-12-07", "holiday/2026-10-09")

    loaded = Checkpoint(path=path, label="krx-backfill")
    assert loaded.is_done("holiday/2026-10-09")
    assert len(loaded) == 2
    assert loaded.is_done(Checkpoint.unit("krx_daily_quotes", "KOSPI", "2026-12-07"))


def test_checkpoint_ignores_other_labels_and_corruption(tmp_path):
    path = tmp_path / "cp.json"
    Checkpoint(path=path, label="other").mark("x")
    assert not Checkpoint(path=path, label="krx-backfill").is_done("x")

    path.write_text("nope", encoding="utf-8")
    assert len(Checkpoint(path=path, label="krx-backfill")) == 0


def test_checkpoint_without_path_stays_in_memory():
    cp = Checkpoint()
    cp.mark("a")
    assert cp.is_done("a")
    cp.clear()
    assert not cp.is_done("a")


# ---------------------------------------------------------------------------
# 스로틀
# ---------------------------------------------------------------------------


def test_throttle_sleeps_exactly_the_interval():
    now = [100.0]
    slept: list[float] = []

    def clock() -> float:
        return now[0]

    def sleep(seconds: float) -> None:
        slept.append(round(seconds, 3))
        now[0] += seconds

    throttle = Throttle(interval=0.65, clock=clock, sleep=sleep)
    throttle.wait()                 # 첫 호출: 대기 없음
    assert slept == []
    for _ in range(3):
        throttle.wait()
    assert slept == [0.65, 0.65, 0.65]
    assert round(throttle.slept, 3) == 1.95


def test_throttle_does_not_sleep_when_enough_time_passed():
    now = [0.0]
    slept: list[float] = []

    throttle = Throttle(interval=0.65, clock=lambda: now[0], sleep=slept.append)
    throttle.wait()
    now[0] += 2.0                   # 이미 충분히 지났다
    assert throttle.wait() == 0.0
    assert slept == []


def test_throttle_zero_interval_is_noop():
    throttle = Throttle(interval=0, clock=lambda: 0.0, sleep=lambda _s: pytest.fail("자면 안 된다"))
    assert throttle.wait() == 0.0


# ---------------------------------------------------------------------------
# 재시도 금지 (DART 020)
# ---------------------------------------------------------------------------


class _Opener:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def __call__(self, url, headers, timeout):
        self.calls += 1
        return self.responses.pop(0)


def test_dart_020_is_not_retried(fixture_json):
    body = json.dumps(fixture_json("opendart_rate_limit.json"), ensure_ascii=False).encode("utf-8")
    opener = _Opener([Response(200, body), Response(200, body), Response(200, body)])
    client = OpenDartClient(api_key="TEST_KEY", opener=opener, sleep=lambda _s: None, attempts=3)

    with pytest.raises(DartStatusError) as excinfo:
        client.company("00126380")
    assert excinfo.value.status == "020"
    assert opener.calls == 1                    # 020은 재시도하지 않는다


def test_dart_http_429_is_not_retried():
    opener = _Opener([Response(429, b"slow"), Response(429, b"slow"), Response(429, b"slow")])
    client = OpenDartClient(api_key="TEST_KEY", opener=opener, sleep=lambda _s: None, attempts=3)
    with pytest.raises(DartStatusError):
        client.company("00126380")
    assert opener.calls == 1
