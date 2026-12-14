"""v0 섀도 잠금 — 실주문 요청은 어떤 형태로도 시작하지 않는다."""
from __future__ import annotations

import unittest

from _support import make_config

from intraday import guard
from intraday.config import load_config
from intraday.errors import EXIT_LIVE_BLOCKED, LiveBlocked


class GateTest(unittest.TestCase):
    def test_shadow_passes(self):
        cfg = load_config(None, {})
        guard.v0_shadow_gate(cfg)          # 예외 없음
        self.assertFalse(guard.requested_live(cfg))

    def test_live_flag_blocks(self):
        cfg = load_config(None, {})
        with self.assertRaises(LiveBlocked) as ctx:
            guard.v0_shadow_gate(cfg, cli_live=True)
        self.assertEqual(ctx.exception.code, EXIT_LIVE_BLOCKED)
        self.assertIn("실주문", ctx.exception.message)

    def test_dry_run_false_blocks(self):
        cfg = load_config(None, {"DRY_RUN": "false"})
        with self.assertRaises(LiveBlocked):
            guard.v0_shadow_gate(cfg)
        self.assertTrue(guard.requested_live(cfg))

    def test_allow_live_blocks(self):
        cfg = load_config(None, {"ALLOW_LIVE": "true"})
        with self.assertRaises(LiveBlocked):
            guard.v0_shadow_gate(cfg)

    def test_all_three_still_blocks(self):
        cfg = load_config(None, {"DRY_RUN": "false", "KIS_ENV": "live", "ALLOW_LIVE": "true"})
        self.assertTrue(cfg.is_live())
        with self.assertRaises(LiveBlocked):
            guard.v0_shadow_gate(cfg)

    def test_mode_line_mentions_no_order_code(self):
        line = guard.mode_line(load_config(None, {}))
        self.assertIn("섀도", line)
        self.assertIn("실주문 코드 없음", line)


class NoOrderCodeTest(unittest.TestCase):
    """패키지 어디에도 주문 TR·주문 경로가 없어야 한다(문자열 검사)."""

    def test_no_order_tr_or_path_in_sources(self):
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent / "intraday"
        forbidden = ("TTTC0802U", "TTTC0801U", "VTTC0802U", "VTTC0801U", "order-cash")
        for path in root.glob("*.py"):
            text = path.read_text(encoding="utf-8")
            for token in forbidden:
                self.assertNotIn(token, text, msg=f"{path.name} 에 주문 토큰이 있습니다: {token}")

    def test_no_place_order_method(self):
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent / "intraday"
        for path in root.glob("*.py"):
            self.assertNotIn("def place_order", path.read_text(encoding="utf-8"),
                             msg=f"{path.name} 에 place_order 가 있습니다")

    def test_no_post_in_transport(self):
        from pathlib import Path
        text = (Path(__file__).resolve().parent.parent / "intraday" / "feed_rest.py") \
            .read_text(encoding="utf-8")
        self.assertNotIn("method=\"POST\"", text)
        self.assertNotIn("data=json.dumps", text)


if __name__ == "__main__":
    unittest.main()
