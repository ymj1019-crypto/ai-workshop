"""OpenDART 클라이언트 — 상태 코드·페이지네이션·corpCode ZIP·네트워크 실패.

실호출은 하지 않는다(이 샌드박스는 opendart.fss.or.kr에 닿지 못한다).
픽스처 JSON/XML로 응답 형태만 고정한다.
"""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from data._http import Response, TransportError
from data.opendart_client import (
    CorpCode,
    DartAuthError,
    DartNetworkError,
    DartNoDataError,
    DartPage,
    DartStatusError,
    OpenDartClient,
    normalize_de,
    parse_corp_codes,
    stock_code_index,
    validate_corp_code,
)


class FakeOpener:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[str] = []

    def __call__(self, url, headers, timeout):
        self.calls.append(url)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, (bytes, bytearray)):
            return Response(status=200, body=bytes(item), headers={}, url=url)
        return item


def make_client(responses, **kwargs) -> tuple[OpenDartClient, FakeOpener]:
    opener = FakeOpener(responses)
    kwargs.setdefault("backoff", 0.01)
    client = OpenDartClient(api_key="TEST_KEY", opener=opener, sleep=lambda _s: None, **kwargs)
    return client, opener


def json_bytes(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def zip_xml(xml_text: str, name: str = "CORPCODE.xml") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, xml_text)
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# 인증
# ---------------------------------------------------------------------------


def test_missing_key_raises(monkeypatch):
    monkeypatch.delenv("OPENDART_API_KEY", raising=False)
    with pytest.raises(DartAuthError, match="OPENDART_API_KEY"):
        OpenDartClient()


def test_key_in_query_and_not_in_repr():
    client, opener = make_client([json_bytes({"status": "000"})])
    client.company("00999999")
    assert "crtfc_key=TEST_KEY" in opener.calls[0]
    assert "TEST_KEY" not in repr(client)


def test_corp_code_validation():
    assert validate_corp_code(" 00999999 ") == "00999999"
    with pytest.raises(ValueError):
        validate_corp_code("999999")       # 6자리(KRX 종목코드)는 안 된다
    with pytest.raises(ValueError):
        validate_corp_code("0099999a")


def test_bad_key_status_is_auth_error(fixture_json):
    client, _ = make_client([json_bytes(fixture_json("opendart_bad_key.json"))])
    with pytest.raises(DartAuthError, match="010"):
        client.company("00999999")


# ---------------------------------------------------------------------------
# company.json
# ---------------------------------------------------------------------------


def test_company_ok(fixture_json):
    client, _ = make_client([json_bytes(fixture_json("opendart_company_ok.json"))])
    company = client.company("00999999")
    assert company["corp_name"] == "가상전자"
    assert company["stock_code"] == "900001"
    assert company["status"] == "000"


def test_company_no_data_is_typed(fixture_json):
    client, _ = make_client([json_bytes(fixture_json("opendart_nodata.json"))])
    with pytest.raises(DartNoDataError) as excinfo:
        client.company("00999999")
    assert excinfo.value.status == "013"
    assert isinstance(excinfo.value, DartStatusError)


def test_company_rate_limit_surfaces_status(fixture_json):
    client, _ = make_client([json_bytes(fixture_json("opendart_rate_limit.json"))])
    with pytest.raises(DartStatusError) as excinfo:
        client.company("00999999")
    assert excinfo.value.status == "020"
    assert "요청 제한" in str(excinfo.value)


# ---------------------------------------------------------------------------
# list.json
# ---------------------------------------------------------------------------


def test_list_pagination_walks_all_pages(fixture_json):
    client, opener = make_client(
        [
            json_bytes(fixture_json("opendart_list_page1.json")),
            json_bytes(fixture_json("opendart_list_page2.json")),
        ]
    )
    rows = list(client.iter_filings("2026-12-01", "2026-12-07", page_count=2))
    assert len(rows) == 3
    assert rows[0]["corp_name"] == "가상전자"
    assert rows[-1]["report_nm"].startswith("임원")
    assert len(opener.calls) == 2
    assert "page_no=1" in opener.calls[0]
    assert "page_no=2" in opener.calls[1]
    assert "page_count=2" in opener.calls[0]


def test_list_empty_013_is_empty_page_not_error(fixture_json):
    empty = json_bytes(fixture_json("opendart_list_empty.json"))
    client, opener = make_client([empty, empty])
    page = client.list_filings("2026-12-01", "2026-12-07")
    assert isinstance(page, DartPage)
    assert page.rows == ()
    assert page.total_count == 0
    assert list(client.iter_filings("2026-12-01", "2026-12-07")) == []
    # 013이면 total_page=0이라 추가 페이지를 부르지 않는다(호출 한도 절약)
    assert len(opener.calls) == 2


def test_list_page_bounds():
    client, _ = make_client([])
    with pytest.raises(ValueError):
        client.list_filings("2026-12-01", "2026-12-07", page_count=101)
    with pytest.raises(ValueError):
        client.list_filings("2026-12-01", "2026-12-07", page_no=0)


def test_date_normalization():
    assert normalize_de("2026-12-07") == "20261207"
    assert normalize_de("20261207") == "20261207"
    with pytest.raises(ValueError):
        normalize_de("07/12/2026")


# ---------------------------------------------------------------------------
# corpCode.xml
# ---------------------------------------------------------------------------


def test_corp_codes_from_zip(tmp_path, fixture_bytes):
    xml = fixture_bytes("opendart_corpcode.xml").decode("utf-8")
    payload = zip_xml(xml)
    client, _ = make_client([payload], cache_dir=tmp_path)
    mapping = client.corp_codes()

    assert len(mapping) == 3
    assert mapping["00999999"].corp_name == "가상전자"
    assert mapping["00999999"].is_listed is True
    assert mapping["00999990"].is_listed is False
    assert (tmp_path / "corpCode.xml").exists()
    by_stock = stock_code_index(mapping)
    assert by_stock["900002"].corp_code == "00999998"


def test_corp_codes_reuses_cache(tmp_path):
    xml = '<result><list><corp_code>00999999</corp_code><corp_name>가상전자</corp_name></list></result>'
    (tmp_path / "corpCode.xml").write_bytes(zip_xml(xml))
    client, opener = make_client([], cache_dir=tmp_path)
    mapping = client.corp_codes()
    assert mapping["00999999"].corp_name == "가상전자"
    assert opener.calls == []  # 캐시를 썼으므로 호출 없음


def test_corp_code_xml_error_response():
    error_xml = ('<?xml version="1.0" encoding="UTF-8"?>'
                 '<result><status>013</status><message>조회된 데이타가 없습니다.</message></result>')
    with pytest.raises(DartNoDataError):
        parse_corp_codes(error_xml.encode("utf-8"))


def test_corp_codes_download_is_zip(fixture_bytes):
    """ZIP이 아닌 응답(XML 오류)은 상태 예외로 올린다."""

    client, _ = make_client([b'<result><status>020</status><message>limit</message></result>'])
    with pytest.raises(DartStatusError):
        client.corp_codes()


# ---------------------------------------------------------------------------
# 네트워크
# ---------------------------------------------------------------------------


def test_network_failure_is_typed_and_mentions_host():
    client, _ = make_client([TransportError("timed out", url="x")], attempts=1)
    with pytest.raises(DartNetworkError) as excinfo:
        client.company("00999999")
    message = str(excinfo.value)
    assert "opendart.fss.or.kr" in message
    assert "TEST_KEY" not in message


def test_server_error_surfaces_status_code():
    client, _ = make_client([Response(503, b"down")], attempts=1)
    with pytest.raises(DartStatusError) as excinfo:
        client.company("00999999")
    assert excinfo.value.status == "503"
