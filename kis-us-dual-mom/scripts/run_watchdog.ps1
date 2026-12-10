<#
.SYNOPSIS
  kis-us-dual-mom 감시자 — 실행기(상주 루프)가 살아 있는지 보고, 죽었으면 다시 띄운다. 주문은 하지 않는다.

.DESCRIPTION
  작업 스케줄러가 WatchdogMinutes 분마다 이 스크립트를 부른다(register_autostart.ps1 가 등록).
  한 번 불릴 때 한 번만 판단하고 끝난다(스스로 도는 루프가 아니다).

  판단 순서
    1) run_loop.ps1 프로세스가 떠 있는가(명령줄에 run_loop.ps1 이 있는 powershell.exe/pwsh.exe).
       떠 있으면 아무것도 하지 않는다(정상).
    2) 떠 있지 않으면 안전 보류를 먼저 본다.
       - state\loop-last-run.txt 의 종료코드가 'pending' 이고 날짜가 오늘 → 실행 도중에 창이 닫히거나
         컴퓨터가 꺼진 상태다. 이때 다시 띄우면 그날 실행을 다시 시도하게 되므로 자동 재기동하지 않는다.
         대신 state\watchdog-alert.txt 에 '--reconcile 로 접수 여부를 먼저 확인하라'고 남긴다.
       - 오늘 전송 락(state\live-send-YYYY-MM-DD.lock)이 state=sending/partial 이면 접수 여부가
         확인되지 않은 주문이 있다는 뜻이다. 같은 이유로 자동 재기동하지 않는다.
    3) 안전 보류가 없으면 다시 띄운다.
       - 작업 <접두사>-loop 이 등록돼 있으면 Start-ScheduledTask 로 띄운다(스케줄러 상태와 일치).
       - 그래도 프로세스가 없으면 powershell.exe -File run_loop.ps1 을 직접 시작한다.
       - 재기동 뒤 프로세스가 실제로 떴는지 다시 확인해 로그에 남긴다.

  하지 않는 것
    - run_daily.ps1 을 직접 부르지 않는다 → 감시자가 주문 횟수를 늘리지 않는다.
    - .env 를 읽거나 쓰지 않는다 → DRY_RUN·ALLOW_LIVE 잠금을 건드리지 않는다.
    - 전송 락을 지우지 않는다 → 중복 전송 방지는 runner.py 소관 그대로다.

  로그
    logs\watchdog-YYYY-MM-DD.log (KST 날짜). 정상 확인은 -Verbose 일 때만 남기고,
    재기동·보류·오류는 항상 남긴다.

  종료코드
    0 정상(실행기 살아 있음 또는 재기동 성공)
    1 실행기 없음(점검 모드) · 조회 실패 · 재기동 실패
    3 안전 보류(pending 또는 sending/partial 락) — 사람이 --reconcile 로 확인해야 한다

.PARAMETER Python
  run_loop.ps1 에 넘길 파이썬 실행 파일. 기본 "python".

.PARAMETER LogDir
  로그 폴더. 비우면 kis-us-dual-mom\logs.

.PARAMETER LoopTaskName
  다시 띄울 때 먼저 시도할 작업 스케줄러 작업 이름. 기본 "kis-us-dual-mom-loop".

.PARAMETER NoRestart
  점검만 한다(죽어 있어도 다시 띄우지 않음). 종료코드 1.

.PARAMETER Plan
  다시 띄울 때 run_loop.ps1 에 -Plan 을 준다(전송 없는 점검용). 실전 검증이 끝나기 전 임시 시험에만 쓴다.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\run_watchdog.ps1 -Verbose

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\run_watchdog.ps1 -NoRestart
#>
[CmdletBinding()]
param(
    [string]$Python = "python",
    [string]$LogDir = "",
    [string]$LoopTaskName = "kis-us-dual-mom-loop",
    [switch]$NoRestart,
    [switch]$Plan
)

$ErrorActionPreference = "Stop"

# ---- 위치 ----------------------------------------------------------------
$appDir = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
if (-not (Test-Path -LiteralPath (Join-Path $appDir "runner.py"))) {
    throw "runner.py 를 찾지 못했습니다: $appDir"
}
$loopScript = Join-Path $PSScriptRoot "run_loop.ps1"
if (-not (Test-Path -LiteralPath $loopScript)) {
    throw "실행기 스크립트를 찾지 못했습니다: $loopScript"
}

$stateDir = Join-Path $appDir "state"
New-Item -ItemType Directory -Force -Path $stateDir | Out-Null
$logDirPath = if ($LogDir) { $LogDir } else { Join-Path $appDir "logs" }
New-Item -ItemType Directory -Force -Path $logDirPath | Out-Null

$lastRunFile = Join-Path $stateDir "loop-last-run.txt"
$alertFile = Join-Path $stateDir "watchdog-alert.txt"

# ---- 시간대 --------------------------------------------------------------
# 로그 파일 이름의 날짜를 KST 로 맞춘다(집 PC 표준시간대가 서울이 아니어도 loop 로그와 같은 날짜).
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
    $now = Get-KstNow
    $file = Join-Path $logDirPath ("watchdog-" + $now.ToString("yyyy-MM-dd") + ".log")
    $line = "[{0}] {1}" -f $now.ToString("yyyy-MM-dd HH:mm:ss"), $Text
    try {
        Add-Content -LiteralPath $file -Value $line -Encoding utf8
    }
    catch { }
}

function Get-LoopProcesses {
    # 명령줄까지 봐야 '상주 루프'와 '다른 powershell 창'을 구분할 수 있다.
    $found = @()
    foreach ($exeName in @("powershell.exe", "pwsh.exe")) {
        $filter = "Name='" + $exeName + "'"
        $procs = @()
        try {
            $procs = @(Get-CimInstance -ClassName Win32_Process -Filter $filter -ErrorAction Stop)
        }
        catch {
            throw ("프로세스 목록을 읽지 못했습니다(CIM 조회 실패): " + $_.Exception.Message)
        }
        foreach ($p in $procs) {
            if ($null -eq $p.CommandLine) { continue }
            if ($p.CommandLine -notlike "*run_loop.ps1*") { continue }
            if ($p.ProcessId -eq $PID) { continue }
            $found += $p
        }
    }
    return $found
}

function Read-LastRun {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    $raw = Get-Content -LiteralPath $Path -Encoding UTF8 -TotalCount 1
    if (-not $raw) { return $null }
    $parts = ([string]$raw).Trim() -split '\|'
    if ($parts.Count -lt 5) { return $null }
    return [pscustomobject]@{
        Date   = [string]$parts[0]
        Time   = [string]$parts[1]
        Code   = [string]$parts[2]
        Mode   = [string]$parts[3]
        Source = [string]$parts[4]
    }
}

function Test-UnresolvedSend {
    param([string]$LockPath)
    if (-not (Test-Path -LiteralPath $LockPath)) { return $false }
    $text = ""
    try { $text = Get-Content -LiteralPath $LockPath -Raw -Encoding UTF8 } catch { return $false }
    if (-not $text) { return $false }
    if ($text -match '"state"\s*:\s*"(sending|partial)"') { return $true }
    return $false
}

# ---- 1) 실행기 생존 확인 --------------------------------------------------
$now = Get-KstNow
$todayText = $now.ToString("yyyy-MM-dd")
Write-Verbose ("감시 시작 " + $now.ToString("yyyy-MM-dd HH:mm:ss") + " KST")

try {
    $loopProcs = @(Get-LoopProcesses)
}
catch {
    Write-WatchdogLog ("ERROR | " + $_.Exception.Message + " | 중복 실행을 피하려고 재기동하지 않습니다")
    exit 1
}

if ($loopProcs.Count -gt 0) {
    $pids = ($loopProcs | ForEach-Object { [string]$_.ProcessId }) -join ","
    Write-Verbose ("실행기 살아 있음 pid=" + $pids)
    if (Test-Path -LiteralPath $alertFile) {
        Remove-Item -LiteralPath $alertFile -Force -ErrorAction SilentlyContinue
        Write-WatchdogLog ("RECOVER | 실행기 정상 확인 (pid=" + $pids + ") — 이전 경고를 지웠습니다")
    }
    exit 0
}

# ---- 2) 안전 보류 확인 ----------------------------------------------------
$lastRun = Read-LastRun -Path $lastRunFile
$pendingToday = ($null -ne $lastRun -and $lastRun.Code -eq "pending" -and $lastRun.Date -eq $todayText)
$lockPath = Join-Path $stateDir ("live-send-" + $todayText + ".lock")
$lockUnresolved = Test-UnresolvedSend -LockPath $lockPath

if ($pendingToday -or $lockUnresolved) {
    $why = @()
    if ($pendingToday) { $why += ("마지막 실행이 pending (시작 " + $lastRun.Date + " " + $lastRun.Time + " KST, 모드 " + $lastRun.Mode + ")") }
    if ($lockUnresolved) { $why += ("오늘 전송 락이 sending/partial: " + $lockPath) }
    $reason = $why -join " / "
    $message = "HOLD | 실행기가 없지만 자동 재기동하지 않습니다 — " + $reason + " | 접수 여부를 확인하세요: cd kis-us-dual-mom; python runner.py --reconcile | 확인 뒤 수동으로 실행기를 띄우세요"
    Write-WatchdogLog $message
    $stamp = $now.ToString("yyyy-MM-dd HH:mm:ss")
    try {
        Set-Content -LiteralPath $alertFile -Encoding utf8 -Value @(
            ("[" + $stamp + " KST] 감시자 보류 — " + $reason),
            "자동 재기동하지 않았습니다. 실행 도중 중단이거나 결과 미확인 주문이 있을 수 있습니다.",
            "1) cd kis-us-dual-mom",
            "2) python runner.py --reconcile",
            "3) 접수·미체결을 확인한 뒤 실행기를 직접 띄우거나 다음 정기 실행을 기다리세요.",
            "   놓친 실행을 다음 날로 이월하지 않는 규칙에 따라 자동 재전송은 하지 않습니다."
        )
    }
    catch { }
    exit 3
}

# ---- 3) 재기동 -----------------------------------------------------------
if ($NoRestart) {
    Write-WatchdogLog ("MISSING | 실행기 프로세스 없음 — -NoRestart 라 재기동하지 않았습니다")
    exit 1
}

$psExe = "powershell.exe"
if ($env:SystemRoot) {
    $candidate = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
    if (Test-Path -LiteralPath $candidate) { $psExe = $candidate }
}

$started = $false
$viaText = ""
$task = $null
try { $task = Get-ScheduledTask -TaskName $LoopTaskName -ErrorAction SilentlyContinue } catch { $task = $null }
# -Plan 이면 작업에 고정된 인자(auto) 대신 직접 띄워 -Plan 을 실제로 적용한다.
if ($null -ne $task -and -not $Plan) {
    try {
        Start-ScheduledTask -TaskName $LoopTaskName -ErrorAction Stop
        $viaText = "작업 " + $LoopTaskName
        Start-Sleep -Seconds 5
        $afterTask = @(Get-LoopProcesses)
        if ($afterTask.Count -gt 0) { $started = $true }
        else { Write-WatchdogLog ("RETRY | " + $viaText + " 시작을 요청했지만 프로세스가 보이지 않습니다 — 직접 시작으로 넘어갑니다") }
    }
    catch {
        Write-WatchdogLog ("RETRY | " + $viaText + " 시작 실패: " + $_.Exception.Message + " — 직접 시작으로 넘어갑니다")
    }
}

if (-not $started) {
    # 작업이 늦게 뜨는 경우를 한 번 더 기다린다 — 곧바로 직접 띄우면 실행기가 둘이 될 수 있다.
    Start-Sleep -Seconds 5
    if (@(Get-LoopProcesses).Count -gt 0) { $started = $true }
}

if (-not $started) {
    $argLine = '-NoProfile -ExecutionPolicy Bypass -File "{0}" -Python "{1}"' -f $loopScript, $Python
    if ($LogDir) { $argLine += (' -LogDir "{0}"' -f $LogDir) }
    if ($Plan) { $argLine += " -Plan" }
    try {
        $proc = Start-Process -FilePath $psExe -ArgumentList $argLine -WorkingDirectory $appDir -PassThru
        $viaText = "직접 시작"
        if ($null -ne $proc) { $viaText = "직접 시작 pid=" + $proc.Id }
        Start-Sleep -Seconds 5
        $afterDirect = @(Get-LoopProcesses)
        if ($afterDirect.Count -gt 0) { $started = $true }
    }
    catch {
        Write-WatchdogLog ("ERROR | 실행기 시작 실패: " + $_.Exception.Message)
        exit 1
    }
}

if ($started) {
    $planText = "auto"
    if ($Plan) { $planText = "plan(forced)" }
    Write-WatchdogLog ("RESTART | 실행기가 없어 다시 띄웠습니다 (" + $viaText + " · 모드 " + $planText + ")")
    exit 0
}

Write-WatchdogLog ("ERROR | 실행기를 다시 띄웠지만 프로세스를 확인하지 못했습니다 (" + $viaText + ")")
exit 1
