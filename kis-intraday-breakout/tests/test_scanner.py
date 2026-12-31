"""시장 전체 급등·돌파 스캐너 — 설정 스위치·S0/S1 필터·유량 제어·무결성·안전선 테스트(네트워크 0)."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from _support import TempCase, make_config
from test_feed import KIS_LIVE

import runner
from intraday import clock, feed_rest, ratelimit, scanner
from intraday.config import (API_RATE_PROFILES, HARD_CAP_PER_SYMBOL_KRW, HARD_CAP_TOTAL_KRW,
                             HARD_WATCH_TOP_N, ConfigError, load_config,
                             require_universe_symbol)
from intraday.errors import DuplicateBlocked, LiveBlocked, QuoteFailed
from intraday.feed_rest import KisCallError, Quote
from intraday.ratelimit import (CallGate, CallPacer, PacedTransport, TokenBucket, backoff_delay,
                                call_with_retry, make_pacers)
from intraday.scanner import (WATCHLIST_PRODUCER, FixtureProvider, KisScannerProvider, RankRow,
                              Scanner, ScanCycleResult, WatchlistError, build_rank_requests,
                              cached_daily_rows, evaluate_s0, evaluate_s1, fluctuation_params,
                              load_candidate_symbols, load_fixture, load_watchlist,
                              merge_candidates, name_excluded, parse_rank_rows, payload_digest,
                              preferred_excluded, rvol_pre, update_watch_entries,
                              validate_watchlist, volume_power_params, volume_rank_params,
                              write_candidates, write_watchlist)
from intraday.state import Store

TRACK = Path(__file__).resolve().parent.parent
EXAMPLE = TRACK / "config.example.json"
FIXTURE = TRACK / "sample" / "scanner-fixture.json"
DAY = "2026-12-23"


# ---------------------------------------------------------------- 공용 도우미
class FakeClock:
    """주입용 가짜 시계 — sleep 이 시간을 흘려보낸다."""

    def __init__(self, start: float = 0.0):
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(0.0, float(seconds))

    def advance(self, seconds: float) -> None:
        self.now += float(seconds)


def make_daily(count: int = 65, *, base: int = 10_000, step: int = 10,
               volume: int = 1_000_000, end: str = "2026-12-22") -> list[dict]:
    cursor = date.fromisoformat(end)
    days: list[date] = []
    while len(days) < count:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor -= timedelta(days=1)
    days.reverse()
    rows = []
    for index, day in enumerate(days):
        close = float(base + index * step)
        rows.append({"date": day.isoformat(), "open": close, "high": close, "low": close,
                     "close": close, "volume": int(volume)})
    return rows


def make_quote(symbol: str = "123450", *, last: int = 12_000, open_: int = 11_500,
               ask1: int = 12_010, bid1: int = 12_000, change: float = 5.0,
               volume: int = 2_000_000, vi: str = "N", halted: bool = False,
               prev_close: int = 0) -> Quote:
    return Quote(symbol=symbol, last=last, open=open_, high=last, low=open_,
                 ask1=ask1, bid1=bid1, ask1_qty=5_000, bid1_qty=4_000,
                 volume=volume, turnover=float(last * volume), change_pct=change,
                 vi_code=vi, halted=halted, prev_close=prev_close)


def make_candidate(symbol: str = "123450", **overrides) -> dict:
    cand = {"symbol": symbol, "name": "테스트물산", "price": 12_000.0, "change_pct": 5.0,
            "volume": 2_000_000, "turnover": 24_000_000_000.0, "avg_volume": 1_000_000.0,
            "avg_turnover": 10_000_000_000.0, "sources": ["value_rank", "fluctuation"],
            "markets": ["0000"]}
    cand.update(overrides)
    return cand


def make_entry(code: str = "123450", *, last_seen_hhmm: int = 905,
               generated: str = "", **overrides) -> dict:
    entry = {"symbol": code, "name": f"테스트{code}", "price": 12_000.0, "change_pct": 5.0,
             "turnover_krw": 24_000_000_000.0, "sources": ["value_rank"],
             "last_seen_hhmm": int(last_seen_hhmm), "last_seen": generated or "",
             "first_seen_hhmm": int(last_seen_hhmm), "first_seen": generated or ""}
    entry.update(overrides)
    return entry


def make_row(code: str = "123450", **overrides) -> RankRow:
    fields = {"code": code, "name": "테스트물산", "price": 12_000.0, "change_pct": 5.0,
              "volume": 2_500_000, "turnover": 30_750_000_000.0, "avg_volume": 800_000.0,
              "avg_turnover": 9_000_000_000.0, "market": "0000", "source": "value_rank",
              "halted": False, "managed": False}
    fields.update(overrides)
    return RankRow(**fields)


def scanner_cfg(base: Path, mode: str = "scanner"):
    cfg = make_config(base)
    cfg.universe.mode = mode
    return cfg


# ---------------------------------------------------------------- 1. 설정
class ScannerConfigTest(TempCase):
    def test_defaults(self):
        cfg = load_config(None, {})
        self.assertEqual(cfg.universe.mode, "static")
        self.assertEqual(cfg.universe.static_symbols, ["468530", "445680"])
        sc = cfg.universe.scanner
        self.assertEqual(sc.sources, ["value_rank", "fluctuation"])
        self.assertEqual(sc.top_n, 5)
        self.assertEqual(sc.watch_ttl_min, 20)
        self.assertEqual((sc.min_change_pct, sc.max_change_pct), (1.0, 10.0))
        self.assertEqual((sc.min_price, sc.max_price), (5_000, 150_000))
        self.assertEqual(sc.min_turnover_krw, 3_000_000_000)
        self.assertEqual(sc.rvol_prefilter_min, 1.5)
        self.assertEqual(sc.rank_sort_volume, "3")
        self.assertEqual(sc.rank_sort_fluctuation, "1")
        self.assertEqual(sc.exclude_code_prefixes, ["5", "9"])
        self.assertFalse(sc.min_turnover_time_weighted)
        self.assertEqual(sc.max_gap_pct, 0.0)
        self.assertEqual(sc.extra_volume_sorts, [])
        api = cfg.api
        self.assertEqual(api.profile, "scanner_4")
        self.assertEqual((api.rate_per_sec, api.burst), (4.0, 2))
        self.assertEqual(api.min_spacing_ms, 120)
        self.assertEqual((api.watch_rate_per_sec, api.scan_rate_per_sec), (3.0, 1.0))
        self.assertEqual((api.automation_rate_per_sec, api.automation_burst,
                          api.reserve_rate_per_sec), (12.0, 3, 1.5))
        for name in ("scanner_4", "scanner_8", "live_share", "live", "new3d", "paper"):
            self.assertIn(name, API_RATE_PROFILES)

    def test_example_config_has_universe_and_api_blocks(self):
        raw = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.assertEqual(raw["universe"]["mode"], "static")
        self.assertEqual(raw["universe"]["static_symbols"], ["468530", "445680"])
        self.assertEqual(raw["api"]["profile"], "scanner_4")
        self.assertEqual(raw["api"]["rate_per_sec"], 4.0)
        self.assertEqual(raw["universe"]["scanner"]["rank_sort"],
                         {"volume": "3", "fluctuation": "1"})
        cfg = load_config(EXAMPLE, {})
        self.assertEqual(cfg.universe.mode, "static")
        self.assertEqual(cfg.symbols, ("468530", "445680"))
        self.assertEqual(cfg.api.rate_per_sec, 4.0)

    def _load(self, payload: dict):
        return load_config(self.write("c.json", json.dumps(payload)), {})

    def test_scanner_mode_parses_nested_rank_sort_and_overrides(self):
        cfg = self._load({"universe": {"mode": "scanner", "scanner": {
            "top_n": 3, "rank_sort": {"volume": "1", "fluctuation": "1"},
            "min_change_pct": 2.0, "min_turnover_time_weighted": True,
            "exclude_codes": ["123990"], "max_gap_pct": 2.5}}})
        self.assertEqual(cfg.universe.mode, "scanner")
        self.assertEqual(cfg.universe.scanner.top_n, 3)
        self.assertEqual(cfg.universe.scanner.rank_sort_volume, "1")
        self.assertEqual(cfg.universe.scanner.min_change_pct, 2.0)
        self.assertTrue(cfg.universe.scanner.min_turnover_time_weighted)
        self.assertEqual(cfg.universe.scanner.exclude_codes, ["123990"])
        self.assertEqual(cfg.universe.scanner.max_gap_pct, 2.5)

    def test_invalid_mode_rejected(self):
        with self.assertRaises(ConfigError):
            self._load({"universe": {"mode": "all"}})

    def test_static_symbols_cannot_expand_whitelist(self):
        with self.assertRaises(ConfigError) as ctx:
            self._load({"universe": {"static_symbols": ["468530", "005930"]}})
        self.assertIn("화이트리스트", str(ctx.exception))

    def test_pr43_stage0_five_calls_via_config(self):
        """PR #43 Stage0 5콜/60초 — 코드 수정 없이 config 만으로 전환된다."""
        cfg = self._load({"universe": {"mode": "scanner", "scanner": {
            "market_codes": ["0001", "1001"], "volume_power": True,
            "scan_interval_sec": 60,
            "extra_volume_sorts": []}}})
        requests = build_rank_requests(cfg)
        self.assertEqual(len(requests), 5)
        self.assertEqual([r["label"] for r in requests],
                         ["value_rank:0001", "fluctuation:0001",
                          "value_rank:1001", "fluctuation:1001", "volume_power:0000"])
        self.assertEqual(requests[-1]["tr_id"], feed_rest.TR_RANK_VOLUME_POWER)
        self.assertEqual(requests[-1]["params"]["FID_COND_SCR_DIV_CODE"], "20168")
        self.assertEqual(cfg.universe.scanner.scan_interval_sec, 60)

    def test_extra_volume_sorts_add_axes(self):
        cfg = self._load({"universe": {"scanner": {"extra_volume_sorts": ["1", "4"]}}})
        requests = build_rank_requests(cfg)
        self.assertEqual([r["label"] for r in requests],
                         ["value_rank:0000", "volume_growth:0000", "value_turnover:0000",
                          "fluctuation:0000"])
        self.assertEqual(requests[1]["params"]["FID_BLNG_CLS_CODE"], "1")
        self.assertEqual(requests[2]["params"]["FID_BLNG_CLS_CODE"], "4")

    def test_extra_sorts_require_value_rank_source(self):
        with self.assertRaises(ConfigError):
            self._load({"universe": {"scanner": {"sources": ["fluctuation"],
                                                 "extra_volume_sorts": ["1"]}}})

    def test_scanner_8_profile_switchable_and_live_capped_at_8(self):
        cfg = self._load({"universe": {"mode": "scanner"},
                          "api": {"profile": "scanner_8"}})
        self.assertEqual((cfg.api.rate_per_sec, cfg.api.burst), (8.0, 2))
        self.assertEqual((cfg.api.watch_rate_per_sec, cfg.api.scan_rate_per_sec), (6.0, 2.0))
        with self.assertRaises(ConfigError) as ctx:
            self._load({"universe": {"mode": "scanner"}, "api": {"profile": "live"}})
        self.assertIn("넘습니다", str(ctx.exception))
        # 자동화 예산을 넓혀도 스캐너 자체 상한 8/s 는 config 검증에서 막는다
        with self.assertRaises(ConfigError) as ctx2:
            self._load({"universe": {"mode": "scanner"},
                        "api": {"rate_per_sec": 9.0, "watch_rate_per_sec": 7.0,
                                "scan_rate_per_sec": 2.0}})
        self.assertIn("8", str(ctx2.exception))

    def test_expansion_caps(self):
        cfg = self._load({"universe": {"scanner": {"top_n": HARD_WATCH_TOP_N,
                                                   "s1_candidate_cap": 150}}})
        self.assertEqual(cfg.universe.scanner.top_n, HARD_WATCH_TOP_N)
        with self.assertRaises(ConfigError):
            self._load({"universe": {"scanner": {"s1_candidate_cap": 151}}})
        with self.assertRaises(ConfigError):
            self._load({"universe": {"scanner": {"top_n": HARD_WATCH_TOP_N + 1}}})

    def test_unknown_source_rejected(self):
        with self.assertRaises(ConfigError):
            self._load({"universe": {"scanner": {"sources": ["volume_power"]}}})

    def test_top_n_bounds(self):
        with self.assertRaises(ConfigError):
            self._load({"universe": {"scanner": {"top_n": 0}}})
        with self.assertRaises(ConfigError):
            self._load({"universe": {"scanner": {"top_n": HARD_WATCH_TOP_N + 1}}})
        self.assertEqual(self._load({"universe": {"scanner": {"top_n": 8}}}).universe.scanner.top_n, 8)

    def test_threshold_validation(self):
        with self.assertRaises(ConfigError):
            self._load({"universe": {"scanner": {"min_change_pct": 10.0, "max_change_pct": 10.0}}})
        with self.assertRaises(ConfigError):
            self._load({"universe": {"scanner": {"min_price": 200_000, "max_price": 150_000}}})
        with self.assertRaises(ConfigError):
            self._load({"universe": {"scanner": {"rvol_prefilter_min": 0}}})
        with self.assertRaises(ConfigError):
            self._load({"universe": {"scanner": {"trgt_exls_code": "abc"}}})
        with self.assertRaises(ConfigError):
            self._load({"universe": {"scanner": {"exclude_codes": ["12345"]}}})
        with self.assertRaises(ConfigError):
            self._load({"universe": {"scanner": {"scan_start": "15:00", "scan_end": "09:00"}}})

    def test_api_validation(self):
        with self.assertRaises(ConfigError):
            self._load({"api": {"profile": "turbo"}})
        with self.assertRaises(ConfigError):
            self._load({"api": {"rate_per_sec": 19.0}})
        with self.assertRaises(ConfigError):
            self._load({"api": {"rate_per_sec": 6.0, "watch_rate_per_sec": 5.0,
                                "scan_rate_per_sec": 2.0}})
        with self.assertRaises(ConfigError):
            self._load({"api": {"min_spacing_ms": 50}})
        with self.assertRaises(ConfigError):
            self._load({"api": {"unknown_key": 1}})
        # 자동화 전체 12/s − 예비 1.5/s = 10.5/s 초과 금지
        with self.assertRaises(ConfigError):
            self._load({"api": {"rate_per_sec": 11.0, "watch_rate_per_sec": 8.0,
                                "scan_rate_per_sec": 3.0}})
        with self.assertRaises(ConfigError):
            self._load({"api": {"automation_rate_per_sec": 6.0, "reserve_rate_per_sec": 2.0,
                                "rate_per_sec": 5.0, "watch_rate_per_sec": 3.0,
                                "scan_rate_per_sec": 1.0}})

    def test_api_profile_sets_defaults_when_not_overridden(self):
        cfg = self._load({"api": {"profile": "paper"}})
        self.assertEqual(cfg.api.rate_per_sec, 1.0)
        self.assertEqual(cfg.api.burst, 1)
        self.assertAlmostEqual(cfg.api.watch_rate_per_sec + cfg.api.scan_rate_per_sec, 1.0)


# ---------------------------------------------------------------- 2. 유니버스 스위치
class UniverseGateTest(TempCase):
    def test_static_mode_is_unchanged_and_ignores_watch_file(self):
        cfg = make_config(self.tmp)
        day = clock.today_kst()
        write_watchlist(cfg.watchlist_path(day), day,
                        [make_entry("123450", last_seen_hhmm=905)],
                        generated_at=clock.now_kst().isoformat(timespec="seconds"))
        self.assertEqual(cfg.symbols, ("468530", "445680"))
        self.assertEqual(require_universe_symbol(cfg, "468530"), "468530")
        with self.assertRaises(ConfigError):
            require_universe_symbol(cfg, "123450")
        with self.assertRaises(ConfigError):
            require_universe_symbol(cfg, "005930")

    def test_scanner_mode_allows_today_watchlist_only(self):
        cfg = scanner_cfg(self.tmp)
        day = clock.today_kst()
        write_watchlist(cfg.watchlist_path(day), day,
                        [make_entry("123450", last_seen_hhmm=905)],
                        generated_at=clock.now_kst().isoformat(timespec="seconds"))
        self.assertEqual(require_universe_symbol(cfg, "123450"), "123450")
        self.assertEqual(require_universe_symbol(cfg, "468530"), "468530")
        with self.assertRaises(ConfigError):
            require_universe_symbol(cfg, "005930")
        self.assertEqual(cfg.symbols, ("468530", "445680", "123450"))

    def test_scanner_mode_without_watch_file_allows_only_static(self):
        cfg = scanner_cfg(self.tmp)
        with self.assertRaises(ConfigError):
            require_universe_symbol(cfg, "123450")
        self.assertEqual(cfg.symbols, ("468530", "445680"))

    def test_tampered_watch_file_fails_closed_and_logs_warning(self):
        cfg = scanner_cfg(self.tmp)
        day = clock.today_kst()
        path = cfg.watchlist_path(day)
        write_watchlist(path, day, [make_entry("123450", last_seen_hhmm=905)],
                        generated_at=clock.now_kst().isoformat(timespec="seconds"))
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["entries"][0]["price"] = 999_999.0        # 해시 갱신 없이 수정 = 훼손
        path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(cfg.watch_symbols(day), ())
        with self.assertRaises(ConfigError):
            require_universe_symbol(cfg, "123450")
        log = cfg.scanner_cache_path / f"watch-rejected-{day}.jsonl"
        self.assertTrue(log.exists())
        self.assertIn("해시", log.read_text(encoding="utf-8"))

    def test_wrong_producer_rejected(self):
        cfg = scanner_cfg(self.tmp)
        day = clock.today_kst()
        path = cfg.watchlist_path(day)
        write_watchlist(path, day, [make_entry("123450", last_seen_hhmm=905)],
                        generated_at=clock.now_kst().isoformat(timespec="seconds"),
                        producer="other.bot/1.0")
        self.assertEqual(cfg.watch_symbols(day), ())

    def test_expired_watch_file_rejected(self):
        cfg = scanner_cfg(self.tmp)
        cfg.universe.scanner.watch_file_ttl_min = 5
        day = clock.today_kst()
        old = (clock.now_kst() - timedelta(minutes=30)).isoformat(timespec="seconds")
        write_watchlist(cfg.watchlist_path(day), day, [make_entry("123450", last_seen_hhmm=905)],
                        generated_at=old)
        self.assertEqual(cfg.watch_symbols(day), ())

    def test_candidate_file_allows_s1_universe(self):
        cfg = scanner_cfg(self.tmp)
        day = clock.today_kst()
        write_candidates(cfg.candidates_path(day), day,
                         [make_candidate("123450")], generated_at=clock.now_kst().isoformat())
        self.assertEqual(require_universe_symbol(cfg, "123450"), "123450")
        self.assertNotIn("123450", cfg.symbols)       # watch 목록에는 들어가지 않는다
        raw = json.loads(cfg.candidates_path(day).read_text(encoding="utf-8"))
        raw["symbols"] = ["999990"]
        cfg.candidates_path(day).write_text(json.dumps(raw), encoding="utf-8")
        self.assertEqual(cfg.candidate_symbols(day), ())
        with self.assertRaises(ConfigError):
            require_universe_symbol(cfg, "999990")

    def test_rest_feed_gate_uses_scanner_watchlist(self):
        cfg = scanner_cfg(self.tmp)
        day = clock.today_kst()
        write_watchlist(cfg.watchlist_path(day), day, [make_entry("123450", last_seen_hhmm=905)],
                        generated_at=clock.now_kst().isoformat(timespec="seconds"))
        def transport(_base, _path, tr, _params, _body):
            return KIS_LIVE["price" if tr == feed_rest.TR_PRICE else "book"]

        feed = feed_rest.RestFeed(cfg, transport)
        self.assertEqual(feed.quote("123450").last, 110_700)
        with self.assertRaises(ConfigError):
            feed.quote("005930")


# ---------------------------------------------------------------- 3. 순위 API
class FakeResponse:
    def __init__(self, payload: bytes):
        self.payload = payload

    def read(self) -> bytes:
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None


class FakeOpener:
    def __init__(self, payload):
        self.payload = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.requests: list = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        return FakeResponse(self.payload)


class RankParseTest(unittest.TestCase):
    VALUE_ENVELOPE = {"rt_cd": "0", "output": [
        {"mksc_shrn_iscd": "123450", "hts_kor_isnm": "테스트물산", "stck_prpr": "12,300",
         "prdy_ctrt": "5.2", "acml_vol": "2,500,000", "acml_tr_pbmn": "30,750,000,000",
         "avrg_vol": "800,000", "avrg_tr_pbmn": "9,200,000,000", "trht_yn": "N"},
        {"mksc_shrn_iscd": "000660", "hts_kor_isnm": "테스트정지", "stck_prpr": "50000",
         "prdy_ctrt": "3.0", "acml_vol": "1000", "acml_tr_pbmn": "", "trht_yn": "Y",
         "mrkt_warn_cls_code": "01"},
        {"mksc_shrn_iscd": "", "hts_kor_isnm": "빈코드"},
    ]}
    FLUCT_ENVELOPE = {"rt_cd": "0", "Output": [
        {"stck_shrn_iscd": "234560", "hts_kor_isnm": "테스트전자", "stck_prpr": "45000",
         "prdy_ctrt": "8.1", "acml_vol": "1200000", "acml_tr_pbmn": "54000000000"},
    ]}

    def test_volume_rank_parses_lowercase_output_and_code_key(self):
        rows = parse_rank_rows(self.VALUE_ENVELOPE, source="value_rank", market="0000")
        self.assertEqual(len(rows), 2)
        first = rows[0]
        self.assertEqual(first.code, "123450")
        self.assertEqual(first.name, "테스트물산")
        self.assertEqual(first.price, 12_300)
        self.assertAlmostEqual(first.change_pct, 5.2)
        self.assertEqual(first.volume, 2_500_000)
        self.assertEqual(first.turnover, 30_750_000_000)
        self.assertEqual(first.avg_volume, 800_000)
        self.assertFalse(first.halted)

    def test_volume_rank_flags_halted_managed_and_turnover_fallback(self):
        rows = parse_rank_rows(self.VALUE_ENVELOPE, source="value_rank", market="0000")
        second = rows[1]
        self.assertTrue(second.halted)
        self.assertTrue(second.managed)
        self.assertEqual(second.turnover, 50_000 * 1_000)       # 빈 거래대금 → 가격×거래량

    def test_fluctuation_parses_uppercase_output_and_stck_shrn_iscd(self):
        rows = parse_rank_rows(self.FLUCT_ENVELOPE, source="fluctuation", market="0000")
        self.assertEqual([row.code for row in rows], ["234560"])
        self.assertEqual(rows[0].price, 45_000)

    def test_error_envelope_raises_kis_call_error_with_msg_cd(self):
        with self.assertRaises(KisCallError) as ctx:
            parse_rank_rows({"rt_cd": "1", "msg_cd": "EGW00201", "msg1": "초당 한도"},
                            source="value_rank", market="0000")
        self.assertEqual(ctx.exception.msg_cd, "EGW00201")
        self.assertTrue(ctx.exception.retryable)

    def test_rank_requests_default_two_calls(self):
        cfg = load_config(None, {})
        requests = build_rank_requests(cfg)
        self.assertEqual([r["source"] for r in requests], ["value_rank", "fluctuation"])
        self.assertEqual(requests[0]["tr_id"], feed_rest.TR_RANK_VOLUME)
        self.assertEqual(requests[1]["tr_id"], feed_rest.TR_RANK_FLUCTUATION)
        params = requests[1]["params"]
        self.assertEqual(params["FID_RANK_SORT_CLS_CODE"], "0")   # 길이 2, 0:상승율순
        self.assertEqual(params["FID_PRC_CLS_CODE"], "1")
        self.assertEqual(params["FID_RSFL_RATE1"], "1.00")
        self.assertEqual(params["FID_RSFL_RATE2"], "10.00")
        self.assertEqual(params["FID_INPUT_ISCD"], "0000")
        self.assertEqual(params["FID_INPUT_CNT_1"], "0")
        self.assertEqual(params["FID_TRGT_CLS_CODE"], "0")
        self.assertEqual(params["FID_TRGT_EXLS_CLS_CODE"], "0")
        self.assertEqual(params["FID_DIV_CLS_CODE"], "0")
        self.assertEqual(params["FID_VOL_CNT"], "")
        vparams = requests[0]["params"]
        self.assertEqual(vparams["FID_BLNG_CLS_CODE"], "3")
        self.assertEqual(vparams["FID_DIV_CLS_CODE"], "1")
        self.assertEqual(vparams["FID_INPUT_PRICE_1"], "5000")
        self.assertEqual(vparams["FID_INPUT_PRICE_2"], "150000")
        self.assertEqual(vparams["FID_TRGT_EXLS_CLS_CODE"], "0000001111")   # 공식 10자리
        self.assertEqual(vparams["FID_VOL_CNT"], "")

    def test_rank_requests_market_split(self):
        cfg = load_config(None, {})
        cfg.universe.scanner.market_codes = ["0001", "1001"]
        requests = build_rank_requests(cfg)
        self.assertEqual(len(requests), 4)
        self.assertEqual({r["market"] for r in requests}, {"0001", "1001"})

    def test_volume_and_fluctuation_param_builders_use_config(self):
        cfg = load_config(None, {})
        cfg.universe.scanner.min_change_pct = 2.5
        cfg.universe.scanner.min_price = 6_000
        self.assertEqual(fluctuation_params(cfg, "1001")["FID_RSFL_RATE1"], "2.50")
        self.assertEqual(fluctuation_params(cfg, "1001")["FID_INPUT_PRICE_1"], "6000")
        self.assertEqual(volume_rank_params(cfg, "0001")["FID_INPUT_ISCD"], "0001")

    def test_fluctuation_params_match_official_spec(self):
        """2026-12-24 실호출 OPSQ2002 — FID_RANK_SORT_CLS_CODE 4자리("0000")가 원인이었다.

        공식 「국내주식 등락률 순위[v1_국내주식-088]」 필수 14개와 길이 상한을 고정한다.
        """
        params = fluctuation_params(load_config(None, {}), "0000")
        self.assertEqual(set(params), {
            "FID_RSFL_RATE2", "FID_COND_MRKT_DIV_CODE", "FID_COND_SCR_DIV_CODE",
            "FID_INPUT_ISCD", "FID_RANK_SORT_CLS_CODE", "FID_INPUT_CNT_1",
            "FID_PRC_CLS_CODE", "FID_INPUT_PRICE_1", "FID_INPUT_PRICE_2",
            "FID_VOL_CNT", "FID_TRGT_CLS_CODE", "FID_TRGT_EXLS_CLS_CODE",
            "FID_DIV_CLS_CODE", "FID_RSFL_RATE1"})
        self.assertIn(params["FID_RANK_SORT_CLS_CODE"], ("0", "1", "2", "3", "4"))
        limits = {"FID_COND_MRKT_DIV_CODE": 2, "FID_COND_SCR_DIV_CODE": 5,
                  "FID_INPUT_ISCD": 12, "FID_RANK_SORT_CLS_CODE": 2, "FID_INPUT_CNT_1": 12,
                  "FID_PRC_CLS_CODE": 2, "FID_INPUT_PRICE_1": 12, "FID_INPUT_PRICE_2": 12,
                  "FID_VOL_CNT": 12, "FID_TRGT_CLS_CODE": 32, "FID_TRGT_EXLS_CLS_CODE": 32,
                  "FID_DIV_CLS_CODE": 2, "FID_RSFL_RATE1": 132, "FID_RSFL_RATE2": 132}
        for key, limit in limits.items():
            self.assertLessEqual(len(params[key]), limit, key)

    def test_volume_rank_params_match_official_spec(self):
        cfg = load_config(None, {})
        params = volume_rank_params(cfg, "0000")
        self.assertEqual(len(params["FID_TRGT_CLS_CODE"]), 9)
        self.assertEqual(len(params["FID_TRGT_EXLS_CLS_CODE"]), 10)
        self.assertTrue(set(params["FID_TRGT_EXLS_CLS_CODE"]) <= {"0", "1"})
        self.assertEqual(params["FID_VOL_CNT"], "")      # 후보 상한 30 이 아니라 공란(전체)
        cfg.universe.scanner.min_volume = 50_000
        self.assertEqual(volume_rank_params(cfg, "0000")["FID_VOL_CNT"], "50000")

    def test_volume_power_params_have_no_out_of_spec_field(self):
        """공식 「국내주식 체결강도 상위[v1_국내주식-101]」은 9개다 — FID_INPUT_CNT_1 없음."""
        params = volume_power_params(load_config(None, {}))
        self.assertEqual(set(params), {"FID_TRGT_EXLS_CLS_CODE", "FID_COND_MRKT_DIV_CODE",
                                       "FID_COND_SCR_DIV_CODE", "FID_INPUT_ISCD",
                                       "FID_DIV_CLS_CODE", "FID_INPUT_PRICE_1",
                                       "FID_INPUT_PRICE_2", "FID_VOL_CNT",
                                       "FID_TRGT_CLS_CODE"})
        self.assertEqual(params["FID_COND_SCR_DIV_CODE"], "20168")
        self.assertEqual(params["FID_TRGT_CLS_CODE"], "0")
        self.assertEqual(params["FID_TRGT_EXLS_CLS_CODE"], "0")
        self.assertEqual(params["FID_VOL_CNT"], "")


class RankTransportTest(unittest.TestCase):
    def test_ranking_trs_are_read_only_whitelisted_get(self):
        self.assertIn(feed_rest.TR_RANK_VOLUME, feed_rest.READ_ONLY_TRS)
        self.assertIn(feed_rest.TR_RANK_FLUCTUATION, feed_rest.READ_ONLY_TRS)
        self.assertIn(feed_rest.PATH_RANK_VOLUME, feed_rest.READ_ONLY_PATHS)
        self.assertIn(feed_rest.PATH_RANK_FLUCTUATION, feed_rest.READ_ONLY_PATHS)
        opener = FakeOpener({"rt_cd": "0", "output": []})
        transport = feed_rest.ReadOnlyTransport(access_token="t", opener=opener)
        feed = feed_rest.RestFeed(cfg=None, transport=transport)
        feed.rank_volume({"FID_INPUT_ISCD": "0000"})
        feed.rank_fluctuation({"FID_INPUT_ISCD": "0000"})
        self.assertEqual([r.headers.get("Tr_id") for r in opener.requests],
                         [feed_rest.TR_RANK_VOLUME, feed_rest.TR_RANK_FLUCTUATION])
        self.assertTrue(all(r.method == "GET" for r in opener.requests))

    def test_order_tr_still_rejected(self):
        transport = feed_rest.ReadOnlyTransport(access_token="t", opener=FakeOpener({}))
        with self.assertRaises(LiveBlocked):
            transport(feed_rest.BASE_URL_LIVE, "/uapi/domestic-stock/v1/trading/order-cash",
                      "TTTC0802U", {}, None)
        with self.assertRaises(LiveBlocked):
            transport(feed_rest.BASE_URL_LIVE, feed_rest.PATH_RANK_VOLUME,
                      feed_rest.TR_RANK_VOLUME, {}, {"body": 1})

    def test_whitelist_has_exactly_eight_read_only_trs(self):
        self.assertEqual(len(feed_rest.READ_ONLY_TRS), 8)
        self.assertIn(feed_rest.TR_RANK_VOLUME_POWER, feed_rest.READ_ONLY_TRS)
        self.assertIn(feed_rest.PATH_RANK_VOLUME_POWER, feed_rest.READ_ONLY_PATHS)
        forbidden = {"TTTC0802U", "TTTC0801U", "VTTC0802U", "VTTC0801U"}
        self.assertFalse(forbidden & set(feed_rest.READ_ONLY_TRS))

    def test_volume_power_is_read_only_get(self):
        opener = FakeOpener({"rt_cd": "0", "output": []})
        transport = feed_rest.ReadOnlyTransport(access_token="t", opener=opener)
        feed = feed_rest.RestFeed(cfg=None, transport=transport)
        feed.rank_volume_power({"FID_COND_SCR_DIV_CODE": "20168"})
        self.assertEqual(opener.requests[0].headers.get("Tr_id"),
                         feed_rest.TR_RANK_VOLUME_POWER)
        self.assertEqual(opener.requests[0].method, "GET")


class MinuteSinceTest(unittest.TestCase):
    def test_incremental_returns_only_new_bars_in_one_call(self):
        from intraday.bars1m import Bar

        class Feed(feed_rest.RestFeed):
            def __init__(self):
                super().__init__(cfg=None, transport=None)
                self.calls = 0

            def minute_bars(self, symbol, hour="153000"):
                Feed.calls_here += 1
                return [Bar(hhmm=h, open=1, high=1, low=1, close=1, volume=1)
                        for h in (928, 929, 930, 931, 932, 933)]

        Feed.calls_here = 0
        feed = Feed()
        bars = feed.minute_bars_since("468530", 931, hour="093300")
        self.assertEqual([bar.hhmm for bar in bars], [932, 933])
        self.assertEqual(Feed.calls_here, 1)

    def test_incremental_pages_back_when_gap_exceeds_one_page(self):
        from intraday.bars1m import Bar
        pages = {"110000": [1030, 1031, 1032], "103000": [1000, 1001, 1002]}

        class Feed(feed_rest.RestFeed):
            def minute_bars(self, symbol, hour="153000"):
                return [Bar(hhmm=h, open=1, high=1, low=1, close=1, volume=1)
                        for h in pages.get(hour, [])]

        feed = Feed(cfg=None, transport=None)
        bars = feed.minute_bars_since("468530", 1001, hour="110000", max_calls=5)
        self.assertEqual([bar.hhmm for bar in bars], [1002, 1030, 1031, 1032])

    def test_incremental_stops_on_repeating_page(self):
        from intraday.bars1m import Bar
        calls = []

        class Feed(feed_rest.RestFeed):
            def minute_bars(self, symbol, hour="153000"):
                calls.append(hour)
                return [Bar(hhmm=1030, open=1, high=1, low=1, close=1, volume=1)]

        feed = Feed(cfg=None, transport=None)
        bars = feed.minute_bars_since("468530", 900, hour="110000", max_calls=5)
        self.assertEqual([bar.hhmm for bar in bars], [1030])
        self.assertEqual(len(calls), 2)


# ---------------------------------------------------------------- 4. S0 필터
class S0FilterTest(unittest.TestCase):
    def setUp(self):
        self.sc = load_config(None, {}).universe.scanner

    def test_pass(self):
        ok, reasons = evaluate_s0(make_row(), self.sc)
        self.assertTrue(ok, reasons)
        self.assertEqual(reasons, [])

    def test_change_boundaries(self):
        self.assertTrue(evaluate_s0(make_row(change_pct=1.0), self.sc)[0])
        self.assertTrue(evaluate_s0(make_row(change_pct=10.0), self.sc)[0])
        ok, reasons = evaluate_s0(make_row(change_pct=0.99), self.sc)
        self.assertFalse(ok)
        self.assertIn("S0_CHANGE_LOW", reasons)
        ok, reasons = evaluate_s0(make_row(change_pct=10.01), self.sc)
        self.assertFalse(ok)
        self.assertIn("S0_CHANGE_HIGH", reasons)

    def test_price_range(self):
        self.assertTrue(evaluate_s0(make_row(price=5_000.0), self.sc)[0])
        self.assertTrue(evaluate_s0(make_row(price=150_000.0), self.sc)[0])
        self.assertIn("S0_PRICE", evaluate_s0(make_row(price=4_999.0), self.sc)[1])
        self.assertIn("S0_PRICE", evaluate_s0(make_row(price=150_001.0), self.sc)[1])
        self.assertIn("S0_PRICE", evaluate_s0(make_row(price=0.0), self.sc)[1])

    def test_turnover_floor(self):
        self.assertTrue(evaluate_s0(make_row(turnover=3_000_000_000.0), self.sc)[0])
        ok, reasons = evaluate_s0(make_row(turnover=2_999_999_999.0), self.sc)
        self.assertFalse(ok)
        self.assertIn("S0_TURNOVER", reasons)

    def test_etf_etn_spac_names_excluded(self):
        for name in ("KODEX 200", "TIGER 미국S&P500", "ACE 코스피", "SOL 미국배당",
                     "테스트스팩1호", "테스트 SPAC", "테스트리츠", "테스트선박투자"):
            ok, reasons = evaluate_s0(make_row(name=name), self.sc)
            self.assertFalse(ok, name)
            self.assertIn("S0_EXCLUDE_NAME", reasons, name)

    def test_etn_code_prefix_and_foreign_prefix_excluded(self):
        ok, reasons = evaluate_s0(make_row(code="530001", name="테스트레버리지"), self.sc)
        self.assertFalse(ok)
        self.assertIn("S0_EXCLUDE_CODE", reasons)
        ok, reasons = evaluate_s0(make_row(code="900140", name="테스트외국기업"), self.sc)
        self.assertFalse(ok)
        self.assertIn("S0_EXCLUDE_CODE", reasons)

    def test_explicit_exclude_codes(self):
        self.sc.exclude_codes = ["123450"]
        ok, reasons = evaluate_s0(make_row(), self.sc)
        self.assertFalse(ok)
        self.assertIn("S0_EXCLUDE_CODE", reasons)

    def test_preferred_share_excluded(self):
        ok, reasons = evaluate_s0(make_row(code="005935", name="테스트우선"), self.sc)
        self.assertFalse(ok)
        self.assertIn("S0_EXCLUDE_PREFERRED", reasons)
        # 코드가 0으로 끝나도 종목명이 '우'로 끝나면 제외
        ok, reasons = evaluate_s0(make_row(code="123450", name="테스트전자우"), self.sc)
        self.assertFalse(ok)
        self.assertIn("S0_EXCLUDE_PREFERRED", reasons)
        self.assertTrue(preferred_excluded("123455", "테스트", self.sc))
        self.assertFalse(preferred_excluded("123450", "테스트물산", self.sc))

    def test_invalid_code_shape(self):
        ok, reasons = evaluate_s0(make_row(code="12345"), self.sc)
        self.assertFalse(ok)
        self.assertIn("S0_CODE", reasons)

    def test_halted_and_managed_excluded(self):
        self.assertIn("S0_HALTED", evaluate_s0(make_row(halted=True), self.sc)[1])
        self.assertIn("S0_MANAGED", evaluate_s0(make_row(managed=True), self.sc)[1])

    def test_min_volume_option(self):
        self.sc.min_volume = 1_000_000
        self.assertIn("S0_VOLUME", evaluate_s0(make_row(volume=999_999), self.sc)[1])
        self.assertTrue(evaluate_s0(make_row(volume=1_000_000), self.sc)[0])

    def test_time_weighted_turnover_option(self):
        row = make_row(turnover=600_000_000.0)       # 6억
        self.assertFalse(evaluate_s0(row, self.sc)[0])        # 기본은 고정 30억
        self.sc.min_turnover_time_weighted = True
        self.assertTrue(evaluate_s0(row, self.sc, hhmm=905)[0])   # 09:05 → floor 5억
        ok, reasons = evaluate_s0(row, self.sc, hhmm=1400)        # 14:00 → 30억×300/390≈23.1억
        self.assertFalse(ok)
        self.assertIn("S0_TURNOVER", reasons)

    def test_name_excluded_case_insensitive(self):
        self.assertTrue(name_excluded("kodex 200", self.sc))
        self.assertFalse(name_excluded("테스트물산", self.sc))


# ---------------------------------------------------------------- 5. S1 필터
class S1FilterTest(TempCase):
    def setUp(self):
        super().setUp()
        self.cfg = scanner_cfg(self.tmp)
        self.cfg.universe.scanner.min_history_days = 60
        self.daily = make_daily(65, base=10_000, step=10, volume=1_000_000)  # ma5≈10620
        self.cand = make_candidate("123450", volume=2_000_000)

    def test_full_pass(self):
        res = evaluate_s1(self.cand, make_quote(last=12_000), self.daily, DAY, self.cfg, 1000)
        self.assertTrue(res.passed, res.reasons)
        self.assertEqual(res.ma5, 10_620.0)
        self.assertEqual(res.spread_ticks, 1)
        self.assertGreaterEqual(res.rvol_pre, 1.5)

    def test_c7_direction_price_above_ma5_passes_below_fails(self):
        """뮤즈 P0 #1 — C7 방향은 '현재가 ≥ 전일 확정 5일선'. 반대(5일선 ≥ 현재가)가 아니다."""
        ma5 = 10_620.0
        above = evaluate_s1(self.cand, make_quote(last=int(ma5) + 10, ask1=int(ma5) + 20,
                                                   bid1=int(ma5) + 10),
                            self.daily, DAY, self.cfg, 1000)
        self.assertTrue(above.passed, above.reasons)
        below = evaluate_s1(self.cand, make_quote(last=int(ma5) - 10, ask1=int(ma5),
                                                   bid1=int(ma5) - 10),
                            self.daily, DAY, self.cfg, 1000)
        self.assertFalse(below.passed)
        self.assertIn("C7", below.reasons)

    def test_rvol_prefilter(self):
        self.cfg.universe.scanner.rvol_prefilter_min = 100.0
        res = evaluate_s1(self.cand, make_quote(), self.daily, DAY, self.cfg, 1000)
        self.assertFalse(res.passed)
        self.assertIn("S1_RVOL", res.reasons)
        self.assertLess(res.rvol_pre, 100.0)

    def test_rvol_pre_formula(self):
        self.assertAlmostEqual(rvol_pre(2_000_000, 1_000_000, 1000), 2.0 / (60 / 390.0))
        self.assertEqual(rvol_pre(1_000, 0, 1000), 0.0)

    def test_spread_boundary(self):
        cfg = self.cfg
        # 가격 12,000 → 호가단위 10원. 3틱(30원) 통과, 4틱(40원) 실패
        ok3 = evaluate_s1(self.cand, make_quote(last=12_000, ask1=12_030, bid1=12_000),
                          self.daily, DAY, cfg, 1000)
        self.assertNotIn("C8", ok3.reasons)
        bad = evaluate_s1(self.cand, make_quote(last=12_000, ask1=12_040, bid1=12_000),
                          self.daily, DAY, cfg, 1000)
        self.assertIn("C8", bad.reasons)
        no_book = evaluate_s1(self.cand, make_quote(ask1=0, bid1=0), self.daily, DAY, cfg, 1000)
        self.assertIn("C8", no_book.reasons)

    def test_s1_with_recorded_price_and_book(self):
        transport = lambda _base, _path, tr, _params, _body: (
            KIS_LIVE["price" if tr == feed_rest.TR_PRICE else "book"])
        quote = feed_rest.RestFeed(None, transport).quote("468530")
        result = evaluate_s1(self.cand, quote, self.daily, DAY, self.cfg, 901)
        self.assertFalse({"F5", "F6", "C8"} & set(result.reasons), result.reasons)

    def test_s1_blocks_active_or_unknown_kis_vi(self):
        for code in ("Y", "0", "1", "?", "", None):
            with self.subTest(code=code):
                out = dict(KIS_LIVE["price"]["output"])
                if code is None:
                    del out["vi_cls_code"]
                else:
                    out["vi_cls_code"] = code
                quote = feed_rest.parse_quote("468530", {**KIS_LIVE["price"], "output": out})
                self.assertEqual(quote.vi_code, code or "UNKNOWN")
                result = evaluate_s1(self.cand, quote, self.daily, DAY, self.cfg, 901)
                self.assertIn("F5", result.reasons)

    def test_vi_and_halted_excluded(self):
        vi = evaluate_s1(self.cand, make_quote(vi="1"), self.daily, DAY, self.cfg, 1000)
        self.assertIn("F5", vi.reasons)
        halted = evaluate_s1(self.cand, make_quote(halted=True), self.daily, DAY, self.cfg, 1000)
        self.assertIn("F6", halted.reasons)

    def test_change_over_ten_is_f1(self):
        res = evaluate_s1(self.cand, make_quote(change=10.5), self.daily, DAY, self.cfg, 1000)
        self.assertIn("F1", res.reasons)
        low = evaluate_s1(self.cand, make_quote(change=0.5), self.daily, DAY, self.cfg, 1000)
        self.assertIn("S1_CHANGE_LOW", low.reasons)

    def test_history_and_avg_turnover(self):
        short = make_daily(30)
        res = evaluate_s1(self.cand, make_quote(), short, DAY, self.cfg, 1000)
        self.assertIn("S1_HISTORY", res.reasons)
        thin = make_daily(65, volume=10_000)          # 20일 평균 거래대금 < 30억
        res = evaluate_s1(self.cand, make_quote(), thin, DAY, self.cfg, 1000)
        self.assertIn("S1_AVG_TURNOVER", res.reasons)

    def test_max_gap_option(self):
        self.cfg.universe.scanner.max_gap_pct = 3.0
        # 전일 종가 10,640 → 시가 11,500 은 갭 +8.1% → S1_GAP
        res = evaluate_s1(self.cand, make_quote(open_=11_500), self.daily, DAY, self.cfg, 1000)
        self.assertIn("S1_GAP", res.reasons)
        self.cfg.universe.scanner.max_gap_pct = 0.0     # 기본 꺼짐
        res = evaluate_s1(self.cand, make_quote(open_=11_500), self.daily, DAY, self.cfg, 1000)
        self.assertNotIn("S1_GAP", res.reasons)

    def test_quote_missing(self):
        res = evaluate_s1(self.cand, None, self.daily, DAY, self.cfg, 1000)
        self.assertFalse(res.passed)
        self.assertEqual(res.reasons, ["S1_QUOTE_MISSING"])

    def test_prev_close_quote_matches_daily_close(self):
        """현재가 stck_sdpr(기준가)와 직전 거래일 일봉 종가(stck_clpr)가 같으면 통과한다."""
        quote = make_quote(prev_close=10_640)          # 65일째(전일) 종가 10,000+64×10
        res = evaluate_s1(self.cand, quote, self.daily, DAY, self.cfg, 1000)
        self.assertTrue(res.passed, res.reasons)
        self.assertEqual(res.checks["prev_close_quote"], 10_640.0)
        self.assertEqual(res.checks["prev_close_daily"], 10_640.0)
        self.assertEqual(res.checks["prev_close_diff_pct"], 0.0)

    def test_prev_close_mismatch_blocks_s1(self):
        quote = make_quote(prev_close=10_000)          # 일봉 전일 종가와 약 6% 차이
        res = evaluate_s1(self.cand, quote, self.daily, DAY, self.cfg, 1000)
        self.assertFalse(res.passed)
        self.assertIn("S1_PREV_CLOSE", res.reasons)
        self.assertGreater(res.checks["prev_close_diff_pct"], 0.3)

    def test_prev_close_absent_falls_back_to_daily(self):
        res = evaluate_s1(self.cand, make_quote(), self.daily, DAY, self.cfg, 1000)
        self.assertNotIn("S1_PREV_CLOSE", res.reasons)
        self.assertEqual(res.checks["prev_close_quote"], 0.0)
        self.assertEqual(res.checks["prev_close_daily"], 10_640.0)

    def test_prev_close_tolerance_comes_from_gates_config(self):
        self.cfg.gates.prev_close_tolerance_pct = 10.0
        res = evaluate_s1(self.cand, make_quote(prev_close=10_000), self.daily, DAY,
                          self.cfg, 1000)
        self.assertNotIn("S1_PREV_CLOSE", res.reasons)


class MergeRankTest(unittest.TestCase):
    def test_union_dedup_and_ranking(self):
        a = make_row("123450", turnover=20e9, change_pct=3.0)
        b = make_row("234560", turnover=50e9, change_pct=8.0)
        c = make_row("345670", turnover=40e9, change_pct=4.0)
        merged = merge_candidates({"value_rank": [a, b], "fluctuation": [b, c]})
        self.assertEqual(len(merged), 3)
        self.assertEqual(merged[0]["symbol"], "234560")          # 2소스 + 최대 거래대금
        self.assertEqual(merged[0]["sources"], ["value_rank", "fluctuation"])
        self.assertEqual(merged[1]["symbol"], "345670")
        self.assertEqual(merged[2]["symbol"], "123450")


# ---------------------------------------------------------------- 6. watch 파일 무결성
class WatchlistTest(TempCase):
    def _valid_payload(self, day: str, generated_at: str) -> dict:
        entries = [scanner.normalize_entry(make_entry("123450", last_seen_hhmm=905,
                                                      generated=generated_at))]
        payload = {"day": day, "producer": WATCHLIST_PRODUCER, "generated_at": generated_at,
                   "top_n": 1, "symbols": ["123450"], "entries": entries}
        payload["payload_sha256"] = payload_digest(payload)
        return payload

    def test_write_and_load_roundtrip_with_integrity_fields(self):
        now = clock.now_kst()
        day = now.date().isoformat()
        generated = (now - timedelta(minutes=1)).isoformat(timespec="seconds")
        path = self.tmp / "watch.json"
        write_watchlist(path, day, [make_entry("123450", last_seen_hhmm=905)],
                        generated_at=generated)
        raw = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(raw["producer"], WATCHLIST_PRODUCER)
        self.assertEqual(raw["generated_at"], generated)
        self.assertEqual(len(raw["payload_sha256"]), 64)
        self.assertEqual(raw["payload_sha256"], payload_digest(raw))
        listing = load_watchlist(path, day=day, producer=WATCHLIST_PRODUCER, now=now, ttl_min=60)
        self.assertTrue(listing.valid)
        self.assertEqual(listing.symbols, ("123450",))

    def test_validate_rejects_tamper(self):
        now = clock.now_kst()
        day = now.date().isoformat()
        payload = self._valid_payload(day, (now - timedelta(minutes=1)).isoformat(timespec="seconds"))
        payload["entries"][0]["price"] = 1.0
        with self.assertRaises(WatchlistError) as ctx:
            validate_watchlist(payload, day=day, producer=WATCHLIST_PRODUCER, now=now, ttl_min=60)
        self.assertIn("해시", str(ctx.exception))

    def test_validate_rejects_missing_or_wrong_producer(self):
        now = clock.now_kst()
        day = now.date().isoformat()
        payload = self._valid_payload(day, (now - timedelta(minutes=1)).isoformat(timespec="seconds"))
        bad_producer = dict(payload, producer="other")
        bad_producer["payload_sha256"] = payload_digest(bad_producer)
        with self.assertRaises(WatchlistError):
            validate_watchlist(bad_producer, day=day, producer=WATCHLIST_PRODUCER)
        missing = {k: v for k, v in payload.items() if k != "producer"}
        missing["payload_sha256"] = payload_digest(missing)
        with self.assertRaises(WatchlistError):
            validate_watchlist(missing, day=day)

    def test_validate_rejects_expired_and_future_and_wrong_day(self):
        now = clock.now_kst()
        day = now.date().isoformat()
        old = self._valid_payload(day, (now - timedelta(hours=3)).isoformat(timespec="seconds"))
        with self.assertRaises(WatchlistError) as ctx:
            validate_watchlist(old, day=day, producer=WATCHLIST_PRODUCER, now=now, ttl_min=60)
        self.assertIn("신선도", str(ctx.exception))
        future = self._valid_payload(day, (now + timedelta(hours=1)).isoformat(timespec="seconds"))
        with self.assertRaises(WatchlistError):
            validate_watchlist(future, day=day, now=now)
        with self.assertRaises(WatchlistError):
            validate_watchlist(self._valid_payload(day, now.isoformat()), day="2026-01-01")
        other_day = self._valid_payload("2026-01-01", "2026-01-02T09:00:00+09:00")
        with self.assertRaises(WatchlistError):
            validate_watchlist(other_day, day="2026-01-01")    # generated_at 날짜 ≠ day

    def test_validate_rejects_schema_errors(self):
        now = clock.now_kst()
        day = now.date().isoformat()
        base = self._valid_payload(day, now.isoformat(timespec="seconds"))
        cases = []
        dup = json.loads(json.dumps(base)); dup["symbols"] = ["123450", "123450"]
        dup["entries"].append(dict(dup["entries"][0])); dup["top_n"] = 2
        dup["payload_sha256"] = payload_digest(dup); cases.append(dup)
        too_many = json.loads(json.dumps(base)); too_many["symbols"] = [f"12345{i}" for i in range(6)]
        too_many["entries"] = [dict(make_entry(f"12345{i}", last_seen_hhmm=905)) for i in range(6)]
        too_many["top_n"] = 6; too_many["payload_sha256"] = payload_digest(too_many); cases.append(too_many)
        bad_code = json.loads(json.dumps(base)); bad_code["symbols"] = ["12345A"]
        bad_code["entries"][0]["symbol"] = "12345A"; bad_code["payload_sha256"] = payload_digest(bad_code)
        cases.append(bad_code)
        missing_key = json.loads(json.dumps(base)); del missing_key["entries"][0]["sources"]
        missing_key["payload_sha256"] = payload_digest(missing_key); cases.append(missing_key)
        mismatch = json.loads(json.dumps(base)); mismatch["entries"] = []
        mismatch["payload_sha256"] = payload_digest(mismatch); cases.append(mismatch)
        for payload in cases:
            with self.assertRaises(WatchlistError):
                validate_watchlist(payload, day=day, producer=WATCHLIST_PRODUCER, max_top_n=5)

    def test_load_missing_and_corrupt(self):
        self.assertIsNone(load_watchlist(self.tmp / "none.json"))
        path = self.tmp / "bad.json"
        path.write_text("{not json", encoding="utf-8")
        log = self.tmp / "err.jsonl"
        listing = load_watchlist(path, day="2026-12-23", error_log=log)
        self.assertIsNotNone(listing)
        self.assertFalse(listing.valid)
        self.assertTrue(log.exists())

    def test_hysteresis_retention_and_expiry(self):
        prev = [make_entry("111110", last_seen_hhmm=905, generated="t0"),
                make_entry("222220", last_seen_hhmm=905, generated="t0")]
        new_pass = make_candidate("123450")
        # 910: 새 통과 1 + 직전 2 유지(5분 경과 ≤ 20)
        merged = update_watch_entries(prev, [new_pass], hhmm=910, top_n=5, watch_ttl_min=20,
                                      now_iso="t1")
        self.assertEqual([e["symbol"] for e in merged], ["123450", "111110", "222220"])
        self.assertEqual(merged[0]["last_seen"], "t1")
        self.assertEqual(merged[0]["first_seen_hhmm"], 910)
        # 이미 있던 종목이 다시 통과하면 first_seen 유지
        again = update_watch_entries(merged, [make_candidate("123450")], hhmm=915, top_n=5,
                                     watch_ttl_min=20, now_iso="t2")
        self.assertEqual(again[0]["first_seen_hhmm"], 910)
        self.assertEqual(again[0]["first_seen"], "t1")
        # 930: 직전 감시 905 로부터 25분 > 20 → 만료
        expired = update_watch_entries(prev, [], hhmm=930, top_n=5, watch_ttl_min=20,
                                       now_iso="t3")
        self.assertEqual(expired, [])
        # top_n 절단
        capped = update_watch_entries([], [make_candidate("123450"), make_candidate("234560"),
                                           make_candidate("345670")], hhmm=910, top_n=2,
                                      watch_ttl_min=20, now_iso="t4")
        self.assertEqual([e["symbol"] for e in capped], ["123450", "234560"])

    def test_candidates_roundtrip_and_tamper(self):
        path = self.tmp / "cand.json"
        write_candidates(path, DAY, [make_candidate("123450")], generated_at="2026-12-23T09:05:00+09:00")
        self.assertEqual(load_candidate_symbols(path, day=DAY), ("123450",))
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["symbols"].append("999990")
        path.write_text(json.dumps(raw), encoding="utf-8")
        self.assertEqual(load_candidate_symbols(path, day=DAY), ())


# ---------------------------------------------------------------- 7. 유량 제어·백오프
class RateLimitTest(unittest.TestCase):
    def test_token_bucket_burst_and_refill(self):
        fake = FakeClock()
        bucket = TokenBucket(rate=2.0, burst=2, clock=fake, sleeper=fake.sleep)
        self.assertTrue(bucket.try_acquire())
        self.assertTrue(bucket.try_acquire())
        self.assertFalse(bucket.try_acquire())
        fake.advance(0.5)                       # 0.5s × 2/s = 1 토큰
        self.assertTrue(bucket.try_acquire())
        self.assertFalse(bucket.try_acquire())

    def test_pacer_enforces_min_spacing_120ms(self):
        fake = FakeClock()
        pacer = CallPacer(rate=100.0, burst=5, min_spacing_ms=120, cooldown_s=1.0,
                          clock=fake, sleeper=fake.sleep)
        pacer.call(lambda: None)
        t0 = fake.now
        pacer.call(lambda: None)
        self.assertGreaterEqual(fake.now - t0, 0.12 - 1e-9)

    def test_watch_and_scan_buckets_are_split(self):
        fake = FakeClock()
        cfg = load_config(None, {})
        watch, scan = make_pacers(cfg.api, clock=fake, sleeper=fake.sleep)
        # 스캔 버킷 2/s·burst 2 소진 → 3번째 스캔은 0.5초 대기
        scan.call(lambda: None)
        scan.call(lambda: None)
        t0 = fake.now
        scan.call(lambda: None)
        scan_wait = fake.now - t0
        self.assertGreaterEqual(scan_wait, 0.8)      # 스캔 1/s 버킷 → ~0.88초
        # 감시 버킷은 따로 4/s·burst 2 — 스캔 소진과 무관하게 최소 간격만 기다린다
        fake.advance(0.2)
        t1 = fake.now
        watch.call(lambda: None)
        watch.call(lambda: None)
        watch_wait = fake.now - t1
        self.assertLess(watch_wait, 0.3)
        self.assertLessEqual(watch_wait, 0.12 + 1e-9)

    def test_split_rates_must_fit_total(self):
        with self.assertRaises(ConfigError):
            load_config(self.write_tmp_config({"api": {"rate_per_sec": 6.0,
                                                       "watch_rate_per_sec": 6.0,
                                                       "scan_rate_per_sec": 1.0}}), {})

    def write_tmp_config(self, payload: dict):
        import tempfile
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        json.dump(payload, handle)
        handle.close()
        self.addCleanup(lambda: os.unlink(handle.name))
        return handle.name

    def test_retry_on_egw00201_with_exponential_backoff_and_cooldown(self):
        fake = FakeClock()
        pacer = CallPacer(rate=100.0, burst=5, min_spacing_ms=100, cooldown_s=1.0,
                          clock=fake, sleeper=fake.sleep)
        attempts = {"n": 0}

        def flaky():
            attempts["n"] += 1
            if attempts["n"] <= 2:
                raise KisCallError("초당 한도", msg_cd="EGW00201")
            return "ok"

        result = call_with_retry(flaky, pacer, max_retries=3, cap=5.0,
                                 sleeper=fake.sleep, rand=mock.Mock(uniform=lambda a, b: 0.0))
        self.assertEqual(result, "ok")
        self.assertEqual(attempts["n"], 3)
        self.assertEqual(pacer.cooldown_events, 2)
        self.assertEqual(pacer.retry_delays, [1.0, 2.0])
        self.assertGreaterEqual(fake.now, 3.0 - 1e-9)   # 백오프 1+2초(쿨다운 1초는 그 안에 흡수)

    def test_retry_exhausted_raises(self):
        fake = FakeClock()
        pacer = CallPacer(rate=100.0, burst=5, min_spacing_ms=100, cooldown_s=1.0,
                          clock=fake, sleeper=fake.sleep)
        attempts = {"n": 0}

        def always():
            attempts["n"] += 1
            raise KisCallError("429", http_status=429)

        with self.assertRaises(KisCallError):
            call_with_retry(always, pacer, max_retries=2, cap=5.0, sleeper=fake.sleep,
                            rand=mock.Mock(uniform=lambda a, b: 0.0))
        self.assertEqual(attempts["n"], 3)      # 최초 1 + 재시도 2
        self.assertEqual(pacer.retry_delays, [1.0, 2.0])

    def test_non_retryable_error_not_retried(self):
        fake = FakeClock()
        pacer = CallPacer(rate=100.0, burst=5, min_spacing_ms=100, clock=fake, sleeper=fake.sleep)
        attempts = {"n": 0}

        def bad():
            attempts["n"] += 1
            raise QuoteFailed("그냥 오류")

        with self.assertRaises(QuoteFailed):
            call_with_retry(bad, pacer, max_retries=3, sleeper=fake.sleep)
        self.assertEqual(attempts["n"], 1)
        self.assertEqual(pacer.cooldown_events, 0)

    def test_token_expired_is_not_retried_by_backoff(self):
        fake = FakeClock()
        pacer = CallPacer(rate=100.0, burst=5, min_spacing_ms=100, clock=fake, sleeper=fake.sleep)
        attempts = {"n": 0}

        def expired():
            attempts["n"] += 1
            raise KisCallError("토큰 만료", msg_cd="EGW00123")

        with self.assertRaises(KisCallError) as ctx:
            call_with_retry(expired, pacer, max_retries=3, sleeper=fake.sleep)
        self.assertEqual(attempts["n"], 1)
        self.assertEqual(scanner.classify_error(ctx.exception), "token")

    def test_backoff_cap(self):
        self.assertLessEqual(backoff_delay(10, cap=5.0, rand=mock.Mock(uniform=lambda a, b: 0.25)), 5.0)
        self.assertEqual(backoff_delay(0, cap=5.0, rand=mock.Mock(uniform=lambda a, b: 0.0)), 1.0)
        self.assertEqual(backoff_delay(3, cap=5.0, rand=mock.Mock(uniform=lambda a, b: 0.0)), 5.0)

    def test_cooldown_file_shared_across_pacers(self):
        fake = FakeClock()
        cooldown_file = self._tmp_path("cooldown.json")
        pacer_a = CallPacer(rate=100.0, burst=5, min_spacing_ms=100, cooldown_s=2.0,
                            cooldown_file=cooldown_file, clock=fake, sleeper=fake.sleep)
        pacer_b = CallPacer(rate=100.0, burst=5, min_spacing_ms=100, cooldown_s=2.0,
                            cooldown_file=cooldown_file, clock=fake, sleeper=fake.sleep)
        pacer_a.note_rate_limited()
        t0 = fake.now
        pacer_b.call(lambda: None)
        self.assertGreaterEqual(fake.now - t0, 2.0 - 1e-9)

    def _tmp_path(self, name: str) -> Path:
        import tempfile
        directory = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(directory, ignore_errors=True))
        return Path(directory) / name

    def test_paced_transport_waits_for_bucket(self):
        fake = FakeClock()
        pacer = CallPacer(rate=1.0, burst=1, min_spacing_ms=100, clock=fake, sleeper=fake.sleep)
        calls = []
        paced = PacedTransport(lambda *a, **k: calls.append(a) or "ok", pacer)
        paced("base", "/p", "TR", {}, None)
        t0 = fake.now
        paced("base", "/p", "TR", {}, None)
        self.assertGreaterEqual(fake.now - t0, 0.9)     # 1/s 버킷 → ~1초
        self.assertEqual(len(calls), 2)


# ---------------------------------------------------------------- 8. 스캐너 사이클(fixture)
class FixtureCycleTest(TempCase):
    def setUp(self):
        super().setUp()
        self.cfg = scanner_cfg(self.tmp)
        self.fixture = load_fixture(FIXTURE)
        self.moment = datetime(2026, 12, 23, 9, 5, tzinfo=clock.KST)

    def _run(self, fixture: dict | None = None, moment: datetime | None = None,
             cfg=None) -> ScanCycleResult:
        provider = FixtureProvider(self.fixture if fixture is None else fixture)
        at = moment or self.moment
        obj = Scanner(cfg or self.cfg, provider, clock_fn=lambda: at)
        return obj.run_cycle(day=DAY, hhmm=at.hour * 100 + at.minute)

    def test_fixture_cycle_filters_and_watchlist(self):
        result = self._run()
        self.assertEqual(result.api_error, "")
        self.assertEqual(result.rows_by_source, {"value_rank:0000": 11, "fluctuation:0000": 5})
        self.assertEqual(result.s0_passed, 5)
        self.assertEqual(result.s1_passed, 3)
        self.assertEqual(result.watch_symbols, ["234560", "345670", "123450"])
        self.assertEqual(result.calls, 12)      # 순위 2 + 일봉 5 + 현재가 5
        for reason in ("S0_EXCLUDE_NAME", "S0_EXCLUDE_CODE", "S0_PRICE", "S0_CHANGE_HIGH",
                       "S0_TURNOVER", "F5", "C8"):
            self.assertIn(reason, result.dropped)
        path = self.cfg.watchlist_path(DAY)
        self.assertTrue(path.exists())
        listing = load_watchlist(path, day=DAY, producer=WATCHLIST_PRODUCER,
                                 now=self.moment, ttl_min=60)
        self.assertTrue(listing.valid)
        self.assertEqual(listing.symbols, ("234560", "345670", "123450"))
        self.assertTrue((self.cfg.scanner_cache_path / f"scan-{DAY}.jsonl").exists())
        self.assertTrue(self.cfg.candidates_path(DAY).exists())

    def test_daily_cache_second_cycle_makes_no_daily_call(self):
        first = self._run()
        self.assertEqual(first.calls, 12)
        second = self._run()
        self.assertEqual(second.calls, 7)       # 순위 2 + 현재가 5 (일봉 캐시 0콜)
        self.assertEqual(second.watch_symbols, ["234560", "345670", "123450"])
        log_lines = (self.cfg.scanner_cache_path / f"scan-{DAY}.jsonl").read_text(
            encoding="utf-8").strip().splitlines()
        self.assertEqual(len(log_lines), 2)

    def test_hysteresis_keeps_previous_watch_symbols_within_ttl(self):
        self._run()
        empty = {"rank": {}, "quotes": {}, "daily": {}}
        later = self._run(empty, moment=datetime(2026, 12, 23, 9, 15, tzinfo=clock.KST))
        self.assertEqual(later.s0_passed, 0)
        self.assertEqual(later.watch_symbols, ["234560", "345670", "123450"])
        expired = self._run(empty, moment=datetime(2026, 12, 23, 9, 30, tzinfo=clock.KST))
        self.assertEqual(expired.watch_symbols, [])

    def test_top_n_early_stop_limits_s1_calls(self):
        """top_n 통과분이 차면 더 조회하지 않는다 — VI·스프레드 탈락분(2) 뒤 통과 2로 조기 종료."""
        self.cfg.universe.scanner.top_n = 2
        result = self._run()
        self.assertEqual(result.s1_evaluated, 4)       # 통과 2 + 탈락 2(VI, C8)
        self.assertEqual(result.s1_passed, 2)
        self.assertEqual(result.watch_symbols, ["234560", "345670"])
        self.assertEqual(result.calls, 2 + 4 + 4)      # 순위 2 + 일봉 4 + 현재가 4 = 10

    def test_api_error_keeps_previous_watchlist_and_classifies(self):
        self._run()
        before = self.cfg.watchlist_path(DAY).read_text(encoding="utf-8")

        class FailingProvider(FixtureProvider):
            def rank(self, request):
                raise KisCallError("초당 한도", msg_cd="EGW00201")

        obj = Scanner(self.cfg, FailingProvider({}), clock_fn=lambda: self.moment)
        result = obj.run_cycle(day=DAY, hhmm=908)
        self.assertEqual(result.api_error_kind, "rate_limit")
        self.assertIn("EGW00201", result.api_error)
        self.assertEqual(result.watch_symbols, [])
        self.assertEqual(self.cfg.watchlist_path(DAY).read_text(encoding="utf-8"), before)

    def test_token_error_classified(self):
        class TokenProvider(FixtureProvider):
            def rank(self, request):
                raise KisCallError("토큰 만료", msg_cd="EGW00123")

        obj = Scanner(self.cfg, TokenProvider({}), clock_fn=lambda: self.moment)
        result = obj.run_cycle(day=DAY, hhmm=905)
        self.assertEqual(result.api_error_kind, "token")


class KisProviderRetryTest(TempCase):
    """KisScannerProvider — EGW00201 백오프 재시도는 스캔 버킷(2/s)을 쓴다."""

    class StubFeed:
        def __init__(self, responses):
            self.responses = list(responses)
            self.calls = 0

        def rank_volume(self, params):
            self.calls += 1
            return self.responses.pop(0)

        def rank_fluctuation(self, params):
            self.calls += 1
            return self.responses.pop(0)

        def quote(self, symbol):
            raise QuoteFailed("not used")

        def daily_bars(self, symbol, start, end):
            raise QuoteFailed("not used")

    def test_quote_counts_each_call_and_retries_only_book(self):
        for retry in (False, True):
            with self.subTest(retry=retry):
                calls = []
                book_tr = "FHKST01010200"

                def transport(_base, _path, tr, _params, _body):
                    calls.append(tr)
                    if tr == feed_rest.TR_PRICE:
                        return KIS_LIVE["price"]
                    if retry and calls.count(book_tr) == 1:
                        return {"rt_cd": "1", "msg_cd": "EGW00201"}
                    return KIS_LIVE["book"]

                fake = FakeClock()
                _watch, scan = make_pacers(self.cfg.api, clock=fake, sleeper=fake.sleep)
                with mock.patch.object(scan, "wait", wraps=scan.wait) as wait:
                    provider = KisScannerProvider(self.cfg, feed_rest.RestFeed(self.cfg, transport),
                                                  pacer=scan, sleeper=fake.sleep,
                                                  rand=mock.Mock(uniform=lambda a, b: 0.0))
                    provider.quote("468530")
                self.assertEqual(calls, [feed_rest.TR_PRICE] + [book_tr] * (1 + retry))
                self.assertEqual(provider.calls, len(calls))
                self.assertEqual(wait.call_count, len(calls))
                self.assertEqual(len(scan.retry_delays), int(retry))

    def test_rate_limited_then_success(self):
        cfg = scanner_cfg(self.tmp)
        fake = FakeClock()
        _watch, scan = make_pacers(cfg.api, clock=fake, sleeper=fake.sleep)
        ok_env = {"rt_cd": "0", "output": []}
        feed = self.StubFeed([{"rt_cd": "1", "msg_cd": "EGW00201", "msg1": "초당"},
                              {"rt_cd": "1", "msg_cd": "EGW00201", "msg1": "초당"}, ok_env])
        provider = KisScannerProvider(cfg, feed, pacer=scan, sleeper=fake.sleep,
                                      rand=mock.Mock(uniform=lambda a, b: 0.0))
        request = {"source": "value_rank", "market": "0000", "params": {}}
        self.assertEqual(provider.rank(request), ok_env)
        self.assertEqual(provider.calls, 3)
        self.assertEqual(scan.retry_delays, [1.0, 2.0])

    def test_rate_limit_exhausted_raises(self):
        cfg = scanner_cfg(self.tmp)
        fake = FakeClock()
        _watch, scan = make_pacers(cfg.api, clock=fake, sleeper=fake.sleep)
        feed = self.StubFeed([{"rt_cd": "1", "msg_cd": "EGW00201", "msg1": "초당"}] * 4)
        provider = KisScannerProvider(cfg, feed, pacer=scan, sleeper=fake.sleep,
                                      rand=mock.Mock(uniform=lambda a, b: 0.0))
        with self.assertRaises(KisCallError) as ctx:
            provider.rank({"source": "value_rank", "market": "0000", "params": {}})
        self.assertEqual(ctx.exception.msg_cd, "EGW00201")
        self.assertEqual(provider.calls, 4)     # 최초 1 + 재시도 3


class WatchIncrementalTest(TempCase):
    """스캐너 감시 피드 — 하루 치 재페이지 대신 증분 1콜 + 주기 내 메모(무극이 §1.3(3))."""

    class StubRest:
        def __init__(self):
            from intraday.bars1m import Bar
            self.Bar = Bar
            self.paged = 0
            self.since = 0
            self.daily = 0
            self.last_after = None

        def minute_bars_paged(self, symbol, **kwargs):
            self.paged += 1
            return [self.Bar(hhmm=h, open=1, high=1, low=1, close=1, volume=1)
                    for h in (930, 931)]

        def minute_bars_since(self, symbol, after_hhmm=0, **kwargs):
            self.since += 1
            self.last_after = after_hhmm
            return [self.Bar(hhmm=932, open=1, high=1, low=1, close=1, volume=1)]

        def daily_bars(self, symbol, start, end):
            self.daily += 1
            return make_daily(5, end=date.today().isoformat())

    @mock.patch("intraday.watch.now_kst", return_value=datetime(2026, 12, 29, 10, tzinfo=clock.KST))
    def test_minute_cache_and_incremental_since(self, _now):
        from intraday.watch import KisShadowFeed
        cfg = scanner_cfg(self.tmp)
        rest = self.StubRest()
        feed = KisShadowFeed(cfg=cfg, feed=rest)
        feed.begin_cycle()
        first = feed.minute_bars("468530")
        second = feed.minute_bars("468530")       # 같은 주기 두 번째 호출 → 메모(0콜)
        self.assertEqual([b.hhmm for b in first], [930, 931])
        self.assertEqual([b.hhmm for b in second], [930, 931])
        self.assertEqual((rest.paged, rest.since), (1, 0))
        feed.begin_cycle()
        third = feed.minute_bars("468530")        # 다음 주기 → 마지막 봉 이후만 증분 1콜
        self.assertEqual([b.hhmm for b in third], [930, 931, 932])
        self.assertEqual((rest.paged, rest.since), (1, 1))
        self.assertEqual(rest.last_after, 931)

    def test_minute_requests_follow_clock_and_refresh_forming_bar(self):
        from intraday.watch import KisShadowFeed

        for scanner_mode in (False, True):
            with self.subTest(scanner_mode=scanner_mode):
                requests = []
                forming = ""
                template = KIS_LIVE["minute"]["output2"][0]
                start = datetime(2026, 12, 29, 9, tzinfo=clock.KST)

                def transport(_base, _path, tr, params, _body):
                    self.assertEqual(tr, feed_rest.TR_MINUTE)
                    hour = params["FID_INPUT_HOUR_1"]
                    requests.append(hour)
                    if hour == "153000":
                        return KIS_LIVE["minute"]
                    cursor = start.replace(hour=int(hour[:2]), minute=int(hour[2:4]))
                    rows = []
                    for offset in range(1, -29, -1):
                        moment = cursor + timedelta(minutes=offset)
                        if moment < start:
                            break
                        stamp = moment.strftime("%H%M") + "00"
                        rows.append({**template, "stck_cntg_hour": stamp,
                                     "cntg_vol": "10" if stamp == forming else "100"})
                    return {**KIS_LIVE["minute"], "output2": rows}

                cfg = scanner_cfg(self.tmp) if scanner_mode else self.cfg
                feed = KisShadowFeed(cfg, feed_rest.RestFeed(self.cfg, transport))
                with mock.patch("intraday.watch.now_kst") as now:
                    for hour, minute, count in ((9, 1, 2), (9, 5, 6), (10, 0, 61)):
                        now.return_value = start.replace(hour=hour, minute=minute, second=2)
                        forming = now.return_value.strftime("%H%M") + "00"
                        feed.begin_cycle()
                        first_request = len(requests)
                        bars = feed.minute_bars("468530")
                        self.assertEqual(requests[first_request], now.return_value.strftime("%H%M%S"))
                        self.assertEqual(len(bars), count)
                        self.assertEqual((bars[-1].hhmm, bars[-1].volume), (hour * 100 + minute, 10))
                        self.assertTrue(all(bar.cum_volume == 0 for bar in bars))
                        if minute != 1:
                            self.assertEqual(next(bar.volume for bar in bars if bar.hhmm == 901), 100)
                        if scanner_mode:
                            self.assertEqual(feed._minute_last["468530"], bars[-2].hhmm)
                    now.return_value = start - timedelta(seconds=1)
                    requests.clear()
                    self.assertEqual(feed.minute_bars("468530"), [])
                    self.assertEqual(requests, [])

    def test_scanner_daily_cache_in_watch_feed(self):
        from intraday.watch import KisShadowFeed
        cfg = scanner_cfg(self.tmp)
        rest = self.StubRest()
        feed = KisShadowFeed(cfg=cfg, feed=rest)
        rows1 = feed.daily_rows("468530")
        rows2 = feed.daily_rows("468530")
        self.assertEqual(len(rows1), 5)
        self.assertEqual(len(rows2), 5)
        self.assertEqual(rest.daily, 1)            # 1일 1캐시

    @mock.patch("intraday.watch.now_kst", return_value=datetime(2026, 12, 29, 10, tzinfo=clock.KST))
    def test_static_mode_still_uses_paged(self, _now):
        from intraday.watch import KisShadowFeed
        cfg = make_config(self.tmp)                # static
        rest = self.StubRest()
        feed = KisShadowFeed(cfg=cfg, feed=rest)
        feed.minute_bars("468530")
        feed.minute_bars("468530")
        self.assertEqual((rest.paged, rest.since), (2, 0))   # 기존 동작 불변


# ---------------------------------------------------------------- 9. 토큰 만료 훅 (P0 #4)
class TokenReloadTest(TempCase):
    def test_egw00123_reloads_token_and_retries_once(self):
        responses = [{"rt_cd": "1", "msg_cd": "EGW00123", "msg1": "토큰 만료"},
                     {"rt_cd": "0", "output": {"stck_prpr": "12000"}}]

        class Opener:
            def __init__(self):
                self.requests = []

            def __call__(self, request, timeout=None):
                self.requests.append(request)
                payload = json.dumps(responses.pop(0)).encode()
                return FakeResponse(payload)

        tokens = iter(["new-token"])
        reloads = []

        def reloader():
            value = next(tokens, "")
            reloads.append(value)
            return value

        opener = Opener()
        transport = feed_rest.ReadOnlyTransport(access_token="old-token", opener=opener,
                                                token_reloader=reloader, max_token_reloads=2)
        data = transport(feed_rest.BASE_URL_LIVE, feed_rest.PATH_PRICE, feed_rest.TR_PRICE,
                         {"FID_INPUT_ISCD": "468530"}, None)
        self.assertEqual(data["rt_cd"], "0")
        self.assertEqual(transport.token_reloads, 1)
        self.assertEqual(transport.access_token, "new-token")
        self.assertEqual(len(opener.requests), 2)
        self.assertEqual(opener.requests[1].headers.get("Authorization"), "Bearer new-token")

    def test_http_401_reloads_then_fails_with_token_error(self):
        import urllib.error

        calls = {"n": 0}

        class Opener:
            def __call__(self, request, timeout=None):
                calls["n"] += 1
                raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, None)

        transport = feed_rest.ReadOnlyTransport(access_token="old", opener=Opener(),
                                                token_reloader=lambda: "", max_token_reloads=2)
        with self.assertRaises(KisCallError) as ctx:
            transport(feed_rest.BASE_URL_LIVE, feed_rest.PATH_PRICE, feed_rest.TR_PRICE, {}, None)
        self.assertEqual(ctx.exception.msg_cd, "EGW00123")
        self.assertEqual(ctx.exception.http_status, 401)
        self.assertEqual(scanner.classify_error(ctx.exception), "token")
        self.assertEqual(calls["n"], 1)

    def test_expiring_token_check_triggers_precall_reload(self):
        class Opener:
            def __init__(self):
                self.requests = []

            def __call__(self, request, timeout=None):
                self.requests.append(request)
                return FakeResponse(json.dumps({"rt_cd": "0", "output": {}}).encode())

        opener = Opener()
        transport = feed_rest.ReadOnlyTransport(
            access_token="old", opener=opener,
            token_reloader=lambda: "fresh", token_check=lambda: True, max_token_reloads=2)
        transport(feed_rest.BASE_URL_LIVE, feed_rest.PATH_PRICE, feed_rest.TR_PRICE, {}, None)
        self.assertEqual(opener.requests[0].headers.get("Authorization"), "Bearer fresh")

    def test_scan_feed_uses_live_domain_read_only(self):
        """순위 API 모의 미지원 → 스캔 피드는 cfg.env 가 paper 여도 실전 도메인 GET 만."""
        cfg = scanner_cfg(self.tmp)
        self.assertEqual(cfg.env, "paper")
        feed_default = feed_rest.build_feed(cfg, environ={"KIS_ACCESS_TOKEN": "t"},
                                            opener=FakeOpener({"rt_cd": "0"}))
        self.assertEqual(feed_default.base_url, feed_rest.BASE_URL_PAPER)
        feed_scan = feed_rest.build_feed(cfg, environ={"KIS_ACCESS_TOKEN": "t"},
                                         opener=FakeOpener({"rt_cd": "0"}),
                                         live_domain=True)
        self.assertEqual(feed_scan.base_url, feed_rest.BASE_URL_LIVE)

    def test_token_cache_needs_refresh(self):
        cache = self.tmp / "token_cache.json"
        cache.write_text(json.dumps({"access_token": "abc", "expires_at": 1000}), encoding="utf-8")
        self.assertTrue(feed_rest.token_cache_needs_refresh(self.tmp, now=500))   # 500s 남음 < 600
        self.assertFalse(feed_rest.token_cache_needs_refresh(self.tmp, now=100))
        self.assertEqual(feed_rest.token_cache_expires_at(self.tmp), 1000.0)

    def test_build_feed_wires_token_reloader_for_scanner(self):
        cfg = scanner_cfg(self.tmp)
        import time as _time
        cache = cfg.swing_state_path / "token_cache.json"
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"access_token": "first",
                                     "expires_at": _time.time() + 3600}), encoding="utf-8")
        feed = feed_rest.build_feed(cfg, environ={},
                                    opener=FakeOpener({"rt_cd": "0", "output": {}}))
        self.assertEqual(feed.transport.access_token, "first")
        cache.write_text(json.dumps({"access_token": "second",
                                     "expires_at": _time.time() + 3600}), encoding="utf-8")
        self.assertTrue(feed.transport._reload_token(allowed=1))
        self.assertEqual(feed.transport.access_token, "second")


# ---------------------------------------------------------------- 10. 동시 실행 잠금 (P0 #5)
class RunLockTest(TempCase):
    def test_lock_blocks_second_holder_and_releases(self):
        store = Store(self.cfg.state_path).ensure()
        with store.run_lock("static", note="watch"):
            with self.assertRaises(DuplicateBlocked) as ctx:
                with store.run_lock("scanner", note="watch"):
                    pass
            self.assertEqual(ctx.exception.code, 12)
            self.assertIn("동시 실행 잠금", ctx.exception.message)
            self.assertIn(f"PID {os.getpid()} · 모드 static", ctx.exception.message)
            status = store.run_lock_status()
            self.assertEqual(status["pid"], os.getpid())
            self.assertEqual(status["mode"], "static")
        with store.run_lock("scanner", note="watch") as payload:
            self.assertEqual(payload["mode"], "scanner")

    def test_lock_status_visible_and_blocking_from_other_process(self):
        store = Store(self.cfg.state_path).ensure()
        code = ("import json, sys\n"
                "from intraday.errors import DuplicateBlocked\n"
                "from intraday.state import Store\n"
                "store = Store(sys.argv[1])\n"
                "status = store.run_lock_status()\n"
                "try:\n"
                "    with store.run_lock('scanner'):\n"
                "        blocked = False\n"
                "except DuplicateBlocked:\n"
                "    blocked = True\n"
                "print(json.dumps([blocked, status.get('pid'), status.get('mode')]))\n")

        def probe():
            done = subprocess.run([sys.executable, "-c", code, str(self.cfg.state_path)],
                                  cwd=TRACK, capture_output=True, text=True, timeout=30)
            self.assertEqual(done.returncode, 0, done.stderr)
            return json.loads(done.stdout)

        with store.run_lock("static", note="watch"):
            self.assertEqual(probe(), [True, os.getpid(), "static"])
        self.assertFalse(probe()[0])

    def test_lock_status_reads_old_format_and_ignores_corrupt(self):
        store = Store(self.cfg.state_path).ensure()
        self.assertEqual(store.run_lock_status(), {})
        store.run_lock_path.write_text('{"pid": 7, "mode": "static"}', encoding="utf-8")
        self.assertEqual(store.run_lock_status(), {"pid": 7, "mode": "static"})
        for raw in (b"", b"{bad", b"\xff\xfe", b"[1]"):
            store.run_lock_path.write_bytes(raw)
            self.assertEqual(store.run_lock_status(), {})

    def test_separate_state_dirs_do_not_conflict(self):
        a = Store(self.tmp / "state-a").ensure()
        b = Store(self.tmp / "state-b").ensure()
        with a.run_lock("static"):
            with b.run_lock("scanner"):
                pass

    def test_watch_cli_blocked_when_lock_held(self):
        cfg_path = self.tmp / "config.json"
        shutil.copy(EXAMPLE, cfg_path)
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        raw["swing_state_dir"] = "swing-state"
        raw["shared_lock_dir"] = "state"
        raw["universe"]["mode"] = "scanner"
        cfg_path.write_text(json.dumps(raw), encoding="utf-8")
        store = Store(self.tmp / "state").ensure()
        with store.run_lock("static", note="test"):
            with mock.patch.dict(os.environ, {}, clear=False):
                code = runner.main(["--config", str(cfg_path), "watch", "--once",
                                    "--source", "shadow"])
        self.assertEqual(code, 12)

    def test_scan_can_run_while_watch_lock_held_but_not_twice(self):
        cfg = scanner_cfg(self.tmp)
        shutil.copytree(TRACK / "sample", self.tmp / "sample", dirs_exist_ok=True)
        cfg_path = self.tmp / "config.json"
        raw = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        raw["swing_state_dir"] = "swing-state"
        raw["shared_lock_dir"] = "state"
        raw["universe"]["mode"] = "scanner"
        cfg_path.write_text(json.dumps(raw), encoding="utf-8")
        watch_store = Store(self.tmp / "state").ensure()
        scan_store = Store(self.tmp / "state" / "scanner").ensure()
        with watch_store.run_lock("scanner", note="watch"):
            with mock.patch.dict(os.environ, {}, clear=False):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = runner.main(["--config", str(cfg_path), "scan", "--once",
                                        "--source", "fixture", "--date", DAY, "--hhmm", "905"])
                self.assertEqual(code, 0, buf.getvalue())
            with scan_store.run_lock("scan-cache", note="test"):
                with mock.patch.dict(os.environ, {}, clear=False):
                    code = runner.main(["--config", str(cfg_path), "scan", "--once",
                                        "--source", "fixture", "--date", DAY, "--hhmm", "905"])
                self.assertEqual(code, 12)


# ---------------------------------------------------------------- 11. CLI·안전선
class ScanCliTest(TempCase):
    def setUp(self):
        super().setUp()
        self.config_path = self.tmp / "config.json"
        raw = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        raw["swing_state_dir"] = "swing-state"
        raw["shared_lock_dir"] = "state"
        raw["universe"]["mode"] = "scanner"
        self.config_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        shutil.copytree(TRACK / "sample", self.tmp / "sample", dirs_exist_ok=True)

    def _main(self, *args, env=None):
        buf = io.StringIO()
        with mock.patch.dict(os.environ, env or {}, clear=False):
            with contextlib.redirect_stdout(buf):
                code = runner.main(["--config", str(self.config_path), *args])
        return code, buf.getvalue()

    def test_scan_once_fixture(self):
        code, out = self._main("scan", "--once", "--source", "fixture",
                               "--date", DAY, "--hhmm", "905")
        self.assertEqual(code, 0, out)
        self.assertIn("감시목록(3)", out)
        self.assertTrue((self.tmp / "state" / "scanner" / f"watch-{DAY}.json").exists())

    def test_scan_live_refused_with_9(self):
        code, _ = self._main("--live", "scan", "--once", "--source", "fixture")
        self.assertEqual(code, 9)

    def test_scan_dry_run_false_refused_with_9(self):
        code, _ = self._main("scan", "--once", "--source", "fixture", env={"DRY_RUN": "false"})
        self.assertEqual(code, 9)

    def test_scan_kis_without_token_fails_closed_14(self):
        code, _ = self._main("scan", "--once", "--source", "kis",
                             env={"KIS_ACCESS_TOKEN": ""})
        self.assertEqual(code, 14)

    def test_scan_missing_fixture_returns_2(self):
        code, out = self._main("scan", "--once", "--source", "fixture",
                               "--fixture", str(self.tmp / "nope.json"))
        self.assertEqual(code, 2)
        self.assertIn("fixture", out)

    def test_watch_universe_flag_parses(self):
        parser = runner.build_parser()
        args = parser.parse_args(["watch", "--once", "--universe", "scanner"])
        self.assertEqual(args.universe, "scanner")

    def test_doctor_runs_in_scanner_mode(self):
        code, out = self._main("doctor")
        self.assertEqual(code, 0, out)
        self.assertIn("유니버스 모드: scanner", out)
        self.assertIn("스캐너:", out)

    def test_example_static_scan_prints_notice(self):
        shutil.copy(EXAMPLE, self.config_path)
        code, out = self._main("scan", "--once", "--source", "fixture",
                               "--date", DAY, "--hhmm", "905")
        self.assertEqual(code, 0, out)
        self.assertIn("universe.mode=static", out)


class ScannerSafetyTest(TempCase):
    def test_hard_caps_unchanged(self):
        self.assertEqual(HARD_CAP_PER_SYMBOL_KRW, 400_000)
        self.assertEqual(HARD_CAP_TOTAL_KRW, 800_000)
        cfg = load_config(EXAMPLE, {})
        self.assertEqual(cfg.effective_per_symbol_cap, 400_000)
        self.assertEqual(cfg.effective_total_cap, 800_000)
        self.assertTrue(cfg.dry_run)
        self.assertFalse(cfg.allow_live)

    def test_scan_module_has_no_order_tokens(self):
        text = (TRACK / "intraday" / "scanner.py").read_text(encoding="utf-8")
        for token in ("TTTC0802U", "TTTC0801U", "VTTC0802U", "VTTC0801U", "order-cash",
                      "place_order", "method=\"POST\""):
            self.assertNotIn(token, text)
        ratelimit_text = (TRACK / "intraday" / "ratelimit.py").read_text(encoding="utf-8")
        for token in ("TTTC0802U", "order-cash", "place_order"):
            self.assertNotIn(token, ratelimit_text)

    def test_scanner_mode_caps_unchanged(self):
        cfg = load_config(None, {})
        cfg.universe.mode = "scanner"
        self.assertEqual(cfg.effective_per_symbol_cap, 400_000)
        self.assertEqual(cfg.effective_total_cap, 800_000)
        self.assertTrue(cfg.dry_run)


if __name__ == "__main__":
    unittest.main()
