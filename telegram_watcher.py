#!/usr/bin/env python3
"""Watch MCX_DASHBOARD_STATE.json and send paper-trade entry/exit alerts to Telegram.

Scope: entry, exit, and total realized PnL per trade. No SL alerts (MCX spread
strategy has no explicit SL). No EOD report.
"""
import json
import os
import time
import requests

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(PROJECT_DIR, "MCX_DASHBOARD_STATE.json")

# Telegram credentials (edit here or set env vars)
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

SEND_URL = "https://api.telegram.org/bot{token}/sendMessage"


def send_telegram(text: str) -> bool:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return False
    try:
        resp = requests.post(
            SEND_URL.format(token=TELEGRAM_BOT_TOKEN),
            json={"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML"},
            timeout=15,
        )
        return resp.status_code == 200
    except Exception as exc:
        print(f"Telegram send failed: {exc}")
        return False


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def fmt_position(pos, symbol="?"):
    side = pos.get("side", "?")
    entry = pos.get("entry_spread", "?")
    lots = pos.get("leg_lots") or [1, 1]
    lots_str = f"{lots[0]}:{lots[1]}" if isinstance(lots, (list, tuple)) else str(lots)
    return (
        f"<b>{symbol}</b>\n"
        f"Side: {side}\n"
        f"Lots: {lots_str}\n"
        f"Entry spread: {entry}"
    )


def main():
    print("MCX Telegram watcher started")
    print(f"Watching: {STATE_FILE}")

    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("WARNING: Telegram token/chat not configured.")

    last_positions = {}
    last_closed_count = 0

    while True:
        time.sleep(5)
        state = load_state()
        if not state:
            continue

        positions = state.get("positions", {}) or {}
        closed_trades = state.get("closed_trades", []) or []

        # New entries
        for sym, pos in positions.items():
            if sym not in last_positions:
                msg = f"🟢 <b>ENTRY</b>\n{fmt_position(pos, sym)}"
                send_telegram(msg)

        # Exits + realized PnL
        if len(closed_trades) > last_closed_count:
            for trade in closed_trades[last_closed_count:]:
                symbol = trade.get("Symbol", "?")
                side = trade.get("Side", "?")
                pnl = trade.get("Total PnL", 0)
                lots = trade.get("Lots", "1:1")
                exit_spread = trade.get("Exit Spread", "?")
                emoji = "✅" if pnl >= 0 else "❌"
                msg = (
                    f"{emoji} <b>EXIT</b>\n"
                    f"<b>{symbol}</b> | Side: {side}\n"
                    f"Lots: {lots}\n"
                    f"Exit spread: {exit_spread}\n"
                    f"Total PnL: ₹{pnl:.2f}"
                )
                send_telegram(msg)
            last_closed_count = len(closed_trades)

        last_positions = positions


if __name__ == "__main__":
    main()
