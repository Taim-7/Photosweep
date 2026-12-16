@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
if /I "%~1"=="--smoke-test" goto smoke
if not exist "%~dp0.photosweep-venv\.photosweep-ready" (
    echo Run SETUP.cmd once first, then reopen START.cmd.
    pause
    popd
    exit /b 2
)
if not exist "%~dp0.photosweep-venv\Scripts\pythonw.exe" (
    echo Setup is incomplete. Run SETUP.cmd, or extract into a new folder.
    pause
    popd
    exit /b 2
)
start "" "%~dp0.photosweep-venv\Scripts\pythonw.exe" -E -B "%~dp0windows_entry.py"
set "EXITCODE=%ERRORLEVEL%"
goto done
:smoke
if not exist "%~dp0.photosweep-venv\.photosweep-ready" (
    popd
    exit /b 2
)
"%~dp0.photosweep-venv\Scripts\python.exe" -E -B "%~dp0windows_entry.py" --smoke-test
set "EXITCODE=%ERRORLEVEL%"
:done
popd
exit /b %EXITCODE%

