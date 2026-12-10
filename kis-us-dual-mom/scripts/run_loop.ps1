<#
.SYNOPSIS
  kis-us-dual-mom 상시 실행 루프 — 평일 23:40 KST 에 run_daily.ps1 을 1일 1회 자동 호출하고,
  30초마다 현재 상태를 콘솔에 보여 준다.

.DESCRIPTION
  바탕화면의 start_us_etf_live.cmd 바로가기를 더블클릭해 창을 켜 두면 이 스크립트가 돈다.
  창을 닫거나 Ctrl+C 를 누르면 멈춘다(작업 스케줄러 등록이 아니라 창이 떠 있는 동안만 실행).

  실행 규칙
    - 평일(월~금) KST 23:40 이후에 1일 1회 run_daily.ps1 을 부른다.
      23:40 이 지난 뒤에 창을 켰어도 그날 아직 실행하지 않았으면 곧바로 1회 실행한다.
      실행한 날은 state\loop-last-run.txt 에 남기고, KST 날짜가 바뀔 때까지 다시 실행하지 않는다.
    - 오늘 자 전송 락(state\live-send-YYYY-MM-DD.lock)이 이미 있으면 오늘은 실행을 건너뛴다
      (오늘 주문이 이미 나갔다는 뜻 — 같은 날 두 번 보내지 않는다).
    - -Plan 을 주면 ALLOW_LIVE 와 무관하게 --plan 으로만 돈다(점검용).
    - 전송 여부·안전 검사는 run_daily.ps1 과 runner.py 가 그대로 한다. 이 스크립트는 시각만 본다.
      ALLOW_LIVE 가 없으면 run_daily.ps1 이 --plan 으로 내려가고, 원화 상한(10)·주문가능(11)·
      당일 중복(12)·미체결 조회 실패(13)·주문가능 조회 실패(14) 같은 안전 가드는 runner 가 그대로 판단한다.

  시각 계산
    - Windows 시스템 표준시간대와 무관하게 Korea Standard Time(UTC+9)으로 변환해 KST 요일·시각을
      센다. 집 PC 의 표준시간대가 서울이 아니어도 같은 시각에 돈다. 문자열을 DateTime 으로 바로
      파싱하지 않고(로캘별 날짜 형식 차이) DateTime 산술로만 계산한다.

  인코딩
    - 이 파일은 UTF-8 with BOM + CRLF 다. Windows PowerShell 5.1 이 한글을 깨지 않고 읽는다.
      start_us_etf_live.cmd 는 ASCII 만 쓰고 콘솔 코드페이지를 65001 로 올린 뒤 이 파일을 부른다.

.PARAMETER Python
  파이썬 실행 파일. run_daily.ps1 에 그대로 넘긴다. 기본 "python".

.PARAMETER Plan
  전송 없이 --plan 으로만 실행한다(ALLOW_LIVE 무시).

.PARAMETER PollSeconds
  상태 화면을 갱신하고 실행 시각을 확인하는 주기(초). 기본 30.

.PARAMETER RunScript
  호출할 실행 스크립트. 기본값은 이 스크립트 옆의 run_daily.ps1.

.PARAMETER LogDir
  run_daily.ps1 에 넘길 로그 폴더. 비우면 run_daily.ps1 기본값(kis-us-dual-mom\logs).

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_loop.ps1

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_loop.ps1 -Plan -PollSeconds 10
#>
[CmdletBinding()]
param(
    [string]$Python = "python",
    [switch]$Plan,
    [ValidateRange(5, 3600)]
    [int]$PollSeconds = 30,
    [string]$RunScript = "",
    [string]$LogDir = ""
)

$ErrorActionPreference = "Stop"

# ---- 위치 ----------------------------------------------------------------
$appDir = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
if (-not (Test-Path -LiteralPath (Join-Path $appDir "runner.py"))) {
    throw "runner.py 를 찾지 못했습니다: $appDir"
}
if (-not $RunScript) { $RunScript = Join-Path $PSScriptRoot "run_daily.ps1" }
if (-not (Test-Path -LiteralPath $RunScript)) {
    throw "실행 스크립트를 찾지 못했습니다: $RunScript"
}

$stateDir = Join-Path $appDir "state"
New-Item -ItemType Directory -Force -Path $stateDir | Out-Null
$loopLogDir = if ($LogDir) { $LogDir } else { Join-Path $appDir "logs" }
New-Item -ItemType Directory -Force -Path $loopLogDir | Out-Null
$lastRunFile = Join-Path $stateDir "loop-last-run.txt"

# ---- 실행 상수 -----------------------------------------------------------
$RunHour = 23
$RunMinute = 40
$dayNames = @{
    "Monday" = "월"; "Tuesday" = "화"; "Wednesday" = "수"; "Thursday" = "목"
    "Friday" = "금"; "Saturday" = "토"; "Sunday" = "일"
}

# ---- 시간대 --------------------------------------------------------------
# 시스템 표준시간대가 무엇이든 KST 로 변환한다. Windows 는 "Korea Standard Time",
# .NET(Linux/macOS)은 IANA 이름을 쓴다. 둘 다 시도하고, 없으면 즉시 멈춘다(조용히 UTC 로
# 돌면 실행 시각이 9시간 어긋난다).
$kstZone = $null
foreach ($zoneId in @("Korea Standard Time", "Asia/Seoul")) {
    try {
        $kstZone = [System.TimeZoneInfo]::FindSystemTimeZoneById($zoneId)
        break
    }
    catch { $kstZone = $null }
}
if ($null -eq $kstZone) {
    throw "KST 시간대를 찾지 못했습니다 (Korea Standard Time / Asia/Seoul). 실행 시각을 계산할 수 없습니다."
}

try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
try { $Host.UI.RawUI.WindowTitle = "kis-us-dual-mom 상시 실행 (평일 23:40 KST)" } catch { }

# 자식 프로세스로 run_daily.ps1 을 부른다(exit 코드가 이 루프를 끊지 않게).
$psExe = "powershell.exe"
if ($env:SystemRoot) {
    $candidate = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
    if (Test-Path -LiteralPath $candidate) { $psExe = $candidate }
}

# ---- 함수 ----------------------------------------------------------------
function Get-KstNow {
    return [System.TimeZoneInfo]::ConvertTimeFromUtc([datetime]::UtcNow, $kstZone)
}

function Get-KstText {
    param([datetime]$Time)
    $dow = $dayNames[$Time.DayOfWeek.ToString()]
    if (-not $dow) { $dow = "?" }
    return ("{0} ({1}) {2}" -f $Time.ToString("yyyy-MM-dd"), $dow, $Time.ToString("HH:mm:ss"))
}

function Test-Weekday {
    param([datetime]$Day)
    return ($Day.DayOfWeek -ne [System.DayOfWeek]::Saturday -and $Day.DayOfWeek -ne [System.DayOfWeek]::Sunday)
}

function Get-RunTarget {
    param([datetime]$Day)
    return $Day.Date.AddHours($RunHour).AddMinutes($RunMinute)
}

function Get-NextRunTime {
    param([datetime]$NowKst)
    for ($i = 0; $i -le 9; $i++) {
        $day = $NowKst.Date.AddDays($i)
        if (-not (Test-Weekday -Day $day)) { continue }
        $target = Get-RunTarget -Day $day
        if ($target -gt $NowKst) { return $target }
    }
    return (Get-RunTarget -Day $NowKst.Date.AddDays(10))
}

function Get-RemainingText {
    param([datetime]$NowKst, [datetime]$Target)
    $span = $Target - $NowKst
    if ($span.TotalSeconds -le 0) { return "지금" }
    $days = [int][math]::Floor($span.TotalDays)
    if ($days -gt 0) { return ("{0}일 {1}시간 {2}분 뒤" -f $days, $span.Hours, $span.Minutes) }
    if ($span.Hours -gt 0) { return ("{0}시간 {1}분 뒤" -f $span.Hours, $span.Minutes) }
    return ("{0}분 {1}초 뒤" -f $span.Minutes, $span.Seconds)
}

function Read-DotEnv {
    param([string]$Path)
    $map = @{}
    if (-not (Test-Path -LiteralPath $Path)) { return $map }
    foreach ($line in (Get-Content -LiteralPath $Path -Encoding UTF8)) {
        $t = $line.Trim()
        if (-not $t) { continue }
        if ($t.StartsWith("#")) { continue }
        if ($t -match '^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$') {
            $name = $Matches[1].Trim()
            $raw = $Matches[2].Trim()
            # 따옴표 밖 '#' 이후는 주석으로 자른다 — 'ALLOW_LIVE=true   # ...' 처럼 값 뒤에
            # 붙은 주석이 값에 섞이면 ALLOW_LIVE 가 조용히 거짓이 된다(W-01).
            # 따옴표 안의 '#'(예: 비밀번호)은 값의 일부로 남긴다. 따옴표 자체는 구분자라 뺀다.
            $value = ""
            $quote = ""
            for ($i = 0; $i -lt $raw.Length; $i++) {
                $c = $raw.Substring($i, 1)
                if ($quote -eq "") {
                    if ($c -eq '"' -or $c -eq "'") { $quote = $c }
                    elseif ($c -eq '#') { break }
                    else { $value += $c }
                }
                else {
                    if ($c -eq $quote) { $quote = "" } else { $value += $c }
                }
            }
            $value = $value.Trim()
            $map[$name] = $value
        }
    }
    return $map
}

function Get-Setting {
    param([hashtable]$Map, [string]$Name)
    if ($Map.ContainsKey($Name)) {
        $v = $Map[$Name]
        if ($null -ne $v) { return [string]$v }
    }
    $fromEnv = [System.Environment]::GetEnvironmentVariable($Name)
    if ($null -ne $fromEnv) { return [string]$fromEnv }
    return ""
}

function Get-ExitText {
    param([string]$Code)
    switch ($Code) {
        "pending" { return "실행 중입니다 — 결과를 기다리는 중" }
        "skip" { return "실행 생략 — 오늘 전송 락이 이미 있어 보내지 않았습니다(중복 전송 방지)" }
        "0" { return "정상 종료 — 계획 또는 전송 1회를 마쳤습니다" }
        "1" { return "실행 오류 — 파이썬 미설치·스크립트 예외 등. logs\YYYY-MM-DD.log 를 확인하세요" }
        "2" { return "데이터 없음 — 가격·NAV·신호일이 없어 계획을 못 만들었습니다 (주문 나가지 않음)" }
        "3" { return "드라이런 — DRY_RUN=true 라 전송하지 않았습니다 (주문 나가지 않음)" }
        "4" { return "매도 거부 — 남은 매수를 보내지 않았습니다. --reconcile 로 매도 상태를 확인하세요" }
        "9" { return "실전 잠금 — ALLOW_LIVE 가 없거나 거짓이라 주문이 나가지 않았습니다" }
        "10" { return "원화 상한 초과 — 실전 주문 대금(매수 소요 또는 매도 대금)이 상한을 넘어 주문을 하나도 보내지 않았습니다" }
        "11" { return "주문가능금액 부족 — 계획 매수 소요가 주문가능을 넘어 보내지 않았습니다" }
        "12" { return "당일 중복 차단 — 오늘 이미 전송했거나 미체결 주문이 있어 보내지 않았습니다" }
        "13" { return "미체결 조회 실패 — 확인할 수 없어 fail-closed 로 멈췄습니다 (주문 나가지 않음)" }
        "14" { return "주문가능 조회 실패 — 확인할 수 없어 fail-closed 로 멈췄습니다 (주문 나가지 않음)" }
        "15" { return "NAV·보유 불일치 — --nav 와 계좌 실제 보유가 맞지 않아 주문을 보내지 않았습니다" }
        "16" { return "전송 중 중단 — 네트워크 오류로 일부 주문의 접수 여부를 확인하지 못했습니다. --reconcile 로 확인하세요" }
        default { return "알 수 없는 종료코드 — logs\YYYY-MM-DD.log 를 확인하세요" }
    }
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

function Write-LastRun {
    param([string]$Path, [string]$Date, [string]$Time, [string]$Code, [string]$Mode, [string]$Source)
    $line = "{0}|{1}|{2}|{3}|{4}" -f $Date, $Time, $Code, $Mode, $Source
    # BOM 없이 쓴다 — BOM 이 붙으면 다시 읽을 때 날짜 앞에 문자가 끼어 비교가 어긋난다.
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $line, $utf8NoBom)
}

function Write-LoopLog {
    param([string]$Dir, [string]$Text)
    try {
        $file = Join-Path $Dir ("loop-" + (Get-KstNow).ToString("yyyy-MM-dd") + ".log")
        Add-Content -LiteralPath $file -Value $Text -Encoding utf8
    }
    catch { }
}

function Get-RunModeLabel {
    if ($Plan) { return "plan(forced)" }
    return "auto"
}

function Get-LoopState {
    param([datetime]$NowKst)
    $todayText = $NowKst.ToString("yyyy-MM-dd")
    $lockPath = Join-Path $stateDir ("live-send-" + $todayText + ".lock")
    $lastRun = Read-LastRun -Path $lastRunFile
    $target = Get-RunTarget -Day $NowKst
    $isWeekday = Test-Weekday -Day $NowKst
    # 2026-12-11 fix: "today completed" is true only when a real auto run finished.
    # Mode plan(forced) is a check run, so it does not count as completed,
    # and Code pending means a run was in progress, so it does not count either.
    # Counting either as completed would silently skip that night live run.
    $ranToday = ($null -ne $lastRun -and $lastRun.Source -eq "auto" -and $lastRun.Date -eq $todayText -and $lastRun.Mode -eq "auto" -and $lastRun.Code -ne "pending" -and $lastRun.Code -ne "")
    $lockExists = Test-Path -LiteralPath $lockPath
    $next = Get-NextRunTime -NowKst $NowKst

    $due = $false
    if (-not $isWeekday) {
        $dayState = "오늘은 주말 — 실행하지 않습니다"
    }
    elseif ($NowKst -lt $target) {
        $dayState = "대기 — 오늘 23:40 KST 에 실행합니다"
    }
    elseif ($ranToday) {
        $dayState = "오늘 실행 완료 (" + $lastRun.Time + " KST · 종료코드 " + $lastRun.Code + ")"
    }
    elseif ((-not $Plan) -and $lockExists) {
        $dayState = "생략 — 오늘 전송 락이 이미 있습니다(중복 전송 방지)"
    }
    else {
        $dayState = "곧 실행 — 오늘 23:40 이 지났습니다"
        $due = $true
    }

    return [pscustomobject]@{
        Now        = $NowKst
        Today      = $todayText
        Target     = $target
        LockPath   = $lockPath
        LockExists = $lockExists
        LastRun    = $lastRun
        NextRun    = $next
        IsWeekday  = $isWeekday
        RanToday   = $ranToday
        DayState   = $dayState
        Due        = $due
    }
}

function Get-ModeLines {
    param([hashtable]$EnvMap)
    $kisEnv = Get-Setting -Map $EnvMap -Name "KIS_ENV"
    $dryRun = Get-Setting -Map $EnvMap -Name "DRY_RUN"
    $allowRaw = (Get-Setting -Map $EnvMap -Name "ALLOW_LIVE").Trim().ToLower()
    $allowLive = @("true", "1", "yes") -contains $allowRaw
    $dryText = $dryRun.Trim().ToLower()

    $mark = "[잠금]"
    $text = ""
    $note = ""
    if ($Plan) {
        $mark = "[점검]"
        $text = "강제 계획 모드 (-Plan) — 전송 없이 --plan 으로만 돕니다"
    }
    elseif ($dryText -eq "false") {
        if ($allowLive) {
            if ($kisEnv.Trim().ToLower() -eq "live") {
                $mark = "[실전]"
                $text = "실전 전송 가능 — 2중 잠금 해제 (KIS_ENV=live · DRY_RUN=false · ALLOW_LIVE=true)"
            }
            else {
                $mark = "[모의]"
                $text = "모의 계좌 전송 — KIS_ENV=" + $kisEnv + " · DRY_RUN=false (가상 자금, 실제 돈은 나가지 않음)"
            }
            $note = "원화 상한 100만 원 · 당일 중복 · 주문가능 · 미체결 검사는 실행할 때마다 다시 봅니다"
        }
        else {
            $mark = "[잠금]"
            $text = "잠금 상태 — 계획만 실행 (ALLOW_LIVE 없음/거짓 → run_daily.ps1 이 --plan 으로 내려감)"
        }
    }
    else {
        $mark = "[드라이]"
        if ($dryText) {
            $text = "드라이런 — DRY_RUN=" + $dryRun + " 이라 전송하지 않습니다 (전송 시 종료코드 3)"
        }
        else {
            $text = "드라이런 — DRY_RUN 미설정(기본 true)이라 전송하지 않습니다 (전송 시 종료코드 3)"
        }
    }
    return [pscustomobject]@{ Mark = $mark; Text = $text; Note = $note }
}

function Show-Status {
    param([object]$State, [string[]]$LastOutput)

    $envPath = Join-Path $appDir ".env"
    $envMap = Read-DotEnv -Path $envPath
    $kisEnv = Get-Setting -Map $envMap -Name "KIS_ENV"
    $dryRun = Get-Setting -Map $envMap -Name "DRY_RUN"
    $allowLive = Get-Setting -Map $envMap -Name "ALLOW_LIVE"
    $nav = Get-Setting -Map $envMap -Name "USD_NAV"

    $kisEnvText = if ($kisEnv) { $kisEnv } else { "(미설정 → 기본 paper)" }
    $dryRunText = if ($dryRun) { $dryRun } else { "(미설정 → 기본 true)" }
    $allowText = if ($allowLive) { $allowLive } else { "(미설정 → 거짓)" }
    $navText = if ($nav) { $nav } else { "(미설정 → 680)" }
    $mode = Get-ModeLines -EnvMap $envMap

    $bar = "=" * 70
    $thin = "-" * 70

    try { Clear-Host } catch { }

    Write-Host $bar
    Write-Host "  kis-us-dual-mom 상시 실행 — 미국 듀얼모멘텀 A 65/35"
    Write-Host "  이 창을 닫거나 Ctrl+C 를 누르면 멈춥니다. 창이 떠 있는 동안만 자동 실행됩니다."
    Write-Host $bar
    Write-Host ("  현재 시각 (KST) : " + (Get-KstText -Time $State.Now))
    Write-Host ("  다음 실행 예정  : " + (Get-KstText -Time $State.NextRun) + "  · " + (Get-RemainingText -NowKst $State.Now -Target $State.NextRun))
    Write-Host ("  오늘 실행       : " + $State.DayState)
    Write-Host $thin
    Write-Host "  [.env 설정]"
    Write-Host ("    KIS_ENV    : " + $kisEnvText)
    Write-Host ("    DRY_RUN    : " + $dryRunText)
    Write-Host ("    ALLOW_LIVE : " + $allowText)
    Write-Host ("    USD_NAV    : " + $navText)
    Write-Host ("  [실행 모드] " + $mode.Mark + " " + $mode.Text)
    if ($mode.Note) { Write-Host ("              ※ " + $mode.Note + ".") }
    Write-Host $thin

    if ($State.LockExists) {
        $lockTime = ""
        try {
            $stamp = [System.TimeZoneInfo]::ConvertTime((Get-Item -LiteralPath $State.LockPath).LastWriteTime, $kstZone)
            $lockTime = $stamp.ToString("MM-dd HH:mm") + " KST"
        }
        catch { }
        Write-Host ("  당일 전송 락   : 있음 · " + $lockTime + " — 오늘 전송이 이미 나갔습니다")
    }
    else {
        Write-Host "  당일 전송 락   : 없음"
    }
    Write-Host ("                   " + $State.LockPath)

    if ($null -ne $State.LastRun) {
        $when = $State.LastRun.Date + " " + $State.LastRun.Time + " KST"
        try {
            $d = [datetime]::ParseExact($State.LastRun.Date, "yyyy-MM-dd", [System.Globalization.CultureInfo]::InvariantCulture)
            $when = $d.ToString("yyyy-MM-dd") + " (" + $dayNames[$d.DayOfWeek.ToString()] + ") " + $State.LastRun.Time + " KST"
        }
        catch { }
        Write-Host ("  마지막 실행    : " + $when + " · 종료코드 " + $State.LastRun.Code + " · " + $State.LastRun.Mode)
        Write-Host ("                   → " + (Get-ExitText -Code $State.LastRun.Code))
    }
    else {
        Write-Host "  마지막 실행    : 없음 (이 창에서 처음 돕니다)"
    }
    Write-Host $thin

    if ($LastOutput -and $LastOutput.Count -gt 0) {
        Write-Host "  최근 실행 출력 (끝부분)"
        foreach ($line in $LastOutput) {
            Write-Host ("    " + $line)
        }
    }
    else {
        Write-Host "  최근 실행 출력 : 없음"
    }
    Write-Host $thin
    Write-Host ("  갱신 " + $PollSeconds + "초마다 · 스크립트 " + $PSCommandPath)
    Write-Host $bar
}

function Invoke-DailyRun {
    param([object]$State)

    $start = Get-KstNow
    Write-LastRun -Path $lastRunFile -Date $start.ToString("yyyy-MM-dd") -Time $start.ToString("HH:mm:ss") -Code "pending" -Mode (Get-RunModeLabel) -Source "auto"
    Show-Status -State (Get-LoopState -NowKst (Get-KstNow)) -LastOutput $script:lastOutput

    $arguments = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $RunScript)
    if ($Plan) { $arguments += "-Plan" }
    if ($Python) { $arguments += @("-Python", $Python) }
    if ($LogDir) { $arguments += @("-LogDir", $LogDir) }

    Write-LoopLog -Dir $loopLogDir -Text ("[{0}] start | mode={1} | {2}" -f $start.ToString("yyyy-MM-dd HH:mm:ss"), (Get-RunModeLabel), ($arguments -join " "))

    $exitCode = 1
    $text = @()
    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    $prevEap = $ErrorActionPreference
    # native 명령의 stderr 를 2>&1 로 받을 때 Stop 이면 NativeCommandError 로 죽는다(PS 5.1).
    $ErrorActionPreference = "Continue"
    try {
        $output = & $psExe @arguments 2>&1
        if ($null -ne $LASTEXITCODE) { $exitCode = [int]$LASTEXITCODE } else { $exitCode = 0 }
        if ($null -ne $output) {
            foreach ($line in $output) { $text += [string]$line }
        }
    }
    catch {
        $text += ("실행 오류: " + $_.Exception.Message)
        $exitCode = 1
    }
    finally {
        $ErrorActionPreference = $prevEap
        $watch.Stop()
    }

    if ($text.Count -gt 15) { $text = $text[($text.Count - 15)..($text.Count - 1)] }
    $script:lastOutput = $text

    $end = Get-KstNow
    # 날짜는 시작한 날 기준으로 남긴다 — 23:59 에 시작해 00:0x 에 끝나도 다음 날 실행을 막지 않게.
    Write-LastRun -Path $lastRunFile -Date $start.ToString("yyyy-MM-dd") -Time $end.ToString("HH:mm:ss") -Code ([string]$exitCode) -Mode (Get-RunModeLabel) -Source "auto"
    Write-LoopLog -Dir $loopLogDir -Text ("[{0}] end   | exit={1} | elapsed={2:N1}s" -f $end.ToString("yyyy-MM-dd HH:mm:ss"), $exitCode, $watch.Elapsed.TotalSeconds)

    Show-Status -State (Get-LoopState -NowKst (Get-KstNow)) -LastOutput $script:lastOutput
    Start-Sleep -Seconds 3
}

# ---- 본 루프 -------------------------------------------------------------
$script:lastOutput = @()
$planText = "false"
if ($Plan) { $planText = "true" }
Write-LoopLog -Dir $loopLogDir -Text ("[{0}] loop start | python={1} | plan={2} | poll={3}s" -f (Get-KstNow).ToString("yyyy-MM-dd HH:mm:ss"), $Python, $planText, $PollSeconds)

while ($true) {
    $now = Get-KstNow
    $state = Get-LoopState -NowKst $now
    Show-Status -State $state -LastOutput $script:lastOutput

    if ($state.Due) {
        Invoke-DailyRun -State $state
        continue
    }

    $sleepSeconds = $PollSeconds
    $toTarget = [int][math]::Ceiling(($state.NextRun - $now).TotalSeconds) + 1
    if ($toTarget -lt 1) { $toTarget = 1 }
    if ($toTarget -lt $sleepSeconds) { $sleepSeconds = $toTarget }
    Start-Sleep -Seconds $sleepSeconds
}
