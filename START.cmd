@echo off
setlocal
cd /d "%~dp0app"
if not exist "%~dp0app\runtime\pythonw.exe" (
  echo Please extract the complete PhotoSweep Windows ZIP first.
  pause
  exit /b 1
)
if not exist "%~dp0app\run.py" (
  echo Please extract the complete PhotoSweep Windows ZIP first.
  pause
  exit /b 1
)
start "PhotoSweep" "%~dp0app\runtime\pythonw.exe" -B "%~dp0app\run.py"
