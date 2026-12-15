@echo off
setlocal
set "P01_EXE=%~dp0..\dist\P01\rev2\SlowlyHealth.exe"
if not exist "%P01_EXE%" (
    echo P01 acceptance revision 2 is missing: dist\P01\rev2\SlowlyHealth.exe 1>&2
    pause
    exit /b 1
)
if not defined TEMP (
    echo TEMP is not configured. The P01 acceptance profile cannot be located. 1>&2
    pause
    exit /b 1
)

set "P01_PROFILE=%TEMP%\SlowlyHealth-P01\acceptance"
start "" "%P01_EXE%" --data-dir "%P01_PROFILE%" --no-update-check
if errorlevel 1 (
    echo Could not start the P01 acceptance build. 1>&2
    pause
    exit /b 1
)
exit /b 0
