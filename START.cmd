@echo off
setlocal
if not exist "%~dp0app\runtime\pythonw.exe" (
  echo This copy is missing app\runtime\pythonw.exe. GitHub source ZIPs do not include it.
  echo The Windows program is PhotoSweep.exe: https://github.com/Taim-7/Photosweep/releases/latest/download/PhotoSweep.exe
  pause
  exit /b 1
)
if not exist "%~dp0app\run.py" (
  echo app\run.py is missing beside this launcher. Extract the whole portable ZIP into a new folder.
  pause
  exit /b 1
)
cd /d "%~dp0app" || exit /b 1
start "PhotoSweep" "%~dp0app\runtime\pythonw.exe" -B "%~dp0app\run.py"
