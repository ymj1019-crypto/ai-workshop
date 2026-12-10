<#
.SYNOPSIS
  kis-us-dual-mom 자동 시작 점검 — 등록된 작업·전원 설정·실행 상태·잠금을 읽기만 해서 한 화면에 보여 준다.

.DESCRIPTION
  관리자 권한이 필요 없다. 아무것도 바꾸지 않는다(주문도, 설정도, 파일도).
  아침에 한 번, 또는 register_autostart.ps1·enable_keep_awake.ps1 을 적용한 직후에 돌린다.

  보는 것
    - 파일: runner.py · run_loop.ps1 · run_watchdog.ps1 · run_daily.ps1 존재
    - 작업: <접두사>-loop · <접두사>-watchdog · <접두사>-daily 의 상태·마지막 결과·다음 실행·비활성 여부
    - 전원: AC 절전/최대절전/디스크/화면 시간, 최대절전 파일 유무, wake timer 허용
    - 실행: 오늘 전송 락, 마지막 실행(loop-last-run.txt)과 종료코드 뜻, 감시자 경고 파일
    - 잠금: .env 의 KIS_ENV·DRY_RUN·ALLOW_LIVE 만(앱키·계좌번호·시크릿은 읽지도 출력하지도 않는다)
    - 파이썬: -Python 실행 파일의 버전

  종료코드
    0 경고 없음 · 1 경고 있음(자동 시작이 완전하지 않다)

.PARAMETER TaskPrefix
  작업 이름 접두사. 기본 "kis-us-dual-mom".

.PARAMETER Python
  확인할 파이썬 실행 파일. 기본 "python".

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\check_autostart.ps1
#>
[CmdletBinding()]
param(
    [string]$TaskPrefix = "kis-us-dual-mom",
    [string]$Python = "python"
)

$ErrorActionPreference = "Stop"

$appDir = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$stateDir = Join-Path $appDir "state"
$pass = 0
$warn = 0
$notes = New-Object System.Collections.ArrayList

function Add-Pass {
    param([string]$Text)
    $script:pass += 1
    Write-Host ("  [통과] " + $Text)
}

function Add-Warn {
    param([string]$Text)
    $script:warn += 1
    Write-Host ("  [경고] " + $Text)
}

function Add-Note {
    param([string]$Text)
    Write-Host ("  [정보] " + $Text)
    [void]$notes.Add($Text)
}

# powercfg 출력 파싱 정규식 — tests/test_autostart_scripts.py 가 같은 문자열을 읽어 검증한다.
$PowerAliasHeaderFormat = 'GUID[^:]*:\s*{0}(?![0-9A-Za-z_])'
$PowerBlockEndPattern = 'GUID[^:]*:'
$PowerAcDcPattern = '(?i)\b(AC|DC)\b[^:]*:\s*0x([0-9a-f]{1,8})'

function Get-PowerIndex {
    # powercfg /query 출력에서 별칭(예: VIDEOIDLE)의 AC·DC 값을 읽는다.
    # 출력 언어(한국어/영어)와 무관하게 별칭과 AC·DC 라벨, 0x 값만 본다. powercfg 는 경고를
    # 표준오류로 내므로 Windows PowerShell 5.1 의 NativeCommandError 를 피하려고 호출부만
    # 'Continue' 로 낮춘다(W-02).
    # 2026-12-11 수정(집 PC 검증): 값이 '나온 순서'로 AC·DC 를 정하던 방식을 라벨 기준으로 바꿨다.
    #   설정 블록은 별칭 바로 뒤에 '가능한 최소 설정: 0x00000000' · '가능한 최대 설정: 0xffffffff'
    #   같은 0x 값이 먼저 나오고(한국어·영어 모두), AC·DC 두 줄의 순서도 판·로케일에 따라 다르다.
    #   그래서 순서로 읽으면 최소값 0 을 AC 로 집어 '화면 10분'을 '안 함'으로 잘못 보고했고,
    #   0xffffffff 는 Int32 변환에서 넘쳐 점검 전체를 멈출 수도 있었다.
    #   → 라벨에 AC/DC 가 있는 줄의 값만 쓰고, 못 읽으면 Found=$false 로 두어 거짓 보고를 막는다.
    param([string]$Sub, [string]$Alias)
    $result = [pscustomobject]@{ Ac = $null; Dc = $null; Found = $false }
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $lines = @()
    try {
        $lines = @(& powercfg.exe /query SCHEME_CURRENT $Sub 2>&1 | ForEach-Object { [string]$_ })
    }
    catch {
        $lines = @()
    }
    finally {
        $ErrorActionPreference = $prevEap
    }
    if ($lines.Count -eq 0) { return $result }
    $headerPattern = $PowerAliasHeaderFormat -f [regex]::Escape($Alias)
    $start = -1
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match $headerPattern) { $start = $i; break }
    }
    if ($start -lt 0) { return $result }
    $ac = $null
    $dc = $null
    for ($j = $start + 1; $j -lt $lines.Count; $j++) {
        if ($lines[$j] -match $PowerBlockEndPattern) { break }        # 다음 설정·하위 그룹 블록
        $m = [regex]::Match($lines[$j], $PowerAcDcPattern)
        if (-not $m.Success) { continue }                             # 최소·최대·증가 값 줄에는 AC/DC 라벨이 없다
        $value = $null
        try { $value = [Convert]::ToInt64($m.Groups[2].Value, 16) } catch { $value = $null }
        if ($null -eq $value) { continue }
        if ($m.Groups[1].Value.ToUpperInvariant() -eq "AC") {
            if ($null -eq $ac) { $ac = $value }
        }
        else {
            if ($null -eq $dc) { $dc = $value }
        }
        if ($null -ne $ac -and $null -ne $dc) { break }
    }
    $result.Found = ($null -ne $ac -or $null -ne $dc)
    $result.Ac = $ac
    $result.Dc = $dc
    return $result
}

Write-Host "==== kis-us-dual-mom 자동 시작 점검 ===="
Write-Host ("  폴더: " + $appDir)
Write-Host ""

# ---- 파일 ---------------------------------------------------------------
Write-Host "[1] 파일"
foreach ($name in @("runner.py", "scripts\run_loop.ps1", "scripts\run_daily.ps1", "scripts\run_watchdog.ps1", "scripts\register_autostart.ps1")) {
    $path = Join-Path $appDir $name
    if (Test-Path -LiteralPath $path) { Add-Pass $name }
    else { Add-Warn ($name + " 없음 — git pull 로 최신 저장소를 받으세요") }
}

# ---- 작업 스케줄러 -------------------------------------------------------
Write-Host ""
Write-Host "[2] 작업 스케줄러"
$taskNames = @(
    [pscustomobject]@{ Name = $TaskPrefix + "-loop"; Role = "상주 실행기(작업 A)" },
    [pscustomobject]@{ Name = $TaskPrefix + "-watchdog"; Role = "감시자(작업 C)" },
    [pscustomobject]@{ Name = $TaskPrefix + "-daily"; Role = "평일 23:40 일일 실행(작업 B)" }
)
foreach ($t in $taskNames) {
    $task = $null
    try { $task = Get-ScheduledTask -TaskName $t.Name -ErrorAction SilentlyContinue } catch { $task = $null }
    if ($null -eq $task) {
        Add-Warn ($t.Role + " — 작업 " + $t.Name + " 없음")
        continue
    }
    $state = [string]$task.State
    $infoText = ""
    try {
        $info = Get-ScheduledTaskInfo -TaskName $t.Name -ErrorAction Stop
        $infoText = " · 마지막 " + $info.LastRunTime + " 결과 " + $info.LastTaskResult + " · 다음 " + $info.NextRunTime
    }
    catch { }
    if ($state -eq "Disabled") {
        Add-Warn ($t.Role + " — 작업 " + $t.Name + " 이 비활성(Disabled) 상태")
    }
    else {
        Add-Pass ($t.Role + " — " + $t.Name + " " + $state + $infoText)
    }
}

# ---- 전원 ---------------------------------------------------------------
Write-Host ""
Write-Host "[3] 전원 설정"
$standby = Get-PowerIndex -Sub "SUB_SLEEP" -Alias "STANDBYIDLE"
if (-not $standby.Found) {
    Add-Note "전원 설정을 읽지 못했습니다(powercfg /query). 제어판 > 전원 옵션에서 직접 확인하세요."
}
else {
    if ($standby.Ac -eq 0) { Add-Pass "AC 컴퓨터 절전: 안 함" }
    else { Add-Warn ("AC 컴퓨터 절전: " + $standby.Ac + "초 뒤 절전 — 0(안 함)으로 바꾸세요") }
}
$disk = Get-PowerIndex -Sub "SUB_DISK" -Alias "DISKIDLE"
if ($disk.Found) {
    if ($disk.Ac -eq 0) { Add-Pass "AC 하드디스크 끄기: 안 함" }
    else { Add-Warn ("AC 하드디스크 끄기: " + $disk.Ac + "초 — 0(안 함)으로 바꾸세요") }
}
else { Add-Note "하드디스크 끄기 시간을 읽지 못했습니다(powercfg 출력 형식 확인)." }
$video = Get-PowerIndex -Sub "SUB_VIDEO" -Alias "VIDEOIDLE"
if ($video.Found) {
    if ($video.Ac -eq 0) { Add-Note "AC 화면 끄기: 안 함(모니터가 계속 켜짐 — 10분 권장)" }
    else {
        $videoText = ""
        if ($video.Ac -lt 60) { $videoText = $video.Ac.ToString() + "초" }
        else { $videoText = ([int]($video.Ac / 60)).ToString() + "분" }
        Add-Pass ("AC 화면 끄기: " + $videoText + " (실행은 계속)")
    }
}
else { Add-Note "화면 끄기 시간을 읽지 못했습니다(powercfg 출력 형식 확인)." }
$wake = Get-PowerIndex -Sub "SUB_SLEEP" -Alias "RTCWAKE"
if ($wake.Found) {
    if ($wake.Ac -eq 1) { Add-Pass "절전 해제 타이머: 허용" }
    else { Add-Warn "절전 해제 타이머: 사용 안 함 — 작업 스케줄러가 PC 를 깨울 수 없습니다" }
}
if (Test-Path -LiteralPath (Join-Path $env:SystemDrive "hiberfil.sys")) {
    Add-Warn "최대절전 켜짐(hiberfil.sys 있음) — enable_keep_awake.ps1 로 끄세요"
}
else {
    Add-Pass "최대절전 꺼짐(hiberfil.sys 없음)"
}

# ---- 실행 상태 -----------------------------------------------------------
Write-Host ""
Write-Host "[4] 실행 상태"
$now = Get-Date
$todayText = $now.ToString("yyyy-MM-dd")
$lockPath = Join-Path $stateDir ("live-send-" + $todayText + ".lock")
if (Test-Path -LiteralPath $lockPath) {
    $lockText = ""
    try { $lockText = Get-Content -LiteralPath $lockPath -Raw -Encoding UTF8 } catch { }
    $lockState = "있음"
    if ($lockText -match '"state"\s*:\s*"([^"]+)"') { $lockState = "있음(state=" + $Matches[1] + ")" }
    if ($lockText -match '"state"\s*:\s*"(sending|partial)"') {
        Add-Warn ("오늘 전송 락 " + $lockState + " — 접수 여부 미확인. python runner.py --reconcile 로 확인하세요")
    }
    else {
        Add-Note ("오늘 전송 락 " + $lockState + " — 오늘 전송이 이미 나갔거나 진행 중입니다")
    }
}
else {
    Add-Note "오늘 전송 락 없음 — 오늘 전송은 아직 나가지 않았습니다"
}

$lastRunFile = Join-Path $stateDir "loop-last-run.txt"
if (Test-Path -LiteralPath $lastRunFile) {
    $raw = Get-Content -LiteralPath $lastRunFile -Encoding UTF8 -TotalCount 1
    $parts = @()
    if ($raw) { $parts = ([string]$raw).Trim() -split '\|' }
    if ($parts.Count -ge 5) {
        $line = "마지막 실행 " + $parts[0] + " " + $parts[1] + " · 종료코드 " + $parts[2] + " · 모드 " + $parts[3]
        if ($parts[2] -eq "pending") {
            if ($parts[0] -eq $todayText) {
                Add-Warn ($line + " — 실행 도중 중단. python runner.py --reconcile 로 접수 여부를 확인하세요")
            }
            else {
                Add-Note ($line + " — 지난 날짜의 pending(지난 중단 기록)")
            }
        }
        elseif ($parts[2] -eq "0") { Add-Pass $line }
        else { Add-Warn ($line + " — 종료코드 " + $parts[2] + " 의 뜻은 logs\YYYY-MM-DD.log 를 보세요") }
    }
    else { Add-Note "loop-last-run.txt 를 읽지 못했습니다(형식 이상)" }
}
else {
    Add-Note "loop-last-run.txt 없음 — 이 PC 에서 아직 실행한 기록이 없습니다"
}

$alertFile = Join-Path $stateDir "watchdog-alert.txt"
if (Test-Path -LiteralPath $alertFile) {
    Add-Warn ("감시자 경고 파일 있음: " + $alertFile + " — 내용을 확인하고 지우세요")
}

# ---- 잠금 (.env 의 세 값만) ----------------------------------------------
Write-Host ""
Write-Host "[5] 잠금 상태 (.env 의 KIS_ENV·DRY_RUN·ALLOW_LIVE 만 읽는다)"
$envFile = Join-Path $appDir ".env"
if (-not (Test-Path -LiteralPath $envFile)) {
    Add-Note ".env 없음 — KIS_ENV 기본 paper · DRY_RUN 기본 true · ALLOW_LIVE 거짓(계획만 실행)"
}
else {
    $map = @{}
    foreach ($line in (Get-Content -LiteralPath $envFile -Encoding UTF8)) {
        $t = $line.Trim()
        if (-not $t -or $t.StartsWith("#")) { continue }
        if ($t -match '^(?:export\s+)?(KIS_ENV|DRY_RUN|ALLOW_LIVE)\s*=\s*(.*)$') {
            $map[$Matches[1]] = ($Matches[2] -split '#')[0].Trim()
        }
    }
    $kisEnv = $map["KIS_ENV"]
    if (-not $kisEnv) { $kisEnv = "(미설정 → paper)" }
    $dryRun = $map["DRY_RUN"]
    if (-not $dryRun) { $dryRun = "(미설정 → true)" }
    $allow = $map["ALLOW_LIVE"]
    if (-not $allow) { $allow = "(미설정 → 거짓)" }
    Add-Note ("KIS_ENV " + $kisEnv + " · DRY_RUN " + $dryRun + " · ALLOW_LIVE " + $allow)
    if ($dryRun.Trim().ToLower() -eq "false" -and @("true", "1", "yes") -contains $allow.Trim().ToLower()) {
        Add-Warn "실전 전송이 열려 있습니다(DRY_RUN=false · ALLOW_LIVE=true) — 자동 시작이 실제 주문을 냅니다"
    }
}

# ---- 파이썬 -------------------------------------------------------------
Write-Host ""
Write-Host "[6] 파이썬"
$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    $pyOut = & $Python --version 2>&1
    $pyCode = 0
    if ($null -ne $LASTEXITCODE) { $pyCode = [int]$LASTEXITCODE }
    if ($pyCode -eq 0) { Add-Pass ("파이썬: " + (($pyOut | ForEach-Object { [string]$_ }) -join " ") + " (" + $Python + ")") }
    else { Add-Warn ("파이썬 실행 실패(" + $Python + ") — PATH 또는 register_autostart.ps1 -Python 절대 경로를 확인하세요") }
}
catch {
    Add-Warn ("파이썬 실행 실패(" + $Python + "): " + $_.Exception.Message)
}
finally {
    $ErrorActionPreference = $prevEap
}

# ---- 요약 ---------------------------------------------------------------
Write-Host ""
Write-Host ("==== 요약: 통과 " + $pass + " · 경고 " + $warn + " ====")
if ($warn -gt 0) {
    Write-Host "경고를 먼저 없애고 실전 잠금을 켜세요. 수동 설정은 scripts\AUTOSTART-CHECKLIST.md."
    exit 1
}
Write-Host "자동 시작 구성이 확인됐습니다. 매일 아침 이 점검을 한 번 돌리세요."
exit 0
