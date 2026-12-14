"""스윙 트랙(kis-protina-curiox)과의 호환 — 읽기만 하고 값이 갈라지지 않는지 확인한다."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

from _support import TempCase

from intraday import config as config_mod
from intraday.exit_rules import new_position
from intraday.sleeve import lock_key
from intraday.ticks import round_to_tick, tick_size

SWING_DIR = Path(__file__).resolve().parent.parent.parent / "kis-protina-curiox"
if str(SWING_DIR) not in sys.path:
    sys.path.insert(0, str(SWING_DIR))


class TickParityTest(unittest.TestCase):
    def test_same_tick_table(self):
        try:
            from protina_curiox import plan as swing_plan
        except Exception as exc:  # pragma: no cover - 스윙 폴더가 없을 때
            self.skipTest(f"kis-protina-curiox 를 읽을 수 없습니다: {exc}")
        for price in (1_000, 1_999, 2_000, 4_999, 5_000, 19_999, 20_000, 49_999, 50_000,
                      199_999, 200_000, 499_999, 500_000, 1_000_000):
            self.assertEqual(tick_size(price), swing_plan.tick_size(price), msg=f"{price:,}")
            self.assertEqual(round_to_tick(price, "down"), swing_plan.round_to_tick(price, "down"))
            self.assertEqual(round_to_tick(price, "up"), swing_plan.round_to_tick(price, "up"))


class LockNameTest(unittest.TestCase):
    def test_lock_name_matches_swing_convention(self):
        # 스윙 runner 는 store.acquire_lock(day, f"send-{code}") → "{day}-send-{code}.lock"
        day, symbol = "2026-12-14", "468530"
        self.assertEqual(f"{day}-{lock_key(symbol)}.lock", f"{day}-send-{symbol}.lock")


class PositionFormatTest(TempCase):
    def test_swing_position_can_read_our_file(self):
        try:
            from protina_curiox.risk import Position as SwingPosition
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"kis-protina-curiox 를 읽을 수 없습니다: {exc}")
        ours = new_position("468530", "2026-12-14", qty=5, entry_price=73_000,
                            entry_hhmm=931, breakout_kind="B", breakout_ref=72_800, cfg=self.cfg)
        payload = ours.to_dict()
        parsed = SwingPosition.from_dict(payload)
        self.assertEqual(parsed.symbol, "468530")
        self.assertEqual(parsed.qty, 5)
        self.assertEqual(parsed.avg_price, 73_000)
        self.assertAlmostEqual(parsed.highest_close, 73_000)

    def test_we_can_read_swing_position_file(self):
        payload = {"symbol": "468530", "entry_date": "2026-12-11", "qty": 4,
                   "avg_price": 68_500, "initial_stop_pct": 0.12, "stop_price": 60_280,
                   "r_unit": 8_220, "highest_close": 69_000, "half_sold": True}
        path = self.cfg.swing_state_path / "position-468530.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")
        from intraday.state import Store
        loaded = Store(self.cfg.state_path).load_position("468530")
        self.assertIsNone(loaded)   # 우리 state 에는 없다
        from intraday.sleeve import read_swing_exposure
        exposure = read_swing_exposure(self.cfg.swing_state_path, ("468530",), "2026-12-14")
        self.assertEqual(exposure.get("468530"), 4 * 68_500)


class SharedConfigKeyTest(unittest.TestCase):
    def test_cap_keys_match_swing_names(self):
        swing = json.loads((SWING_DIR / "config.example.json").read_text(encoding="utf-8"))
        ours = json.loads((Path(__file__).resolve().parent.parent
                           / "config.example.json").read_text(encoding="utf-8"))
        for key in ("max_per_symbol_krw", "max_total_krw"):
            self.assertIn(key, swing)
            self.assertIn(key, ours)
            self.assertEqual(swing[key], ours[key])

    def test_hard_caps_match(self):
        try:
            from protina_curiox import config as swing_config
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"kis-protina-curiox 를 읽을 수 없습니다: {exc}")
        self.assertEqual(config_mod.HARD_CAP_PER_SYMBOL_KRW,
                         swing_config.HARD_CAP_PER_SYMBOL_KRW)
        self.assertEqual(config_mod.HARD_CAP_TOTAL_KRW, swing_config.HARD_CAP_TOTAL_KRW)


if __name__ == "__main__":
    unittest.main()
