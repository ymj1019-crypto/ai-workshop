"""설정·2중 잠금 판정 테스트 — 안전선의 1차 방어."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: F401  (sys.path 주입)

from protina_curiox.config import (  # noqa: E402
    Config,
    ConfigError,
    HARD_CAP_PER_SYMBOL_KRW,
    HARD_CAP_TOTAL_KRW,
    SYMBOLS,
    load_config,
)


class DefaultSafetyTest(unittest.TestCase):
    def test_defaults_are_dry_run_and_locked(self):
        cfg = load_config(None, env={})
        self.assertTrue(cfg.dry_run)
        self.assertFalse(cfg.allow_live)
        self.assertEqual(cfg.env, "paper")
        self.assertFalse(cfg.is_live())

    def test_caps_default_to_400k_and_800k(self):
        cfg = load_config(None, env={})
        self.assertEqual(cfg.max_per_symbol_krw, 400_000)
        self.assertEqual(cfg.max_total_krw, 800_000)
        self.assertEqual(cfg.effective_per_symbol_cap, HARD_CAP_PER_SYMBOL_KRW)
        self.assertEqual(cfg.effective_total_cap, HARD_CAP_TOTAL_KRW)
        self.assertEqual(cfg.cap_mode, "per_symbol")

    def test_hard_caps_are_400k_per_symbol_and_800k_total(self):
        """400만 원 슬리브의 1회 2% 리스크 규칙 → 종목당 40만·합산 80만으로 확정."""
        self.assertEqual(HARD_CAP_PER_SYMBOL_KRW, 400_000)
        self.assertEqual(HARD_CAP_TOTAL_KRW, 800_000)
        self.assertEqual(HARD_CAP_TOTAL_KRW, HARD_CAP_PER_SYMBOL_KRW * 2)

    def test_symbol_whitelist_is_five(self):
        cfg = load_config(None, env={})
        self.assertEqual(set(cfg.symbols), {"468530", "445680", "397030", "475830", "141080"})
        self.assertEqual(SYMBOLS["445680"], "큐리옥스바이오시스템즈")
        self.assertEqual(SYMBOLS["397030"], "에이프릴바이오")
        self.assertEqual(SYMBOLS["475830"], "오름테라퓨틱")
        self.assertEqual(SYMBOLS["141080"], "리가켐바이오")

    def test_three_bio_symbols_added_without_raising_caps(self):
        """코스닥 바이오 3종목 추가 — 종목당 40만·합산 80만 하드캡은 그대로(올리지 않는다)."""
        cfg = load_config(None, env={})
        self.assertEqual(HARD_CAP_PER_SYMBOL_KRW, 400_000)
        self.assertEqual(HARD_CAP_TOTAL_KRW, 800_000)
        self.assertEqual(cfg.effective_total_cap, 800_000)
        self.assertEqual(cfg.effective_per_symbol_cap, 400_000)

    def test_live_requires_all_three(self):
        cfg = load_config(None, env={"KIS_ENV": "live", "DRY_RUN": "false"})
        self.assertFalse(cfg.is_live(), "ALLOW_LIVE 없이 실전이 열리면 안 된다")
        cfg = load_config(None, env={"KIS_ENV": "live", "DRY_RUN": "false", "ALLOW_LIVE": "true"})
        self.assertTrue(cfg.is_live())
        cfg = load_config(None, env={"KIS_ENV": "live", "ALLOW_LIVE": "true"})
        self.assertFalse(cfg.is_live(), "DRY_RUN 이 켜져 있으면 실전이 아니다")

    def test_allow_live_cannot_come_from_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"allow_live": True, "env": "live"}), encoding="utf-8")
            cfg = load_config(path, env={})
        self.assertFalse(cfg.allow_live)
        self.assertEqual(cfg.env, "paper")


class CapTest(unittest.TestCase):
    def test_cap_above_hard_cap_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"max_per_symbol_krw": 500_000}), encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(path, env={})

    def test_daily_cap_above_hard_cap_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"max_total_krw": 800_001}), encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(path, env={})

    def test_env_can_only_lower_caps(self):
        cfg = load_config(None, env={"MAX_PER_SYMBOL_KRW": "300000", "MAX_TOTAL_KRW": "600000"})
        self.assertEqual(cfg.max_per_symbol_krw, 300_000)
        self.assertEqual(cfg.max_total_krw, 600_000)
        self.assertEqual(cfg.cap_mode, "per_symbol")
        binding = load_config(None, env={"MAX_PER_SYMBOL_KRW": "400000",
                                         "MAX_TOTAL_KRW": "300000"})
        self.assertEqual(binding.cap_mode, "total_binding")
        with self.assertRaises(ConfigError):
            load_config(None, env={"MAX_PER_SYMBOL_KRW": "400001"})
        with self.assertRaises(ConfigError):
            load_config(None, env={"MAX_TOTAL_KRW": "800001"})

    def test_cap_below_minimum_is_rejected(self):
        with self.assertRaises(ConfigError):
            load_config(None, env={"MAX_PER_SYMBOL_KRW": "1000"})


class ValidationTest(unittest.TestCase):
    def test_market_order_is_forbidden(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"orders": {"ord_dvsn": "01"}}), encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(path, env={})

    def test_tranche_weights_must_sum_to_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"orders": {"tranche_weights": [0.5, 0.3]}}), encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(path, env={})

    def test_tranche_count_capped_at_three(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"orders": {"tranche_weights": [0.25, 0.25, 0.25, 0.25]}}),
                            encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(path, env={})

    def test_bad_env_name_is_rejected(self):
        with self.assertRaises(ConfigError):
            load_config(None, env={"KIS_ENV": "prod"})

    def test_stop_bounds_must_be_ordered(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"risk": {"stop_min_pct": 0.3, "stop_max_pct": 0.2}}),
                            encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(path, env={})


class ToDictTest(unittest.TestCase):
    def test_to_dict_reports_effective_limits(self):
        cfg = Config(max_per_symbol_krw=300_000, max_total_krw=500_000)
        data = cfg.to_dict()
        self.assertEqual(data["effective_per_symbol_cap"], 300_000)
        self.assertEqual(data["effective_total_cap"], 500_000)
        self.assertEqual(data["cap_mode"], "per_symbol")
        binding = Config(max_per_symbol_krw=400_000, max_total_krw=300_000)
        self.assertEqual(binding.cap_mode, "total_binding")
        self.assertFalse(data["is_live"])


if __name__ == "__main__":
    unittest.main()
