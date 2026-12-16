@echo off
setlocal EnableExtensions DisableDelayedExpansion
rem Resolve the script path once before changing the working directory.
set "PS_ROOT=%~dp0"
pushd "%PS_ROOT%." || exit /b 1
if not exist "%PS_ROOT%setup_environment.py" goto missing_script
if not exist "%PS_ROOT%requirements-win64.txt" goto missing_lock
if defined pythonLocation if exist "%pythonLocation%\python.exe" goto try_hosted
goto try_launcher

:try_hosted
"%pythonLocation%\python.exe" -I "%PS_ROOT%setup_environment.py" --check-python
if not errorlevel 1 goto use_hosted
echo The configured Python path did not pass the check. Trying the Python launcher.

:try_launcher
py -3.12-64 -I "%PS_ROOT%setup_environment.py" --check-python
if not errorlevel 1 goto use_launcher

:try_python
python -I "%PS_ROOT%setup_environment.py" --check-python
if not errorlevel 1 goto use_path
echo PhotoSweep needs 64-bit Python 3.12 from python.org.
echo Install Python, then reopen SETUP.cmd.
echo https://www.python.org/downloads/windows/
set "EXITCODE=2"
goto done

:missing_script
echo Missing setup_environment.py beside SETUP.cmd.
goto not_extracted

:missing_lock
echo Missing requirements-win64.txt beside SETUP.cmd.

:not_extracted
echo Extract the whole ZIP into a new folder first.
set "EXITCODE=3"
goto done

:use_hosted
"%pythonLocation%\python.exe" -I "%PS_ROOT%setup_environment.py"
goto finished

:use_launcher
py -3.12-64 -I "%PS_ROOT%setup_environment.py"
goto finished

:use_path
python -I "%PS_ROOT%setup_environment.py"

:finished
set "EXITCODE=%ERRORLEVEL%"

:done
popd
if /I "%~1"=="--quiet" exit /b %EXITCODE%
pause
exit /b %EXITCODE%

