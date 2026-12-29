# ============================================================
# MCX CALENDAR SPREAD ENGINE — DHAN INTEGRATED
# ============================================================
# 2-leg calendar spreads on MCX commodity futures:
#     NM = Near − Mid      MF = Mid − Far      NF = Near − Far
# Each calendar is an independent instrument with its own mean/std,
# position, P&L and dashboard row (id = "<SYMBOL>_<NM|MF|NF>", e.g. GOLDM_NM).
#
# Everything runs on DhanHQ API v2 — no Fyers:
#   Contracts : Dhan instrument master (MCX FUTCOM)
#   Live data : Dhan Live Market Feed WebSocket (Full packet → best bid/ask)
#   History   : Dhan /v2/charts/intraday (5-min candles for mean/std)
#   Orders    : Dhan /v2/orders  (exchangeSegment="MCX_COMM")
# Config: CONFIG_MCX.ini
#
# P&L  : ₹ P&L = Δspread × (₹ per ₹1 move for 1 lot) × lot_multiplier
#        The ₹-per-₹1 table lives in CONFIG_MCX.ini [pnl_per_rupee].
#        Only symbols listed there are traded.
#
#   Near/Mid/Far contracts are resolved at startup from the Dhan instrument
#   master (active MCX futures sorted by expiry). No manual rollover.
# ============================================================

import configparser as _cp, os as _os
from typing import Dict

# ── Packaged build support ────────────────────────────────
# When compiled (Nuitka), a generated module `_embedded` carries the STRATEGY
# config baked into the binary (so operators can't read the rules). Operators
# then edit only a small, safe whitelist in an external settings.ini.
# In source/dev mode `_embedded` is absent and CONFIG_MCX.ini is read as before.
try:
    import _embedded as _emb          # built by build/make_embedded.py
except Exception:
    _emb = None
PACKAGED = _emb is not None and bool(getattr(_emb, "STRATEGY_INI", ""))

# Only these sections/keys may be overridden by an operator's settings.ini.
# Everything else (the strategy: [strategy], [pnl_per_rupee], [ratio_spreads],
# symbols.calendars, symbols.ratio_pairs, [data]) is embedded and NOT overridable.
_SETTINGS_WHITELIST = {
    "trading": {"trade_flag", "trade_type", "lot_multiplier", "start_capital"},
    "timing":  {"start_time", "stop_new_trades", "eod_exit_time"},
    "dhan":    {"product_type", "qty_mode"},
    "symbols": {"symbols", "exception_symbols"},
}
SETTINGS_FILE = "settings.ini"

def _overlay_settings(cfg: "_cp.ConfigParser"):
    """Overlay ONLY whitelisted keys from an external settings.ini onto cfg."""
    if not _os.path.exists(SETTINGS_FILE):
        return
    ext = _cp.ConfigParser(inline_comment_prefixes=("#",))
    try: ext.read(SETTINGS_FILE, encoding="utf-8")
    except Exception as exc:
        print(f"settings.ini read error ({exc}) - using built-in defaults"); return
    for sec, keys in _SETTINGS_WHITELIST.items():
        if not ext.has_section(sec): continue
        for k in keys:
            if ext.has_option(sec, k):
                if not cfg.has_section(sec): cfg.add_section(sec)
                cfg.set(sec, k, ext.get(sec, k))

def _load_config(path: str = "CONFIG_MCX.ini") -> _cp.ConfigParser:
    cfg = _cp.ConfigParser(inline_comment_prefixes=("#",))
    if PACKAGED:
        cfg.read_string(_emb.STRATEGY_INI)      # hidden, compiled-in strategy config
        _overlay_settings(cfg)                  # operator's safe toggles only
        return cfg
    if not _os.path.exists(path):
        raise FileNotFoundError(
            f"CONFIG_MCX.ini not found at {_os.path.abspath(path)}.\n"
            "Place CONFIG_MCX.ini in the same folder as this script."
        )
    cfg.read(path, encoding="utf-8")
    _overlay_settings(cfg)                       # settings.ini optional in dev too
    return cfg

_cfg = _load_config()
def _get(s,k,fb=None): return _cfg.get(s,k,fallback=str(fb) if fb is not None else None)
def _getbool(s,k,fb=False): return (_get(s,k,str(fb)) or "").strip().lower() in ("true","1","yes")
def _getfloat(s,k,fb=0.0):
    try: return float(_get(s,k,fb))
    except: return fb
def _getint(s,k,fb=0):
    try: return int(_get(s,k,fb))
    except: return fb

# ── Config ────────────────────────────────────────────────
trade_flag     = _getbool ("trading","trade_flag",    False)
trade_type     = (_get    ("trading","trade_type",    "LIMIT") or "LIMIT").upper().strip()
lot_multiplier = _getint  ("trading","lot_multiplier",1)
START_CAPITAL  = _getfloat("trading","start_capital", 2500000)
START_TIME      = _get("timing","start_time",      "09:05")
STOP_NEW_TRADES = _get("timing","stop_new_trades", "23:30")
EOD_EXIT_TIME   = _get("timing","eod_exit_time",   "23:45")
_sym_raw       = _get("symbols","symbols","") or ""
CONFIGURED_SYMBOLS = [s.strip().upper() for s in _sym_raw.split(",") if s.strip()]
MIN_ACTIVE_CONTRACTS = max(2,_getint("symbols","min_active_contracts",2))  # 2 = Near-Mid only, 3 = all calendars

# ── ₹ P&L per ₹1 price move, for ONE lot (from MCX contract specs) ──
# Overridden by CONFIG_MCX.ini [pnl_per_rupee]. Only these symbols are traded.
DEFAULT_PNL_PER_RUPEE = {}   # real table lives only in the (masked) embedded config / CONFIG_MCX.ini
PNL_PER_RUPEE: Dict[str,float] = {}
if _cfg.has_section("pnl_per_rupee"):
    for _k,_v in _cfg.items("pnl_per_rupee"):
        try:
            _fv=float(str(_v).strip())
            if _fv>0: PNL_PER_RUPEE[_k.strip().upper()]=_fv
        except Exception: pass
if not PNL_PER_RUPEE: PNL_PER_RUPEE=dict(DEFAULT_PNL_PER_RUPEE)

# Which calendars to trade per symbol: NM (Near−Mid), MF (Mid−Far), NF (Near−Far)
CALENDAR_DEFS = {"NM":(0,1), "MF":(1,2), "NF":(0,2)}
_cal_raw = _get("symbols","calendars","NM,MF,NF") or "NM,MF,NF"
CALENDARS = [c.strip().upper() for c in _cal_raw.split(",") if c.strip().upper() in CALENDAR_DEFS] or ["NM","MF","NF"]

# ── Ratio spreads between a big and a small contract of the same metal ──
# BIG − SMALL, traded BIG x r1 lots : SMALL x r2 lots, expiries paired by position:
#   NN = near BIG vs near SMALL,  MM = mid vs mid,  FF = far vs far
# Config [ratio_spreads]:  SILVER/SILVERM = 1:6   (both quoted per kg → ₹30 vs 6×₹5 = ₹30 per ₹1)
#                          GOLD/GOLDM     = 1:10  (both quoted per 10 g → ₹100 vs 10×₹10)
DEFAULT_RATIO_SPREADS = {}  # real ratios live only in the (masked) embedded config / CONFIG_MCX.ini
RATIO_DEFS = {"NN":(0,0), "MM":(1,1), "FF":(2,2)}
RATIO_SPREADS: Dict[tuple,tuple] = {}
if _cfg.has_section("ratio_spreads"):
    for _k,_v in _cfg.items("ratio_spreads"):
        try:
            _a,_b = [x.strip().upper() for x in _k.split("/")]
            _r1,_r2 = [int(x.strip()) for x in str(_v).split(":")]
            if _a and _b and _r1>0 and _r2>0: RATIO_SPREADS[(_a,_b)]=(_r1,_r2)
        except Exception:
            print(f"CONFIG WARNING: bad [ratio_spreads] line '{_k} = {_v}' (use BIG/SMALL = 1:6)")
else:
    RATIO_SPREADS = dict(DEFAULT_RATIO_SPREADS)
_rp_raw = _get("symbols","ratio_pairs","NN,MM,FF") or "NN,MM,FF"
RATIO_PAIRS = [c.strip().upper() for c in _rp_raw.split(",") if c.strip().upper() in RATIO_DEFS] or ["NN","MM","FF"]
STD_DEV_BANDS     = _getfloat("strategy","std_dev_bands",    1.5)
STD_LOOKBACK_DAYS = _getint  ("strategy","std_lookback_days",3)
STD_TIMEFRAME     = _get     ("strategy","std_timeframe",    "5")
BREAKEVEN_PCT     = _getfloat("strategy","breakeven_pct",    0.02)
MIN_TRADE_PNL     = _getint  ("strategy","min_trade_pnl",     0)    # 0 = disabled
MIN_CANDLES       = _getint  ("strategy","min_candles",      50)
_exc_raw          = _get("symbols","exception_symbols","") or _get("strategy","exception_symbols","") or ""
EXCEPTION_SYMBOLS = [s.strip() for s in _exc_raw.split(",") if s.strip()]
STATS_REFRESH_SEC= _getint ("data","stats_refresh_sec",300)
QUOTE_STALE_SECS = _getint ("data","quote_stale_secs", 15)
MARGIN_REFRESH_SEC = max(60,_getint("data","margin_refresh_sec",300))   # Dhan margin calculator cadence
FILL_POLL_INTERVAL = _getfloat("execution","fill_poll_interval",0.3)
FILL_POLL_TIMEOUT  = _getint  ("execution","fill_poll_timeout", 15)
PLACE_RETRY_COUNT  = _getint  ("execution","place_retry_count", 3)
# Dhan-specific order settings
DHAN_PRODUCT_TYPE = (_get("dhan","product_type","MARGIN") or "MARGIN").upper().strip()  # MARGIN (carry) | INTRADAY
DEPTH_QTY_UNIT   = (_get("dhan","depth_qty_unit","LOTS") or "LOTS").upper().strip()   # unit of bid/ask qty in Dhan's feed
DHAN_QTY_MODE     = (_get("dhan","qty_mode","LOTS") or "LOTS").upper().strip()          # LOTS | UNITS
if DHAN_QTY_MODE not in ("LOTS","UNITS"): DHAN_QTY_MODE = "LOTS"
# ── LIVE safety guard (only matters when trade_flag = True) ──
LIVE_ONE_AT_A_TIME   = _getbool("live_guard","one_trade_at_a_time",True)   # one live calendar open at once
LIVE_MAX_LOTS_PER_LEG= max(1,_getint("live_guard","max_lots_per_leg",1))   # hard cap per leg, per contract
LIVE_ALLOW_RATIO     = _getbool("live_guard","allow_ratio_spreads",False)  # ratio spreads need >1 lot on a leg
LIVE_CHECK_DHAN_POS  = _getbool("live_guard","check_dhan_positions",True)  # refuse entry if contract already held at Dhan
# Dashboard "LIVE symbols" filter: only these base symbols are traded when trade_flag = True.
MODE_FILE        = "MCX_MODE.json"            # written by the dashboard LIVE/SIM toggle: {"live": true|false}
FUNDS_REFRESH_SEC= 20
LIVE_FILTER_FILE = "MCX_LIVE_FILTER.json"     # written by the dashboard: {"live": ["GOLDTEN", ...]}
DEFAULT_LIVE_SYMBOLS = ["GOLDTEN","GOLDGUINEA","SILVER100","SILVERM","SILVERMIC"]   # used until the button is clicked
PNL_UPDATE_SEC = _getint("display","pnl_update_sec",5)
CHECK_INTERVAL = _getint("display","check_interval",0)

# ── Fixed paths ───────────────────────────────────────────
POSITION_FILE        = "MCX_POSITION.json"
PNL_FILE             = "MCX_LIVE_PNL.xlsx"
STUCK_POSITIONS_FILE = "MCX_STUCK_POSITIONS.json"
DHAN_CREDS_FILE      = "DHAN_CREDS.json"
DHAN_LOGIN_DATA_FILE = "MCX_Clients_Login_Data.json"
DHAN_EXCHANGE_SEGMENT= "MCX_COMM"
DHAN_API_BASE        = "https://api.dhan.co/v2"
DHAN_AUTH_URL        = "https://auth.dhan.co/app/generateAccessToken"
DHAN_SEGMENT_URL     = "https://api.dhan.co/v2/instrument/MCX_COMM"
DHAN_SCRIP_URL       = "https://images.dhan.co/api-data/api-scrip-master-detailed.csv"
DHAN_FEED_URL        = "wss://api-feed.dhan.co"
DHAN_INTRADAY_URL    = f"{DHAN_API_BASE}/charts/intraday"
DHAN_FEED_SEGMENT    = 5          # MCX_COMM in the binary feed header
DHAN_MARGIN_URL      = f"{DHAN_API_BASE}/margincalculator"
DHAN_MARGIN_MULTI_URL= f"{DHAN_API_BASE}/margincalculator/multi"

print(f"MCX Engine | trade_flag={trade_flag} | trade_type={trade_type} | "
      f"symbols={'ALL' if not CONFIGURED_SYMBOLS else CONFIGURED_SYMBOLS}")

# Calendar legs: idx 0 = FRONT (nearer expiry), idx 1 = BACK (farther expiry)
# LONG calendar  = BUY front, SELL back  (profits when front − back rises)
# SHORT calendar = SELL front, BUY back  (profits when front − back falls)
SPREAD_STRUCTURE = {
    "LONG_ENTRY" : [("BUY",0),("SELL",1)],
    "LONG_EXIT"  : [("SELL",0),("BUY",1)],
    "SHORT_ENTRY": [("SELL",0),("BUY",1)],
    "SHORT_EXIT" : [("BUY",0),("SELL",1)],
}
EXIT_SPREAD_KEY = {"LONG":"SHORT","SHORT":"LONG"}
blocked_symbols: set = set()
recently_exited: set = set()

# ============================================================
import csv as _csvmod, json, time, os, re, hashlib, threading
import requests, pyotp, statistics as _stats, atexit, queue as _queue
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple
import pytz
import struct
import websocket   # pip: websocket-client
import synth_ladder
import depth20
import synth_orders
import signal
import sys

IST = pytz.timezone("Asia/Kolkata")
LOG_DIR = os.path.join(os.getcwd(),"LOGS")
os.makedirs(LOG_DIR,exist_ok=True)

def ist_now(): return datetime.now(timezone.utc).astimezone(IST)
def ist_ts():  return ist_now().strftime("%Y-%m-%d %H:%M:%S")

_log_buf=[]; _log_lock=threading.Lock()
def _log_path(pfx="mcx_engine_"):
    return os.path.join(LOG_DIR,f"{pfx}{ist_now().strftime('%Y%m%d')}.log")
def _flush_log(path,buf):
    try:
        with open(path,"a",encoding="utf-8") as fh: fh.write("\n".join(buf)+"\n")
    except: pass
def ts():
    msg=ist_ts()
    with _log_lock:
        _log_buf.append(msg)
        if len(_log_buf)>=50:
            buf=_log_buf[:]; _log_buf.clear()
            threading.Thread(target=_flush_log,args=(_log_path(),buf),daemon=True).start()
    return msg
def flush_log_now():
    with _log_lock:
        buf=_log_buf[:]; _log_buf.clear()
    if buf: _flush_log(_log_path(),buf)
def log_trade(msg,level="INFO"):
    line=f"{ist_ts()} [{level}] {msg}"; print(line)
    try:
        with open(_log_path("mcx_trades_"),"a",encoding="utf-8") as fh: fh.write(line+"\n")
    except: pass

def fast_spread(front:float,back:float)->float: return front-back
def fast_pnl(entry:float,exit_:float,mult:float,side:int)->float:
    """₹ P&L of a calendar: Δspread × (₹ per ₹1 × lots) × side(+1 LONG / −1 SHORT)."""
    return (exit_-entry)*mult*side

# ============================================================
# INSTRUMENT — per-symbol leg descriptor
# ============================================================
class LegInfo:
    """One futures contract. ws_key = str(Dhan security id), the key used by live_quotes."""
    __slots__ = ("ws_key","scrip_code","expiry_dt","lotsize","expiry_label","pos","base")
    def __init__(self, ws_key:str, scrip_code:int, expiry_dt:datetime,
                 lotsize:int, expiry_label:str, pos:str="", base:str=""):
        self.base         = base           # MCX symbol of this contract, e.g. "SILVERM"
        self.ws_key       = ws_key
        self.scrip_code   = scrip_code
        self.expiry_dt    = expiry_dt
        self.lotsize      = lotsize
        self.expiry_label = expiry_label   # e.g. "26APR" for display
        self.pos          = pos            # "near" | "mid" | "far" (OHLC cache key suffix)

class CalendarInfo:
    """One 2-leg spread: FRONT − BACK.
       kind="CAL"   : calendar on one symbol (NM / MF / NF), 1 lot : 1 lot
       kind="RATIO" : BIG − SMALL of the same metal (NN / MM / FF), r1 lots : r2 lots
    """
    __slots__ = ("name","base","tag","front","back","pnl_per_rupee","kind",
                 "front_ratio","back_ratio","front_rupee","back_rupee")
    def __init__(self, name:str, base:str, tag:str, front:LegInfo, back:LegInfo, pnl_per_rupee:float,
                 kind:str="CAL", front_ratio:int=1, back_ratio:int=1,
                 front_rupee:float=0.0, back_rupee:float=0.0):
        self.name  = name          # e.g. "GOLDM_NM" or "SILVER_SILVERM_NN"
        self.base  = base          # e.g. "GOLDM"   or "SILVER/SILVERM"
        self.tag   = tag           # "NM"|"MF"|"NF"  or  "NN"|"MM"|"FF"
        self.front = front
        self.back  = back
        self.kind  = kind
        self.front_ratio = int(front_ratio)     # lots of front per 1 spread unit
        self.back_ratio  = int(back_ratio)      # lots of back  per 1 spread unit
        # ₹ per ₹1 move for ONE lot of each leg's contract
        self.front_rupee = float(front_rupee or pnl_per_rupee)
        self.back_rupee  = float(back_rupee  or pnl_per_rupee)
        # ₹ per 1 spread point for 1 spread unit (front side: ratio × ₹/₹1)
        self.pnl_per_rupee = float(pnl_per_rupee)
    @property
    def pnl_mult(self)->float:
        """₹ per 1-point spread move for the configured size (× lot_multiplier)."""
        return self.pnl_per_rupee*lot_multiplier
    def leg_lots(self, leg_idx:int)->int:
        """Lots to trade on a leg: ratio × lot_multiplier."""
        return (self.front_ratio if leg_idx==0 else self.back_ratio)*lot_multiplier
    def leg_mult(self, leg_idx:int)->float:
        """₹ per ₹1 move on a leg for the whole position (lots × ₹/₹1)."""
        return (self.front_rupee if leg_idx==0 else self.back_rupee)*self.leg_lots(leg_idx)
    @property
    def ratio_label(self)->str:
        return f"{self.front_ratio}:{self.back_ratio}"
    @property
    def label(self)->str:
        if self.kind=="RATIO":
            return (f"{self.front.base} {self.front.expiry_label} x{self.front_ratio} − "
                    f"{self.back.base} {self.back.expiry_label} x{self.back_ratio}")
        return f"{self.base} {self.front.expiry_label}-{self.back.expiry_label}"
    def legs(self) -> List[LegInfo]:
        return [self.front, self.back]
    def ws_keys(self) -> List[str]:
        return [self.front.ws_key, self.back.ws_key]

# ============================================================
# INSTRUMENT RESOLUTION — dynamic per-symbol
# ============================================================
_DHAN_LOTS: Dict[int,int] = {}          # security_id -> lot size (units), filled at startup
dhan_tick_sizes: Dict[int,float] = {}   # security_id -> tick size in rupees
_order_scrip: Dict[str,int] = {}        # order_id -> security_id (for qty/tick conversion on modify)

def _load_dhan_mcx_master() -> list:
    """Return [(SYMBOL, 'YYYY-MM-DD', security_id, lot_size, tick_rupees), ...] for MCX futures.
    Tries Dhan's segment-wise list first, then the full detailed master. Column names are
    resolved defensively because Dhan ships 'detailed' and 'compact' naming schemes."""
    import io
    text = None; last_err = None
    for url in (DHAN_SEGMENT_URL, DHAN_SCRIP_URL):
        try:
            r = requests.get(url, timeout=60)
            if r.status_code == 200 and len(r.text) > 1000:
                text = r.text; break
            last_err = f"{url} -> HTTP {r.status_code}"
        except Exception as exc:
            last_err = f"{url} -> {exc}"
    if text is None:
        raise RuntimeError(f"could not download Dhan instrument list ({last_err})")
    rdr = _csvmod.reader(io.StringIO(text))
    try: header = next(rdr)
    except StopIteration:
        raise RuntimeError("Dhan instrument list is empty")
    cols = {str(c).strip().upper(): i for i, c in enumerate(header)}

    def col(*cands, required=True):
        for c in cands:
            if c in cols: return cols[c]
        if required: raise RuntimeError(f"Dhan master: none of {cands} in columns {list(cols)[:25]}")
        return None

    c_exch = col("EXCH_ID","SEM_EXM_EXCH_ID")
    c_inst = col("INSTRUMENT","SEM_INSTRUMENT_NAME")
    c_sid  = col("SECURITY_ID","SEM_SMST_SECURITY_ID")
    sym_cols = [cols[c] for c in ("UNDERLYING_SYMBOL","SYMBOL_NAME","SM_SYMBOL_NAME",
                                  "SEM_TRADING_SYMBOL","SEM_CUSTOM_SYMBOL","DISPLAY_NAME") if c in cols]
    c_lot  = col("LOT_SIZE","SEM_LOT_UNITS")
    c_exp  = col("SM_EXPIRY_DATE","SEM_EXPIRY_DATE")
    c_tick = col("TICK_SIZE","SEM_TICK_SIZE", required=False)
    ncols = len(header)

    def _parse_exp(v):
        v = (v or "").strip()
        if not v: return None
        d = v.split(" ")[0].split("T")[0]          # drop any time part
        for fmt in ("%Y-%m-%d","%d-%b-%Y","%d/%m/%Y","%d%b%Y","%Y/%m/%d","%d-%m-%Y"):
            try: return datetime.strptime(d, fmt)
            except Exception: pass
        try: return datetime.strptime(v, "%d%b%Y")  # e.g. 05Feb2027
        except Exception: return None

    out = []
    for row in rdr:
        if len(row) < ncols: continue
        try:
            if str(row[c_exch]).strip().upper() != "MCX": continue
            if str(row[c_inst]).strip().upper() != "FUTCOM": continue
            # Symbol: first candidate (whole value or text before '-'/space) that is a
            # traded symbol, e.g. "GOLDM-05Feb2027-FUT" -> GOLDM. Falls back to the first value.
            sym = ""; first = ""
            for ci in sym_cols:
                v = str(row[ci]).strip().upper()
                if not v or v == "NAN": continue
                for cand in (v, re.split(r"[-\s]", v)[0]):
                    if not first: first = cand
                    if cand in PNL_PER_RUPEE: sym = cand; break
                if sym: break
            sym = sym or first
            exp = _parse_exp(str(row[c_exp]))
            if not sym or exp is None: continue
            sid  = int(float(row[c_sid]))
            lot  = max(1, int(float(row[c_lot])))
            tick = 0.0
            if c_tick is not None:
                try: tick = float(row[c_tick]) / 100.0     # Dhan master gives tick in paise
                except Exception: tick = 0.0
            out.append((sym, exp.strftime("%Y-%m-%d"), sid, lot, tick))
        except Exception:
            continue
    return out

def _expiry_label(d:datetime)->str:
    """2026-12-05 → '26DEC' (display only)."""
    return d.strftime("%y%b").upper()

def build_symbol_universe():
    """
    Build calendars from the Dhan MCX instrument master only.
    For each traded symbol:
      1. Take all active FUTCOM contracts, sorted by expiry → Near, Mid, Far
      2. Build calendars NM / MF / NF from those legs
    Returns ({calendar_id: CalendarInfo}, {security_id: lot_size}).
    """
    today = ist_now().replace(tzinfo=None).date()
    print(f"{ts()} - Loading Dhan MCX instrument master...")
    try:
        rows = _load_dhan_mcx_master()
    except Exception as exc:
        raise SystemExit(f"Dhan MCX instrument master load failed: {exc}")

    dhan_lots: Dict[int,int] = {}
    by_sym: Dict[str,Dict[str,tuple]] = {}      # sym -> {expiry 'YYYY-MM-DD': (sid, lot)}
    for sym, exp_key, sid, ls, tick in rows:
        dhan_lots[sid] = ls
        if tick > 0: dhan_tick_sizes[sid] = tick
        if datetime.strptime(exp_key,"%Y-%m-%d").date() < today: continue
        by_sym.setdefault(sym,{}).setdefault(exp_key,(sid,ls))
    _DHAN_LOTS.clear(); _DHAN_LOTS.update(dhan_lots)
    print(f"{ts()} - Dhan MCX master: {sum(len(v) for v in by_sym.values())} active futures, "
          f"{len(by_sym)} symbols")

    # ── Build calendars for the traded symbols only ───────
    # Traded symbols = keys of PNL_PER_RUPEE (∩ [symbols] symbols= if set),
    # minus EXCEPTION_SYMBOLS. Each gets up to 3 calendars: NM, MF, NF.
    universe: Dict[str,CalendarInfo] = {}
    skipped_few_contracts = []
    traded = [b for b in PNL_PER_RUPEE
              if (not CONFIGURED_SYMBOLS or b in CONFIGURED_SYMBOLS) and b not in EXCEPTION_SYMBOLS]
    missing = [b for b in traded if b not in by_sym]
    if missing:
        print(f"{ts()} - WARNING: no active futures in Dhan MCX master for: {', '.join(missing)}")

    legs_by_base: Dict[str,List[LegInfo]] = {}
    def _legs_for(basesym:str)->List[LegInfo]:
        """Near/Mid/Far LegInfo for a symbol (built once, shared by every spread using it)."""
        if basesym in legs_by_base: return legs_by_base[basesym]
        legs: List[LegInfo] = []
        for idx, exp_key in enumerate(sorted(by_sym.get(basesym,{}).keys())[:3]):
            sid, ls = by_sym[basesym][exp_key]
            exp_dt = datetime.strptime(exp_key, "%Y-%m-%d")
            # lotsize is only used for Dhan order-qty conversion — NOT for P&L
            _SID_NAME[int(sid)] = f"{basesym} {_expiry_label(exp_dt)}"
            legs.append(LegInfo(ws_key=str(sid), scrip_code=sid, expiry_dt=exp_dt,
                                lotsize=ls, expiry_label=_expiry_label(exp_dt),
                                pos=("near","mid","far")[idx], base=basesym))
        legs_by_base[basesym]=legs
        return legs

    for basesym in traded:
        if basesym not in by_sym: continue
        n_exp = len(by_sym[basesym])
        if n_exp < MIN_ACTIVE_CONTRACTS:
            skipped_few_contracts.append(f"{basesym}({n_exp} contracts)")
            continue
        legs = _legs_for(basesym)
        for tag in CALENDARS:
            fi, bi = CALENDAR_DEFS[tag]
            if bi >= len(legs): continue
            cid = f"{basesym}_{tag}"
            universe[cid] = CalendarInfo(name=cid, base=basesym, tag=tag,
                                         front=legs[fi], back=legs[bi],
                                         pnl_per_rupee=PNL_PER_RUPEE[basesym])

    # ── Ratio spreads: BIG x r1 − SMALL x r2, expiries paired NN / MM / FF ──
    for (big, small), (r1, r2) in RATIO_SPREADS.items():
        if big in EXCEPTION_SYMBOLS or small in EXCEPTION_SYMBOLS: continue
        if big not in PNL_PER_RUPEE or small not in PNL_PER_RUPEE:
            print(f"{ts()} - RATIO SKIP {big}/{small}: both must be listed in [pnl_per_rupee]"); continue
        lb, ls_ = _legs_for(big), _legs_for(small)
        if not lb or not ls_:
            print(f"{ts()} - RATIO SKIP {big}/{small}: no active futures for "
                  f"{big if not lb else small}"); continue
        big_pt, small_pt = PNL_PER_RUPEE[big]*r1, PNL_PER_RUPEE[small]*r2
        if abs(big_pt-small_pt) > 0.01*max(big_pt, small_pt):
            print(f"{ts()} - RATIO WARNING {big}/{small} {r1}:{r2} is not ₹-balanced "
                  f"(₹{big_pt:,.0f} vs ₹{small_pt:,.0f} per ₹1) — P&L uses per-leg values")
        for tag in RATIO_PAIRS:
            i, j = RATIO_DEFS[tag]
            if i >= len(lb) or j >= len(ls_): continue
            cid = f"{big}_{small}_{tag}"
            universe[cid] = CalendarInfo(name=cid, base=f"{big}/{small}", tag=tag,
                                         front=lb[i], back=ls_[j], pnl_per_rupee=big_pt,
                                         kind="RATIO", front_ratio=r1, back_ratio=r2,
                                         front_rupee=PNL_PER_RUPEE[big], back_rupee=PNL_PER_RUPEE[small])

    # Print skip summary
    if skipped_few_contracts:
        print(f"{ts()} - Skipped (< {MIN_ACTIVE_CONTRACTS} active contracts): "
              f"{', '.join(skipped_few_contracts[:10])}")

    return universe, dhan_lots

# ============================================================
# PERMANENT JOURNALS  (TRADES/ folder — never auto-deleted)
#   MCX_TRADES.csv : one row per closed trade (algo + discretionary, SIM + LIVE)
#   MCX_ORDERS.csv : one row per order event (place / fail / modify / cancel / final fill)
# ============================================================
import csv as _csv
JOURNAL_DIR      = os.path.join(os.getcwd(),"TRADES")
TRADES_CSV       = os.path.join(JOURNAL_DIR,"MCX_TRADES.csv")
ORDERS_CSV       = os.path.join(JOURNAL_DIR,"MCX_ORDERS.csv")
TRADE_COLS = ["Trade ID","Date","Symbol","Calendar","Kind","Mode","Side",
              "Front Contract","Back Contract","Front Lots","Back Lots",
              "Entry Time","Entry Spread","Front Entry","Back Entry",
              "Exit Time","Exit Spread","Front Exit","Back Exit",
              "Rs per Spread Pt","Front PnL","Back PnL","Total PnL",
              "Holding Mins","Exit Reason","Exec Status","Price Source",
              "Entry Order IDs","Exit Order IDs"]
ORDER_COLS = ["Time","Date","Event","Order ID","Tag","Contract","Security ID","Side",
              "Order Type","Qty (lots)","API Qty","Price","Status","Filled Qty","Avg Fill Price","Message"]
_journal_lock = threading.Lock()
_SID_NAME: Dict[int,str] = {}          # security id -> "GOLDM 26DEC" (filled at startup)
_order_tag: Dict[str,str] = {}         # order id -> context tag (spread id / DISC / UNWIND)
_order_final: Dict[str,str] = {}       # order id -> last terminal status logged
_ORDER_CTX = threading.local()

def set_order_tag(tag:str): _ORDER_CTX.tag = tag
def _cur_tag()->str: return getattr(_ORDER_CTX,"tag","") or ""

def _append_csv(path:str, cols:list, row:dict):
    """Append one row; writes the header for a new file. Never raises."""
    try:
        with _journal_lock:
            os.makedirs(os.path.dirname(path),exist_ok=True)
            new = not os.path.exists(path) or os.path.getsize(path)==0
            with open(path,"a",newline="",encoding="utf-8") as fh:
                w=_csv.DictWriter(fh,fieldnames=cols,extrasaction="ignore")
                if new: w.writeheader()
                w.writerow({c:row.get(c,"") for c in cols})
    except Exception as exc:
        print(f"JOURNAL WRITE ERROR {os.path.basename(path)}: {exc}")

def log_order_event(event:str, order_id="", scrip_code=0, side="", otype="", qty_lots="",
                    api_qty="", price="", status="", filled="", avg="", msg="", tag=None):
    now=ist_now()
    oid=str(order_id or "")
    t = tag if tag is not None else (_order_tag.get(oid) or _cur_tag())
    if oid and t: _order_tag.setdefault(oid,t)
    _append_csv(ORDERS_CSV,ORDER_COLS,{
        "Time":now.strftime("%Y-%m-%d %H:%M:%S"),"Date":now.strftime("%Y-%m-%d"),
        "Event":event,"Order ID":oid,"Tag":t,
        "Contract":_SID_NAME.get(int(scrip_code or 0),""),"Security ID":scrip_code or "",
        "Side":side,"Order Type":otype,"Qty (lots)":qty_lots,"API Qty":api_qty,"Price":price,
        "Status":status,"Filled Qty":filled,"Avg Fill Price":avg,"Message":msg})

# ============================================================
# DHAN API  (DhanHQ v2 — https://dhanhq.co/docs/v2/)
# ============================================================
# Dhan orderStatus -> engine status (engine logic expects these words)
_DHAN_STATUS_MAP = {"TRADED":"complete","PART_TRADED":"open","PENDING":"open","TRANSIT":"pending",
                    "REJECTED":"rejected","CANCELLED":"cancelled","EXPIRED":"cancelled"}
_DHAN_LIVE_STATES = ("PENDING","TRANSIT","PART_TRADED")

def _lots_to_api_qty(scrip_code:int, lots:int)->int:
    """Engine works in LOTS. DHAN_QTY_MODE=UNITS sends lots*lot_size instead."""
    lots=int(lots)
    if DHAN_QTY_MODE=="UNITS":
        return lots*max(1,int(_DHAN_LOTS.get(int(scrip_code),1)))
    return lots

def _api_qty_to_lots(scrip_code:int, qty:int)->int:
    qty=int(qty)
    if DHAN_QTY_MODE=="UNITS":
        ls=int(_DHAN_LOTS.get(int(scrip_code),0))
        return qty//ls if ls>0 else qty
    return qty

def _round_px(scrip_code:int, price:float)->float:
    """Round to exchange tick (Dhan rejects off-tick prices). Ignores implausible ticks."""
    t=dhan_tick_sizes.get(int(scrip_code),0.0)
    if t>0 and price>0 and t<price*0.005:
        return round(round(price/t)*t,2)
    return round(float(price),2)

def _dhan_headers(token:str, client_id:str)->dict:
    return {"Content-Type":"application/json","Accept":"application/json",
            "access-token":token,"client-id":client_id}

def _dhan_err(resp)->str:
    try:
        j=resp.json()
        if isinstance(j,dict):
            return str(j.get("errorMessage") or j.get("omsErrorDescription") or j.get("message") or j)[:200]
    except Exception: pass
    return f"HTTP {resp.status_code}: {resp.text[:150]}"

def dhan_login(creds_file:str=DHAN_CREDS_FILE)->Optional[dict]:
    """DHAN_CREDS.json: {"client_id": "...", "access_token": "..."}  and/or
       {"client_id": "...", "pin": "123456", "totp_key": "BASE32SECRET"} (auto-generates a fresh 24h token)."""
    try:
        with open(creds_file) as f: creds=json.load(f)
        if isinstance(creds,list): creds=creds[0]
        client_id=str(creds.get("client_id") or creds.get("dhanClientId") or "").strip()
        token=str(creds.get("access_token") or creds.get("accessToken") or "").strip()
        pin=str(creds.get("pin") or "").strip(); totp_key=str(creds.get("totp_key") or "").strip()
        if not client_id:
            print("Dhan login: client_id missing in creds file"); return None

        def _valid(tok:str)->bool:
            try:
                r=requests.get(f"{DHAN_API_BASE}/fundlimit",headers=_dhan_headers(tok,client_id),timeout=10)
                return r.status_code==200
            except Exception: return False

        if not (token and _valid(token)):
            if pin and totp_key:
                r=requests.post(DHAN_AUTH_URL,params={"dhanClientId":client_id,"pin":pin,
                                "totp":pyotp.TOTP(totp_key).now()},timeout=15)
                try: data=r.json()
                except Exception: data={}
                token=str(data.get("accessToken") or data.get("access_token") or "").strip()
                if not token:
                    print(f"Dhan token generation failed: {_dhan_err(r)}"); return None
            else:
                print("Dhan login failed: access_token missing/expired and no pin+totp_key to regenerate it")
                return None
            if not _valid(token):
                print("Dhan login failed: generated token rejected by /fundlimit"); return None

        session={"client_id":client_id,"token":token,"headers":_dhan_headers(token,client_id)}
        with open(DHAN_LOGIN_DATA_FILE,"w") as f2:
            json.dump({"ClientCode":client_id,"token":token},f2,indent=4)
        print(f"{ts()} - Dhan session: {client_id}")
        return session
    except Exception as exc:
        print(f"Dhan login error: {exc}")
    return None

def dhan_place_order(session,scrip_code:int,side:str,qty_lots:int,price:float=0.0,corr_id:str="")->Optional[str]:
    otype="MARKET" if price==0.0 else "LIMIT"
    api_qty=_lots_to_api_qty(scrip_code,qty_lots)
    body={"dhanClientId":session["client_id"],
          "correlationId":corr_id or f"ALGO{int(time.time()*1000)}",
          "transactionType":side.upper(),"exchangeSegment":DHAN_EXCHANGE_SEGMENT,
          "productType":DHAN_PRODUCT_TYPE,"orderType":otype,"validity":"DAY",
          "securityId":str(scrip_code),"quantity":api_qty,"disclosedQuantity":0,
          "price":0 if otype=="MARKET" else _round_px(scrip_code,price),
          "triggerPrice":0,"afterMarketOrder":False}
    try:
        resp=requests.post(f"{DHAN_API_BASE}/orders",headers=session["headers"],json=body,timeout=5)
        data=resp.json() if resp.content else {}
        oid=data.get("orderId") if isinstance(data,dict) else None
        if resp.status_code in (200,201,202) and oid:
            _order_scrip[str(oid)]=int(scrip_code)
            log_order_event("PLACE",oid,scrip_code,side.upper(),otype,qty_lots,api_qty,body["price"],
                            str(data.get("orderStatus","") or "PLACED"))
            return str(oid)
        err=_dhan_err(resp)
        print(f"DHAN place ERROR | {scrip_code} {side} {otype} x{qty_lots} (api qty {api_qty}): {err}")
        log_order_event("PLACE_FAIL","",scrip_code,side.upper(),otype,qty_lots,api_qty,body["price"],"FAILED",msg=err)
        return None
    except Exception as exc:
        print(f"DHAN place exception | {scrip_code}: {exc}")
        log_order_event("PLACE_FAIL","",scrip_code,side.upper(),otype,qty_lots,api_qty,body["price"],"EXCEPTION",msg=str(exc)[:200])
        return None

def dhan_modify_order(session,order_id:str,new_price:float,qty_lots:int,
                         lastmodtime:str="")->bool:
    """lastmodtime kept for call-site compatibility; Dhan does not need it."""
    sc=_order_scrip.get(str(order_id),0)
    body={"dhanClientId":session["client_id"],"orderId":str(order_id),
          "orderType":"LIMIT","validity":"DAY",
          "quantity":_lots_to_api_qty(sc,qty_lots) if sc else int(qty_lots),
          "price":_round_px(sc,new_price) if sc else round(float(new_price),2),
          "disclosedQuantity":0,"triggerPrice":0}
    try:
        resp=requests.put(f"{DHAN_API_BASE}/orders/{order_id}",headers=session["headers"],json=body,timeout=5)
        if resp.status_code in (200,201,202):
            log_order_event("MODIFY",order_id,sc,"","LIMIT",qty_lots,body["quantity"],body["price"],"MODIFIED")
            return True
        err=_dhan_err(resp)
        print(f"DHAN modify ERROR | {order_id}: {err}")
        log_order_event("MODIFY_FAIL",order_id,sc,"","LIMIT",qty_lots,body["quantity"],body["price"],"FAILED",msg=err)
        return False
    except Exception as exc:
        print(f"DHAN modify exception | {order_id}: {exc}"); return False

def dhan_cancel_order(session,order_id:str)->bool:
    try:
        resp=requests.delete(f"{DHAN_API_BASE}/orders/{order_id}",headers=session["headers"],timeout=5)
        ok=resp.status_code in (200,201,202)
        log_order_event("CANCEL" if ok else "CANCEL_FAIL",order_id,_order_scrip.get(str(order_id),0),
                        status="CANCEL_REQUESTED" if ok else "FAILED",msg="" if ok else _dhan_err(resp))
        return ok
    except Exception: return False

def dhan_fund_limit(session)->Optional[dict]:
    """Real Dhan balance. Returns {'available','sod','collateral','utilized','withdrawable'} or None."""
    try:
        resp=requests.get(f"{DHAN_API_BASE}/fundlimit",headers=session["headers"],timeout=5)
        if resp.status_code!=200: return None
        j=resp.json()
        if not isinstance(j,dict): return None
        def g(*ks):
            for k in ks:
                if j.get(k) is not None:
                    try: return float(j[k])
                    except Exception: pass
            return 0.0
        return {"available":g("availabelBalance","availableBalance"),   # Dhan's field name is misspelled
                "sod":g("sodLimit"),"collateral":g("collateralAmount"),
                "utilized":g("utilizedAmount"),"withdrawable":g("withdrawableBalance")}
    except Exception as exc:
        print(f"DHAN fundlimit exception: {exc}"); return None

def dhan_net_positions(session)->Optional[Dict[int,int]]:
    """{securityId: netQty} for open MCX positions straight from Dhan (netQty != 0 only).
    Returns None if the call fails — callers must treat that as 'unknown' and NOT trade."""
    try:
        resp=requests.get(f"{DHAN_API_BASE}/positions",headers=session["headers"],timeout=5)
        if resp.status_code!=200: return None
        data=resp.json()
        if not isinstance(data,list): return None
        out:Dict[int,int]={}
        for p in data:
            if str(p.get("exchangeSegment","")).upper()!=DHAN_EXCHANGE_SEGMENT: continue
            try:
                sc=int(float(p.get("securityId",0) or 0)); nq=int(float(p.get("netQty",0) or 0))
            except Exception: continue
            if nq!=0: out[sc]=nq
        return out
    except Exception as exc:
        print(f"DHAN positions exception: {exc}"); return None

def dhan_batch_status(session,order_ids:List[str],
                      scrip_lot_lookup:Optional[Dict[int,int]]=None)->Dict[str,dict]:
    """Return {orderId: {status,traded_qty,order_qty,scrip_code,error_msg,lastmodtime}} (qty in LOTS)."""
    id_set={str(oid) for oid in order_ids}
    try:
        resp=requests.get(f"{DHAN_API_BASE}/orders",headers=session["headers"],timeout=5)
        if resp.status_code!=200: return {}
        data=resp.json()
        if not isinstance(data,list): return {}
        result:Dict[str,dict]={}
        for o in data:
            uid=str(o.get("orderId",""))
            if uid not in id_set: continue
            try: sc=int(float(o.get("securityId",0) or 0))
            except Exception: sc=0
            raw_t=int(float(o.get("filledQty",0) or 0))
            raw_o=int(float(o.get("quantity",0) or 0))
            try: avg=float(o.get("averageTradedPrice") or o.get("tradedPrice") or 0)
            except Exception: avg=0.0
            raw_status=str(o.get("orderStatus","")).upper()
            result[uid]={"status":_DHAN_STATUS_MAP.get(raw_status,"open"),
                         "traded_qty":_api_qty_to_lots(sc,raw_t),"order_qty":_api_qty_to_lots(sc,raw_o),
                         "scrip_code":sc,"error_msg":str(o.get("omsErrorDescription","") or ""),
                         "lastmodtime":str(o.get("updateTime") or o.get("createTime") or ""),
                         "avg_price":avg}
            # journal each order's terminal state once (TRADED / REJECTED / CANCELLED / EXPIRED)
            if raw_status in ("TRADED","REJECTED","CANCELLED","EXPIRED") and _order_final.get(uid)!=raw_status:
                _order_final[uid]=raw_status
                log_order_event("FINAL",uid,sc,str(o.get("transactionType","")),str(o.get("orderType","")),
                                _api_qty_to_lots(sc,raw_o),raw_o,o.get("price",""),raw_status,
                                _api_qty_to_lots(sc,raw_t),round(avg,2) if avg else "",
                                str(o.get("omsErrorDescription","") or ""))
        return result
    except Exception as exc:
        print(f"DHAN batch_status exception: {exc}"); return {}

# ============================================================
# MAIN
# ============================================================
def main():
    global available_capital, stats_last_update, last_pnl_update
    print(f"\n{'='*60}")
    print(" MCX SPREAD ENGINE  |  2-Leg Calendar Strategy (NM / MF / NF)")
    print(f"{'='*60}\n")
    print(f"{ts()} - Current time: {ist_now().strftime('%Y-%m-%d %H:%M:%S')}")

    # ── DHAN login (always — needed for market data as well as orders) ──
    dhan_session: Optional[dict] = dhan_login()
    if not dhan_session:
        raise SystemExit("DHAN login failed — check DHAN_CREDS.json")
    log_trade(f"Session init | MCX | trade_flag={trade_flag} | trade_type={trade_type} | "
              f"lot_multiplier={lot_multiplier}","LOGIN")

    # ── Build universe ────────────────────────────────────
    universe, scrip_lot_lookup = build_symbol_universe()
    # scrip_lot_lookup: {scrip_code: lot_size_in_units} for order book conversion

    valid_symbols: List[str] = sorted(universe.keys())
    if not valid_symbols:
        raise SystemExit("No valid MCX calendars found. Check CONFIG_MCX.ini [pnl_per_rupee] / [symbols].")

    print(f"{ts()} - MCX calendars ready: {len(valid_symbols)} "
          f"(from {len(set(c.base for c in universe.values()))} symbols, lot_multiplier={lot_multiplier})")
    for sym in valid_symbols:
        ci = universe[sym]
        print(f"  {sym:<22} {ci.front.base}:{ci.front.expiry_label} x{ci.leg_lots(0)} / "
              f"{ci.back.base}:{ci.back.expiry_label} x{ci.leg_lots(1)}   ₹/pt={ci.pnl_mult:>8,.0f}  "
              f"Front={ci.front.expiry_dt.strftime('%d-%b-%Y')}  Back={ci.back.expiry_dt.strftime('%d-%b-%Y')}")

    # Helper: get LegInfo for leg_idx 0 (front) / 1 (back)
    def get_leg(symbol:str, leg_idx:int) -> LegInfo:
        return universe[symbol].legs()[leg_idx]


    # ── State ─────────────────────────────────────────────
    ohlc_cache          : dict  = {}
    ohlc_last_fetch_time: dict  = {}
    live_quotes         : dict  = {}    # {ws_key: {bid,ask}}
    quote_ts_map        : dict  = {}    # {ws_key: float epoch}
    spread_cache        : dict  = {}    # {symbol: {LONG:(...),SHORT:(...)}}
    active_positions    : dict  = {}
    disc_positions      : dict  = {}    # discretionary positions — separate from algo
    trade_history       : list  = []
    last_exec           : dict  = {}    # {symbol: {"fills":{0:px,1:px},"order_ids":[...]}} from last Dhan execution
    available_capital   = float(START_CAPITAL)
    stats_cache         : dict  = {}
    stats_last_update   = 0.0
    last_pnl_update     = 0.0
    _stats_running      : list  = [False]
    _ws_exit_q   = _queue.Queue()   # exit signals from WS thread
    _ws_entry_q  = _queue.Queue()   # entry signals from WS thread

    _OHLC_INTERVAL = 0.40
    _ohlc_last_ts  = [0.0]

    # ── WS key → symbol lookup (O(1)) ─────────────────────
    # Built in start_ws on_open
    ws_key_to_symbols: dict = {}  # {ws_key: [calendar ids using this contract]}

    # ── Time helpers ──────────────────────────────────────
    def _hhmm(s): h,m=s.strip().split(":"); return int(h),int(m)
    def should_trade()->bool:
        n=ist_now(); sh,sm=_hhmm(START_TIME); eh,em=_hhmm(STOP_NEW_TRADES)
        t=n.hour*60+n.minute; return (sh*60+sm)<=t<=(eh*60+em)
    def should_exit()->bool:
        n=ist_now(); eh,em=_hhmm(EOD_EXIT_TIME)
        return n.hour*60+n.minute>=eh*60+em

    # ── OHLC ──────────────────────────────────────────────
    def candle_boundary_passed(cache_key:str)->bool:
        tf=int(STD_TIMEFRAME); now=ist_now()
        ct=now.replace(minute=(now.minute//tf)*tf,second=0,microsecond=0)
        last=ohlc_last_fetch_time.get(cache_key)
        if last is None or ct>last:
            ohlc_last_fetch_time[cache_key]=ct; return True
        return False

    def get_ohlc(ws_key:str,cache_key:str)->Optional[dict]:
        """5-min closes for one contract from Dhan /v2/charts/intraday,
        trimmed to the last STD_LOOKBACK_DAYS trading days."""
        if cache_key in ohlc_cache and not candle_boundary_passed(cache_key):
            return ohlc_cache[cache_key]
        today=ist_now().replace(tzinfo=None)
        body={"securityId":str(ws_key),"exchangeSegment":DHAN_EXCHANGE_SEGMENT,
              "instrument":"FUTCOM","interval":str(int(STD_TIMEFRAME)),"oi":False,
              "fromDate":(today-timedelta(days=STD_LOOKBACK_DAYS*2+5)).strftime("%Y-%m-%d"),
              "toDate":(today+timedelta(days=1)).strftime("%Y-%m-%d")}
        for attempt in range(3):
            gap=time.time()-_ohlc_last_ts[0]
            if gap<_OHLC_INTERVAL: time.sleep(_OHLC_INTERVAL-gap)
            try:
                _ohlc_last_ts[0]=time.time()
                r=requests.post(DHAN_INTRADAY_URL,headers=dhan_session["headers"],json=body,timeout=15)
                if r.status_code==429:
                    print(f"OHLC rate limit {cache_key} — wait 2s (attempt {attempt+1}/3)")
                    time.sleep(2); continue
                if r.status_code!=200:
                    print(f"OHLC error {cache_key}: {_dhan_err(r)}"); return None
                d=r.json()
                ts_=d.get("timestamp") or []; cl=d.get("close") or []
                if not ts_ or len(ts_)!=len(cl): return None
                pairs=sorted(((int(a),float(b)) for a,b in zip(ts_,cl)), key=lambda x:x[0])
                IST_OFF=19800
                dts=[(datetime.utcfromtimestamp(t).__add__(timedelta(seconds=IST_OFF))).date() for t,_ in pairs]
                keep_days=set(sorted(set(dts))[-STD_LOOKBACK_DAYS:])
                sel=[(t,cc) for (t,cc),dd in zip(pairs,dts) if dd in keep_days]
                ohlc_cache[cache_key]={"t":[t for t,_ in sel],"c":[cc for _,cc in sel]}
                return ohlc_cache[cache_key]
            except Exception as exc:
                print(f"OHLC error {cache_key} attempt {attempt+1}: {exc}")
                if attempt<2: time.sleep(2)
        return None

    def refresh_stats():
        if time.time()-stats_last_update<STATS_REFRESH_SEC: return
        if _stats_running[0]: return
        def _run():
            global stats_last_update
            try:
                # Open positions first — exit targets must be available immediately
                pos_symbols   = list(active_positions.keys())
                other_symbols = [s for s in valid_symbols if s not in active_positions]
                for symbol in pos_symbols + other_symbols:
                    ci=universe[symbol]
                    # OHLC is cached per CONTRACT (e.g. GOLDM_near) — shared by NM/NF calendars
                    s1=get_ohlc(ci.front.ws_key,f"{ci.front.base}_{ci.front.pos}")
                    s2=get_ohlc(ci.back.ws_key, f"{ci.back.base}_{ci.back.pos}")
                    if s1 is None or s2 is None: continue
                    try:
                        m1=dict(zip(s1["t"],s1["c"])); m2=dict(zip(s2["t"],s2["c"]))
                        common=sorted(set(m1) & set(m2))
                        if len(common)==0: continue
                        if len(common) < MIN_CANDLES:
                            if symbol in stats_cache: del stats_cache[symbol]
                            print(f"{ts()} - SKIP {symbol}: only {len(common)} common candles "
                                  f"(need {MIN_CANDLES}) - insufficient OHLC data")
                            continue
                        spread=[m1[t]-m2[t] for t in common]
                        mean=_stats.fmean(spread); std=_stats.pstdev(spread)
                        if not std>0:          # flat history → bands collapse; don't trade on it
                            stats_cache.pop(symbol,None); continue
                        # Write immediately — main loop can use this symbol now
                        stats_cache[symbol]={"mean":mean,"std":std,
                            "upper":mean+STD_DEV_BANDS*std,"lower":mean-STD_DEV_BANDS*std}
                        if symbol in active_positions:
                            print(f"{ts()} - Stats ready (position): {symbol} mean={mean:.4f}")
                    except: continue
                stats_last_update=time.time()
                print(f"{ts()} - Stats refreshed: {len(stats_cache)} symbols")
                _flush_ohlc_cache()
            finally:
                _stats_running[0]=False
        _stats_running[0]=True
        threading.Thread(target=_run,daemon=True).start()

    OHLC_CACHE_FILE     = "MCX_OHLC_CACHE.json"
    DASHBOARD_STATE_FILE= "MCX_DASHBOARD_STATE.json"
    PNL_HISTORY_FILE    = "MCX_TRADE_HISTORY.json"
    SQUAREOFF_SIGNAL_FILE="MCX_SQUAREOFF.signal"
    DISCRETIONARY_FILE   ="MCX_DISCRETIONARY.json"  # written by dashboard, read by engine
    DISC_LEG_FILE        ="MCX_DISC_LEG.json"        # per-leg modify/cancel signal

    def _flush_ohlc_cache():
        try:
            out={}
            for key,ent in ohlc_cache.items():
                t=ent["t"]; c=ent["c"]
                iso=[(datetime.utcfromtimestamp(int(x))+timedelta(seconds=19800)).strftime("%Y-%m-%dT%H:%M:%S") for x in t]
                out[key]={"dt":iso,"c":[round(float(v),4) for v in c]}
            with open(OHLC_CACHE_FILE,"w") as fh: json.dump(out,fh)
        except: pass

    # ── Leg price ─────────────────────────────────────────
    def _leg_px(symbol:str,leg_idx:int,want:str)->Optional[float]:
        q=live_quotes.get(universe[symbol].legs()[leg_idx].ws_key)
        if q and q.get(want,0)>0: return float(q[want])
        return None

    # ── Spread recompute ──────────────────────────────────
    def _recompute_spread(symbol:str):
        try:
            ci=universe[symbol]
            qf=live_quotes.get(ci.front.ws_key)
            qb=live_quotes.get(ci.back.ws_key)
            if not qf or not qb: return
            if qf["bid"]<=0 or qf["ask"]<=0: return
            if qb["bid"]<=0 or qb["ask"]<=0: return
            # LONG  = BUY front @ask, SELL back @bid
            # SHORT = SELL front @bid, BUY back @ask
            long_sp =fast_spread(qf["ask"],qb["bid"])
            short_sp=fast_spread(qf["bid"],qb["ask"])
            spread_cache[symbol]={
                "LONG" :(long_sp, {"front":qf["ask"],"back":qb["bid"]},1),
                "SHORT":(short_sp,{"front":qf["bid"],"back":qb["ask"]},-1),
            }
            # Zero-latency exit check on WS thread
            pos=active_positions.get(symbol)
            if pos:
                e_sp=short_sp if pos["side"]=="LONG" else long_sp
                if pos["side"]=="LONG"  and e_sp>=pos["mean"]: _ws_exit_q.put(symbol)
                elif pos["side"]=="SHORT" and e_sp<=pos["mean"]: _ws_exit_q.put(symbol)
            # Update disc position live PnL
            disc=disc_positions.get(symbol)
            if disc:
                ek=EXIT_SPREAD_KEY[disc["side"]]
                # exit_spread: what you'd get closing now (opposite side)
                exit_sp  = long_sp if ek=="LONG" else short_sp
                market_sp= (long_sp+short_sp)/2.0
                mult_d=disc.get("pnl_mult",ci.pnl_mult); sgn_d=1 if disc["side"]=="LONG" else -1
                disc["live_pnl"]     =round(fast_pnl(disc["entry_spread"],exit_sp,mult_d,sgn_d),2)
                disc["exit_spread"]  =round(exit_sp,4)
                disc["market_spread"]=round(market_sp,4)
                # Exit leg prices: LONG exit = SELL front(bid), BUY back(ask); SHORT exit = reverse
                if disc["side"]=="LONG":
                    disc["live_front"]=round(qf["bid"],2); disc["live_back"]=round(qb["ask"],2)
                else:
                    disc["live_front"]=round(qf["ask"],2); disc["live_back"]=round(qb["bid"],2)
                _disc_dashboard_write()
            # Near-entry signal to queue
            st=stats_cache.get(symbol)
            if st and symbol not in active_positions and symbol not in disc_positions:
                if long_sp<=st["lower"]:    _ws_entry_q.put((symbol,"LONG"))
                elif short_sp>=st["upper"]: _ws_entry_q.put((symbol,"SHORT"))
        except: pass

    # ── WebSocket (Dhan Live Market Feed v2) ──────────────
    # Subscribe with RequestCode 21 (Full packet = LTP, volume, 5-level depth).
    # Responses are binary little-endian: 8-byte header [code u8, len u16, seg u8, sid i32].
    _FEED_PKT_LEN={2:16,4:50,5:12,6:16,7:8,8:162,50:10}
    _FULL_FMT=struct.Struct("<BHBIfHIfIIIIIIffff")       # 62 bytes, depth follows
    _DEPTH_FMT=struct.Struct("<IIHHff")                  # 20 bytes × 5 levels
    _FEED_DISCONNECT={805:"too many websocket connections",806:"Data APIs not subscribed on this Dhan account",
                      807:"access token expired",808:"invalid client id",809:"authentication failed"}
    _ws_state={"app":None,"stop":False,"connected":False,"last_err":None}

    def _on_quote(key:str,bid:float,ask:float,vol:int,bq:int=0,aq:int=0,depth=None):
        live_quotes[key]={"bid":float(bid),"ask":float(ask),"vol":int(vol),"bq":int(bq),"aq":int(aq),"depth":depth}
        if bid>0 or ask>0: quote_ts_map[key]=time.time()
        for cid in ws_key_to_symbols.get(key,()):
            _recompute_spread(cid)

    def _parse_feed(buf:bytes):
        off=0; n=len(buf)
        while off+8<=n:
            code=buf[off]
            size=_FEED_PKT_LEN.get(code)
            if size is None or off+size>n: break
            if code==8:
                f=_FULL_FMT.unpack_from(buf,off)
                sid=f[3]; vol=f[8]
                b_qty,a_qty,_,_,b_px,a_px=_DEPTH_FMT.unpack_from(buf,off+62)   # best level
                _on_quote(str(sid),b_px,a_px,vol,b_qty,a_qty,synth_ladder.parse_depth(buf,off+62))
            elif code==50:
                reason=struct.unpack_from("<H",buf,off+8)[0]
                msg=_FEED_DISCONNECT.get(reason,f"code {reason}")
                _ws_state["last_err"]=msg
                print(f"{ts()} - DHAN FEED DISCONNECTED by server: {msg}")
                if reason in (806,807,808,809): _ws_state["stop"]=True
            off+=size

    def start_ws():
        sids=[]
        ws_key_to_symbols.clear()
        for symbol in valid_symbols:
            for leg in universe[symbol].legs():
                ws_key_to_symbols.setdefault(leg.ws_key,[])
                if symbol not in ws_key_to_symbols[leg.ws_key]:
                    ws_key_to_symbols[leg.ws_key].append(symbol)
                    if leg.ws_key not in sids: sids.append(leg.ws_key)
        url=(f"{DHAN_FEED_URL}?version=2&token={dhan_session['token']}"
             f"&clientId={dhan_session['client_id']}&authType=2")

        def on_open(ws):
            _ws_state["connected"]=True
            for i in range(0,len(sids),100):          # max 100 instruments per message
                batch=sids[i:i+100]
                ws.send(json.dumps({"RequestCode":21,"InstrumentCount":len(batch),
                    "InstrumentList":[{"ExchangeSegment":DHAN_EXCHANGE_SEGMENT,"SecurityId":sid} for sid in batch]}))
            print(f"{ts()} - Dhan feed: subscribed {len(sids)} contracts (Full) for {len(valid_symbols)} calendars")

        def on_message(ws,msg):
            if isinstance(msg,(bytes,bytearray)):
                try: _parse_feed(bytes(msg))
                except Exception as exc: print(f"Feed parse error: {exc}")

        def on_error(ws,err): _ws_state["last_err"]=str(err)
        def on_close(ws,code,reason):
            _ws_state["connected"]=False
            print(f"{ts()} - Dhan feed closed ({code} {reason or ''})")

        def _runner():
            backoff=2
            while not _ws_state["stop"]:
                app=websocket.WebSocketApp(url,on_open=on_open,on_message=on_message,
                                           on_error=on_error,on_close=on_close)
                _ws_state["app"]=app
                t0=time.time()
                try: app.run_forever()          # server pings every 10s; client auto-pongs
                except Exception as exc: _ws_state["last_err"]=str(exc)
                if _ws_state["stop"]:
                    print(f"{ts()} - Dhan feed stopped: {_ws_state['last_err']}"); break
                if time.time()-t0>60: backoff=2
                print(f"{ts()} - Dhan feed reconnecting in {backoff}s "
                      f"(last error: {_ws_state['last_err']})")
                time.sleep(backoff); backoff=min(backoff*2,60)

        threading.Thread(target=_runner,daemon=True,name="dhan-feed").start()

    def stop_ws():
        _ws_state["stop"]=True
        try:
            if _ws_state["app"]: _ws_state["app"].close()
        except Exception: pass

    # ── Synthetic calendar ladder (display only, own thread) ──
    def start_ladder():
        deep=None
        if _getbool("ladder_orders","depth_20",True):
            sids=sorted({int(l.scrip_code) for ci in universe.values() for l in ci.legs()})
            if len(sids)>50: print(f"{ts()} - 20-level depth: only the first 50 of {len(sids)} contracts")
            feed=depth20.Depth20(dhan_session["client_id"],dhan_session["token"],sids,
                                 DHAN_EXCHANGE_SEGMENT,log=lambda m:print(f"{ts()} - {m}"))
            feed.start(); deep=feed.get
        def _loop():
            while True:
                try:
                    data=synth_ladder.snapshot(
                        universe, live_quotes, quote_ts_map, stats_cache, _DHAN_LOTS,
                        dhan_tick_sizes, DEPTH_QTY_UNIT, _ws_state["connected"], deep)
                    data.update(ladder_status())
                    synth_ladder.write_json("MCX_LADDER.json", data)
                except Exception as exc:
                    print(f"{ts()} - ladder error: {exc}"); time.sleep(5)
                time.sleep(0.25)
        threading.Thread(target=_loop,daemon=True,name="synth-ladder").start()

    # ── Freshness checks ──────────────────────────────────
    def _spread_is_fresh(symbol:str)->bool:
        now=time.time()
        for leg in universe[symbol].legs():
            last=quote_ts_map.get(leg.ws_key)
            if last is None or (now-last)>QUOTE_STALE_SECS: return False
        return True

    def _stats_are_fresh()->bool:
        if not stats_cache: return False
        if stats_last_update==0.0: return True
        age=time.time()-stats_last_update
        if age>2*STATS_REFRESH_SEC:
            print(f"{ts()} - WARNING: stats_cache {age:.0f}s old — pausing entries")
            return False
        return True

    # ── Breakeven check ───────────────────────────────────
    def is_breakeven_profitable(symbol:str,side:str,entry_spread:float,stats:dict)->bool:
        try:
            ci=universe[symbol]
            m=ci.pnl_mult                         # ₹ per 1 spread point, all lots
            sp_data=spread_cache.get(symbol)
            if not sp_data or m<=0: return False
            _,ep,_=sp_data[side]; _,xp,_=sp_data[EXIT_SPREAD_KEY[side]]
            # ₹ notional of a leg = price × (₹ per ₹1) × lots  → 4 leg-trades round trip
            turnover=((abs(ep["front"])+abs(xp["front"]))*ci.leg_mult(0)+
                      (abs(ep["back"]) +abs(xp["back"])) *ci.leg_mult(1))
            total_cost=turnover*(BREAKEVEN_PCT/100.0)
            be_move=total_cost/m                  # spread points needed to cover costs
            req=stats["mean"]-entry_spread if side=="LONG" else entry_spread-stats["mean"]
            if req<=be_move:
                print(f"{ts()} - BREAKEVEN {symbol} {side}: need {be_move:.4f}pts, "
                      f"only {req:.4f}pts — NOT ENTERING"); return False
            return True
        except Exception as exc:
            print(f"Breakeven error {symbol}: {exc}"); return False

    # ── Execution helpers ─────────────────────────────────
    def _exec_price_for_leg(symbol:str,leg_idx:int,leg_side:str)->float:
        q=live_quotes.get(universe[symbol].legs()[leg_idx].ws_key)
        if not q: return 0.0
        return float(q["ask"] if leg_side=="BUY" else q["bid"])

    def _check_recent_order(session,scrip_code:int,side:str,qty_lots:int)->Optional[str]:
        try:
            resp=requests.get(f"{DHAN_API_BASE}/orders",headers=session["headers"],timeout=5)
            if resp.status_code!=200: return None
            data=resp.json()
            if not isinstance(data,list): return None
            want_qty=_lots_to_api_qty(scrip_code,qty_lots)
            for o in data:
                if (str(o.get("securityId"))==str(scrip_code)
                        and str(o.get("transactionType","")).upper()==side.upper()
                        and int(float(o.get("quantity",0) or 0))==want_qty
                        and str(o.get("orderStatus","")).upper() in _DHAN_LIVE_STATES):
                    oid=str(o.get("orderId",""))
                    if oid: _order_scrip[oid]=int(scrip_code)
                    return oid or None
            return None
        except Exception: return None

    def _unwind_legs(session,filled:list,context:str):
        """Guaranteed-flat. Indefinite LIMIT reprice. MARKET after 3 rejections."""
        if not filled: return
        set_order_tag(f"UNWIND {context}")
        def _cpx(scrip_code,close_side):
            for sym2,si2 in universe.items():
                for li,leg in enumerate(si2.legs()):
                    if leg.scrip_code==scrip_code:
                        q=live_quotes.get(leg.ws_key)
                        if q: return float(q.get("ask" if close_side=="BUY" else "bid",0))
            return 0.0
        for leg_side,leg_idx,scrip_code,qty in reversed(filled):
            if qty<=0: continue
            close="SELL" if leg_side=="BUY" else "BUY"
            print(f"{ts()} - UNWIND {context} | {close} x{qty} scrip={scrip_code}")
            px=_cpx(scrip_code,close)
            oid=dhan_place_order(session,scrip_code,close,qty,price=round(px,2) if px>0 else 0.0)
            flat=False; reject_count=0; MKTTHRESH=3; none_count=0
            while not flat:
                if oid:
                    st=dhan_batch_status(session,[oid],scrip_lot_lookup).get(oid)
                    if st is None:
                        none_count+=1
                        if none_count>=2:
                            print(f"{ts()} - UNWIND ASSUMED FILLED (not in book) {context} scrip={scrip_code} {close} x{qty}")
                            flat=True; break
                    elif st["status"]=="complete":
                        print(f"{ts()} - UNWIND FILLED {context} scrip={scrip_code} {close} x{qty}"); flat=True; break
                    elif st["status"] in ("rejected","cancelled","error"):
                        reject_count+=1; none_count=0; oid=None
                    else:
                        reject_count=0; none_count=0
                        npx=_cpx(scrip_code,close)
                        if npx>0: dhan_modify_order(session,oid,npx,qty,st.get("lastmodtime",""))
                else:
                    if reject_count>=MKTTHRESH:
                        print(f"{ts()} - UNWIND ESCALATE MARKET scrip={scrip_code} {close} x{qty}")
                        while not flat:
                            moid=dhan_place_order(session,scrip_code,close,qty,price=0.0)
                            if moid:
                                for _ in range(30):
                                    st=dhan_batch_status(session,[moid],scrip_lot_lookup).get(moid)
                                    if st and st["status"]=="complete":
                                        print(f"{ts()} - UNWIND MARKET FILLED scrip={scrip_code}"); flat=True; break
                                    if st and st["status"] in ("rejected","error"): break
                                    time.sleep(0.3)
                                if flat: break
                            else: time.sleep(2)
                        break
                    else:
                        npx=_cpx(scrip_code,close)
                        oid=dhan_place_order(session,scrip_code,close,qty,price=round(npx,2) if npx>0 else 0.0)
                time.sleep(FILL_POLL_INTERVAL)
            time.sleep(0.2)

    def _leg_has_volume(symbol:str, leg_idx:int)->bool:
        """Returns True if leg has traded volume today (safe for MARKET orders).
        vol=-1 means not received yet → give benefit of doubt → True.
        vol=0  means no trades today → MARKET will be rejected → False."""
        ws_key=universe[symbol].legs()[leg_idx].ws_key
        q=live_quotes.get(ws_key)
        if q is None: return True
        vol=q.get("vol",-1)
        if vol==-1: return True
        return vol>0

    def _place_with_retry(session,scrip_code:int,leg_side:str,
                          qty:int,symbol:str,leg_idx:int)->Optional[str]:
        last_was_network_error=False
        for attempt in range(1,PLACE_RETRY_COUNT+1):
            if attempt==1 and trade_type=="MARKET":
                if _leg_has_volume(symbol,leg_idx):
                    price=0.0
                else:
                    print(f"  {symbol} leg {leg_idx} vol=0 — skipping MARKET, using LIMIT directly")
                    price=_exec_price_for_leg(symbol,leg_idx,leg_side)
                    if price<=0.0:
                        print(f"  No live price for {symbol} leg {leg_idx}, skip"); continue
            else:
                price=_exec_price_for_leg(symbol,leg_idx,leg_side)
                if price<=0.0:
                    print(f"  Retry {attempt}: no live price for {symbol} leg {leg_idx}"); continue
                if last_was_network_error:
                    existing=_check_recent_order(session,scrip_code,leg_side,qty)
                    if existing:
                        print(f"  Retry {attempt}: found existing order {existing}"); return existing
            try:
                oid=dhan_place_order(session,scrip_code,leg_side,qty,price)
                if oid:
                    if price==0.0:
                        time.sleep(0.3)
                        st=dhan_batch_status(session,[oid],scrip_lot_lookup).get(oid)
                        if st:
                            status=st["status"]
                            if status in ("error","rejected","cancelled"):
                                err=st.get("error_msg","")
                                print(f"  MARKET rejected {symbol} leg {leg_idx} ({status}: {err}) — retry as LIMIT")
                                last_was_network_error=False; continue
                            if status=="complete": return oid
                    return oid
                last_was_network_error=False
                print(f"  Place attempt {attempt}/{PLACE_RETRY_COUNT} failed {symbol} leg {leg_idx} {leg_side}")
            except Exception:
                last_was_network_error=True
                print(f"  Place attempt {attempt}/{PLACE_RETRY_COUNT} network error {symbol} leg {leg_idx}")
            if attempt<PLACE_RETRY_COUNT: time.sleep(0.1)
        return None

    def _exec_panel(symbol:str,leg_type:str,states:Optional[dict]=None)->str:
        """Multi-line panel: each leg's bid / ask, the price it will execute at, and the calendar
        spread value if both legs execute at those prices right now."""
        si=universe[symbol]; bp=SPREAD_STRUCTURE[leg_type]; ex={}
        lines=[f"  ┌─ EXEC {symbol} {leg_type} ─ {ist_now().strftime('%H:%M:%S')}"]
        for leg_side,li in bp:
            leg=si.legs()[li]; q=live_quotes.get(leg.ws_key) or {}
            bid=float(q.get("bid",0) or 0); ask=float(q.get("ask",0) or 0)
            px=ask if leg_side=="BUY" else bid
            ex[li]=px
            st=(states or {}).get(li,"")
            lines.append(f"  │ {'FRONT' if li==0 else 'BACK '} {leg.base} {leg.expiry_label:<6} {leg_side:<4} x{si.leg_lots(li)}"
                         f" | Bid {bid:>10.2f}  Ask {ask:>10.2f}  → executes @ {px:>10.2f} ({'ASK' if leg_side=='BUY' else 'BID'})"
                         +(f"  [{st}]" if st else ""))
        if ex.get(0,0)>0 and ex.get(1,0)>0:
            sp=fast_spread(ex[0],ex[1])
            tail=f"  └─ Calendar spread (F−B) if executed now = {sp:.2f}"
            pos=active_positions.get(symbol)
            if pos and "EXIT" in leg_type:
                pnl=fast_pnl(pos["entry_spread"],sp,_pos_mult(symbol,pos),1 if pos["side"]=="LONG" else -1)
                tail+=f" | entry {pos['entry_spread']:.2f} | P&L if executed ₹{pnl:,.0f}"
            else:
                st_=stats_cache.get(symbol) or {}
                if st_.get("mean") is not None:
                    tail+=f" | mean {st_['mean']:.2f}  -{STD_DEV_BANDS}s {st_.get('lower',0):.2f}  +{STD_DEV_BANDS}s {st_.get('upper',0):.2f}"
            lines.append(tail)
        else:
            lines.append("  └─ Calendar spread: waiting for both quotes")
        return "\n".join(lines)

    def execute_dhan_legs(session,symbol:str,leg_type:str)->bool:
        si=universe[symbol]
        codes=[leg.scrip_code for leg in si.legs()]
        if any(c==0 for c in codes):
            print(f"{ts()} - EXEC SKIP {symbol}: scrip codes not mapped (simulation only?)")
            return False
        blueprint=SPREAD_STRUCTURE[leg_type]
        placed:List[Tuple[str,int,int,int,str]]=[]

        # ── Place both legs simultaneously ────────────────
        from concurrent.futures import ThreadPoolExecutor, as_completed

        leg_specs=[(leg_side,leg_idx,codes[leg_idx],si.leg_lots(leg_idx))
                   for leg_side,leg_idx in blueprint]

        leg_results:dict={}
        print(_exec_panel(symbol,leg_type,{li:"placing" for _,li in blueprint}))

        def _place_leg(spec):
            ls,li,sc,qty=spec
            set_order_tag(f"{symbol} {leg_type}")          # journal context (per worker thread)
            oid=_place_with_retry(session,sc,ls,qty,symbol,li)
            return li,ls,sc,qty,oid

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures=[executor.submit(_place_leg,spec) for spec in leg_specs]
            for future in as_completed(futures):
                li,ls,sc,qty,oid=future.result()
                leg_results[li]=(ls,li,sc,qty,oid)

        failed_legs=[]
        for leg_side,leg_idx in blueprint:
            ls,li,sc,qty,oid=leg_results[leg_idx]
            if oid is None:
                leg=si.legs()[leg_idx]
                print(f"{ts()} - PLACE FAILED all {PLACE_RETRY_COUNT} attempts "
                      f"{symbol} {leg.expiry_label} {leg_side}")
                failed_legs.append((leg_side,leg_idx,sc,qty))
            else:
                placed.append((leg_side,leg_idx,sc,qty,oid))

        if failed_legs:
            _unwind_legs(session,
                         [(s,i,c,q) for s,i,c,q,_ in placed],
                         context=f"{symbol} {leg_type} place-fail")
            blocked_symbols.add(symbol); return False

        order_ids=[oid for _,_,_,_,oid in placed]
        leg_info={oid:(s,i,c,q) for s,i,c,q,oid in placed}
        _fills:Dict[int,float]={}            # leg_idx -> avg traded price
        last_exec.pop(symbol,None)
        done_ids:set=set(); failed_ids:set=set(); filled_legs:list=[]; _none_counts:dict={}
        is_market=(trade_type=="MARKET")
        if is_market: time.sleep(0.5)
        _entry_st=stats_cache.get(symbol,{}); _is_entry="ENTRY" in leg_type
        _entry_side="LONG" if "LONG" in leg_type else "SHORT"
        _entry_lower=_entry_st.get("lower",-1e9); _entry_upper=_entry_st.get("upper",1e9)
        _entry_std=_entry_st.get("std",0)

        _last_panel=[""]
        while len(done_ids)+len(failed_ids)<len(order_ids):
            batch=dhan_batch_status(session,order_ids,scrip_lot_lookup)
            _lst={leg_info[o][1]:((batch.get(o) or {}).get("status","?")+
                                  f" {(batch.get(o) or {}).get('traded_qty',0)}/{leg_info[o][3]}") for o in order_ids}
            _pn=_exec_panel(symbol,leg_type,_lst)
            _key=_pn.split("\n",1)[1]                      # ignore the timestamp line when comparing
            if _key!=_last_panel[0]: print(_pn); _last_panel[0]=_key
            if _is_entry and spread_cache.get(symbol):
                _sc2=spread_cache[symbol]
                _ln,_,_=_sc2["LONG"]; _sn,_,_=_sc2["SHORT"]
                _sig_worse=((_entry_side=="LONG" and _ln>_entry_lower+_entry_std) or
                             (_entry_side=="SHORT" and _sn<_entry_upper-_entry_std))
                if _sig_worse:
                    print(f"{ts()} - SPREAD SIGNIFICANTLY MOVED {symbol} {leg_type} — cancelling, unwinding")
                    for _oid in order_ids:
                        if _oid not in done_ids and _oid not in failed_ids: dhan_cancel_order(session,_oid)
                    _unwind_legs(session,filled_legs,context=f"{symbol} {leg_type} spread-moved")
                    blocked_symbols.discard(symbol); return False
            for oid in order_ids:
                if oid in done_ids or oid in failed_ids: continue
                leg_side,leg_idx,scrip_code,qty=leg_info[oid]
                st=batch.get(oid)
                if st is None:
                    if is_market:
                        done_ids.add(oid); filled_legs.append((leg_side,leg_idx,scrip_code,qty))
                    else:
                        _none_counts[oid]=_none_counts.get(oid,0)+1
                        if _none_counts[oid]>=2:
                            print(f"{ts()} - {symbol} {si.legs()[leg_idx].expiry_label} {leg_side} "
                                  f"ASSUMED FILLED (not in book x2) oid={oid}")
                            done_ids.add(oid); filled_legs.append((leg_side,leg_idx,scrip_code,qty))
                    continue
                else:
                    _none_counts.pop(oid,None)
                status=st["status"]; traded=st["traded_qty"]; order_qty=st["order_qty"]
                if status=="complete":
                    if st.get("avg_price"): _fills[leg_idx]=float(st["avg_price"])
                    done_ids.add(oid); filled_legs.append((leg_side,leg_idx,scrip_code,traded)); continue
                if status in ("error","rejected","cancelled"):
                    err=st.get("error_msg","")
                    leg=si.legs()[leg_idx]
                    print(f"Leg {oid} {symbol} {leg.expiry_label} {leg_side}: {status}"
                          +(f" ({err})" if err else "")+f" (traded={traded})")
                    if traded>0: filled_legs.append((leg_side,leg_idx,scrip_code,traded))
                    failed_ids.add(oid); continue
                if not is_market:
                    remaining=order_qty-traded
                    if remaining>0:
                        np=_exec_price_for_leg(symbol,leg_idx,leg_side)
                        if np>0: dhan_modify_order(session,oid,np,remaining,st.get("lastmodtime",""))
            if len(done_ids)+len(failed_ids)<len(order_ids): time.sleep(FILL_POLL_INTERVAL)

        for oid in order_ids:
            if oid not in done_ids and oid not in failed_ids:
                leg_side,leg_idx,scrip_code,qty=leg_info[oid]
                if is_market:
                    st=dhan_batch_status(session,[oid],scrip_lot_lookup).get(oid)
                    traded=(st or {}).get("traded_qty",qty)
                    filled_legs.append((leg_side,leg_idx,scrip_code,traded)); done_ids.add(oid)

        if failed_ids:
            print(f"{ts()} - LEG REJECTED/CANCELLED {symbol} {leg_type} — UNWINDING")
            _unwind_legs(session,filled_legs,context=f"{symbol} {leg_type} fill-fail")
            blocked_symbols.add(symbol); return False
        # Record actual fills (avg traded price per leg) + order ids for the trade journal
        if is_market or len(_fills)<2:     # market orders may finish before we saw avg price
            fin=dhan_batch_status(session,order_ids,scrip_lot_lookup)
            for oid in order_ids:
                st=fin.get(oid) or {}
                if st.get("avg_price"): _fills[leg_info[oid][1]]=float(st["avg_price"])
        last_exec[symbol]={"fills":dict(_fills),"order_ids":list(order_ids),"leg_type":leg_type}
        if _fills.get(0) and _fills.get(1):
            print(f"  ✔ FILLED {symbol} {leg_type} | Front @ {_fills[0]:.2f} | Back @ {_fills[1]:.2f} | "
                  f"Calendar spread (F−B) = {fast_spread(_fills[0],_fills[1]):.2f}")
        return True

    # ── Position management ───────────────────────────────
    def save_positions():
        with open(POSITION_FILE,"w") as fh: json.dump(active_positions,fh,indent=2)

    def restore_positions():
        if not os.path.exists(POSITION_FILE): return
        try:
            with open(POSITION_FILE) as fh: saved=json.load(fh)
            for symbol,pos in saved.items():
                if "front" not in (pos.get("entry_prices") or {}):
                    print(f"{ts()} - IGNORED saved position {symbol}: old butterfly format — close it manually if still open")
                    continue
                if symbol in valid_symbols:
                    active_positions[symbol]=pos
                    print(f"{ts()} - RESTORED {symbol} {pos['side']} | "
                          f"Entry: {pos['entry_time']} | Spread: {pos['entry_spread']:.4f} | "
                          f"Exit target: {pos['mean']:.4f}")
            if active_positions:
                print(f"{ts()} - WARNING: {len(active_positions)} position(s) restored. Verify with broker.")
        except Exception as exc:
            print(f"Position restore error: {exc}")

    def _load_trade_history():
        if not os.path.exists(PNL_HISTORY_FILE): return
        try:
            with open(PNL_HISTORY_FILE) as fh: saved=json.load(fh)
            saved=[t for t in saved if "Front Entry" in t]   # drop old butterfly rows (wrong P&L basis)
            for t in saved:
                if t not in trade_history: trade_history.append(t)
            if saved: print(f"{ts()} - Loaded {len(saved)} closed trade(s)")
        except Exception as exc: print(f"Trade history load error: {exc}")

    def _save_trade_history():
        try:
            with open(PNL_HISTORY_FILE,"w") as fh: json.dump(trade_history,fh,indent=2,default=str)
        except Exception as exc: print(f"Trade history save error: {exc}")

    def _leg_pnl(entry_price:float,exit_price:float,mult:float,leg_direction:int)->float:
        """₹ P&L of one leg: price move × (₹ per ₹1 × lots) × (+1 bought / −1 sold)."""
        return round((exit_price-entry_price)*mult*leg_direction,2)

    def _pos_mult(symbol:str,pos:dict)->float:
        """₹ per spread point for a position (stored at entry; falls back to current config)."""
        m=pos.get("pnl_mult")
        return float(m) if m else universe[symbol].pnl_mult

    # ── Dashboard state ───────────────────────────────────
    _dash_last=[0.0]; DASH_WRITE_SEC=1.0
    _disc_dash_last=[0.0]; DISC_DASH_WRITE_SEC=0.25

    def _disc_payload(sym:str,dp:dict)->dict:
        ci=universe.get(sym)
        return {"side":dp["side"],"entry_spread":dp["entry_spread"],
            "entry_prices":dp.get("entry_prices",{}),"entry_time":dp["entry_time"],
            "mean":dp["mean"],"lot":dp.get("lot",lot_multiplier),"pnl_mult":dp.get("pnl_mult",0),
            "target_pnl":dp.get("target_pnl",0.0),"live_pnl":dp.get("live_pnl",0.0),
            "exit_spread":dp.get("exit_spread",dp["entry_spread"]),"market_spread":dp.get("market_spread",dp["entry_spread"]),
            "live_front":dp.get("live_front",0.0),"live_back":dp.get("live_back",0.0),
            "front_label":ci.front.expiry_label if ci else "","back_label":ci.back.expiry_label if ci else "",
            "margin":(margin_cache.get(sym) or {}).get("total"),
            "legs":dp.get("legs",[]),"exit_legs":dp.get("exit_legs",[]),
            "exiting":dp.get("exiting",False)}

    def _disc_dashboard_write():
        """Write only disc_positions to dashboard JSON at WS speed (250ms throttle)."""
        now=time.time()
        if now-_disc_dash_last[0]<DISC_DASH_WRITE_SEC: return
        _disc_dash_last[0]=now
        if not disc_positions: return
        try:
            path=DASHBOARD_STATE_FILE
            if not os.path.exists(path): return
            with open(path) as fh: state_obj=json.load(fh)
            state_obj["disc_positions"]={sym:_disc_payload(sym,dp) for sym,dp in disc_positions.items()}
            with open(path,"w") as fh: json.dump(state_obj,fh,default=str)
        except: pass


    def write_dashboard_state():
        now=time.time()
        if now-_dash_last[0]<DASH_WRITE_SEC: return
        _dash_last[0]=now
        try:
            spreads_out=[]
            for sym in valid_symbols:
                sc=spread_cache.get(sym); st=stats_cache.get(sym); pos=active_positions.get(sym)
                ci=universe[sym]
                long_sp =round(sc["LONG"][0], 4) if sc else None
                short_sp=round(sc["SHORT"][0],4) if sc else None
                mean =round(st["mean"], 4) if st else None
                upper=round(st["upper"],4) if st else None
                lower=round(st["lower"],4) if st else None
                std  =round(st["std"],  4) if st else None
                signal=None
                if sc and st:
                    if long_sp<=lower: signal="LONG"
                    elif short_sp>=upper: signal="SHORT"
                open_pnl=exp_exit_pnl=None
                if pos and sc:
                    ek=EXIT_SPREAD_KEY[pos["side"]]; es,_,_=sc[ek]
                    m=_pos_mult(sym,pos); sgn=1 if pos["side"]=="LONG" else -1
                    open_pnl    =round(fast_pnl(pos["entry_spread"],es,m,sgn),2)
                    exp_exit_pnl=round(fast_pnl(pos["entry_spread"],pos["mean"],m,sgn),2)
                def _lq(leg,li):
                    q=live_quotes.get(leg.ws_key) or {}
                    ls=max(1,int(_DHAN_LOTS.get(int(leg.scrip_code),1) or 1))
                    def _l(n):
                        n=int(n or 0)
                        return n if DEPTH_QTY_UNIT=="LOTS" else n//ls
                    return {"idx":li,"name":f"{leg.base} {leg.expiry_label}","bid":q.get("bid"),"ask":q.get("ask"),
                            "bid_lots":_l(q.get("bq")),"ask_lots":_l(q.get("aq")),
                            "lots_needed":ci.leg_lots(li),
                            "age":round(time.time()-quote_ts_map.get(leg.ws_key,0),1) if quote_ts_map.get(leg.ws_key) else None}
                spreads_out.append({
                    "legs_q":[_lq(ci.front,0),_lq(ci.back,1)],
                    "symbol":sym,"base":ci.base,"calendar":ci.tag,"label":ci.label,
                    "kind":ci.kind,"ratio":ci.ratio_label,"leg_lots":[ci.leg_lots(0),ci.leg_lots(1)],
                    "front_base":ci.front.base,"back_base":ci.back.base,
                    "margin":(margin_cache.get(sym) or {}).get("total"),
                    "margin_legs":(margin_cache.get(sym) or {}).get("legs_sum"),
                    "margin_benefit":(margin_cache.get(sym) or {}).get("benefit"),
                    "margin_src":(margin_cache.get(sym) or {}).get("source"),
                    "margin_add_long":margin_to_add(sym,"LONG") if (active_positions or disc_positions) else None,
                    "margin_add_short":margin_to_add(sym,"SHORT") if (active_positions or disc_positions) else None,
                    "long_spread":long_sp,"short_spread":short_sp,
                    "mean":mean,"upper":upper,"lower":lower,"std":std,
                    "lot":lot_multiplier,"pnl_per_rupee":ci.pnl_per_rupee,"pnl_mult":ci.pnl_mult,
                    "has_stats":st is not None,"has_quote":sc is not None,
                    "signal":signal,"in_position":pos is not None,
                    "position_side":pos["side"] if pos else None,
                    "entry_spread":round(pos["entry_spread"],4) if pos else None,
                    "frozen_mean":round(pos["mean"],4) if pos else None,
                    "open_pnl":open_pnl,"exp_exit_pnl":exp_exit_pnl,
                    "blocked":sym in blocked_symbols,"stale":not _spread_is_fresh(sym),
                    "front_expiry":ci.front.expiry_dt.strftime("%d-%b-%Y"),
                    "back_expiry": ci.back.expiry_dt.strftime("%d-%b-%Y"),
                    "front_label":ci.front.expiry_label,"back_label":ci.back.expiry_label,
                })
            def _sk(x):
                if x["in_position"]: return (0,-(abs(x["open_pnl"] or 0)))
                if not x["has_stats"]: return (3,0)
                if x["signal"]: return (1,0)
                return (2,0)
            spreads_out.sort(key=_sk)
            closed_pnl=sum(t.get("Total PnL",0) for t in trade_history)
            open_pnl_total=sum(s["open_pnl"] for s in spreads_out if s["open_pnl"] is not None)
            state={"ts":ist_now().strftime("%Y-%m-%d %H:%M:%S"),"exchange":"MCX",
                   "trade_flag":trade_flag,
                   "capital_src":"DHAN" if _funds["d"] is not None else "CONFIG",
                   "dhan_funds":_funds["d"],"sim_capital":round(available_capital,2),
                   "live_symbols":sorted(_live_symbols()),
                   "live_bases":sorted({c.base for c in universe.values() if c.kind=="CAL"}),
                   "available_capital":round(_funds["d"]["available"],2) if _funds["d"] is not None else round(available_capital,2),
                   "closed_pnl":round(closed_pnl,2),"open_pnl":round(open_pnl_total,2),
                   "total_pnl":round(closed_pnl+open_pnl_total,2),
                   "open_positions":len(active_positions),"blocked_count":len(blocked_symbols),
                   "margin_in_use":round(margin_in_use(),0),
                   "margin_standalone_sum":round(float(sum((margin_cache.get(s) or {}).get("total") or 0
                        for s in list(active_positions)+list(disc_positions))),0),
                   "margin_book_src":portfolio_margin["source"],
                   "stats_age_secs":round(now-stats_last_update,0) if stats_last_update else None,
                   "spreads":spreads_out,
                   "positions":{sym:{**pos,"margin":(margin_cache.get(sym) or {}).get("total"),
                       "open_pnl":next((s["open_pnl"] for s in spreads_out if s["symbol"]==sym),None),
                       "exp_exit_pnl":next((s["exp_exit_pnl"] for s in spreads_out if s["symbol"]==sym),None)}
                       for sym,pos in active_positions.items()},
                   "disc_positions":{sym:_disc_payload(sym,dp) for sym,dp in disc_positions.items()},
                   "closed_trades":list(trade_history)}
            with open(DASHBOARD_STATE_FILE,"w") as fh: json.dump(state,fh,default=str)
        except: pass

    def _force_dashboard_write():
        _dash_last[0]=0.0; write_dashboard_state()

    # ── Excel PnL ─────────────────────────────────────────
    _pnl_lock=threading.Lock(); _pnl_thread=[None]

    EXCEL_COLS=["Symbol","Calendar","Status","Side","Entry Time",
                "Front Expiry","Back Expiry","Entry Spread","Front Entry","Back Entry",
                "Exit Time","Exit Spread","Front Exit","Back Exit",
                "Lots","Rs per Rs1 (1 lot)","Rs per Spread Pt",
                "Front PnL","Back PnL","Total PnL","CumPnL","Equity",
                "Exit Reason","Holding Mins","Exec Status","Mode","Price Source"]

    def update_live_pnl_excel():
        hs=list(trade_history); ps=dict(active_positions); rows=[]
        for t in hs:
            if "Front Entry" not in t: continue      # skip rows from the old butterfly engine
            r=t.copy(); r["Status"]="CLOSED"; rows.append(r)
        for symbol,trade in ps.items():
            sp_data=spread_cache.get(symbol)
            if not sp_data or symbol not in universe: continue
            ci=universe[symbol]; side=trade["side"]
            ek=EXIT_SPREAD_KEY[side]; sp_live,lp,_=sp_data[ek]
            m=_pos_mult(symbol,trade); ep=trade["entry_prices"]
            sgn=1 if side=="LONG" else -1
            pnl=round(fast_pnl(trade["entry_spread"],sp_live,m,sgn),2)
            rows.append({"Symbol":symbol,"Calendar":ci.label,"Status":"OPEN","Side":side,
                "Entry Time":trade["entry_time"],
                "Front Expiry":ci.front.expiry_dt.strftime("%d-%b-%Y"),
                "Back Expiry": ci.back.expiry_dt.strftime("%d-%b-%Y"),
                "Entry Spread":round(trade["entry_spread"],4),
                "Front Entry":ep["front"],"Back Entry":ep["back"],
                "Exit Time":"","Exit Spread":round(sp_live,4),
                "Front Exit":lp["front"],"Back Exit":lp["back"],
                "Lots":f"{ci.leg_lots(0)}:{ci.leg_lots(1)}",
                "Rs per Rs1 (1 lot)":ci.pnl_per_rupee,"Rs per Spread Pt":m,
                "Front PnL":_leg_pnl(ep["front"],lp["front"],ci.leg_mult(0),+sgn),
                "Back PnL": _leg_pnl(ep["back"], lp["back"], ci.leg_mult(1),-sgn),
                "Total PnL":pnl,"CumPnL":0,"Equity":0,"Exec Status":"OPEN",
                "Mode":"LIVE" if trade.get("is_live") else "SIM"})
        if not rows: return
        rows=sorted(rows,key=lambda r:(r.get("Entry Time") or "9999-12-31 23:59:59"))
        cum=0.0
        for r in rows:
            try: cum+=float(r.get("Total PnL") or 0)
            except Exception: pass
            r["CumPnL"]=round(cum,2); r["Equity"]=round(START_CAPITAL+cum,2)
        try:
            from openpyxl import Workbook
            wb=Workbook(); wsx=wb.active; wsx.title="MCX PnL"
            wsx.append(EXCEL_COLS)
            for r in rows: wsx.append([r.get(c,"") for c in EXCEL_COLS])
            wb.save(PNL_FILE)
        except Exception as exc:
            # openpyxl missing/unavailable: fall back to a CSV next to it (never block trading)
            try:
                import csv as _c
                with open(os.path.splitext(PNL_FILE)[0]+".csv","w",newline="",encoding="utf-8") as fh:
                    w=_c.DictWriter(fh,fieldnames=EXCEL_COLS,extrasaction="ignore"); w.writeheader()
                    for r in rows: w.writerow({c:r.get(c,"") for c in EXCEL_COLS})
            except Exception: pass

    def _write_excel_bg():
        if not _pnl_lock.acquire(blocking=False): return
        try: update_live_pnl_excel()
        except: pass
        finally: _pnl_lock.release()

    # ── Enter / Exit ──────────────────────────────────────
    # ── Margin per spread (Dhan margin calculator) ────────
    # total     = margin for BOTH legs together via /margincalculator/multi (includes
    #             MCX calendar/spread benefit where the exchange gives one)
    # legs_sum  = sum of each leg's standalone margin via /margincalculator
    # benefit   = legs_sum − total
    margin_cache: Dict[str,dict] = {}
    _leg_margin_cache: Dict[tuple,float] = {}
    _margin_state={"running":False,"last":0.0,"logged_multi":False,"logged_single":False,"last_call":0.0}

    def _num(d, keys):
        """First numeric value for any of `keys`, searching nested dicts/lists."""
        if isinstance(d,dict):
            for k in keys:
                if k in d:
                    try: return float(d[k])
                    except Exception: pass
            for v in d.values():
                r=_num(v,keys)
                if r is not None: return r
        elif isinstance(d,list):
            for v in d:
                r=_num(v,keys)
                if r is not None: return r
        return None

    _TOTAL_KEYS=("totalMargin","total_margin","totalMarginRequired","totalRequiredMargin","requiredMargin")

    def _margin_post(url,body,log_key):
        gap=time.time()-_margin_state["last_call"]
        if gap<0.25: time.sleep(0.25-gap)
        _margin_state["last_call"]=time.time()
        r=requests.post(url,headers=dhan_session["headers"],json=body,timeout=10)
        try: d=r.json()
        except Exception: d={}
        if not _margin_state[log_key]:          # log the first raw reply once, for troubleshooting
            _margin_state[log_key]=True
            log_trade(f"MARGIN API {url.rsplit('/',1)[-1]} HTTP {r.status_code}: {json.dumps(d)[:400]}","INFO")
        return r.status_code, d

    def _leg_mid(leg:LegInfo)->float:
        q=live_quotes.get(leg.ws_key) or {}
        b,a=q.get("bid",0),q.get("ask",0)
        if b>0 and a>0: return (b+a)/2.0
        return float(b or a or 0)

    def _calc_spread_margin(symbol:str)->Optional[dict]:
        ci=universe[symbol]
        px=[_leg_mid(ci.front),_leg_mid(ci.back)]
        if px[0]<=0 or px[1]<=0: return None
        sides=["BUY","SELL"]                     # LONG spread; SHORT needs the same margin for a spread
        scrips=[]
        for i,leg in enumerate(ci.legs()):
            lots=ci.leg_lots(i)
            scrips.append({"exchangeSegment":DHAN_EXCHANGE_SEGMENT,"transactionType":sides[i],
                           "quantity":_lots_to_api_qty(leg.scrip_code,lots),"productType":DHAN_PRODUCT_TYPE,
                           "securityId":str(leg.scrip_code),"price":round(px[i],2),"triggerPrice":0})
        # per-leg standalone margins (cached per contract/side/qty for this refresh)
        legs_sum=0.0; legs_ok=True
        for sc in scrips:
            k=(sc["securityId"],sc["transactionType"],sc["quantity"])
            if k not in _leg_margin_cache:
                try:
                    code,d=_margin_post(DHAN_MARGIN_URL,{"dhanClientId":dhan_session["client_id"],**sc},"logged_single")
                    v=_num(d,_TOTAL_KEYS) if code==200 else None
                except Exception: v=None
                if v is None: legs_ok=False; break
                _leg_margin_cache[k]=v
            legs_sum+=_leg_margin_cache[k]
        total=None
        try:
            code,d=_margin_post(DHAN_MARGIN_MULTI_URL,
                {"dhanClientId":dhan_session["client_id"],"includePosition":False,"includeOrder":False,"scripList":scrips},"logged_multi")
            if code==200: total=_num(d,_TOTAL_KEYS)
        except Exception: total=None
        if total is not None:
            src="dhan"
        elif legs_ok:
            total=legs_sum; src="dhan-legs"          # multi failed: no spread benefit counted
        else:
            notional=px[0]*ci.leg_mult(0)+px[1]*ci.leg_mult(1)
            total=notional*0.10; src="estimate"      # Dhan calc unavailable: ~10% of both legs
        return {"total":round(total,0),"legs_sum":round(legs_sum,0) if legs_ok else None,
                "benefit":round(legs_sum-total,0) if (legs_ok and src=="dhan") else None,
                "leg":[round(_leg_margin_cache[(s["securityId"],s["transactionType"],s["quantity"])],0) for s in scrips] if legs_ok else None,
                "source":src,"ts":ist_ts()}

    # ── Portfolio (hedged) margin ─────────────────────────
    # MCX gives margin benefit when positions offset each other (calendars, GOLD vs GOLDM,
    # SILVER vs SILVERM, and different spreads sharing a contract). So:
    #   • margin USED  = Dhan multi-calc on the NET legs of every open position (algo + disc)
    #   • margin to ADD a spread = multi(book + new legs) − multi(book), per side
    #     → a trade that hedges the book needs less, sometimes ~0 or even frees margin.
    _sid_leg: Dict[str,LegInfo] = {}
    for _ci in universe.values():
        for _lg in _ci.legs(): _sid_leg[str(_lg.scrip_code)] = _lg
    portfolio_margin={"sig":None,"total":0.0,"standalone_sum":0.0,"ts":None,"source":"none"}
    incr_margin: Dict[str,dict] = {}          # sym -> {"sig":..., "LONG":₹, "SHORT":₹}

    def _spread_net(symbol:str, side:str, leg_lots=None)->Dict[str,int]:
        """Signed lots per security id for one spread position (+ = bought)."""
        ci=universe[symbol]; sg=1 if side=="LONG" else -1
        l0,l1=(leg_lots or [ci.leg_lots(0),ci.leg_lots(1)])
        return {str(ci.front.scrip_code): sg*int(l0), str(ci.back.scrip_code): -sg*int(l1)}

    def _book_net()->Dict[str,int]:
        net: Dict[str,int] = {}
        books=[(s,p) for s,p in list(active_positions.items())]+[(s,p) for s,p in list(disc_positions.items())]
        for sym,pos in books:
            if sym not in universe: continue
            for sid,q in _spread_net(sym,pos["side"],pos.get("leg_lots")).items():
                net[sid]=net.get(sid,0)+q
        return {k:v for k,v in net.items() if v!=0}

    def _sig(net:Dict[str,int])->str:
        return ",".join(f"{k}:{v}" for k,v in sorted(net.items()))

    def _multi_margin(net:Dict[str,int])->Optional[float]:
        """Dhan multi-calc margin for a set of net positions (None if the call fails)."""
        if not net: return 0.0
        scrips=[]
        for sid,q in sorted(net.items()):
            leg=_sid_leg.get(sid)
            px=_leg_mid(leg) if leg else 0.0
            if px<=0: return None
            scrips.append({"exchangeSegment":DHAN_EXCHANGE_SEGMENT,"transactionType":"BUY" if q>0 else "SELL",
                           "quantity":_lots_to_api_qty(int(sid),abs(q)),"productType":DHAN_PRODUCT_TYPE,
                           "securityId":sid,"price":round(px,2),"triggerPrice":0})
        try:
            code,d=_margin_post(DHAN_MARGIN_MULTI_URL,
                {"dhanClientId":dhan_session["client_id"],"includePosition":False,"includeOrder":False,"scripList":scrips},"logged_multi")
            return _num(d,_TOTAL_KEYS) if code==200 else None
        except Exception:
            return None

    def _refresh_portfolio(net:Dict[str,int]):
        sig=_sig(net)
        standalone=sum((margin_cache.get(s) or {}).get("total") or 0
                       for s in list(active_positions)+list(disc_positions))
        tot=_multi_margin(net)
        if tot is None:
            tot=standalone; src="standalone-sum"     # multi-calc unavailable: no hedge benefit
        else:
            src="dhan"
        portfolio_margin.update({"sig":sig,"total":round(tot,0),"standalone_sum":round(standalone,0),
                                 "ts":ist_ts(),"source":src})

    def _refresh_incremental(symbols, net:Dict[str,int]):
        sig=_sig(net); base=portfolio_margin["total"]
        for sym in symbols:
            if not net:                       # flat book → incremental = standalone
                st=(margin_cache.get(sym) or {}).get("total")
                if st is not None: incr_margin[sym]={"sig":sig,"LONG":st,"SHORT":st}
                continue
            r={"sig":sig}
            for side in ("LONG","SHORT"):
                comb=dict(net)
                for sid,q in _spread_net(sym,side).items():
                    comb[sid]=comb.get(sid,0)+q
                comb={k:v for k,v in comb.items() if v!=0}
                m=_multi_margin(comb)
                r[side]=round(m-base,0) if m is not None else None
            incr_margin[sym]=r

    def refresh_margins(force:bool=False):
        """Background refresh: standalone margin per spread, hedged book margin,
        and incremental margin per spread/side against the current book.
        Re-runs immediately whenever the open book changes."""
        if _margin_state["running"]: return
        book_changed = _sig(_book_net()) != portfolio_margin["sig"]
        if not force and not book_changed and time.time()-_margin_state["last"]<MARGIN_REFRESH_SEC: return
        full = force or time.time()-_margin_state["last"]>=MARGIN_REFRESH_SEC or not margin_cache
        def _run():
            try:
                if full:
                    _leg_margin_cache.clear()
                    order=list(active_positions.keys())+[s for s in valid_symbols if s not in active_positions]
                    done=0
                    for sym in order:
                        try:
                            r=_calc_spread_margin(sym)
                            if r: margin_cache[sym]=r; done+=1
                        except Exception as exc:
                            print(f"{ts()} - Margin error {sym}: {exc}")
                    srcs={}
                    for v in margin_cache.values(): srcs[v["source"]]=srcs.get(v["source"],0)+1
                    print(f"{ts()} - Margins refreshed: {done}/{len(valid_symbols)} spreads {srcs}")
                net=_book_net()
                _refresh_portfolio(net)
                # incremental: spreads sharing a metal with the book first (they're the ones hedging)
                metals={ _sid_leg[s].base.rstrip("M") if _sid_leg.get(s) else "" for s in net }
                def _rel(sym):
                    ci=universe[sym]
                    return 0 if {ci.front.base.rstrip("M"),ci.back.base.rstrip("M")} & metals else 1
                _refresh_incremental(sorted(valid_symbols,key=_rel), net)
                pm=portfolio_margin
                if net:
                    print(f"{ts()} - Book margin: ₹{pm['total']:,.0f} hedged vs ₹{pm['standalone_sum']:,.0f} "
                          f"stand-alone → benefit ₹{pm['standalone_sum']-pm['total']:,.0f} ({pm['source']})")
            finally:
                if full: _margin_state["last"]=time.time()
                _margin_state["running"]=False
        _margin_state["running"]=True
        threading.Thread(target=_run,daemon=True,name="margins").start()

    def margin_in_use()->float:
        """Hedged margin of the current book (falls back to sum of stand-alone margins
        until the book's multi-calc has been computed)."""
        if portfolio_margin["sig"]==_sig(_book_net()):
            return float(portfolio_margin["total"] or 0)
        return float(sum((margin_cache.get(s) or {}).get("total") or 0
                         for s in list(active_positions)+list(disc_positions)))

    def margin_to_add(symbol:str, side:str)->Optional[float]:
        """Extra margin needed to add this spread to the current book (hedge-aware).
        Falls back to the stand-alone spread margin if not yet computed for this book."""
        r=incr_margin.get(symbol)
        if r and r.get("sig")==_sig(_book_net()) and r.get(side) is not None:
            return float(r[side])
        return (margin_cache.get(symbol) or {}).get("total")

    _funds={"d":None,"ts":0.0,"busy":False}
    def _kick_funds(force:bool=False):
        """Refresh the real Dhan balance in the background (never blocks the trading loop)."""
        if _funds["busy"] or (not force and time.time()-_funds["ts"]<FUNDS_REFRESH_SEC): return
        _funds["busy"]=True
        def _run():
            try:
                d=dhan_fund_limit(dhan_session)
                if d is not None: _funds["d"]=d
            finally:
                _funds["ts"]=time.time(); _funds["busy"]=False
        threading.Thread(target=_run,daemon=True).start()

    def _margin_available(symbol:str, side:str="LONG")->bool:
        need=margin_to_add(symbol,side)
        if need is None:
            sp_data=spread_cache.get(symbol)
            if not sp_data: return True
            ci=universe[symbol]; _,prices,_=sp_data["LONG"]
            need=(prices["front"]*ci.leg_mult(0)+prices["back"]*ci.leg_mult(1))*0.10
        used=margin_in_use()
        if trade_flag and _funds["d"] is not None:
            free=_funds["d"]["available"]           # Dhan's balance is already net of margin in use
            need=max([need]+((margin_cache.get(symbol) or {}).get("leg") or []))   # first leg can fill alone
            if need>0 and free<need:
                print(f"{ts()} - CAPITAL CHECK: {symbol} {side} needs ₹{need:,.0f} extra margin "
                      f"but Dhan available balance is ₹{free:,.0f} — skipping")
                return False
            return True
        free=available_capital-used
        if need>0 and free<need:
            print(f"{ts()} - CAPITAL CHECK: {symbol} {side} needs ₹{need:,.0f} extra margin "
                  f"but ₹{free:,.0f} free (capital ₹{available_capital:,.0f} − hedged margin in use ₹{used:,.0f}) — skipping")
            return False
        return True

    def _compute_executable_spread(symbol:str, side:str):
        """Read live_quotes directly (not spread_cache) for pre-order spread verify."""
        ci = universe[symbol]
        qf = live_quotes.get(ci.front.ws_key, {}); qb = live_quotes.get(ci.back.ws_key, {})
        if side == "LONG":   # BUY front @ask, SELL back @bid
            f_px, b_px = qf.get("ask", 0), qb.get("bid", 0)
        else:                # SELL front @bid, BUY back @ask
            f_px, b_px = qf.get("bid", 0), qb.get("ask", 0)
        if f_px <= 0 or b_px <= 0:
            return None
        return fast_spread(f_px, b_px), {"front": f_px, "back": b_px}

    _lf_cache={"mtime":None,"set":set(DEFAULT_LIVE_SYMBOLS)}
    def _live_symbols()->set:
        """Base symbols allowed to trade live (dashboard filter buttons). Re-read when the file changes."""
        try:
            mt=os.path.getmtime(LIVE_FILTER_FILE)
        except OSError:
            return set(DEFAULT_LIVE_SYMBOLS)
        if mt!=_lf_cache["mtime"]:
            try:
                with open(LIVE_FILTER_FILE) as fh: j=json.load(fh)
                _lf_cache["set"]={str(x).strip().upper() for x in (j.get("live") or [])}
                _lf_cache["mtime"]=mt
                print(f"{ts()} - LIVE SYMBOLS now: {', '.join(sorted(_lf_cache['set'])) or '(none)'}")
            except Exception as exc:
                print(f"{ts()} - live filter read error ({exc}) — keeping previous list")
        return _lf_cache["set"]

    def _live_guard(symbol:str, side:str)->bool:
        """LIVE only. True = safe to send orders. Never lets lots stack on a contract:
        one live calendar at a time, contracts must be flat at Dhan, lots capped per leg."""
        ci=universe[symbol]
        if ci.base.upper() not in _live_symbols():
            return False                                   # silent: symbol switched off in the dashboard filter
        if not LIVE_ALLOW_RATIO and ci.kind=="RATIO":
            return False                                   # silent: ratio spreads need >1 lot on a leg
        for li in (0,1):
            if ci.leg_lots(li)>LIVE_MAX_LOTS_PER_LEG:
                print(f"{ts()} - LIVE GUARD: {symbol} leg {li} wants {ci.leg_lots(li)} lots > cap "
                      f"{LIVE_MAX_LOTS_PER_LEG} — skipping"); return False
        if LIVE_ONE_AT_A_TIME:
            busy=[k for k,v in list(active_positions.items())+list(disc_positions.items()) if v.get("is_live")]
            if busy:
                return False                               # a live calendar is open → wait for its exit
        mine={ci.front.scrip_code,ci.back.scrip_code}
        # any engine-tracked position (live or SIM-promotable) already using these contracts?
        for k,v in active_positions.items():
            if not v.get("is_live"): continue
            oc=universe[k]
            if mine & {oc.front.scrip_code,oc.back.scrip_code}:
                return False
        if LIVE_CHECK_DHAN_POS:
            net=dhan_net_positions(dhan_session)
            if net is None:
                print(f"{ts()} - LIVE GUARD: cannot read Dhan positions — skipping {symbol} {side} (fail-safe)")
                return False
            held=[c for c in mine if c in net]
            if held:
                print(f"{ts()} - LIVE GUARD: {symbol} {side} skipped — Dhan already holds net "
                      f"{ {c:net[c] for c in held} } on its contract(s); not adding lots")
                return False
        return True

    def enter(symbol:str,side:str,stats:dict,bypass_band_check:bool=False):
        if symbol in active_positions or ladder_blocks(symbol): return
        ci_e=universe[symbol]
        sp_data=spread_cache.get(symbol)
        if not sp_data: return
        sp,prices,_=sp_data[side]
        if not bypass_band_check:
            if side=="LONG" and sp>stats["lower"]: return
            if side=="SHORT" and sp<stats["upper"]: return
            if not is_breakeven_profitable(symbol,side,sp,stats): return

        # LIVE: lots-never-stack guard (one calendar at a time, contracts flat at Dhan, 1 lot/leg)
        if trade_flag and not _live_guard(symbol,side): return

        # Pre-execution: recompute spread from live_quotes right now
        if trade_flag:
            fresh = _compute_executable_spread(symbol, side)
            if fresh is None:
                print(f"{ts()} - ENTRY SKIP {symbol} {side} — leg price not available at exec time")
                return
            sp_live, prices_live = fresh
            if not bypass_band_check:
                band_ok = (sp_live <= stats["lower"]) if side=="LONG" else (sp_live >= stats["upper"])
                if not band_ok:
                    print(f"{ts()} - ENTRY SKIP {symbol} {side} — spread slipped to {sp_live:.4f} "
                          f"(signal {sp:.4f}) — edge gone")
                    return
            sp = sp_live; prices = prices_live

        # ── Min trade PnL filter — SIM/LIVE eligible logic ──
        pnl_mult = universe[symbol].pnl_mult      # ₹ per spread point, all lots
        is_live_eligible = False
        if trade_flag and not bypass_band_check:
            if pnl_mult > 0:
                sgn = 1 if side == "LONG" else -1
                exp_pnl = sgn * (stats["mean"] - sp) * pnl_mult
                if MIN_TRADE_PNL > 0 and exp_pnl < MIN_TRADE_PNL:
                    print(f"{ts()} - MODE: SIM {symbol} {side} — PnL ₹{exp_pnl:,.0f} < ₹{MIN_TRADE_PNL}")
                else:
                    is_live_eligible = True
        elif bypass_band_check and trade_flag:
            is_live_eligible = True

        entry_oids=[]; px_src="quote"
        if is_live_eligible and dhan_session:
            lt="LONG_ENTRY" if side=="LONG" else "SHORT_ENTRY"
            if execute_dhan_legs(dhan_session,symbol,lt):
                ci=universe[symbol]
                ex=last_exec.get(symbol) or {}
                entry_oids=ex.get("order_ids",[])
                f=ex.get("fills") or {}
                if f.get(0) and f.get(1):          # real average fill prices from Dhan
                    prices={"front":f[0],"back":f[1]}; sp=fast_spread(f[0],f[1]); px_src="fill"
                log_trade(f"LIVE ENTRY | {symbol} | {side} | Spread:{sp:.4f} | "
                          f"F:{prices['front']:.2f}({ci.front.expiry_label}) "
                          f"B:{prices['back']:.2f}({ci.back.expiry_label})","TRADE")
            else:
                # LIVE mode: a failed execution is NOT tracked as SIM (it would later be "promoted"
                # and send a second set of orders). Legs were unwound inside execute_dhan_legs.
                print(f"{ts()} - ERROR: LIVE Execution failed for {symbol} — no position tracked.")
                return

        active_positions[symbol]={
            "side":side,"entry_spread":sp,"mean":stats["mean"],
            "std":stats["std"],"entry_prices":prices,"entry_time":ist_ts(),
            "lots":lot_multiplier,"leg_lots":[ci_e.leg_lots(0),ci_e.leg_lots(1)],
            "pnl_mult":pnl_mult,"is_live":is_live_eligible,
            "entry_order_ids":entry_oids,"price_source":px_src}
        save_positions(); _force_dashboard_write()
        ci=universe[symbol]
        tag = "LIVE" if is_live_eligible else "SIM"
        print(f"{ts()} - {tag} ENTRY {symbol} {side} | "
              f"F:{prices['front']:.2f}({ci.front.expiry_label}) "
              f"B:{prices['back']:.2f}({ci.back.expiry_label}) | "
              f"Spread:{sp:.4f} Mean:{stats['mean']:.4f} "
              f"Target ₹{(1 if side=='LONG' else -1)*(stats['mean']-sp)*pnl_mult:,.0f} | "
              f"+{STD_DEV_BANDS}s:{stats['upper']:.4f} -{STD_DEV_BANDS}s:{stats['lower']:.4f}")

    def _record_trade(symbol:str, pos:dict, sp_exit:float, exit_prices:dict, reason:str,
                      mode:str, exec_status:str="OK", exit_oids=None, price_source:str="quote")->dict:
        """Build one closed-trade row → day history (dashboard/Excel) + permanent TRADES/MCX_TRADES.csv."""
        ci=universe[symbol]; side=pos["side"]; sgn=1 if side=="LONG" else -1
        ep=pos.get("entry_prices") or {}
        m=_pos_mult(symbol,pos)
        sp_entry=float(pos["entry_spread"])
        ll=pos.get("leg_lots") or [ci.leg_lots(0),ci.leg_lots(1)]
        lm0=(ci.front_rupee*ll[0]); lm1=(ci.back_rupee*ll[1])
        front_pnl=_leg_pnl(ep.get("front",0),exit_prices["front"],lm0,+sgn)   # LONG bought front
        back_pnl =_leg_pnl(ep.get("back",0), exit_prices["back"], lm1,-sgn)   # LONG sold back
        pnl=round(front_pnl+back_pnl,2)                                       # = Δspread × ₹/pt when balanced
        now=ist_now()
        try:
            et=datetime.strptime(pos["entry_time"],"%Y-%m-%d %H:%M:%S")
            hold=round((now.replace(tzinfo=None)-et).total_seconds()/60.0,1)
        except Exception: hold=""
        row={"Trade ID":f"{now.strftime('%Y%m%d-%H%M%S')}-{symbol}","Date":now.strftime("%Y-%m-%d"),
             "Symbol":symbol,"Calendar":ci.label,"Kind":ci.kind,"Mode":mode,"Side":side,
             "Front Contract":f"{ci.front.base} {ci.front.expiry_label}",
             "Back Contract":f"{ci.back.base} {ci.back.expiry_label}",
             "Front Lots":ll[0],"Back Lots":ll[1],
             "Front Expiry":ci.front.expiry_dt.strftime("%d-%b-%Y"),
             "Back Expiry": ci.back.expiry_dt.strftime("%d-%b-%Y"),
             "Entry Time":pos["entry_time"],"Entry Spread":round(sp_entry,4),
             "Front Entry":ep.get("front",""),"Back Entry":ep.get("back",""),
             "Exit Time":now.strftime("%Y-%m-%d %H:%M:%S"),"Exit Spread":round(sp_exit,4),
             "Front Exit":exit_prices["front"],"Back Exit":exit_prices["back"],
             "Lots":f"{ll[0]}:{ll[1]}","Rs per Rs1 (1 lot)":ci.pnl_per_rupee,"Rs per Spread Pt":m,
             "Front PnL":front_pnl,"Back PnL":back_pnl,"Total PnL":pnl,
             "Holding Mins":hold,"Exit Reason":reason,"Exec Status":exec_status,
             "Price Source":f"entry:{pos.get('price_source','quote')} exit:{price_source}",
             "Entry Order IDs":" ".join(pos.get("entry_order_ids",[]) or []),
             "Exit Order IDs":" ".join(exit_oids or [])}
        trade_history.append(row)
        _save_trade_history()
        _append_csv(TRADES_CSV,TRADE_COLS,row)
        log_trade(f"CLOSED | {symbol} | {mode} | {side} | {reason} | Entry:{sp_entry:.4f} Exit:{sp_exit:.4f} | "
                  f"F:{front_pnl:,.2f} B:{back_pnl:,.2f} | PNL:{pnl:,.2f}","TRADE")
        return row

    def exit_trade(symbol:str, reason:str="TARGET", force:bool=False)->bool:
        """Close an algo position. force=True (EOD / square-off / manual) skips the
        'exit spread drifted back from mean' deferral. Returns True if closed."""
        trade=active_positions.get(symbol)
        if not trade: return True
        side=trade["side"]; sp_data=spread_cache.get(symbol)
        if not sp_data:
            print(f"{ts()} - EXIT {symbol} not possible — no live quotes; position kept"); return False
        ek=EXIT_SPREAD_KEY[side]; sp_exit,exit_prices,_=sp_data[ek]
        sp_entry=trade["entry_spread"]
        ci=universe[symbol]

        # Pre-exit: recompute from live_quotes to verify target reached
        if trade_flag:
            fresh_exit = _compute_executable_spread(symbol, EXIT_SPREAD_KEY[side])
            if fresh_exit is not None:
                sp_exit_live, exit_prices_live = fresh_exit
                mean = trade["mean"]; tol = trade.get("std", 0) * 0.5
                if not force:
                    if side == "LONG" and sp_exit_live < mean - tol:
                        print(f"{ts()} - EXIT DEFERRED {symbol} {side} — "
                              f"exit spread {sp_exit_live:.4f} < mean {mean:.4f}-{tol:.4f}")
                        return False
                    if side == "SHORT" and sp_exit_live > mean + tol:
                        print(f"{ts()} - EXIT DEFERRED {symbol} {side} — "
                              f"exit spread {sp_exit_live:.4f} > mean {mean:.4f}+{tol:.4f}")
                        return False
                sp_exit = sp_exit_live; exit_prices = dict(exit_prices_live)

        is_live = trade.get("is_live", False)
        exit_oids=[]; px_src="quote"
        if dhan_session and is_live:       # a live position always exits with real orders, even if the toggle is now SIM
            lt="LONG_EXIT" if side=="LONG" else "SHORT_EXIT"
            if not execute_dhan_legs(dhan_session,symbol,lt):
                print(f"{ts()} - EXIT ABORTED {symbol} — execution failed, keeping position open")
                return False  # do NOT delete position — retry on next trigger
            ex=last_exec.get(symbol) or {}
            exit_oids=ex.get("order_ids",[])
            f=ex.get("fills") or {}
            if f.get(0) and f.get(1):          # use real average fill prices from Dhan
                exit_prices={"front":f[0],"back":f[1]}
                sp_exit=fast_spread(f[0],f[1]); px_src="fill"
        row=_record_trade(symbol,trade,sp_exit,exit_prices,reason,"LIVE" if is_live else "SIM",
                          "OK",exit_oids,px_src)
        global available_capital; available_capital+=row["Total PnL"]
        print(f"{ts()} - {row['Mode']} EXIT {symbol} {side} [{reason}] | "
              f"F:{exit_prices['front']:.2f}({ci.front.expiry_label}) "
              f"B:{exit_prices['back']:.2f}({ci.back.expiry_label}) | "
              f"Entry:{sp_entry:.4f} Exit:{sp_exit:.4f} | ₹/pt {row['Rs per Spread Pt']:,.0f} | "
              f"PNL:{row['Total PnL']:,.2f}")
        del active_positions[symbol]
        save_positions(); _force_dashboard_write()
        recently_exited.add(symbol)
        return True

    def exit_all(reason:str="EOD"):
        print(f"{ts()} - EXIT ALL ({reason})")
        stop_ladder_order(f"engine {reason}")
        for sym in list(active_positions.keys()): exit_trade(sym,reason=reason,force=True)
        if active_positions:
            print(f"{ts()} - WARNING: {len(active_positions)} position(s) could NOT be closed: "
                  f"{', '.join(active_positions)} — kept in {POSITION_FILE}; check Dhan")
        save_positions()

    # ── Limit orders from the synthetic ladder ────────────
    _LREQ="MCX_LADDER_REQ.json"; _LORD="MCX_LADDER_ORDER.json"; _LPOS="MCX_LADDER_POSITIONS.json"
    _lad={"workers":[],"next_id":1,"stat":{},"error":"","lock":threading.RLock(),"last_tick":0.0}
    _lcfg={"hedge_cap_ticks":_getint("ladder_orders","hedge_cap_ticks",3),
           "hedge_timeout":_getfloat("ladder_orders","hedge_timeout",3),
           "reprice_ticks":_getint("ladder_orders","reprice_ticks",2),
           "reprice_secs":_getfloat("ladder_orders","reprice_secs",1.5),
           "max_hedge_age":_getfloat("ladder_orders","max_hedge_age",30),
           "max_calls_per_hour":_getint("ladder_orders","max_calls_per_hour",800),
           "trigger_hold":_getfloat("ladder_orders","trigger_hold",0.5)}
    LAD_MAX=max(1,_getint("ladder_orders","max_trades",3))   # working orders + open ladder positions
    LAD_ALLOW_HELD=_getbool("ladder_orders","allow_held_contracts",False)  # trade even if Dhan already holds the contract
    _calls:list=[]

    def _leg_book(leg:LegInfo)->dict:
        q=live_quotes.get(leg.ws_key) or {}
        t=quote_ts_map.get(leg.ws_key); now=time.time()
        newest=max(list(quote_ts_map.values()) or [0])
        d=q.get("depth") or {}
        # quantity in Dhan's unit is enough here: the worker only asks "is at least 1 there"
        need=1 if DEPTH_QTY_UNIT=="LOTS" else max(1,int(_DHAN_LOTS.get(int(leg.scrip_code),1) or 1))
        return {"bid":q.get("bid",0),"ask":q.get("ask",0),"bq":q.get("bq",0)//need,"aq":q.get("aq",0)//need,
                "age":now-t if t else None,"feed_ok":_ws_state["connected"] and now-newest<5}

    class _LiveBroker:
        def _count(self):
            _calls.append(time.time())
        def calls_last_hour(self):
            while _calls and time.time()-_calls[0]>3600: _calls.pop(0)
            return len(_calls)
        def place(self,code,side,price):
            self._count(); corr=f"LAD{int(time.time()*1000)}"
            set_order_tag("LADDER")
            oid=dhan_place_order(dhan_session,code,side,1,price,corr_id=corr)
            if oid: return oid,True
            time.sleep(1.0)                     # did it reach Dhan anyway?
            try:
                r=requests.get(f"{DHAN_API_BASE}/orders/external/{corr}",headers=dhan_session["headers"],timeout=5)
                j=r.json()
                if isinstance(j,list): j=j[0] if j else {}
                found=str(j.get("orderId") or "")
                if found:
                    if str(j.get("orderStatus","")).upper()=="REJECTED": return None,True
                    _order_scrip[found]=int(code); return found,True
                return None,r.status_code<500
            except Exception: return None,False
        def modify(self,oid,price):
            self._count(); set_order_tag("LADDER")
            return dhan_modify_order(dhan_session,oid,price,1)
        def cancel(self,oid):
            self._count(); set_order_tag("LADDER")
            return dhan_cancel_order(dhan_session,oid)
        def status(self,oid):
            c=_lad["stat"]
            if oid not in c.get("d",{}) or time.time()-c.get("ts",0)>0.3:
                ids=[w.o["oid"] for w in _lad_busy() if w.o.get("oid")]
                c.update(ts=time.time(),d=dhan_batch_status(dhan_session,ids+[oid],scrip_lot_lookup))
            st=c["d"].get(oid)
            if st is None: return None
            state=st["status"] if st["status"] in ("complete","rejected","cancelled") else "open"
            if st["status"]=="error": state="rejected"
            return {"state":state,"filled":st["traded_qty"],"avg":st["avg_price"],"msg":st["error_msg"]}

    class _SimBroker:
        """Paper fills: a resting order fills when the opposite best price reaches it."""
        def __init__(self): self.o={}; self.n=0
        def calls_last_hour(self): return 0
        def place(self,code,side,price):
            self.n+=1; oid=f"SIM{self.n}"
            self.o[oid]={"code":code,"side":side,"price":price,"state":"open","avg":0.0}
            return oid,True
        def modify(self,oid,price):
            if self.o[oid]["state"]!="open": return False
            self.o[oid]["price"]=price; return True
        def cancel(self,oid):
            if self.o[oid]["state"]=="open": self.o[oid]["state"]="cancelled"
            return True
        def status(self,oid):
            o=self.o[oid]
            if o["state"]=="open":
                q=live_quotes.get(str(o["code"])) or {}
                px=q.get("ask" if o["side"]=="BUY" else "bid",0)
                if px>0 and (o["price"]==0 or (px<=o["price"] if o["side"]=="BUY" else px>=o["price"])):
                    o.update(state="complete",avg=round(px,2))
            return {"state":o["state"],"filled":int(o["state"]=="complete"),"avg":o["avg"],"msg":""}

    def _lad_busy()->list:
        return [w for w in list(_lad["workers"]) if w.busy]

    def ladder_blocks(symbol:str, exit_only:bool=False)->bool:
        busy=_lad_busy()
        if exit_only: return any(w.o["symbol"]==symbol for w in busy)
        return bool(busy)

    def _lad_positions()->list:
        return [(s,p) for s,p in list(disc_positions.items()) if p.get("source")=="ladder"]

    def _lad_need(sym:str)->Optional[float]:
        """Funds needed to open from the ladder. One leg fills alone first, so it is the larger
        of the dearer single leg and the hedged spread. None if Dhan's calculator gave nothing."""
        m=margin_cache.get(sym)
        if not m or m["source"]=="estimate": return None
        return max([m["total"]]+(m.get("leg") or []))

    def _lad_reserved(me=None)->float:
        """Margin of the other ladder orders already on their way to Dhan."""
        return sum(_lad_need(w.o["symbol"]) or 0 for w in _lad_busy()
                   if w is not me and not w.o["closing"] and w.o["state"]!="WAITING")

    def _lad_margin_short(sym:str, me=None)->Optional[str]:
        need=_lad_need(sym)
        if need is None or _funds["d"] is None: return None      # unknown: Dhan itself will decide
        free=_funds["d"]["available"]-_lad_reserved(me)
        if free>=need: return None
        return f"not enough margin: needs about Rs {need:,.0f}, Dhan available Rs {free:,.0f}"

    def ladder_status()->dict:
        return {"margins":{s:dict(m,need=_lad_need(s)) for s,m in list(margin_cache.items())},
                "available":_funds["d"]["available"] if _funds["d"] else None,
                "orders":[dict(w.o) for w in list(_lad["workers"])],"max_trades":LAD_MAX,"order_error":_lad["error"],"live":trade_flag,
                "positions":[{"symbol":s,"side":p["side"],"entry":p["entry_spread"]} for s,p in _lad_positions()]}

    def _lad_save():
        pos=dict(_lad_positions()); _lad["saved"]=sorted(pos)
        synth_ladder.write_json(_LPOS,pos)
        live=[w.o for w in _lad_busy() if w.o["live"]]
        if live: synth_ladder.write_json(_LORD,live)
        elif os.path.exists(_LORD): os.remove(_LORD)

    def _lad_filled(o:dict):
        """Both legs done: open the position, or close it if this was the exit order."""
        sym=o["symbol"]; ci=universe[sym]; px={"front":o["fills"][0],"back":o["fills"][1]}
        sp=round(px["front"]-px["back"],4)
        if o["closing"]:
            pos=disc_positions.get(sym)
            if pos:
                global available_capital
                row=_record_trade(sym,pos,sp,px,"MANUAL","DISC-LIVE" if o["live"] else "DISC-SIM","OK",
                                  o["ids"],"fill" if o["live"] else "quote")
                available_capital+=row["Total PnL"]
                del disc_positions[sym]
        else:
            mean=stats_cache.get(sym,{}).get("mean",sp); m=ci.pnl_mult
            disc_positions[sym]={"side":o["side"],"entry_spread":sp,"entry_prices":px,"entry_time":ist_ts(),
                "lot":lot_multiplier,"pnl_mult":m,"mean":mean,"leg_lots":[1,1],
                "target_pnl":round((1 if o["side"]=="LONG" else -1)*(mean-sp)*m,2),"live_pnl":0.0,
                "exit_spread":sp,"market_spread":sp,"live_front":px["front"],"live_back":px["back"],
                "legs":[],"exiting":False,"source":"ladder","is_live":o["live"],"held":o.get("held",False),
                "entry_order_ids":o["ids"],"price_source":"fill" if o["live"] else "quote"}
        _force_dashboard_write()

    def _lad_step():
        with _lad["lock"]:
            # a ladder position closed by the EXIT button must not come back after a restart
            if sorted(s for s,_ in _lad_positions())!=_lad.get("saved",[]): _lad_save()
            # orders with one leg already filled go first
            for w in sorted(_lad_busy(),key=lambda w:w.o["state"] not in ("HEDGING","UNWINDING")):
                if w.halted: continue
                try: _lad_step_one(w)
                except Exception as exc: print(f"{ts()} - ladder order error {w.o['symbol']}: {exc}")

    def _lad_step_one(w):
        if w.o["live"]!=trade_flag and w.o["state"] in ("WAITING","QUOTING"):
            w.cancel("LIVE/SIM mode was switched"); _lad_save()
            if not w.busy: return
        before=w.o["state"]
        w.step()
        after=w.o["state"]
        if after==before: return
        if after=="DONE": _lad_filled(w.o)
        if after=="HALTED":
            log_trade(f"LADDER HALTED | {w.o['symbol']} | {w.o['msg']}","ERROR")
            synth_ladder.write_json("MCX_STUCK_POSITIONS.json",
                                    {"ladder_orders":[x.o for x in _lad_busy() if x.halted]})
        _lad_save()

    def _lad_submit(sym:str, side:str, limit:float, gap:Optional[float]=None, trigger:Optional[str]=None)->Optional[str]:
        if sym not in universe or side not in ("LONG","SHORT"): return "unknown spread or side"
        ci=universe[sym]
        if ci.kind!="CAL" or ci.leg_lots(0)!=1 or ci.leg_lots(1)!=1:
            return "only 1 lot x 1 lot calendars are supported"
        busy=_lad_busy()
        if any(w.halted for w in busy): return "an order is HALTED: check Dhan and restart before placing more"
        if any(w.o["symbol"]==sym for w in busy): return f"an order for {sym} is already working"
        mine={ci.front.scrip_code,ci.back.scrip_code}
        used={}                       # contract -> spread that is using it
        for w in busy:
            for code in w.o["codes"]: used[code]=w.o["symbol"]
        for k,v in list(disc_positions.items())+list(active_positions.items()):
            if k==sym: continue
            used[universe[k].front.scrip_code]=k; used[universe[k].back.scrip_code]=k
        clash=sorted({used[c] for c in mine if c in used})
        if clash: return f"{sym} shares a contract with {', '.join(clash)}: Dhan would net them together"
        pos=disc_positions.get(sym); closing=False
        if pos:
            if pos.get("source")!="ladder" or pos["side"]==side or bool(pos.get("is_live"))!=trade_flag:
                return f"{sym} already has a position; only the opposite ladder order (same LIVE/SIM mode) can close it"
            closing=True
        elif sym in active_positions: return f"the algo already holds {sym}"
        if not closing:
            n=sum(1 for w in busy if not w.o["closing"])+len(_lad_positions())
            if n>=LAD_MAX: return f"already {n} ladder trades (max_trades = {LAD_MAX} in CONFIG_MCX.ini)"
        if trade_flag:
            if not _getbool("ladder_orders","live_enabled",False):
                return "live ladder orders are off: set [ladder_orders] live_enabled = True and restart"
            if closing and not pos.get("held"):
                net=dhan_net_positions(dhan_session)
                if net is None: return "cannot read Dhan positions"
                sg=1 if pos["side"]=="LONG" else -1
                if net.get(ci.front.scrip_code,0)*sg<=0 or net.get(ci.back.scrip_code,0)*sg>=0:
                    return "Dhan does not show both legs of this position - check Dhan"
            elif _lad_margin_short(sym):
                return _lad_margin_short(sym)
            elif not closing:          # the algo's one-calendar-at-a-time rule does not apply here
                if ci.base.upper() not in _live_symbols(): return "symbol switched off in the LIVE filter"
                if LIVE_CHECK_DHAN_POS and not LAD_ALLOW_HELD:
                    net=dhan_net_positions(dhan_session)
                    if net is None: return "cannot read Dhan positions"
                    if mine & set(net): return "Dhan already holds one of these contracts"
        if not closing and not should_trade(): return "outside trading hours"
        codes=[ci.front.scrip_code,ci.back.scrip_code]
        ticks=[dhan_tick_sizes.get(int(c),0) for c in codes]
        w=synth_orders.Worker(_LiveBroker() if trade_flag else _SimBroker(),
                              lambda i:_leg_book(ci.legs()[i]),_lcfg,
                              log=lambda m:print(f"{ts()} - {m}"))
        live=trade_flag
        def _gate()->Optional[str]:
            """Run just before an order goes out. None = go, "" = wait, text = cancel."""
            if not closing and not should_trade(): return "outside trading hours"
            if not closing and any(x.halted for x in _lad_busy()):
                return "another ladder order is HALTED - check Dhan"
            if live and not closing:
                if ci.base.upper() not in _live_symbols(): return "symbol switched off in the LIVE filter"
                net=dhan_net_positions(dhan_session)
                if net is None: return ""
                if any(c in net for c in codes):
                    if not LAD_ALLOW_HELD: return "Dhan now holds one of these contracts"
                    w.o["held"]=True
                short=_lad_margin_short(sym,w)
                if short: return short
            return None
        err=w.submit(sym,side,limit,codes,max(ticks),live,closing,gap=gap,gate=_gate,trigger=trigger)
        if not err:
            w.o["id"]=_lad["next_id"]; _lad["next_id"]+=1
            done=[x for x in _lad["workers"] if not x.busy][-3:]      # keep a short history on screen
            _lad["workers"]=done+[x for x in _lad["workers"] if x.busy]+[w]
            log_trade(f"LADDER ORDER | {sym} | {side} | limit {limit} | {'LIVE' if trade_flag else 'SIM'}","TRADE")
        return err

    def _ladder_requests():
        """Runs on the main loop, so it can never race an algo or manual entry."""
        if not os.path.exists(_LREQ): return
        try:
            with open(_LREQ) as fh: r=json.load(fh)
            os.remove(_LREQ)
            if time.time()-r.get("ts",0)>5: return          # never act on an old click
            with _lad["lock"]:
                if r["action"]=="PLACE":
                    _lad["error"]=_lad_submit(r["symbol"],r["side"],float(r["limit"]),r.get("gap"),r.get("trigger")) or ""
                elif r["action"]=="CANCEL":
                    for w in _lad_busy():
                        if w.o["id"]==r.get("id"): w.cancel()
                _lad_save()
        except Exception as exc:
            _lad["error"]=f"request error: {exc}"; print(f"{ts()} - ladder request error: {exc}")

    def stop_ladder_order(why:str="engine stopping"):
        """Cancel the resting quotes; where a leg has already filled, finish hedging it."""
        with _lad["lock"]:
            todo=[w for w in _lad_busy() if not w.halted]
            if not todo: return
            print(f"{ts()} - LADDER: {why} - cancelling {len(todo)} working order(s)")
            for w in todo: w.cancel(why)
        end=time.time()+20
        while any(w.busy and not w.halted for w in todo) and time.time()<end:
            _lad_step(); time.sleep(0.1)
        with _lad["lock"]: _lad_save()
        for w in todo:
            if w.busy: print(f"{ts()} - LADDER WARNING: {w.o['symbol']} not resolved - CHECK DHAN ({w.o['oid']})")

    def start_ladder_orders():
        for f in (_LREQ,):
            if os.path.exists(f): os.remove(f)
        try:                                    # positions opened from the ladder survive a restart
            with open(_LPOS) as fh:
                for s,p in json.load(fh).items():
                    if s in valid_symbols:
                        disc_positions[s]=p; _lad["saved"]=sorted(set(_lad.get("saved",[]))|{s})
                        print(f"{ts()} - RESTORED ladder position {s} {p['side']} @ {p['entry_spread']}")
        except FileNotFoundError: pass
        if os.path.exists(_LORD):               # engine died with orders working
            with open(_LORD) as fh: saved=json.load(fh)
            if isinstance(saved,dict): saved=[saved]
            sent=[o for o in saved if o.get("state")!="WAITING" or o.get("oid")]
            for o in saved:
                if o not in sent: print(f"{ts()} - LADDER: armed order for {o.get('symbol')} dropped (nothing was on Dhan)")
            if not sent: os.remove(_LORD)
            else:
                br=_LiveBroker()
                for o in sent: br.cancel(o.get("oid"))
                time.sleep(1.0)
                for o in sent:
                    print(f"{ts()} - LADDER: {o.get('symbol')} was working: { {i:br.status(i) for i in o.get('ids',[])} }")
                raise SystemExit(f"Check Dhan orders and positions for {', '.join(o.get('symbol','?') for o in sent)}, "
                                 f"close any single leg, then delete {_LORD} and start again.")
        def _loop():
            while True:
                try: _lad_step()
                except Exception as exc: print(f"{ts()} - ladder order error: {exc}")
                time.sleep(0.1)
        threading.Thread(target=_loop,daemon=True,name="ladder-orders").start()
        atexit.register(stop_ladder_order)
        for s in ("SIGHUP","SIGTERM"):          # closing the Terminal window must run the cancel too
            if hasattr(signal,s): signal.signal(getattr(signal,s),lambda *_:sys.exit(0))

    # ── Cleanup ───────────────────────────────────────────
    _TEMP_FILES=[OHLC_CACHE_FILE,DASHBOARD_STATE_FILE,DHAN_LOGIN_DATA_FILE,
             SQUAREOFF_SIGNAL_FILE,DISCRETIONARY_FILE,DISC_LEG_FILE,"MCX_LADDER.json"]
    def _cleanup_temp_files():
        for f in _TEMP_FILES:
            if os.path.exists(f):
                try: os.remove(f)
                except: pass
    atexit.register(_cleanup_temp_files)

    _squareoff_requested=[False]

    def _shutdown_cleanup():
        _cleanup_temp_files()
        try: save_positions()        # keeps any position that could not be closed
        except: pass

    def _cleanup_stale_files():
        """Called once at startup — clears day-specific files from previous sessions."""
        today=ist_now().strftime("%Y-%m-%d")
        def _fdate(p):
            try: return datetime.fromtimestamp(os.path.getmtime(p)).strftime("%Y-%m-%d")
            except: return ""
        for fname in [POSITION_FILE, PNL_HISTORY_FILE, PNL_FILE]:
            if os.path.exists(fname) and _fdate(fname)!=today:
                try:
                    if fname.endswith(".json"):
                        with open(fname,"w") as fh:
                            json.dump({} if "POSITION" in fname else [],fh)
                    else: os.remove(fname)
                    print(f"{ts()} - Cleared stale file from previous day: {fname}")
                except Exception as exc:
                    print(f"{ts()} - Could not clear {fname}: {exc}")
        for fname in [OHLC_CACHE_FILE, DASHBOARD_STATE_FILE]:
            if os.path.exists(fname):
                try: os.remove(fname)
                except: pass
    # ── Run ───────────────────────────────────────────────
    _mode_mt=[None]
    def _write_mode(live:bool):
        try:
            with open(MODE_FILE,"w") as fh: json.dump({"live":bool(live)},fh)
            _mode_mt[0]=os.path.getmtime(MODE_FILE)
        except Exception as exc: print(f"{ts()} - mode file write error: {exc}")

    def _apply_mode_file():
        """Dashboard LIVE/SIM toggle. Switching affects NEW entries only; live positions still exit live."""
        global trade_flag
        try: mt=os.path.getmtime(MODE_FILE)
        except OSError: return
        if mt==_mode_mt[0]: return
        _mode_mt[0]=mt
        try:
            with open(MODE_FILE) as fh: want=bool(json.load(fh).get("live"))
        except Exception as exc:
            print(f"{ts()} - mode file read error ({exc}) — keeping {'LIVE' if trade_flag else 'SIM'}"); return
        if want!=trade_flag:
            trade_flag=want
            print(f"\n{ts()} - ===== MODE SWITCHED TO {'LIVE — real orders' if want else 'SIM — simulation only'} =====")
            log_trade(f"MODE switched to {'LIVE' if want else 'SIM'}","MODE")
            if want: _kick_funds(True)

    def _live_startup_check():
        if not trade_flag: return
        print("\n"+"!"*60)
        print(f"  *** LIVE TRADING ON — real orders will be sent to Dhan ***")
        print(f"  LIVE symbols (dashboard filter): {', '.join(sorted(_live_symbols())) or '(none)'}")
        print(f"  lots/leg={lot_multiplier} (cap {LIVE_MAX_LOTS_PER_LEG}) | one-at-a-time={LIVE_ONE_AT_A_TIME} | "
              f"ratio spreads={'ON' if LIVE_ALLOW_RATIO else 'OFF'} | product={DHAN_PRODUCT_TYPE} | qty_mode={DHAN_QTY_MODE}")
        print("!"*60+"\n")
        if lot_multiplier>LIVE_MAX_LOTS_PER_LEG:
            raise SystemExit(f"LIVE GUARD: lot_multiplier={lot_multiplier} exceeds live_guard.max_lots_per_leg="
                             f"{LIVE_MAX_LOTS_PER_LEG}. Fix CONFIG_MCX.ini.")
        net=dhan_net_positions(dhan_session)
        if net is None:
            print(f"{ts()} - WARNING: could not read Dhan positions at startup; entries stay blocked until it works")
            return
        mine={c.scrip_code for cal in universe.values() for c in cal.legs()}
        tracked={c.scrip_code for k,v in active_positions.items() for c in universe[k].legs()} if active_positions else set()
        orphan={c:q for c,q in net.items() if c in mine and c not in tracked}
        if orphan:
            print(f"{ts()} - WARNING: Dhan holds MCX position(s) the engine is not tracking: {orphan}. "
                  f"Engine will NOT trade those contracts until they are flat.")

    def run():
        _cleanup_stale_files()
        if os.path.exists(SQUAREOFF_SIGNAL_FILE): os.remove(SQUAREOFF_SIGNAL_FILE)
        _load_trade_history()
        restore_positions()
        _live_startup_check()
        start_ws()
        start_ladder()
        start_ladder_orders()
        print(f"{ts()} - Waiting 5s for WebSocket quotes...")
        time.sleep(5)
        global last_pnl_update, available_capital, trade_flag
        _write_mode(trade_flag)                 # a restart always starts in the mode set in CONFIG_MCX.ini
        _kick_funds(True)

        _feed_warn_ts=[0.0]
        while True:
            recently_exited.clear()
            _apply_mode_file()
            _ladder_requests()
            _kick_funds()
            refresh_stats()
            refresh_margins()

            if _ws_state["stop"] and time.time()-_feed_warn_ts[0]>60:
                _feed_warn_ts[0]=time.time()
                print(f"{ts()} - WARNING: Dhan live feed is DOWN ({_ws_state['last_err']}) — "
                      f"no new prices; fix and restart the engine")

            if _squareoff_requested[0] or os.path.exists(SQUAREOFF_SIGNAL_FILE):
                print(f"{ts()} - SQUARE OFF ALL — requested from dashboard")
                _squareoff_requested[0]=True
                if os.path.exists(SQUAREOFF_SIGNAL_FILE): os.remove(SQUAREOFF_SIGNAL_FILE)
                exit_all("SQUAREOFF"); break

            if should_exit(): exit_all("EOD"); break

            # ── WS exit queue (zero-latency) ──
            _seen_ex=set()
            while not _ws_exit_q.empty():
                try:
                    _es=_ws_exit_q.get_nowait()
                    if _es not in _seen_ex and _es in active_positions:
                        _seen_ex.add(_es); exit_trade(_es,"TARGET")
                except _queue.Empty: break

            # ── Discretionary signal ──
            if os.path.exists(DISCRETIONARY_FILE):
                try:
                    if os.path.getsize(DISCRETIONARY_FILE)==0: time.sleep(0.05)
                    with open(DISCRETIONARY_FILE) as _fh: _disc=json.load(_fh)
                    os.remove(DISCRETIONARY_FILE)
                    _dsym=str(_disc.get("symbol","")).upper()
                    _dact=str(_disc.get("action","")).upper()
                    _dside=str(_disc.get("side","")).upper()
                    set_order_tag(f"DISC {_dsym} {_dact} {_dside}".strip())
                    if _dsym and _dact=="EXIT" and not ladder_blocks(_dsym,exit_only=True):
                        _dpos=disc_positions.get(_dsym)
                        if _dpos:
                            _ek=EXIT_SPREAD_KEY[_dpos["side"]]
                            _sc=spread_cache.get(_dsym)
                            _leg_type="LONG_EXIT" if _dpos["side"]=="LONG" else "SHORT_EXIT"
                            _dx_abort=False
                            if _sc and trade_flag and dhan_session:
                                _ci=universe[_dsym]
                                _codes=[_ci.front.scrip_code,_ci.back.scrip_code]
                                _ep=_sc[_ek][1]; _bp=SPREAD_STRUCTURE[_leg_type]
                                _exit_legs=[]
                                for _ls,_li in _bp:
                                    _ll=_ci.leg_lots(_li)
                                    _pr=_ep["front"] if _li==0 else _ep["back"]
                                    _oid=dhan_place_order(dhan_session,_codes[_li],_ls,_ll,price=round(_pr,2))
                                    _exp=_ci.legs()[_li].expiry_label
                                    _exit_legs.append({"oid":_oid,"leg_idx":_li,"leg_side":_ls,
                                        "scrip":_codes[_li],"lots":_ll,"price":round(_pr,2),
                                        "status":"placed" if _oid else "failed","expiry":_exp,"traded":0})
                                _e_sp=_sc[_ek][0]; _m=_pos_mult(_dsym,_dpos)
                                _sgn=1 if _dpos["side"]=="LONG" else -1
                                _dpnl=round(fast_pnl(_dpos["entry_spread"],_e_sp,_m,_sgn),2)
                                print(f"{ts()} - DISC EXIT SENT {_dsym} {_dpos['side']} | est PnL @quotes:{_dpnl:,.2f}")
                                log_trade(f"DISC EXIT SENT | {_dsym} | {_dpos['side']} | Entry:{_dpos['entry_spread']:.4f} Exit:{_e_sp:.4f} | PnL:{_dpnl:,.2f}","TRADE")
                                _dpos["exit_legs"]=_exit_legs; _dpos["exiting"]=True
                                _force_dashboard_write()
                                _dlot_lu={l["scrip"]:_DHAN_LOTS.get(l["scrip"],1) for l in _exit_legs}
                                _dx_reject={l["oid"]:0 for l in _exit_legs if l.get("oid")}
                                _dx_done=set(); _dx_failed=set()
                                _dx_abort=any(not l.get("oid") for l in _exit_legs)
                                if _dx_abort:
                                    for _l in _exit_legs:
                                        if _l.get("oid"): dhan_cancel_order(dhan_session,_l["oid"])
                                    time.sleep(0.7)
                                    _fb=dhan_batch_status(dhan_session,[l["oid"] for l in _exit_legs if l.get("oid")],_dlot_lu)
                                    for _l in _exit_legs:
                                        _tq=(_fb.get(_l.get("oid")) or {}).get("traded_qty",0)
                                        if _tq>0: print(f"{ts()} - WARNING: exit leg {_l['leg_side']} {_l['expiry']} filled {_tq} before cancel — CHECK DHAN")
                                    print(f"{ts()} - DISC EXIT ABORTED {_dsym}: Dhan did not accept an exit order — "
                                          f"position kept open, check 'DHAN place ERROR' / MCX_ORDERS.csv and Dhan")
                                    _dpos["exiting"]=False; _dpos["exit_legs"]=[]
                                    _force_dashboard_write()
                                while not _dx_abort and len(_dx_done)+len(_dx_failed)<len(_exit_legs):
                                    _batch=dhan_batch_status(dhan_session,
                                        [l["oid"] for l in _exit_legs if l.get("oid")],_dlot_lu)
                                    for _l in _exit_legs:
                                        _lo=_l.get("oid")
                                        if not _lo or _lo in _dx_done or _lo in _dx_failed: continue
                                        _st2=_batch.get(_lo,{})
                                        _l["status"]=_st2.get("status",_l["status"])
                                        _l["traded"]=_st2.get("traded_qty",0)
                                        _l["lastmod"]=_st2.get("lastmodtime","")
                                        if _st2.get("avg_price"): _l["avg"]=float(_st2["avg_price"])
                                        if _l["status"]=="complete":
                                            _dx_done.add(_lo)
                                        elif _l["status"] in ("rejected","cancelled","error"):
                                            _dx_reject[_lo]=_dx_reject.get(_lo,0)+1
                                            if _dx_reject[_lo]>=3:
                                                print(f"{ts()} - DISC EXIT LEG ESCALATE MARKET scrip={_l['scrip']}")
                                                _moid=dhan_place_order(dhan_session,_l["scrip"],_l["leg_side"],_l["lots"],price=0.0)
                                                if _moid: _l["oid"]=_moid; _dx_reject[_moid]=0; del _dx_reject[_lo]
                                            else:
                                                _npx=_exec_price_for_leg(_dsym,_l["leg_idx"],_l["leg_side"])
                                                _noid=dhan_place_order(dhan_session,_l["scrip"],_l["leg_side"],_l["lots"],
                                                    price=round(_npx,2) if _npx>0 else 0.0)
                                                if _noid: _l["oid"]=_noid; _dx_reject[_noid]=0; del _dx_reject[_lo]
                                        else:
                                            _dx_reject[_lo]=0
                                            _npx=_exec_price_for_leg(_dsym,_l["leg_idx"],_l["leg_side"])
                                            if _npx>0 and abs(_npx-_l["price"])>0.01:
                                                dhan_modify_order(dhan_session,_lo,_npx,_l["lots"],_l.get("lastmod",""))
                                                _l["price"]=_npx
                                    _disc_dashboard_write(); time.sleep(FILL_POLL_INTERVAL)
                                if not _dx_abort:
                                    print(f"{ts()} - DISC EXIT COMPLETE {_dsym} — all legs flat")
                                    _xp=dict(_ep); _src="quote"
                                    _av={l["leg_idx"]:l.get("avg") for l in _exit_legs if l.get("avg")}
                                    if _av.get(0) and _av.get(1):
                                        _xp={"front":_av[0],"back":_av[1]}; _src="fill"
                                    _r=_record_trade(_dsym,_dpos,fast_spread(_xp["front"],_xp["back"]),_xp,"MANUAL",
                                                     "DISC-LIVE","OK" if not _dx_failed else "LEG_FAILED",
                                                     [l["oid"] for l in _exit_legs if l.get("oid")],_src)
                                    available_capital+=_r["Total PnL"]
                            else:
                                _xp=dict(_sc[_ek][1]) if _sc else dict(_dpos.get("entry_prices") or {})
                                _e_sp=_sc[_ek][0] if _sc else _dpos["entry_spread"]
                                _r=_record_trade(_dsym,_dpos,_e_sp,_xp,"MANUAL",
                                                 "DISC-LIVE" if _dpos.get("legs") else "DISC-SIM")
                                available_capital+=_r["Total PnL"]
                                print(f"{ts()} - DISC EXIT {_r['Mode']} {_dsym} {_dpos['side']} | PnL:{_r['Total PnL']:,.2f}")
                            if not _dx_abort:      # aborted exit = position still open at Dhan, keep tracking it
                                del disc_positions[_dsym]
                            _force_dashboard_write()
                        elif _dsym in active_positions:
                            exit_trade(_dsym,"MANUAL",force=True)
                    elif _dsym and _dact=="ENTER" and _dside in ("LONG","SHORT"):
                        if _dsym not in disc_positions and _dsym not in active_positions and not ladder_blocks(_dsym):
                            _sc=spread_cache.get(_dsym)
                            if _sc:
                                _sp,_ep,_=_sc[_dside]; _ci=universe[_dsym]; _m=_ci.pnl_mult
                                _mean=stats_cache.get(_dsym,{}).get("mean",_sp)
                                _sgn=1 if _dside=="LONG" else -1
                                _target_pnl=round(_sgn*(_mean-_sp)*_m,2)
                                _entry_legs=[]
                                if trade_flag and dhan_session:
                                    _codes=[_ci.front.scrip_code,_ci.back.scrip_code]
                                    _bp=SPREAD_STRUCTURE["LONG_ENTRY" if _dside=="LONG" else "SHORT_ENTRY"]
                                    for _ls,_li in _bp:
                                        _ll=_ci.leg_lots(_li)
                                        _pr=_ep["front"] if _li==0 else _ep["back"]
                                        _oid=dhan_place_order(dhan_session,_codes[_li],_ls,_ll,price=round(_pr,2))
                                        _exp=_ci.legs()[_li].expiry_label
                                        _entry_legs.append({"oid":_oid,"leg_idx":_li,"leg_side":_ls,
                                            "scrip":_codes[_li],"lots":_ll,"price":round(_pr,2),
                                            "status":"placed" if _oid else "failed","expiry":_exp,"traded":0})
                                disc_positions[_dsym]={"side":_dside,"entry_spread":round(_sp,4),
                                    "entry_prices":_ep,"entry_time":ist_ts(),"lot":lot_multiplier,
                                    "pnl_mult":_m,"mean":_mean,"leg_lots":[_ci.leg_lots(0),_ci.leg_lots(1)],
                                    "target_pnl":_target_pnl,"live_pnl":0.0,
                                    "exit_spread":round(_sp,4),"market_spread":round(_sp,4),
                                    "live_front":_ep["front"],"live_back":_ep["back"],
                                    "legs":_entry_legs,"exiting":False}
                                print(f"{ts()} - DISC ENTER {_dsym} {_dside} | Spread:{_sp:.4f} Mean:{_mean:.4f} Target:{_target_pnl:,.0f}")
                                log_trade(f"DISC ENTRY | {_dsym} | {_dside} | Spread:{_sp:.4f} Mean:{_mean:.4f} Target:{_target_pnl:,.0f}","TRADE")
                                _force_dashboard_write()
                                if trade_flag and dhan_session and _entry_legs:
                                    _dlot_lu2={l["scrip"]:_DHAN_LOTS.get(l["scrip"],1) for l in _entry_legs}
                                    _en_reject={l["oid"]:0 for l in _entry_legs if l.get("oid")}
                                    _en_done=set(); _en_failed=set(); _en_filled=[]
                                    _en_nooid=[l for l in _entry_legs if not l.get("oid")]
                                    if _en_nooid:
                                        # Dhan refused to take an order (see 'DHAN place ERROR' above / MCX_ORDERS.csv PLACE_FAIL).
                                        # Cancel whatever was accepted, unwind anything that filled, drop the position.
                                        _pl=[l for l in _entry_legs if l.get("oid")]
                                        for _l in _pl: dhan_cancel_order(dhan_session,_l["oid"])
                                        time.sleep(0.7)
                                        _fb=dhan_batch_status(dhan_session,[l["oid"] for l in _pl],_dlot_lu2) if _pl else {}
                                        for _l in _pl:
                                            _tq=(_fb.get(_l["oid"]) or {}).get("traded_qty",0)
                                            if _tq>0: _en_filled.append((_l["leg_side"],_l["leg_idx"],_l["scrip"],_tq))
                                        print(f"{ts()} - DISC ENTRY ABORTED {_dsym} {_dside}: Dhan did not accept "
                                              f"{len(_en_nooid)} leg order(s) — nothing left open")
                                    while not _en_nooid and len(_en_done)+len(_en_failed)<len(_entry_legs):
                                        _batch=dhan_batch_status(dhan_session,
                                            [l["oid"] for l in _entry_legs if l.get("oid")],_dlot_lu2)
                                        for _l in _entry_legs:
                                            _lo=_l.get("oid")
                                            if not _lo or _lo in _en_done or _lo in _en_failed: continue
                                            _st2=_batch.get(_lo,{})
                                            _l["status"]=_st2.get("status",_l["status"])
                                            _l["traded"]=_st2.get("traded_qty",0)
                                            _l["lastmod"]=_st2.get("lastmodtime","")
                                            if _st2.get("avg_price"): _l["avg"]=float(_st2["avg_price"])
                                            if _l["status"]=="complete":
                                                _en_done.add(_lo)
                                                _en_filled.append((_l["leg_side"],_l["leg_idx"],_l["scrip"],_l["traded"] or _l["lots"]))
                                            elif _l["status"] in ("rejected","cancelled","error"):
                                                _en_reject[_lo]=_en_reject.get(_lo,0)+1
                                                if _en_reject[_lo]>=3:
                                                    print(f"{ts()} - DISC ENTRY LEG ESCALATE MARKET scrip={_l['scrip']}")
                                                    _moid=dhan_place_order(dhan_session,_l["scrip"],_l["leg_side"],_l["lots"],price=0.0)
                                                    if _moid: _l["oid"]=_moid; _en_reject[_moid]=0; del _en_reject[_lo]
                                                    else: _en_failed.add(_lo)
                                                else:
                                                    _npx=_exec_price_for_leg(_dsym,_l["leg_idx"],_l["leg_side"])
                                                    _noid=dhan_place_order(dhan_session,_l["scrip"],_l["leg_side"],_l["lots"],
                                                        price=round(_npx,2) if _npx>0 else 0.0)
                                                    if _noid: _l["oid"]=_noid; _en_reject[_noid]=0; del _en_reject[_lo]
                                                    else: _en_failed.add(_lo)
                                            else:
                                                _en_reject[_lo]=0
                                                _npx=_exec_price_for_leg(_dsym,_l["leg_idx"],_l["leg_side"])
                                                if _npx>0 and abs(_npx-_l["price"])>0.01:
                                                    dhan_modify_order(dhan_session,_lo,_npx,_l["lots"],_l.get("lastmod",""))
                                                    _l["price"]=_npx
                                        _disc_dashboard_write(); time.sleep(FILL_POLL_INTERVAL)
                                    if _en_failed or _en_nooid:
                                        print(f"{ts()} - DISC ENTRY LEGS FAILED — unwinding")
                                        _unwind_legs(dhan_session,_en_filled,context=f"disc-entry {_dsym}")
                                        del disc_positions[_dsym]; _force_dashboard_write()
                                    else:
                                        print(f"{ts()} - DISC ENTRY COMPLETE {_dsym} — all legs filled")
                                        _dp=disc_positions[_dsym]
                                        _dp["entry_order_ids"]=[l["oid"] for l in _entry_legs if l.get("oid")]
                                        _av={l["leg_idx"]:l.get("avg") for l in _entry_legs if l.get("avg")}
                                        if _av.get(0) and _av.get(1):     # real fills from Dhan
                                            _dp["entry_prices"]={"front":_av[0],"back":_av[1]}
                                            _dp["entry_spread"]=round(fast_spread(_av[0],_av[1]),4)
                                            _dp["price_source"]="fill"
                                        _disc_dashboard_write()
                except Exception as _e: print(f"{ts()} - Disc signal error: {_e}")

            # ── Disc leg modify/cancel ──
            if os.path.exists(DISC_LEG_FILE):
                try:
                    if os.path.getsize(DISC_LEG_FILE)==0: time.sleep(0.05)
                    with open(DISC_LEG_FILE) as _fh: _dl=json.load(_fh)
                    os.remove(DISC_LEG_FILE)
                    _dlsym=str(_dl.get("symbol","")).upper()
                    _dloid=str(_dl.get("oid",""))
                    _dlact=str(_dl.get("action","")).upper()
                    _dlpx =float(_dl.get("price",0) or 0)
                    _dpos2=disc_positions.get(_dlsym)
                    if _dpos2 and trade_flag and dhan_session:
                        for _l in (_dpos2.get("legs",[]) + _dpos2.get("exit_legs",[])):
                            if str(_l.get("oid",""))==_dloid:
                                if _dlact=="CANCEL":
                                    ok=dhan_cancel_order(dhan_session,_dloid)
                                    _l["status"]="cancelled" if ok else _l["status"]
                                    print(f"{ts()} - DISC LEG CANCEL {_dloid}: {'OK' if ok else 'FAIL'}")
                                elif _dlact=="MODIFY" and _dlpx>0:
                                    ok=dhan_modify_order(dhan_session,_dloid,_dlpx,_l["lots"],_l.get("lastmod",""))
                                    if ok: _l["price"]=_dlpx
                                    print(f"{ts()} - DISC LEG MODIFY {_dloid} → {_dlpx}: {'OK' if ok else 'FAIL'}")
                                break
                        _force_dashboard_write()
                except Exception as _e: print(f"{ts()} - Disc leg error: {_e}")

            # ── Fallback exit check (WS reconnect safety net) ──
            for symbol in list(active_positions.keys()):
                sp_data=spread_cache.get(symbol)
                if not sp_data: continue
                tr=active_positions[symbol]; ek=EXIT_SPREAD_KEY[tr["side"]]
                sp_live,_,_=sp_data[ek]

                # ─── PROMOTION LOGIC (SIM → LIVE) ───
                if trade_flag and MIN_TRADE_PNL>0 and dhan_session and not tr.get("is_live", False):
                    sp_curr,_,_=sp_data[tr["side"]]
                    m_p=_pos_mult(symbol,tr)
                    if m_p>0:
                        sgn_p=1 if tr["side"]=="LONG" else -1
                        curr_pnl=sgn_p*(tr["mean"]-sp_curr)*m_p
                        if curr_pnl>=MIN_TRADE_PNL and not ladder_blocks(symbol) and _live_guard(symbol,tr["side"]):
                            print(f"{ts()} - [PROMOTING] {symbol} PnL ₹{curr_pnl:,.0f} >= threshold. Executing LIVE.")
                            lt_p="LONG_ENTRY" if tr["side"]=="LONG" else "SHORT_ENTRY"
                            if execute_dhan_legs(dhan_session,symbol,lt_p):
                                tr["is_live"]=True
                                _ex=last_exec.get(symbol) or {}; _f=_ex.get("fills") or {}
                                tr["entry_order_ids"]=_ex.get("order_ids",[])
                                tr["promoted_from_sim"]={"entry_spread":tr["entry_spread"],"entry_time":tr["entry_time"]}
                                tr["entry_time"]=ist_ts()       # live trade starts now
                                if _f.get(0) and _f.get(1):
                                    tr["entry_prices"]={"front":_f[0],"back":_f[1]}
                                    tr["entry_spread"]=fast_spread(_f[0],_f[1]); tr["price_source"]="fill"
                                else:
                                    _sp_now,_ep_now,_=sp_data[tr["side"]]
                                    tr["entry_prices"]=dict(_ep_now); tr["entry_spread"]=_sp_now; tr["price_source"]="quote"
                                save_positions()
                                log_trade(f"PROMOTED | {symbol} | {tr['side']} | PnL ₹{curr_pnl:.0f}","TRADE")

                if tr["side"]=="LONG"  and sp_live>=tr["mean"]: exit_trade(symbol,"TARGET")
                elif tr["side"]=="SHORT" and sp_live<=tr["mean"]: exit_trade(symbol,"TARGET")

            # ── Entry: drain WS signal queue ──
            if should_trade() and _stats_are_fresh():
                _seen_en=set()
                while not _ws_entry_q.empty():
                    try: _esym,_eside=_ws_entry_q.get_nowait()
                    except _queue.Empty: break
                    if _esym in _seen_en: continue
                    _seen_en.add(_esym)
                    if _esym in active_positions or _esym in blocked_symbols: continue
                    if _esym in recently_exited or should_exit(): break
                    _st=stats_cache.get(_esym)
                    if not _st or not _margin_available(_esym,_eside): continue
                    enter(_esym,_eside,_st)

            write_dashboard_state()

            if time.time()-last_pnl_update>PNL_UPDATE_SEC:
                t=threading.Thread(target=_write_excel_bg,daemon=True)
                t.start(); _pnl_thread[0]=t; last_pnl_update=time.time()

            if CHECK_INTERVAL>0: time.sleep(CHECK_INTERVAL)

    run()
    stop_ws()
    update_live_pnl_excel()
    flush_log_now()
    print(f"MCX FINAL CAPITAL: {available_capital:,.2f}")
    if trade_flag:
        log_trade(f"MCX Engine shutdown | Final Capital: {available_capital:,.2f}","SHUTDOWN")
    if _squareoff_requested[0]: _shutdown_cleanup()


if __name__ == "__main__":
    main()
