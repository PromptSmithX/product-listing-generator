@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
set "RUN_LIVE_GEMINI=0"
cd /d "%~dp0"
if errorlevel 1 exit /b 1
if exist ".venv-build\Scripts\python.exe" goto dependencies
for %%V in (3.14 3.13 3.12) do (
    py -%%V -c "import sys; assert sys.version_info >= (3,12)" >nul 2>&1
    if not errorlevel 1 (
        py -%%V -m venv .venv-build
        if errorlevel 1 exit /b 1
        goto dependencies
    )
)
echo Install Python 3.14, 3.13 or 3.12 with the Python launcher first.
exit /b 1

:dependencies
".venv-build\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 exit /b 1
".venv-build\Scripts\python.exe" -m pip install -r requirements.txt --upgrade pyinstaller
if errorlevel 1 exit /b 1
".venv-build\Scripts\python.exe" scripts\build_installer.py
exit /b %errorlevel%
