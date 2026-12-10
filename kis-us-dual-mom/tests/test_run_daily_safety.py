"""W-01·W-02·종료코드 15·16 정적 테스트 — PowerShell 실행 없이 소스 계약만 확인한다.

덮는 것
  1) W-01 `.env` 인라인 주석: run_daily.ps1·run_loop.ps1 두 파서가 **따옴표 밖 '#'** 을 자른다.
     (README 예시 `ALLOW_LIVE=true   # ...` 가 값에 섞여 잠기던 문제)
  2) W-02 run_daily.ps1 의 native 명령 호출부: `2>&1` + `$ErrorActionPreference="Stop"` 조합이
     NativeCommandError 로 종료코드를 1 로 뭉개지 않도록 Continue 로 낮추고 finally 에서 복원한다.
  3) 종료코드 15(NAV·보유 불일치)·16(전송 중 중단)이 runner·run_loop.ps1(Get-ExitText)·README 에 있다.
  4) README 가 `--nav` 불일치 위험·매도 상한·`.env` 주석 규칙을 설명한다.

실행: python3 -m unittest discover -s tests  (kis-us-dual-mom 폴더에서)
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
SCRIPTS = APP / "scripts"
DAILY = SCRIPTS / "run_daily.ps1"
LOOP = SCRIPTS / "run_loop.ps1"
README = APP / "README.md"
RUNNER = APP / "runner.py"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


class TestDotEnvInlineComment(unittest.TestCase):
    """W-01 — 두 파서 모두 따옴표 밖 '#' 이후를 주석으로 자른다."""

    def test_run_daily_strips_inline_comment(self):
        body = _text(DAILY)
        self.assertIn("따옴표 밖 '#'", body)
        block = body[body.index("-match '^(?:export", body.index("# ---- .env 로드")):]
        block = block[:block.index("Set-Item")]
        self.assertIn("$quote", block)
        self.assertIn("$c -eq '#'", block)
        self.assertIn("break", block)
        self.assertIn("$value = $value.Trim()", block)

    def test_run_loop_strips_inline_comment(self):
        body = _text(LOOP)
        start = body.index("function Read-DotEnv")
        block = body[start:body.index("function Get-Setting")]
        self.assertIn("따옴표 밖 '#'", block)
        self.assertIn("$quote", block)
        self.assertIn("$c -eq '#'", block)
        self.assertIn("break", block)

    def test_both_parsers_drop_quotes_but_keep_inner_hash(self):
        # 따옴표는 구분자로 지우고, 따옴표 안 '#'(비밀번호 등)은 값에 남긴다.
        for path in (DAILY, LOOP):
            body = _text(path)
            start = body.index("-match '^(?:export")
            block = body[start:start + 1600]
            self.assertIn("if ($c -eq $quote) { $quote = \"\" }", block, path.name)
            self.assertIn("else { $value += $c }", block, path.name)


class TestRunDailyNativeCommandGuard(unittest.TestCase):
    """W-02 — run_daily.ps1 의 python 호출부 EAP 가드."""

    def setUp(self):
        self.body = _text(DAILY)

    def test_switches_to_continue_before_pipe(self):
        self.assertIn('$ErrorActionPreference = "Continue"', self.body)
        idx_guard = self.body.index('$ErrorActionPreference = "Continue"')
        idx_call = self.body.index("& $Python @runnerArgs 2>&1")
        self.assertLess(idx_guard, idx_call)          # 호출 전에 낮춘다

    def test_restores_in_finally(self):
        self.assertIn("$prevEap = $ErrorActionPreference", self.body)
        self.assertIn("$ErrorActionPreference = $prevEap", self.body)
        idx_restore = self.body.index("$ErrorActionPreference = $prevEap")
        idx_call = self.body.index("& $Python @runnerArgs 2>&1")
        self.assertLess(idx_call, idx_restore)        # 호출 뒤 finally 에서 되돌린다
        self.assertIn("finally {", self.body)

    def test_exit_code_survives_null(self):
        self.assertIn("if ($null -ne $LASTEXITCODE) { $exitCode = [int]$LASTEXITCODE }", self.body)

    def test_docstring_lists_new_codes(self):
        body = self.body[:self.body.index("[CmdletBinding()]")]
        for code in ("13", "14", "15", "16"):
            self.assertIn(code, body, f"run_daily 설명에 종료코드 {code} 가 없음")


class TestExitCode15and16(unittest.TestCase):
    def test_runner_defines_codes(self):
        body = _text(RUNNER)
        self.assertIn("EXIT_NAV_MISMATCH = 15", body)
        self.assertIn("EXIT_SEND_INCOMPLETE = 16", body)

    def test_loop_maps_codes_to_korean(self):
        body = _text(LOOP)
        block = body[body.index("function Get-ExitText"):body.index("function Read-LastRun")]
        for code, word in (("15", "불일치"), ("16", "중단")):
            m = re.search(r'"%s"\s*\{\s*return\s*"([^"]+)"' % code, block)
            self.assertIsNotNone(m, f"종료코드 {code} 설명이 없음")
            self.assertIn(word, m.group(1))
            self.assertIn("주문", m.group(1))

    def test_readme_documents_codes(self):
        body = README.read_text(encoding="utf-8")
        self.assertRegex(body, r"`15`[^\n]*보유")
        self.assertRegex(body, r"`16`[^\n]*전송")
        self.assertIn("종료코드 15", body)
        self.assertIn("종료코드 16", body)

    def test_readme_explains_nav_reverse_risk(self):
        body = README.read_text(encoding="utf-8")
        self.assertIn("반대 방향도 위험합니다", body)
        self.assertIn("NAV×1.05", body)
        self.assertIn("전용 계좌", body)

    def test_readme_documents_sell_cap_and_env_comment(self):
        body = README.read_text(encoding="utf-8")
        self.assertIn("실전 매도 대금 상한", body)
        self.assertIn("따옴표 밖에서만", body)


if __name__ == "__main__":
    unittest.main(verbosity=2)
