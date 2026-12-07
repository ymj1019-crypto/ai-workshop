"""네트워크 없이 도는 백엔드 테스트.

실행: python -m unittest discover -s tests -v
"""

import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app as st  # noqa: E402


class FakeNaver(st.QuoteProvider):
    name = "naver"
    configured = True

    def __init__(self):
        self.calls = []
        self.last_errors = {}

    def fetch(self, codes):
        self.calls.append(list(codes))
        self.last_errors = {}
        return {
            code: {
                "name": "국내" + code,
                "price": 186500,
                "change": -2300,
                "change_pct": -1.22,
                "currency": "KRW",
                "exchange": "코스피",
                "market_status": "OPEN",
                "as_of": "2026-12-07T18:01:00+09:00",
                "source": "naver",
            }
            for code in codes
            if code.isdigit()
        }


class FakeYahoo(st.QuoteProvider):
    name = "yahoo"
    configured = True

    def __init__(self, fail=()):
        self.fail = set(fail)
        self.calls = []
        self.last_errors = {}

    def fetch(self, codes):
        self.calls.append(list(codes))
        self.last_errors = {}
        out = {}
        for code in codes:
            if code in self.fail:
                self.last_errors[code] = "HTTP 404"
                continue
            out[code] = {
                "name": code,
                "price": 85.71,
                "change": -1.29,
                "change_pct": -1.483,
                "currency": "USD",
                "exchange": "NYSEArca",
                "source": "yahoo",
            }
        if codes and not out:
            raise st.QuoteProviderError("HTTP 404")
        return out


class BaseCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "data" / "portfolio.json"
        self.naver = FakeNaver()
        self.yahoo = FakeYahoo()
        self.provider = st.CompositeProvider(domestic=self.naver, foreign=self.yahoo)
        self.app = st.create_app({
            "TESTING": True,
            "PORTFOLIO_FILE": str(self.path),
            "QUOTE_PROVIDER": self.provider,
            "QUOTE_TTL_SECONDS": 20,
            "SEED_PORTFOLIO": None,
            "KIS_BRIDGE_ENABLED": False,   # 단위 테스트는 네트워크·gog 를 부르지 않는다
        })
        self.client = self.app.test_client()


class PortfolioTests(BaseCase):
    def test_empty_when_file_missing(self):
        res = self.client.get("/api/portfolio")
        body = res.get_json()
        self.assertEqual(res.status_code, 200)
        self.assertTrue(body["ok"])
        self.assertFalse(body["exists"])
        self.assertEqual(body["portfolio"]["cash"], 0)
        for track_id in ("us_a_65_35", "kr_v3_shadow", "protina_8"):
            self.assertIn(track_id, body["tracks"])
        us = body["tracks"]["us_a_65_35"]
        self.assertIsNone(us["current"]["risky_weight"])
        self.assertEqual(us["sources"]["us_a_65_35.current.risky_weight"], "unset")
        self.assertIn("us_a_65_35.current.risky_weight", us["unset"])
        self.assertEqual(body["tracks"]["kr_v3_shadow"]["badge"], "DRY_RUN 미확인")
        self.assertEqual(body["tracks"]["protina_8"]["badge"], "모의·섀도 전용")

    def test_post_and_read_back(self):
        payload = {
            "currency": "KRW",
            "cash": 1000000,
            "positions": [
                {"code": "005930", "name": "삼성전자", "qty": 10, "avg_price": 70000,
                 "last_price": 71000, "track": "kr_v3_shadow", "opened_at": "2026-12-01"},
            ],
            "tracks": {"kr_v3_shadow": {"dry_run": True}},
        }
        res = self.client.post("/api/portfolio", json=payload)
        body = res.get_json()
        self.assertEqual(res.status_code, 200, body)
        self.assertTrue(self.path.exists())

        body = self.client.get("/api/portfolio").get_json()
        self.assertTrue(body["exists"])
        portfolio = body["portfolio"]
        self.assertEqual(portfolio["cash"], 1000000)
        self.assertEqual(portfolio["positions"][0]["code"], "005930")
        self.assertTrue(portfolio["updated_at"])

        kr = body["tracks"]["kr_v3_shadow"]
        self.assertTrue(kr["dry_run"])
        self.assertEqual(kr["badge"], "DRY_RUN")
        holding = kr["holdings"][0]
        self.assertEqual(holding["stop_price"], 65100)
        self.assertEqual(holding["take_profit_price"], 84000)
        self.assertEqual(holding["pnl_pct"], 1.43)
        self.assertIsNotNone(holding["held_business_days"])
        # 계좌 현금 1,000,000 + 평가 710,000 = 1,710,000
        self.assertAlmostEqual(kr["cash_weight"], round(1000000 / 1710000, 4), places=4)

    def test_validation_rejects_bad_input(self):
        bad = {"cash": -1, "positions": [{"code": "005930", "qty": 0, "avg_price": 1}]}
        res = self.client.post("/api/portfolio", json=bad)
        self.assertEqual(res.status_code, 400)
        self.assertFalse(res.get_json()["ok"])
        self.assertGreaterEqual(len(res.get_json()["errors"]), 2)

        dup = {"cash": 0, "positions": [
            {"code": "005930", "qty": 1, "avg_price": 1},
            {"code": "005930", "qty": 2, "avg_price": 1},
        ]}
        res = self.client.post("/api/portfolio", json=dup)
        self.assertEqual(res.status_code, 400)

        bad_track = {"cash": 0, "positions": [], "tracks": {"kr_v3_shadow": {"signals": "x"}}}
        self.assertEqual(self.client.post("/api/portfolio", json=bad_track).status_code, 200)

        bad_json = self.client.post("/api/portfolio", data="not json",
                                    content_type="text/plain")
        self.assertEqual(bad_json.status_code, 400)

    def test_unknown_track_rejected(self):
        payload = {"cash": 0, "positions": [
            {"code": "005930", "qty": 1, "avg_price": 1, "track": "nope"},
        ]}
        res = self.client.post("/api/portfolio", json=payload)
        self.assertEqual(res.status_code, 400)
        self.assertIn("track", res.get_json()["errors"][0])

    def test_us_a_weights_and_band(self):
        payload = {
            "currency": "USD",
            "cash": 132.5,
            "positions": [
                {"code": "SPYM", "qty": 56, "avg_price": 86.14, "last_price": 85.71,
                 "track": "us_a_65_35"},
                {"code": "SGOV", "qty": 25, "avg_price": 100.97, "last_price": 100.47,
                 "track": "us_a_65_35"},
            ],
            "tracks": {"us_a_65_35": {"status": "paper", "selected_asset": "SPYM",
                                      "signal_month": "2026-11"}},
        }
        self.assertEqual(self.client.post("/api/portfolio", json=payload).status_code, 200)
        us = self.client.get("/api/portfolio").get_json()["tracks"]["us_a_65_35"]
        total = 132.5 + 56 * 85.71 + 25 * 100.47
        self.assertAlmostEqual(us["current"]["risky_weight"], round(56 * 85.71 / total, 4), places=4)
        self.assertAlmostEqual(us["current"]["safe_weight"], round(25 * 100.47 / total, 4), places=4)
        self.assertFalse(us["band_exceeded"])
        self.assertEqual(us["status_label"], "모의 기록 중")
        self.assertEqual(us["currency"], "USD")

    def test_us_a_band_exceeded(self):
        payload = {
            "currency": "USD", "cash": 0,
            "positions": [
                {"code": "SPYM", "qty": 100, "avg_price": 100, "last_price": 100,
                 "track": "us_a_65_35"},
                {"code": "SGOV", "qty": 20, "avg_price": 100, "last_price": 100,
                 "track": "us_a_65_35"},
            ],
            "tracks": {"us_a_65_35": {"selected_asset": "SPYM"}},
        }
        self.client.post("/api/portfolio", json=payload)
        us = self.client.get("/api/portfolio").get_json()["tracks"]["us_a_65_35"]
        self.assertTrue(us["band_exceeded"])
        self.assertGreater(us["drift_pp"], 5)

    def test_missing_price_gives_null_weights(self):
        payload = {
            "currency": "USD", "cash": 100,
            "positions": [{"code": "SPYM", "qty": 1, "avg_price": 80, "track": "us_a_65_35"}],
            "tracks": {"us_a_65_35": {"selected_asset": "SPYM"}},
        }
        self.client.post("/api/portfolio", json=payload)
        us = self.client.get("/api/portfolio").get_json()["tracks"]["us_a_65_35"]
        self.assertIsNone(us["current"]["risky_weight"])
        self.assertIn("SPYM", us["reason"])
        self.assertEqual(us["sources"]["us_a_65_35.current.risky_weight"], "unset")

    def test_currency_mismatch_flagged(self):
        payload = {
            "currency": "KRW", "cash": 100000,
            "positions": [{"code": "SPYM", "qty": 1, "avg_price": 80, "last_price": 80,
                           "track": "us_a_65_35"}],
            "tracks": {"us_a_65_35": {"selected_asset": "SPYM"}},
        }
        self.client.post("/api/portfolio", json=payload)
        us = self.client.get("/api/portfolio").get_json()["tracks"]["us_a_65_35"]
        self.assertIsNone(us["current"]["risky_weight"])
        self.assertIn("통화", us["reason"])

    def test_unrecorded_track_is_null_not_zero(self):
        payload = {"currency": "KRW", "cash": 100000, "positions": [],
                   "tracks": {"kr_v3_shadow": {"dry_run": True}}}
        self.client.post("/api/portfolio", json=payload)
        tracks = self.client.get("/api/portfolio").get_json()["tracks"]
        us = tracks["us_a_65_35"]
        self.assertIsNone(us["current"]["risky_weight"])
        self.assertIsNone(us["band_exceeded"])
        self.assertIn("기록이 없습니다", us["reason"])
        self.assertEqual(us["currency"], "USD")
        self.assertIsNone(us["cash"])

    def test_protina_r_multiple_and_exit(self):
        portfolio = {
            "currency": "KRW", "cash": 0,
            "positions": [{"code": "005930", "qty": 1, "avg_price": 10000,
                           "stop_price": 9000, "last_price": 12500, "opened_at": "2026-12-01",
                           "track": "protina_8"}],
            "tracks": {"protina_8": {"mode": "shadow",
                                     "market": {"kosdaq_close": 900, "kosdaq_ma60": 850}}},
            "updated_at": None,
        }
        tracks = st.build_track_states(portfolio, date(2026, 12, 7))
        pt = tracks["protina_8"]
        holding = pt["holdings"][0]
        self.assertAlmostEqual(holding["r_multiple"], 2.5)
        self.assertTrue(holding["breakeven_at_1r"])
        self.assertTrue(holding["half_profit_at_2r"])
        self.assertEqual(holding["held_business_days"], 4)  # 12/1 화 ~ 12/7 월
        self.assertEqual(holding["exit_remaining_days"], 16)
        self.assertTrue(pt["filters"]["market"]["kosdaq_above_ma60"])

    def test_unset_filters_are_null(self):
        portfolio = {"currency": "KRW", "cash": 0, "positions": [],
                     "tracks": {"protina_8": {}}, "updated_at": None}
        pt = st.build_track_states(portfolio, date(2026, 12, 7))["protina_8"]
        self.assertIsNone(pt["filters"]["market"]["kosdaq_above_ma60"])
        self.assertIsNone(pt["filters"]["overheat_passed"])
        self.assertIn("protina_8.filters.market.kosdaq_above_ma60", pt["unset"])

    def test_account_summary_is_per_currency(self):
        portfolio = {"currency": "KRW", "cash": 5000,
                     "positions": [
                         {"code": "005930", "qty": 1, "avg_price": 1, "last_price": 70000},
                         {"code": "SPYM", "qty": 1, "avg_price": 1, "last_price": 85.71},
                     ], "tracks": {}, "updated_at": None}
        account = st.build_track_states(portfolio, date(2026, 12, 7))["account"]
        self.assertEqual(account["cash"], 5000)
        self.assertEqual(account["positions_value"]["KRW"], 70000)
        self.assertEqual(account["positions_value"]["USD"], 85.71)
        self.assertNotIn("total_value", account)


class QuoteTests(BaseCase):
    def test_quote_routes_by_market_and_caches(self):
        res = self.client.get("/api/quote?codes=005930,SPYM")
        body = res.get_json()
        self.assertEqual(res.status_code, 200, body)
        self.assertEqual(body["source"], "naver+yahoo")
        self.assertEqual({q["code"] for q in body["quotes"]}, {"005930", "SPYM"})
        domestic = next(q for q in body["quotes"] if q["code"] == "005930")
        self.assertEqual(domestic["price"], 186500)
        self.assertEqual(domestic["change"], -2300)
        self.assertFalse(domestic["cached"])
        self.assertEqual(self.naver.calls, [["005930"]])
        self.assertEqual(self.yahoo.calls, [["SPYM"]])

        body2 = self.client.get("/api/quote?codes=005930,SPYM").get_json()
        self.assertTrue(all(q["cached"] for q in body2["quotes"]))
        self.assertEqual(len(self.naver.calls), 1)
        self.assertEqual(len(self.yahoo.calls), 1)

    def test_quote_partial_failure(self):
        self.yahoo = FakeYahoo(fail={"QQQM"})
        self.provider.foreign = self.yahoo
        body = self.client.get("/api/quote?codes=005930,QQQM").get_json()
        self.assertEqual(len(body["quotes"]), 1)
        self.assertTrue(any("QQQM" in e and "HTTP 404" in e for e in body["errors"]))

    def test_quote_all_fail_is_502(self):
        self.provider.foreign = FakeYahoo(fail={"QQQM"})
        res = self.client.get("/api/quote?codes=QQQM")
        self.assertEqual(res.status_code, 502)
        self.assertFalse(res.get_json()["ok"])

    def test_quote_unconfigured(self):
        app = st.create_app({"TESTING": True,
                             "PORTFOLIO_FILE": str(self.path),
                             "KIS_BRIDGE_ENABLED": False,
                             "QUOTE_PROVIDER": st.UnconfiguredProvider()})
        client = app.test_client()
        res = client.get("/api/quote?codes=005930")
        body = res.get_json()
        self.assertEqual(res.status_code, 503)
        self.assertFalse(body["ok"])
        self.assertEqual(body["source"], "unconfigured")

    def test_quote_bad_codes(self):
        res = self.client.get("/api/quote?codes=!!")
        self.assertEqual(res.status_code, 400)
        res = self.client.get("/api/quote")
        self.assertEqual(res.status_code, 400)

    def test_naver_parse_keeps_source_values(self):
        payload = {"datas": [{
            "itemCode": "005930", "stockName": "삼성전자",
            "closePriceRaw": 186500, "compareToPreviousClosePriceRaw": -2300,
            "fluctuationsRatioRaw": -1.22, "marketStatus": "OPEN",
            "stockExchangeType": {"name": "코스피"},
            "localTradedAt": "2026-12-07T18:01:00.132259+09:00",
        }]}
        quote = st._parse_naver_payload(payload)["005930"]
        self.assertEqual(quote["price"], 186500)
        self.assertEqual(quote["change"], -2300)
        self.assertEqual(quote["change_pct"], -1.22)
        self.assertEqual(quote["market_status"], "OPEN")

    def test_yahoo_parse_keeps_source_values(self):
        payload = {"chart": {"result": [{"meta": {
            "symbol": "SPYM", "currency": "USD", "regularMarketPrice": 85.71,
            "chartPreviousClose": 87.0, "regularMarketChangePercent": -1.483,
            "fullExchangeName": "NYSEArca", "regularMarketTime": 1796418000,
        }}]}}
        quote = st._parse_yahoo_payload(payload, "SPYM")
        self.assertEqual(quote["price"], 85.71)
        self.assertEqual(quote["change"], -1.29)
        self.assertEqual(quote["change_pct"], -1.483)
        self.assertEqual(quote["change_source"], "computed")

    def test_yahoo_missing_price_raises(self):
        with self.assertRaises(st.QuoteProviderError):
            st._parse_yahoo_payload({"chart": {"result": [{"meta": {"symbol": "X"}}]}}, "X")


class MiscTests(BaseCase):
    def test_index_serves_ui_when_html_present(self):
        # 조이 UI(index.html)가 병합된 뒤로 / 는 API 안내가 아니라 화면을 냅니다.
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        body = res.get_data(as_text=True)
        self.assertIn('id="app"', body)
        self.assertIn("api/portfolio", body)
        self.assertTrue(self.client.get("/api/health").get_json()["index_html"])

    def test_index_notice_when_no_html(self):
        original = st.BASE_DIR
        st.BASE_DIR = Path(tempfile.mkdtemp())
        try:
            res = self.client.get("/")
        finally:
            st.BASE_DIR = original
        self.assertEqual(res.status_code, 200)
        self.assertIn("백엔드가 실행 중", res.get_data(as_text=True))

    def test_cors_header(self):
        res = self.client.get("/api/portfolio", headers={"Origin": "https://example.com"})
        allowed = res.headers.get("Access-Control-Allow-Origin")
        self.assertIn(allowed, ("*", "https://example.com"))

    def test_health(self):
        body = self.client.get("/api/health").get_json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["quote_provider"], "naver+yahoo")
        self.assertTrue(body["quote_configured"])

    def test_business_days_and_last_weekday(self):
        self.assertEqual(st.business_days_between(date(2026, 12, 4), date(2026, 12, 7)), 1)
        self.assertEqual(st.business_days_between(date(2026, 12, 7), date(2026, 12, 7)), 0)
        self.assertEqual(st.last_weekday_of_month(date(2026, 12, 7)), date(2026, 12, 31))
        self.assertEqual(st.last_weekday_of_month(date(2026, 1, 5)), date(2026, 1, 30))

    def test_post_creates_data_directory(self):
        self.assertFalse(self.path.parent.exists())
        res = self.client.post("/api/portfolio", json={"cash": 0, "positions": []})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(self.path.exists())

    def test_broken_file_returns_500(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("{not json", encoding="utf-8")
        res = self.client.get("/api/portfolio")
        self.assertEqual(res.status_code, 500)
        self.assertEqual(res.get_json()["source"], "portfolio-file")


class SeedAndLoadTests(BaseCase):
    """portfolio.json 이 없을 때 시드로 첫 화면을 채우고, /api/load 가 그 값을 돌려준다."""

    def setUp(self):
        super().setUp()
        self.app = st.create_app({
            "TESTING": True,
            "PORTFOLIO_FILE": str(self.path),
            "QUOTE_PROVIDER": self.provider,
            "QUOTE_TTL_SECONDS": 20,
            "KIS_BRIDGE_ENABLED": False,
        })
        self.client = self.app.test_client()

    def test_load_returns_seed_without_writing_file(self):
        res = self.client.get("/api/load")
        body = res.get_json()
        self.assertEqual(res.status_code, 200)
        self.assertTrue(body["ok"])
        self.assertFalse(body["exists"])
        self.assertTrue(body["seeded"])
        self.assertFalse(self.path.exists())
        self.assertNotIn("fetched_at", body)
        self.assertNotIn("time", body)

        us = body["tracks"]["us_a_65_35"]
        self.assertEqual(us["status"], "ready")
        self.assertEqual(us["status_label"], "모의 준비")
        self.assertEqual(us["selected_asset"], "SPYM")
        self.assertEqual(us["cash"], 7500)
        self.assertIsNone(us["current"]["risky_weight"])
        self.assertIsNone(us["band_exceeded"])
        self.assertIn("모의 준비", us["reason"])

        kr = body["tracks"]["kr_v3_shadow"]
        self.assertTrue(kr["dry_run"])
        self.assertEqual(kr["badge"], "DRY_RUN")
        self.assertTrue(kr["kill_switch_passed"])
        self.assertEqual(kr["signals"]["C"]["no_entry_reason"], "C_reference_regime_blocked")
        self.assertIn("실주문 0건", kr["signals"]["A"]["no_entry_reason"])

        pt = body["tracks"]["protina_8"]
        self.assertEqual(pt["mode"], "shadow")
        self.assertFalse(pt["filters"]["market"]["kosdaq_above_ma60"])
        self.assertEqual(len(pt["watchlist"]), 8)
        self.assertEqual(pt["watchlist"][0]["code"], "468530")
        self.assertEqual(pt["holdings"], [])

    def test_load_is_stable_between_calls(self):
        first = self.client.get("/api/load").get_json()
        second = self.client.get("/api/load").get_json()
        self.assertEqual(first, second)

    def test_load_matches_portfolio(self):
        load = self.client.get("/api/load").get_json()
        portfolio = self.client.get("/api/portfolio").get_json()
        self.assertEqual(load["portfolio"], portfolio["portfolio"])
        self.assertEqual(load["tracks"], portfolio["tracks"])

    def test_saved_record_replaces_seed(self):
        payload = {"currency": "KRW", "cash": 0, "positions": [],
                   "tracks": {"kr_v3_shadow": {"dry_run": True}}}
        self.assertEqual(self.client.post("/api/portfolio", json=payload).status_code, 200)
        body = self.client.get("/api/load").get_json()
        self.assertTrue(body["exists"])
        self.assertFalse(body["seeded"])
        self.assertEqual(body["tracks"]["protina_8"]["watchlist"], [])

    def test_ready_without_positions_has_no_band(self):
        payload = {
            "currency": "KRW", "cash": 0, "positions": [],
            "tracks": {"us_a_65_35": {"status": "ready", "selected_asset": "SPYM",
                                    "cash": 7500, "currency": "USD"}},
        }
        self.client.post("/api/portfolio", json=payload)
        us = self.client.get("/api/portfolio").get_json()["tracks"]["us_a_65_35"]
        self.assertIsNone(us["current"]["risky_weight"])
        self.assertIsNone(us["band_exceeded"])
        self.assertIn("모의 준비", us["reason"])

    def test_protina_watchlist_round_trip(self):
        payload = {
            "currency": "KRW", "cash": 0, "positions": [],
            "tracks": {"protina_8": {"mode": "shadow", "watchlist": [
                {"code": "468530", "name": "프로티나", "market": "KOSDAQ", "close": 63400,
                 "atr14_pct": 10.43, "turnover_krw": 16300000000, "note": "기준"},
            ]}},
        }
        self.client.post("/api/portfolio", json=payload)
        pt = self.client.get("/api/portfolio").get_json()["tracks"]["protina_8"]
        self.assertEqual(len(pt["watchlist"]), 1)
        self.assertEqual(pt["watchlist"][0]["name"], "프로티나")
        self.assertAlmostEqual(pt["watchlist"][0]["atr14_pct"], 10.43)


def kr_shadow_fixture(scans=3, entries=0, c_blocked=16, dry_run=True, stop=True):
    """집 PC shadow_v3.py 가 쓰는 형식과 같은 한국장 섀도 jsonl."""
    def track(entries_n=0, blocked=0):
        return {"entries": entries_n, "exits": 0, "wins": 0, "open": entries_n,
                "signals": entries_n, "cost_pct": 0.0, "net_pct": 0.0,
                "mdd_pct": 0.0, "blocked_total": blocked, "fresh_mark": True}

    rows = [
        {"timestamp": "2026-12-07T09:06:01+09:00", "event": "start", "mode": "shadow_only",
         "sector_count": 4},
        {"timestamp": "2026-12-07T09:06:39+09:00", "event": "reference_loaded",
         "mode": "shadow_only"},
    ]
    for i in range(scans):
        ts = "2026-12-07T09:%02d:44+09:00" % (6 + i)
        rows.append({"timestamp": ts, "event": "scan", "mode": "shadow_only",
                     "rank_rows": 60, "mapped_stocks": 16, "eligible_history": 8})
        rows.append({"timestamp": ts, "event": "paper_compare", "mode": "shadow_only",
                     "quote_count": 0, "quote_requests": 0, "dry_run": dry_run,
                     "tracks": {"A": track(entries), "B": track(),
                                "B_arrival": track(), "C": track(0, c_blocked)}})
    if stop:
        rows.append({"timestamp": "2026-12-07T15:20:00+09:00", "event": "stop",
                     "mode": "shadow_only"})
    return "\n".join(json.dumps(row, ensure_ascii=False) for row in rows)


class BridgeParseTests(unittest.TestCase):
    def test_parse_kr_shadow_summary(self):
        parsed = st._parse_kr_shadow(kr_shadow_fixture(scans=3))
        self.assertEqual(parsed["scans"], 3)
        self.assertEqual(parsed["events"], 9)
        self.assertTrue(parsed["dry_run"])
        self.assertEqual(parsed["rank_rows"], 60)
        self.assertEqual(parsed["mapped_stocks"], 16)
        self.assertEqual(parsed["eligible_history"], 8)
        self.assertEqual(parsed["last_event"], "stop")
        self.assertEqual(parsed["day"], "2026-12-07")
        self.assertEqual(parsed["last_at"], "2026-12-07T15:20:00+09:00")
        self.assertEqual(parsed["tracks"]["C"]["blocked_total"], 16)
        self.assertEqual(parsed["tracks"]["A"]["entries"], 0)
        self.assertIsInstance(parsed["tracks"]["A"]["entries"], int)

    def test_signals_keep_seed_wording(self):
        signals = st._kr_bridge_signals(st._parse_kr_shadow(kr_shadow_fixture(scans=2)))
        self.assertEqual(signals["A"]["signal"], "none")
        self.assertEqual(signals["A"]["no_entry_reason"], "12/7 2회 스캔 · 진입 0 · 실주문 0건")
        self.assertEqual(signals["C"]["no_entry_reason"], "C_reference_regime_blocked")

    def test_signals_enter_when_entries(self):
        parsed = st._parse_kr_shadow(kr_shadow_fixture(scans=1, entries=2, c_blocked=16))
        signals = st._kr_bridge_signals(parsed)
        self.assertEqual(signals["A"]["signal"], "enter")
        self.assertIn("진입 2", signals["A"]["no_entry_reason"])
        self.assertIn("보유 2", signals["A"]["no_entry_reason"])
        self.assertEqual(signals["C"]["no_entry_reason"], "C_reference_regime_blocked")

    def test_signals_without_dry_run_do_not_claim_zero_orders(self):
        parsed = st._parse_kr_shadow(kr_shadow_fixture(scans=1, dry_run=False))
        signals = st._kr_bridge_signals(parsed)
        self.assertNotIn("실주문 0건", signals["A"]["no_entry_reason"])

    def test_parse_rejects_empty_log(self):
        with self.assertRaises(st.BridgeSyncError):
            st._parse_kr_shadow("\n\n")

    def test_parse_tolerates_broken_lines(self):
        text = "not json\n" + kr_shadow_fixture(scans=1)
        parsed = st._parse_kr_shadow(text)
        self.assertEqual(parsed["scans"], 1)

    def test_us_paper_summary_parse(self):
        text = json.dumps({
            "cash": 8123.4, "currency": "usd", "status": "paper",
            "selected_asset": "qqm", "signal_month": "2026-12",
            "target_risky_weight": 65, "target_safe_weight": 35,
            "positions": [{"symbol": "QQQM", "qty": 10}],
        })
        parsed = st._parse_us_paper(text)
        summary = parsed["summary"]
        self.assertEqual(summary["cash"], 8123.4)
        self.assertEqual(summary["currency"], "USD")
        self.assertEqual(summary["status"], "paper")
        self.assertEqual(summary["selected_asset"], "QQM")
        self.assertEqual(summary["target_risky_weight"], 0.65)
        self.assertEqual(parsed["positions"], 1)

    def test_us_paper_rejects_non_json(self):
        with self.assertRaises(st.BridgeSyncError):
            st._parse_us_paper("# report\n- nothing\n")


class BridgeSyncTests(BaseCase):
    """gog 를 가짜로 바꾸고 캐시·실패 방어·/api/load 반영을 확인한다."""

    def setUp(self):
        super().setUp()
        self.bridge_dir = Path(self.tmp.name) / "mini-app-data"
        self.bridge_dir.mkdir(parents=True, exist_ok=True)
        original = st.DATA_DIR
        st.DATA_DIR = self.bridge_dir
        self.addCleanup(setattr, st, "DATA_DIR", original)
        workspace = st.WORKSPACE_ROOT
        st.WORKSPACE_ROOT = Path(self.tmp.name)
        self.addCleanup(setattr, st, "WORKSPACE_ROOT", workspace)
        self.calls = []

    def _patch_bridge_io(self, kr_body=None, us_body=None, kr_error=None):
        def fake_list(folder_id, timeout):
            self.calls.append(("ls", folder_id))
            if kr_error is not None:
                raise st.BridgeSyncError(kr_error)
            if folder_id == st.KIS_BRIDGE_FOLDERS["kr_shadow"]:
                return [{"id": "kr1", "name": "kr-shadow-2026-12-07.jsonl",
                         "modifiedTime": "2026-12-07T06:35:01.032Z",
                         "mimeType": "application/octet-stream"}]
            if folder_id == st.KIS_BRIDGE_FOLDERS["us_paper"]:
                if us_body is None:
                    return []
                return [{"id": "us1", "name": "us-paper-2026-12-07.json",
                         "modifiedTime": "2026-12-07T07:00:00.000Z",
                         "mimeType": "application/json"}]
            return []

        def fake_download(folder_key, meta, timeout):
            self.calls.append(("dl", meta["name"]))
            body = (kr_body or kr_shadow_fixture(scans=2)) if meta["id"] == "kr1" else (us_body or "{}")
            name = "kr-shadow-2026-12-07.jsonl" if meta["id"] == "kr1" else "us-paper-2026-12-07.json"
            raw_dir = st._bridge_download_dir()
            raw_dir.mkdir(parents=True, exist_ok=True)
            (raw_dir / name).write_text(body, encoding="utf-8")
            st._write_manifest_entry(folder_key, {"file_id": meta["id"], "name": name,
                                                  "modified": meta["modifiedTime"]})
            return name, body

        for target, fake in (("_bridge_list", fake_list), ("_bridge_download", fake_download)):
            patcher = mock.patch.object(st, target, fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _app_with_bridge(self):
        app = st.create_app({
            "TESTING": True,
            "PORTFOLIO_FILE": str(self.path),
            "QUOTE_PROVIDER": self.provider,
            "KIS_BRIDGE_ENABLED": True,
            "KIS_BRIDGE_SYNC": lambda: st.sync_kis_bridge(),
        })
        return app.test_client()

    def test_sync_writes_cache_and_reuses_it(self):
        self._patch_bridge_io()
        first = st.sync_kis_bridge()
        self.assertTrue(first["ok"])
        self.assertEqual(first["kr_shadow"]["parsed"]["scans"], 2)
        self.assertTrue(st.bridge_cache_path().exists())
        cached = json.loads(st.bridge_cache_path().read_text(encoding="utf-8"))
        self.assertEqual(cached["kr_shadow"]["file"], "kr-shadow-2026-12-07.jsonl")
        before = len(self.calls)
        second = st.sync_kis_bridge()
        self.assertEqual(len(self.calls), before)  # TTL 안에서는 gog 를 부르지 않는다
        self.assertEqual(second["kr_shadow"]["parsed"]["scans"], 2)

    def test_unchanged_file_is_not_downloaded_again(self):
        self._patch_bridge_io()
        st.sync_kis_bridge()
        self.assertIn(("dl", "kr-shadow-2026-12-07.jsonl"), self.calls)
        # TTL 을 지나 다시 동기화해도 같은 file_id·modifiedTime 이면 캐시를 쓴다
        cache = json.loads(st.bridge_cache_path().read_text(encoding="utf-8"))
        cache["synced_epoch"] = 0
        st.bridge_cache_path().write_text(json.dumps(cache), encoding="utf-8")
        downloads = [c for c in self.calls if c[0] == "dl"]
        st.sync_kis_bridge()
        self.assertEqual(len([c for c in self.calls if c[0] == "dl"]), len(downloads))

    def test_sync_failure_keeps_previous_cache(self):
        self._patch_bridge_io()
        st.sync_kis_bridge()
        cache = json.loads(st.bridge_cache_path().read_text(encoding="utf-8"))
        cache["synced_epoch"] = 0
        st.bridge_cache_path().write_text(json.dumps(cache), encoding="utf-8")
        with mock.patch.object(st, "_bridge_list",
                               mock.Mock(side_effect=st.BridgeSyncError("boom"))):
            result = st.sync_kis_bridge()
        self.assertFalse(result["ok"])
        self.assertTrue(any("boom" in e for e in result["errors"]))
        self.assertEqual(result["kr_shadow"]["parsed"]["scans"], 2)

    def test_load_reflects_drive_log(self):
        self._patch_bridge_io()
        client = self._app_with_bridge()
        body = client.get("/api/load").get_json()
        self.assertEqual(body["bridge"]["kr_shadow"]["file"], "kr-shadow-2026-12-07.jsonl")
        self.assertEqual(body["bridge"]["kr_shadow"]["scans"], 2)
        self.assertNotIn("synced_at", body["bridge"])

        kr = body["tracks"]["kr_v3_shadow"]
        self.assertEqual(kr["as_of"], "2026-12-07T15:20:00+09:00")
        self.assertEqual(kr["signals"]["A"]["no_entry_reason"], "12/7 2회 스캔 · 진입 0 · 실주문 0건")
        self.assertEqual(kr["signals"]["C"]["no_entry_reason"], "C_reference_regime_blocked")
        self.assertTrue(kr["dry_run"])
        self.assertTrue(kr["kill_switch_passed"])          # 로그에 없는 값은 시드 유지
        self.assertEqual(kr["bridge"]["mapped_stocks"], 16)

    def test_load_is_stable_with_bridge(self):
        self._patch_bridge_io()
        client = self._app_with_bridge()
        self.assertEqual(client.get("/api/load").get_json(), client.get("/api/load").get_json())

    def test_load_falls_back_to_seed_when_gog_fails(self):
        self._patch_bridge_io(kr_error="gog 없음")
        client = self._app_with_bridge()
        res = client.get("/api/load")
        body = res.get_json()
        self.assertEqual(res.status_code, 200)
        self.assertIsNone(body["bridge"]["kr_shadow"]["file"])
        kr = body["tracks"]["kr_v3_shadow"]
        self.assertIn("75회 스캔", kr["signals"]["A"]["no_entry_reason"])
        self.assertEqual(kr["as_of"], "2026-12-07T15:35:00+09:00")

    def test_load_keeps_seed_when_us_paper_empty(self):
        self._patch_bridge_io()
        body = self._app_with_bridge().get("/api/load").get_json()
        us = body["tracks"]["us_a_65_35"]
        self.assertEqual(us["status"], "ready")
        self.assertEqual(us["cash"], 7500)
        self.assertEqual(us["selected_asset"], "SPYM")
        self.assertEqual(body["bridge"]["us_paper"]["files"], 0)

    def test_load_merges_us_paper_summary(self):
        us_body = json.dumps({
            "cash": 8123.4, "currency": "USD", "status": "paper",
            "selected_asset": "QQQM", "signal_month": "2026-12",
            "target_risky_weight": 65, "target_safe_weight": 35,
        })
        self._patch_bridge_io(us_body=us_body)
        body = self._app_with_bridge().get("/api/load").get_json()
        us = body["tracks"]["us_a_65_35"]
        self.assertEqual(us["selected_asset"], "QQQM")
        self.assertEqual(us["cash"], 8123.4)
        self.assertEqual(us["status_label"], "모의 기록 중")
        self.assertTrue(body["bridge"]["us_paper"]["applied"])
        self.assertEqual(us["bridge"]["file"], "us-paper-2026-12-07.json")

    def test_bridge_failure_inside_app_is_200(self):
        app = st.create_app({
            "TESTING": True,
            "PORTFOLIO_FILE": str(self.path),
            "QUOTE_PROVIDER": self.provider,
            "KIS_BRIDGE_ENABLED": True,
            "KIS_BRIDGE_SYNC": mock.Mock(side_effect=RuntimeError("kaput")),
        })
        res = app.test_client().get("/api/load")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.get_json()["ok"])

    def _stage_copy(self, manifest_modified="2026-12-07T06:35:01.032Z", file_id="kr1"):
        raw = self.bridge_dir / "kis-bridge"
        raw.mkdir(parents=True, exist_ok=True)
        (raw / "kr-shadow-2026-12-07.jsonl").write_text(
            kr_shadow_fixture(scans=2), encoding="utf-8")
        (raw / "manifest.json").write_text(json.dumps({
            "kr_shadow": {"file_id": file_id, "name": "kr-shadow-2026-12-07.jsonl",
                          "modified": manifest_modified},
        }), encoding="utf-8")

    def test_backend_uses_staged_copy_when_download_refused(self):
        # 미니앱 백엔드는 gog --out(파일 쓰기)을 할 수 없다 — 받아 둔 사본을 읽는다
        self._stage_copy()
        files = [{"id": "kr1", "name": "kr-shadow-2026-12-07.jsonl",
                  "modifiedTime": "2026-12-07T06:35:01.032Z",
                  "mimeType": "application/octet-stream"}]
        with mock.patch.object(st, "_bridge_list", side_effect=lambda folder_id, timeout: (
                files if folder_id == st.KIS_BRIDGE_FOLDERS["kr_shadow"] else [])), \
                mock.patch.object(st, "_bridge_download",
                                  mock.Mock(side_effect=st.BridgeSyncError("backend_origin_readonly"))):
            result = st.sync_kis_bridge(force=True)
        self.assertTrue(result["ok"], result["errors"])
        self.assertFalse(result["kr_shadow"]["stale"])
        self.assertEqual(result["kr_shadow"]["parsed"]["scans"], 2)

    def test_newer_drive_file_without_download_is_marked_stale(self):
        # 받아 둔 사본이 Drive 최신 파일보다 낡았을 때: 사본을 쓰되 stale 로 표시
        self._stage_copy(manifest_modified="2026-12-06T23:00:00.000Z")
        files = [{"id": "kr1", "name": "kr-shadow-2026-12-07.jsonl",
                  "modifiedTime": "2026-12-07T06:35:01.032Z",
                  "mimeType": "application/octet-stream"}]
        with mock.patch.object(st, "_bridge_list", side_effect=lambda folder_id, timeout: (
                files if folder_id == st.KIS_BRIDGE_FOLDERS["kr_shadow"] else [])), \
                mock.patch.object(st, "_bridge_download",
                                  mock.Mock(side_effect=st.BridgeSyncError("backend_origin_readonly"))):
            result = st.sync_kis_bridge(force=True)
        self.assertFalse(result["ok"])
        self.assertTrue(result["kr_shadow"]["stale"])
        self.assertTrue(any("내려받을 수 없어" in e for e in result["errors"]))

    def test_new_day_without_download_keeps_prev_as_stale(self):
        self._patch_bridge_io()
        st.sync_kis_bridge(force=True)
        files = [{"id": "kr2", "name": "kr-shadow-2026-12-08.jsonl",
                  "modifiedTime": "2026-12-08T06:35:00.000Z",
                  "mimeType": "application/octet-stream"}]
        with mock.patch.object(st, "_bridge_list", side_effect=lambda folder_id, timeout: (
                files if folder_id == st.KIS_BRIDGE_FOLDERS["kr_shadow"] else [])), \
                mock.patch.object(st, "_bridge_download",
                                  mock.Mock(side_effect=st.BridgeSyncError("backend_origin_readonly"))):
            result = st.sync_kis_bridge(force=True)
        self.assertFalse(result["ok"])
        self.assertTrue(result["kr_shadow"]["stale"])
        self.assertEqual(result["kr_shadow"]["file"], "kr-shadow-2026-12-07.jsonl")
        self.assertEqual(result["kr_shadow"]["parsed"]["day"], "2026-12-07")

    def test_manifest_marks_downloaded_file(self):
        self._patch_bridge_io()
        st.sync_kis_bridge(force=True)
        manifest = json.loads((self.bridge_dir / "kis-bridge" / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["kr_shadow"]["file_id"], "kr1")
        self.assertEqual(manifest["kr_shadow"]["modified"], "2026-12-07T06:35:01.032Z")


if __name__ == "__main__":
    unittest.main()
