@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
if not exist "%~dp0setup_environment.py" goto not_extracted
if not exist "%~dp0requirements-win64.txt" goto not_extracted
if defined pythonLocation if exist "%pythonLocation%\python.exe" goto try_hosted
goto try_launcher

:try_hosted
"%pythonLocation%\python.exe" -I "%~dp0setup_environment.py" --check-python
if not errorlevel 1 goto use_hosted
echo The configured Python path did not pass the check. Trying the Python launcher.

:try_launcher
py -3.12-64 -I "%~dp0setup_environment.py" --check-python
if not errorlevel 1 goto use_launcher

:try_python
python -I "%~dp0setup_environment.py" --check-python
if not errorlevel 1 goto use_path
echo PhotoSweep needs 64-bit Python 3.12 from python.org.
echo Install Python, then reopen SETUP.cmd.
echo https://www.python.org/downloads/windows/
set "EXITCODE=2"
goto done

:not_extracted
echo Setup files are missing. Extract the whole ZIP into a new folder first.
set "EXITCODE=3"
goto done

:use_hosted
"%pythonLocation%\python.exe" -I "%~dp0setup_environment.py"
goto finished

:use_launcher
py -3.12-64 -I "%~dp0setup_environment.py"
goto finished

:use_path
python -I "%~dp0setup_environment.py"

:finished
set "EXITCODE=%ERRORLEVEL%"

:done
popd
if /I "%~1"=="--quiet" exit /b %EXITCODE%
pause
exit /b %EXITCODE%

