#!/bin/bash
# Deploy the held MCX bot as a compiled binary.
# Run this as user mean_reversion_gold after the source folder has been copied to the VPS.
set -e

PROJECT="/home/mean_reversion_gold/mcx_dhan_live_held/mcx_dhan_live"
OLD_PROJECT="/home/mean_reversion_gold/mcx_dhan_live"
SCREEN_NAME="mcx"

echo "==> Stopping old MCX bot..."
pkill -f "mcx_spread_dhan" || true
pkill -f "/home/mean_reversion_gold/mcx_dhan_live/dashboard.py" || true
screen -X -S "$SCREEN_NAME" quit || true
sleep 2

echo "==> Preparing Python venv..."
if [ ! -d "$PROJECT/.venv" ]; then
    python3 -m venv "$PROJECT/.venv"
fi
source "$PROJECT/.venv/bin/activate"

if ! command -v gcc &>/dev/null; then
    echo "ERROR: gcc is not installed. As root, run: apt-get update && apt-get install -y gcc"
    exit 1
fi

echo "==> Installing build tools and dependencies..."
pip install --quiet --upgrade pip
pip install --quiet nuitka requests pyotp pytz websocket-client openpyxl flask

cd "$PROJECT"

echo "==> Patching engine to share Dhan token with LongTerm bot..."
python3 patch_token_share.py

echo "==> Building compiled engine binary (this takes 5-15 minutes)..."
python3 build_embedded.py

echo "==> Creating operator settings (paper mode, capital)..."
cat > settings.ini <<'EOF'
[trading]
trade_flag = False
start_capital = 10000000
EOF

echo "==> Preserving existing Dhan credentials..."
if [ -f "$OLD_PROJECT/DHAN_CREDS.json" ]; then
    cp -v "$OLD_PROJECT/DHAN_CREDS.json" "$PROJECT/DHAN_CREDS.json"
else
    echo "WARNING: $OLD_PROJECT/DHAN_CREDS.json not found. Place DHAN_CREDS.json in $PROJECT manually."
fi

echo "==> Creating run script..."
cat > RUN_MCX_HELD.sh <<'EOF'
#!/bin/bash
set -e
cd /home/mean_reversion_gold/mcx_dhan_live_held/mcx_dhan_live
source .venv/bin/activate

# Load Telegram credentials
set -a
source telegram.env 2>/dev/null || true
set +a

# Stop any existing watcher screen
screen -X -S mcx_telegram quit 2>/dev/null || true

echo "Starting Telegram watcher..."
screen -S mcx_telegram -dm bash -c 'cd /home/mean_reversion_gold/mcx_dhan_live_held/mcx_dhan_live && source .venv/bin/activate && python telegram_watcher.py'

echo "Starting held dashboard server..."
python dashboard.py &
DASH_PID=$!

echo "Starting held MCX engine binary..."
./dist/mcx_spread_dhan.dist/mcx_spread_dhan.bin

wait $DASH_PID
EOF
chmod +x RUN_MCX_HELD.sh

echo "==> Restricting source-file permissions..."
chmod 600 CONFIG_MCX.ini mcx_spread_dhan.py _embedded.py build_embedded.py patch_token_share.py setup_held.sh 2>/dev/null || true

echo "==> Starting bot in screen session '$SCREEN_NAME'..."
screen -S "$SCREEN_NAME" -dm bash -c 'cd /home/mean_reversion_gold/mcx_dhan_live_held/mcx_dhan_live && ./RUN_MCX_HELD.sh'

sleep 6
echo ""
echo "==> Status check:"
ps aux | grep -E "mcx_spread_dhan|dashboard" | grep -v grep || true
ss -tlnp | grep 5000 || true
screen -ls || true

echo ""
echo "Done. Dashboard: http://157.20.183.78:5000"
