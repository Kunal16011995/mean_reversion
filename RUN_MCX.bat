@echo off
setlocal EnableDelayedExpansion
title MCX Spread Engine Launcher
color 0B

echo.
echo  ============================================================
echo   MCX SPREAD ENGINE  ^|  2-Leg Calendar Strategy
echo  ============================================================
echo.

cd /d "%~dp0"

python --version >nul 2>&1
if errorlevel 1 (
    echo  [ERROR] Python not found in PATH.
    echo  Download from https://www.python.org/downloads/
    echo  Tick "Add Python to PATH" during install.
    pause & exit /b 1
)
for /f "tokens=*" %%v in ('python --version 2^>^&1') do set PYVER=%%v
echo  Python : %PYVER%

if not exist ".venv\Scripts\activate.bat" (
    echo.
    echo  Creating virtual environment...
    python -m venv .venv
    if errorlevel 1 ( echo  [ERROR] venv creation failed. & pause & exit /b 1 )
    echo  Virtual environment created.
)

call "%~dp0.venv\Scripts\activate.bat"
echo  Venv     : activated

if exist "requirements.txt" (
    echo.
    echo  Checking packages ^(first run takes a few minutes^)...
    python -m pip install -q --upgrade pip
    python -m pip install -q -r requirements.txt
    if errorlevel 1 ( echo  [ERROR] Package install failed. & pause & exit /b 1 )
    echo  Packages : OK
) else (
    echo  [WARN] requirements.txt not found.
    echo  Copy requirements.txt from the NSE folder into this folder.
    echo.
)

echo.
set MISSING=0
for %%f in (mcx_spread_dhan.py CONFIG_MCX.ini dashboard.py dashboard.html) do (
    if not exist "%%f" (
        echo  [ERROR] Missing: %%f
        set MISSING=1
    )
)
if not exist "dashboard.py"   echo          Copy dashboard.py from your NSE SpreadEngine folder.
if not exist "dashboard.html" echo          Copy dashboard.html from your NSE SpreadEngine folder.

if "!MISSING!"=="1" (
    echo.
    echo  ============================================================
    echo   Required files for MCX folder:
    echo     mcx_spread_dhan.py    ^(MCX engine^)
    echo     CONFIG_MCX.ini        ^(MCX settings^)
    echo     dashboard.py          ^(copy from NSE folder^)
    echo     dashboard.html        ^(copy from NSE folder^)
    echo     requirements.txt      ^(copy from NSE folder^)
    echo  ============================================================
    pause & exit /b 1
)
echo  Files    : all present

if not exist "LOGS" mkdir LOGS

echo.
if not exist "DHAN_CREDS.json"        echo  [WARN] DHAN_CREDS.json missing — upload via Settings tab.
if exist "MCX_STUCK_POSITIONS.json"   echo  [WARN] MCX_STUCK_POSITIONS.json exists — resolve manually before trading.

echo.
echo  Starting dashboard server...
start "MCX Spread Dashboard" cmd /k "cd /d "%~dp0" && call .venv\Scripts\activate.bat && echo Dashboard starting... && python dashboard.py || (echo. && echo [ERROR] dashboard.py failed — see above && echo.)"

echo  Waiting for dashboard...
timeout /t 4 /nobreak >nul
start "" "http://localhost:5000"
echo  Browser  : opened http://localhost:5000

echo.
echo  ============================================================
echo   MCX Engine running — logs below.
echo   Dashboard : http://localhost:5000
echo   Close this window to stop the engine.
echo  ============================================================
echo.

python mcx_spread_dhan.py

echo.
echo  ============================================================
echo   MCX Engine stopped.
echo  ============================================================
echo.
pause
