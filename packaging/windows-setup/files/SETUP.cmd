@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
where py.exe >nul 2>&1
if errorlevel 1 goto try_python
py -3.12 -I "%~dp0setup_environment.py" --check-python >nul 2>&1
if not errorlevel 1 goto use_launcher
:try_python
where python.exe >nul 2>&1
if errorlevel 1 goto missing_python
python -I "%~dp0setup_environment.py" --check-python >nul 2>&1
if errorlevel 1 goto missing_python
python -I "%~dp0setup_environment.py"
goto finished
:use_launcher
py -3.12 -I "%~dp0setup_environment.py"
goto finished
:missing_python
echo PhotoSweep needs 64-bit Python 3.12 from python.org.
echo Install Python, then reopen SETUP.cmd.
echo https://www.python.org/downloads/windows/
set "EXITCODE=2"
goto done
:finished
set "EXITCODE=%ERRORLEVEL%"
:done
popd
if /I "%~1"=="--quiet" exit /b %EXITCODE%
pause
exit /b %EXITCODE%

