"""KIS 어댑터 테스트 — payload 정확성과 '전송 0회' 보장.

핵심: `transport` 를 주지 않으면 어떤 경로로도 네트워크가 일어나지 않고, 실주문 잠금이
닫힌 상태에서는 transport 가 있다 해도 호출되지 않는다.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest import mock

import _support

from protina_curiox import kis
from protina_curiox.config import Config
from protina_curiox.guards import CapExceeded, LiveBlocked, QuoteFailed


class SpyTransport:
    def __init__(self):
        self.calls = []

    def __call__(self, base_url, path, tr_id, params, body):
        self.calls.append((base_url, path, tr_id, params, body))
        if path == kis.PATH_PRICE:
            return {"rt_cd": "0", "output": {"stck_prpr": "71700", "acml_vol": "285999"}}
        if path == kis.PATH_BOOK:
            return {"rt_cd": "0", "output1": {"askp1": "71800", "bidp1": "71700"}}
        return {"rt_cd": "0"}


class PayloadTest(unittest.TestCase):
    def test_price_params(self):
        self.assertEqual(kis.price_params("468530"),
                         {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": "468530"})

    def test_daily_params(self):
        params = kis.daily_params("468530", "20260101", "20261210")
        self.assertEqual(params["FID_PERIOD_DIV_CODE"], "D")
        self.assertEqual(params["FID_ORG_ADJ_PRC"], "0")
        self.assertEqual(params["FID_INPUT_DATE_1"], "20260101")

    def test_daily_params_reject_bad_date(self):
        with self.assertRaises(ValueError):
            kis.daily_params("468530", "2026-01-01", "20261210")

    def test_order_body_uses_domestic_fields(self):
        body = kis.order_body(cano="12345678", acnt_prdt_cd="01", symbol="468530",
                              qty=18, price=64_100)
        self.assertEqual(body, {"CANO": "12345678", "ACNT_PRDT_CD": "01", "PDNO": "468530",
                                "ORD_DVSN": "00", "ORD_QTY": "18", "ORD_UNPR": "64100"})

    def test_market_order_body_rejected(self):
        with self.assertRaises(ValueError):
            kis.order_body(cano="1", acnt_prdt_cd="01", symbol="468530", qty=1,
                           price=0, ord_dvsn="01")

    def test_zero_quantity_rejected(self):
        with self.assertRaises(ValueError):
            kis.order_body(cano="1", acnt_prdt_cd="01", symbol="468530", qty=0, price=1_000)

    def test_tr_ids(self):
        self.assertEqual(kis.order_tr_id("buy"), "TTTC0802U")
        self.assertEqual(kis.order_tr_id("sell"), "TTTC0801U")
        with self.assertRaises(ValueError):
            kis.order_tr_id("short")

    def test_headers_require_credentials(self):
        with self.assertRaises(ValueError):
            kis.auth_headers(app_key="", app_secret="s", access_token="t", tr_id="X")
        headers = kis.auth_headers(app_key="k", app_secret="s", access_token="t", tr_id="X")
        self.assertEqual(headers["tr_id"], "X")
        self.assertEqual(headers["authorization"], "Bearer t")

    def test_base_url_by_env(self):
        self.assertIn("openapivts", kis.KisClient(Config()).base_url)
        self.assertIn("openapi.koreainvestment", kis.KisClient(Config(env="live")).base_url)


class NoNetworkTest(unittest.TestCase):
    def test_quote_without_transport_raises_and_touches_nothing(self):
        client = kis.KisClient(Config())
        with self.assertRaises(kis.NoTransport):
            client.quote("468530")

    def test_place_order_dry_run_never_calls_transport(self):
        spy = SpyTransport()
        client = kis.KisClient(Config(env="live", dry_run=False, allow_live=True), transport=spy)
        payload = client.place_order(symbol="468530", side="buy", qty=18, price=64_100, dry_run=True)
        self.assertTrue(payload["dry_run"])
        self.assertEqual(spy.calls, [])

    def test_place_order_locked_never_calls_transport_even_without_dry_run_flag(self):
        spy = SpyTransport()
        cfg = Config(env="paper", dry_run=True, allow_live=False)
        client = kis.KisClient(cfg, transport=spy)
        payload = client.place_order(symbol="468530", side="buy", qty=18, price=64_100, dry_run=False)
        self.assertTrue(payload["dry_run"])
        self.assertIn("미충족", payload["blocked_reason"])
        self.assertEqual(spy.calls, [])

    def test_place_order_open_calls_transport_once(self):
        spy = SpyTransport()
        cfg = Config(env="live", dry_run=False, allow_live=True)
        client = kis.KisClient(cfg, transport=spy, cano="1", acnt_prdt_cd="01",
                               app_key="k", app_secret="s", access_token="t")
        client.place_order(symbol="468530", side="buy", qty=1, price=71_700, dry_run=False)
        self.assertEqual(len(spy.calls), 1)
        base, path, tr_id, params, body = spy.calls[0]
        self.assertEqual(path, kis.PATH_ORDER)
        self.assertEqual(tr_id, kis.TR_ORDER_BUY)
        self.assertEqual(body["ORD_UNPR"], "71700")

    def test_cap_blocks_before_transport(self):
        spy = SpyTransport()
        cfg = Config(env="live", dry_run=False, allow_live=True)
        client = kis.KisClient(cfg, transport=spy, cano="1", acnt_prdt_cd="01",
                               app_key="k", app_secret="s", access_token="t")
        with self.assertRaises(CapExceeded):
            client.place_order(symbol="468530", side="buy", qty=100, price=71_700, amount_krw=7_170_000,
                               dry_run=False)
        self.assertEqual(spy.calls, [], "상한 초과면 transport 를 부르지 않는다")

    def test_cap_boundary_400k_passes_and_one_won_over_blocks(self):
        cfg = Config(env="live", dry_run=False, allow_live=True)
        spy = SpyTransport()
        client = kis.KisClient(cfg, transport=spy, cano="1", acnt_prdt_cd="01",
                               app_key="k", app_secret="s", access_token="t")
        client.place_order(symbol="468530", side="buy", qty=5, price=80_000,
                           amount_krw=400_000, dry_run=False)
        self.assertEqual(len(spy.calls), 1, "종목당 상한 정확히 400,000원은 통과한다")
        with self.assertRaises(CapExceeded):
            client.place_order(symbol="468530", side="buy", qty=5, price=80_001,
                               amount_krw=400_001, dry_run=False)
        self.assertEqual(len(spy.calls), 1)

    def test_total_cap_blocks_second_order(self):
        cfg = Config(env="live", dry_run=False, allow_live=True)
        spy = SpyTransport()
        client = kis.KisClient(cfg, transport=spy, cano="1", acnt_prdt_cd="01",
                               app_key="k", app_secret="s", access_token="t")
        with self.assertRaises(CapExceeded):
            client.place_order(symbol="445680", side="buy", qty=9, price=44_600,
                               amount_krw=400_000, used_total_krw=500_000, dry_run=False)
        self.assertEqual(spy.calls, [], "합산 80만 원을 넘으면 transport 를 부르지 않는다")

    def test_symbol_guard_blocks(self):
        from protina_curiox.guards import SymbolGuardBlocked
        spy = SpyTransport()
        client = kis.KisClient(Config(), transport=spy)
        with self.assertRaises(SymbolGuardBlocked):
            client.quote("005930")
        self.assertEqual(spy.calls, [])

    def test_live_client_requires_open_gate(self):
        with self.assertRaises(LiveBlocked):
            kis.live_client(Config())
        with self.assertRaises(kis.NoTransport):
            kis.live_client(Config(env="live", dry_run=False, allow_live=True))


class ParseTest(unittest.TestCase):
    def test_quote_uses_two_gets_for_recorded_responses(self):
        fixture = json.loads(Path(__file__).with_name("kis_live_20261229_0901.json")
                             .read_text(encoding="utf-8"))
        self.assertNotIn("askp1", fixture["price"]["output"])
        opener = mock.Mock(side_effect=[(200, fixture["price"]), (200, fixture["book"])])
        transport = kis.HttpTransport(app_key="k", app_secret="s", access_token="t",
                                     opener=opener)
        client = kis.KisClient(Config(), transport=transport)

        quote = client.quote("468530")

        self.assertEqual((quote.last, quote.ask1, quote.bid1), (110_700, 110_900, 110_700))
        self.assertEqual(opener.call_count, 2)
        self.assertEqual(
            [(method, url, headers["tr_id"], body)
             for method, url, headers, body, _ in (call.args for call in opener.call_args_list)],
            [
                ("GET", client.base_url + "/uapi/domestic-stock/v1/quotations/inquire-price"
                 "?FID_COND_MRKT_DIV_CODE=J&FID_INPUT_ISCD=468530", "FHKST01010100", None),
                ("GET", client.base_url + "/uapi/domestic-stock/v1/quotations/"
                 "inquire-asking-price-exp-ccn?FID_COND_MRKT_DIV_CODE=J&FID_INPUT_ISCD=468530",
                 "FHKST01010200", None),
            ],
        )

    def setUp(self):
        self.price = {"rt_cd": "0", "output": {
            "stck_prpr": "71700", "acml_vol": "1000", "vi_cls_code": "N"}}
        self.book = {"rt_cd": "0", "output1": {"askp1": "71800", "bidp1": "71700"}}

    def test_parse_price(self):
        quote = kis.parse_price("468530", self.price, self.book)
        self.assertEqual((quote.last, quote.volume, quote.vi_code), (71_700, 1000, "N"))
        self.assertEqual(quote.spread, 100)

    def test_parse_price_failure(self):
        failure = {"rt_cd": "1", "msg1": "error"}
        for price, book in ((failure, self.book), (self.price, failure),
                            ({"rt_cd": "0", "output": {}}, self.book),
                            (self.price, {"rt_cd": "0", "output1": {}})):
            with self.subTest(price=price, book=book), self.assertRaises(QuoteFailed):
                kis.parse_price("468530", price, book)

    def test_parse_price_rejects_invalid_numbers(self):
        for fields in (self.price["output"], self.book["output1"]):
            for field, original in fields.copy().items():
                if field == "vi_cls_code":
                    continue
                for invalid in ("abc", "-1", "NaN", "Infinity"):
                    with self.subTest(field=field, value=invalid):
                        fields[field] = invalid
                        with self.assertRaises(QuoteFailed):
                            kis.parse_price("468530", self.price, self.book)
                fields[field] = original

    def test_parse_price_accepts_zero_on_either_side_of_book(self):
        for ask, bid in ((0, 71_700), (71_800, 0)):
            with self.subTest(ask=ask, bid=bid):
                self.book["output1"] = {"askp1": str(ask), "bidp1": str(bid)}
                quote = kis.parse_price("468530", self.price, self.book)
                self.assertEqual((quote.ask1, quote.bid1), (ask, bid))


if __name__ == "__main__":
    unittest.main()
