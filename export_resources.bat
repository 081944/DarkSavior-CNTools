@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
py -3 "%~dp0tools\export_game_resources.py" %*
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" echo [ERROR] Export failed. Existing output directories must be moved before re-exporting.
pause
exit /b %RESULT%
