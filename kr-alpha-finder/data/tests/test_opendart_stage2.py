"""OpenDART 클라이언트 확장 — 3개월 가드·document.xml(ZIP)·fnlttMultiAcnt."""

from __future__ import annotations

import io
import json
import zipfile
from datetime import date

import pytest

from data._http import Response
from data.opendart_client import (
    DartNoDataError,
    DartResponseError,
    DocumentBundle,
    OpenDartClient,
    split_list_range,
)


def json_bytes(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def zip_bytes(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, payload in files.items():
            archive.writestr(name, payload)
    return buffer.getvalue()


class FakeOpener:
    def __init__(self, responses):
        self.responses = list(responses)
        self.urls: list[str] = []

    def __call__(self, url, headers, timeout):
        self.urls.append(url)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return Response(status=200, body=item, headers={}, url=url)


def make_client(responses):
    opener = FakeOpener(responses)
    client = OpenDartClient(api_key="TEST_KEY", opener=opener, sleep=lambda _s: None, backoff=0.01)
    return client, opener


# -- 3개월 가드 --------------------------------------------------------------

def test_split_range_produces_contiguous_three_month_chunks():
    chunks = split_list_range(date(2025, 1, 1), date(2025, 12, 31))
    assert len(chunks) == 4
    assert chunks[0][0] == date(2025, 1, 1)
    assert chunks[-1][1] == date(2025, 12, 31)
    for (start, end) in chunks:
        assert (end - start).days < 92
    for previous, current in zip(chunks, chunks[1:]):
        assert current[0] == previous[1] + (current[0] - previous[1])


def test_a_short_range_is_a_single_chunk():
    assert split_list_range("2025-01-01", "2025-02-28") == ((date(2025, 1, 1), date(2025, 2, 28)),)


def test_split_range_rejects_a_reversed_range():
    with pytest.raises(ValueError):
        split_list_range("2025-03-01", "2025-01-01")


def test_guarded_list_splits_when_corp_code_is_missing():
    client, opener = make_client([])
    calls: list[tuple[date, date]] = []

    def fake_iter(bgn, end, **kwargs):
        calls.append((bgn, end))
        return iter(())

    client.iter_filings = fake_iter  # type: ignore[assignment]
    client.list_filings_guarded(date(2025, 1, 1), date(2025, 12, 31))
    assert len(calls) == 4
    assert calls[0][0] == date(2025, 1, 1) and calls[-1][1] == date(2025, 12, 31)
    assert opener.urls == []          # iter_filings를 가짜로 바꿨으므로 실제 호출 없음


def test_guarded_list_does_not_split_when_a_corp_code_is_given():
    client, _opener = make_client([])
    calls: list[tuple[date, date]] = []
    client.iter_filings = lambda bgn, end, **kwargs: calls.append((bgn, end)) or iter(())  # type: ignore[assignment]
    client.list_filings_guarded(date(2015, 1, 1), date(2025, 12, 31), corp_code="00123456")
    assert calls == [(date(2015, 1, 1), date(2025, 12, 31))]


# -- document.xml -----------------------------------------------------------

def test_document_returns_files_and_text_from_the_zip():
    payload = zip_bytes({"report.html": "<table><tr><td>계약금액</td><td>100</td></tr></table>".encode("utf-8")})
    client, _opener = make_client([payload])
    bundle = client.document("20240321000123")
    assert isinstance(bundle, DocumentBundle)
    assert "계약금액" in bundle.text
    assert bundle.names == ("report.html",)


def test_document_decodes_euc_kr_documents():
    payload = zip_bytes({"report.html": "<p>가상회사 사업보고서</p>".encode("euc-kr")})
    client, _opener = make_client([payload])
    assert "가상회사" in client.document("20240321000123").text


def test_document_rejects_a_non_14_digit_receipt_number():
    client, _opener = make_client([])
    with pytest.raises(ValueError):
        client.document("20240321")


def test_document_surfaces_a_status_error_response():
    client, _opener = make_client([
        '<?xml version="1.0"?><result><status>013</status><message>없음</message></result>'.encode("utf-8")
    ])
    with pytest.raises(DartNoDataError):
        client.document("20240321000123")


def test_document_rejects_a_body_that_is_neither_zip_nor_xml():
    client, _opener = make_client([b"not a document"])
    with pytest.raises(DartResponseError):
        client.document("20240321000123")


# -- 재무 ------------------------------------------------------------------

def test_multi_account_refuses_more_than_a_hundred_companies():
    client, _opener = make_client([])
    with pytest.raises(ValueError):
        client.multi_account(2024, "11013", [f"{i:08d}" for i in range(101)])


def test_multi_account_returns_the_raw_payload():
    body = json_bytes({"status": "000", "list": [{"corp_code": "00000001"}]})
    client, opener = make_client([body])
    payload = client.multi_account(2024, "11013", ["00000001"])
    assert payload["list"][0]["corp_code"] == "00000001"
    assert "fnlttMultiAcnt.json" in opener.urls[0]


def test_multi_account_no_data_is_an_empty_list():
    client, _opener = make_client([json_bytes({"status": "013", "message": "없음"})])
    assert client.multi_account(2024, "11013", ["00000001"]) == {"status": "013", "list": []}


def test_single_account_no_data_is_an_empty_list():
    client, _opener = make_client([json_bytes({"status": "013", "message": "없음"})])
    assert client.single_account("00000001", 2024, "11011")["list"] == []
