@echo off
setlocal
if not exist "%~dp0app\runtime\python.exe" (
  echo This copy is missing app\runtime\python.exe. GitHub source ZIPs do not include it.
  echo The Windows program is PhotoSweep.exe: https://github.com/Taim-7/Photosweep/releases/latest/download/PhotoSweep.exe
  pause
  exit /b 1
)
cd /d "%~dp0app" || exit /b 1
"%~dp0app\runtime\python.exe" -B "%~dp0app\run.py"
if errorlevel 1 pause
