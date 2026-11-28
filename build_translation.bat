@echo off
setlocal EnableExtensions DisableDelayedExpansion

chcp 65001 >nul
set "ROOT=%~dp0"
cd /d "%ROOT%"

set "MANIFEST=%ROOT%work\manifests\translated-full-cd-dram.json"
set "REPORT=%ROOT%temp\build-report-latest.json"
set "SOURCE_TREE=temp\extracted\translated-full-cd-dram"
set "OUTPUT_DIR=output\translated-full-cd-dram"
set "PACKAGE_NAME=Dark Savior translated-full-cd-dram"
set "FAILED_STEP=unknown step"
set "EXIT_CODE=1"
set "POWERSHELL="

if not exist "%MANIFEST%" (
    set "FAILED_STEP=build manifest check"
    echo [ERROR] Missing build manifest: "%MANIFEST%"
    goto :fail
)

if not exist "%ROOT%work\translation" (
    set "FAILED_STEP=translated text check"
    echo [ERROR] Missing translated text directory: "%ROOT%work\translation"
    goto :fail
)

where py >nul 2>&1
if errorlevel 1 (
    set "FAILED_STEP=Python launcher check"
    echo [ERROR] Python launcher 'py' was not found in PATH.
    goto :fail
)

where pwsh >nul 2>&1
if not errorlevel 1 set "POWERSHELL=pwsh.exe"
if not defined POWERSHELL if exist "%ProgramFiles%\PowerShell\7\pwsh.exe" set "POWERSHELL=%ProgramFiles%\PowerShell\7\pwsh.exe"
if not defined POWERSHELL if exist "%ProgramW6432%\PowerShell\7\pwsh.exe" set "POWERSHELL=%ProgramW6432%\PowerShell\7\pwsh.exe"
if not defined POWERSHELL if exist "%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" set "POWERSHELL=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not defined POWERSHELL (
    set "FAILED_STEP=PowerShell check"
    echo [ERROR] No usable PowerShell executable was found.
    goto :fail
)

echo [1/3] Building translated resource tree...
py -3 "%ROOT%tools\build_game_translation.py" ^
    --manifest "%MANIFEST%" ^
    --replace-output ^
    --report "%REPORT%"
if errorlevel 1 (
    set "FAILED_STEP=translated resource build"
    set "EXIT_CODE=%ERRORLEVEL%"
    goto :fail
)

py -3 "%ROOT%tools\report_image_import.py" --report "%REPORT%"

echo [2/3] Packaging BIN/CUE image...
"%POWERSHELL%" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%ROOT%tools\rebuild.ps1" ^
    -SourcePath "%SOURCE_TREE%" ^
    -OutputDirectory "%OUTPUT_DIR%" ^
    -Name "%PACKAGE_NAME%"
if errorlevel 1 (
    set "FAILED_STEP=BIN/CUE packaging"
    set "EXIT_CODE=%ERRORLEVEL%"
    goto :fail
)

echo [3/3] Verifying BIN/CUE image...
"%POWERSHELL%" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%ROOT%tools\verify.ps1" ^
    -CuePath "%OUTPUT_DIR%\%PACKAGE_NAME%.cue"
if errorlevel 1 (
    set "FAILED_STEP=package verification"
    set "EXIT_CODE=%ERRORLEVEL%"
    goto :fail
)

echo.
echo [OK] Translation build, packaging, and verification completed.
echo [INFO] Report: "%REPORT%"
pause
exit /b 0

:fail
if "%EXIT_CODE%"=="0" set "EXIT_CODE=1"
echo [ERROR] Failed during %FAILED_STEP%. Exit code: %EXIT_CODE%
echo [ERROR] Report: "%REPORT%"
pause
exit /b %EXIT_CODE%
