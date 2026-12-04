@echo off
setlocal
cd /d "%~dp0"
set "PLG_PYTHON="
for %%V in (3.14 3.13 3.12) do (
    if not defined PLG_PYTHON (
        py -%%V -c "import sys; assert sys.version_info >= (3,12)" >nul 2>&1
        if not errorlevel 1 set "PLG_PYTHON=py -%%V"
    )
)
if not defined PLG_PYTHON (
    echo Install Python 3.12 or newer with the Windows Python launcher from python.org.
    exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
    %PLG_PYTHON% -m venv .venv
    if errorlevel 1 exit /b 1
)
".venv\Scripts\python.exe" -c "import sys; assert sys.version_info >= (3,12)"
if errorlevel 1 (
    echo The existing .venv needs Python 3.12 or newer. Recreate it before continuing.
    exit /b 1
)
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 exit /b 1
".venv\Scripts\python.exe" -m app.launcher prepare
if errorlevel 1 exit /b 1
".venv\Scripts\python.exe" -m app.cli migrate
if errorlevel 1 exit /b 1
".venv\Scripts\python.exe" -m app.launcher admin
if errorlevel 1 exit /b 1
for /f "tokens=1,2" %%A in ('".venv\Scripts\python.exe" -m app.launcher address') do (
    set "APP_HOST=%%A"
    set "APP_PORT=%%B"
)
if not defined APP_PORT exit /b 1
start "" /b ".venv\Scripts\python.exe" -m app.launcher browser
".venv\Scripts\python.exe" -m uvicorn app.main:app --host %APP_HOST% --port %APP_PORT% --workers 1
exit /b %errorlevel%
