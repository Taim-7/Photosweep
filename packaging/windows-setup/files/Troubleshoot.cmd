@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
if not exist "%~dp0.photosweep-venv\Scripts\python.exe" (
    echo Run SETUP.cmd first.
    pause
    popd
    exit /b 2
)
"%~dp0.photosweep-venv\Scripts\python.exe" -E -B "%~dp0windows_entry.py"
set "EXITCODE=%ERRORLEVEL%"
echo If startup failed, check %%LOCALAPPDATA%%\PhotoSweep-GitHub\startup-error.log.
echo Logs can contain local filenames. Review them before sharing.
pause
popd
exit /b %EXITCODE%

