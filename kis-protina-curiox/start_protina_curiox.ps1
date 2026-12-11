<#
.SYNOPSIS
  kis-protina-curiox — 집 PC 장중 자동매매 실행 스크립트 (프로티나 468530 / 큐리옥스 445680).

.DESCRIPTION
  기본은 **섀도(주문 0건)** 입니다. 실제 주문은 -Live 스위치로
  KIS_ENV=live · DRY_RUN=false · ALLOW_LIVE=true 세 값을 함께 켤 때만 나가고,
  그때도 runner 안의 종목 화이트리스트·종목당 40만/합산 80만 하드캡·당일 락·
  일일 건수/금액·갭/슬리피지/유동성 가드가 모두 앞에서 막습니다.
  값(앱키·계좌)은 이 폴더의 `.env` 에 둡니다(커밋 금지).

.EXAMPLE
  .\start_protina_curiox.ps1                 # 섀도 감시(주문 없음)
  .\start_protina_curiox.ps1 -Live           # 실전 자동매매(2중 잠금 3조건 충족)
  .\start_protina_curiox.ps1 -Live -Once     # 1주기만 점검
  .\start_protina_curiox.ps1 -Force          # 장 시간 밖이어도 1주기
#>
param(
    [switch]$Live,
    [switch]$Once,
    [switch]$Force,
    [int]$Interval = 60
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

# ---------------------------------------------------------------- .env
$envFile = Join-Path $root ".env"
if (Test-Path $envFile) {
    Get-Content $envFile | ForEach-Object {
        $line = $_.Trim()
        if ($line -eq "" -or $line.StartsWith("#")) { return }
        $idx = $line.IndexOf("=")
        if ($idx -lt 1) { return }
        $name = $line.Substring(0, $idx).Trim()
        $value = $line.Substring($idx + 1).Trim().Trim('"').Trim("'")
        if (-not [Environment]::GetEnvironmentVariable($name)) {
            [Environment]::SetEnvironmentVariable($name, $value)
        }
    }
    Write-Host "[환경] .env 를 읽었습니다: $envFile"
} else {
    Write-Host "[환경] .env 가 없습니다 — 샘플/섀도로만 실행됩니다. env.example 을 복사해 .env 로 만드세요."
}

# ---------------------------------------------------------------- 모드
if ($Live) {
    $env:KIS_ENV = "live"
    $env:DRY_RUN = "false"
    $env:ALLOW_LIVE = "true"
} else {
    $env:KIS_ENV = "paper"
    $env:DRY_RUN = "true"
    $env:ALLOW_LIVE = "false"
}

$missing = @()
foreach ($name in @("KIS_APP_KEY", "KIS_APP_SECRET", "KIS_CANO")) {
    if (-not [Environment]::GetEnvironmentVariable($name)) { $missing += $name }
}
if ($missing.Count -gt 0) {
    Write-Host "[경고] KIS 자격증명이 없습니다: $($missing -join ', ')"
    if ($Live) {
        Write-Host "[중단] -Live 는 자격증명이 있어야 의미가 있습니다. .env 를 채우세요."
        exit 2
    }
}

$gate = if ($Live) { "실전 자동매매 (KIS_ENV=live · DRY_RUN=false · ALLOW_LIVE=true)" } else { "섀도/계획 전용 (주문 0건)" }
Write-Host "[모드] $gate"

# ---------------------------------------------------------------- 장 시간
if (-not $Force) {
    $now = Get-Date
    $open = Get-Date -Hour 9 -Minute 0 -Second 0
    $close = Get-Date -Hour 15 -Minute 30 -Second 0
    $weekend = ($now.DayOfWeek -eq [DayOfWeek]::Saturday) -or ($now.DayOfWeek -eq [DayOfWeek]::Sunday)
    if ($weekend -or $now -lt $open -or $now -gt $close) {
        Write-Host "[대기] $($now.ToString('yyyy-MM-dd HH:mm')) — 장 시간(평일 09:00~15:30)이 아닙니다."
        Write-Host "       강제로 1주기 돌리려면 -Force 를 붙이세요."
        exit 0
    }
}

# ---------------------------------------------------------------- python
$python = $env:PROTINA_PYTHON
if (-not $python) { $python = "python" }

$runArgs = @("run_loop.py", "--source", "live", "--interval", "$Interval")
if ($Once) { $runArgs += "--once" }
if ($Force) { $runArgs += "--force" }

Write-Host "[실행] $python $($runArgs -join ' ')"
& $python @runArgs
exit $LASTEXITCODE
