@echo off
chcp 65001 >nul
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo Python not found. Install Python 3.10+ first.
  pause
  exit /b 2
)
python -X utf8 "%~dp0yys_daily.py" --claim
set "yys_exit=%errorlevel%"
echo.
echo Exit code: %yys_exit%
pause
exit /b %yys_exit%
