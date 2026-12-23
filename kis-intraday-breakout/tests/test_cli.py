"""CLI — 종료코드·안전선·리허설 산출물. 네트워크를 쓰지 않는 경로만 검사한다."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import unittest
from pathlib import Path
from unittest import mock

import runner

from _support import TempCase

TRACK = Path(__file__).resolve().parent.parent
EXAMPLE = TRACK / "config.example.json"


class CliTest(TempCase):
    def setUp(self):
        super().setUp()
        self.config_path = self.tmp / "config.json"
        shutil.copy(EXAMPLE, self.config_path)
        raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        raw["swing_state_dir"] = "swing-state"
        raw["shared_lock_dir"] = "state"
        self.config_path.write_text(json.dumps(raw), encoding="utf-8")
        (self.tmp / "swing-state").mkdir(parents=True, exist_ok=True)

    def _main(self, *args, env=None):
        with mock.patch.dict(os.environ, env or {}, clear=False):
            return runner.main(["--config", str(self.config_path), *args])

    def _doctor_output(self, *args, env=None):
        out = io.StringIO()
        with mock.patch.dict(os.environ, env or {}, clear=False):
            with contextlib.redirect_stdout(out):
                code = runner.main(["--config", str(self.config_path), *args])
        return code, out.getvalue()

    def test_doctor_ok(self):
        self.assertEqual(self._main("doctor"), 0)

    def test_doctor_shows_strict_enabled_by_default(self):
        code, text = self._doctor_output("doctor")
        self.assertEqual(code, 0)
        self.assertIn("스윙 노출 fail-closed 켜짐", text)
        self.assertNotIn("실전 불가", text)

    def test_doctor_warns_and_marks_live_infeasible_when_strict_false(self):
        raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        raw["swing_exposure_strict"] = False
        self.config_path.write_text(json.dumps(raw), encoding="utf-8")
        code, text = self._doctor_output("doctor")
        self.assertEqual(code, 0)
        self.assertIn("스윙 노출 fail-closed 꺼짐", text)
        self.assertIn("fail-open", text)
        self.assertIn("실전 불가", text)
        self.assertIn("실전 승격 불가", text)

    def test_doctor_strict_stays_on_when_env_tries_to_downgrade(self):
        code, text = self._doctor_output("doctor", env={"INTRADAY_SWING_EXPOSURE_STRICT": "false"})
        self.assertEqual(code, 0)
        self.assertIn("스윙 노출 fail-closed 켜짐", text)
        self.assertNotIn("실전 불가", text)

    def test_live_flag_is_refused(self):
        self.assertEqual(self._main("--live", "doctor"), 9)
        self.assertEqual(self._main("--live", "watch", "--once"), 9)

    def test_dry_run_false_is_refused(self):
        with mock.patch.dict(os.environ, {"DRY_RUN": "false"}, clear=False):
            self.assertEqual(runner.main(["--config", str(self.config_path), "doctor"]), 9)

    def test_allow_live_is_refused(self):
        with mock.patch.dict(os.environ, {"ALLOW_LIVE": "true"}, clear=False):
            self.assertEqual(runner.main(["--config", str(self.config_path), "doctor"]), 9)

    def test_no_command_prints_help(self):
        self.assertEqual(self._main(), 2)

    def test_bad_config_returns_2(self):
        path = self.tmp / "bad.json"
        path.write_text("{not json", encoding="utf-8")
        self.assertEqual(runner.main(["--config", str(path), "doctor"]), 2)

    def test_rehearsal_simulated(self):
        code = self._main("rehearsal", "--simulated")
        self.assertEqual(code, 0)
        logs = list((self.tmp / "logs").glob("rehearsal-*-summary.json"))
        self.assertEqual(len(logs), 1)
        payload = json.loads(logs[0].read_text(encoding="utf-8"))
        self.assertEqual(payload["totals"]["days"], 3)
        self.assertGreaterEqual(payload["totals"]["trades"], 2)

    def test_rehearsal_without_samples_returns_2(self):
        self.assertEqual(self._main("rehearsal"), 2)

    def test_kis_watch_without_token_fails_closed(self):
        with mock.patch.dict(os.environ, {"KIS_ACCESS_TOKEN": ""}, clear=False):
            code = self._main("watch", "--once", "--source", "kis")
        self.assertEqual(code, 14)

    def test_report_runs(self):
        self.assertEqual(self._main("report", "--date", "2026-12-14"), 0)

    def test_parser_rejects_unknown_command(self):
        with self.assertRaises(SystemExit):
            runner.main(["nonsense"])

    def test_example_config_loads(self):
        cfg = runner.load(str(EXAMPLE))
        self.assertEqual(cfg.effective_total_cap, 800_000)
        self.assertEqual(cfg.base_dir, str(TRACK))


if __name__ == "__main__":
    unittest.main()
