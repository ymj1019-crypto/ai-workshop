"""KRX 클라이언트 — 승인 엔드포인트·빈 응답·재시도·키 처리."""

from __future__ import annotations

import json
from datetime import date

import pytest

from data._http import Response, TransportError
from data.krx_client import (
    ENDPOINTS,
    KRX_TradingDayError,
    KRXAuthError,
    KRXClient,
    KRXEmptyResponseError,
    KRXEndpointError,
    KRXHTTPError,
    KRXResponseError,
    endpoints_for,
    is_weekend,
    normalize_bas_dd,
    parse_outblock,
    resolve_endpoint,
)


class FakeOpener:
    """정해진 응답을 순서대로 돌려주고 호출을 기록한다."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, url, headers, timeout):
        self.calls.append((url, dict(headers)))
        if not self.responses:
            raise AssertionError(f"예상보다 많은 호출: {url}")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, (bytes, bytearray)):
            return Response(status=200, body=bytes(item), headers={}, url=url)
        return item


def make_client(responses, **kwargs) -> tuple[KRXClient, FakeOpener, list[float]]:
    opener = FakeOpener(responses)
    sleeps: list[float] = []
    kwargs.setdefault("backoff", 0.01)
    client = KRXClient(
        auth_key="TEST_KEY",
        opener=opener,
        sleep=sleeps.append,
        **kwargs,
    )
    return client, opener, sleeps


# ---------------------------------------------------------------------------
# 인증
# ---------------------------------------------------------------------------


def test_auth_key_from_environment(monkeypatch):
    monkeypatch.setenv("KRX_AUTH_KEY", "TEST_KEY_ENV")
    client = KRXClient(opener=FakeOpener([]))
    assert client.masked_key.startswith("***")
    assert "TEST_KEY_ENV" not in repr(client)


def test_missing_auth_key_raises_before_any_call(monkeypatch):
    monkeypatch.delenv("KRX_AUTH_KEY", raising=False)
    with pytest.raises(KRXAuthError, match="KRX_AUTH_KEY"):
        KRXClient()


def test_key_never_appears_in_repr():
    client, _, _ = make_client([])
    assert "TEST_KEY" not in repr(client)


# ---------------------------------------------------------------------------
# 요청 형식
# ---------------------------------------------------------------------------


def test_sends_auth_header_and_basdd(fixture_bytes):
    client, opener, _ = make_client([fixture_bytes("krx_quotes_kosdaq_20261207.json")])
    client.fetch_daily("sto_ksq_bydd_trd", date(2026, 12, 7))

    url, headers = opener.calls[0]
    assert url == "https://data-dbg.krx.co.kr/svc/apis/sto/ksq_bydd_trd?basDd=20261207"
    assert headers["AUTH_KEY"] == "TEST_KEY"


def test_basdd_normalization():
    assert normalize_bas_dd(date(2026, 12, 7)) == "20261207"
    assert normalize_bas_dd("2026-12-07") == "20261207"
    assert normalize_bas_dd("20261207") == "20261207"
    with pytest.raises(ValueError):
        normalize_bas_dd("2026/12/07")


def test_unapproved_endpoint_is_rejected_without_http_call():
    client, opener, _ = make_client([])
    with pytest.raises(KRXEndpointError):
        client.fetch_daily("sto/stk_bydd_trd", "20261207")  # 경로는 승인, 키가 아님
    with pytest.raises(KRXEndpointError):
        resolve_endpoint("idx/whatever")
    assert opener.calls == []


def test_only_seven_endpoints_approved():
    assert len(ENDPOINTS) == 7
    assert len(endpoints_for("krx_daily_quotes")) == 2
    assert len(endpoints_for("krx_index_series")) == 3
    assert len(endpoints_for("krx_stock_master")) == 2


# ---------------------------------------------------------------------------
# 빈 응답 = 휴장 / 마스터는 예외
# ---------------------------------------------------------------------------


def test_empty_outblock_is_holiday_not_error(fixture_bytes):
    client, _, _ = make_client([fixture_bytes("krx_empty_outblock.json")])
    page = client.fetch_daily("idx_kosdaq_dd_trd", "20261205")
    assert page.is_trading_day is False
    assert page.is_holiday is True
    assert page.row_count == 0


def test_require_rows_raises_typed_trading_day_error(fixture_bytes):
    client, _, _ = make_client([fixture_bytes("krx_empty_outblock.json")])
    page = client.fetch_daily("sto_stk_bydd_trd", "20261205")
    with pytest.raises(KRX_TradingDayError) as excinfo:
        KRXClient.require_rows(page)
    assert excinfo.value.bas_dd == "20261205"


def test_master_empty_is_data_gap_not_holiday(fixture_bytes):
    client, _, _ = make_client([fixture_bytes("krx_empty_outblock.json")])
    with pytest.raises(KRXEmptyResponseError):
        client.fetch_daily("sto_stk_isu_base_info", "20261208")


def test_master_endpoint_marked_non_holiday():
    assert resolve_endpoint("sto_stk_isu_base_info").empty_is_holiday is False
    assert resolve_endpoint("sto_ksq_bydd_trd").empty_is_holiday is True


# ---------------------------------------------------------------------------
# 파싱
# ---------------------------------------------------------------------------


def test_values_stay_strings_and_blank_cells_survive(fixture_json):
    """지수 통합 행처럼 빈 문자열 셀이 있는 행을 float로 바꾸지 않는다."""

    payload = fixture_json("krx_index_kosdaq_20261207.json")
    rows = parse_outblock(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    aggregate = next(row for row in rows if row["IDX_NM"] == "코스닥 (외국주포함)")
    assert aggregate["CLSPRC_IDX"] == ""
    assert aggregate["ACC_TRDVOL"] == "664777947"
    traded = next(row for row in rows if row["IDX_NM"] == "코스닥")
    assert traded["CLSPRC_IDX"] == "707.27"


def test_malformed_json_raises_response_error():
    with pytest.raises(KRXResponseError):
        parse_outblock(b"<html>not json</html>")
    with pytest.raises(KRXResponseError):
        parse_outblock(b'{"OutBlock_2": []}')
    with pytest.raises(KRXResponseError):
        parse_outblock(b'{"OutBlock_1": null}')


# ---------------------------------------------------------------------------
# 재시도 · 오류
# ---------------------------------------------------------------------------


def test_retries_5xx_then_succeeds(fixture_bytes):
    body = fixture_bytes("krx_quotes_kosdaq_20261207.json")
    client, opener, sleeps = make_client([Response(500, b"boom"), body])
    page = client.fetch_daily("sto_ksq_bydd_trd", "20261207")
    assert page.row_count == 3
    assert len(opener.calls) == 2
    assert sleeps == [0.01]


def test_429_is_not_retried():
    """429는 KRX **일일 한도 초과**다 — 재시도하면 한도만 더 탄다(조이 C2)."""

    client, opener, sleeps = make_client([Response(429, b"slow down")] * 3, attempts=3)
    with pytest.raises(KRXHTTPError) as excinfo:
        client.fetch_daily("sto_ksq_bydd_trd", "20261207")
    assert excinfo.value.status == 429
    assert len(opener.calls) == 1
    assert sleeps == []


def test_auth_failure_is_not_retried():
    client, opener, _ = make_client([Response(401, b"no")])
    with pytest.raises(KRXAuthError):
        client.fetch_daily("sto_ksq_bydd_trd", "20261207")
    assert len(opener.calls) == 1


def test_transport_error_is_retried_then_surfaced():
    client, opener, sleeps = make_client(
        [TransportError("timed out", url="x"), TransportError("timed out", url="x")],
        attempts=2,
    )
    with pytest.raises(TransportError):
        client.fetch_daily("sto_ksq_bydd_trd", "20261207")
    assert len(opener.calls) == 2
    assert sleeps == [0.01]


# ---------------------------------------------------------------------------
# 날짜
# ---------------------------------------------------------------------------


def test_weekend_detection():
    assert is_weekend("2026-12-05") is True   # 토
    assert is_weekend("2026-12-06") is True   # 일
    assert is_weekend("2026-12-07") is False  # 월
