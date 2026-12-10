<#
.SYNOPSIS
  kis-us-dual-mom 집 PC 자동 시작 패키지 — 켜면 실행기가 뜨고(작업 A), 죽으면 감시자가 다시 띄운다(작업 C).

.DESCRIPTION
  관리자 권한으로 1회 실행한다. 이 스크립트가 등록하는 작업은 두 개다.

    작업 A  <접두사>-loop      트리거: 컴퓨터 시작 시 + 로그온 시.
                               동작  : powershell.exe -File scripts\run_loop.ps1 (상주 루프, 제한 시간 없음)
                               설정  : 이미 실행 중이면 새 인스턴스를 시작하지 않음 · 실패하면 10분 간격 3회 재시작 ·
                                       배터리로 돌아도 실행 · 배터리로 바뀌어도 멈추지 않음
    작업 C  <접두사>-watchdog  트리거: 컴퓨터 시작 시 + WatchdogMinutes 분마다 반복.
                               동작  : powershell.exe -File scripts\run_watchdog.ps1 (실행기 생존 확인, 주문 없음)

  일일 실행 작업(평일 DailyTime, scripts\run_daily.ps1)은 이 스크립트가 소유하지 않는다.
  그 작업은 register_task.ps1 이 단독으로 소유한다(역할 중복 방지). 함께 등록하려면 -IncludeDaily.

  실행 계정
    - 기본값은 지금 로그온한 사용자의 대화형 세션(Interactive)이다. 지금 쓰는 방식과 같고,
      상주 루프의 상태 창이 보인다. 로그온해 있지 않으면 작업 A 는 돌지 않는다.
    - -RunWhenLoggedOff 를 주면 S4U(저장된 비밀번호 없이 '사용자가 로그온했는지 여부와 관계없이 실행')로
      등록한다. 로그인 화면에 멈춰 있어도 실행기가 뜨지만, 그 세션에는 창이 보이지 않는다.
      S4U 로 바꾸기 전에 작업 스케줄러 계정 비밀번호 만료 정책을 확인한다(AUTOSTART-CHECKLIST.md).
    - 두 방식 모두 RunLevel Highest 로 등록한다(절전·전원 설정을 바꾸는 스크립트가 아니므로 필수는 아니다).

  안전선
    - 이 스크립트는 .env 를 읽거나 바꾸지 않는다. DRY_RUN·ALLOW_LIVE 잠금은 그대로다.
    - 감시자는 run_loop.ps1 만 다시 띄우고 run_daily.ps1 을 직접 부르지 않는다(주문 횟수를 늘리지 않음).
    - 등록은 -Force 로 덮어쓴다. 같은 이름의 작업이 있으면 이 정의로 교체된다.

.PARAMETER TaskPrefix
  작업 이름 접두사. 기본 "kis-us-dual-mom" → 작업 A "kis-us-dual-mom-loop", 작업 C "kis-us-dual-mom-watchdog",
  일일 작업 "kis-us-dual-mom-daily".

.PARAMETER Python
  run_loop.ps1 에 넘길 파이썬 실행 파일. 기본 "python". PATH 에 없으면 절대 경로를 준다.

.PARAMETER LogDir
  로그 폴더. 비우면 kis-us-dual-mom\logs. run_loop.ps1·run_watchdog.ps1 에 그대로 넘긴다.

.PARAMETER WatchdogMinutes
  감시자 반복 주기(분). 기본 5.

.PARAMETER DailyTime
  -IncludeDaily 로 register_task.ps1 에 넘길 일일 실행 시각("HH:mm"). 기본 23:40.

.PARAMETER IncludeDaily
  일일 실행 작업도 register_task.ps1 으로 함께 등록한다.

.PARAMETER RunWhenLoggedOff
  작업 A·C 를 S4U(로그온 여부와 관계없이 실행)로 등록한다. 기본은 Interactive.

.PARAMETER Preview
  등록하지 않고 정의만 출력한다. 관리자 권한이 없어도 된다.

.PARAMETER Remove
  이 패키지가 만든 작업 A·C 를 해제한다. -IncludeDaily 를 함께 주면 일일 작업도 해제한다.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\register_autostart.ps1 -Preview

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\register_autostart.ps1 -Python "C:\Python312\python.exe"

.EXAMPLE
  # 로그온 여부와 관계없이 실행 + 일일 작업까지 함께
  powershell -ExecutionPolicy Bypass -File .\scripts\register_autostart.ps1 -RunWhenLoggedOff -IncludeDaily

.EXAMPLE
  # 해제
  powershell -ExecutionPolicy Bypass -File .\scripts\register_autostart.ps1 -Remove
#>
[CmdletBinding()]
param(
    [string]$TaskPrefix = "kis-us-dual-mom",
    [string]$Python = "python",
    [string]$LogDir = "",
    [ValidateRange(1, 60)]
    [int]$WatchdogMinutes = 5,
    [ValidatePattern('^\d{2}:\d{2}$')]
    [string]$DailyTime = "23:40",
    [switch]$IncludeDaily,
    [switch]$RunWhenLoggedOff,
    [switch]$Preview,
    [switch]$Remove
)

$ErrorActionPreference = "Stop"

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$identityName = $identity.Name

# ---- 관리자 확인 (-Preview 는 권한 없이 정의만 본다) ----------------------
if (-not $Preview) {
    $principalNow = New-Object Security.Principal.WindowsPrincipal($identity)
    if (-not $principalNow.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw "관리자 권한이 필요합니다. PowerShell 을 '관리자로 실행'한 뒤 다시 실행하세요."
    }
}

# ---- 경로 ---------------------------------------------------------------
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..\..")).Path
$appDir = Join-Path $repoRoot "kis-us-dual-mom"
$loopScript = Join-Path $PSScriptRoot "run_loop.ps1"
$watchdogScript = Join-Path $PSScriptRoot "run_watchdog.ps1"
$dailyScript = Join-Path $PSScriptRoot "run_daily.ps1"
$registerDaily = Join-Path $PSScriptRoot "register_task.ps1"
foreach ($p in @($appDir, $loopScript, $watchdogScript, $dailyScript)) {
    if (-not (Test-Path -LiteralPath $p)) { throw "경로를 찾지 못했습니다: $p" }
}
if (-not $LogDir) { $LogDir = Join-Path $appDir "logs" }

$loopTaskName = $TaskPrefix + "-loop"
$watchdogTaskName = $TaskPrefix + "-watchdog"
$dailyTaskName = $TaskPrefix + "-daily"

# ---- 해제 ---------------------------------------------------------------
if ($Remove) {
    $targets = @($loopTaskName, $watchdogTaskName)
    if ($IncludeDaily) { $targets += $dailyTaskName }
    foreach ($name in $targets) {
        $task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
        if ($null -eq $task) {
            Write-Host ("없음    : " + $name)
            continue
        }
        Unregister-ScheduledTask -TaskName $name -Confirm:$false
        Write-Host ("해제    : " + $name)
    }
    Write-Host ""
    Write-Host "전원·절전 설정은 건드리지 않았습니다. 되돌리려면 enable_keep_awake.ps1 -Restore."
    Write-Host "상주 루프가 지금 떠 있으면 그 창은 직접 닫으세요(작업 해제는 실행 중인 프로세스를 끝내지 않습니다)."
    return
}

if (-not (Get-Command Register-ScheduledTask -ErrorAction SilentlyContinue)) {
    throw "작업 스케줄러 명령(Register-ScheduledTask)을 찾지 못했습니다. Windows PowerShell 에서 실행하세요."
}
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

# ---- 실행 인자 -----------------------------------------------------------
$psExe = "powershell.exe"
if ($env:SystemRoot) {
    $candidate = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
    if (Test-Path -LiteralPath $candidate) { $psExe = $candidate }
}
$loopArgs = '-NoProfile -ExecutionPolicy Bypass -File "{0}" -Python "{1}"' -f $loopScript, $Python
if ($LogDir) { $loopArgs += (' -LogDir "{0}"' -f $LogDir) }
$watchdogArgs = '-NoProfile -ExecutionPolicy Bypass -File "{0}" -Python "{1}"' -f $watchdogScript, $Python
if ($LogDir) { $watchdogArgs += (' -LogDir "{0}"' -f $LogDir) }

# ---- 작업 A 정의 ---------------------------------------------------------
$loopAction = New-ScheduledTaskAction -Execute $psExe -Argument $loopArgs -WorkingDirectory $appDir
$loopTriggers = @(
    (New-ScheduledTaskTrigger -AtStartup),
    (New-ScheduledTaskTrigger -AtLogOn)
)
$loopSettings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 10)
# 상주 루프는 '놓친 실행을 나중에 따라잡기'를 쓰지 않는다(밤이 지난 실행을 낮에 보내지 않게).
$loopSettings.StartWhenAvailable = $false
$loopSettings.WakeToRun = $false

# ---- 작업 C 정의 ---------------------------------------------------------
$watchdogAction = New-ScheduledTaskAction -Execute $psExe -Argument $watchdogArgs -WorkingDirectory $appDir
$watchdogStart = [datetime]::Today.AddMinutes(1)
$watchdogInterval = New-TimeSpan -Minutes $WatchdogMinutes
try {
    # RepetitionDuration [TimeSpan]::MaxValue 는 일부 Windows 판에서 범위 오류가 난다.
    $repeatTrigger = New-ScheduledTaskTrigger -Once -At $watchdogStart `
        -RepetitionInterval $watchdogInterval `
        -RepetitionDuration ([TimeSpan]::MaxValue - [TimeSpan]::FromSeconds(1))
}
catch {
    $repeatTrigger = New-ScheduledTaskTrigger -Once -At $watchdogStart `
        -RepetitionInterval $watchdogInterval `
        -RepetitionDuration (New-TimeSpan -Days 3650)
}
$repeatTrigger.Repetition.StopAtDurationEnd = $false
$watchdogTriggers = @(
    (New-ScheduledTaskTrigger -AtStartup),
    $repeatTrigger
)
$watchdogSettings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 5) `
    -MultipleInstances IgnoreNew `
    -RestartCount 2 `
    -RestartInterval (New-TimeSpan -Minutes 5)
$watchdogSettings.StartWhenAvailable = $true
$watchdogSettings.WakeToRun = $false

# ---- 실행 계정 -----------------------------------------------------------
$logonType = "Interactive"
$logonText = "지금 로그온한 사용자(Interactive) — 로그온해 있어야 실행"
if ($RunWhenLoggedOff) {
    $logonType = "S4U"
    $logonText = "S4U — 로그온 여부와 관계없이 실행(창은 보이지 않음, 비밀번호 저장 안 함)"
}
$taskPrincipal = New-ScheduledTaskPrincipal -UserId $identityName -LogonType $logonType -RunLevel Highest

# ---- 미리보기 -----------------------------------------------------------
if ($Preview) {
    Write-Host "==== 등록 예정 (미리보기 — 아무것도 등록하지 않았습니다) ===="
    Write-Host ("  작업 A : " + $loopTaskName)
    Write-Host ("    실행  : " + $psExe + " " + $loopArgs)
    Write-Host ("    폴더  : " + $appDir)
    Write-Host ("    트리거: 컴퓨터 시작 시 + 로그온 시")
    Write-Host ("    설정  : 제한시간 없음 · 중복 인스턴스 무시 · 실패 시 10분 간격 3회")
    Write-Host ("  작업 C : " + $watchdogTaskName)
    Write-Host ("    실행  : " + $psExe + " " + $watchdogArgs)
    Write-Host ("    트리거: 컴퓨터 시작 시 + " + $WatchdogMinutes + "분마다 반복")
    Write-Host ("    설정  : 제한시간 5분 · 중복 인스턴스 무시")
    Write-Host ("  계정  : " + $identityName + " · " + $logonText)
    Write-Host ("  로그  : " + (Join-Path $LogDir "watchdog-YYYY-MM-DD.log") + " · loop-YYYY-MM-DD.log")
    if ($IncludeDaily) {
        Write-Host ("  일일  : " + $dailyTaskName + " — register_task.ps1 -Time " + $DailyTime + " 로 함께 등록")
    }
    Write-Host ""
    Write-Host "등록하려면 -Preview 없이 관리자 권한으로 다시 실행하세요."
    return
}

# ---- 등록 ---------------------------------------------------------------
Register-ScheduledTask -TaskName $loopTaskName `
    -Action $loopAction -Trigger $loopTriggers -Settings $loopSettings -Principal $taskPrincipal `
    -Description ("kis-us-dual-mom 상주 실행 루프 (시작·로그온 시, 평일 23:40 KST 1일 1회 계획/전송 판단은 run_daily.ps1)") `
    -Force | Out-Null
Write-Host ("등록 완료: " + $loopTaskName)

Register-ScheduledTask -TaskName $watchdogTaskName `
    -Action $watchdogAction -Trigger $watchdogTriggers -Settings $watchdogSettings -Principal $taskPrincipal `
    -Description ("kis-us-dual-mom 감시자 (" + $WatchdogMinutes + "분마다 실행기 생존 확인, 죽으면 재기동, 주문 없음)") `
    -Force | Out-Null
Write-Host ("등록 완료: " + $watchdogTaskName)

# ---- 일일 작업(선택) -----------------------------------------------------
if ($IncludeDaily) {
    if (-not (Test-Path -LiteralPath $registerDaily)) {
        throw "register_task.ps1 을 찾지 못했습니다: $registerDaily"
    }
    & $registerDaily -Time $DailyTime -TaskName $dailyTaskName -Python $Python -LogDir $LogDir
}
else {
    Write-Host ""
    Write-Host "일일 실행 작업(작업 B)은 등록하지 않았습니다. 따로 등록하세요:"
    Write-Host ("  powershell -ExecutionPolicy Bypass -File `"" + $registerDaily + "`" -Time " + $DailyTime + " -Python `"" + $Python + "`"")
}

# ---- 요약 ---------------------------------------------------------------
Write-Host ""
Write-Host "==== 등록 상태 ===="
foreach ($name in @($loopTaskName, $watchdogTaskName)) {
    $task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if ($null -eq $task) {
        Write-Host ("  " + $name + " : 없음")
        continue
    }
    Write-Host ("  " + $name + " : " + $task.State)
    try {
        $info = Get-ScheduledTaskInfo -TaskName $name -ErrorAction Stop
        Write-Host ("    마지막 실행: " + $info.LastRunTime + " · 결과 " + $info.LastTaskResult + " · 다음 실행: " + $info.NextRunTime)
    }
    catch { }
}

Write-Host ""
Write-Host "==== 다음 단계 ===="
Write-Host "  1) 절전·최대절전 해제 (관리자): powershell -ExecutionPolicy Bypass -File .\scripts\enable_keep_awake.ps1"
Write-Host "  2) BIOS 전원 복구·Windows 업데이트 활성시간·UPS 등 수동 설정: .\scripts\AUTOSTART-CHECKLIST.md"
Write-Host "  3) 등록 확인: powershell -ExecutionPolicy Bypass -File .\scripts\check_autostart.ps1"
Write-Host "  4) 첫 검증은 전송 없이: Start-ScheduledTask -TaskName '$loopTaskName' 후 상태 창/로그 확인"
Write-Host ""
Write-Host "안전선: 이 패키지는 .env 를 바꾸지 않습니다. ALLOW_LIVE 가 없으면 run_daily.ps1 이 --plan 으로 내려갑니다."
Write-Host "        감시자는 run_loop.ps1 만 다시 띄우며 run_daily.ps1 을 직접 부르지 않습니다(주문 횟수 그대로)."
