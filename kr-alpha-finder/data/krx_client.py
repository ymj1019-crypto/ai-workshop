"""KRX Open API 클라이언트 — AF-G0의 지수·일별 시세·종목 마스터 원천.

승인된 7개 서비스만 호출한다. ``ENDPOINTS``에 없는 경로는 URL조차 만들지 않고
``KRXEndpointError``로 거절한다 — 이 모듈은 "전체 시장 데이터 수집기"가 아니라
AF-G0에 필요한 세 가지 데이터셋의 얇은 수집기다.

세 가지가 이 클라이언트의 핵심 계약이다.

1. **키는 환경변수에서만.** ``KRX_AUTH_KEY``. 하드코딩·출력·리포지토리 저장 금지.
   ``repr``에도 값이 나오지 않는다.
2. **빈 배열의 뜻은 데이터셋마다 다르다.** 일별 시세·지수는 주말·공휴일에
   HTTP 200 + ``{"OutBlock_1": []}``를 준다 → 휴장이다. 반면 종목 마스터
   (``sto/*_isu_base_info``)는 휴장일에도 **직전 거래일 상장 목록**을 그대로
   돌려주고, 당일 장중에는 아직 게시 전이라 빈 배열이 온다. 그래서
   ``Endpoint.empty_is_holiday``가 데이터셋별로 다르고, 마스터의 빈 응답은
   ``KRXEmptyResponseError``(휴장 아님)로 구분한다.
3. **값은 문자열 그대로.** KRX는 숫자도 문자열로 주고, 지수 통합 행처럼 일부 열이
   빈 문자열인 행이 섞인다(예: ``코스닥 (외국주포함)``의 ``CLSPRC_IDX``).
   여기서 float로 캐스팅하면 ""가 NaN이 되고 NaN이 PIT 비교로 새어 들어간다.
   캐스팅은 분석 계층이 스키마와 함께 명시적으로 한다.

종목 마스터는 **기준일 시점의 상장 유니버스**다(실측: 2026-12-07 코스피 935종목,
2015-01-02 899종목, 2015년 스냅샷에 2015-01-02 이후 상장 종목 0건).
그래서 ``basDd``가 필수이고, AF-G0의 PIT 유니버스 멤버십이 이 엔드포인트에서
나온다. 날짜 없이 호출하면 빈 배열이 온다(실측).

날짜는 ``basDd=YYYYMMDD`` 하나뿐이다. 그 외 파라미터는 쓰지 않는다.

날짜는 ``basDd=YYYYMMDD`` 하나뿐이다. 그 외 파라미터는 쓰지 않는다.
"""

from __future__ import annotations

import json
import os
import time
import urllib.parse
from dataclasses import dataclass
from datetime import date, datetime
from typing import Callable, Dict, Mapping, Optional, Sequence, Tuple

try:  # 패키지로 쓸 때 (pytest, python -m data.backfill)
    from ._http import Opener, Response, fetch_with_retry
    from .safety import retry_status_for
except ImportError:  # pragma: no cover - `python3 data/backfill.py` 직접 실행
    from _http import Opener, Response, fetch_with_retry
    from safety import retry_status_for


BASE_URL = "https://data-dbg.krx.co.kr"

INDEX_DATASET = "krx_index_series"
QUOTES_DATASET = "krx_daily_quotes"
MASTER_DATASET = "krx_stock_master"

DATASETS: Tuple[str, ...] = (QUOTES_DATASET, INDEX_DATASET, MASTER_DATASET)

DATASET_LABELS: Mapping[str, str] = {
    QUOTES_DATASET: "일별 시세(종목)",
    INDEX_DATASET: "지수 시계열",
    MASTER_DATASET: "종목 마스터",
}


# ---------------------------------------------------------------------------
# errors
# ---------------------------------------------------------------------------


class KRXError(RuntimeError):
    """KRX 수집 계층의 모든 오류의 뿌리."""


class KRXAuthError(KRXError):
    """키가 없거나 거부됐다(401/403). 재시도해도 결과가 바뀌지 않는 오류."""


class KRXEndpointError(KRXError):
    """승인되지 않은 엔드포인트. 이 클라이언트는 7개 밖으로 나가지 않는다."""


class KRXHTTPError(KRXError):
    """200이 아닌 응답. ``status``·``endpoint``·``body`` 일부를 보관한다."""

    def __init__(self, status: int, endpoint: str, body: bytes = b"") -> None:
        self.status = int(status)
        self.endpoint = endpoint
        snippet = body[:300].decode("utf-8", errors="replace") if body else ""
        message = f"KRX HTTP {self.status} for {endpoint}"
        if snippet:
            message = f"{message}: {snippet}"
        super().__init__(message)


class KRXResponseError(KRXError):
    """200이지만 본문이 기대한 JSON/``OutBlock_1``이 아니다."""


class KRX_TradingDayError(KRXError):
    """엄격 모드에서 빈 응답을 만났다 — 휴장일이므로 이 날짜는 건너뛴다."""

    def __init__(self, endpoint: str, bas_dd: str) -> None:
        self.endpoint = endpoint
        self.bas_dd = bas_dd
        super().__init__(f"{endpoint} {bas_dd}: 거래일이 아니다(빈 응답 = 휴장)")


class KRXEmptyResponseError(KRXError):
    """날짜와 무관한 엔드포인트(종목 마스터)가 빈 응답을 줬다 — 데이터 이상."""


# ---------------------------------------------------------------------------
# endpoints
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Endpoint:
    """승인된 서비스 한 건.

    ``empty_is_holiday=True``면 빈 응답이 휴장을 뜻한다(일별 시세·지수).
    ``False``(종목 마스터)면 빈 응답은 "아직 게시 전" 같은 데이터 부재다.
    """

    key: str          # 예: "idx_kosdaq_dd_trd" — 승인 목록의 식별자
    path: str         # 예: "idx/kosdaq_dd_trd"
    dataset: str
    market: str       # KOSPI / KOSDAQ / KRX
    empty_is_holiday: bool = True

    @property
    def url_path(self) -> str:
        return f"/svc/apis/{self.path}"


ENDPOINTS: Mapping[str, Endpoint] = {
    endpoint.key: endpoint
    for endpoint in (
        Endpoint("idx_kospi_dd_trd", "idx/kospi_dd_trd", INDEX_DATASET, "KOSPI"),
        Endpoint("idx_kosdaq_dd_trd", "idx/kosdaq_dd_trd", INDEX_DATASET, "KOSDAQ"),
        Endpoint("idx_krx_dd_trd", "idx/krx_dd_trd", INDEX_DATASET, "KRX"),
        Endpoint("sto_stk_bydd_trd", "sto/stk_bydd_trd", QUOTES_DATASET, "KOSPI"),
        Endpoint("sto_ksq_bydd_trd", "sto/ksq_bydd_trd", QUOTES_DATASET, "KOSDAQ"),
        Endpoint("sto_stk_isu_base_info", "sto/stk_isu_base_info", MASTER_DATASET, "KOSPI", empty_is_holiday=False),
        Endpoint("sto_ksq_isu_base_info", "sto/ksq_isu_base_info", MASTER_DATASET, "KOSDAQ", empty_is_holiday=False),
    )
}


def endpoints_for(dataset: str) -> Tuple[Endpoint, ...]:
    """데이터셋에 속한 엔드포인트들(선언 순서 유지)."""

    if dataset not in DATASETS:
        raise KRXEndpointError(f"알 수 없는 데이터셋: {dataset!r} (가능: {', '.join(DATASETS)})")
    return tuple(ep for ep in ENDPOINTS.values() if ep.dataset == dataset)


def resolve_endpoint(endpoint: "Endpoint | str") -> Endpoint:
    if isinstance(endpoint, Endpoint):
        if endpoint.key not in ENDPOINTS:
            raise KRXEndpointError(f"승인되지 않은 엔드포인트: {endpoint.path!r}")
        return ENDPOINTS[endpoint.key]
    if not isinstance(endpoint, str):
        raise KRXEndpointError(f"엔드포인트는 Endpoint 또는 str 이어야 한다: {endpoint!r}")
    try:
        return ENDPOINTS[endpoint]
    except KeyError:
        raise KRXEndpointError(
            f"승인되지 않은 엔드포인트: {endpoint!r} (승인: {', '.join(ENDPOINTS)})"
        ) from None


# ---------------------------------------------------------------------------
# dates
# ---------------------------------------------------------------------------


def normalize_bas_dd(value: "str | date | datetime") -> str:
    """``YYYYMMDD`` 8자리 문자열로 정규화한다. 그 외는 ``ValueError``."""

    if isinstance(value, datetime):
        return value.strftime("%Y%m%d")
    if isinstance(value, date):
        return value.strftime("%Y%m%d")
    if isinstance(value, str):
        text = value.strip()
        for fmt in ("%Y%m%d", "%Y-%m-%d"):
            try:
                return datetime.strptime(text, fmt).strftime("%Y%m%d")
            except ValueError:
                continue
        raise ValueError(f"날짜 형식이 아니다(YYYYMMDD 또는 YYYY-MM-DD): {value!r}")
    raise ValueError(f"날짜 타입이 아니다: {type(value).__name__}")


def is_weekend(value: "str | date | datetime") -> bool:
    """백필이 호출을 아끼기 위한 로컬 판정. 공휴일은 서버 응답으로만 안다."""

    if isinstance(value, (date, datetime)):
        day = value
    else:
        day = datetime.strptime(normalize_bas_dd(value), "%Y%m%d").date()
    return day.weekday() >= 5


# ---------------------------------------------------------------------------
# parsing
# ---------------------------------------------------------------------------


def parse_outblock(body: bytes) -> Tuple[Dict[str, str], ...]:
    """``{"OutBlock_1": [{...}]}`` → 행 튜플. 빈 배열은 빈 튜플."""

    if not body or not body.strip():
        raise KRXResponseError("빈 응답 본문 (JSON이 아니다)")
    try:
        payload = json.loads(body.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        snippet = body[:200].decode("utf-8", errors="replace")
        raise KRXResponseError(f"JSON 파싱 실패: {exc} / body={snippet!r}") from exc

    if not isinstance(payload, dict):
        raise KRXResponseError(f"최상위가 객체가 아니다: {type(payload).__name__}")
    if "OutBlock_1" not in payload:
        raise KRXResponseError(f"OutBlock_1 이 없다 (keys={sorted(payload)})")

    rows = payload["OutBlock_1"]
    if rows is None:
        raise KRXResponseError("OutBlock_1 이 null 이다")
    if not isinstance(rows, list):
        raise KRXResponseError(f"OutBlock_1 이 배열이 아니다: {type(rows).__name__}")

    parsed: list[Dict[str, str]] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise KRXResponseError(f"OutBlock_1[{index}] 가 객체가 아니다")
        parsed.append({str(k): "" if v is None else str(v) for k, v in row.items()})
    return tuple(parsed)


# ---------------------------------------------------------------------------
# results
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DailyPage:
    """기준일 하루치 응답. ``is_trading_day``가 False면 저장하지 않는다."""

    endpoint: Endpoint
    bas_dd: str
    rows: Tuple[Dict[str, str], ...]

    @property
    def is_trading_day(self) -> bool:
        return bool(self.rows)

    @property
    def is_holiday(self) -> bool:
        """빈 응답이 휴장을 뜻하는 데이터셋에서만 True."""

        return not self.rows and self.endpoint.empty_is_holiday

    @property
    def row_count(self) -> int:
        return len(self.rows)

    @property
    def dataset(self) -> str:
        return self.endpoint.dataset

    @property
    def market(self) -> str:
        return self.endpoint.market


# ---------------------------------------------------------------------------
# client
# ---------------------------------------------------------------------------


class KRXClient:
    """KRX Open API 얇은 클라이언트.

    ``auth_key``를 주지 않으면 환경변수 ``KRX_AUTH_KEY``를 읽는다. 없으면
    요청을 보내기 전에 ``KRXAuthError``로 멈춘다 — 키 없는 401을 호출 한도로
    태우지 않기 위해서다.
    """

    def __init__(
        self,
        auth_key: Optional[str] = None,
        *,
        base_url: str = BASE_URL,
        timeout: float = 30.0,
        attempts: int = 3,
        backoff: float = 0.5,
        opener: Optional[Opener] = None,
        sleep: Callable[[float], None] = time.sleep,
        retry_status: Sequence[int] = retry_status_for("KRX"),
        throttle: Optional[object] = None,
        budget: Optional[object] = None,
    ) -> None:
        key = (auth_key if auth_key is not None else os.environ.get("KRX_AUTH_KEY", "")).strip()
        if not key:
            raise KRXAuthError(
                "KRX_AUTH_KEY 가 없다. 환경변수로 설정하라 "
                "(예: set -a; . /workspace/.secrets/krx.env; set +a)."
            )
        self._auth_key = key
        self.base_url = base_url.rstrip("/")
        self.timeout = float(timeout)
        self.attempts = max(1, int(attempts))
        self.backoff = float(backoff)
        self._opener = opener
        self._sleep = sleep
        # 429는 **일일 한도 초과**다 — 재시도하면 한도만 더 태운다(조이 C2).
        self.retry_status = tuple(retry_status)
        self._throttle = throttle   # .wait()를 가진 객체(0.65초 스로틀)
        self._budget = budget       # .note()를 가진 객체(일일 카운터)

    # -- 안전한 표현 ------------------------------------------------------
    def __repr__(self) -> str:  # pragma: no cover - 표시용
        return f"KRXClient(base_url={self.base_url!r}, auth_key=***, attempts={self.attempts})"

    @property
    def masked_key(self) -> str:
        """로그에 남길 수 있는 형태(끝 4자리만)."""
        return "***" + self._auth_key[-4:] if len(self._auth_key) > 4 else "***"

    # -- 요청 ------------------------------------------------------------
    def _url(self, endpoint: Endpoint, bas_dd: str) -> str:
        url = f"{self.base_url}{endpoint.url_path}"
        return f"{url}?{urllib.parse.urlencode({'basDd': bas_dd})}"

    def _get(self, endpoint: Endpoint, bas_dd: str) -> Response:
        url = self._url(endpoint, bas_dd)
        if self._throttle is not None:
            self._throttle.wait()
        if self._budget is not None:
            self._budget.note(1)
        response = fetch_with_retry(
            url,
            headers={"AUTH_KEY": self._auth_key},
            timeout=self.timeout,
            attempts=self.attempts,
            backoff=self.backoff,
            opener=self._opener,
            sleep=self._sleep,
            retry_status=self.retry_status,
        )
        if response.status in (401, 403):
            raise KRXAuthError(
                f"KRX가 키를 거부했다(HTTP {response.status}, {endpoint.path}). "
                "KRX_AUTH_KEY 값과 승인 서비스 목록을 확인하라."
            )
        if response.status != 200:
            raise KRXHTTPError(response.status, endpoint.path, response.body)
        return response

    # -- 공개 API --------------------------------------------------------
    def fetch_daily(self, endpoint: "Endpoint | str", bas_dd: "str | date | datetime") -> DailyPage:
        """기준일 응답.

        일별 시세·지수의 빈 배열은 휴장(``is_holiday``)이라는 정상 결과다.
        종목 마스터의 빈 배열은 게시 전·데이터 부재이므로
        ``KRXEmptyResponseError``로 올린다 — 휴장으로 오인해 조용히 건너뛰면
        PIT 유니버스에 구멍이 생긴다.
        """

        resolved = resolve_endpoint(endpoint)
        normalized = normalize_bas_dd(bas_dd)
        response = self._get(resolved, normalized)
        rows = parse_outblock(response.body)
        if not rows and not resolved.empty_is_holiday:
            raise KRXEmptyResponseError(
                f"{resolved.path}?basDd={normalized}: 빈 응답. "
                "종목 마스터는 휴장일에도 직전 상장 목록을 주므로 이건 데이터 부재다"
                "(당일 장중이면 아직 게시 전일 수 있다)."
            )
        return DailyPage(endpoint=resolved, bas_dd=normalized, rows=rows)

    def fetch(self, endpoint: "Endpoint | str", bas_dd: "str | date | datetime"):
        """``fetch_daily``의 별칭(엔드포인트 종류와 무관하게 같은 결과 타입)."""

        return self.fetch_daily(endpoint, bas_dd)

    # -- 엄격 모드 --------------------------------------------------------
    @staticmethod
    def require_rows(page: DailyPage) -> DailyPage:
        """휴장을 예외로 올리고 싶은 호출자를 위한 도우미."""

        if not page.is_trading_day:
            raise KRX_TradingDayError(page.endpoint.path, page.bas_dd)
        return page
