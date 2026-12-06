"""KIS 래퍼·전송 가드 단위 테스트 — 네트워크·API 호출 없음(가짜 클라이언트).

덮는 것
  - daily(): xymd(YYYYMMDD) → YYYY-MM-DD 정규화 (버그1)
  - holdings(): NASD/NYSE/AMEX 3거래소 합산·중복 제거 (보완)
  - order(sell): TR 미지원/부재 오류에서만 VTTT1001U↔VTTT1006U 교차 시도 (보완)
  - runner.send_orders(): 매도 실패 시 남은 매수 중단 (보완)

실행: python -m unittest discover -s tests -v  (kis-us-dual-mom 폴더에서)
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import runner                                        # noqa: E402
from usdm import strategy                            # noqa: E402
from usdm.config import load_config                  # noqa: E402
from usdm.kis import KISClient, KISError, LiveTradingBlocked, iso_date, tr_unsupported  # noqa: E402
from usdm.plan import Order                          # noqa: E402


def paper_client() -> KISClient:
    return KISClient(load_config(None, env="paper"))


class FakeGetClient(KISClient):
    """_get 만 갈아 끼운 클라이언트. key = EXCD 또는 OVRS_EXCG_CD."""

    def __init__(self, responses: dict):
        super().__init__(load_config(None, env="paper"))
        self.responses = responses
        self.calls: list[tuple[str, dict]] = []

    def _get(self, path: str, tr_id: str, params: dict) -> dict:
        self.calls.append((path, dict(params)))
        key = params.get("EXCD") or params.get("OVRS_EXCG_CD")
        res = self.responses[key]
        if isinstance(res, Exception):
            raise res
        return res


class FakePostClient(KISClient):
    """_post 만 갈아 끼운 클라이언트. bodies 를 순서대로 돌려준다(예외면 raise)."""

    def __init__(self, bodies: list):
        super().__init__(load_config(None, env="paper"))
        self.bodies = list(bodies)
        self.tr_ids: list[str] = []

    def _post(self, path: str, tr_id: str, body: dict) -> dict:
        self.tr_ids.append(tr_id)
        b = self.bodies.pop(0)
        if isinstance(b, Exception):
            raise b
        return b


class TestDailyDates(unittest.TestCase):
    def test_xymd_normalized_to_iso(self):
        client = FakeGetClient({"NAS": {"output2": [
            {"xymd": "20261130", "clos": "102.50"},
            {"xymd": "20261127", "clos": "101.00"},
        ]}})
        got = client.daily("NAS", "SPY", sessions=10)
        self.assertEqual(got, [("2026-11-27", 101.0), ("2026-11-30", 102.5)])

    def test_already_iso_date_kept(self):
        self.assertEqual(iso_date("2026-11-30"), "2026-11-30")
        self.assertEqual(iso_date(" 20261130 "), "2026-11-30")
        self.assertEqual(iso_date(""), "")

    def test_duplicate_dates_are_deduped(self):
        client = FakeGetClient({"NAS": {"output2": [
            {"xymd": "20261130", "clos": "102.50"},
            {"xymd": "2026-11-30", "clos": "102.75"},
        ]}})
        self.assertEqual(client.daily("NAS", "SPY", sessions=10), [("2026-11-30", 102.75)])

    def test_normalized_series_finds_last_completed_month_end(self):
        # 버그1 회귀: xymd가 YYYYMMDD면 d[:7]="2026113" 이고 today[:7]="2026-12" 라
        # 비교가 성립하지 않아 신호일을 못 찾았다.
        client = FakeGetClient({"NAS": {"output2": [
            {"xymd": "20261030", "clos": "100.00"},
            {"xymd": "20261127", "clos": "101.00"},
            {"xymd": "20261130", "clos": "102.00"},
            {"xymd": "20261204", "clos": "103.00"},
        ]}})
        series = client.daily("NAS", "SPY", sessions=10)
        self.assertTrue(all(len(d) == 10 and d[4] == "-" and d[7] == "-" for d, _ in series))
        self.assertEqual(strategy.last_completed_month_end(series, today="2026-12-06"), "2026-11-30")
        self.assertEqual(strategy.last_completed_month_end(series, today="2026-12-04"), "2026-11-30")
        # 진행 중인 달(2026-11) 안에서는 그 앞 월말
        self.assertEqual(strategy.last_completed_month_end(series, today="2026-11-15"), "2026-10-30")


def bal(*rows: tuple[str, str]) -> dict:
    return {"rt_cd": "0", "output1": [{"ovrs_pdno": tk, "ovrs_cblc_qty": q} for tk, q in rows]}


class TestHoldings(unittest.TestCase):
    def test_merges_three_exchanges(self):
        client = FakeGetClient({
            "NASD": bal(("SPYM", "56")),
            "NYSE": bal(("SGOV", "25")),
            "AMEX": bal(),
        })
        got = client.holdings()
        self.assertEqual(got, {"SPYM": 56, "SGOV": 25})
        asked = [p["OVRS_EXCG_CD"] for _, p in client.calls]
        self.assertEqual(sorted(asked), ["AMEX", "NASD", "NYSE"])

    def test_duplicate_ticker_counted_once(self):
        client = FakeGetClient({
            "NASD": bal(("SPYM", "56")),
            "NYSE": bal(("SPYM", "56")),
            "AMEX": bal(),
        })
        self.assertEqual(client.holdings(), {"SPYM": 56})   # 112로 부풀지 않는다

    def test_single_exchange_still_selectable(self):
        client = FakeGetClient({"NYSE": bal(("SGOV", "25"))})
        self.assertEqual(client.holdings("NYSE"), {"SGOV": 25})
        self.assertEqual(len(client.calls), 1)

    def test_zero_qty_rows_ignored(self):
        client = FakeGetClient({"NASD": bal(("SPYM", "0"), ("IEF", "3")),
                                "NYSE": bal(), "AMEX": bal()})
        self.assertEqual(client.holdings(), {"IEF": 3})

    def test_query_failure_is_raised(self):
        # 일부 거래소만 읽은 잔고로 주문을 계획하면 비중이 틀어지므로 숨기지 않는다.
        client = FakeGetClient({
            "NASD": bal(("SPYM", "56")),
            "NYSE": KISError("HTTP 500", rt_cd="1"),
            "AMEX": bal(),
        })
        with self.assertRaises(KISError):
            client.holdings()


class TestSellTrFallback(unittest.TestCase):
    def order_body(self) -> dict:
        return {"rt_cd": "1", "msg_cd": "MJG2001", "msg1": "모의투자에서 지원하지 않는 TR입니다."}

    def test_tr_not_supported_tries_alt_once(self):
        client = FakePostClient([self.order_body(), {"rt_cd": "0", "output": {"ODNO": "1234"}}])
        res = client.order("sell", "SPYM", 5, 85.28, "AMEX")
        self.assertEqual(client.tr_ids, ["VTTT1001U", "VTTT1006U"])   # 교차 시도 1회
        self.assertEqual(str(res["rt_cd"]), "0")
        self.assertEqual(res["tr_alt"], "VTTT1006U")

    def test_generic_rejection_is_not_resent(self):
        # 잔고 부족·호가 오류·장시간 외 같은 일반 거부에서 재전송하면 같은 주문이 두 번 나간다.
        body = {"rt_cd": "1", "msg_cd": "APBK1234", "msg1": "주문가능금액이 부족합니다."}
        client = FakePostClient([body])
        res = client.order("sell", "SPYM", 5, 85.28, "AMEX")
        self.assertEqual(client.tr_ids, ["VTTT1001U"])
        self.assertEqual(str(res["rt_cd"]), "1")

    def test_market_hours_rejection_is_not_resent(self):
        body = {"rt_cd": "1", "msg_cd": "APBK0000", "msg1": "장운영시간이 아닙니다. 주문할 수 없습니다."}
        client = FakePostClient([body])
        client.order("sell", "SPYM", 5, 85.28, "AMEX")
        self.assertEqual(len(client.tr_ids), 1)

    def test_buy_never_tries_alt_tr(self):
        body = {"rt_cd": "1", "msg_cd": "MJG2001", "msg1": "모의투자에서 지원하지 않는 TR입니다."}
        client = FakePostClient([body])
        client.order("buy", "SPYM", 5, 86.14, "AMEX")
        self.assertEqual(client.tr_ids, ["VTTT1002U"])

    def test_http_error_becomes_rejection(self):
        client = FakePostClient([KISError("HTTP 404 /uapi/overseas-stock/v1/trading/order", rt_cd="1")])
        res = client.order("buy", "SPYM", 1, 86.14, "AMEX")
        self.assertEqual(str(res["rt_cd"]), "1")
        self.assertIn("HTTP 404", res["msg1"])

    def test_tr_unsupported_classifier(self):
        self.assertTrue(tr_unsupported({"rt_cd": "1", "msg_cd": "X", "msg1": "해당 TR_ID는 존재하지 않습니다."}))
        self.assertTrue(tr_unsupported({"rt_cd": "1", "msg1": "모의투자에서 지원하지 않는 TR입니다."}))
        self.assertFalse(tr_unsupported({"rt_cd": "1", "msg1": "모의투자는 시장가 주문을 지원하지 않습니다."}))
        self.assertFalse(tr_unsupported({"rt_cd": "1", "msg1": "주문가능금액이 부족합니다."}))
        self.assertFalse(tr_unsupported({"rt_cd": "0"}))


class FakeTrader:
    def __init__(self, fail_sides: tuple[str, ...] = ("sell",)):
        self.calls: list[tuple[str, str, int]] = []
        self.fail_sides = fail_sides

    def order(self, side: str, ticker: str, qty: int, price: float, excg: str) -> dict:
        self.calls.append((side, ticker, qty))
        if side in self.fail_sides:
            raise KISError("주문 거부", rt_cd="1", msg_cd="APBK1234", body={"rt_cd": "1"})
        return {"rt_cd": "0", "output": {"ODNO": f"O{len(self.calls)}"}}


ORDERS = [
    Order("sell", "SPYM", 56, 85.28, "AMEX"),
    Order("buy", "IEF", 52, 94.52, "NASD"),
    Order("buy", "SGOV", 25, 100.97, "NYSE"),
]


class TestSendGuard(unittest.TestCase):
    def test_sell_failure_stops_following_buys(self):
        trader = FakeTrader(fail_sides=("sell",))
        sent = runner.send_orders(trader, ORDERS, out=lambda *a, **k: None)
        self.assertEqual(trader.calls, [("sell", "SPYM", 56)])     # 매수는 호출조차 안 된다
        self.assertFalse(sent[0]["ok"])
        self.assertTrue(sent[1]["skipped"])
        self.assertTrue(sent[2]["skipped"])
        self.assertIn("매도", sent[1]["msg"])

    def test_all_ok_sells_then_buys(self):
        trader = FakeTrader(fail_sides=())
        sent = runner.send_orders(trader, ORDERS, out=lambda *a, **k: None)
        self.assertEqual([c[0] for c in trader.calls], ["sell", "buy", "buy"])
        self.assertTrue(all(s["ok"] for s in sent))
        self.assertFalse(any(s.get("skipped") for s in sent))
        self.assertEqual(sent[0]["odno"], "O1")

    def test_buy_rejection_does_not_stop_later_buys(self):
        trader = FakeTrader(fail_sides=("buy",))
        sent = runner.send_orders(trader, ORDERS, out=lambda *a, **k: None)
        self.assertEqual([c[0] for c in trader.calls], ["sell", "buy", "buy"])
        self.assertTrue(sent[0]["ok"])
        self.assertFalse(sent[1]["ok"])
        self.assertFalse(sent[2]["ok"])

    def test_live_block_propagates(self):
        class Blocker:
            def order(self, *a, **k):
                raise LiveTradingBlocked("실전 차단")

        with self.assertRaises(LiveTradingBlocked):
            runner.send_orders(Blocker(), ORDERS, out=lambda *a, **k: None)


class TestSignalCalendar(unittest.TestCase):
    """신호일 달력은 신호 유니버스 첫 종목을 쓰고, 없으면 방어·완충·남은 종목으로 내려간다."""

    def test_uses_first_signal_ticker(self):
        qqqm = [("2026-11-30", 269.52)]
        prices = {"QQQM": qqqm, "SPYM": [("2026-11-30", 85.71)], "IEF": [("2026-11-30", 90.88)]}
        self.assertIs(runner.signal_calendar(prices, ["QQQM", "SPYM"], ["IEF", "SGOV"]), qqqm)

    def test_falls_back_to_fallback_then_any(self):
        ief = [("2026-11-28", 90.9)]
        self.assertEqual(runner.signal_calendar({"IEF": ief}, ["QQQM", "SPYM"], ["IEF"]), ief)
        spy = [("2026-11-28", 728.08)]
        self.assertEqual(runner.signal_calendar({"SPY": spy}, ["QQQM"], ["IEF"]), spy)

    def test_empty_is_empty(self):
        self.assertEqual(runner.signal_calendar({}, ["QQQM"], ["IEF"]), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
