@echo off
setlocal
cd /d "%~dp0"
set "PY=build\pdf-env\Scripts\python.exe"
if exist "%PY%" goto deps
where py >nul 2>nul
if errorlevel 1 (
    python -m venv build\pdf-env
) else (
    py -3 -m venv build\pdf-env
)
if errorlevel 1 goto fail
:deps
"%PY%" -c "import markdown_it, playwright.sync_api, pypdf" >nul 2>nul
if errorlevel 1 (
    "%PY%" -m pip install -r docs\requirements-pdf.txt
    if errorlevel 1 goto fail
)
if exist "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" goto build
if exist "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" goto build
if exist "%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe" goto build
"%PY%" -m playwright install chromium
if errorlevel 1 goto fail
:build
"%PY%" docs\build_pdf.py
if errorlevel 1 goto fail
start "" "docs\AeroOpt.pdf"
exit /b 0
:fail
echo PDF build failed. Check Python 3.10+, network on first run, and close the old PDF.
pause
exit /b 1
