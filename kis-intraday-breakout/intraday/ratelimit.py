"""KIS 호출 유량 제어 — TokenBucket·최소 간격·전역 쿨다운·지수 백오프·감시/스캔 버킷 분리.

스캐너(시장 전체 순위 조회)가 `EGW00201`(초당 거래건수 초과)을 내지 않도록 모든 조회
호출 앞에 **단일 지점**으로 세운다. 기본값은 `live_share` 6/s·burst 2 (KRX 섀도와 같은
앱키를 쓴다고 보고 실전 18/s 의 1/3 만 쓰는 보수적 버킷), 호출 간 최소 120ms(KIS 권고
100~150ms), 재시도는 1·2·4초(+지터, 상한 5초) 최대 3회다.

감시/스캔 버킷 분리(뮤즈 레드팀 P0 #2)
  * `make_pacers(api_cfg)` → (watch_pacer, scan_pacer). 같은 `CallGate`(최소 간격·전역
    쿨다운·쿨다운 공유 파일)를 쓰하, 버킷은 따로다: 감시 `watch_rate_per_sec`(기본 4/s) ·
    스캔 `scan_rate_per_sec`(기본 2/s). 합 = 전체 `rate_per_sec`(6/s).
  * 스캔 프로세스가 30콜을 몰아 써도 감시 프로세스의 4/s 예약분은 밀리지 않는다.
  * `EGW00201`·HTTP 429 를 받으면 `CallGate.note_rate_limited()` 가 프로세스 전역 쿨다운
    (기본 1초)을 걸고, `cooldown_file` 이 있으면 `{"until": epoch}` 을 써서 다른 프로세스도
    같은 쿨다운을 본다.
"""
from __future__ import annotations

import json
import os
import random
import tempfile
import time
from pathlib import Path

RETRY_MSG_CODES = frozenset({"EGW00201", "EGW00300"})
TOKEN_MSG_CODES = frozenset({"EGW00123"})
BACKOFF_BASE_S = 1.0
JITTER_MAX_S = 0.25


class TokenBucket:
    """초당 `rate` 토큰, 순간 최대 `burst` 토큰을 허용하는 버킷."""

    def __init__(self, rate: float, burst: int, *, clock=None, sleeper=None):
        if rate <= 0:
            raise ValueError("rate 는 0보다 커야 합니다.")
        if burst <= 0:
            raise ValueError("burst 는 0보다 커야 합니다.")
        self.rate = float(rate)
        self.burst = float(burst)
        self._clock = clock or time.monotonic
        self._sleep = sleeper or time.sleep
        self._tokens = float(burst)
        self._last = self._clock()

    def _refill(self) -> None:
        now = self._clock()
        elapsed = now - self._last
        if elapsed > 0:
            self._tokens = min(self.burst, self._tokens + elapsed * self.rate)
            self._last = now

    def try_acquire(self, tokens: int = 1) -> bool:
        if tokens > self.burst:
            raise ValueError("burst 보다 큰 토큰은 한 번에 받을 수 없습니다.")
        self._refill()
        if self._tokens >= tokens:
            self._tokens -= tokens
            return True
        return False

    def acquire(self, tokens: int = 1) -> float:
        """토큰을 얻을 때까지 기다렸다 깬다. 실제로 기다린 시간(초)을 돌려준다."""
        if tokens > self.burst:
            raise ValueError("burst 보다 큰 토큰은 한 번에 받을 수 없습니다.")
        waited = 0.0
        while True:
            self._refill()
            if self._tokens >= tokens:
                self._tokens -= tokens
                return waited
            need = (tokens - self._tokens) / self.rate
            if need <= 0:
                need = 1.0 / self.rate
            self._sleep(need)
            waited += need


class CallGate:
    """최소 간격 + 전역 쿨다운 — 여러 버킷(감시·스캔)이 공유하는 문."""

    def __init__(self, *, min_spacing_ms: int = 120, cooldown_s: float = 1.0,
                 cooldown_file: str | Path | None = None, clock=None, sleeper=None):
        self._clock = clock or time.monotonic
        self._sleep = sleeper or time.sleep
        self.min_spacing_s = max(0.0, float(min_spacing_ms) / 1000.0)
        self.cooldown_s = float(cooldown_s)
        self.cooldown_file = Path(cooldown_file) if cooldown_file else None
        self._last_call: float | None = None
        self._cooldown_until = 0.0
        self.cooldown_events = 0
        self.sleep_total = 0.0

    def _file_until(self) -> float:
        if self.cooldown_file is None:
            return 0.0
        try:
            data = json.loads(self.cooldown_file.read_text(encoding="utf-8"))
            return float(data.get("until") or 0.0)
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            return 0.0

    def _write_file(self, until: float) -> None:
        if self.cooldown_file is None:
            return
        try:
            self.cooldown_file.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=str(self.cooldown_file.parent),
                                       prefix=self.cooldown_file.name, suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"until": float(until), "set_at": float(self._clock())}, handle)
            os.replace(tmp, self.cooldown_file)
        except OSError:
            pass

    def note_rate_limited(self, retry_after_s: float = 0.0) -> None:
        """EGW00201·HTTP 429 수신 — 전체 다음 호출을 최소 cooldown_s 쉽게 한다."""
        self.cooldown_events += 1
        now = self._clock()
        until = now + max(self.cooldown_s, float(retry_after_s or 0.0))
        if until > self._cooldown_until:
            self._cooldown_until = until
        self._last_call = now
        if self.cooldown_file is not None:
            self._write_file(max(self._cooldown_until, self._file_until()))

    def wait(self) -> float:
        """쿨다운(공유 파일 포함)과 최소 간격을 지키고, 기다린 시간(초)을 돌려준다."""
        slept = 0.0
        now = self._clock()
        until = max(self._cooldown_until, self._file_until())
        if until > now:
            gap = until - now
            self._sleep(gap)
            slept += gap
            now = self._clock()
            self._cooldown_until = max(self._cooldown_until, until)
        if self._last_call is not None and self.min_spacing_s > 0:
            gap = self._last_call + self.min_spacing_s - now
            if gap > 0:
                self._sleep(gap)
                slept += gap
        self._last_call = self._clock()
        self.sleep_total += slept
        return slept


class CallPacer:
    """버킷 하나 + (공유 가능한) 문. 모든 KIS 호출이 `call(fn)` 앞에 선다."""

    def __init__(self, *, rate: float = 6.0, burst: int = 2, min_spacing_ms: int = 120,
                 cooldown_s: float = 1.0, gate: CallGate | None = None,
                 cooldown_file: str | Path | None = None, clock=None, sleeper=None):
        self._clock = clock or time.monotonic
        self._sleep = sleeper or time.sleep
        self.gate = gate or CallGate(min_spacing_ms=min_spacing_ms, cooldown_s=cooldown_s,
                                     cooldown_file=cooldown_file, clock=self._clock,
                                     sleeper=self._sleep)
        self.bucket = TokenBucket(rate=rate, burst=burst, clock=self._clock,
                                  sleeper=self._sleep)
        self.sleep_total = 0.0
        self.retry_delays: list[float] = []

    @classmethod
    def from_config(cls, api_cfg, *, clock=None, sleeper=None,
                    cooldown_file: str | Path | None = None) -> "CallPacer":
        return cls(rate=api_cfg.rate_per_sec, burst=api_cfg.burst,
                   min_spacing_ms=api_cfg.min_spacing_ms, cooldown_s=api_cfg.cooldown_s,
                   cooldown_file=cooldown_file, clock=clock, sleeper=sleeper)

    @property
    def cooldown_events(self) -> int:
        return self.gate.cooldown_events

    @property
    def cooldown_s(self) -> float:
        return self.gate.cooldown_s

    def note_rate_limited(self, retry_after_s: float = 0.0) -> None:
        self.gate.note_rate_limited(retry_after_s)

    def wait(self) -> float:
        bucket_sleep = self.bucket.acquire(1)
        gate_sleep = self.gate.wait()
        self.sleep_total += bucket_sleep + gate_sleep
        return bucket_sleep + gate_sleep

    def call(self, fn):
        self.wait()
        return fn()


def make_pacers(api_cfg, *, clock=None, sleeper=None,
                cooldown_file: str | Path | None = None) -> tuple[CallPacer, CallPacer]:
    """감시(watch)·스캔(scan) 버킷을 분리해 만든다 — 같은 문(최소 간격·전역 쿨다운) 공유.

    감시 버킷이 우선 예약분(`watch_rate_per_sec`, 기본 4/s)을 갖고, 스캔은
    `scan_rate_per_sec`(기본 2/s)만 쓴다. 둘의 합은 전체 `rate_per_sec` 이하다(설정 검증).
    """
    gate = CallGate(min_spacing_ms=api_cfg.min_spacing_ms, cooldown_s=api_cfg.cooldown_s,
                    cooldown_file=cooldown_file, clock=clock, sleeper=sleeper)
    watch = CallPacer(rate=api_cfg.watch_rate_per_sec, burst=api_cfg.burst, gate=gate,
                      clock=clock, sleeper=sleeper)
    scan = CallPacer(rate=api_cfg.scan_rate_per_sec, burst=api_cfg.burst, gate=gate,
                     clock=clock, sleeper=sleeper)
    return watch, scan


class PacedTransport:
    """`ReadOnlyTransport` 를 감싸 매 호출 전에 지정 버킷(감시 우선)을 거치게 한다."""

    def __init__(self, transport, pacer: CallPacer):
        self.transport = transport
        self.pacer = pacer

    def __call__(self, *args, **kwargs):
        return self.pacer.call(lambda: self.transport(*args, **kwargs))

    def __getattr__(self, name):
        return getattr(self.transport, name)


def backoff_delay(attempt: int, cap: float = 5.0, rand=None) -> float:
    """지수 백오프 + 지터 — attempt 0부터: 1·2·4초(상한 cap) + uniform(0, 0.25)."""
    rng = rand or random
    low = min(float(cap), float(BACKOFF_BASE_S) * (2 ** int(attempt)))
    jitter = rng.uniform(0.0, JITTER_MAX_S) if hasattr(rng, "uniform") else 0.0
    return min(float(cap), low + jitter)


def is_retryable(exc: BaseException) -> bool:
    """EGW00201·EGW00300·HTTP 429·5xx 만 재시도한다(조회 한정). 토큰 만료는 별도 처리."""
    msg_cd = str(getattr(exc, "msg_cd", "") or "").upper()
    if msg_cd in TOKEN_MSG_CODES:
        return False
    if msg_cd in RETRY_MSG_CODES:
        return True
    status = getattr(exc, "http_status", None)
    if status == 429 or (isinstance(status, int) and status >= 500):
        return True
    return bool(getattr(exc, "retryable", False))


def call_with_retry(fn, pacer: CallPacer, *, max_retries: int = 3, cap: float = 5.0,
                    sleeper=None, rand=None, retryable=None):
    """`pacer.call(fn)` 을 재시도 가능한 오류에 한해 지수 백오프로 다시 부른다.

    유량 오류를 받으면 `pacer.note_rate_limited()` 로 전역 쿨다운을 걸고, 시도 사이에는
    `backoff_delay` 만큼 쉰다. 재시도를 다 쓰면 마지막 예외를 그대로 던진다.
    """
    sleep = sleeper or time.sleep
    check = retryable or is_retryable
    attempt = 0
    while True:
        try:
            return pacer.call(fn)
        except Exception as exc:  # noqa: BLE001 — 분류 후 재던짐
            if not check(exc):
                raise
            pacer.note_rate_limited()
            if attempt >= int(max_retries):
                raise
            delay = backoff_delay(attempt, cap=cap, rand=rand)
            pacer.retry_delays.append(delay)
            sleep(delay)
            attempt += 1
