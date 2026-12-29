"""
Calendar Spread Engine — Web Dashboard
Works in both NSE and MCX folders — auto-detects which engine is present.
Run: python dashboard.py
Open: http://localhost:5000
"""

import json, os, re, configparser, statistics
from datetime import datetime, timedelta
from flask import Flask, jsonify, request, send_from_directory

app = Flask(__name__)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# ── Packaged build support ──────────────────────────────────────
# Compiled builds carry the dashboard HTML inside the binary (module `_embedded`)
# and expose ONLY a small whitelist of settings for operators to edit.
try:
    import _embedded as _emb
except Exception:
    _emb = None
PACKAGED = _emb is not None and bool(getattr(_emb, "DASHBOARD_HTML", ""))

# ── MCX is the only engine here ──
IS_MCX = True if PACKAGED else os.path.exists(os.path.join(BASE_DIR, "mcx_spread_dhan.py"))

STATE_FILE      = "MCX_DASHBOARD_STATE.json"  if IS_MCX else "DASHBOARD_STATE.json"
OHLC_FILE       = "MCX_OHLC_CACHE.json"       if IS_MCX else "OHLC_CACHE.json"
SQUAREOFF_FILE  = "MCX_SQUAREOFF.signal"       if IS_MCX else "SQUAREOFF.signal"
# Packaged: operators edit settings.ini (safe toggles only). Dev: full CONFIG_MCX.ini.
CONFIG_FILE     = "settings.ini" if PACKAGED else ("CONFIG_MCX.ini" if IS_MCX else "CONFIG.ini")
CONFIG_PATH     = os.path.join(BASE_DIR, CONFIG_FILE)

# Settings an operator is allowed to see/change in a packaged build.
SETTINGS_WHITELIST = {
    "trading": {"trade_flag", "trade_type", "lot_multiplier", "start_capital"},
    "timing":  {"start_time", "stop_new_trades", "eod_exit_time"},
    "dhan":    {"product_type", "qty_mode"},
    "symbols": {"symbols", "exception_symbols"},
}
def _allowed(sec, key):
    return (not PACKAGED) or key in SETTINGS_WHITELIST.get(sec, set())

print(f"Dashboard: {'PACKAGED ' if PACKAGED else ''}MCX mode | state={STATE_FILE} | config={CONFIG_FILE}")

# ── Helpers ───────────────────────────────────────
def _read_json(fname, default=None):
    path = os.path.join(BASE_DIR, fname)
    if not os.path.exists(path):
        return default
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default

def _cfg_get(section, key, fallback=None):
    try:
        cfg = configparser.ConfigParser(inline_comment_prefixes=("#",))
        cfg.read(CONFIG_PATH, encoding="utf-8")
        return cfg.get(section, key, fallback=fallback)
    except Exception:
        return fallback

# ── Static ────────────────────────────────────────
@app.route("/")
def index():
    if PACKAGED:
        from flask import Response
        return Response(_emb.DASHBOARD_HTML, mimetype="text/html")
    return send_from_directory(BASE_DIR, "dashboard.html")

# ── Live state ────────────────────────────────────
@app.route("/api/state")
def state():
    return jsonify(_read_json(STATE_FILE, {}))

# ── Synthetic calendar ladder ─────────────────────
@app.route("/api/ladder")
def ladder():
    return jsonify(_read_json("MCX_LADDER.json", {}))

@app.route("/api/ladder_order", methods=["POST"])
def ladder_order():
    """Real orders can come from here, so only this computer may call it."""
    if request.remote_addr not in ("127.0.0.1", "::1") or not request.is_json \
            or request.host.split(":")[0] not in ("localhost", "127.0.0.1"):
        return jsonify({"ok": False, "error": "ladder orders are accepted only from http://localhost:5000"}), 403
    b = request.get_json(silent=True) or {}
    try:
        req = {"action": str(b.get("action", "")).upper(), "symbol": str(b.get("symbol", "")).upper(),
               "side": str(b.get("side", "")).upper(), "limit": float(b.get("limit") or 0),
               "gap": None if b.get("gap") in (None, "") else float(b["gap"]),
               "trigger": str(b.get("trigger") or "").upper() or None,
               "id": int(b.get("id") or 0),
               "ts": datetime.now().timestamp()}
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "bad price"}), 400
    path = os.path.join(BASE_DIR, "MCX_LADDER_REQ.json")
    if os.path.exists(path) and datetime.now().timestamp() - os.path.getmtime(path) < 5:
        return jsonify({"ok": False, "error": "the previous click is still being processed, try again"}), 409
    with open(path + ".tmp", "w") as f:
        json.dump(req, f)
    os.replace(path + ".tmp", path)
    return jsonify({"ok": True})

# ── Historical spread chart ───────────────────────
@app.route("/api/history/<symbol>")
def history(symbol):
    sym_u = symbol.upper().strip()
    bands = float(_cfg_get("strategy", "std_dev_bands", "1.5") or 1.5)

    # ── Try engine OHLC cache first (zero extra API calls) ───
    cache_path = os.path.join(BASE_DIR, OHLC_FILE)
    if os.path.exists(cache_path):
        try:
            with open(cache_path) as f:
                ohlc = json.load(f)

            if IS_MCX:
                # MCX calendar id "GOLDM_NM" → legs GOLDM_near / GOLDM_mid
                # Ratio id "SILVER_SILVERM_NN" → SILVER_near / SILVERM_near
                CAL = {"NM": ("near", "mid"), "MF": ("mid", "far"), "NF": ("near", "far")}
                RAT = {"NN": ("near", "near"), "MM": ("mid", "mid"), "FF": ("far", "far")}
                base, _, tag = sym_u.rpartition("_")
                if tag in CAL and base:
                    fpos, bpos = CAL[tag]
                    fk, bk = f"{base}_{fpos}", f"{base}_{bpos}"
                elif tag in RAT and "_" in base:
                    big, _, small = base.partition("_")
                    fpos, bpos = RAT[tag]
                    fk, bk = f"{big}_{fpos}", f"{small}_{bpos}"
                else:
                    return jsonify({"error": f"unknown spread id {sym_u}"}), 404
                if fk in ohlc and bk in ohlc:
                    m1 = dict(zip(ohlc[fk]["dt"], ohlc[fk]["c"]))
                    m2 = dict(zip(ohlc[bk]["dt"], ohlc[bk]["c"]))
                    common = sorted(set(m1) & set(m2))
                    if len(common) >= 2:
                        spread = [float(m1[t]) - float(m2[t]) for t in common]
                        mean = statistics.fmean(spread); std = statistics.pstdev(spread)
                        return jsonify({
                            "symbol": sym_u, "timestamps": common,
                            "spread": [round(v, 4) for v in spread],
                            "mean": round(mean,4), "upper": round(mean+bands*std,4),
                            "lower": round(mean-bands*std,4), "std": round(std,4),
                            "candles": len(common), "source": "cache",
                        })
                return jsonify({"error": "MCX OHLC cache not ready - wait for stats refresh"}), 404
            else:
                # NSE: keys are "{SYMBOL}_{EXPIRY}" e.g. "RELIANCE_26MAR"
                near = (_cfg_get("expiries","near","26MAR") or "26MAR").upper().strip()
                mid  = (_cfg_get("expiries","mid", "26APR") or "26APR").upper().strip()
                far  = (_cfg_get("expiries","far", "26MAY") or "26MAY").upper().strip()
                keys = {"near": f"{sym_u}_{near}", "mid": f"{sym_u}_{mid}",
                        "far":  f"{sym_u}_{far}"}

            if all(k in ohlc for k in keys.values()):
                mN = dict(zip(ohlc[keys["near"]]["dt"], ohlc[keys["near"]]["c"]))
                mM = dict(zip(ohlc[keys["mid"]]["dt"],  ohlc[keys["mid"]]["c"]))
                mF = dict(zip(ohlc[keys["far"]]["dt"],  ohlc[keys["far"]]["c"]))
                common = sorted(set(mN) & set(mM) & set(mF))
                if len(common) >= 2:
                    spread = [float(mN[t]) - 2.0*float(mM[t]) + float(mF[t]) for t in common]
                    mean = statistics.fmean(spread); std = statistics.pstdev(spread)
                    return jsonify({
                        "symbol": sym_u, "timestamps": common,
                        "spread": [round(v, 4) for v in spread],
                        "mean": round(mean,4), "upper": round(mean+bands*std,4),
                        "lower": round(mean-bands*std,4), "std": round(std,4),
                        "candles": len(common), "source": "cache",
                    })
        except Exception:
            pass

    # No external fallback — the chart uses the engine's Dhan OHLC cache only.
    return jsonify({"error": "OHLC cache not ready — wait for the engine's first stats refresh"}), 404

# ── CSV downloads (permanent journals in TRADES/) ──
import csv, io
from flask import Response

TRADES_CSV = os.path.join(BASE_DIR, "TRADES", "MCX_TRADES.csv")
ORDERS_CSV = os.path.join(BASE_DIR, "TRADES", "MCX_ORDERS.csv")
TRADE_COLS = ["Trade ID","Date","Symbol","Calendar","Kind","Mode","Side",
              "Front Contract","Back Contract","Front Lots","Back Lots",
              "Entry Time","Entry Spread","Front Entry","Back Entry",
              "Exit Time","Exit Spread","Front Exit","Back Exit",
              "Rs per Spread Pt","Front PnL","Back PnL","Total PnL",
              "Holding Mins","Exit Reason","Exec Status","Price Source",
              "Entry Order IDs","Exit Order IDs"]
ORDER_COLS = ["Time","Date","Event","Order ID","Tag","Contract","Security ID","Side",
              "Order Type","Qty (lots)","API Qty","Price","Status","Filled Qty","Avg Fill Price","Message"]

def _csv_response(rows, cols, filename):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    for r in rows: w.writerow({c: r.get(c, "") for c in cols})
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"',
                             "Cache-Control": "no-store"})

def _read_csv(path):
    if not os.path.exists(path): return [], None
    with open(path, newline="", encoding="utf-8") as fh:
        rd = csv.DictReader(fh)
        return list(rd), rd.fieldnames

def _range_filter(rows):
    """?range=today (default) | all | YYYY-MM-DD  — optional &from=YYYY-MM-DD&to=YYYY-MM-DD"""
    rng = (request.args.get("range") or "today").strip().lower()
    frm, to = request.args.get("from"), request.args.get("to")
    if frm or to:
        frm = frm or "0000-00-00"; to = to or "9999-99-99"
        return [r for r in rows if frm <= (r.get("Date") or "") <= to], f"{frm}_to_{to}"
    if rng == "all": return rows, "all"
    day = datetime.now().strftime("%Y-%m-%d") if rng == "today" else rng
    return [r for r in rows if (r.get("Date") or "") == day], day.replace("-", "")

@app.route("/api/download/trades")
def download_trades():
    rows, cols = _read_csv(TRADES_CSV)
    rows, tag = _range_filter(rows)
    return _csv_response(rows, cols or TRADE_COLS, f"mcx_trades_{tag}.csv")

@app.route("/api/download/orders")
def download_orders():
    rows, cols = _read_csv(ORDERS_CSV)
    rows, tag = _range_filter(rows)
    return _csv_response(rows, cols or ORDER_COLS, f"mcx_orders_{tag}.csv")

@app.route("/api/download/positions")
def download_positions():
    st = _read_json(STATE_FILE, {}) or {}
    rows = []
    for kind, book in (("ALGO", st.get("positions") or {}), ("DISC", st.get("disc_positions") or {})):
        for sym, p in book.items():
            ep = p.get("entry_prices") or {}
            rows.append({"Book": kind, "Symbol": sym, "Side": p.get("side"), "Mode": "LIVE" if p.get("is_live") or p.get("legs") else "SIM",
                         "Entry Time": p.get("entry_time"), "Entry Spread": p.get("entry_spread"),
                         "Front Entry": ep.get("front"), "Back Entry": ep.get("back"),
                         "Target Mean": p.get("mean"), "Lots": ":".join(str(x) for x in (p.get("leg_lots") or [])),
                         "Rs per Spread Pt": p.get("pnl_mult"),
                         "Open PnL": p.get("open_pnl", p.get("live_pnl")), "Margin": p.get("margin"),
                         "Entry Order IDs": " ".join(p.get("entry_order_ids") or [])})
    cols = ["Book","Symbol","Side","Mode","Entry Time","Entry Spread","Front Entry","Back Entry",
            "Target Mean","Lots","Rs per Spread Pt","Open PnL","Margin","Entry Order IDs"]
    return _csv_response(rows, cols, f"mcx_open_positions_{datetime.now():%Y%m%d_%H%M}.csv")

@app.route("/api/journal/summary")
def journal_summary():
    rows, _ = _read_csv(TRADES_CSV)
    days = sorted({r.get("Date") for r in rows if r.get("Date")})
    return jsonify({"trades": len(rows), "days": len(days),
                    "first": days[0] if days else None, "last": days[-1] if days else None})

# ── CONFIG read ───────────────────────────────────
@app.route("/api/config", methods=["GET"])
def get_config():
    try:
        cfg = configparser.ConfigParser(inline_comment_prefixes=("#",))
        if os.path.exists(CONFIG_PATH):
            cfg.read(CONFIG_PATH, encoding="utf-8")
        out = {}
        for section in cfg.sections():
            keys = {k: v for k, v in cfg[section].items() if _allowed(section, k)}
            if keys:
                out[section] = keys
        out["_config_file"] = CONFIG_FILE
        out["_packaged"] = PACKAGED
        return jsonify(out)
    except Exception as e:
        return jsonify({"error": str(e)}), 500

# ── CONFIG write ──────────────────────────────────
@app.route("/api/config", methods=["POST"])
def save_config():
    try:
        updates = request.get_json()
        if not updates:
            return jsonify({"ok": False, "error": "no data"}), 400
        changes = {}
        for dotkey, val in updates.items():
            if dotkey.startswith("_"): continue
            if "." in dotkey:
                sec, key = dotkey.split(".", 1)
                sec = sec.strip().lower(); key = key.strip().lower()
                if not _allowed(sec, key):
                    continue   # packaged build: never write strategy keys
                changes[(sec, key)] = str(val).strip()
        if not changes:
            return jsonify({"ok": False, "error": "no editable settings in request"}), 400
        # settings.ini (packaged) may not exist yet, or may lack a section/key: rebuild via parser
        cfg = configparser.ConfigParser(inline_comment_prefixes=("#",))
        if os.path.exists(CONFIG_PATH):
            cfg.read(CONFIG_PATH, encoding="utf-8")
        if PACKAGED:
            for (sec, key), v in changes.items():
                if not cfg.has_section(sec): cfg.add_section(sec)
                cfg.set(sec, key, v)
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                f.write("# MCX Spread Engine - operator settings (safe toggles only).\n")
                f.write("# The trading strategy is compiled into the program and is not here.\n\n")
                cfg.write(f)
            return jsonify({"ok": True, "updated": len(changes), "file": CONFIG_FILE})
        # dev mode: in-place line edit of CONFIG_MCX.ini (preserves comments)
        with open(CONFIG_PATH, encoding="utf-8") as f:
            lines = f.readlines()
        current_section = None
        new_lines = []
        for line in lines:
            stripped = line.strip()
            m = re.match(r'^\[(.+)\]', stripped)
            if m:
                current_section = m.group(1).lower()
                new_lines.append(line); continue
            if current_section and "=" in stripped and not stripped.startswith("#"):
                key = stripped.split("=", 1)[0].strip().lower()
                lookup = (current_section, key)
                if lookup in changes:
                    indent = len(line) - len(line.lstrip())
                    new_lines.append(" " * indent + key + " = " + changes[lookup] + "\n")
                    continue
            new_lines.append(line)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            f.writelines(new_lines)
        return jsonify({"ok": True, "updated": len(changes), "file": CONFIG_FILE})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

@app.route("/api/disc_leg", methods=["POST"])
def disc_leg():
    """
    Modify or cancel a specific discretionary leg order.
    Body: {"symbol": "RELIANCE", "oid": "180003PXBGPSP07",
           "action": "MODIFY"|"CANCEL", "price": 235.5}
    Writes to DISC_LEG_FILE which engine reads on next tick.
    """
    LEG_FILE = "MCX_DISC_LEG.json" if IS_MCX else "DISC_LEG.json"
    try:
        body = request.get_json() or {}
        symbol = str(body.get("symbol", "")).strip().upper()
        oid    = str(body.get("oid",    "")).strip()
        action = str(body.get("action", "")).strip().upper()
        price  = float(body.get("price", 0) or 0)
        if not symbol or not oid or action not in ("MODIFY", "CANCEL"):
            return jsonify({"ok": False, "error": "symbol, oid, action=MODIFY|CANCEL required"}), 400
        with open(os.path.join(BASE_DIR, LEG_FILE), "w") as f:
            json.dump({"symbol": symbol, "oid": oid, "action": action, "price": price}, f)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

# ── Discretionary entry / exit ────────────────────
DISC_FILE = "MCX_DISCRETIONARY.json" if IS_MCX else "DISCRETIONARY.json"

@app.route("/api/discretionary", methods=["POST"])
def discretionary():
    """
    Write DISCRETIONARY.json signal for engine to pick up next loop tick.
    Body: {"symbol": "RELIANCE", "action": "ENTER"|"EXIT", "side": "LONG"|"SHORT"}
    side is required for ENTER; ignored for EXIT.
    """
    try:
        body = request.get_json()
        if not body:
            return jsonify({"ok": False, "error": "no body"}), 400
        symbol = str(body.get("symbol", "")).strip().upper()
        action = str(body.get("action", "")).strip().upper()
        side   = str(body.get("side",   "")).strip().upper()
        if not symbol or action not in ("ENTER", "EXIT"):
            return jsonify({"ok": False, "error": "symbol and action=ENTER|EXIT required"}), 400
        if action == "ENTER" and side not in ("LONG", "SHORT"):
            return jsonify({"ok": False, "error": "side=LONG|SHORT required for ENTER"}), 400
        payload = {"symbol": symbol, "action": action, "side": side}
        with open(os.path.join(BASE_DIR, DISC_FILE), "w") as f:
            json.dump(payload, f)
        return jsonify({"ok": True, "written": payload})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

# ── LIVE symbol filter (buttons on the Live Spreads tab) ──
LIVE_FILTER_FILE = "MCX_LIVE_FILTER.json"

@app.route("/api/live_filter", methods=["GET", "POST"])
def live_filter():
    path = os.path.join(BASE_DIR, LIVE_FILTER_FILE)
    if request.method == "GET":
        return jsonify(_read_json(LIVE_FILTER_FILE, {"live": None}) or {"live": None})
    try:
        body = request.get_json(force=True, silent=True) or {}
        syms = sorted({str(x).strip().upper() for x in (body.get("live") or [])
                       if re.fullmatch(r"[A-Za-z0-9_&-]{1,20}", str(x).strip())})
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"live": syms}, f)
        os.replace(tmp, path)
        return jsonify({"ok": True, "live": syms})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

# ── LIVE / SIM mode toggle ──
MODE_FILE = "MCX_MODE.json"

@app.route("/api/mode", methods=["GET", "POST"])
def mode():
    path = os.path.join(BASE_DIR, MODE_FILE)
    if request.method == "GET":
        return jsonify(_read_json(MODE_FILE, {}) or {})
    try:
        body = request.get_json(force=True, silent=True) or {}
        live = bool(body.get("live"))
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"live": live}, f)
        os.replace(tmp, path)
        return jsonify({"ok": True, "live": live})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

# ── Square-off ────────────────────────────────────
@app.route("/api/squareoff", methods=["POST"])
def squareoff():
    try:
        with open(os.path.join(BASE_DIR, SQUAREOFF_FILE), "w") as f:
            f.write("squareoff")
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

# ── File uploads ──────────────────────────────────
@app.route("/api/upload/<filetype>", methods=["POST"])
def upload(filetype):
    allowed = {
        "dhan_creds": "DHAN_CREDS.json",
        "margin":     "MARGIN.xlsx",
        "position":   "POSITION.json",
    }
    if filetype not in allowed:
        return jsonify({"ok": False, "error": "unknown file type"}), 400
    if "file" not in request.files:
        return jsonify({"ok": False, "error": "no file"}), 400
    f = request.files["file"]
    dest = os.path.join(BASE_DIR, allowed[filetype])
    f.save(dest)
    return jsonify({"ok": True, "saved": allowed[filetype]})

# ── MCX endpoints (kept for compatibility if accessed directly) ───
@app.route("/api/mcx/state")
def mcx_state():
    return jsonify(_read_json("MCX_DASHBOARD_STATE.json", {}))

@app.route("/api/mcx/squareoff", methods=["POST"])
def mcx_squareoff():
    try:
        with open(os.path.join(BASE_DIR, "MCX_SQUAREOFF.signal"), "w") as f:
            f.write("squareoff")
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

if __name__ == "__main__":
    print(f"Dashboard: http://localhost:5000  ({'MCX' if IS_MCX else 'NSE'} mode)")
    app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)
