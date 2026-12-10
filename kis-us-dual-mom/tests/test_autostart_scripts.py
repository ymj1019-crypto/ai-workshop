"""집 PC 자동 시작 패키지(`register_autostart` / `run_watchdog` / `enable_keep_awake` / `check_autostart`) 정적 테스트.

덮는 것 (실행·네트워크·Windows 없음 — 파일 구조와 안전선만 본다)
  - 파일 존재·인코딩: ps1 은 UTF-8 BOM + CRLF(Windows PowerShell 5.1 한글), 체크리스트는 UTF-8
  - register_autostart.ps1: 관리자 확인·-Preview 무권한, 작업 A(시작+로그온)·C(반복) 트리거,
    중복 인스턴스 무시·배터리 허용·제한시간(루프 무제한), S4U/Interactive 전환, -Remove,
    일일 작업은 register_task.ps1 에 위임(run_daily.ps1 직접 등록 금지), 따라잡기(StartWhenAvailable) 금지
  - run_watchdog.ps1: run_loop.ps1 프로세스만 재기동, 주문·전송 경로 없음, pending/sending·partial 이면
    재기동 보류와 --reconcile 안내, KST 계산, 종료코드 0/1/3
  - enable_keep_awake.ps1: 관리자 확인, AC 절전·최대절전·디스크 끄기, 화면 시간, 최대절전 기능 끄기,
    백업(/export)·되돌리기(/import), -DryRun/-Show 무권한
  - check_autostart.ps1: 읽기 전용(등록·해제·설정 변경 없음), 앱키·계좌번호를 읽지 않음, 종료코드 0/1
  - check_autostart.ps1 powercfg 파싱: 별칭 블록의 AC·DC 라벨로만 값을 읽는다(순서 의존 금지),
    한국어/영어 출력에서 0x00000258=600초=10분·0x00000000=안 함, 최소/최대 값(0x00000000·
    0xffffffff)을 AC 로 오인하지 않음, DC 줄이 먼저 와도 같은 결과, Int32 넘침 없음(ToInt64)
  - 구조: 문자열·주석 제거 뒤 괄호·중괄호 균형, 함수 선언 '{' 끝, 하드코딩 경로 없음
  - 선택: tree_sitter + tree_sitter_powershell 이 있으면 실제 파서로 문법 오류 0 확인(없으면 skip)
  - 체크리스트: BIOS 전원 복구·Windows 업데이트 활성시간·UPS·검증 테스트·되돌리기 항목
  - README: 새 스크립트·체크리스트 안내와 구성 트리

실행: python -m unittest discover -s tests -v  (kis-us-dual-mom 폴더에서)
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
SCRIPTS = APP / "scripts"
REGISTER = SCRIPTS / "register_autostart.ps1"
WATCHDOG = SCRIPTS / "run_watchdog.ps1"
KEEPAWAKE = SCRIPTS / "enable_keep_awake.ps1"
CHECK = SCRIPTS / "check_autostart.ps1"
CHECKLIST = SCRIPTS / "AUTOSTART-CHECKLIST.md"
README = APP / "README.md"

BOM = b"\xef\xbb\xbf"
NEW_SCRIPTS = (REGISTER, WATCHDOG, KEEPAWAKE, CHECK)


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def _strip_ps(text: str) -> str:
    """PS 문자열·주석을 지운다(괄호 세기·문자열 속 경로 검사용). 여기스트링은 쓰지 않는다는 전제."""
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


class TestFileEncoding(unittest.TestCase):
    def test_files_exist(self):
        for p in NEW_SCRIPTS + (CHECKLIST,):
            self.assertTrue(p.is_file(), f"{p} 없음")

    def test_ps1_has_utf8_bom(self):
        # run_loop.ps1 과 같은 이유 — BOM 없는 UTF-8 은 PS 5.1 이 ANSI 로 읽어 한글이 깨진다.
        for p in NEW_SCRIPTS:
            self.assertEqual(p.read_bytes()[:3], BOM, f"{p.name} 에 BOM 없음")

    def test_ps1_is_crlf_only(self):
        for p in NEW_SCRIPTS:
            data = p.read_bytes()
            self.assertEqual(data.count(b"\n"), data.count(b"\r\n"), f"{p.name}: CR 없는 LF 가 섞여 있음")
            self.assertNotIn(b"\r\r", data)

    def test_ps1_decodes_as_utf8_with_korean(self):
        for p in NEW_SCRIPTS:
            body = p.read_bytes()[3:].decode("utf-8")
            self.assertTrue(re.search(r"[\uac00-\ud7a3]", body), f"{p.name} 에 한글이 없음")


class TestRegisterAutostart(unittest.TestCase):
    def setUp(self):
        self.body = _text(REGISTER)
        self.code = _strip_ps(self.body)

    def test_param_block(self):
        block = self.body[self.body.index("param("):self.body.index("$ErrorActionPreference")]
        self.assertRegex(block, r'\[string\]\$TaskPrefix\s*=\s*"kis-us-dual-mom"')
        self.assertRegex(block, r'\[string\]\$Python\s*=\s*"python"')
        self.assertRegex(block, r"\[int\]\$WatchdogMinutes\s*=\s*5")
        for name in ("IncludeDaily", "RunWhenLoggedOff", "Preview", "Remove"):
            self.assertIn(f"[switch]${name}", block, f"-{name} 스위치 없음")

    def test_requires_admin_but_preview_does_not(self):
        self.assertIn("WindowsBuiltInRole]::Administrator", self.body)
        # -Preview 는 권한 없이 정의만 본다.
        self.assertIn("if (-not $Preview) {", self.body)
        self.assertLess(self.body.index("if (-not $Preview) {"), self.body.index("Administrator"))

    def test_loop_task_triggers_at_startup_and_logon(self):
        self.assertIn("New-ScheduledTaskTrigger -AtStartup", self.body)
        self.assertIn("New-ScheduledTaskTrigger -AtLogOn", self.body)

    def test_loop_task_runs_run_loop_not_daily(self):
        # 작업 A 의 동작은 상주 루프다. run_daily.ps1 을 직접 등록하면 이중 실행이 된다.
        self.assertIn("run_loop.ps1", self.body)
        self.assertNotRegex(self.body, r"New-ScheduledTaskAction[^\n]*run_daily")
        # 일일 작업은 register_task.ps1 에 위임한다.
        self.assertIn("$registerDaily", self.body)
        self.assertIn("& $registerDaily", self.body)

    def test_loop_settings_prevent_duplicates_and_catchup(self):
        settings = self.body[self.body.index("$loopSettings = New-ScheduledTaskSettingsSet"):]
        settings = settings[:settings.index("# ---- 작업 C")]
        self.assertIn("-AllowStartIfOnBatteries", settings)
        self.assertIn("-DontStopIfGoingOnBatteries", settings)
        self.assertIn("-MultipleInstances IgnoreNew", settings)
        self.assertIn("-ExecutionTimeLimit ([TimeSpan]::Zero)", settings)   # 상주 루프 = 제한 없음
        self.assertIn("-RestartCount 3", settings)
        self.assertIn("-RestartInterval (New-TimeSpan -Minutes 10)", settings)
        self.assertIn("$loopSettings.StartWhenAvailable = $false", settings)
        self.assertIn("$loopSettings.WakeToRun = $false", settings)

    def test_watchdog_task_repeats(self):
        self.assertIn("-RepetitionInterval $watchdogInterval", self.body)
        self.assertIn("$watchdogInterval = New-TimeSpan -Minutes $WatchdogMinutes", self.body)
        self.assertIn("$repeatTrigger.Repetition.StopAtDurationEnd = $false", self.body)
        self.assertIn("(New-ScheduledTaskTrigger -AtStartup),", self.body)
        self.assertIn("-MultipleInstances IgnoreNew", self.body)
        # 반복 기간을 못 박은 실패 대비 분기(일부 Windows 판의 MaxValue 범위 오류)
        self.assertIn("[TimeSpan]::MaxValue - [TimeSpan]::FromSeconds(1)", self.body)
        self.assertIn("New-TimeSpan -Days 3650", self.body)

    def test_logon_type_switch(self):
        self.assertIn('$logonType = "Interactive"', self.body)
        self.assertIn('$logonType = "S4U"', self.body)
        self.assertIn("-LogonType $logonType", self.body)

    def test_remove_unregisters_only_own_tasks(self):
        remove = self.body[self.body.index("if ($Remove) {"):self.body.index("if (-not (Get-Command Register-ScheduledTask")]
        self.assertIn("Unregister-ScheduledTask", remove)
        self.assertIn("$loopTaskName", remove)
        self.assertIn("$watchdogTaskName", remove)
        self.assertIn("if ($IncludeDaily) { $targets += $dailyTaskName }", remove)

    def test_does_not_touch_env_or_send(self):
        # 자동 시작은 잠금을 바꾸지 않는다.
        self.assertNotIn("Env:ALLOW_LIVE", self.body)
        self.assertNotIn("--send", self.body)
        self.assertNotIn("run_daily.ps1\" -Plan", self.body)

    def test_post_steps_reference_companion_scripts(self):
        for name in ("enable_keep_awake.ps1", "check_autostart.ps1", "AUTOSTART-CHECKLIST.md"):
            self.assertIn(name, self.body, f"다음 단계 안내에 {name} 없음")


class TestWatchdog(unittest.TestCase):
    def setUp(self):
        self.body = _text(WATCHDOG)
        self.code = _strip_ps(self.body)

    def test_param_block(self):
        block = self.body[self.body.index("param("):self.body.index("$ErrorActionPreference")]
        self.assertRegex(block, r'\[string\]\$Python\s*=\s*"python"')
        self.assertRegex(block, r'\[string\]\$LoopTaskName\s*=\s*"kis-us-dual-mom-loop"')
        self.assertIn("[switch]$NoRestart", block)
        self.assertIn("[switch]$Plan", block)

    def test_detects_loop_process_by_command_line(self):
        self.assertIn("Get-CimInstance", self.body)
        self.assertIn("Win32_Process", self.body)
        self.assertIn("*run_loop.ps1*", self.body)
        self.assertIn("$p.CommandLine", self.body)

    def test_cim_failure_does_not_restart(self):
        # 프로세스를 확인하지 못한 채 띄우면 중복 실행이 된다 → 조회 실패는 재기동하지 않고 exit 1.
        block = self.body[self.body.index("try {\n    $loopProcs = @(Get-LoopProcesses)"):]
        block = block[:block.index("# ---- 2)")]
        self.assertIn("exit 1", block)

    def test_pending_and_partial_lock_hold_before_restart(self):
        pending = self.body.index('$lastRun.Code -eq "pending"')
        lock = self.body.index('"state"\\s*:\\s*"(sending|partial)"')
        restart = self.body.index("# ---- 3) 재기동")
        self.assertLess(pending, restart)
        self.assertLess(lock, restart)
        self.assertIn("if ($pendingToday -or $lockUnresolved) {", self.body)
        self.assertIn("exit 3", self.body)
        self.assertIn("--reconcile", self.body)

    def test_alert_file_written_on_hold(self):
        self.assertIn("watchdog-alert.txt", self.body)
        self.assertIn("Set-Content -LiteralPath $alertFile", self.body)
        self.assertIn("이월하지 않는", self.body)

    def test_never_sends_orders(self):
        self.assertNotIn("--send", self.body)
        self.assertNotRegex(self.body, r"(-File|Start-Process)[^\n]*run_daily")
        self.assertNotIn("--force-resend", self.body)
        self.assertNotIn("--reconcile", self.code)   # 안내 문구(문자열)에만 있고 실행하지 않는다

    def test_restart_prefers_scheduled_task_then_direct(self):
        self.assertIn("Start-ScheduledTask -TaskName $LoopTaskName", self.body)
        self.assertIn("Start-Process -FilePath $psExe", self.body)
        self.assertLess(self.body.index("Start-ScheduledTask -TaskName $LoopTaskName"),
                        self.body.index("Start-Process -FilePath $psExe"))

    def test_restart_verifies_process(self):
        self.assertGreaterEqual(self.body.count("@(Get-LoopProcesses)"), 3)
        self.assertIn("RESTART |", self.body)

    def test_plan_restart_bypasses_task_args(self):
        # -Plan 점검 재기동은 작업에 고정된 인자(auto)를 쓰지 않고 직접 띄운다.
        self.assertIn("if ($null -ne $task -and -not $Plan) {", self.body)

    def test_kst_and_oneday_log(self):
        self.assertIn('"Korea Standard Time"', self.body)
        self.assertIn('"Asia/Seoul"', self.body)
        self.assertIn("ConvertTimeFromUtc", self.body)
        self.assertNotIn("Get-Date", self.body)
        self.assertIn('"watchdog-" + $now.ToString("yyyy-MM-dd")', self.body)

    def test_exit_codes_documented(self):
        for code in ("0 정상", "1 실행기 없음", "3 안전 보류"):
            self.assertIn(code, self.body, f"종료코드 설명 없음: {code}")


class TestKeepAwake(unittest.TestCase):
    def setUp(self):
        self.body = _text(KEEPAWAKE)

    def test_param_block(self):
        block = self.body[self.body.index("param("):self.body.index("$ErrorActionPreference")]
        self.assertRegex(block, r"\[int\]\$MonitorOffMinutes\s*=\s*10")
        self.assertIn("ValidateRange(0, 120)", block)
        for name in ("AllowSleepOnBattery", "PowerButtonDoNothing", "Show", "DryRun", "Restore"):
            self.assertIn(f"[switch]${name}", block, f"-{name} 스위치 없음")

    def test_requires_admin_except_readonly_modes(self):
        self.assertIn("if (-not $Show -and -not $DryRun) {", self.body)
        self.assertIn("WindowsBuiltInRole]::Administrator", self.body)

    def test_powercfg_presence_checked(self):
        self.assertIn('$powercfg = "powercfg.exe"', self.body)
        self.assertIn("Get-Command $powercfg", self.body)

    def test_ac_timeouts_disabled_monitor_only(self):
        for cmd in (
            '"/change", "standby-timeout-ac", "0"',
            '"/change", "hibernate-timeout-ac", "0"',
            '"/change", "disk-timeout-ac", "0"',
            '"/change", "monitor-timeout-ac", [string]$MonitorOffMinutes',
        ):
            self.assertIn(cmd, self.body, f"명령 없음: {cmd}")

    def test_battery_settings_optional(self):
        self.assertIn("if (-not $AllowSleepOnBattery) {", self.body)
        block = self.body[self.body.index("if (-not $AllowSleepOnBattery) {"):]
        block = block[:block.index("[void]$commands.Add(@(\"/setacvalueindex\"")]
        for cmd in ('"standby-timeout-dc", "0"', '"hibernate-timeout-dc", "0"', '"disk-timeout-dc", "0"'):
            self.assertIn(cmd, block, f"배터리 설정 없음: {cmd}")

    def test_wake_timer_and_hibernate_off(self):
        self.assertIn("BD3B718A-0680-4D9D-8AB2-E1D2B4AC806D", self.body)
        self.assertIn('@("/hibernate", "off")', self.body)
        # 변경을 바로 반영하려면 현재 옵션 GUID 로 다시 활성화한다(SCHEME_CURRENT 는 /setactive 별칭이 아니다).
        self.assertIn('$activeGuid = Get-SchemeGuidFromLines -Lines $activeResult.Lines', self.body)
        self.assertIn('[void]$commands.Add(@("/setactive", $activeGuid))', self.body)
        self.assertLess(self.body.index('Invoke-PowerCfgRaw -Arguments @("/getactivescheme")'),
                        self.body.index('# ---- 적용할 명령 목록'))

    def test_power_button_optional(self):
        # GUID 대소문자는 무관하다(powercfg 는 대소문자를 구분하지 않는다).
        self.assertIn("7648EFA3-DD9C-4E3E-B05A-7F3DBDB2B9D1", self.body.upper())
        self.assertIn("if ($PowerButtonDoNothing) {", self.body)

    def test_backup_and_restore(self):
        self.assertIn('"/export", $backupFile, $activeGuid', self.body)
        self.assertIn("power-scheme-backup-", self.body)
        self.assertIn('@("/import", $file)', self.body)
        self.assertIn('Get-ChildItem -LiteralPath $stateDir -Filter "power-scheme-backup-*.pow"', self.body)
        self.assertIn('@("/setactive", $newGuid)', self.body)
        self.assertIn('@("/hibernate", "on")', self.body)

    def test_dry_run_changes_nothing(self):
        block = self.body[self.body.index("if ($DryRun) {"):self.body.index("# ---- 백업")]
        self.assertNotIn("& $powercfg", block)
        self.assertIn("아무것도 바꾸지 않았습니다", block)

    def test_warns_about_ups_and_lid(self):
        self.assertIn("UPS", self.body)
        self.assertIn("뚜껑", self.body)


class TestCheckAutostart(unittest.TestCase):
    def setUp(self):
        self.body = _text(CHECK)
        self.code = _strip_ps(self.body)

    def test_read_only(self):
        for forbidden in ("Register-ScheduledTask", "Unregister-ScheduledTask", "/setacvalueindex",
                          "/setdcvalueindex", "/hibernate off", "Set-Content", "Remove-Item"):
            self.assertNotIn(forbidden, self.body, f"점검 스크립트가 상태를 바꿀 수 있음: {forbidden}")

    def test_never_touches_secrets(self):
        for key in ("KIS_APP_KEY", "KIS_APP_SECRET", "KIS_CANO", "APP_SECRET"):
            self.assertNotIn(key, self.body, f"비밀값 이름이 점검 스크립트에 있음: {key}")
        # .env 에서 읽는 키는 세 개뿐이다.
        self.assertIn("^(?:export\\s+)?(KIS_ENV|DRY_RUN|ALLOW_LIVE)\\s*=\\s*(.*)$", self.body,
                      ".env 키 화이트리스트 정규식이 없음")

    def test_checks_three_tasks(self):
        for suffix in ('"-loop"', '"-watchdog"', '"-daily"'):
            self.assertIn(suffix, self.body, f"작업 접미사 확인 없음: {suffix}")
        self.assertIn("Get-ScheduledTask -TaskName $t.Name", self.body)
        self.assertIn("Get-ScheduledTaskInfo -TaskName $t.Name", self.body)

    def test_checks_power_settings(self):
        for alias in ("STANDBYIDLE", "DISKIDLE", "VIDEOIDLE", "RTCWAKE"):
            self.assertIn(f'"{alias}"', self.body, f"{alias} 확인 없음")
        self.assertIn("powercfg.exe /query SCHEME_CURRENT", self.body)
        self.assertIn("hiberfil.sys", self.body)

    def test_checks_pending_and_lock(self):
        self.assertIn("loop-last-run.txt", self.body)
        self.assertIn('live-send-', self.body)
        self.assertIn('"state"\\s*:\\s*"(sending|partial)"', self.body)
        self.assertIn("--reconcile", self.body)

    def test_exit_codes(self):
        self.assertIn("exit 0", self.body)
        self.assertIn("exit 1", self.body)
        self.assertIn("경고", self.body)

    def test_does_not_require_admin(self):
        self.assertNotIn("WindowsBuiltInRole]::Administrator", self.body)


def _ps_literal(body: str, name: str) -> str:
    """ps1 에서 `$Name = '...'` 단일 인용 문자열 값을 읽는다(정규식 이중 구현 방지)."""
    m = re.search(r"^\$" + re.escape(name) + r"\s*=\s*'([^']*)'\s*$", body, re.M)
    assert m, f"{name} 정의를 찾지 못함"
    return m.group(1)


POWER_ALIAS_HEADER_FORMAT = _ps_literal(_text(CHECK), "PowerAliasHeaderFormat")
POWER_BLOCK_END_PATTERN = _ps_literal(_text(CHECK), "PowerBlockEndPattern")
POWER_ACDC_PATTERN = _ps_literal(_text(CHECK), "PowerAcDcPattern")


def parse_power_index(lines, alias):
    """Get-PowerIndex 의 파싱 단계를 그대로 옮긴 참조 구현.

    정규식은 ps1 에서 그대로 읽어 쓰고, 제어 흐름만 옮긴다(PowerShell 실행 없이 검증).
    PowerShell 의 -match 는 대소문자를 가리지 않으므로 헤더·블록 끝 패턴도 re.I 로 본다.
    """
    header = re.compile(POWER_ALIAS_HEADER_FORMAT.replace("{0}", re.escape(alias)), re.I)
    block_end = re.compile(POWER_BLOCK_END_PATTERN, re.I)
    acdc = re.compile(POWER_ACDC_PATTERN)
    start = -1
    for i, line in enumerate(lines):
        if header.search(line):
            start = i
            break
    if start < 0:
        return {"Ac": None, "Dc": None, "Found": False}
    ac = dc = None
    for line in lines[start + 1:]:
        if block_end.search(line):
            break
        m = acdc.search(line)
        if not m:
            continue
        value = int(m.group(2), 16)
        if m.group(1).upper() == "AC":
            if ac is None:
                ac = value
        elif dc is None:
            dc = value
        if ac is not None and dc is not None:
            break
    return {"Ac": ac, "Dc": dc, "Found": ac is not None or dc is not None}


# 집 PC(한국어 Windows 11) powercfg /query SCHEME_CURRENT SUB_VIDEO 실출력 형식.
# 별칭 바로 뒤에 '가능한 최소 설정 0x00000000 / 최대 0xffffffff' 가 먼저 오고,
# 앞 설정(DIMIDLE) 블록도 함께 나온다 — 순서로 읽으면 0 을 AC 로 집는 지점이다.
KOREAN_VIDEO_OUTPUT = """
전원 구성표 GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (균형 조정)
  GUID 별칭: SCHEME_BALANCED
  하위 그룹 GUID: 7516b95f-f776-4464-8c53-06167f40cc99  (디스플레이)
    GUID 별칭: SUB_VIDEO
    전원 설정 GUID: 17aaa29b-8b43-4b94-aafe-35f64daaf1ee  (다음 시간 이후에 디스플레이 어둡게 하기)
      GUID 별칭: DIMIDLE
      가능한 최소 설정: 0x00000000
      가능한 최대 설정: 0xffffffff
      가능한 설정 증가: 0x00000001
      가능한 설정 단위: 초
      현재 AC 전원 설정 색인: 0x0000012c
      현재 DC 전원 설정 색인: 0x00000078
    전원 설정 GUID: 3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e  (다음 시간 이후에 끄기)
      GUID 별칭: VIDEOIDLE
      가능한 최소 설정: 0x00000000
      가능한 최대 설정: 0xffffffff
      가능한 설정 증가: 0x00000001
      가능한 설정 단위: 초
      현재 AC 전원 설정 색인: 0x00000258
      현재 DC 전원 설정 색인: 0x00000000
    전원 설정 GUID: aded5e82-b909-4619-9949-f5d71dac0bcb  (디스플레이 밝기)
      GUID 별칭: VIDEOBRIGHTNESS
      현재 AC 전원 설정 색인: 0x00000064
      현재 DC 전원 설정 색인: 0x0000000c
""".strip().splitlines()

# 영어 Windows 출력(같은 값, DC 5분). AC·DC 줄 순서를 뒤집은 변형도 따로 둔다.
ENGLISH_VIDEO_OUTPUT = """
Power Scheme GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (Balanced)
  GUID Alias: SCHEME_BALANCED
  Subgroup GUID: 7516b95f-f776-4464-8c53-06167f40cc99  (Display)
    GUID Alias: SUB_VIDEO
    Power Setting GUID: 3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e  (Turn off display after)
      GUID Alias: VIDEOIDLE
      Minimum Possible Setting: 0x00000000
      Maximum Possible Setting: 0xffffffff
      Possible Settings increment: 0x00000001
      Possible Settings units: Seconds
    Current AC Power Setting Index: 0x00000258
    Current DC Power Setting Index: 0x0000012c
""".strip().splitlines()


class TestPowerIndexParsing(unittest.TestCase):
    """화면 꺼짐 시간 파싱 — 집 PC에서 '10분'이 '안 함'으로 읽힌 회귀를 막는다."""

    def setUp(self):
        self.body = _text(CHECK)

    def test_korean_10min_is_600_seconds(self):
        got = parse_power_index(KOREAN_VIDEO_OUTPUT, "VIDEOIDLE")
        self.assertTrue(got["Found"])
        self.assertEqual(got["Ac"], 600, "한국어 출력의 AC 0x00000258 은 600초(10분)")
        self.assertEqual(got["Dc"], 0)
        self.assertEqual(got["Ac"] // 60, 10)

    def test_english_10min_is_600_seconds(self):
        got = parse_power_index(ENGLISH_VIDEO_OUTPUT, "VIDEOIDLE")
        self.assertEqual(got["Ac"], 600)
        self.assertEqual(got["Dc"], 300)

    def test_minimum_possible_setting_is_not_read_as_ac(self):
        # 회귀의 핵심: 별칭 다음 첫 0x 값은 '가능한 최소 설정: 0x00000000' 이다.
        got = parse_power_index(KOREAN_VIDEO_OUTPUT, "VIDEOIDLE")
        self.assertNotEqual(got["Ac"], 0, "최소 설정 0x00000000 을 AC 로 읽으면 '안 함'으로 잘못 보고된다")
        self.assertEqual(got["Ac"], 0x00000258)

    def test_never_is_zero_not_missing(self):
        lines = [
            "  GUID 별칭: VIDEOIDLE",
            "  가능한 최소 설정: 0x00000000",
            "  가능한 최대 설정: 0xffffffff",
            "  현재 AC 전원 설정 색인: 0x00000000",
            "  현재 DC 전원 설정 색인: 0x00000000",
        ]
        got = parse_power_index(lines, "VIDEOIDLE")
        self.assertTrue(got["Found"])
        self.assertEqual(got["Ac"], 0)

    def test_dc_first_order_does_not_matter(self):
        lines = [
            "      GUID Alias: VIDEOIDLE",
            "      Current DC Power Setting Index: 0x0000012c",
            "      Current AC Power Setting Index: 0x00000258",
        ]
        got = parse_power_index(lines, "VIDEOIDLE")
        self.assertEqual((got["Ac"], got["Dc"]), (600, 300))

    def test_alias_block_selected_not_first_setting(self):
        # SUB_VIDEO 출력에는 DIMIDLE 블록이 먼저 나온다. VIDEOIDLE 값(600/0)이어야 한다.
        lines = KOREAN_VIDEO_OUTPUT
        dim = parse_power_index(lines, "DIMIDLE")
        self.assertEqual((dim["Ac"], dim["Dc"]), (300, 120))

    def test_block_stops_at_next_setting(self):
        # 다음 설정 블록 값이 섞이지 않는다(VIDEOIDLE 뒤 밝기 0x64/0x0c).
        got = parse_power_index(KOREAN_VIDEO_OUTPUT, "VIDEOIDLE")
        self.assertNotIn(got["Ac"], (100, 0x64))
        self.assertNotIn(got["Dc"], (12, 0x0C))

    def test_no_label_means_not_found_not_wrong_value(self):
        # AC/DC 라벨이 없는 형식이면 값을 지어내지 않고 '읽지 못함'으로 둔다.
        lines = ["  GUID 별칭: VIDEOIDLE", "  가능한 최소 설정: 0x00000000"]
        got = parse_power_index(lines, "VIDEOIDLE")
        self.assertFalse(got["Found"])
        self.assertIsNone(got["Ac"])

    def test_alias_missing_returns_not_found(self):
        got = parse_power_index(KOREAN_VIDEO_OUTPUT, "STANDBYIDLE")
        self.assertFalse(got["Found"])

    def test_uses_label_not_position(self):
        # 순서로 AC·DC 를 정하던 코드가 남아 있으면 안 된다.
        self.assertNotIn("$values", self.body, "값을 순서대로 모으는 $values 배열이 남아 있음")
        self.assertNotIn("$result.Ac = $values[0]", self.body)
        self.assertIn("$PowerAliasHeaderFormat", self.body)
        self.assertIn("$PowerBlockEndPattern", self.body)
        self.assertIn("$PowerAcDcPattern", self.body)
        self.assertIn("$PowerAcDcPattern)", self.body)          # 실제 매칭에 쓰는지
        self.assertRegex(self.body, r"\$m\.Groups\[1\]\.Value\.ToUpperInvariant\(\) -eq \"AC\"")

    def test_label_pattern_matches_both_locales(self):
        acdc = re.compile(POWER_ACDC_PATTERN)
        for line, side, value in (
            ("    Current AC Power Setting Index: 0x00000258", "AC", 600),
            ("    Current DC Power Setting Index: 0x0000012c", "DC", 300),
            ("      현재 AC 전원 설정 색인: 0x00000258", "AC", 600),
            ("      현재 DC 전원 설정 색인: 0x00000000", "DC", 0),
            ("      현재 AC 전원 설정 인덱스: 0x00000258", "AC", 600),
        ):
            m = acdc.search(line)
            self.assertIsNotNone(m, f"라벨 인식 실패: {line!r}")
            self.assertEqual((m.group(1).upper(), int(m.group(2), 16)), (side, value))
        for line in ("      가능한 최소 설정: 0x00000000", "      Maximum Possible Setting: 0xffffffff",
                     "    가능한 설정 증가: 0x00000001"):
            self.assertIsNone(acdc.search(line), f"최소/최대/증가 값 줄을 AC·DC 로 읽음: {line!r}")

    def test_no_int32_overflow(self):
        # 0xffffffff 를 Int32 로 바꾸면 넘침 예외로 점검이 멈춘다 → ToInt64 + try/catch.
        self.assertIn("[Convert]::ToInt64(", self.body)
        self.assertNotIn("ToInt32(", self.body)
        self.assertIn("catch { $value = $null }", self.body)

    def test_reports_minutes_and_unreadable_separately(self):
        self.assertIn('Add-Pass ("AC 화면 끄기: " + $videoText + " (실행은 계속)")', self.body)
        self.assertIn("화면 끄기 시간을 읽지 못했습니다", self.body)
        self.assertIn("하드디스크 끄기 시간을 읽지 못했습니다", self.body)


class TestStructure(unittest.TestCase):
    def test_braces_and_parentheses_balanced(self):
        for p in NEW_SCRIPTS:
            stripped = _strip_ps(_text(p))
            for open_ch, close_ch in (("{", "}"), ("(", ")")):
                depth = 0
                for idx, ch in enumerate(stripped):
                    if ch == open_ch:
                        depth += 1
                    elif ch == close_ch:
                        depth -= 1
                        self.assertGreaterEqual(depth, 0,
                                                f"{p.name}: '{close_ch}' 가 먼저 나옴(문자 오프셋 {idx})")
                self.assertEqual(depth, 0, f"{p.name}: '{open_ch}' 짝이 맞지 않음")

    def test_function_declarations_end_with_brace(self):
        for p in NEW_SCRIPTS:
            for i, line in enumerate(_text(p).splitlines()):
                if re.match(r"^function\s+[A-Za-z-]+", line):
                    self.assertTrue(line.rstrip().endswith("{"),
                                    f"{p.name} {i + 1}행: 함수 선언이 '{{' 로 끝나지 않음 — {line!r}")

    def test_no_here_string_leftovers(self):
        for p in NEW_SCRIPTS:
            body = _text(p)
            self.assertNotIn('@"', body, f"{p.name}: 여기스트링 시작")
            self.assertNotIn('"@', body, f"{p.name}: 여기스트링 끝")

    def test_no_hardcoded_absolute_paths(self):
        for p in NEW_SCRIPTS:
            code = _strip_ps(_text(p))
            self.assertNotIn("C:\\", code, f"{p.name}: 실행 줄에 하드코딩 경로")
            self.assertNotIn("D:\\", code, f"{p.name}: 실행 줄에 하드코딩 경로")
            self.assertNotIn("Users\\", code, f"{p.name}: 사용자 폴더 하드코딩")

    def test_scripts_are_ascii_only_where_required(self):
        # ps1 은 한글을 쓰므로 ASCII 제한 없음. 대신 제어문자(BEL 등)가 섞이지 않았는지 본다.
        for p in NEW_SCRIPTS:
            data = p.read_bytes()
            bad = [b for b in data if b < 0x09]
            self.assertEqual(bad, [], f"{p.name}: 제어문자 포함")


class TestPowerShellParser(unittest.TestCase):
    """tree_sitter + tree_sitter_powershell 이 있는 환경에서만 실제 파서로 문법을 확인한다."""

    def _parser(self):
        try:
            from tree_sitter import Language, Parser  # noqa: WPS433 (선택 의존성)
            import tree_sitter_powershell as tsp
        except Exception:  # pragma: no cover - 의존성 없음
            return None
        try:
            return Parser(Language(tsp.language()))
        except Exception:  # pragma: no cover - 구/신 API 차이
            return None

    def test_parses_without_error(self):
        parser = self._parser()
        if parser is None:
            self.skipTest("tree_sitter_powershell 미설치 — 정적 구조 테스트로 대체")
        for p in NEW_SCRIPTS:
            tree = parser.parse(p.read_bytes())
            self.assertFalse(tree.root_node.has_error, f"{p.name}: PowerShell 파서가 문법 오류를 봤다")


class TestChecklist(unittest.TestCase):
    def setUp(self):
        self.body = CHECKLIST.read_text(encoding="utf-8")

    def test_bios_power_loss(self):
        self.assertIn("BIOS", self.body)
        self.assertIn("AC Power Loss", self.body)
        self.assertIn("Power On", self.body)

    def test_windows_update_active_hours(self):
        self.assertIn("활성 시간", self.body)
        self.assertIn("23:00", self.body)
        self.assertIn("01:00", self.body)

    def test_ups_and_battery(self):
        self.assertIn("UPS", self.body)
        self.assertIn("10분", self.body)

    def test_test_plan_and_reconcile(self):
        self.assertIn("--reconcile", self.body)
        self.assertIn("pending", self.body)
        self.assertIn("이월", self.body)
        self.assertIn("check_autostart.ps1", self.body)

    def test_rollback(self):
        self.assertIn("-Restore", self.body)
        self.assertIn("-Remove", self.body)

    def test_states_linux_limits(self):
        self.assertIn("리눅스", self.body)
        self.assertIn("확인하지 못한", self.body)


class TestReadmeAutostart(unittest.TestCase):
    def setUp(self):
        self.body = README.read_text(encoding="utf-8")

    def test_documents_new_scripts(self):
        for name in ("register_autostart.ps1", "run_watchdog.ps1", "enable_keep_awake.ps1",
                     "check_autostart.ps1", "AUTOSTART-CHECKLIST.md"):
            self.assertIn(name, self.body, f"README 에 {name} 안내가 없음")

    def test_tree_lists_new_scripts(self):
        start = self.body.index("kis-us-dual-mom/")
        tree = self.body[start:]
        tree = tree[:tree.index("\n```")]
        for name in ("register_autostart.ps1", "run_watchdog.ps1", "enable_keep_awake.ps1",
                     "check_autostart.ps1", "test_autostart_scripts.py"):
            self.assertIn(name, tree, f"구성 트리에 {name} 이 없음")

    def test_keeps_safety_line(self):
        self.assertIn("ALLOW_LIVE", self.body)
        self.assertIn("감시자", self.body)


if __name__ == "__main__":
    unittest.main()
