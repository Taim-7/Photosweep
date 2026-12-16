@echo off
setlocal EnableExtensions DisableDelayedExpansion
rem Resolve the script path once before changing the working directory.
set "PS_ROOT=%~dp0"
pushd "%PS_ROOT%." || exit /b 1
if not exist "%PS_ROOT%.photosweep-venv\Scripts\python.exe" (
    echo Run SETUP.cmd first.
    pause
    popd
    exit /b 2
)
"%PS_ROOT%.photosweep-venv\Scripts\python.exe" -E -B "%PS_ROOT%windows_entry.py"
set "EXITCODE=%ERRORLEVEL%"
echo If startup failed, check %%LOCALAPPDATA%%\PhotoSweep-GitHub\startup-error.log.
echo Logs can contain local filenames. Review them before sharing.
pause
popd
exit /b %EXITCODE%

