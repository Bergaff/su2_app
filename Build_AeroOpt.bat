@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "PYTHONHOME="
set "PYTHONPATH="
set "PYTHONUTF8=1"
set "PY=build\exe-env\Scripts\python.exe"
"%PY%" -c "import sys" >nul 2>&1
if not errorlevel 1 goto build
py -3.12 -m venv build\exe-env
if errorlevel 1 python -m venv build\exe-env
if errorlevel 1 goto fail
:build
"%PY%" build_exe.py --with-mesh %*
if errorlevel 1 goto fail
pause
exit /b 0
:fail
echo Build failed. Check Python 3.12 x64 and the errors above.
pause
exit /b 1
