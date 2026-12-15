@echo off
cd /d "%~dp0"
powershell -NoProfile -File "%~dp0publish.ps1"
pause
