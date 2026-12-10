import json
import os
import tempfile
import unittest

from ussb.data import (
    Bar,
    DataError,
    PriceBook,
    apply_proxies,
    fetch_yahoo,
    load_csv,
    parse_chart,
)


def _payload(ticker="TEST", n=3, with_null=False):
    base = 1_600_000_000  # 2020-09-13 UTC
    stamps = [base + i * 86400 for i in range(n)]
    closes = [10.0 + i for i in range(n)]
    opens = [c - 0.5 for c in closes]
    highs = [c + 1.0 for c in closes]
    lows = [c - 1.0 for c in closes]
    adj = [c * 2 for c in closes]  # 2배 조정 → 배당 재투자 가정
    quote = [{"open": opens, "high": highs, "low": lows, "close": closes,
              "volume": [1000] * n}]
    if with_null:
        quote[0]["close"] = [None] + closes[1:]
    return {"chart": {"result": [{
        "meta": {"symbol": ticker},
        "timestamp": stamps,
        "indicators": {"quote": quote, "adjclose": [{"adjclose": adj}]},
    }], "error": None}}


class DataTests(unittest.TestCase):
    def test_parse_chart_adjusts_ohlc(self):
        bars = parse_chart(_payload(n=3), "TEST")
        self.assertEqual(len(bars), 3)
        self.assertAlmostEqual(bars[0].close, 20.0)      # 10 × (20/10)
        self.assertAlmostEqual(bars[0].open, 19.0)       # 9.5 × 2
        self.assertAlmostEqual(bars[0].high, 22.0)
        self.assertAlmostEqual(bars[0].adj_close, 20.0)

    def test_parse_chart_skips_null_rows(self):
        bars = parse_chart(_payload(n=3, with_null=True), "TEST")
        self.assertEqual(len(bars), 2)

    def test_parse_chart_error(self):
        with self.assertRaises(DataError):
            parse_chart({"chart": {"result": [], "error": {"code": "Not Found"}}}, "NOPE")

    def test_cache_roundtrip_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            class Stub:
                pass

            # 첫 호출은 네트워크 없이 캐시 파일을 직접 만든 뒤 오프라인으로 읽는다.
            from ussb.data import _write_cache

            bars = parse_chart(_payload(n=3), "TEST")
            _write_cache(tmp, "TEST", "2020-01-01", "2021-01-01", bars)
            offline = fetch_yahoo("TEST", "2020-01-01", "2021-01-01", cache_dir=tmp, offline=True)
            self.assertEqual(len(offline), 3)
            self.assertEqual(offline[0].date, bars[0].date)

    def test_offline_without_cache_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(DataError):
                fetch_yahoo("NOPE", "2020-01-01", "2021-01-01", cache_dir=tmp, offline=True)

    def test_apply_proxies_splices_history(self):
        dates = [f"2020-01-{d:02d}" for d in range(1, 11)]

        def bars(prices):
            return [Bar(date=d, open=p, high=p * 1.01, low=p * 0.99, close=p,
                        adj_close=p, volume=1.0) for d, p in zip(dates, prices)]

        qqq = bars([100 + i for i in range(10)])
        qqqm_dates = dates[5:]
        qqqm = [Bar(date=d, open=200 + i, high=(200 + i) * 1.01, low=(200 + i) * 0.99,
                    close=200 + i, adj_close=200 + i, volume=1.0)
                for i, d in enumerate(qqqm_dates)]  # 6일째부터 상장
        book = PriceBook({"QQQ": qqq, "QQQM": qqqm})
        out = apply_proxies(book, {"QQQM": "QQQ"})
        merged = out.bars("QQQM")
        self.assertEqual(len(merged), 10)
        self.assertEqual(out.synthetic["QQQM"], qqqm[0].date)
        # 이음새: 첫 자기 봉 가격은 그대로, 이전 봉은 비율만큼 축소
        ratio = qqqm[0].close / next(b for b in qqq if b.date == qqqm[0].date).close
        self.assertAlmostEqual(merged[0].close, 100.0 * ratio)
        self.assertAlmostEqual(merged[5].close, qqqm[0].close)

    def test_pricebook_queries(self):
        dates = [f"2020-02-{d:02d}" for d in range(1, 11)]
        bars = [Bar(date=d, open=10, high=11, low=9, close=10 + i, adj_close=10 + i, volume=1)
                for i, d in enumerate(dates)]
        book = PriceBook({"X": bars})
        self.assertAlmostEqual(book.close("X", dates[-1]), 19)
        self.assertEqual(len(book.closes("X", dates[-1], 3)), 3)
        self.assertEqual(book.closes("X", dates[0], 3), [])
        self.assertIsNone(book.close("X", "2020-03-01"))
        ends = book.month_ends("X")
        self.assertEqual(ends, [dates[-1]])

    def test_load_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "X.csv")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("Date,Open,High,Low,Close,Adj Close,Volume\n")
                fh.write("2020-01-02,10,11,9,10.5,21,100\n")
                fh.write("2020-01-03,10.6,11.2,10,10.8,21.6,120\n")
            bars = load_csv("X", path)
            self.assertEqual(len(bars), 2)
            self.assertAlmostEqual(bars[0].close, 21.0)  # 조정 반영
            self.assertAlmostEqual(bars[1].open, 21.2)


if __name__ == "__main__":
    unittest.main()
