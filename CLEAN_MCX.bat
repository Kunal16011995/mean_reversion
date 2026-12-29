@echo off
setlocal EnableDelayedExpansion
title MCX Spread Engine — Clean Session
color 0E

echo.
echo  ============================================================
echo   MCX SPREAD ENGINE  ^|  Clean Session
echo  ============================================================
echo.

cd /d "%~dp0"

echo  The following MCX files will be REMOVED:
echo.
echo    MCX_OHLC_CACHE.json
echo    MCX_DASHBOARD_STATE.json
echo    MCX_Clients_Login_Data.json
echo    MCX_SQUAREOFF.signal
echo    MCX_POSITION.json
echo    MCX_TRADE_HISTORY.json
echo    MCX_LIVE_PNL.xlsx
echo.
echo  The following will be KEPT:
echo.
echo    CONFIG_MCX.ini
echo    DHAN_CREDS.json
echo    MCX_STUCK_POSITIONS.json  ^(if exists — resolve manually^)
echo    LOGS^/
echo    All .py .html .bat .txt .ini files
echo.

set /p CONFIRM=  Type YES to confirm clean: 
if /i not "!CONFIRM!"=="YES" (
    echo  Cancelled.
    pause
    exit /b 0
)

echo.
echo  Cleaning...

set REMOVED=0
set SKIPPED=0

for %%f in (
    MCX_OHLC_CACHE.json
    MCX_DASHBOARD_STATE.json
    MCX_Clients_Login_Data.json
    MCX_SQUAREOFF.signal
    MCX_POSITION.json
    MCX_TRADE_HISTORY.json
    MCX_LIVE_PNL.xlsx
) do (
    if exist "%%f" (
        del /f /q "%%f" >nul 2>&1
        if exist "%%f" (
            echo  [WARN] Could not remove: %%f
            set /a SKIPPED+=1
        ) else (
            echo  Removed : %%f
            set /a REMOVED+=1
        )
    ) else (
        echo  Not found: %%f  ^(skipped^)
    )
)

if exist "MCX_STUCK_POSITIONS.json" (
    echo.
    echo  [WARN] MCX_STUCK_POSITIONS.json found — NOT removed.
    echo  Resolve unresolved broker legs manually,
    echo  then delete MCX_STUCK_POSITIONS.json before starting the engine.
)

echo.
echo  ============================================================
echo   Done. Removed !REMOVED! file^(s^). Skipped !SKIPPED!.
echo   Folder is ready for a fresh MCX session.
echo  ============================================================
echo.
pause
