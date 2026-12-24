"""설정 로딩·하드캡·2중 잠금 테스트."""
from __future__ import annotations

import json
import unittest

from _support import TempCase, make_config

from intraday import config as config_mod
from intraday.config import ConfigError, HARD_CAP_PER_SYMBOL_KRW, HARD_CAP_TOTAL_KRW


class DefaultsTest(unittest.TestCase):
    def test_defaults_match_design(self):
        cfg = config_mod.load_config(None, {})
        self.assertEqual(cfg.effective_per_symbol_cap, 400_000)
        self.assertEqual(cfg.effective_total_cap, 800_000)
        self.assertEqual(cfg.entry.rvol_min, 3.0)
        self.assertEqual(cfg.entry.rvol_min_open, 5.0)
        self.assertEqual(cfg.entry.max_change_pct, 10.0)
        self.assertEqual(cfg.entry.pullback_min_pct, 0.8)
        self.assertEqual(cfg.exit.stop_pct, 1.2)
        self.assertEqual(cfg.exit.tp1_pct, 1.8)
        self.assertEqual(cfg.exit.trail_start_pct, 2.5)
        self.assertEqual(cfg.exit.trail_gap_pct, 0.8)
        self.assertEqual(cfg.exit.momentum_timeout_min, 20)
        self.assertEqual(cfg.exit.flat_start, "15:15")
        self.assertEqual(cfg.exit.flat_end, "15:20")
        self.assertEqual(cfg.limits.max_entries_per_day, 3)
        self.assertEqual(cfg.limits.max_per_symbol, 2)
        self.assertEqual(cfg.limits.max_consecutive_stops, 2)
        self.assertEqual(cfg.limits.max_daily_loss_pct, 2.0)
        self.assertEqual(cfg.orders.ord_dvsn, "00")
        self.assertEqual(cfg.costs.tax_pct, 0.20)

    def test_daily_loss_limit_is_two_percent_of_total_cap(self):
        cfg = config_mod.load_config(None, {})
        self.assertEqual(cfg.daily_loss_limit_krw, 16_000.0)

    def test_shadow_defaults(self):
        cfg = config_mod.load_config(None, {})
        self.assertTrue(cfg.dry_run)
        self.assertFalse(cfg.allow_live)
        self.assertFalse(cfg.is_live())
        self.assertEqual(cfg.symbols, ("468530", "445680"))

    def test_example_config_matches_defaults(self):
        path = config_mod.Path(__file__).resolve().parent.parent / "config.example.json"
        with path.open(encoding="utf-8") as handle:
            raw = json.load(handle)
        cfg = config_mod.load_config(path, {})
        self.assertEqual(cfg.effective_per_symbol_cap, 400_000)
        self.assertEqual(cfg.effective_total_cap, 800_000)
        self.assertEqual(cfg.entry.rvol_min, raw["entry"]["rvol_min"])
        self.assertEqual(cfg.exit.stop_pct, raw["exit"]["stop_pct"])
        self.assertEqual(cfg.limits.max_entries_per_day, raw["limits"]["max_entries_per_day"])
        self.assertEqual(cfg.costs.tax_pct, raw["costs"]["tax_pct"])


class HardCapTest(TempCase):
    def _load(self, payload: dict):
        path = self.write("c.json", json.dumps(payload))
        return config_mod.load_config(path, {})

    def test_per_symbol_cap_above_hard_cap_rejected(self):
        with self.assertRaises(ConfigError) as ctx:
            self._load({"max_per_symbol_krw": HARD_CAP_PER_SYMBOL_KRW + 1})
        self.assertIn("하드캡", str(ctx.exception))

    def test_total_cap_above_hard_cap_rejected(self):
        with self.assertRaises(ConfigError):
            self._load({"max_total_krw": HARD_CAP_TOTAL_KRW + 1})

    def test_cap_below_minimum_rejected(self):
        with self.assertRaises(ConfigError):
            self._load({"max_total_krw": 10_000})

    def test_cap_can_be_lowered(self):
        cfg = self._load({"max_total_krw": 400_000})
        self.assertEqual(cfg.effective_total_cap, 400_000)
        self.assertEqual(cfg.daily_loss_limit_krw, 8_000.0)

    def test_env_caps(self):
        cfg = config_mod.load_config(None, {"MAX_TOTAL_KRW": "400000"})
        self.assertEqual(cfg.effective_total_cap, 400_000)
        with self.assertRaises(ConfigError):
            config_mod.load_config(None, {"MAX_PER_SYMBOL_KRW": "900000"})


class LockTest(TempCase):
    def test_file_cannot_open_dry_run(self):
        path = self.write("c.json", json.dumps({"dry_run": False}))
        with self.assertRaises(ConfigError) as ctx:
            config_mod.load_config(path, {})
        self.assertIn("dry_run=false", str(ctx.exception))

    def test_env_can_turn_dry_run_off_but_that_is_not_live(self):
        cfg = config_mod.load_config(None, {"DRY_RUN": "false"})
        self.assertFalse(cfg.dry_run)
        self.assertFalse(cfg.is_live())          # ALLOW_LIVE 가 없으면 실전 아님
        self.assertFalse(cfg.allow_live)

    def test_all_three_needed_for_is_live_flag(self):
        cfg = config_mod.load_config(None, {"DRY_RUN": "false", "KIS_ENV": "live",
                                            "ALLOW_LIVE": "true"})
        self.assertTrue(cfg.is_live())

    def test_empty_bool_is_error(self):
        with self.assertRaises(ConfigError):
            config_mod.load_config(None, {"DRY_RUN": ""})
        with self.assertRaises(ConfigError):
            config_mod.load_config(None, {"ALLOW_LIVE": "maybe"})

    def test_allow_live_from_env_only(self):
        path = self.write("c.json", json.dumps({"allow_live": True}))
        cfg = config_mod.load_config(path, {})
        self.assertFalse(cfg.allow_live)


class ValidationTest(TempCase):
    def _load(self, payload: dict):
        path = self.write("c.json", json.dumps(payload))
        return config_mod.load_config(path, {})

    def test_unknown_key_rejected(self):
        with self.assertRaises(ConfigError) as ctx:
            self._load({"entry": {"rvol_minimum": 3}})
        self.assertIn("알 수 없는", str(ctx.exception))

    def test_percent_range_rejected(self):
        with self.assertRaises(ConfigError):
            self._load({"entry": {"pullback_min_pct": 80}})
        with self.assertRaises(ConfigError):
            self._load({"exit": {"stop_pct": 12}})
        with self.assertRaises(ConfigError):
            self._load({"chase": {"max_change_pct": 300}})

    def test_trail_before_tp1_rejected(self):
        with self.assertRaises(ConfigError):
            self._load({"exit": {"tp1_pct": 2.0, "trail_start_pct": 1.5}})

    def test_market_order_rejected(self):
        with self.assertRaises(ConfigError):
            self._load({"orders": {"ord_dvsn": "01"}})

    def test_flat_start_after_flat_end_rejected(self):
        with self.assertRaises(ConfigError):
            self._load({"exit": {"flat_start": "15:25", "flat_end": "15:20"}})

    def test_session_order_rejected(self):
        with self.assertRaises(ConfigError):
            self._load({"entry": {"session_start": "14:40", "last_entry": "14:30"}})

    def test_hhmm_normalisation(self):
        cfg = self._load({"entry": {"session_start": "0905", "last_entry": "1430"},
                          "exit": {"flat_start": "1515", "flat_end": "1520"}})
        self.assertEqual(cfg.entry.session_start, "09:05")
        self.assertEqual(cfg.exit.flat_start, "15:15")

    def test_bad_hhmm_rejected(self):
        with self.assertRaises(ConfigError):
            self._load({"exit": {"flat_start": "5pm"}})

    def test_rvol_open_below_regular_rejected(self):
        with self.assertRaises(ConfigError):
            self._load({"entry": {"rvol_min": 5.0, "rvol_min_open": 3.0}})

    def test_limits_per_symbol_above_entries_rejected(self):
        with self.assertRaises(ConfigError):
            self._load({"limits": {"max_entries_per_day": 2, "max_per_symbol": 3}})

    def test_bad_json(self):
        path = self.write("bad.json", "{not json")
        with self.assertRaises(ConfigError):
            config_mod.load_config(path, {})

    def test_missing_file_is_not_an_error_unless_strict(self):
        cfg = config_mod.load_config(self.tmp / "nope.json", {})
        self.assertTrue(cfg.dry_run)

    def test_strict_missing_file_raises(self):
        with self.assertRaises(ConfigError):
            config_mod.load_config(self.tmp / "missing.json",
                                   {"INTRADAY_CONFIG_STRICT": "1"})


class PathTest(TempCase):
    def test_relative_paths_resolve_against_base_dir(self):
        cfg = make_config(self.tmp)
        self.assertEqual(cfg.state_path, (self.tmp / "state").resolve())
        self.assertEqual(cfg.swing_state_path, (self.tmp / "swing-state").resolve())

    def test_env_overrides_swing_state_dir(self):
        cfg = config_mod.load_config(None, {"INTRADAY_SWING_STATE_DIR": "/tmp/x"})
        self.assertEqual(cfg.swing_state_dir, "/tmp/x")

    def test_env_overrides_shared_lock_dir(self):
        cfg = config_mod.load_config(None, {"INTRADAY_SHARED_LOCK_DIR": "../swing/state"})
        self.assertEqual(cfg.shared_lock_dir, "../swing/state")
        # 빈 값은 무시하고 기본값 유지
        cfg2 = config_mod.load_config(None, {"INTRADAY_SHARED_LOCK_DIR": "  "})
        self.assertEqual(cfg2.shared_lock_dir, "state")

    def test_swing_exposure_strict_default_true_and_env_cannot_weaken(self):
        cfg = config_mod.load_config(None, {})
        self.assertTrue(cfg.swing_exposure_strict)          # 기본값 True (fail-closed)
        cfg2 = config_mod.load_config(None, {"INTRADAY_SWING_EXPOSURE_STRICT": "1"})
        self.assertTrue(cfg2.swing_exposure_strict)
        # env 의 false/0 은 기본값 True 를 하향 완화하지 못한다 (단조 강화)
        for value in ("false", "0", "no", "off"):
            cfg3 = config_mod.load_config(None, {"INTRADAY_SWING_EXPOSURE_STRICT": value})
            self.assertTrue(cfg3.swing_exposure_strict, value)
        # 잘못된 값은 조용히 무시하지 않는다
        with self.assertRaises(ConfigError):
            config_mod.load_config(None, {"INTRADAY_SWING_EXPOSURE_STRICT": "maybe"})

    def test_swing_exposure_strict_from_file(self):
        path = self.tmp / "config.json"
        path.write_text(json.dumps({"swing_exposure_strict": False}), encoding="utf-8")
        cfg = config_mod.load_config(path, {})
        self.assertFalse(cfg.swing_exposure_strict)       # 명시적 파일 opt-out 만 허용
        cfg2 = config_mod.load_config(path, {"INTRADAY_SWING_EXPOSURE_STRICT": "true"})
        self.assertTrue(cfg2.swing_exposure_strict)       # env 로 강화 가능
        path.write_text(json.dumps({"swing_exposure_strict": True}), encoding="utf-8")
        cfg3 = config_mod.load_config(path, {})
        self.assertTrue(cfg3.swing_exposure_strict)
        cfg4 = config_mod.load_config(path, {"INTRADAY_SWING_EXPOSURE_STRICT": "false"})
        self.assertTrue(cfg4.swing_exposure_strict)       # env false 로 완화 불가

    def test_symbol_guard(self):
        self.assertEqual(config_mod.require_symbol("468530"), "468530")
        with self.assertRaises(ConfigError):
            config_mod.require_symbol("005930")


if __name__ == "__main__":
    unittest.main()
