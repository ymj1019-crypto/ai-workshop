"""OpenDART 클라이언트 — AF-G0의 공시·기업개황 원천.

이 모듈이 다루는 것은 세 가지다.

- ``corpCode.xml`` (ZIP) → ``corp_code`` ↔ 종목코드·회사명 매핑. DART의 모든
  API는 8자리 ``corp_code``를 키로 쓰므로, KRX 종목코드(6자리)와 잇는 다리가
  여기에만 있다.
- ``company.json`` → 기업개황(대표자·업종·상장일·결산월 등).
- ``list.json`` → 공시 목록. ``page_count``/``page_no`` 페이지네이션이 있고,
  결과가 없으면 HTTP 200 + ``status=013``이 온다.

**상태 코드는 예외로 구분한다.** ``000`` 정상, ``013`` 조회된 데이터 없음,
그 외는 모두 오류다. 013을 오류로 뭉뚱그리면 "공시가 없는 기간"과 "키가 막힌
상황"이 같은 예외가 되어 백필이 조용히 빈 결과를 만든다.

**네트워크 주의.** 이 작업 환경(샌드박스 셸)은 ``opendart.fss.or.kr``에 닿지
못한다(연결 타임아웃). 그래서 이 클라이언트는 모의 응답으로 단위 테스트하고
실호출 검증은 하지 못했다. ``DartNetworkError``가 그 상황을 그대로 알려 준다.
네트워크가 되는 곳(사용자 PC, Actions 러너)에서 같은 코드가 돌아야 한다.

키는 환경변수 ``OPENDART_API_KEY``에서만 읽고, 예외 메시지·repr에 값을 남기지
않는다.
"""

from __future__ import annotations

import io
import json
import os
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, Iterator, Mapping, Optional, Sequence, Tuple

try:  # 패키지로 쓸 때
    from ._http import Opener, Response, TransportError, fetch_with_retry
    from .safety import retry_status_for
except ImportError:  # pragma: no cover - 직접 실행
    from _http import Opener, Response, TransportError, fetch_with_retry
    from safety import retry_status_for


BASE_URL = "https://opendart.fss.or.kr/api"

STATUS_OK = "000"
STATUS_NO_DATA = "013"

STATUS_MESSAGES: Mapping[str, str] = {
    "000": "정상",
    "010": "등록되지 않은 키",
    "011": "사용할 수 없는 키",
    "012": "접근할 수 없는 IP",
    "013": "조회된 데이터가 없음",
    "014": "파일이 존재하지 않음",
    "020": "요청 제한 초과(일 20,000건)",
    "021": "조회 가능한 회사 개수 초과",
    "100": "필드의 부적절한 값",
    "101": "부적절한 접근",
    "800": "시스템 점검 중",
    "900": "정의되지 않은 오류",
    "901": "사용 중지된 키",
}

_CORP_CODE_RE = re.compile(r"^\d{8}$")
_RCEPT_NO_RE_FULL = re.compile(r"^\d{14}$")

#: ``list.json``은 ``corp_code`` 없이 3개월을 넘길 수 없다 — 자동 분할 단위.
LIST_MAX_MONTHS = 3
#: ``fnlttMultiAcnt`` 1회 상한(초과는 status=021).
MAX_MULTI_COMPANIES = 100


# ---------------------------------------------------------------------------
# errors
# ---------------------------------------------------------------------------


class DartError(RuntimeError):
    """OpenDART 계층 오류의 뿌리."""


class DartAuthError(DartError):
    """키가 없거나 거부됐다(010/011/012/901). 재시도 무의미."""


class DartNetworkError(DartError):
    """호스트에 닿지 못했다 — 이 샌드박스에서의 기본 상태."""


class DartStatusError(DartError):
    """``status``가 000/013이 아닌 응답."""

    def __init__(self, status: str, message: str, endpoint: str = "") -> None:
        self.status = str(status)
        self.endpoint = endpoint
        self.message = message
        hint = STATUS_MESSAGES.get(self.status, "알 수 없는 상태")
        super().__init__(f"OpenDART status={self.status} ({hint}) {message}".strip())


class DartNoDataError(DartStatusError):
    """``status=013`` — 오류가 아니라 "해당 조건의 데이터 없음"."""


class DartResponseError(DartError):
    """200이지만 JSON/XML 구조가 기대와 다르다."""


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def normalize_de(value: "str | date | datetime") -> str:
    """``YYYYMMDD`` 8자리. ``bgn_de``/``end_de``는 이 형식만 받는다."""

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


def validate_corp_code(corp_code: str) -> str:
    text = str(corp_code).strip()
    if not _CORP_CODE_RE.match(text):
        raise ValueError(f"corp_code는 8자리 숫자다: {corp_code!r}")
    return text


def _raise_for_xml_status(status: str, message: str) -> None:
    """corpCode.xml 이 ZIP 대신 돌려준 XML 오류를 타입 있는 예외로 바꿄다."""

    if status == STATUS_NO_DATA:
        raise DartNoDataError(status, message, "corpCode.xml")
    if status in {"010", "011", "012", "901"}:
        raise DartAuthError(f"OpenDART 키 문제(status={status}): {message}")
    raise DartStatusError(status or "unknown", message, "corpCode.xml")


def _status_of(payload: Mapping[str, object], endpoint: str) -> None:
    """``status``를 검사하고 000이 아니면 타입 있는 예외를 올린다."""

    status = str(payload.get("status", "")).strip()
    message = str(payload.get("message", "")).strip()
    if status == STATUS_OK:
        return
    if status == STATUS_NO_DATA:
        raise DartNoDataError(status, message, endpoint)
    if status in {"010", "011", "012", "901"}:
        raise DartAuthError(f"OpenDART 키 문제(status={status}): {message}")
    raise DartStatusError(status, message, endpoint)


# ---------------------------------------------------------------------------
# results
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CorpCode:
    """``corpCode.xml`` 한 행. ``stock_code``는 비상장이면 빈 문자열."""

    corp_code: str
    corp_name: str
    stock_code: str
    modify_date: str

    @property
    def is_listed(self) -> bool:
        return bool(self.stock_code)


@dataclass(frozen=True)
class DartPage:
    """``list.json`` 한 페이지."""

    rows: Tuple[Dict[str, str], ...]
    page_no: int
    page_count: int
    total_count: int
    total_page: int

    @property
    def row_count(self) -> int:
        return len(self.rows)

    @property
    def has_next(self) -> bool:
        return self.page_no < self.total_page


@dataclass(frozen=True)
class DocumentBundle:
    """``document.xml`` ZIP 하나 — 파일 바이트와 본문 텍스트."""

    rcept_no: str
    files: Mapping[str, bytes]
    text: str

    @property
    def names(self) -> Tuple[str, ...]:
        return tuple(sorted(self.files))


def _as_date(value: "str | date | datetime") -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    for fmt in ("%Y%m%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"날짜 형식이 아니다(YYYYMMDD 또는 YYYY-MM-DD): {value!r}")


def _add_months(day: date, months: int) -> date:
    month_index = day.year * 12 + (day.month - 1) + months
    year, month = month_index // 12, month_index % 12 + 1
    # 말일 보정: 11-30 + 3개월 → 02-28/29
    import calendar as _calendar

    last = _calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, last))


def split_list_range(
    bgn_de: "str | date | datetime",
    end_de: "str | date | datetime",
    *,
    months: int = LIST_MAX_MONTHS,
) -> Tuple[Tuple[date, date], ...]:
    """검색기간을 ``months``개월 이하 조각으로 나눈다(빈틈·중복 없음).

    3개월 제한은 **초과를 거절**하는 것이 아니라 **자동 분할**로 지킨다.
    """

    if months < 1:
        raise ValueError(f"months는 1 이상이다: {months}")
    start = _as_date(bgn_de)
    end = _as_date(end_de)
    if end < start:
        raise ValueError(f"끝 날짜가 시작보다 빠르다: {start} > {end}")
    chunks: list[Tuple[date, date]] = []
    cursor = start
    while cursor <= end:
        chunk_end = _add_months(cursor, months) - timedelta(days=1)
        if chunk_end > end:
            chunk_end = end
        chunks.append((cursor, chunk_end))
        cursor = chunk_end + timedelta(days=1)
    return tuple(chunks)


def _decode_document(payload: bytes) -> str:
    """사업보고서 원문은 UTF-8 아니면 EUC-KR이다. 둘 다 아니면 대체 문자로."""

    for encoding in ("utf-8-sig", "euc-kr", "cp949"):
        try:
            return payload.decode(encoding)
        except UnicodeDecodeError:
            continue
    return payload.decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# client
# ---------------------------------------------------------------------------


class OpenDartClient:
    """OpenDART 얇은 클라이언트. ``api_key`` 없으면 ``OPENDART_API_KEY``."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        *,
        base_url: str = BASE_URL,
        timeout: float = 30.0,
        attempts: int = 3,
        backoff: float = 0.5,
        opener: Optional[Opener] = None,
        sleep: Callable[[float], None] = time.sleep,
        page_sleep: float = 0.0,
        cache_dir: Optional["str | Path"] = None,
        retry_status: Sequence[int] = retry_status_for("DART"),
        throttle: Optional[object] = None,
        budget: Optional[object] = None,
    ) -> None:
        key = (api_key if api_key is not None else os.environ.get("OPENDART_API_KEY", "")).strip()
        if not key:
            raise DartAuthError(
                "OPENDART_API_KEY 가 없다. 환경변수로 설정하라 "
                "(예: set -a; . /workspace/.secrets/opendart.env; set +a)."
            )
        self._api_key = key
        self.base_url = base_url.rstrip("/")
        self.timeout = float(timeout)
        self.attempts = max(1, int(attempts))
        self.backoff = float(backoff)
        self._opener = opener
        self._sleep = sleep
        self.page_sleep = max(0.0, float(page_sleep))
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        # 429·status=020은 일일 한도 초과다 — 재시도하지 않는다(조이 C1).
        self.retry_status = tuple(retry_status)
        self._throttle = throttle
        self._budget = budget

    def __repr__(self) -> str:  # pragma: no cover - 표시용
        return f"OpenDartClient(base_url={self.base_url!r}, api_key=***, attempts={self.attempts})"

    # -- 요청 ------------------------------------------------------------
    def _get(self, path: str, params: Mapping[str, object]) -> Response:
        query = {k: v for k, v in params.items() if v is not None and v != ""}
        query["crtfc_key"] = self._api_key
        url = f"{self.base_url}/{path}?{urllib.parse.urlencode(query)}"
        if self._throttle is not None:
            self._throttle.wait()
        if self._budget is not None:
            self._budget.note(1)
        try:
            response = fetch_with_retry(
                url,
                timeout=self.timeout,
                attempts=self.attempts,
                backoff=self.backoff,
                opener=self._opener,
                sleep=self._sleep,
                retry_status=self.retry_status,
            )
        except TransportError as exc:
            raise DartNetworkError(
                f"opendart.fss.or.kr 에 닿지 못했다({path}). "
                "이 작업 환경은 해당 호스트가 막혀 있다 — 네트워크가 되는 곳에서 실행하라."
            ) from exc
        if response.status in (401, 403):
            raise DartAuthError(f"OpenDART가 키를 거부했다(HTTP {response.status}, {path})")
        if response.status != 200:
            raise DartStatusError(str(response.status), f"HTTP {response.status}", path)
        return response

    def _get_json(self, path: str, params: Mapping[str, object]) -> Dict[str, object]:
        response = self._get(path, params)
        try:
            payload = json.loads(response.body.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            snippet = response.body[:200].decode("utf-8", errors="replace")
            raise DartResponseError(f"{path}: JSON 파싱 실패 ({exc}) body={snippet!r}") from exc
        if not isinstance(payload, dict):
            raise DartResponseError(f"{path}: 최상위가 객체가 아니다")
        return payload

    # -- company.json ----------------------------------------------------
    def company(self, corp_code: str) -> Dict[str, str]:
        """기업개황. 013이면 ``DartNoDataError``."""

        code = validate_corp_code(corp_code)
        payload = self._get_json("company.json", {"corp_code": code})
        _status_of(payload, "company.json")
        return {str(k): "" if v is None else str(v) for k, v in payload.items()}

    # -- list.json -------------------------------------------------------
    def list_filings(
        self,
        bgn_de: "str | date | datetime",
        end_de: "str | date | datetime",
        *,
        corp_code: Optional[str] = None,
        pblntf_ty: Optional[str] = None,
        pblntf_detail_ty: Optional[str] = None,
        corp_cls: Optional[str] = None,
        last_reprt_at: Optional[str] = None,
        page_count: int = 100,
        page_no: int = 1,
    ) -> DartPage:
        """공시 목록 한 페이지. 결과 없음(013)은 빈 ``DartPage``로 돌려준다."""

        if page_count < 1 or page_count > 100:
            raise ValueError(f"page_count는 1~100 이다: {page_count}")
        if page_no < 1:
            raise ValueError(f"page_no는 1 이상이다: {page_no}")
        params: Dict[str, object] = {
            "bgn_de": normalize_de(bgn_de),
            "end_de": normalize_de(end_de),
            "page_count": int(page_count),
            "page_no": int(page_no),
        }
        if corp_code is not None:
            params["corp_code"] = validate_corp_code(corp_code)
        for name, value in (
            ("pblntf_ty", pblntf_ty),
            ("pblntf_detail_ty", pblntf_detail_ty),
            ("corp_cls", corp_cls),
            ("last_reprt_at", last_reprt_at),
        ):
            if value:
                params[name] = value

        payload = self._get_json("list.json", params)
        try:
            _status_of(payload, "list.json")
        except DartNoDataError:
            return DartPage(rows=(), page_no=page_no, page_count=page_count, total_count=0, total_page=0)

        raw_rows = payload.get("list") or []
        if not isinstance(raw_rows, list):
            raise DartResponseError("list.json: 'list'가 배열이 아니다")
        rows = tuple(
            {str(k): "" if v is None else str(v) for k, v in row.items()}
            for row in raw_rows
            if isinstance(row, dict)
        )
        return DartPage(
            rows=rows,
            page_no=int(payload.get("page_no") or page_no),
            page_count=int(payload.get("page_count") or page_count),
            total_count=int(payload.get("total_count") or len(rows)),
            total_page=int(payload.get("total_page") or (1 if rows else 0)),
        )

    def iter_filings(
        self,
        bgn_de: "str | date | datetime",
        end_de: "str | date | datetime",
        *,
        max_pages: int = 200,
        **kwargs: object,
    ) -> Iterator[Dict[str, str]]:
        """``list.json`` 전체 페이지를 순서대로 넘긴다.

        페이지 수는 서버가 준 ``total_page``를 따르고, ``max_pages``로 상한을
        둔다(서버 응답이 이상해도 무한 루프에 빠지지 않게).
        """

        page_no = int(kwargs.pop("page_no", 1) or 1)
        page = self.list_filings(bgn_de, end_de, page_no=page_no, **kwargs)  # type: ignore[arg-type]
        if not page.rows:
            return
        pages_read = 0
        while True:
            for row in page.rows:
                yield row
            pages_read += 1
            if not page.has_next or pages_read >= max_pages:
                return
            if self.page_sleep:
                self._sleep(self.page_sleep)
            page = self.list_filings(bgn_de, end_de, page_no=page.page_no + 1, **kwargs)  # type: ignore[arg-type]
            if not page.rows:
                return

    # -- list.json 3개월 가드 -------------------------------------------
    def list_filings_guarded(
        self,
        bgn_de: "str | date | datetime",
        end_de: "str | date | datetime",
        *,
        corp_code: Optional[str] = None,
        max_pages: int = 200,
        **kwargs: object,
    ) -> Tuple[Dict[str, str], ...]:
        """``corp_code`` 없이 3개월을 넘는 범위를 **자동 분할**해 받는다.

        OpenDART ``list.json``은 ``corp_code``가 없으면 검색기간을 3개월로
        제한한다. ``corp_code``가 있으면 그 제한이 없으므로 한 번에 부른다.
        """

        start = _as_date(bgn_de)
        end = _as_date(end_de)
        if end < start:
            raise ValueError(f"끝 날짜가 시작보다 빠르다: {start} > {end}")
        rows: List[Dict[str, str]] = []
        if corp_code is None:
            chunks = split_list_range(start, end)
            if len(chunks) > 1:
                for chunk_start, chunk_end in chunks:
                    rows.extend(self.iter_filings(
                        chunk_start, chunk_end, max_pages=max_pages, **kwargs  # type: ignore[arg-type]
                    ))
                return tuple(rows)
        rows.extend(self.iter_filings(start, end, corp_code=corp_code, max_pages=max_pages, **kwargs))  # type: ignore[arg-type]
        return tuple(rows)

    # -- document.xml ----------------------------------------------------
    def document(self, rcept_no: str, *, max_bytes: int = 80_000_000) -> "DocumentBundle":
        """``document.xml`` ZIP → 문서 파일과 본문 텍스트.

        사업보고서는 압축을 풀면 하나 이상의 HTML/XML이다. 여기서는 **원본
        바이트와 텍스트만** 꺼내고, 표 해석은 :mod:`data.dart_facts`가 한다.
        """

        code = str(rcept_no).strip()
        if not _RCEPT_NO_RE_FULL.match(code):
            raise ValueError(f"rcept_no는 14자리 숫자다: {rcept_no!r}")
        response = self._get("document.xml", {"rcept_no": code})
        body = response.body
        if len(body) > max_bytes:
            raise DartResponseError(f"document.xml 응답이 너무 크다({len(body)} bytes)")
        if body[:2] == b"PK":
            try:
                archive = zipfile.ZipFile(io.BytesIO(body))
            except zipfile.BadZipFile as exc:  # pragma: no cover - PK 확인 뒤
                raise DartResponseError(f"document.xml: ZIP이 아니다: {exc}") from exc
            files: Dict[str, bytes] = {}
            with archive:
                for name in archive.namelist():
                    if name.endswith("/"):
                        continue
                    files[name] = archive.read(name)
            texts = []
            for name, payload in sorted(files.items()):
                if name.lower().endswith((".html", ".htm", ".xml", ".txt")):
                    texts.append(_decode_document(payload))
            return DocumentBundle(rcept_no=code, files=files, text="\n".join(texts))
        # 오류는 XML(status/message)로 온다.
        try:
            root = ET.fromstring(body.decode("utf-8-sig"))
        except (UnicodeDecodeError, ET.ParseError) as exc:
            snippet = body[:200].decode("utf-8", errors="replace")
            raise DartResponseError(f"document.xml: ZIP도 XML도 아니다: {snippet!r}") from exc
        _raise_for_xml_status(
            (root.findtext("status") or "").strip(),
            (root.findtext("message") or "").strip(),
        )
        raise DartResponseError("document.xml: ZIP도 아니고 상태 코드도 없다")

    # -- fnlttMultiAcnt / fnlttSinglAcntAll --------------------------------
    def multi_account(
        self,
        bsns_year: int,
        reprt_code: str,
        corp_codes: Sequence[str],
        *,
        fs_div: Optional[str] = None,
    ) -> Dict[str, object]:
        """``fnlttMultiAcnt`` — 100개사 묶음(초과는 ``021``). 원본 payload를 준다."""

        codes = [validate_corp_code(code) for code in corp_codes]
        if not codes:
            raise ValueError("corp_code가 비었다")
        if len(codes) > MAX_MULTI_COMPANIES:
            raise ValueError(
                f"fnlttMultiAcnt는 1회 {MAX_MULTI_COMPANIES}개사까지다(요청 {len(codes)}) — 나눠 부른다"
            )
        params: Dict[str, object] = {
            "bsns_year": int(bsns_year),
            "reprt_code": str(reprt_code),
            "corp_code": ",".join(codes),
        }
        if fs_div:
            params["fs_div"] = fs_div
        payload = self._get_json("fnlttMultiAcnt.json", params)
        try:
            _status_of(payload, "fnlttMultiAcnt.json")
        except DartNoDataError:
            return {"status": STATUS_NO_DATA, "list": []}
        return payload

    def single_account(
        self,
        corp_code: str,
        bsns_year: int,
        reprt_code: str,
        *,
        fs_div: str = "CFS",
    ) -> Dict[str, object]:
        """``fnlttSinglAcntAll`` — 계정 단위(감사·다중회사 미포함 종목 대체)."""

        params: Dict[str, object] = {
            "corp_code": validate_corp_code(corp_code),
            "bsns_year": int(bsns_year),
            "reprt_code": str(reprt_code),
            "fs_div": fs_div,
        }
        payload = self._get_json("fnlttSinglAcntAll.json", params)
        try:
            _status_of(payload, "fnlttSinglAcntAll.json")
        except DartNoDataError:
            return {"status": STATUS_NO_DATA, "list": []}
        return payload

    # -- corpCode.xml ----------------------------------------------------
    def download_corp_codes(self, dest: "str | Path", *, refresh: bool = False) -> Path:
        """``corpCode.xml`` ZIP을 ``dest``에 내려받는다(이미 있으면 재사용)."""

        path = Path(dest)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and not refresh:
            return path
        response = self._get("corpCode.xml", {})
        body = response.body
        if body[:2] == b"PK":  # ZIP
            path.write_bytes(body)
            return path
        # 오류는 ZIP 대신 XML(status/message)로 온다.
        try:
            root = ET.fromstring(body.decode("utf-8-sig"))
        except (UnicodeDecodeError, ET.ParseError) as exc:
            snippet = body[:200].decode("utf-8", errors="replace")
            raise DartResponseError(f"corpCode.xml: ZIP도 XML도 아니다: {snippet!r}") from exc
        _raise_for_xml_status(
            (root.findtext("status") or "").strip(),
            (root.findtext("message") or "").strip(),
        )
        raise DartResponseError("corpCode.xml: ZIP도 아니고 상태 코드도 없다")

    def corp_codes(
        self,
        *,
        dest: Optional["str | Path"] = None,
        refresh: bool = False,
    ) -> Dict[str, CorpCode]:
        """``corp_code`` → :class:`CorpCode` 매핑. ZIP을 풀어 XML을 읽는다.

        ``dest``를 주지 않으면 ``cache_dir/corpCode.xml``, 그것도 없으면
        임시 파일 없이 메모리에서 바로 푼다.
        """

        target = Path(dest) if dest is not None else (
            self.cache_dir / "corpCode.xml" if self.cache_dir is not None else None
        )
        if target is not None:
            path = self.download_corp_codes(target, refresh=refresh)
            data = path.read_bytes()
        else:
            data = self._get("corpCode.xml", {}).body
        return parse_corp_codes(data)


def parse_corp_codes(zip_bytes: bytes) -> Dict[str, CorpCode]:
    """``corpCode.xml`` ZIP 바이트 → 매핑. XML 오류 응답이면 상태 예외."""

    try:
        archive = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile as exc:
        try:
            root = ET.fromstring(zip_bytes.decode("utf-8-sig"))
        except (UnicodeDecodeError, ET.ParseError):
            raise DartResponseError("corpCode.xml: ZIP이 아니고 XML로도 읽히지 않는다") from exc
        _raise_for_xml_status(
            (root.findtext("status") or "unknown").strip(),
            (root.findtext("message") or "").strip(),
        )
        raise DartResponseError("corpCode.xml: ZIP이 아니고 상태 코드도 없다")

    with archive:
        names = [n for n in archive.namelist() if n.lower().endswith(".xml")]
        if not names:
            raise DartResponseError("corpCode.xml ZIP 안에 XML이 없다")
        xml_bytes = archive.read(names[0])

    try:
        root = ET.fromstring(xml_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, ET.ParseError) as exc:
        raise DartResponseError(f"corpCode.xml: XML 파싱 실패: {exc}") from exc

    mapping: Dict[str, CorpCode] = {}
    for item in root.findall("list"):
        code = (item.findtext("corp_code") or "").strip()
        if not code:
            continue
        mapping[code] = CorpCode(
            corp_code=code,
            corp_name=(item.findtext("corp_name") or "").strip(),
            stock_code=(item.findtext("stock_code") or "").strip(),
            modify_date=(item.findtext("modify_date") or "").strip(),
        )
    if not mapping:
        raise DartResponseError("corpCode.xml: list 항목이 하나도 없다")
    return mapping


def stock_code_index(mapping: Mapping[str, CorpCode]) -> Dict[str, CorpCode]:
    """6자리 종목코드 → :class:`CorpCode` (상장사만). KRX 조인용."""

    return {item.stock_code: item for item in mapping.values() if item.stock_code}
