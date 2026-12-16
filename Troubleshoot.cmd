@echo off
setlocal
cd /d "%~dp0app"
if not exist "%~dp0app\runtime\python.exe" (
  echo Please extract the complete PhotoSweep Windows ZIP first.
  pause
  exit /b 1
)
"%~dp0app\runtime\python.exe" -B "%~dp0app\run.py"
if errorlevel 1 pause
