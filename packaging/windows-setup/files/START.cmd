@echo off
setlocal EnableExtensions DisableDelayedExpansion
rem Resolve the script path once before changing the working directory.
set "PS_ROOT=%~dp0"
pushd "%PS_ROOT%." || exit /b 1
if /I "%~1"=="--smoke-test" goto smoke
if not exist "%PS_ROOT%.photosweep-venv\.photosweep-ready" (
    echo Run SETUP.cmd once first, then reopen START.cmd.
    pause
    popd
    exit /b 2
)
if not exist "%PS_ROOT%.photosweep-venv\Scripts\pythonw.exe" (
    echo Setup is incomplete. Run SETUP.cmd, or extract into a new folder.
    pause
    popd
    exit /b 2
)
start "" "%PS_ROOT%.photosweep-venv\Scripts\pythonw.exe" -E -B "%PS_ROOT%windows_entry.py"
set "EXITCODE=%ERRORLEVEL%"
goto done
:smoke
if not exist "%PS_ROOT%.photosweep-venv\.photosweep-ready" (
    popd
    exit /b 2
)
"%PS_ROOT%.photosweep-venv\Scripts\python.exe" -E -B "%PS_ROOT%windows_entry.py" --smoke-test
set "EXITCODE=%ERRORLEVEL%"
:done
popd
exit /b %EXITCODE%

