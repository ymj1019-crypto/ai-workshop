"""최소 HTTP GET + 재시도 — KRX·OpenDART 클라이언트가 함께 쓴다.

표준 라이브러리만 쓴다(requests 의존 없음). 두 원천 모두 응답 본문이
작아서 스트리밍이 필요 없고, 실패 처리는 "상태 코드는 값으로 돌려주고
네트워크 단절만 예외로 올린다"는 한 가지 규칙으로 통일한다.

- 4xx/5xx: ``Response``로 돌려준다. 해석은 각 클라이언트가 한다
  (401/403은 키 오류, 5xx/429는 재시도, 나머지는 오류).
- 연결 실패·타임아웃: ``TransportError``.
- 재시도: 429/5xx와 ``TransportError``에만, 지수 백오프(결정적, 지터 없음).
  키가 틀린 4xx를 반복 호출하지 않는 것이 중요하다 — 호출 한도를 태운다.

테스트는 ``opener``와 ``sleep``을 주입해 네트워크·대기 없이 돈다.
"""

from __future__ import annotations

import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Mapping, Optional, Sequence, Tuple

__all__ = [
    "RETRY_STATUS",
    "Response",
    "TransportError",
    "Opener",
    "default_opener",
    "fetch_with_retry",
]

# 재시도해 볼 가치가 있는 상태 코드. 401/403/404는 여기 없다.
RETRY_STATUS: Tuple[int, ...] = (429, 500, 502, 503, 504)

USER_AGENT = "kr-alpha-finder/af-v2 (+https://github.com/ymj1019-crypto/ai-workshop)"


@dataclass(frozen=True)
class Response:
    """HTTP 응답 한 건. ``body``는 디코딩 전 바이트 그대로."""

    status: int
    body: bytes
    headers: Mapping[str, str] = field(default_factory=dict)
    url: str = ""

    def text(self, encoding: str = "utf-8") -> str:
        return self.body.decode(encoding, errors="replace")


class TransportError(RuntimeError):
    """HTTP 응답 자체를 받지 못했다(연결 실패·타임아웃·DNS)."""

    def __init__(self, message: str, *, url: str = "") -> None:
        self.url = url
        super().__init__(f"{message} (url={url})" if url else message)


# opener(url, headers, timeout) -> Response
Opener = Callable[[str, Mapping[str, str], float], Response]


def default_opener(url: str, headers: Mapping[str, str], timeout: float) -> Response:
    """urllib로 GET 한 번. HTTP 오류는 예외가 아니라 ``Response``로 돌려준다."""

    merged = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    merged.update(headers or {})
    request = urllib.request.Request(url, headers=dict(merged), method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return Response(
                status=int(getattr(response, "status", 0) or response.getcode()),
                body=response.read(),
                headers=dict(response.headers.items()),
                url=url,
            )
    except urllib.error.HTTPError as exc:  # 4xx/5xx도 본문을 남긴다
        try:
            body = exc.read()
        except Exception:  # pragma: no cover - 본문을 못 읽어도 상태는 안다
            body = b""
        return Response(
            status=int(exc.code),
            body=body,
            headers={k: v for k, v in (exc.headers or {}).items()},
            url=url,
        )
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise TransportError(f"{type(exc).__name__}: {reason}", url=url) from exc


def fetch_with_retry(
    url: str,
    *,
    headers: Optional[Mapping[str, str]] = None,
    timeout: float = 30.0,
    attempts: int = 3,
    backoff: float = 0.5,
    max_backoff: float = 15.0,
    retry_status: Sequence[int] = RETRY_STATUS,
    opener: Optional[Opener] = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Response:
    """GET with exponential backoff on 429/5xx and transport failures.

    ``attempts``는 **총 시도 횟수**다(1이면 재시도 없음). 재시도를 다 쓰고도
    5xx면 마지막 ``Response``를 그대로 돌려주고, 연결 실패면
    ``TransportError``를 올린다. 상태 코드 해석은 호출자 몫이다.
    """

    total = max(1, int(attempts))
    op = opener or default_opener
    last_error: Optional[TransportError] = None
    delay = max(0.0, float(backoff))

    for attempt in range(1, total + 1):
        try:
            response = op(url, dict(headers or {}), timeout)
        except TransportError as exc:
            last_error = exc
            response = None
        else:
            if response.status not in retry_status:
                return response
            if attempt == total:
                return response

        if attempt < total:
            sleep(delay)
            delay = min(delay * 2, max_backoff)

    # 여기까지 왔다면 마지막 시도가 TransportError였다.
    assert last_error is not None
    raise last_error
