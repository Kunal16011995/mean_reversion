============================================================
  MCX SPREAD ENGINE  —  Folder Setup Guide
============================================================

STRATEGY: 2-leg calendar spreads, 3 per symbol
  SYMBOL_NM = Near − Mid,  SYMBOL_MF = Mid − Far,  SYMBOL_NF = Near − Far
  LONG = BUY front / SELL back,  SHORT = SELL front / BUY back (1 lot each × lot_multiplier)

TRADED SYMBOLS + P&L: CONFIG_MCX.ini [pnl_per_rupee]
  GOLD 100, GOLDM 10, GOLDTEN 1, GOLDGUINEA 1, GOLDPETAL 1,
  SILVER 30, SILVERM 5, SILVERMIC 1, SILVER100 10,
  NICKEL 250
  ₹ P&L = (exit spread − entry spread) × value × lot_multiplier   (sign flipped for SHORT)
  Only symbols listed there are traded. Edit the value if MCX changes a contract spec.

RATIO SPREADS: CONFIG_MCX.ini [ratio_spreads]
  SILVER/SILVERM = 1:6   → ids SILVER_SILVERM_NN / _MM / _FF  (BUY/SELL 1 SILVER vs 6 SILVERM)
  GOLD/GOLDM     = 1:10  → ids GOLD_GOLDM_NN / _MM / _FF      (1 GOLD vs 10 GOLDM)
  NN = nearest BIG vs nearest SMALL, MM = 2nd vs 2nd, FF = 3rd vs 3rd. Spread = BIG − SMALL.
  Leg lots = ratio × lot_multiplier.  ₹ P&L = spread move × BIG ₹/₹1 × r1 × lot_multiplier.

MARGIN: every spread shows its required margin (Margin ₹ column, Positions tab, top bar
  "Margin Used"). Source = Dhan /margincalculator/multi for both legs together (includes
  spread benefit). Hover shows the legs-separately total and the benefit. If the multi call
  fails it falls back to the sum of single-leg margins ("legs"), then to a 10% estimate ("est").
  Refreshed every [data] margin_refresh_sec (300 s), and immediately whenever the open book changes.

  HEDGE BENEFIT: MCX charges less when positions offset each other (calendars, GOLD vs GOLDM,
  SILVER vs SILVERM, two spreads sharing a contract). So the engine also:
   • nets the legs of ALL open positions (algo + discretionary) and asks Dhan's multi-calc for
     the book's margin → top bar "Margin Used" is this hedged number; hover shows the
     stand-alone total and the hedge benefit.
   • works out, for every spread, the EXTRA margin to add it LONG / SHORT to the current book
     (small "L +₹… · S +₹…" line under Margin ₹). A trade that hedges the book shows a small,
     zero or negative number (it frees margin).
   • capital check before an entry = extra margin for that side vs capital − hedged margin in use.
  Only positions the engine tracks are counted (not other positions in your Dhan account).

TRADE LOG (permanent, never auto-deleted — CLEAN scripts leave it alone):
  TRADES/MCX_TRADES.csv  one row per CLOSED trade: algo + discretionary, SIM + LIVE.
                         Mode (LIVE / SIM / DISC-LIVE / DISC-SIM), exit reason
                         (TARGET / EOD / SQUAREOFF / MANUAL), contracts, lots, entry/exit
                         spread + leg prices, ₹/pt, leg P&L, total P&L, holding minutes,
                         Dhan order ids. LIVE trades use Dhan's average fill prices
                         ("Price Source" = fill); SIM uses quotes.
  TRADES/MCX_ORDERS.csv  every Dhan order event: PLACE / PLACE_FAIL / MODIFY / CANCEL /
                         FINAL (TRADED, REJECTED, CANCELLED with filled qty + avg price + reason).
  Dashboard: Day P&L tab → download today's / all / date-range trades and orders as CSV;
             Positions tab → open positions CSV.
  EOD and square-off exits are forced (never deferred); any position that still can't be
  closed stays in MCX_POSITION.json and is reported, instead of being wiped.

On Mac, first time only: right-click RUN_MCX.command > Open (Gatekeeper), or run
  chmod +x RUN_MCX.command CLEAN_MCX.command

FOLDER CONTENTS (place ALL these files in one folder):
-------------------------------------------------------

  mcx_spread_dhan.py        MCX engine (Dhan only: contracts, live feed, history, orders)
  CONFIG_MCX.ini            Settings — edit this, not the .py file
  dashboard.py              Web dashboard server (shared with NSE version)
  dashboard.html            Dashboard frontend (shared with NSE version)
  requirements.txt          Python packages list
  RUN_MCX.command           Mac: double-click to start  (Windows: RUN_MCX.bat)
  CLEAN_MCX.command         Mac: double-click to reset   (Windows: CLEAN_MCX.bat)

FILES YOU MUST ADD (copy from your credentials):
-------------------------------------------------

  DHAN_CREDS.json           Your Dhan credentials (see DHAN_CREDS.example.json)
                            This is the ONLY credential file — Fyers is no longer used.

  Format of DHAN_CREDS.json (token OR pin+totp_key; give both for auto-refresh):
  {
    "client_id":    "YOUR_DHAN_CLIENT_ID",
    "access_token": "24h token from web.dhan.co > DhanHQ Trading APIs",
    "pin":          "your 6-digit Dhan PIN",
    "totp_key":     "base32 secret shown when you enable TOTP on Dhan"
  }
  If access_token is missing/expired and pin+totp_key are present, the engine
  generates a fresh 24h token at startup automatically.

DHAN SETUP CHECKLIST (do before trade_flag = True):
---------------------------------------------------
  0. Dhan DATA APIs active on your account — needed for the live price feed and
     5-min history, even in SIM mode. Without it the feed disconnects with
     "Data APIs not subscribed" (code 806) and the engine warns every minute.
  1. Dhan Trading APIs enabled on your account (web.dhan.co > Profile > DhanHQ Trading APIs)
  2. STATIC IP whitelisted for order placement/modify/cancel (SEBI rule). Orders are
     rejected from non-whitelisted IPs. Set it on web.dhan.co (can be changed once / 7 days).
     Read-only calls (order book, fund limit) do not need it.
  3. MCX segment activated on your Dhan account.
  4. [dhan] qty_mode in CONFIG_MCX.ini: Dhan docs do not say whether MCX 'quantity' is
     LOTS or UNITS. Default LOTS fails safe (a wrong setting is rejected, not oversized).
     Test ONE lot of a mini contract (e.g. GOLDM) with LIMIT far from market, check the
     order book quantity on Dhan, then cancel.
  5. [dhan] product_type: MARGIN (carry) or INTRADAY.

FIRST RUN:
----------
1. Edit CONFIG_MCX.ini — [pnl_per_rupee] symbols, lot_multiplier, trade_flag
2. Copy your credential files into the folder
3. Double-click RUN_MCX.command (Mac) or RUN_MCX.bat (Windows)
4. Dashboard opens at http://localhost:5000

EVERY MORNING (fresh session):
-------------------------------
1. Run CLEAN_MCX.command (Mac) / CLEAN_MCX.bat to remove previous day's runtime files
2. Dhan token auto-refreshes if pin + totp_key are in DHAN_CREDS.json; otherwise paste a new one.
3. Expiries roll automatically from the Dhan instrument master — nothing to edit.
4. Run RUN_MCX.command (Mac) / RUN_MCX.bat

IMPORTANT — LOTS vs UNITS:
---------------------------
The engine always thinks in LOTS internally (1, 2, 3 ...). What is sent to Dhan
depends on qty_mode in [dhan]:
  - LOTS : quantity = number of lots
  - UNITS: quantity = lots x lot size
  - 1 lot GOLD     = 1 kg
  - 1 lot SILVER   = 30 kg
  - 1 lot CRUDEOIL = 100 barrels
  - 1 lot NATGAS   = 1250 mmBtu
The engine reads lot sizes and tick sizes from Dhan's instrument master (LOT_SIZE,
TICK_SIZE) and converts order book quantities back to lots. Prices are rounded to the tick.
No manual lot size file needed.

FILES CREATED AT RUNTIME (auto-cleaned on exit):
-------------------------------------------------
  MCX_OHLC_CACHE.json         Historical OHLC data cache
  MCX_DASHBOARD_STATE.json    Live state for dashboard
  MCX_Clients_Login_Data.json Dhan session token
  MCX_SQUAREOFF.signal        Squareoff trigger signal
  LOGS/                       Audit trail (never auto-deleted)

FILES KEPT AFTER EXIT:
----------------------
  MCX_POSITION.json           Open positions (empty {} after clean exit)
  MCX_TRADE_HISTORY.json      Closed trades for the day
  MCX_LIVE_PNL.xlsx           Day's P&L spreadsheet

IF MCX_STUCK_POSITIONS.json EXISTS:
------------------------------------
This means a leg failed to unwind. Do NOT run the engine until you:
1. Check your broker platform and manually close the stuck leg
2. Delete MCX_STUCK_POSITIONS.json
Then restart the engine.

RUNNING NSE AND MCX SIMULTANEOUSLY:
-------------------------------------
Both engines can run in parallel. They use different:
- State files (MCX_ prefix vs no prefix)
- Dashboard endpoints (/api/mcx/state vs /api/state)
Both share the same dashboard.py and dashboard.html.
Start NSE with RUN.bat and MCX with RUN_MCX.bat.
Both show on http://localhost:5000 (same dashboard, different tabs needed).

============================================================
LIVE MODE NOTES (added Dec 2026)
============================================================
CONFIG_MCX.ini: trade_flag = True  -> real orders. Set False for SIM.
[live_guard]: one calendar at a time, max 1 lot per leg, ratio spreads OFF,
  entry skipped if Dhan already holds either contract (or positions unreadable).
Execution panel prints each leg's bid/ask, execution price and spread-if-executed.
Copy your own DHAN_CREDS.json into this folder (not included).
Test qty_mode with ONE lot of a mini contract before trusting the full book.

LIVE SYMBOL FILTER (dashboard > Live Spreads tab, top row "LIVE trade symbols")
  Click a symbol to switch it live / off (confirmation asked when switching on).
  Saved in MCX_LIVE_FILTER.json, read by the engine within a tick - no restart needed.
  Until you click, defaults to: GOLDTEN, GOLDGUINEA, SILVER100, SILVERM, SILVERMIC.
  Switching a symbol off stops NEW entries only; an open position still exits normally.

LIVE / SIM TOGGLE + REAL BALANCE
  Top-right badge (LIVE ⇄ / SIM ⇄) is a button: click to switch mode (confirmation asked). No restart.
  Switching affects NEW entries only; a live position always exits with real orders.
  A restart always starts in the mode set by trade_flag in CONFIG_MCX.ini.
  CAPITAL in the top bar = your real Dhan available balance (refreshed every 20 s; hover for details).
  In LIVE mode the capital check uses that balance; SIM mode uses start_capital.

LEG QUOTES (Spread Chart tab > Discretionary panel)
  Shows each leg's best bid, ask and the lots queued at each, plus which side a LONG / SHORT entry would hit.
  Red = fewer lots queued than you need. Quantity unit comes from [dhan] depth_qty_unit (LOTS default;
  set UNITS if Dhan's feed sends units - then it is divided by lot size). Check once against the Dhan app.

SYNTHETIC CALENDAR LADDER (dashboard > Synthetic Ladder tab)
  20-level depth (depth20.py, [ladder_orders] depth_20) is used per contract when Dhan sends it,
  else 5 levels; each leg table says which. Order logic still uses the 5-level live feed.
  Built from the 5-level depth of each leg. Spread = front - back.
  ASK (you buy)  = lift front asks, hit back bids.  BID (you sell) = hit front bids, lift back asks.
  Each resting lot is counted once. Limit orders: see below.
  It is NOT an exchange spread order: the two legs fill separately.
  Quantity unit follows [dhan] depth_qty_unit. New file synth_ladder.py must stay in the folder.

SEVERAL LADDER ORDERS AT ONCE
  Up to [ladder_orders] max_trades (3) orders and positions together, 1 lot each.
  No two may share a contract (GOLDTEN_NM and GOLDTEN_MF share one), because Dhan
  would net them. The algo still keeps its own one-calendar-at-a-time rule.

CONTRACTS ALREADY HELD AT DHAN
  [ladder_orders] allow_held_contracts = True lets the ladder trade them. Dhan nets the
  new legs with what you hold. For such a trade the exit does not check Dhan first, so
  do not press it if you have already closed those legs in the Dhan app.

LADDER MARGIN
  From Dhan's margin calculator API (/margincalculator and /margincalculator/multi).
  Hedge benefit = the two legs separately minus both together.
  A LIVE opening order is refused if Dhan's available balance is below the larger of one
  single leg and the hedged spread, because one leg fills alone first.

LADDER TRIGGER ORDERS (Level / goes above|below / LONG|SHORT)
  Nothing is sent until the calendar ASK (LONG) or BID (SHORT) crosses the level and stays
  there trigger_hold seconds. Then the legs are traded at the spread seen at that moment,
  with the same hedge cap and unwind as limit orders. If it cannot fill, it rests at that price.
  Armed triggers are lost when the engine stops. They are not guaranteed stop-losses.

LADDER LIMIT ORDERS (click a ladder row for the price, then BUY 1 / SELL 1)
  1 lot per leg, calendars only. New files: synth_orders.py.
  WITHIN (activation distance, default 5): BUY is sent to Dhan only when calendar ask <= price + gap; SELL only when calendar
  bid >= price - gap. It is pulled again if the market moves further away (that distance + 25%, at least
  2 ticks). Blank = send at once. 0 = only when the market reaches your price.
  The engine rests a limit on the wider leg, re-prices it, and hedges the other leg when it fills.
  Hedge may be up to [ladder_orders] hedge_cap_ticks worse than your price; beyond that the
  first leg is closed at MARKET (small loss).
  LIVE needs [ladder_orders] live_enabled = True, and the symbol switched on in the LIVE filter.
  Exit: place the opposite order on the same spread. Ladder positions are NOT closed by the
  algo, at EOD or by SQUARE OFF ALL. They are saved in MCX_LADDER_POSITIONS.json.
  If the order shows HALTED: check Dhan orders + positions, fix, then delete
  MCX_LADDER_ORDER.json and MCX_STUCK_POSITIONS.json and restart.
  Keep the Mac awake while an order is working.

