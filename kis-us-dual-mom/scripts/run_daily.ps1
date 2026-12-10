<#
.SYNOPSIS
  kis-us-dual-mom 일일 실행(무인) — 계획 또는 전송 1회, 로그는 logs\YYYY-MM-DD.log 에 append.

.DESCRIPTION
  저장소 어디에서 부르든 스크립트 위치를 기준으로 kis-us-dual-mom 폴더로 이동해
  .env 를 환경변수로 올린 뒤 runner.py 를 실행한다.

  안전장치(무인 실행용)
    - NAV 는 항상 --nav 로 명시 전달한다(env USD_NAV, 비우면 680). --nav 없이 돌면
      계좌 총자산이 예산이 되어 다른 자산까지 주문에 쓰인다.
    - .env 에 ALLOW_LIVE=true(또는 1/yes)가 없으면 --send 로 가지 않고 --plan 으로 내려간다.
      ("잠금 상태 — 계획만 실행" 을 로그에 남긴다)
    - 미체결 주문 조회(ccnl)가 실패하면 runner 가 --send 를 중단하고 13 을 돌려준다(fail-closed).
      스크립트는 그 종료코드를 그대로 넘기므로 스케줄러 화면에 '실패(13)'로 남고 주문은 나가지 않는다.
    - -Plan 을 주면 ALLOW_LIVE 와 무관하게 --plan 으로만 돈다.
    - 로그 머리에 KIS_ENV · DRY_RUN · ALLOW_LIVE · NAV 값을 남겨, 나중에 왜 주문이 안 나갔는지
      로그만으로 재구성할 수 있게 한다.
    - 종료코드는 runner.py 것을 그대로 돌려준다(작업 스케줄러가 실패를 볼 수 있게).
      runner 종료코드: 0 정상 · 2 데이터 없음 · 3 DRY_RUN=true · 4 매도 거부 ·
      9 실전 잠금 · 10 원화 상한 초과 · 11 주문가능금액 부족 · 12 당일 중복 전송 차단 ·
      13 미체결 주문 조회 실패(확인 불가, fail-closed — 주문 나가지 않음) ·
      14 주문가능금액 조회 실패(fail-closed) · 15 --nav 와 계좌 보유 불일치(주문 나가지 않음) ·
      16 전송 중 네트워크 오류(접수 여부 미확인, 락은 partial).

.PARAMETER Plan
  전송 없이 --plan --fetch 로만 실행한다(수동 점검용).

.PARAMETER Python
  파이썬 실행 파일. 기본 "python" (PATH 에 있을 때). 예: "C:\Python312\python.exe"

.PARAMETER LogDir
  로그 폴더. 기본 kis-us-dual-mom\logs

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\run_daily.ps1 -Plan

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\run_daily.ps1
#>
[CmdletBinding()]
param(
    [switch]$Plan,
    [string]$Python = "python",
    [string]$LogDir = ""
)

$ErrorActionPreference = "Stop"

# ---- 위치 ----------------------------------------------------------------
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..\..")).Path
$appDir = Join-Path $repoRoot "kis-us-dual-mom"
if (-not (Test-Path (Join-Path $appDir "runner.py"))) {
    throw "runner.py 를 찾지 못했습니다: $appDir"
}
Set-Location -LiteralPath $appDir

if (-not $LogDir) { $LogDir = Join-Path $appDir "logs" }
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$logFile = Join-Path $LogDir ((Get-Date).ToString("yyyy-MM-dd") + ".log")

function Write-RunLog {
    param([string]$Text)
    Add-Content -LiteralPath $logFile -Value $Text -Encoding utf8
}

# 콘솔이 아닌 곳(스케줄러)에서도 한글이 깨지지 않게 한다.
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
$env:PYTHONIOENCODING = "utf-8"

# ---- .env 로드 -----------------------------------------------------------
$envFile = Join-Path $appDir ".env"
if (Test-Path -LiteralPath $envFile) {
    foreach ($line in (Get-Content -LiteralPath $envFile -Encoding utf8)) {
        $t = $line.Trim()
        if (-not $t) { continue }
        if ($t.StartsWith("#")) { continue }
        if ($t -match '^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$') {
            $name = $Matches[1].Trim()
            $raw = $Matches[2].Trim()
            # 따옴표 밖 '#' 이후는 주석으로 자른다 — README 예시처럼 'ALLOW_LIVE=true   # ...'
            # 처럼 값 뒤에 붙은 주석이 값에 섞이면 ALLOW_LIVE 가 조용히 거짓이 된다(W-01).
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
            Set-Item -Path ("Env:" + $name) -Value $value
        }
    }
}

$allowLive = $false
$allowRaw = ""
if ($null -ne $env:ALLOW_LIVE) { $allowRaw = $env:ALLOW_LIVE.Trim().ToLower() }
$allowLive = @("true", "1", "yes") -contains $allowRaw
$allowText = if ($allowLive) { "true" } else { "false" }
$kisEnv = if ($env:KIS_ENV) { $env:KIS_ENV } else { "(미설정: 기본 paper)" }
$dryRun = if ($env:DRY_RUN) { $env:DRY_RUN } else { "(미설정: 기본 true)" }

# ---- NAV 고정 -----------------------------------------------------------
# 무인 실행에서 --nav 없이 --fetch 하면 잔고의 '계좌 총자산'(tot_asst_amt)이 예산이 되어
# 다른 자산까지 주문에 쓰인다. 테스트 자본을 USD_NAV 로 고정하고 항상 --nav 로 넘긴다.
$nav = $env:USD_NAV
$navSource = "env USD_NAV"
if (-not $nav) {
    $nav = "680"
    $navSource = "기본값(USD_NAV 미설정)"
}
if ($nav -notmatch '^\d+(\.\d+)?$') {
    throw "USD_NAV 는 숫자(USD)여야 합니다: '$nav'"
}
$navText = "$nav ($navSource)"

# ---- 실행 모드 -----------------------------------------------------------
$mode = "send"
$runnerArgs = @("runner.py", "--send", "--fetch")
if ($Plan) {
    $mode = "plan"
    $runnerArgs = @("runner.py", "--plan", "--fetch")
}
elseif (-not $allowLive) {
    $mode = "plan(잠금)"
    $runnerArgs = @("runner.py", "--plan", "--fetch")
}
$runnerArgs += @("--nav", $nav)

Write-RunLog ("")
Write-RunLog ("==== {0} 시작 | 모드 {1} | KIS_ENV {2} | DRY_RUN {3} | ALLOW_LIVE {4} | NAV={5}" -f `
        (Get-Date).ToString("yyyy-MM-dd HH:mm:ss"), $mode, $kisEnv, $dryRun, $allowText, $navText)
if (-not $Plan -and -not $allowLive) {
    Write-RunLog "잠금 상태 — 계획만 실행 (.env 에 ALLOW_LIVE=true 가 없어 --plan 으로 내려갔습니다)"
}
if ($navSource -ne "env USD_NAV") {
    Write-RunLog "NAV 고정 — USD_NAV 가 없어 기본 680 USD 로 실행합니다. .env 의 USD_NAV 로 테스트 자본을 명시하세요."
}
Write-RunLog ("명령: {0} {1}" -f $Python, ($runnerArgs -join " "))

# ---- 실행 ----------------------------------------------------------------
$exitCode = 1
$stopwatch = [System.Diagnostics.Stopwatch]::StartNew()
$prevEap = $ErrorActionPreference
# native 명령(python)의 stderr 를 2>&1 로 받을 때 $ErrorActionPreference='Stop' 이면
# NativeCommandError 로 끊겨 종료코드가 1 로 뭉개진다(PS 5.1). runner 는 차단 사유를 모두
# stderr 로 내므로, 호출부만 'Continue' 로 낮추고 finally 에서 원래 값으로 되돌린다(W-02,
# run_loop.ps1 과 같은 패턴). 이 가드가 없으면 12·13·15 같은 '주문 안 나감' 코드가 1(실행 오류)로 보인다.
$ErrorActionPreference = "Continue"
try {
    & $Python @runnerArgs 2>&1 | ForEach-Object { Write-RunLog ([string]$_) }
    if ($null -ne $LASTEXITCODE) { $exitCode = [int]$LASTEXITCODE } else { $exitCode = 0 }
}
catch {
    Write-RunLog ("실행 오류: " + $_.Exception.Message)
    $exitCode = 1
}
finally {
    $ErrorActionPreference = $prevEap
    $stopwatch.Stop()
}

Write-RunLog ("==== 종료코드 {0} | 소요 {1:N1}s" -f $exitCode, $stopwatch.Elapsed.TotalSeconds)

exit $exitCode
