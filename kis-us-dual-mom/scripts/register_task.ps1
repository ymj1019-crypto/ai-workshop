<#
.SYNOPSIS
  kis-us-dual-mom 일일 실행(평일 23:40 KST)을 Windows 작업 스케줄러에 등록한다.

.DESCRIPTION
  관리자 권한으로 1회 실행한다. 작업 이름은 기본 kis-us-dual-mom-daily.
    - 실행: powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\run_daily.ps1
    - 작업 디렉터리: <저장소>\kis-us-dual-mom
    - 트리거: 매주 월~금 23:40 (이 PC 의 현지 시각 = KST)
    - 조건: 컴퓨터가 켜져 있고 사용자가 로그온해 있을 때만 실행(LogonType Interactive).
            놓친 실행을 나중에 따라잡지 않는다(StartWhenAvailable 미사용).
            절전 상태에서는 기본적으로 깨우지 않는다. 깨우게 하려면 -Wake.
    - 로그: <LogDir>\YYYY-MM-DD.log (기본 kis-us-dual-mom\logs)
  실행 자체는 run_daily.ps1 이 한다. ALLOW_LIVE 가 없으면 그 스크립트가 --plan 으로 내려간다.

.PARAMETER Time
  실행 시각 "HH:mm" (24시간). 기본 23:40.

.PARAMETER TaskName
  작업 이름. 기본 kis-us-dual-mom-daily.

.PARAMETER Python
  파이썬 실행 파일. run_daily.ps1 에 그대로 넘긴다. 예: "C:\Python312\python.exe"

.PARAMETER LogDir
  로그 폴더. 기본 kis-us-dual-mom\logs

.PARAMETER Wake
  절전 상태여도 PC 를 깨워서 실행한다(기본은 깨우지 않음).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\register_task.ps1

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\register_task.ps1 -Time "23:45" -Wake

.EXAMPLE
  # 해제
  Unregister-ScheduledTask -TaskName "kis-us-dual-mom-daily" -Confirm:$false
#>
[CmdletBinding()]
param(
    [ValidatePattern('^\d{2}:\d{2}$')]
    [string]$Time = "23:40",
    [string]$TaskName = "kis-us-dual-mom-daily",
    [string]$Python = "python",
    [string]$LogDir = "",
    [switch]$Wake
)

$ErrorActionPreference = "Stop"

# ---- 관리자 확인 ---------------------------------------------------------
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principalNow = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principalNow.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "관리자 권한이 필요합니다. PowerShell 을 '관리자로 실행'한 뒤 다시 실행하세요."
}

# ---- 경로 ---------------------------------------------------------------
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..\..")).Path
$appDir = Join-Path $repoRoot "kis-us-dual-mom"
$runScript = Join-Path $PSScriptRoot "run_daily.ps1"
foreach ($p in @($appDir, $runScript)) {
    if (-not (Test-Path -LiteralPath $p)) { throw "경로를 찾지 못했습니다: $p" }
}
if (-not $LogDir) { $LogDir = Join-Path $appDir "logs" }
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

# 시각 해석("23:40" → 오늘 23:40) — 문자열을 DateTime 으로 바로 넘기지 않는다.
$at = [datetime]::Today.Add([timespan]::Parse($Time))

# ---- 작업 정의 -----------------------------------------------------------
$arguments = '-NoProfile -ExecutionPolicy Bypass -File "{0}" -Python "{1}" -LogDir "{2}"' -f `
    $runScript, $Python, $LogDir

$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $arguments -WorkingDirectory $appDir
$trigger = New-ScheduledTaskTrigger -Weekly `
    -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At $at
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30)
# StartWhenAvailable 는 쓰지 않는다 — 놓친 실행을 다음날 낮에 따라잡아
# 엉뚱한 시각에 주문이 나가는 것을 막는다(그날은 수동으로 돌린다).
$settings.WakeToRun = [bool]$Wake          # 기본: 깨우지 않음(켜져 있을 때만 실행)
$taskPrincipal = New-ScheduledTaskPrincipal -UserId $identity.Name -LogonType Interactive -RunLevel Highest

Register-ScheduledTask -TaskName $TaskName `
    -Action $action -Trigger $trigger -Settings $settings -Principal $taskPrincipal `
    -Description "kis-us-dual-mom 일일 실행 (평일 $Time, ALLOW_LIVE 없으면 계획만)" `
    -Force | Out-Null

Write-Host "등록 완료: $TaskName"
Write-Host "  실행 시각: 매주 월~금 $Time"
Write-Host "  작업 디렉터리: $appDir"
Write-Host "  스크립트: $runScript"
Write-Host "  로그: $(Join-Path $LogDir 'YYYY-MM-DD.log')"
Write-Host "  절전 해제: $([bool]$Wake)  (깨우려면 -Wake 로 다시 등록)"
Write-Host "  ALLOW_LIVE 가 .env 에 없으면 run_daily.ps1 이 --plan 으로 내려갑니다."
Write-Host ""
Write-Host "지금 한 번 실행:  Start-ScheduledTask -TaskName '$TaskName'"
Write-Host "상태 보기:        Get-ScheduledTask -TaskName '$TaskName' | Format-List"
Write-Host "해제:             Unregister-ScheduledTask -TaskName '$TaskName' -Confirm:`$false"
