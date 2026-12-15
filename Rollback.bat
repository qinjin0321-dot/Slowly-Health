@echo off
cd /d "%~dp0"
echo Close the running launcher before rollback.
where py >nul 2>nul
if not errorlevel 1 (py -3 launcher.py --rollback) else (python launcher.py --rollback)
pause
