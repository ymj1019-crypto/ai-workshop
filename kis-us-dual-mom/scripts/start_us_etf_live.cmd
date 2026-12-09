@echo off
rem ===================================================================
rem  kis-us-dual-mom - always-on entry point for the home PC.
rem  Double-click (or a desktop shortcut to this file) to start the loop.
rem
rem  - Keeps a console window open and runs run_daily.ps1 once per
rem    weekday at 23:40 KST (America/US market open 23:30).
rem  - The window must stay open; closing it stops the loop.
rem  - All Korean status text is printed by run_loop.ps1 (UTF-8 BOM).
rem    This file stays ASCII-only so cmd.exe never mangles it.
rem  - Korean path note: keep the repo path free of characters your
rem    console codepage cannot show, or the window title looks odd.
rem
rem  Usage:
rem    start_us_etf_live.cmd                 normal run
rem    start_us_etf_live.cmd -Plan           plan only, never sends
rem    start_us_etf_live.cmd -Python "C:\Python312\python.exe"
rem ===================================================================
chcp 65001 >nul
setlocal
title kis-us-dual-mom live loop (weekdays 23:40 KST)

rem Run from this file's own folder so relative paths in run_loop.ps1 hold.
cd /d "%~dp0"

set "LOOP=%~dp0run_loop.ps1"
if not exist "%LOOP%" (
    echo.
    echo [ERROR] run_loop.ps1 was not found next to this file.
    echo         expected: %LOOP%
    echo         Open the ai-workshop folder and run "git pull" first.
    echo.
    pause
    exit /b 1
)

set "PS_EXE=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%PS_EXE%" set "PS_EXE=powershell.exe"

echo.
echo Starting kis-us-dual-mom loop
echo   script : %LOOP%
if "%~1"=="" (echo   args   : none - default python) else (echo   args   : %*)
echo   The window shows KST time, .env lock state and the next run.
echo   Keep it open. Close it or press Ctrl+C to stop the loop.
echo.

"%PS_EXE%" -NoProfile -ExecutionPolicy Bypass -File "%LOOP%" %*
set "RC=%ERRORLEVEL%"

echo.
echo The loop has ended (exit code %RC%).
echo Read the last lines above, then press any key to close this window.
pause
endlocal & exit /b %RC%
