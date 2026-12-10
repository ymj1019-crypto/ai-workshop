<#
.SYNOPSIS
  kis-us-dual-mom 감시자 — 상시 실행 루프가 살아 있는지 보고, 죽으면 다시 띄운다.

.DESCRIPTION
  이 스크립트는 주문을 보내지 않는다. 하는 일은 딱 세 가지다.
    - 60초마다 실행기(run_loop.ps1)가 살아 있는지 본다.
    - 죽었으면 다시 띄운다. 이미 떠 있으면 건드리지 않는다.
    - 시작한 시각, 다시 띄운 시각, 실패한 시각만 로그에 남긴다.

  살아 있는지 판단하는 기준은 두 가지다.
    - run_loop.ps1을 실행 중인 파워셸 프로세스가 있는가.
    - 루프 로그(logs/loop-YYYY-MM-DD.log)가 최근 5분 안에 갱신되었는가.
  둘 중 하나라도 살아 있으면 실행기가 살아 있는 것으로 본다.
  둘 다 없으면 죽은 것으로 보고 다시 띄운다.

  감시자 자체는 윈도우 작업 스케줄러에 등록한다. "컴퓨터 시작 시"에 뜨고,
  작업 스케줄러가 감시자를 다시 띄운다. 감시자는 실행기만 감시하고,
  작업 스케줄러는 감시자만 감시한다.

  인코딩
    - 이 파일은 UTF-8 with BOM + CRLF다. Windows PowerShell 5.1이 한글을
      깨지 않고 읽는다.

.PARAMETER PollSeconds
  살아 있는지 확인하는 주기(초). 기본 60.

.PARAMETER StaleMinutes
  루프 로그가 이 시간(분) 안에 갱신되지 않으면 죽은 것으로 본다. 기본 5.

.PARAMETER LoopScript
  다시 띄울 실행기 스크립트. 기본값은 이 스크립트 옆의 run_loop.ps1.

.PARAMETER LogDir
  감시자 로그 폴더. 비우면 kis-us-dual-mom/logs.

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_watchdog.ps1

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_watchdog.ps1 -PollSeconds 30 -StaleMinutes 5
#>
[CmdletBinding()]
param(
    [ValidateRange(10, 3600)]
    [int]$PollSeconds = 60,
    [ValidateRange(1, 60)]
    [int]$StaleMinutes = 5,
    [string]$LoopScript = "",
    [string]$LogDir = ""
)

$ErrorActionPreference = "Stop"

# ---- 위치 ----------------------------------------------------------------
$appDir = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
if (-not (Test-Path -LiteralPath (Join-Path $appDir "runner.py"))) {
    throw "runner.py 를 찾지 못했습니다: $appDir"
}

if (-not $LoopScript) { $LoopScript = Join-Path $PSScriptRoot "run_loop.ps1" }
if (-not (Test-Path -LiteralPath $LoopScript)) {
    throw "실행기 스크립트를 찾지 못했습니다: $LoopScript"
}

if (-not $LogDir) { $LogDir = Join-Path $appDir "logs" }
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

# ---- 시간대 --------------------------------------------------------------
# 시스템 표준시간대가 무엇이든 한국 표준시(KST)로 변환한다.
$kstZone = $null
foreach ($zoneId in @("Korea Standard Time", "Asia/Seoul")) {
    try {
        $kstZone = [System.TimeZoneInfo]::FindSystemTimeZoneById($zoneId)
        break
    }
    catch { $kstZone = $null }
}
if ($null -eq $kstZone) {
    throw "KST 시간대를 찾지 못했습니다 (Korea Standard Time / Asia/Seoul)."
}

function Get-KstNow {
    return [System.TimeZoneInfo]::ConvertTimeFromUtc([datetime]::UtcNow, $kstZone)
}

function Write-WatchdogLog {
    param([string]$Text)
    try {
        $file = Join-Path $LogDir ("watchdog-" + (Get-KstNow).ToString("yyyy-MM-dd") + ".log")
        $line = "[{0}] {1}" -f (Get-KstNow).ToString("yyyy-MM-dd HH:mm:ss"), $Text
        Add-Content -LiteralPath $file -Value $line -Encoding utf8
    }
    catch { }
}

function Test-LoopProcess {
    # run_loop.ps1을 명령줄에 가진 파워셸 프로세스가 있는가.
    try {
        $procs = Get-CimInstance -ClassName Win32_Process -Filter "Name='powershell.exe'" -ErrorAction Stop
        foreach ($p in $procs) {
            if ($null -ne $p.CommandLine -and $p.CommandLine -like "*run_loop.ps1*") {
                return $true
            }
        }
    }
    catch {
        # 프로세스 조회가 실패하면 "살아 있다"고 단정하지 않는다.
        # 로그 갱신 여부로 다시 판단하게 false를 돌려준다.
        return $false
    }
    return $false
}

function Test-LoopLogFresh {
    param([int]$StaleMinutes)
    # 오늘 루프 로그가 최근 StaleMinutes 안에 갱신되었는가.
    $today = (Get-KstNow).ToString("yyyy-MM-dd")
    $loopLog = Join-Path $LogDir ("loop-" + $today + ".log")
    if (-not (Test-Path -LiteralPath $loopLog)) { return $false }
    try {
        $lastWrite = (Get-Item -LiteralPath $loopLog).LastWriteTimeUtc
        $age = ([datetime]::UtcNow - $lastWrite).TotalMinutes
        return ($age -le $StaleMinutes)
    }
    catch { return $false }
}

function Test-LoopAlive {
    param([int]$StaleMinutes)
    if (Test-LoopProcess) { return $true }
    if (Test-LoopLogFresh -StaleMinutes $StaleMinutes) { return $true }
    return $false
}

function Start-Loop {
    $psExe = "powershell.exe"
    if ($env:SystemRoot) {
        $candidate = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
        if (Test-Path -LiteralPath $candidate) { $psExe = $candidate }
    }
    $arguments = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $LoopScript)
    # 창을 띄워서 시작한다. 창이 떠 있어야 사람이 상태를 볼 수 있다.
    # 주문은 실행기가 정해진 시각에만 보내고, 감시자는 주문을 보내지 않는다.
    Start-Process -FilePath $psExe -ArgumentList $arguments -WindowStyle Normal
}

# ---- 본 루프 -------------------------------------------------------------
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
Write-WatchdogLog ("watchdog start | loop={0} | poll={1}s | stale={2}m" -f $LoopScript, $PollSeconds, $StaleMinutes)

while ($true) {
    try {
        if (Test-LoopAlive -StaleMinutes $StaleMinutes) {
            # 살아 있다. 아무것도 하지 않는다.
        }
        else {
            Write-WatchdogLog "loop dead — restarting run_loop.ps1"
            try {
                Start-Loop
                Write-WatchdogLog "loop restarted"
            }
            catch {
                Write-WatchdogLog ("restart failed: " + $_.Exception.Message)
            }
        }
    }
    catch {
        Write-WatchdogLog ("watchdog error: " + $_.Exception.Message)
    }
    Start-Sleep -Seconds $PollSeconds
}
