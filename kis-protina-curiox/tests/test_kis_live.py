"""실전 연결 테스트 — 자격증명·토큰 캐시·HTTP 전송·주문 응답·TR 구분.

모든 네트워크는 `opener` 콜러블로 대체한다. 테스트 중 소켓은 열리지 않는다.
"""
from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

import _support

from protina_curiox import guards, kis
from protina_curiox.config import Config, ConfigError


class FakeOpener:
    """(method, url, headers, data, timeout) → (status, payload). 호출 기록을 남긴다."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, headers, data, timeout):
        self.calls.append({"method": method, "url": url, "headers": dict(headers),
                           "data": data, "timeout": timeout})
        if not self.responses:
            raise AssertionError("예상보다 많은 HTTP 호출")
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class SpyTransport:
    def __init__(self, response=None):
        self.calls = []
        self.response = response or {"rt_cd": "0", "output": {"ODNO": "0001"}}

    def __call__(self, base_url, path, tr_id, params, body):
        self.calls.append((base_url, path, tr_id, params, body))
        return self.response


# ---------------------------------------------------------------- 자격증명
class CredentialsTest(unittest.TestCase):
    def test_complete_from_env(self):
        creds = kis.Credentials.from_env({"KIS_APP_KEY": "k", "KIS_APP_SECRET": "s",
                                          "KIS_CANO": "12345678"})
        self.assertTrue(creds.complete)
        self.assertEqual(creds.acnt_prdt_cd, "01", "계좌상품코드 기본값 01")

    def test_missing_names(self):
        creds = kis.Credentials.from_env({})
        self.assertFalse(creds.complete)
        self.assertEqual(creds.missing, ["KIS_APP_KEY", "KIS_APP_SECRET", "KIS_CANO"])
        self.assertIn("KIS_CANO", creds.describe_missing())

    def test_build_transport_requires_credentials(self):
        with self.assertRaises(ConfigError):
            kis.build_transport(Config(), kis.Credentials(), state_dir="state")

    def test_build_transport_uses_state_token_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            creds = kis.Credentials(app_key="k", app_secret="s", cano="1")
            transport = kis.build_transport(Config(env="live", dry_run=False, allow_live=True),
                                            creds, state_dir=tmp)
            self.assertEqual(transport.token_provider.cache.path,
                             Path(tmp) / "token_cache.json")
            self.assertEqual(transport.app_key, "k")


# ---------------------------------------------------------------- TR 구분
class OrderTrTest(unittest.TestCase):
    def test_live_and_paper_tr_ids(self):
        self.assertEqual(kis.order_tr_id("buy"), "TTTC0802U")
        self.assertEqual(kis.order_tr_id("sell"), "TTTC0801U")
        self.assertEqual(kis.order_tr_id("buy", env="paper"), "VTTC0802U")
        self.assertEqual(kis.order_tr_id("sell", env="paper"), "VTTC0801U")
        with self.assertRaises(ValueError):
            kis.order_tr_id("short")

    def test_client_picks_tr_by_env(self):
        paper = kis.KisClient(Config(env="paper"))
        live = kis.KisClient(Config(env="live"))
        self.assertEqual(paper.tr_order("buy"), "VTTC0802U")
        self.assertEqual(live.tr_order("sell"), "TTTC0801U")


class IndexParamsTest(unittest.TestCase):
    def test_kosdaq_maps_to_industry_1001(self):
        self.assertEqual(kis.index_code_for("^KQ11"), "1001")
        params = kis.index_params("^KQ11", "20260101", "20261210")
        self.assertEqual(params["FID_COND_MRKT_DIV_CODE"], "U")
        self.assertEqual(params["FID_INPUT_ISCD"], "1001")
        self.assertEqual(params["FID_PERIOD_DIV_CODE"], "D")

    def test_unknown_index_is_not_silently_dropped(self):
        with self.assertRaises(guards.QuoteFailed):
            kis.index_code_for("^NOPE")


# ---------------------------------------------------------------- 토큰 캐시
class TokenCacheTest(unittest.TestCase):
    def test_roundtrip_and_no_raw_app_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = kis.TokenCache(Path(tmp) / "token_cache.json")
            cache.save(base_url="https://x", app_key="SECRET-KEY", token="tok", expires_at=10_000)
            raw = cache.path.read_text(encoding="utf-8")
            self.assertNotIn("SECRET-KEY", raw, "앱키 원문은 캐시 파일에 남기지 않는다")
            self.assertEqual(cache.load(base_url="https://x", app_key="SECRET-KEY", now=100), ("tok", 10_000))

    def test_expired_or_other_key_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = kis.TokenCache(Path(tmp) / "token_cache.json")
            cache.save(base_url="https://x", app_key="k", token="tok", expires_at=1_000)
            self.assertIsNone(cache.load(base_url="https://x", app_key="k", now=900),
                              "만료 5분 전부터는 캐시를 쓰지 않는다")
            self.assertIsNone(cache.load(base_url="https://x", app_key="other", now=1))

    def test_broken_file_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "token_cache.json"
            path.write_text("{not json", encoding="utf-8")
            self.assertIsNone(kis.TokenCache(path).load(base_url="x", app_key="k"))

    @unittest.skipIf(os.name == "nt", "POSIX 권한 비트 검사")
    def test_token_file_permission_is_0600(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = kis.TokenCache(Path(tmp) / "token_cache.json")
            cache.save(base_url="https://x", app_key="k", token="tok", expires_at=10_000)
            mode = stat.S_IMODE(cache.path.stat().st_mode)
            self.assertEqual(mode, 0o600, oct(mode))


class TokenProviderTest(unittest.TestCase):
    def _provider(self, opener, cache=None):
        return kis.TokenProvider(base_url="https://base", app_key="k", app_secret="s",
                                 cache=cache, opener=opener, clock=lambda: 1_000.0)

    def test_issues_once_then_reuses_memory_and_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = kis.TokenCache(Path(tmp) / "token_cache.json")
            opener = FakeOpener((200, {"access_token": "tok", "expires_in": 86400}))
            provider = self._provider(opener, cache)
            self.assertEqual(provider.token(), "tok")
            self.assertEqual(provider.token(), "tok")
            self.assertEqual(len(opener.calls), 1, "두 번째 호출은 캐시를 쓴다")
            self.assertEqual(opener.calls[0]["url"], "https://base/oauth2/tokenP")
            self.assertEqual(opener.calls[0]["method"], "POST")
            self.assertEqual(json.loads(opener.calls[0]["data"])["grant_type"],
                             "client_credentials")
            # 새 프로세스(새 provider)는 파일 캐시로 발급 없이 시작한다
            fresh = self._provider(FakeOpener(), cache)
            self.assertEqual(fresh.token(), "tok")
            self.assertEqual(fresh.issuances, 0)

    def test_invalidate_clears_cache_and_reissues(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = kis.TokenCache(Path(tmp) / "token_cache.json")
            opener = FakeOpener((200, {"access_token": "a", "expires_in": 86400}),
                                (200, {"access_token": "b", "expires_in": 86400}))
            provider = self._provider(opener, cache)
            self.assertEqual(provider.token(), "a")
            provider.invalidate()
            self.assertFalse(cache.path.exists())
            self.assertEqual(provider.token(), "b")
            self.assertEqual(provider.issuances, 2)

    def test_failed_issue_raises(self):
        provider = self._provider(FakeOpener((500, {"msg1": "boom"})))
        with self.assertRaises(kis.KISError):
            provider.token()

    def test_parse_token_response_expired_stamp(self):
        parsed = kis.parse_token_response(
            {"access_token": "t", "access_token_token_expired": "2026-12-12 09:00:00"},
            now=0)
        self.assertEqual(parsed.access_token, "t")
        self.assertGreater(parsed.expires_at, 0)
        with self.assertRaises(kis.KISError):
            kis.parse_token_response({})


# ---------------------------------------------------------------- HTTP 전송
class HttpTransportTest(unittest.TestCase):
    def _transport(self, opener, provider=True):
        return kis.HttpTransport(app_key="k", app_secret="s",
                                 token_provider=(kis.TokenProvider(base_url="https://b", app_key="k",
                                                                   app_secret="s", opener=opener)
                                                 if provider else None),
                                 access_token="static", opener=opener)

    def test_get_builds_query_and_headers(self):
        opener = FakeOpener((200, {"access_token": "tok", "expires_in": 86400}),
                            (200, {"rt_cd": "0", "output": {}}))
        transport = self._transport(opener)
        # 첫 호출은 토큰 발급이 먼저 일어난다
        result = transport("https://base", kis.PATH_PRICE, kis.TR_PRICE,
                           {"FID_INPUT_ISCD": "468530"}, None)
        self.assertEqual(result["rt_cd"], "0")
        call = opener.calls[-1]
        self.assertEqual(call["method"], "GET")
        self.assertIn("FID_INPUT_ISCD=468530", call["url"])
        self.assertEqual(call["headers"]["tr_id"], kis.TR_PRICE)
        self.assertEqual(call["headers"]["custtype"], "P")
        self.assertEqual(call["headers"]["authorization"], "Bearer tok")
        self.assertIsNone(call["data"])

    def test_post_sends_json_body(self):
        opener = FakeOpener((200, {"rt_cd": "0"}))
        transport = kis.HttpTransport(app_key="k", app_secret="s", access_token="tok",
                                      opener=opener)
        transport("https://base", kis.PATH_ORDER, kis.TR_ORDER_BUY, None,
                  {"PDNO": "468530", "ORD_QTY": "1"})
        call = opener.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(json.loads(call["data"])["PDNO"], "468530")
        self.assertNotIn("?", call["url"])

    def test_get_retries_once_after_token_refresh(self):
        opener = FakeOpener((200, {"access_token": "old", "expires_in": 86400}),
                            (401, {"msg_cd": "EGW00121"}),
                            (200, {"access_token": "new", "expires_in": 86400}),
                            (200, {"rt_cd": "0", "output": {}}))
        transport = self._transport(opener)
        result = transport("https://base", kis.PATH_PRICE, kis.TR_PRICE, {}, None)
        self.assertEqual(result["rt_cd"], "0")
        self.assertEqual(transport.token_provider.issuances, 2)
        self.assertEqual([c["method"] for c in opener.calls], ["POST", "GET", "POST", "GET"])

    def test_order_post_is_never_retried(self):
        opener = FakeOpener((401, {"msg_cd": "EGW00121"}))
        transport = kis.HttpTransport(app_key="k", app_secret="s", access_token="static",
                                      opener=opener)
        with self.assertRaises(kis.KISError):
            transport("https://base", kis.PATH_ORDER, kis.TR_ORDER_BUY, None, {"PDNO": "468530"})
        self.assertEqual(len(opener.calls), 1, "주문(POST)은 401 에서도 재전송하지 않는다")

    def test_network_error_marks_transport_unknown(self):
        opener = FakeOpener(OSError("connection reset"))
        transport = kis.HttpTransport(app_key="k", app_secret="s", access_token="tok",
                                      opener=opener)
        with self.assertRaises(kis.KISError) as ctx:
            transport("https://base", kis.PATH_ORDER, kis.TR_ORDER_BUY, None, {"PDNO": "468530"})
        self.assertTrue(ctx.exception.transport, "결과 미확인으로 표시해야 재전송을 막을 수 있다")

    def test_non_200_raises_with_payload(self):
        opener = FakeOpener((500, {"msg_cd": "EGW00201", "msg1": "유량 초과"}))
        transport = kis.HttpTransport(app_key="k", app_secret="s", access_token="tok",
                                      opener=opener)
        with self.assertRaises(kis.KISError) as ctx:
            transport("https://base", kis.PATH_PRICE, kis.TR_PRICE, {}, None)
        self.assertFalse(ctx.exception.transport)
        self.assertEqual(ctx.exception.payload["msg_cd"], "EGW00201")


# ---------------------------------------------------------------- 주문
class OrderResponseTest(unittest.TestCase):
    def _client(self, transport):
        return kis.KisClient(Config(env="live", dry_run=False, allow_live=True), transport=transport,
                             cano="1", acnt_prdt_cd="01", app_key="k", app_secret="s",
                             access_token="t")

    def test_rejection_raises_order_rejected(self):
        transport = SpyTransport({"rt_cd": "1", "msg_cd": "APBK0400", "msg1": "잔고 없음"})
        with self.assertRaises(kis.OrderRejected) as ctx:
            self._client(transport).place_order(symbol="468530", side="sell", qty=1,
                                                price=70_000, dry_run=False)
        self.assertEqual(ctx.exception.code, guards.EXIT_PLAN_INVALID)
        self.assertFalse(ctx.exception.transport)
        self.assertEqual(len(transport.calls), 1)

    def test_success_returns_response_with_tr_id(self):
        transport = SpyTransport({"rt_cd": "0", "output": {"ODNO": "1234"}})
        response = self._client(transport).place_order(symbol="468530", side="buy", qty=1,
                                                       price=70_000, dry_run=False)
        self.assertEqual(response["output"]["ODNO"], "1234")
        self.assertEqual(response["tr_id"], "TTTC0802U")

    def test_sell_is_not_blocked_by_buy_cap(self):
        transport = SpyTransport({"rt_cd": "0", "output": {"ODNO": "1234"}})
        client = self._client(transport)
        client.place_order(symbol="468530", side="sell", qty=10, price=80_000,
                           amount_krw=800_000, dry_run=False)
        self.assertEqual(len(transport.calls), 1, "매도는 매수 상한(40만/80만)에 막히지 않는다")
        with self.assertRaises(guards.CapExceeded):
            client.place_order(symbol="468530", side="buy", qty=10, price=80_000,
                               amount_krw=800_000, dry_run=False)
        self.assertEqual(len(transport.calls), 1, "매수 80만 원은 하드캡 초과로 전송하지 않는다")


class NoTopLevelNetworkImportTest(unittest.TestCase):
    def test_kis_module_imports_network_lazily(self):
        source = Path(kis.__file__).read_text(encoding="utf-8")
        for line in source.splitlines():
            if line.startswith(("import urllib", "from urllib", "import socket", "import http")):
                self.fail(f"모듈 최상위에서 네트워크 라이브러리를 import 합니다: {line!r}")


if __name__ == "__main__":
    unittest.main()
