<#
.SYNOPSIS
  kis-us-dual-mom 집 PC 꺼짐 방지 — AC 전원에서 절전·최대절전·디스크 절전을 끄고 화면만 10분 뒤 끈다.

.DESCRIPTION
  관리자 권한으로 1회 실행한다. 바꾸는 것은 전원 옵션(현재 전원 관리 옵션)과 최대절전 기능뿐이며,
  매매 코드·.env·작업 스케줄러는 건드리지 않는다.

    - 컴퓨터 절전(AC): 안 함
    - 최대절전(AC): 안 함 + 최대절전 기능 끄기(powercfg /hibernate off → hiberfil.sys 제거)
    - 하드디스크 끄기(AC): 안 함
    - 화면 끄기(AC): MonitorOffMinutes 분 뒤 (기본 10분 — 화면만 꺼지고 실행은 계속된다)
    - 절전 해제 타이머(wake timer): 허용 (작업 스케줄러가 시각에 PC 를 깨울 수 있게)
    - -PowerButtonDoNothing: 전원 버튼 동작을 '아무 것도 안 함'으로 (실수로 끄는 것 방지, 선택)
    - -AllowSleepOnBattery: 배터리(DC) 설정은 건드리지 않는다. 기본은 배터리에서도 절전 안 함이다.
      노트북에서 배터리로 오래 돌릴 때는 이 스위치로 DC 설정을 보존하는 편이 낫다.

  되돌리기
    - 실행 전에 현재 전원 관리 옵션을 state\power-scheme-backup-YYYYMMDD-HHMMSS.pow 로 내보낸다.
    - -Restore 는 가장 최근 백업을 가져와 활성화하고 최대절전 기능을 다시 켠다.
    - -Show 는 아무것도 바꾸지 않고 현재 값을 보여 준다(관리자 권한 불필요).
    - -DryRun 은 실행할 powercfg 명령만 출력한다(관리자 권한 불필요).

  주의
    - 무정전 전원 장치(UPS)가 없으면 정전 시 이 설정과 무관하게 PC 가 꺼진다. UPS 는 AUTOSTART-CHECKLIST.md.
    - 노트북이면 뚜껑 닫기 동작(절전)도 따로 확인한다. 이 스크립트는 뚜껑 설정을 바꾸지 않는다.
    - 화면 끄기를 0(안 함)으로 두면 모니터가 계속 켜져 소비전력과 번인 위험이 커진다. 기본 10분을 권한다.

.PARAMETER MonitorOffMinutes
  화면 끄기 시간(분). 기본 10. 0 이면 화면도 끄지 않는다.

.PARAMETER AllowSleepOnBattery
  배터리(DC) 전원 설정을 바꾸지 않는다.

.PARAMETER PowerButtonDoNothing
  전원 버튼 동작을 '아무 것도 안 함'으로 바꾼다.

.PARAMETER Show
  현재 전원·최대절전 설정만 보여 준다.

.PARAMETER DryRun
  실행할 명령만 보여 준다(실행하지 않음).

.PARAMETER Restore
  가장 최근 백업(.pow)으로 되돌리고 최대절전 기능을 다시 켠다.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\enable_keep_awake.ps1 -Show

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\enable_keep_awake.ps1 -DryRun

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\enable_keep_awake.ps1 -MonitorOffMinutes 10

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\enable_keep_awake.ps1 -Restore
#>
[CmdletBinding()]
param(
    [ValidateRange(0, 120)]
    [int]$MonitorOffMinutes = 10,
    [switch]$AllowSleepOnBattery,
    [switch]$PowerButtonDoNothing,
    [switch]$Show,
    [switch]$DryRun,
    [switch]$Restore
)

$ErrorActionPreference = "Stop"

$appDir = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$stateDir = Join-Path $appDir "state"
New-Item -ItemType Directory -Force -Path $stateDir | Out-Null

# powercfg 는 Windows 전용이다. 다른 OS 에서 잘못 실행하면 조용히 넘어가지 않고 멈춘다.
$powercfg = "powercfg.exe"
if (-not (Get-Command $powercfg -ErrorAction SilentlyContinue)) {
    throw "powercfg.exe 를 찾지 못했습니다. 이 스크립트는 Windows 에서만 동작합니다."
}

# ---- 관리자 확인 (-Show/-DryRun 은 권한 없이 읽기만) ---------------------
if (-not $Show -and -not $DryRun) {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principalNow = New-Object Security.Principal.WindowsPrincipal($identity)
    if (-not $principalNow.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw "관리자 권한이 필요합니다. PowerShell 을 '관리자로 실행'한 뒤 다시 실행하세요."
    }
}

function Invoke-PowerCfgRaw {
    # powercfg 는 경고를 표준오류로 낸다. Windows PowerShell 5.1 은 $ErrorActionPreference='Stop' 에서
    # 2>&1 을 NativeCommandError 로 끊어 버리므로(W-02 와 같은 함정) 호출부만 'Continue' 로 낮춘다.
    param([string[]]$Arguments)
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $output = @()
    $code = 0
    try {
        $output = @(& $powercfg @Arguments 2>&1)
        if ($null -ne $LASTEXITCODE) { $code = [int]$LASTEXITCODE }
    }
    finally {
        $ErrorActionPreference = $prevEap
    }
    return [pscustomobject]@{ Lines = $output; Code = $code }
}

function Invoke-PowerCfg {
    param([string[]]$Arguments, [switch]$Quiet)
    if (-not $Quiet) { Write-Host ("  > powercfg " + ($Arguments -join " ")) }
    $result = Invoke-PowerCfgRaw -Arguments $Arguments
    if (-not $Quiet) {
        foreach ($line in $result.Lines) { Write-Host ("    " + [string]$line) }
    }
    return $result.Code
}

function Get-SchemeGuidFromLines {
    param([object[]]$Lines)
    foreach ($line in $Lines) {
        $m = [regex]::Match([string]$line, "([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})")
        if ($m.Success) { return $m.Value }
    }
    return ""
}

# ---- 현재 값 보기 --------------------------------------------------------
if ($Show) {
    Write-Host "==== 현재 전원 설정 (읽기 전용) ===="
    foreach ($sub in @("SUB_SLEEP", "SUB_DISK", "SUB_VIDEO")) {
        Write-Host ""
        Write-Host ("---- " + $sub + " ----")
        $r = Invoke-PowerCfgRaw -Arguments @("/query", "SCHEME_CURRENT", $sub)
        foreach ($line in $r.Lines) { Write-Host ([string]$line) }
    }
    Write-Host ""
    Write-Host "---- 최대절전 사용 가능 여부 (powercfg /a) ----"
    $a = Invoke-PowerCfgRaw -Arguments @("/a")
    foreach ($line in $a.Lines) { Write-Host ([string]$line) }
    Write-Host ""
    if (Test-Path -LiteralPath (Join-Path $env:SystemDrive "hiberfil.sys")) {
        Write-Host "최대절전 파일: 있음 (최대절전 켜짐)"
    }
    else {
        Write-Host "최대절전 파일: 없음 (최대절전 꺼짐)"
    }
    return
}

# ---- 되돌리기 ------------------------------------------------------------
if ($Restore) {
    $backups = @(Get-ChildItem -LiteralPath $stateDir -Filter "power-scheme-backup-*.pow" -File -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending)
    if ($backups.Count -eq 0) {
        throw ("되돌릴 백업이 없습니다: " + (Join-Path $stateDir "power-scheme-backup-*.pow"))
    }
    $file = $backups[0].FullName
    Write-Host ("==== 백업 복원: " + $file)
    $r = Invoke-PowerCfgRaw -Arguments @("/import", $file)
    foreach ($line in $r.Lines) { Write-Host ([string]$line) }
    if ($r.Code -ne 0) {
        throw ("전원 관리 옵션 가져오기에 실패했습니다 (exit " + $r.Code + "): " + $file)
    }
    $newGuid = Get-SchemeGuidFromLines -Lines $r.Lines
    if ($newGuid) {
        $null = Invoke-PowerCfg -Arguments @("/setactive", $newGuid)
    }
    else {
        Write-Host "  경고: 가져온 옵션의 GUID 를 읽지 못했습니다. 전원 옵션 화면에서 직접 선택하세요."
    }
    $null = Invoke-PowerCfg -Arguments @("/hibernate", "on")
    Write-Host ""
    Write-Host ("되돌리기 완료 — 백업 " + $file)
    Write-Host "가져온 옵션이 새 항목으로 추가됩니다. 전원 옵션 화면에서 예전 옵션을 지워도 됩니다."
    return
}

# ---- 현재 전원 옵션 GUID (백업과 적용이 같은 값을 쓴다) ------------------
$activeResult = Invoke-PowerCfgRaw -Arguments @("/getactivescheme")
$activeGuid = Get-SchemeGuidFromLines -Lines $activeResult.Lines

# ---- 적용할 명령 목록 ----------------------------------------------------
$wakeTimerGuid = "BD3B718A-0680-4D9D-8AB2-E1D2B4AC806D"   # SUB_SLEEP > 절전 해제 타이머 허용
$buttonsSubGuid = "4F971E89-EEBD-4455-A8DE-9E59040E7347"  # SUB_BUTTONS
$powerButtonGuid = "7648EFA3-DD9C-4E3E-B05A-7F3DBDB2B9D1" # 전원 버튼 동작

$commands = New-Object System.Collections.ArrayList
[void]$commands.Add(@("/change", "standby-timeout-ac", "0"))
[void]$commands.Add(@("/change", "hibernate-timeout-ac", "0"))
[void]$commands.Add(@("/change", "disk-timeout-ac", "0"))
[void]$commands.Add(@("/change", "monitor-timeout-ac", [string]$MonitorOffMinutes))
if (-not $AllowSleepOnBattery) {
    [void]$commands.Add(@("/change", "standby-timeout-dc", "0"))
    [void]$commands.Add(@("/change", "hibernate-timeout-dc", "0"))
    [void]$commands.Add(@("/change", "disk-timeout-dc", "0"))
    [void]$commands.Add(@("/change", "monitor-timeout-dc", [string]$MonitorOffMinutes))
}
[void]$commands.Add(@("/setacvalueindex", "SCHEME_CURRENT", "SUB_SLEEP", $wakeTimerGuid, "1"))
[void]$commands.Add(@("/setdcvalueindex", "SCHEME_CURRENT", "SUB_SLEEP", $wakeTimerGuid, "1"))
if ($PowerButtonDoNothing) {
    [void]$commands.Add(@("/setacvalueindex", "SCHEME_CURRENT", $buttonsSubGuid, $powerButtonGuid, "0"))
    [void]$commands.Add(@("/setdcvalueindex", "SCHEME_CURRENT", $buttonsSubGuid, $powerButtonGuid, "0"))
}
[void]$commands.Add(@("/hibernate", "off"))
if ($activeGuid) {
    [void]$commands.Add(@("/setactive", $activeGuid))
}

if ($DryRun) {
    Write-Host "==== 실행할 명령 (DryRun — 아무것도 바꾸지 않았습니다) ===="
    Write-Host ("  현재 옵션 백업: powercfg /export `"" + (Join-Path $stateDir "power-scheme-backup-YYYYMMDD-HHMMSS.pow") + "`" <현재 GUID>")
    foreach ($cmd in $commands) { Write-Host ("  powercfg " + ($cmd -join " ")) }
    Write-Host ""
    $dcText = "절전 안 함"
    if ($AllowSleepOnBattery) { $dcText = "건드리지 않음" }
    $buttonText = "그대로"
    if ($PowerButtonDoNothing) { $buttonText = "아무 것도 안 함" }
    Write-Host ("배터리(DC) 설정: " + $dcText)
    Write-Host ("전원 버튼: " + $buttonText)
    Write-Host ("화면 끄기: " + $MonitorOffMinutes + "분")
    return
}

# ---- 백업 ---------------------------------------------------------------
$backupFile = Join-Path $stateDir ("power-scheme-backup-" + (Get-Date).ToString("yyyyMMdd-HHmmss") + ".pow")
if ($activeGuid) {
    Write-Host ("==== 현재 전원 옵션 백업 → " + $backupFile)
    $null = Invoke-PowerCfg -Arguments @("/export", $backupFile, $activeGuid)
    if (-not (Test-Path -LiteralPath $backupFile)) {
        Write-Host "  경고: 백업 파일이 만들어지지 않았습니다. -Restore 로 되돌릴 수 없으니 전원 옵션 화면 값을 직접 확인하세요."
    }
}
else {
    Write-Host "  경고: 현재 전원 옵션 GUID 를 읽지 못해 백업을 만들지 못했습니다."
}

# ---- 적용 ---------------------------------------------------------------
Write-Host ""
Write-Host "==== 전원 설정 적용 ===="
$failures = 0
foreach ($cmd in $commands) {
    $code = Invoke-PowerCfg -Arguments $cmd
    if ($code -ne 0) {
        $failures += 1
        Write-Host ("  경고: exit " + $code + " — " + ($cmd -join " "))
    }
}

Write-Host ""
Write-Host "==== 결과 ===="
Write-Host ("  명령 " + $commands.Count + "개 중 실패 " + $failures + "개")
if ($failures -gt 0) {
    Write-Host "  실패한 항목은 전원 옵션 화면(제어판 > 전원 옵션 > 고급 설정)에서 직접 바꾸세요."
}
Write-Host "  화면 끄기: " + $MonitorOffMinutes + "분 · 컴퓨터 절전: 안 함 · 최대절전: 꺼짐 · 디스크 끄기: 안 함"
Write-Host "  확인: powershell -ExecutionPolicy Bypass -File .\scripts\enable_keep_awake.ps1 -Show"
Write-Host "  되돌리기: powershell -ExecutionPolicy Bypass -File .\scripts\enable_keep_awake.ps1 -Restore"
Write-Host ""
Write-Host "  남은 수동 설정: BIOS 전원 복구(Power On) · Windows 업데이트 활성시간 23:00~01:00 · UPS — AUTOSTART-CHECKLIST.md"
