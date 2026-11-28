@echo off
setlocal EnableExtensions DisableDelayedExpansion

chcp 65001 >nul
set "ROOT=%~dp0"
pushd "%ROOT%" >nul
if errorlevel 1 (
    echo [ERROR] Could not enter project root: "%ROOT%"
    exit /b 1
)

set "CHECKER=%ROOT%tools\check_image_edits.py"
set "PACKAGE=%ROOT%work\imageori"
set "EDITED=%ROOT%work\imageedit"
set "SOURCE=%ROOT%work\extracted\original"
set "REPORT=%ROOT%temp\analysis\image-edit-check.json"

if not exist "%CHECKER%" (
    echo [ERROR] Missing image checker: "%CHECKER%"
    goto :fail
)
if not exist "%PACKAGE%\manifest.json" (
    echo [ERROR] Missing image package manifest: "%PACKAGE%\manifest.json"
    echo [INFO] Export the original images before checking edits.
    goto :fail
)
if not exist "%EDITED%" (
    echo [ERROR] Missing edited image directory: "%EDITED%"
    goto :fail
)
if not exist "%SOURCE%" (
    echo [ERROR] Missing extracted source directory: "%SOURCE%"
    goto :fail
)

where py >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python launcher 'py' was not found in PATH.
    goto :fail
)

echo [INFO] Checking edited PNGs for size, palette, format, and writeback limits...
echo [INFO] Edited directory: "%EDITED%"
py -3 "%CHECKER%" ^
    --package "%PACKAGE%" ^
    --edited "%EDITED%" ^
    --source-root "%SOURCE%" ^
    --report "%REPORT%"
set "RESULT=%ERRORLEVEL%"

if "%RESULT%"=="0" (
    echo [OK] No image limit violations found.
) else (
    echo [ERROR] Image check failed. See the messages above for the affected PNG/resource and limit details.
    echo [INFO] Full report: "%REPORT%"
)

popd
pause
exit /b %RESULT%

:fail
set "RESULT=%ERRORLEVEL%"
if "%RESULT%"=="0" set "RESULT=1"
popd
pause
exit /b %RESULT%
