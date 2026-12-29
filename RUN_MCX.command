#!/bin/bash
# MCX Spread Engine — macOS launcher (double-click in Finder)
cd "$(dirname "$0")" || exit 1
echo "============================================================"
echo "  MCX SPREAD ENGINE  |  2-Leg Calendar Strategy (NM/MF/NF)"
echo "============================================================"
command -v python3 >/dev/null || { echo "[ERROR] python3 not found. Install from python.org"; read -r; exit 1; }
[ -d .venv ] || python3 -m venv .venv || { echo "[ERROR] venv creation failed"; read -r; exit 1; }
source .venv/bin/activate
python -m pip install -q --upgrade pip
python -m pip install -q -r requirements.txt || { echo "[ERROR] package install failed"; read -r; exit 1; }
mkdir -p LOGS
[ -f DHAN_CREDS.json ]       || echo "[WARN] DHAN_CREDS.json missing"
[ -f MCX_STUCK_POSITIONS.json ] && echo "[WARN] MCX_STUCK_POSITIONS.json exists — resolve manually before trading"
python dashboard.py > LOGS/dashboard_console.log 2>&1 &
DASH_PID=$!
trap 'kill $DASH_PID 2>/dev/null' EXIT
sleep 4 && open "http://localhost:5000"
python mcx_spread_dhan.py
echo "MCX Engine stopped. Press Enter to close."; read -r
