#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kis-trader-v3 모듈 단위 테스트 (표준 라이브러리 unittest).

실행 (저장소 루트에서):
    python3 -m unittest discover -s work/ai-workshop-repo/kis-trader-v3 -v
또는 폴더 안에서:
    python3 -m unittest test_v3 -v

네트워크·실계좌를 쓰지 않습니다. 가짜 시계·가짜 응답으로만 검사합니다.
"""
import threading
import time
import unittest

import risk
import scanner
import sector
import strategy_v3 as sv3


# ---------------- 테스트 도우미 ----------------
class FakeClock:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds


class NoJitter:
    @staticmethod
    def uniform(a, b):
        return 0.0


def make_bars(closes, volume=1_000_000, highs=None, lows=None):
    bars = []
    for i, c in enumerate(closes):
        bars.append({
            "open": c,
            "high": highs[i] if highs else c * 1.005,
            "low": lows[i] if lows else c * 0.995,
            "close": c,
            "volume": volume,
        })
    return bars


def path_bars(start=10_000.0, days=80, drift=0.003, dip_days=10, dip=0.002, rec=0.004):
    """앞구간 상승 → 짧은 눌림 → 회복으로 MA5>MA20>MA60을 만드는 일봉."""
    closes = [start]
    steady = days - dip_days - 10
    for _ in range(steady):
        closes.append(closes[-1] * (1 + drift))
    for _ in range(dip_days):
        closes.append(closes[-1] * (1 - dip))
    for _ in range(10):
        closes.append(closes[-1] * (1 + rec))
    return make_bars(closes)


def rising_index(days=80, start=2_500.0, drift=0.003):
    closes = [start]
    for _ in range(days - 1):
        closes.append(closes[-1] * (1 + drift))
    return make_bars(closes)


# ---------------- scanner ----------------
# 공식 예제 저장소(koreainvestment/open-trading-api, 2026-12-24 확인) 기준 요청 파라미터 키 집합
VOLUME_RANK_KEYS = {
    "FID_COND_MRKT_DIV_CODE", "FID_COND_SCR_DIV_CODE", "FID_INPUT_ISCD",
    "FID_DIV_CLS_CODE", "FID_BLNG_CLS_CODE", "FID_TRGT_CLS_CODE",
    "FID_TRGT_EXLS_CLS_CODE", "FID_INPUT_PRICE_1", "FID_INPUT_PRICE_2",
    "FID_VOL_CNT", "FID_INPUT_DATE_1",
}
FLUCTUATION_KEYS = {
    "FID_COND_MRKT_DIV_CODE", "FID_COND_SCR_DIV_CODE", "FID_INPUT_ISCD",
    "FID_RANK_SORT_CLS_CODE", "FID_INPUT_CNT_1", "FID_PRC_CLS_CODE",
    "FID_INPUT_PRICE_1", "FID_INPUT_PRICE_2", "FID_VOL_CNT",
    "FID_TRGT_CLS_CODE", "FID_TRGT_EXLS_CLS_CODE", "FID_DIV_CLS_CODE",
    "FID_RSFL_RATE1", "FID_RSFL_RATE2",
}
VOLUME_POWER_KEYS = {
    "FID_COND_MRKT_DIV_CODE", "FID_COND_SCR_DIV_CODE", "FID_INPUT_ISCD",
    "FID_DIV_CLS_CODE", "FID_INPUT_PRICE_1", "FID_INPUT_PRICE_2",
    "FID_VOL_CNT", "FID_TRGT_CLS_CODE", "FID_TRGT_EXLS_CLS_CODE",
}


class TestScannerParams(unittest.TestCase):
    def test_volume_rank_params(self):
        p = scanner.volume_rank_params("0001")
        self.assertEqual(set(p), VOLUME_RANK_KEYS)
        self.assertEqual(p["FID_COND_SCR_DIV_CODE"], "20171")
        self.assertEqual(p["FID_INPUT_ISCD"], "0001")
        self.assertEqual(p["FID_BLNG_CLS_CODE"], "3")       # 거래금액순
        self.assertEqual(p["FID_TRGT_EXLS_CLS_CODE"], "0000001101")
        self.assertEqual(p["FID_INPUT_PRICE_1"], "5000")
        self.assertEqual(p["FID_INPUT_PRICE_2"], "150000")
        self.assertEqual(p["FID_DIV_CLS_CODE"], "1")
        self.assertEqual(p["FID_INPUT_DATE_1"], "")

    def test_volume_rank_vol_cnt_is_volume_floor_not_limit(self):
        # FID_VOL_CNT 는 거래량 하한 — 후보 수 상한 limit(30)이 아니라 0(전체)이면 공란
        p = scanner.volume_rank_params("0001", limit=30)
        self.assertEqual(p["FID_VOL_CNT"], "")
        p = scanner.volume_rank_params("0001", limit=30, min_volume=1000)
        self.assertEqual(p["FID_VOL_CNT"], "1000")
        with self.assertRaises(ValueError):
            scanner.volume_rank_params("0001", min_volume=-1)

    def test_volume_rank_growth_and_blank_price(self):
        p = scanner.volume_rank_params("1001", sort="growth", apply_price_filter=False)
        self.assertEqual(p["FID_BLNG_CLS_CODE"], "1")
        self.assertEqual(p["FID_INPUT_PRICE_1"], "")
        self.assertEqual(p["FID_INPUT_PRICE_2"], "")
        with self.assertRaises(ValueError):
            scanner.volume_rank_params(sort="unknown")

    def test_fluctuation_params_fix_prc_cls(self):
        p = scanner.fluctuation_params("1001", rate_min=2.0, rate_max=15.0, limit=30)
        self.assertEqual(set(p), FLUCTUATION_KEYS)
        self.assertEqual(p["FID_COND_SCR_DIV_CODE"], "20170")
        self.assertEqual(p["FID_PRC_CLS_CODE"], "1")        # 전일 종가 대비
        self.assertEqual(p["FID_RANK_SORT_CLS_CODE"], "0")  # 공식 길이 2, 상승율순
        self.assertLessEqual(len(p["FID_RANK_SORT_CLS_CODE"]), 2)
        self.assertEqual(p["FID_INPUT_CNT_1"], "0")         # 공식 예제 값(전체)
        self.assertEqual(p["FID_VOL_CNT"], "")
        self.assertEqual(p["FID_TRGT_CLS_CODE"], "0")
        self.assertEqual(p["FID_DIV_CLS_CODE"], "0")
        self.assertEqual(p["FID_TRGT_EXLS_CLS_CODE"], scanner.EXCLUDE_CODE_DEFAULT)
        self.assertEqual(p["FID_RSFL_RATE1"], "2.00")
        self.assertEqual(p["FID_RSFL_RATE2"], "15.00")

    def test_volume_power_params(self):
        p = scanner.volume_power_params("0000")
        self.assertEqual(set(p), VOLUME_POWER_KEYS)
        self.assertNotIn("FID_INPUT_CNT_1", p)              # 규격 밖 파라미터 제거
        self.assertEqual(p["FID_COND_SCR_DIV_CODE"], "20168")
        self.assertEqual(p["FID_INPUT_ISCD"], "0000")
        self.assertEqual(p["FID_DIV_CLS_CODE"], "1")       # 보통주
        self.assertEqual(p["FID_VOL_CNT"], "")
        self.assertEqual(p["FID_TRGT_CLS_CODE"], "0")
        self.assertEqual(p["FID_TRGT_EXLS_CLS_CODE"], "0")
        self.assertEqual(scanner.volume_power_params("0000", min_volume=500)["FID_VOL_CNT"], "500")

    def test_exclude_code_default_bit_order(self):
        code = scanner.EXCLUDE_CODE_DEFAULT
        self.assertEqual(len(code), 10)
        self.assertTrue(set(code) <= {"0", "1"})
        # 공식 10자리 순서: 1 투자위험/경고/주의 2 관리종목 3 정리매매 4 불성실공시 5 우선주
        # 6 거래정지 7 ETF 8 ETN 9 신용주문불가 10 SPAC
        self.assertEqual(code[:6], "000000")
        self.assertEqual(code[6], "1")    # 7 ETF
        self.assertEqual(code[7], "1")    # 8 ETN
        self.assertEqual(code[8], "0")    # 9 신용주문불가 — 현금 전용이라 제외 안 함(의도)
        self.assertEqual(code[9], "1")    # 10 SPAC
        # PR #59(인트라데이)의 0000001111 과는 9번째 비트 하나만 다르다
        diff = [i for i, (a, b) in enumerate(zip(code, "0000001111")) if a != b]
        self.assertEqual(diff, [8])

    def test_scan_requests_budget(self):
        self.assertEqual(len(scanner.scan_requests()), 5)        # 2+2+1
        self.assertEqual(len(scanner.scan_requests(include_growth=True)), 6)
        self.assertEqual(len(scanner.scan_requests(include_strength=False)), 4)
        self.assertTrue(all(len(r) == 3 for r in scanner.scan_requests()))
        expected = {scanner.TR_VOLUME_RANK: VOLUME_RANK_KEYS,
                    scanner.TR_FLUCTUATION: FLUCTUATION_KEYS,
                    scanner.TR_VOLUME_POWER: VOLUME_POWER_KEYS}
        for tr, _path, params in scanner.scan_requests(include_growth=True):
            self.assertEqual(set(params), expected[tr])


class TestTokenBucket(unittest.TestCase):
    def test_burst_then_wait(self):
        clock = FakeClock()
        tb = scanner.TokenBucket(rate=2.0, burst=1, clock=clock.now, sleeper=clock.sleep)
        self.assertEqual(tb.acquire(), 0.0)
        self.assertEqual(tb.acquire(), 0.5)
        self.assertAlmostEqual(clock.t, 0.5)
        self.assertEqual(clock.sleeps, [0.5])

    def test_try_acquire(self):
        clock = FakeClock()
        tb = scanner.TokenBucket(rate=1.0, burst=2, clock=clock.now, sleeper=clock.sleep)
        self.assertTrue(tb.try_acquire())
        self.assertTrue(tb.try_acquire())
        self.assertFalse(tb.try_acquire())
        clock.t += 1.0
        self.assertTrue(tb.try_acquire())

    def test_profiles(self):
        live = scanner.bucket_for_profile("live")
        self.assertEqual((live.rate, live.burst), (14.0, 3.0))
        new3d = scanner.bucket_for_profile("new3d")
        self.assertEqual((new3d.rate, new3d.burst), (2.0, 1.0))
        self.assertEqual(scanner.bucket_for_profile("paper").rate, 1.0)
        with self.assertRaises(ValueError):
            scanner.bucket_for_profile("nope")

    def test_tokens_over_burst(self):
        tb = scanner.TokenBucket(rate=1.0, burst=1, clock=lambda: 0.0, sleeper=lambda s: None)
        with self.assertRaises(ValueError):
            tb.acquire(2)


class TestErrorPolicy(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(scanner.classify_response({"rt_cd": "0", "msg_cd": "MCA05918"}), "empty")
        self.assertEqual(scanner.classify_response({"rt_cd": "0", "msg_cd": "OK"}), "ok")
        self.assertEqual(scanner.classify_response({"rt_cd": "1", "msg_cd": "EGW00201"}), "retry")
        self.assertEqual(scanner.classify_response({"rt_cd": "1", "msg_cd": "EGW00300"}), "retry")
        self.assertEqual(scanner.classify_response({"rt_cd": "1", "msg_cd": "EGW00123"}), "token")
        self.assertEqual(scanner.classify_response({"rt_cd": "1", "msg_cd": "APBK9999"}), "error")
        self.assertEqual(scanner.classify_response(None, http_status=429), "retry")
        self.assertEqual(scanner.classify_response(None, http_status=503), "retry")

    def test_check_response(self):
        self.assertEqual(scanner.check_response({"rt_cd": "0", "msg_cd": "MCA05918"}), "empty")
        with self.assertRaises(scanner.RetryableKisError):
            scanner.check_response({"rt_cd": "1", "msg_cd": "EGW00201", "msg1": "초당 초과"})
        with self.assertRaises(scanner.TokenExpiredKisError):
            scanner.check_response({"rt_cd": "1", "msg_cd": "EGW00123"})
        with self.assertRaises(scanner.RetryableKisError):
            scanner.check_response("server error", http_status=500)
        with self.assertRaises(scanner.KisError):
            scanner.check_response({"rt_cd": "1", "msg_cd": "OTHER"})

    def test_backoff(self):
        self.assertAlmostEqual(scanner.backoff_delay(0, rand=NoJitter()), 0.15)
        self.assertAlmostEqual(scanner.backoff_delay(1, rand=NoJitter()), 0.30)
        self.assertAlmostEqual(scanner.backoff_delay(2, rand=NoJitter()), 0.60)
        self.assertAlmostEqual(scanner.backoff_delay(10, cap=5.0, rand=NoJitter()), 5.0)
        # 지터는 0~0.15 사이
        for _ in range(20):
            d = scanner.backoff_delay(0)
            self.assertGreaterEqual(d, 0.15)
            self.assertLessEqual(d, 0.30)

    def test_retry_then_success(self):
        clock = FakeClock()
        calls = {"n": 0}

        def fn():
            calls["n"] += 1
            if calls["n"] <= 2:
                raise scanner.RetryableKisError("EGW00201", "초당 초과")
            return "ok"

        pol = scanner.RetryPolicy(max_retries=2, sleeper=clock.sleep, rand=NoJitter())
        self.assertEqual(pol.run(fn), "ok")
        self.assertEqual(calls["n"], 3)
        self.assertEqual(pol.retry_delays, [0.15, 0.30])

    def test_retry_gives_up(self):
        clock = FakeClock()

        def fn():
            raise scanner.RetryableKisError("EGW00300", "라우팅")

        pol = scanner.RetryPolicy(max_retries=1, sleeper=clock.sleep, rand=NoJitter())
        with self.assertRaises(scanner.RetryableKisError):
            pol.run(fn)
        self.assertEqual(len(pol.retry_delays), 1)

    def test_token_refresh_once(self):
        class Manager:
            def __init__(self):
                self.token = "old"
                self.refresh_calls = 0

            def current_token(self):
                return self.token

            def refresh_for(self, observed):
                self.refresh_calls += 1
                self.token = "new"
                return self.token

        calls = {"n": 0}
        mgr = Manager()

        def fn():
            calls["n"] += 1
            if calls["n"] == 1:
                raise scanner.TokenExpiredKisError("EGW00123", "만료")
            return "ok"

        pol = scanner.RetryPolicy(max_retries=2, sleeper=lambda s: None, rand=NoJitter())
        self.assertEqual(pol.run(fn, token_manager=mgr), "ok")
        self.assertEqual(mgr.refresh_calls, 1)
        self.assertEqual(calls["n"], 2)

    def test_token_refresh_capped(self):
        class Manager:
            def __init__(self):
                self.refresh_calls = 0

            def current_token(self):
                return "t"

            def refresh_for(self, observed):
                self.refresh_calls += 1
                return "t2"

        mgr = Manager()

        def fn():
            raise scanner.TokenExpiredKisError("EGW00123", "계속 만료")

        pol = scanner.RetryPolicy(max_retries=5, sleeper=lambda s: None, rand=NoJitter())
        with self.assertRaises(scanner.TokenExpiredKisError):
            pol.run(fn, token_manager=mgr)
        self.assertEqual(mgr.refresh_calls, 1)      # 무한 루프 방지

    def test_egw00201_does_not_refresh_token(self):
        class Manager:
            def __init__(self):
                self.refresh_calls = 0

            def current_token(self):
                return "t"

            def refresh_for(self, observed):
                self.refresh_calls += 1
                return "t2"

        mgr = Manager()
        calls = {"n": 0}

        def fn():
            calls["n"] += 1
            if calls["n"] == 1:
                raise scanner.RetryableKisError("EGW00201", "초당 초과")
            return "ok"

        pol = scanner.RetryPolicy(max_retries=2, sleeper=lambda s: None, rand=NoJitter())
        self.assertEqual(pol.run(fn, token_manager=mgr), "ok")
        self.assertEqual(mgr.refresh_calls, 0)


class TestTokenManager(unittest.TestCase):
    def test_single_flight(self):
        issued = []

        def issuer():
            time.sleep(0.02)
            issued.append(1)
            return "token-%d" % len(issued)

        clock = FakeClock()
        tm = scanner.TokenManager(issuer, clock=clock.now, sleeper=clock.sleep)
        self.assertEqual(tm.ensure(), "token-1")

        results = []
        barrier = threading.Barrier(5)

        def worker():
            barrier.wait()
            results.append(tm.refresh_for("token-1"))

        threads = [threading.Thread(target=worker) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(issued), 2)                 # 최초 1회 + 재발급 1회
        self.assertEqual(results, ["token-2"] * 5)
        self.assertEqual(tm.issuer_calls, 2)

    def test_cooldown_wait(self):
        clock = FakeClock()
        calls = {"n": 0}

        def issuer():
            calls["n"] += 1
            return "t%d" % calls["n"]

        tm = scanner.TokenManager(issuer, min_interval_sec=60, clock=clock.now, sleeper=clock.sleep)
        self.assertEqual(tm.ensure(), "t1")
        self.assertEqual(tm.refresh_for("t1"), "t2")
        self.assertEqual(clock.sleeps, [60.0])
        self.assertEqual(clock.t, 60.0)

    def test_refresh_skips_when_already_new(self):
        clock = FakeClock()
        tm = scanner.TokenManager(lambda: "fresh", clock=clock.now, sleeper=clock.sleep)
        tm.ensure()
        self.assertEqual(tm.refresh_for("stale"), "fresh")
        self.assertEqual(tm.issuer_calls, 1)


class TestOrderGuard(unittest.TestCase):
    def test_resend_after_lookup_miss(self):
        calls = {"order": 0, "lookup": 0}

        def order():
            calls["order"] += 1
            if calls["order"] == 1:
                raise TimeoutError("timeout")
            return {"odno": "123"}

        def lookup():
            calls["lookup"] += 1
            return False

        guard = scanner.OrderRetryGuard(sleeper=lambda s: None, rand=NoJitter())
        res = guard.submit(order, lookup)
        self.assertTrue(res.ok)
        self.assertEqual(res.resends, 1)
        self.assertFalse(res.reconciled)
        self.assertEqual(calls["lookup"], 1)

    def test_no_resend_when_already_accepted(self):
        calls = {"order": 0}

        def order():
            calls["order"] += 1
            raise ConnectionError("reset")

        guard = scanner.OrderRetryGuard(sleeper=lambda s: None, rand=NoJitter())
        res = guard.submit(order, lambda: True)
        self.assertTrue(res.ok)
        self.assertTrue(res.reconciled)
        self.assertEqual(calls["order"], 1)

    def test_non_retryable_raises_without_lookup(self):
        guard = scanner.OrderRetryGuard(sleeper=lambda s: None)
        with self.assertRaises(ValueError):
            guard.submit(lambda: (_ for _ in ()).throw(ValueError("bad")), lambda: True)

    def test_http_5xx_is_retried_after_lookup(self):
        calls = {"order": 0, "lookup": 0}

        def order():
            calls["order"] += 1
            if calls["order"] == 1:
                raise scanner.KisError("", "gateway", http_status=503)
            return {"odno": "9"}

        def lookup():
            calls["lookup"] += 1
            return False

        guard = scanner.OrderRetryGuard(sleeper=lambda s: None, rand=NoJitter())
        res = guard.submit(order, lookup)
        self.assertTrue(res.ok)
        self.assertEqual(res.resends, 1)
        self.assertEqual(calls["lookup"], 1)


class TestFilters(unittest.TestCase):
    def test_l1_price(self):
        self.assertTrue(scanner.l1_pass(30_000, 100, 100)[0])
        ok, why = scanner.l1_pass(4_999, 100, 100)
        self.assertFalse(ok)
        self.assertIn("가격 미달", why)
        self.assertFalse(scanner.l1_pass(150_001, 100, 100)[0])

    def test_l1_liquidity_history(self):
        ok, why = scanner.l1_pass(30_000, 49.9, 100)
        self.assertFalse(ok)
        self.assertIn("유동성", why)
        ok, why = scanner.l1_pass(30_000, 100, 59)
        self.assertFalse(ok)
        self.assertIn("이력", why)

    def test_l1_surge_cap(self):
        self.assertTrue(scanner.l1_pass(30_000, 100, 100, change_pct=24.9)[0])
        ok, why = scanner.l1_pass(30_000, 100, 100, change_pct=25.0)
        self.assertFalse(ok)
        self.assertIn("상한가", why)

    def test_l2(self):
        self.assertTrue(scanner.l2_pass(30_000, 5.0)[0])
        self.assertFalse(scanner.l2_pass(30_000, 30.0)[0])
        self.assertFalse(scanner.l2_pass(1_000)[0])

    def test_merge_and_rank(self):
        merged = scanner.merge_candidates({
            "거래대금": [{"code": "A", "price": 10_000, "turnover_eok": 100},
                       {"code": "B", "price": 20_000, "turnover_eok": 300}],
            "등락률": [{"code": "A", "change_pct": 5.0}],
            "체결강도": [{"code": "A"}],
        })
        by_code = {c["code"]: c for c in merged}
        self.assertEqual(sorted(by_code), ["A", "B"])
        self.assertEqual(len(by_code["A"]["sources"]), 3)
        self.assertEqual(len(by_code["B"]["sources"]), 1)
        ranked = scanner.rank_candidates(merged)
        self.assertEqual(ranked[0]["code"], "A")          # 중복 소스 우선


# ---------------- sector ----------------
class TestSectorMomentum(unittest.TestCase):
    def test_pct_return(self):
        bars = make_bars([100, 110, 121])
        self.assertAlmostEqual(sector.pct_return(bars, 2), 21.0)
        self.assertIsNone(sector.pct_return(bars[:2], 2))

    def test_sector_momentum_equal_weight(self):
        bars_by_code = {
            "A": make_bars([100, 110]),   # +10%
            "B": make_bars([100, 120]),   # +20%
            "C": make_bars([100, 130]),   # +30%
        }
        self.assertAlmostEqual(sector.sector_momentum(bars_by_code, ["A", "B", "C"], lookback=1), 20.0)
        self.assertIsNone(sector.sector_momentum(bars_by_code, ["A", "B"], lookback=1))

    def test_relative_strength(self):
        stock = make_bars([100, 105])     # +5%
        index = make_bars([100, 110])     # +10%
        self.assertAlmostEqual(sector.relative_strength(stock, index, lookback=1), -5.0)

    def test_strong_sectors(self):
        names = sector.strong_sectors({"반도체": 5.0, "바이오": -1.0, "방산": 12.0})
        self.assertEqual(names, ["방산", "반도체"])


class TestEtfFilters(unittest.TestCase):
    def good(self, **kw):
        base = dict(code="396500", name="TIGER 반도체TOP10", product="ETF", kind="국내주식형",
                    aum_eok=5_000, avg_turnover_eok=200, spread_pct=0.1, premium_pct=0.1)
        base.update(kw)
        return sector.EtfInfo(**base)

    def test_good_etf(self):
        ok, why = sector.etf_tradable(self.good())
        self.assertTrue(ok, why)
        self.assertTrue(sector.is_domestic_equity_spot(self.good()))

    def test_denied_products(self):
        cases = [
            dict(name="KODEX 레버리지"),
            dict(name="KODEX 인버스"),
            dict(name="TIGER 2X 반도체"),
            dict(name="KBSTAR 합성"),
            dict(name="KODEX 국채선물10년"),
            dict(name="TIGER 미국S&P500"),
            dict(name="KODEX 골드선물"),
            dict(name="TIGER 커버드콜"),
            dict(name="KODEX 금리액티브"),
            dict(kind="해외주식형"),
            dict(product="ETN"),
        ]
        for kw in cases:
            info = self.good(**kw)
            self.assertFalse(sector.is_domestic_equity_spot(info), kw)
            ok, why = sector.etf_tradable(info)
            self.assertFalse(ok, kw)
            self.assertIn("국내주식형", why)

    def test_liquidity_and_aum(self):
        self.assertFalse(sector.etf_tradable(self.good(aum_eok=299))[0])
        self.assertFalse(sector.etf_tradable(self.good(avg_turnover_eok=29))[0])
        self.assertTrue(sector.etf_tradable(self.good(avg_turnover_eok=30))[0])

    def test_spread_and_premium(self):
        self.assertTrue(sector.etf_tradable(self.good(spread_pct=0.3))[0])
        self.assertFalse(sector.etf_tradable(self.good(spread_pct=0.31))[0])
        self.assertTrue(sector.etf_tradable(self.good(premium_pct=-0.3))[0])
        self.assertFalse(sector.etf_tradable(self.good(premium_pct=-0.31))[0])
        self.assertFalse(sector.etf_tradable(self.good(premium_pct=0.31))[0])

    def test_lp_gap_windows(self):
        self.assertEqual(sector._norm_hhmm("9:05"), "0905")
        for t in ("09:00", "09:05", "15:20", "15:30", "08:59", "15:31"):
            self.assertFalse(sector.etf_time_allowed(t), t)
        for t in ("09:06", "12:00", "15:19"):
            self.assertTrue(sector.etf_time_allowed(t), t)
        ok, why = sector.etf_tradable(self.good(), now_hhmm="09:03")
        self.assertFalse(ok)
        self.assertIn("공백", why)
        self.assertTrue(sector.etf_tradable(self.good(), now_hhmm="10:00")[0])


class TestCluster(unittest.TestCase):
    def test_detect(self):
        code_to_sector = {"A": "반도체", "B": "반도체", "C": "반도체", "D": "바이오", "E": "바이오"}
        clusters = sector.detect_clusters(["A", "B", "C", "D", "E"], code_to_sector, min_count=3)
        self.assertEqual(clusters, {"반도체": ["A", "B", "C"]})

    def test_detect_needs_three(self):
        code_to_sector = {"A": "반도체", "B": "반도체"}
        self.assertEqual(sector.detect_clusters(["A", "B"], code_to_sector), {})

    def test_pick_etf(self):
        self.assertEqual(sector.pick_etf("반도체", sector.SECTOR_ETF_MAP_EXAMPLE), "396500")
        self.assertIsNone(sector.pick_etf("없는섹터", sector.SECTOR_ETF_MAP_EXAMPLE))


# ---------------- strategy_v3 ----------------
class TestRegime(unittest.TestCase):
    def test_normal(self):
        r = sv3.market_regime(rising_index(40))
        self.assertEqual(r["state"], "normal", r)

    def test_caution_below_ma20(self):
        bars = rising_index(40, drift=0.001)
        bars[-1]["close"] = bars[-2]["close"] * 0.975    # 20일선 아래 + -2.5%
        r = sv3.market_regime(bars)
        self.assertEqual(r["state"], "caution", r)

    def test_caution_big_drop_above_ma20(self):
        bars = rising_index(40, drift=0.01)
        bars[-1]["close"] = bars[-2]["close"] * 0.95     # 20일선 위지만 -5%
        r = sv3.market_regime(bars)
        self.assertEqual(r["state"], "caution", r)

    def test_danger(self):
        bars = make_bars([2_500.0] * 30)
        bars[-1]["close"] = bars[-2]["close"] * 0.96     # 20일선 아래 + -4%
        r = sv3.market_regime(bars)
        self.assertEqual(r["state"], "danger", r)

    def test_insufficient_history(self):
        r = sv3.market_regime(make_bars([100] * 5))
        self.assertEqual(r["state"], "caution")


class TestStrategyB(unittest.TestCase):
    def setUp(self):
        self.bars = path_bars()
        self.index = rising_index()
        self.sector_mom = 5.0

    def signal(self, **kw):
        return sv3.strategy_b_signal(self.bars, self.index, self.sector_mom, regime="normal", **kw)

    def test_positive_signal(self):
        # 최근 5일 안에 MA5 아래를 터치하게 만들어 눌림 조건을 확정
        closes = [b["close"] for b in self.bars]
        ma5 = sv3.sma_series(closes, 5)
        self.bars[-3]["low"] = ma5[-3] * 0.99
        res = self.signal()
        self.assertTrue(res["signal"], res["reasons"])
        rs = res["meta"]["rs20"]
        self.assertTrue(-20.0 <= rs < 0.0, rs)

    def test_regime_blocks(self):
        res = sv3.strategy_b_signal(self.bars, self.index, self.sector_mom, regime="caution")
        self.assertFalse(res["signal"])
        self.assertIn("체제", res["reasons"][0])
        res = sv3.strategy_b_signal(self.bars, self.index, self.sector_mom,
                                    regime={"state": "danger"})
        self.assertFalse(res["signal"])

    def test_sector_momentum_blocks(self):
        res = sv3.strategy_b_signal(self.bars, self.index, 0.0, regime="normal")
        self.assertFalse(res["signal"])
        self.assertIn("섹터", res["reasons"][0])

    def test_rs_too_negative_blocks(self):
        hot_index = rising_index(drift=0.02)            # 20일 +48% → RS < -20
        res = sv3.strategy_b_signal(self.bars, hot_index, self.sector_mom, regime="normal")
        self.assertFalse(res["signal"])
        self.assertIn("상대강도", res["reasons"][0])

    def test_overheat_blocks(self):
        closes = [b["close"] for b in self.bars]
        ma5 = sv3.sma_series(closes, 5)
        self.bars[-3]["low"] = ma5[-3] * 0.99
        self.bars[-1]["close"] = self.bars[-2]["close"] * 1.07   # +7% 과열
        res = sv3.strategy_b_signal(self.bars, rising_index(drift=0.006),
                                    self.sector_mom, regime="normal")
        self.assertFalse(res["signal"])
        self.assertTrue(any("초과 상승" in r for r in res["reasons"]), res["reasons"])

    def test_volume_overheat_blocks(self):
        closes = [b["close"] for b in self.bars]
        ma5 = sv3.sma_series(closes, 5)
        self.bars[-3]["low"] = ma5[-3] * 0.99
        self.bars[-1]["volume"] = self.bars[-2]["volume"] * 5    # 5배
        res = self.signal()
        self.assertFalse(res["signal"])
        self.assertTrue(any("거래량" in r for r in res["reasons"]), res["reasons"])

    def test_t3_breakout(self):
        bars = []
        p = 10_000.0
        for i in range(25):
            p *= 1.01 if i % 2 else 0.99
            bars.append({"open": p, "high": p * 1.005, "low": p * 0.995,
                         "close": p, "volume": 1_000_000})
        prior_high = max(b["high"] for b in bars[-21:-1])
        bars[-1]["close"] = prior_high * 1.02
        bars[-1]["high"] = bars[-1]["close"] * 1.01
        bars[-1]["volume"] = 2_000_000
        self.assertTrue(sv3.t3_breakout(bars))
        bars[-1]["volume"] = 1_000_000
        self.assertFalse(sv3.t3_breakout(bars))


class TestStrategyA(unittest.TestCase):
    def test_signal(self):
        res = sv3.strategy_a_signal(["A", "B", "C"], "396500", (True, ""), now_hhmm="10:00")
        self.assertTrue(res["signal"])
        self.assertEqual(res["meta"]["etf_code"], "396500")

    def test_requires_cluster(self):
        self.assertFalse(sv3.strategy_a_signal(["A", "B"], "396500", (True, ""))["signal"])

    def test_requires_etf(self):
        self.assertFalse(sv3.strategy_a_signal(["A", "B", "C"], None, (True, ""))["signal"])

    def test_etf_not_tradable(self):
        res = sv3.strategy_a_signal(["A", "B", "C"], "396500", (False, "괴리율 초과"))
        self.assertFalse(res["signal"])
        self.assertIn("괴리율", res["reasons"][0])


class TestScore(unittest.TestCase):
    def test_full_marks(self):
        s = sv3.score_candidate(sector_mom20=30, rs20=-30, vol_mult=3.0,
                                tday_rltv=120, flow_days=3, trend_ok=True)
        self.assertAlmostEqual(s["total"], 100.0)

    def test_zero(self):
        s = sv3.score_candidate(sector_mom20=-5, rs20=3, vol_mult=1.0,
                                tday_rltv=80, flow_days=0, trend_ok=False)
        self.assertAlmostEqual(s["total"], 0.0)

    def test_partial(self):
        s = sv3.score_candidate(sector_mom20=12.5, rs20=-12.5, vol_mult=2.0,
                                tday_rltv=95, flow_days=1.5, trend_ok=True)
        self.assertAlmostEqual(s["parts"]["sector"], 12.5)
        self.assertAlmostEqual(s["parts"]["late"], 12.5)
        self.assertAlmostEqual(s["parts"]["volume"], 7.5)
        self.assertAlmostEqual(s["parts"]["strength"], 8.0)
        self.assertAlmostEqual(s["parts"]["flow"], 5.0)
        self.assertAlmostEqual(s["parts"]["trend"], 10.0)

    def test_threshold(self):
        self.assertTrue(sv3.score_passes(60.0))
        self.assertFalse(sv3.score_passes(59.9))


class TestChaseAndExit(unittest.TestCase):
    def test_chase(self):
        self.assertTrue(sv3.chase_allowed(10_300, 10_000))
        self.assertFalse(sv3.chase_allowed(10_301, 10_000))

    def test_exit_plan(self):
        plan = sv3.exit_plan(10_000)
        self.assertAlmostEqual(plan["stop"], 9_300)
        self.assertAlmostEqual(plan["target"], 12_000)
        self.assertEqual(plan["max_hold_days"], 60)
        self.assertAlmostEqual(plan["first_target"], 10_700)

    def test_decide_exit(self):
        pos = {"entry": 10_000, "days": 3, "first_done": False}
        self.assertEqual(sv3.decide_exit(pos, 9_200)["reason"][:2], "손절")
        self.assertEqual(sv3.decide_exit(pos, 12_100)["reason"][:2], "익절")
        self.assertIn("시간청산", sv3.decide_exit({**pos, "days": 60}, 11_000)["reason"])
        # 1R 도달 → first_done True, 아직 홀드
        res = sv3.decide_exit(pos, 10_800, vwap_5m=12_000)
        self.assertEqual(res["action"], "hold")
        self.assertTrue(res["first_done"])
        # 1R 이후 VWAP 이탈 → 정리
        res2 = sv3.decide_exit({"entry": 10_000, "days": 5, "first_done": True},
                               10_300, vwap_5m=10_400)
        self.assertEqual(res2["action"], "sell_all")
        self.assertIn("VWAP", res2["reason"])
        # 1R 미도달이면 VWAP 이탈만으로 팔지 않는다
        res3 = sv3.decide_exit({"entry": 10_000, "days": 5, "first_done": False},
                               10_200, vwap_5m=10_300)
        self.assertEqual(res3["action"], "hold")
        self.assertFalse(res3["first_done"])


# ---------------- risk ----------------
class TestRisk(unittest.TestCase):
    def test_position_size_base(self):
        s = risk.position_size(1_500_000, 50_000)
        self.assertEqual(s["qty"], 4)              # 214,285 / 50,000 → 4주
        self.assertEqual(s["amount"], 200_000)
        self.assertAlmostEqual(s["risk_krw"], 14_000)
        self.assertAlmostEqual(s["risk_pct"], 14_000 / 1_500_000 * 100)

    def test_position_size_two_shares(self):
        s = risk.position_size(1_500_000, 100_000)
        self.assertEqual(s["qty"], 2)

    def test_position_size_one_share_or_zero(self):
        self.assertEqual(risk.position_size(1_500_000, 200_000)["qty"], 1)
        self.assertEqual(risk.position_size(1_500_000, 300_000)["qty"], 0)

    def test_max_order_cap(self):
        s = risk.position_size(10_000_000, 50_000)
        self.assertEqual(s["amount"], 300_000)
        self.assertEqual(s["capped_by"], "max_order")

    def test_cash_buffer(self):
        s = risk.position_size(1_500_000, 30_000, cash=100_000)
        self.assertEqual(s["qty"], 2)              # 80,000 / 30,000 → 2주
        self.assertEqual(s["amount"], 60_000)

    def test_bad_input(self):
        self.assertEqual(risk.position_size(0, 50_000)["qty"], 0)
        self.assertEqual(risk.position_size(1_500_000, 0)["qty"], 0)

    def test_sector_and_slots(self):
        positions = [{"sector": "반도체"}, {"sector": "반도체"}]
        self.assertFalse(risk.sector_cap_ok("반도체", positions))
        self.assertTrue(risk.sector_cap_ok("바이오", positions))
        self.assertFalse(risk.slots_ok([{} for _ in range(5)]))
        self.assertTrue(risk.slots_ok([{} for _ in range(4)]))

    def test_daily_gate(self):
        self.assertEqual(risk.daily_entry_gate(-1.0)["action"], "normal")
        self.assertEqual(risk.daily_entry_gate(-1.5)["action"], "stop_new")
        self.assertEqual(risk.daily_entry_gate(-3.0)["action"], "liquidate_all")
        self.assertEqual(risk.daily_entry_gate(-5.0)["action"], "liquidate_all")
        self.assertFalse(risk.daily_entry_gate(None)["allowed"])

    def test_weekly_and_streak(self):
        self.assertTrue(risk.weekly_gate(-3.9)["allowed"])
        self.assertFalse(risk.weekly_gate(-4.0)["allowed"])
        self.assertTrue(risk.loss_streak_gate(4)["allowed"])
        self.assertFalse(risk.loss_streak_gate(5)["allowed"])

    def test_dd_ramp(self):
        self.assertEqual(risk.dd_multiplier(0), 1.0)
        self.assertEqual(risk.dd_multiplier(-2.9), 1.0)
        self.assertEqual(risk.dd_multiplier(-3.0), 0.5)
        self.assertEqual(risk.dd_multiplier(-4.9), 0.5)
        self.assertEqual(risk.dd_multiplier(-5.0), 0.25)
        self.assertEqual(risk.dd_multiplier(-7.9), 0.25)
        self.assertEqual(risk.dd_multiplier(-8.0), 0.0)
        self.assertEqual(risk.dd_multiplier(None), 0.0)
        self.assertEqual(risk.dd_stage(-4.0), "축소1")
        self.assertEqual(risk.dd_stage(-6.0), "축소2")
        self.assertEqual(risk.dd_stage(-9.0), "중단")
        self.assertEqual(risk.dd_max_positions(-1.0), 5)
        self.assertEqual(risk.dd_max_positions(-4.0), 2)
        self.assertEqual(risk.dd_max_positions(-6.0), 1)
        self.assertEqual(risk.dd_max_positions(-8.5), 0)

    def test_entry_gate(self):
        ok = risk.entry_gate(day_pnl_pct=0.0, week_pnl_pct=0.0, loss_streak=0,
                             dd_pct=-1.0, sector="반도체", positions=[])
        self.assertTrue(ok["allowed"], ok["reasons"])
        self.assertEqual(ok["multiplier"], 1.0)

        blocked = risk.entry_gate(day_pnl_pct=-2.0, week_pnl_pct=0.0, loss_streak=0,
                                  dd_pct=-1.0, sector="반도체", positions=[])
        self.assertFalse(blocked["allowed"])
        self.assertTrue(any("당일" in r for r in blocked["reasons"]))

        reduce = risk.entry_gate(day_pnl_pct=0.0, week_pnl_pct=0.0, loss_streak=0,
                                 dd_pct=-6.0, positions=[])
        self.assertTrue(reduce["allowed"])
        self.assertEqual(reduce["multiplier"], 0.25)
        self.assertEqual(reduce["max_positions"], 1)

        full = risk.entry_gate(day_pnl_pct=0.0, week_pnl_pct=0.0, loss_streak=0,
                               dd_pct=-1.0, sector="반도체",
                               positions=[{"sector": "반도체"}, {"sector": "반도체"}])
        self.assertFalse(full["allowed"])
        self.assertTrue(any("섹터 상한" in r for r in full["reasons"]))

    def test_apply_multiplier(self):
        size = {"qty": 4, "amount": 200_000}
        self.assertEqual(risk.apply_multiplier(size, 0.5), {"qty": 2, "amount": 100_000})
        self.assertEqual(risk.apply_multiplier(size, 0.0)["qty"], 0)


# ---------------- 주의급 결함 6건 보완 회귀 테스트 ----------------
class TestWarningDefects(unittest.TestCase):
    def test_1_empty_response_is_not_ok(self):
        self.assertEqual(scanner.classify_response(None), "error")
        self.assertEqual(scanner.classify_response({}), "error")
        self.assertEqual(scanner.classify_response({"msg_cd": "OK"}), "error")   # rt_cd 누락
        self.assertEqual(scanner.classify_response({"rt_cd": ""}), "error")
        self.assertEqual(scanner.classify_response({"rt_cd": None}), "error")
        self.assertEqual(scanner.classify_response({"rt_cd": "0"}), "ok")
        self.assertEqual(scanner.classify_response({"rt_cd": "0", "msg_cd": "MCA05918"}), "empty")
        self.assertEqual(scanner.classify_response({"msg_cd": "EGW00201"}), "retry")
        with self.assertRaises(scanner.KisError):
            scanner.check_response(None)

    def test_2_score_missing_axis_not_inflated(self):
        # 체결강도 결측: 남은 축만으로 100점 재환산하지 않는다(구 61.76 → 52.5)
        s = sv3.score_candidate(sector_mom20=15, rs20=-15, vol_mult=2.0,
                                tday_rltv=None, flow_days=1.5, trend_ok=True)
        self.assertIn("strength", s["missing"])
        self.assertEqual(s["available_weight"], 85.0)
        self.assertTrue(s["incomplete_axes"])
        self.assertAlmostEqual(s["max_possible"], 85.0)
        self.assertAlmostEqual(s["total"], 52.5)       # 부풀림 없음
        self.assertFalse(sv3.score_passes(s["total"]))
        # 검증 축만으로 60점 도달은 여전히 가능(체결강도·수급 결측 시 검증 축 상한 75)
        strong = sv3.score_candidate(sector_mom20=25, rs20=-25, vol_mult=3.0,
                                     tday_rltv=None, flow_days=None, trend_ok=True)
        self.assertEqual(strong["missing"], ["strength", "flow"])
        self.assertTrue(strong["incomplete_axes"])
        self.assertAlmostEqual(strong["total"], 75.0)
        self.assertTrue(sv3.score_passes(strong["total"]))
        # 모든 축이 있으면 기존 배점 그대로
        full = sv3.score_candidate(sector_mom20=30, rs20=-30, vol_mult=3.0,
                                   tday_rltv=120, flow_days=3, trend_ok=True)
        self.assertEqual(full["missing"], [])
        self.assertFalse(full["incomplete_axes"])
        self.assertAlmostEqual(full["total"], 100.0)

    def test_3_cold_start_is_separate_state(self):
        # 정상 초기 상태는 호출자가 observation="cold_start" 로 명시 확인한 경우만 중립 허용
        res = risk.entry_gate(observation="cold_start")
        self.assertTrue(res["cold_start"])
        self.assertTrue(res["allowed"], res)
        self.assertFalse(res["feed_error"])
        self.assertEqual(res["multiplier"], 1.0)
        self.assertEqual(res["max_positions"], 5)
        self.assertEqual(res["reasons"], [])
        self.assertIn("초기", res["note"])
        # 관측값이 하나라도 None 이면 기존처럼 차단
        partial = risk.entry_gate(day_pnl_pct=None, week_pnl_pct=0.0, dd_pct=-1.0,
                                  observation="observed")
        self.assertFalse(partial["cold_start"])
        self.assertFalse(partial["allowed"])
        # 콜드스타트라도 연패·슬롯·섹터 상한은 그대로 막는다
        self.assertFalse(risk.entry_gate(observation="cold_start", loss_streak=5)["allowed"])
        self.assertFalse(risk.entry_gate(observation="cold_start",
                                         positions=[{"sector": "x"}] * 5)["allowed"])

    def test_7_feed_failure_all_none_is_fail_closed(self):
        # 기본값(관측 상태 미지정)의 전부 None 은 콜드스타트가 아니라 관측 불가 → 차단
        default = risk.entry_gate()
        self.assertFalse(default["allowed"])
        self.assertFalse(default["cold_start"])
        self.assertEqual(default["multiplier"], 0.0)
        self.assertEqual(default["max_positions"], 0)
        self.assertEqual(default["observation"], "unverified")
        self.assertTrue(any("관측 불가" in r for r in default["reasons"]))
        # 피드 장애 명시 → 값이 전부 None 이든 일부 있어도 무조건 차단
        err = risk.entry_gate(observation="feed_error")
        self.assertFalse(err["allowed"])
        self.assertTrue(err["feed_error"])
        self.assertFalse(err["cold_start"])
        self.assertTrue(any("피드 장애" in r for r in err["reasons"]))
        err_with_values = risk.entry_gate(observation="feed_error", day_pnl_pct=0.5,
                                          week_pnl_pct=0.0, dd_pct=-1.0)
        self.assertFalse(err_with_values["allowed"])
        self.assertTrue(err_with_values["feed_error"])
        # observed 인데 전부 None 인 모순 상태도 차단
        inconsistent = risk.entry_gate(observation="observed")
        self.assertFalse(inconsistent["allowed"])
        self.assertFalse(inconsistent["cold_start"])
        # 정상 관측은 그대로 허용
        ok = risk.entry_gate(observation="observed", day_pnl_pct=0.0, week_pnl_pct=0.0,
                             dd_pct=-1.0, positions=[])
        self.assertTrue(ok["allowed"], ok["reasons"])
        self.assertEqual(ok["observation"], "observed")
        self.assertFalse(ok["feed_error"])

    def test_4_60_bars_aligns_with_min_history(self):
        self.assertEqual(scanner.MIN_HISTORY_DAYS, 60)
        bars = path_bars()[-60:]
        self.assertEqual(len(bars), 60)
        res = sv3.strategy_b_signal(bars, rising_index(), 5.0, regime="normal")
        self.assertFalse(any("일봉 이력 부족" in r for r in res["reasons"]), res["reasons"])
        short = sv3.strategy_b_signal(bars[-59:], rising_index(), 5.0, regime="normal")
        self.assertTrue(any("일봉 이력 부족" in r for r in short["reasons"]), short["reasons"])

    def test_5_short_index_is_explicit_data_error(self):
        regime = sv3.market_regime(make_bars([100] * 5))
        self.assertEqual(regime["state"], "caution")     # 안전하게 진입은 막되
        self.assertEqual(regime["code"], sv3.INDEX_HISTORY_SHORT)
        self.assertTrue(regime["data_insufficient"])
        self.assertEqual(regime["bars"], 5)
        res = sv3.strategy_b_signal(path_bars(), rising_index(), 5.0, regime=regime)
        self.assertFalse(res["signal"])
        self.assertIn(sv3.INDEX_HISTORY_SHORT, res["reasons"][0])
        normal = sv3.market_regime(rising_index(40))
        self.assertEqual(normal["code"], "NORMAL")
        self.assertFalse(normal["data_insufficient"])

    def test_6_etf_metadata_none_is_not_zero(self):
        bare = sector.EtfInfo(code="396500", name="TIGER 반도체TOP10")
        self.assertEqual(sector.etf_missing_metadata(bare),
                         ["aum_eok", "avg_turnover_eok", "spread_pct", "premium_pct"])
        check = sector.etf_filter_check(bare)
        self.assertFalse(check["ok"])
        self.assertFalse(check["metadata_complete"])
        self.assertTrue(any("미확인" in r for r in check["reasons"]))
        self.assertFalse(any("AUM 미달" in r for r in check["reasons"]))
        zero = sector.EtfInfo(code="396500", name="TIGER 반도체TOP10", product="ETF",
                              kind="국내주식형", aum_eok=0.0, avg_turnover_eok=0.0,
                              spread_pct=0.0, premium_pct=0.0)
        self.assertTrue(any("AUM 미달" in r for r in sector.etf_filter_reasons(zero)))
        full = sector.EtfInfo(code="396500", name="TIGER 반도체TOP10", product="ETF",
                              kind="국내주식형", aum_eok=5_000, avg_turnover_eok=200,
                              spread_pct=0.1, premium_pct=0.1)
        check_full = sector.etf_filter_check(full)
        self.assertTrue(check_full["ok"])
        self.assertTrue(check_full["metadata_complete"])
        self.assertEqual(check_full["missing"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
