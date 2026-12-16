@echo off
setlocal
set "P02_SOURCE_EXE=%~dp0..\dist\P02\release\desktop-v2.4.0\SlowlyHealth.exe"
if not exist "%P02_SOURCE_EXE%" (
    echo P02 acceptance build is missing: dist\P02\release\desktop-v2.4.0\SlowlyHealth.exe 1>&2
    pause
    exit /b 1
)
if not defined TEMP (
    echo TEMP is not configured. The P02 isolated acceptance profile cannot be located. 1>&2
    pause
    exit /b 1
)

set "P02_ROOT=%TEMP%\SlowlyHealth-P02"
set "P02_PROFILE=%P02_ROOT%\acceptance"
set "P02_APP=%P02_ROOT%\application"
if not exist "%P02_APP%\SlowlyHealth.exe" (
    if not exist "%P02_APP%" mkdir "%P02_APP%"
    copy /y "%P02_SOURCE_EXE%" "%P02_APP%\SlowlyHealth.exe" >nul
    if errorlevel 1 (
        echo Could not create the isolated copy of the P02 build. 1>&2
        pause
        exit /b 1
    )
)
start "" "%P02_APP%\SlowlyHealth.exe" --data-dir "%P02_PROFILE%"
if errorlevel 1 (
    echo Could not start the P02 acceptance build. 1>&2
    pause
    exit /b 1
)
exit /b 0
