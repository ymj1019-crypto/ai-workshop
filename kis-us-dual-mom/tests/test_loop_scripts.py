"""상시 실행 진입점(`start_us_etf_live.cmd`)·루프(`run_loop.ps1`) 정적/구조 테스트 — 실행·네트워크 없음.

덮는 것
  - 파일 존재·인코딩: ps1 은 UTF-8 BOM + CRLF(Windows PowerShell 5.1 한글), cmd 는 ASCII + CRLF
  - ps1 파라미터: -Python("python") · -Plan · -PollSeconds(30)
  - KST 계산: Korea Standard Time 변환 API 사용(시스템 표준시간대 무관), 평일 판정, 23:40 목표
  - 실행 경로: run_daily.ps1 호출, --send 를 직접 부르지 않음(전송 판단은 runner 소관)
  - 안전 상태 표시: 당일 락(live-send-YYYY-MM-DD.lock) · .env(KIS_ENV/DRY_RUN/ALLOW_LIVE/USD_NAV)
  - 종료코드 0/2/3/4/9/10/11/12/13/14 한글 설명 존재
  - 괄호 짝(문자열·주석 제거 후) 균형 — PS 파서 없이 잡을 수 있는 문법 사고
  - cmd: chcp 65001 · title · pause · %~dp0 · run_loop.ps1 호출 · 하드코딩 경로 없음
  - README: .cmd 사용법과 바탕화면 바로가기(WScript.Shell) 안내

실행: python -m unittest discover -s tests -v  (kis-us-dual-mom 폴더에서)
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
SCRIPTS = APP / "scripts"
LOOP = SCRIPTS / "run_loop.ps1"
CMD = SCRIPTS / "start_us_etf_live.cmd"
DAILY = SCRIPTS / "run_daily.ps1"
README = APP / "README.md"

BOM = b"\xef\xbb\xbf"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def _strip_ps(text: str) -> str:
    """PS 문자열·주석을 지운다(괄호 세기용). 여기스트링은 쓰지 않는다는 전제."""
    out = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if text.startswith("<#", i):
            end = text.find("#>", i + 2)
            i = n if end < 0 else end + 2
            out.append(" ")
            continue
        if ch == "#":
            end = text.find("\n", i)
            i = n if end < 0 else end
            continue
        if ch == "'":
            i += 1
            while i < n:
                if text[i] == "'":
                    if i + 1 < n and text[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            out.append(" ")
            continue
        if ch == '"':
            i += 1
            while i < n:
                if text[i] == "`":
                    i += 2
                    continue
                if text[i] == '"':
                    i += 1
                    break
                i += 1
            out.append(" ")
            continue
        out.append(ch)
        i += 1
    return "".join(out)


class TestLoopScriptEncoding(unittest.TestCase):
    def test_files_exist(self):
        for p in (LOOP, CMD, DAILY):
            self.assertTrue(p.is_file(), f"{p} 없음")

    def test_run_loop_has_utf8_bom(self):
        # run_daily.ps1 과 같은 이유 — Windows PowerShell 5.1 이 BOM 없는 UTF-8 을 ANSI 로 읽어 한글이 깨진다.
        self.assertEqual(LOOP.read_bytes()[:3], BOM)

    def test_run_daily_also_has_bom(self):
        self.assertEqual(DAILY.read_bytes()[:3], BOM)

    def test_run_loop_decodes_as_utf8(self):
        body = LOOP.read_bytes()[3:].decode("utf-8")
        self.assertIn("상시 실행", body)

    def test_run_loop_is_crlf_only(self):
        data = LOOP.read_bytes()
        self.assertEqual(data.count(b"\n"), data.count(b"\r\n"), "CR 없는 LF 가 섞여 있음")
        self.assertNotIn(b"\r\r", data)

    def test_cmd_is_ascii(self):
        data = CMD.read_bytes()
        bad = [(i, b) for i, b in enumerate(data) if b > 0x7F]
        self.assertEqual(bad, [], f"cmd 에 비ASCII 바이트가 있음: {bad[:5]}")

    def test_cmd_is_crlf_only(self):
        data = CMD.read_bytes()
        self.assertEqual(data.count(b"\n"), data.count(b"\r\n"), "CR 없는 LF 가 섞여 있음")


class TestRunLoopParameters(unittest.TestCase):
    def setUp(self):
        self.body = _text(LOOP)

    def test_param_block(self):
        block = self.body[self.body.index("param("):self.body.index("$ErrorActionPreference")]
        self.assertRegex(block, r'\[string\]\$Python\s*=\s*"python"')
        self.assertRegex(block, r"\[switch\]\$Plan")
        self.assertRegex(block, r"\[int\]\$PollSeconds\s*=\s*30")

    def test_poll_seconds_is_validated_and_used(self):
        self.assertIn("ValidateRange", self.body)
        self.assertIn("Start-Sleep -Seconds $sleepSeconds", self.body)

    def test_plan_forwarded_to_daily(self):
        self.assertIn('if ($Plan) { $arguments += "-Plan" }', self.body)

    def test_python_forwarded_to_daily(self):
        self.assertIn('if ($Python) { $arguments += @("-Python", $Python) }', self.body)


class TestRunLoopSchedule(unittest.TestCase):
    def setUp(self):
        self.body = _text(LOOP)

    def test_uses_kst_timezone_not_local(self):
        self.assertIn('"Korea Standard Time"', self.body)
        self.assertIn('"Asia/Seoul"', self.body)          # .NET/Linux 대체 이름
        self.assertIn("ConvertTimeFromUtc", self.body)     # 시스템 표준시간대와 무관하게 변환
        self.assertNotIn("[datetime]::Now", self.body)     # 로컬 시각 직접 사용 금지
        self.assertNotIn("Get-Date", self.body)            # 로캘·표준시간대에 끌려가지 않게

    def test_target_time_is_2340(self):
        self.assertRegex(self.body, r"\$RunHour\s*=\s*23")
        self.assertRegex(self.body, r"\$RunMinute\s*=\s*40")
        self.assertIn("AddHours($RunHour).AddMinutes($RunMinute)", self.body)

    def test_weekday_only(self):
        self.assertIn("[System.DayOfWeek]::Saturday", self.body)
        self.assertIn("[System.DayOfWeek]::Sunday", self.body)

    def test_runs_once_per_day_today_marker(self):
        self.assertIn("loop-last-run.txt", self.body)
        self.assertIn('$LastRun.Source -eq "auto"'.replace("LastRun", "lastRun"), self.body)
        self.assertIn("$lastRun.Date -eq $todayText", self.body)

    def test_due_after_2340_only(self):
        self.assertIn("$NowKst -lt $target", self.body)
        self.assertIn("$due = $true", self.body)

    def test_next_run_skips_weekend(self):
        # Get-NextRunTime 은 미래의 평일 23:40 만 돌려준다(주말이면 월요일로 넘어간다).
        start = self.body.index("function Get-NextRunTime")
        next_fn = self.body[start:]
        next_fn = next_fn[1 + next_fn.index("function Get-"):]
        next_fn = next_fn[:next_fn.index("function ")]
        self.assertIn("Test-Weekday", next_fn)
        self.assertIn("continue", next_fn)

    def test_no_date_string_parsing_of_now(self):
        # '2026-12-10 23:40' 같은 문자열을 DateTime 으로 파싱하면 로캘에 따라 실패한다.
        self.assertNotIn("[datetime]::Parse(", self.body)
        self.assertIn('ParseExact($State.LastRun.Date, "yyyy-MM-dd"', self.body)


class TestRunLoopSafety(unittest.TestCase):
    def setUp(self):
        self.body = _text(LOOP)

    def test_calls_run_daily_not_runner_send(self):
        self.assertIn("run_daily.ps1", self.body)
        self.assertNotIn("--send", self.body)      # 전송 판단은 runner/run_daily 소관
        self.assertNotIn("--force-resend", self.body)

    def test_shows_daily_lock(self):
        self.assertIn('"live-send-"', self.body)
        self.assertIn(".lock", self.body)
        self.assertIn("당일 전송 락", self.body)

    def test_lock_skips_run_only_when_not_plan(self):
        self.assertIn("(-not $Plan) -and $lockExists", self.body)
        self.assertIn("생략", self.body)

    def test_shows_env_locks(self):
        for key in ("KIS_ENV", "DRY_RUN", "ALLOW_LIVE", "USD_NAV"):
            self.assertIn(f'Name "{key}"', self.body)
        self.assertIn("실전 전송 가능", self.body)
        self.assertIn("잠금 상태", self.body)

    def test_shows_next_run_and_last_result(self):
        self.assertIn("다음 실행 예정", self.body)
        self.assertIn("마지막 실행", self.body)
        self.assertIn("(Get-KstText -Time $State.NextRun)", self.body)

    def test_pending_marker_prevents_double_run(self):
        # 실행 전에 pending 을 먼저 남겨, 창이 죽어도 같은 날 두 번 보내지 않는다.
        self.assertLess(self.body.index('-Code "pending"'), self.body.index("& $psExe @arguments"))

    def test_native_stderr_redirect_is_guarded(self):
        # PS 5.1 은 $ErrorActionPreference='Stop' 상태에서 2>&1 을 NativeCommandError 로 죽인다.
        self.assertIn('$ErrorActionPreference = "Continue"', self.body)
        self.assertIn("$ErrorActionPreference = $prevEap", self.body)

    def test_child_powershell_exit_code_survives(self):
        self.assertIn("$LASTEXITCODE", self.body)
        self.assertIn('$psExe = "powershell.exe"', self.body)


class TestExitCodeMapping(unittest.TestCase):
    """종료코드 0/2/3/4/9/10/11/12/13/14 이 콘솔에 한글 설명으로 나와야 한다."""

    def setUp(self):
        body = _text(LOOP)
        start = body.index("function Get-ExitText")
        self.block = body[start:body.index("function Read-LastRun")]

    def test_all_codes_have_korean_text(self):
        for code in ("0", "2", "3", "4", "9", "10", "11", "12", "13", "14"):
            m = re.search(r'"%s"\s*\{\s*return\s*"([^"]+)"' % code, self.block)
            self.assertIsNotNone(m, f"종료코드 {code} 설명이 없음")
            self.assertTrue(re.search(r"[\uac00-\ud7a3]", m.group(1)), f"종료코드 {code} 설명에 한글이 없음")

    def test_safety_codes_say_no_order(self):
        for code in ("9", "10", "11", "12", "13", "14"):
            m = re.search(r'"%s"\s*\{\s*return\s*"([^"]+)"' % code, self.block)
            self.assertIn("주문", m.group(1), f"종료코드 {code} 설명에 주문 언급이 없음")


class TestStructure(unittest.TestCase):
    def setUp(self):
        self.body = _text(LOOP)
        self.stripped = _strip_ps(self.body)

    def test_braces_balanced(self):
        depth = 0
        for idx, ch in enumerate(self.stripped):
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                self.assertGreaterEqual(depth, 0, f"닫는 중괄호가 먼저 나옴(문자 오프셋 {idx})")
        self.assertEqual(depth, 0, "중괄호 짝이 맞지 않음")

    def test_parentheses_balanced(self):
        depth = 0
        for idx, ch in enumerate(self.stripped):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                self.assertGreaterEqual(depth, 0, f"닫는 괄호가 먼저 나옴(문자 오프셋 {idx})")
        self.assertEqual(depth, 0, "괄호 짝이 맞지 않음")

    def test_every_function_is_closed_by_brace_at_column_zero(self):
        lines = self.body.splitlines()
        for i, line in enumerate(lines):
            if re.match(r"^function\s+[A-Za-z-]+", line):
                self.assertTrue(line.rstrip().endswith("{"),
                                f"{i + 1}행: 함수 선언이 '{{' 로 끝나지 않음 — {line!r}")
        self.assertIn("}", lines, "함수 닫는 '}' 가 단독 행에 있어야 함")

    def test_no_here_string_leftovers(self):
        self.assertNotIn('@"', self.body)
        self.assertNotIn('"@', self.body)


class TestCmdEntryPoint(unittest.TestCase):
    def setUp(self):
        self.body = CMD.read_text(encoding="ascii")

    def test_chcp_65001_before_any_output(self):
        lines = [l.strip() for l in self.body.splitlines()]
        idx_chcp = next(i for i, l in enumerate(lines) if l.lower().startswith("chcp 65001"))
        idx_title = next(i for i, l in enumerate(lines) if l.lower().startswith("title "))
        idx_echo = next(i for i, l in enumerate(lines) if l.lower().startswith("echo "))
        self.assertIn(">nul", lines[idx_chcp].lower())
        self.assertLess(idx_chcp, idx_title)
        self.assertLess(idx_chcp, idx_echo)

    def test_sets_title(self):
        self.assertIn("title kis-us-dual-mom", self.body)

    def test_cd_to_own_folder(self):
        self.assertIn('cd /d "%~dp0"', self.body)

    def test_calls_loop_script(self):
        self.assertIn('set "LOOP=%~dp0run_loop.ps1"', self.body)
        self.assertIn("-ExecutionPolicy Bypass -File \"%LOOP%\" %*", self.body)

    def test_pauses_before_closing(self):
        lines = [l.strip() for l in self.body.splitlines()]
        self.assertIn("pause", lines)
        # 오류로 끝나는 경로(스크립트 없음)에도 pause 가 있어야 창이 바로 닫히지 않는다.
        err = self.body[self.body.index("if not exist \"%LOOP%\" ("):]
        err = err[:err.index(")")]
        self.assertIn("pause", err)

    def test_returns_exit_code(self):
        self.assertIn("endlocal & exit /b %RC%", self.body)

    def test_no_hardcoded_absolute_paths(self):
        for line in self.body.splitlines():
            if "C:\\" in line:
                self.assertTrue(line.strip().startswith("rem"), f"하드코딩 경로가 실행 줄에 있음: {line!r}")
        self.assertNotIn('cd /d "C:', self.body)

    def test_reports_missing_script(self):
        self.assertIn("[ERROR] run_loop.ps1 was not found", self.body)


class TestReadme(unittest.TestCase):
    def setUp(self):
        self.body = README.read_text(encoding="utf-8")

    def test_documents_entry_point(self):
        self.assertTrue("start_us_etf_live.cmd" in self.body, "README 에 .cmd 진입점 안내가 없음")
        self.assertTrue("run_loop.ps1" in self.body, "README 에 run_loop.ps1 안내가 없음")

    def test_documents_shortcut_command(self):
        self.assertTrue("WScript.Shell" in self.body, "바로가기 생성 명령(WScript.Shell)이 없음")
        self.assertTrue("CreateShortcut" in self.body, "CreateShortcut 명령이 없음")
        self.assertTrue("바로가기" in self.body, "바로가기 안내 문구가 없음")

    def test_warns_against_copying_cmd_only(self):
        self.assertTrue(
            re.search(r"(복사|copy).{0,120}바로가기|바로가기.{0,120}(복사|copy)", self.body, re.S) is not None,
            ".cmd 만 복사하면 안 된다는 설명이 없음(상대경로가 깨짐)",
        )

    def test_tree_lists_new_scripts(self):
        start = self.body.index("kis-us-dual-mom/\n├──")
        tree = self.body[start:]
        tree = tree[:tree.index("\n```")]
        for name in ("start_us_etf_live.cmd", "run_loop.ps1", "test_loop_scripts.py"):
            self.assertTrue(name in tree, f"구성 트리에 {name} 이 없음")


if __name__ == "__main__":
    unittest.main()
