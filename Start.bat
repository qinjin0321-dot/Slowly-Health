@echo off
cd /d "%~dp0"
where py >nul 2>nul
if not errorlevel 1 (
  py -3 launcher.py
) else (
  where python >nul 2>nul
  if errorlevel 1 (
    echo Python 3.9 or newer is required. Install it from https://www.python.org/downloads/
    pause
    exit /b 1
  )
  python launcher.py
)
pause
