#!/bin/bash
# MCX Spread Engine — macOS clean session (double-click in Finder)
cd "$(dirname "$0")" || exit 1
FILES="MCX_OHLC_CACHE.json MCX_DASHBOARD_STATE.json MCX_Clients_Login_Data.json MCX_SQUAREOFF.signal MCX_POSITION.json MCX_TRADE_HISTORY.json MCX_LIVE_PNL.xlsx"
echo "Will remove: $FILES"
read -r -p "Type YES to confirm clean: " C
[ "$C" = "YES" ] || { echo "Cancelled."; exit 0; }
for f in $FILES; do [ -f "$f" ] && rm -f "$f" && echo "Removed: $f"; done
[ -f MCX_STUCK_POSITIONS.json ] && echo "[WARN] MCX_STUCK_POSITIONS.json kept — resolve manually."
echo "Done."; read -r
