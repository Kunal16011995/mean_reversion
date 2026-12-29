"""
Limit orders on the synthetic calendar, worked by quoting one leg (autospreader style).

  0. With a GAP set, nothing is sent until the calendar comes within gap of your price
     (BUY: synthetic ask <= limit + gap;  SELL: synthetic bid >= limit - gap),
     and the order is pulled again if the market moves away.

  1. Rest a LIMIT order on the less liquid leg at: other leg's touch price +/- your spread limit.
  2. Re-price it when the other leg moves.
  3. The moment it fills, send the other leg as a LIMIT no worse than your price by hedge_cap_ticks.
  4. If that hedge does not fill within hedge_timeout, cancel it and close the first leg at MARKET.

Each Worker runs one order, 1 lot per leg.  An order status that cannot be read is never guessed:
the worker HALTS and asks you to check Dhan.

Broker interface (LIVE or SIM):
  place(code, side, price) -> (order_id | None, known)   price 0 = MARKET; known=False: may exist
  modify(order_id, price) -> bool        cancel(order_id) -> bool
  status(order_id) -> None if unreadable, else {"state": open|complete|rejected|cancelled,
                                                "filled": lots, "avg": price, "msg": str}
  calls_last_hour() -> int
"""
import math, time

FINAL_BAD = ("rejected", "cancelled")
MAX_MODS = 24            # Dhan allows 25 per order
EPS = 1e-9


def _tick_round(px, tick, side):
    """Round in the direction that keeps the spread limit: BUY down, SELL up."""
    n = px / tick
    n = math.floor(n + 1e-6) if side == "BUY" else math.ceil(n - 1e-6)
    return round(n * tick, 2)


class Worker:
    def __init__(self, broker, book, cfg, clock=time.time, log=print):
        """book(leg_index) -> {"bid","ask","bq","aq","age","feed_ok"}  (0 = front, 1 = back)."""
        self.br, self.book, self.cfg, self.clock, self.log = broker, book, cfg, clock, log
        self.o = None

    # ── public ─────────────────────────────────────────────
    @property
    def busy(self):
        return bool(self.o) and self.o["state"] not in ("DONE", "CANCELLED", "FAILED")

    @property
    def halted(self):
        return bool(self.o) and self.o["state"] == "HALTED"

    def submit(self, symbol, side, limit, codes, tick, live, closing=False, gap=None, gate=None, trigger=None):
        """side LONG = buy the spread (buy front, sell back); SHORT = sell it."""
        if self.busy: return "an order is already working (or halted)"
        if side not in ("LONG", "SHORT"): return "side must be LONG or SHORT"
        if tick <= 0: return "tick size unknown"
        if gap is not None and gap < 0: return "gap cannot be negative"
        self.gate = gate
        q = [self.book(0), self.book(1)]
        if not all(x["bid"] > 0 and x["ask"] > 0 for x in q): return "both legs need a bid and an ask"
        width = [x["ask"] - x["bid"] for x in q]
        depth = [x["bq"] + x["aq"] for x in q]
        quote = max((0, 1), key=lambda i: (width[i], -depth[i]))     # wider / thinner leg
        sides = ["BUY", "SELL"] if side == "LONG" else ["SELL", "BUY"]
        self.o = {"symbol": symbol, "side": side, "limit": float(limit), "codes": list(codes),
                  "tick": tick, "live": live, "closing": closing, "gap": gap, "quote_leg": quote, "leg_sides": sides,
                  "state": "WAITING", "msg": "", "oid": None, "price": 0.0, "mods": 0,
                  "last_send": 0.0, "last_poll": 0.0, "unknown": 0, "fills": {}, "ids": [],
                  "after_cancel": "WAITING", "since": 0.0, "tries": 0, "created": self.clock()}
        if trigger:            # no order at all until the calendar trades through the level
            if trigger not in ("ABOVE", "BELOW"): self.o = None; return "trigger must be ABOVE or BELOW"
            px, _ = self.market()
            name = "ask" if side == "LONG" else "bid"
            if px is None: self.o = None; return f"no spread {name} right now"
            if self._crossed(px, float(limit), trigger):
                self.o = None
                return f"spread {name} is {px}, already {trigger.lower()} {limit:g}: it would trade at once"
            self.o.update(trigger=trigger, level=float(limit), fired=False, gap=None, seen=None,
                          msg=f"no trade until spread {name} goes {trigger.lower()} {limit:g}")
        return None

    def cancel(self, why="cancelled by you"):
        o = self.o
        if not self.busy: return
        if o["state"] == "WAITING": self._end("CANCELLED", why)
        elif o["state"] == "QUOTING": self._cancel_quote("CANCELLED", why)
        elif o["state"] == "CANCELLING": o["after_cancel"], o["msg"] = "CANCELLED", why
        # HEDGING / UNWINDING: a leg is already filled - finish the job

    def step(self):
        if not self.busy or self.halted: return
        getattr(self, "_" + self.o["state"].lower())()

    # ── helpers ────────────────────────────────────────────
    def _end(self, state, msg):
        self.o.update(state=state, msg=msg)
        self.log(f"LADDER {self.o['symbol']} {self.o['side']} {state}: {msg}")

    def _halt(self, msg):
        self._end("HALTED", msg + " - CHECK ORDERS AND POSITIONS ON DHAN")

    def _status(self, every=0.4):
        o, now = self.o, self.clock()
        if now - o["last_poll"] < every: return None
        o["last_poll"] = now
        st = self.br.status(o["oid"])
        if st is None:
            o["unknown"] += 1
            if o["unknown"] >= 20:
                self.br.cancel(o["oid"])
                self._halt(f"cannot read status of order {o['oid']}")
            return None
        o["unknown"] = 0
        return st

    def _send(self, leg, side, price):
        """Place an order. Returns order id, None if Dhan refused it; halts if unsure."""
        oid, known = self.br.place(self.o["codes"][leg], side, price)
        if oid:
            self.o["ids"].append(oid)
            self.o.update(oid=oid, unknown=0, last_poll=0.0, since=self.clock())
            return oid
        if not known: self._halt(f"do not know whether the {side} order reached Dhan")
        return None

    def _target(self):
        """(quote price that gives exactly the limit, None) or (None, reason not to quote)."""
        o = self.o
        ql = o["quote_leg"]; hl = 1 - ql
        h, q = self.book(hl), self.book(ql)
        hedge_side = o["leg_sides"][hl]
        px = h["bid"] if hedge_side == "SELL" else h["ask"]
        qty = h["bq"] if hedge_side == "SELL" else h["aq"]
        if not (h["feed_ok"] and q["feed_ok"]): return None, "price feed not live"
        if px <= 0 or qty < 1: return None, "no quantity on the hedge leg"
        if h["age"] is None or h["age"] > self.cfg["max_hedge_age"]: return None, "hedge leg quote is stale"
        raw = px + o["limit"] if ql == 0 else px - o["limit"]     # spread = front - back
        return _tick_round(raw, o["tick"], o["leg_sides"][ql]), None

    def market(self):
        """(calendar price you would trade against now, its distance from your limit) or (None, None)."""
        o = self.o
        f, b = self.book(0), self.book(1)
        if o["side"] == "LONG":
            if f["ask"] <= 0 or b["bid"] <= 0: return None, None
            px = round(f["ask"] - b["bid"], 2); return px, round(px - o["limit"], 2)
        if f["bid"] <= 0 or b["ask"] <= 0: return None, None
        px = round(f["bid"] - b["ask"], 2); return px, round(o["limit"] - px, 2)

    @staticmethod
    def _crossed(px, level, trigger):
        return px > level + EPS if trigger == "ABOVE" else px < level - EPS

    def _check_trigger(self):
        """True once the price has stayed through the level for trigger_hold seconds."""
        o = self.o
        px, _ = self.market()
        name = "ask" if o["side"] == "LONG" else "bid"
        live = all(x["feed_ok"] and x["age"] is not None and x["age"] <= self.cfg["max_hedge_age"]
                   for x in (self.book(0), self.book(1)))
        if px is None or not live or not self._crossed(px, o["level"], o["trigger"]):
            o["seen"] = None
            o["msg"] = (f"no trade until spread {name} goes {o['trigger'].lower()} {o['level']:g} "
                        f"(now {'-' if px is None else px}{'' if live else ', quotes stale'})")
            return False
        if o["seen"] is None: o["seen"] = self.clock()
        if self.clock() - o["seen"] < self.cfg.get("trigger_hold", 0.0): return False
        # trade at the price seen now; the hedge cap limits how much worse it may fill
        o.update(fired=True, limit=px, last_send=0.0, msg=f"triggered: spread {name} {px}")
        self.log(f"LADDER {o['symbol']} {o['side']} TRIGGERED at {px} (level {o['level']:g})")
        return True

    def _away_msg(self):
        o = self.o
        px, _ = self.market()
        buy = o["side"] == "LONG"
        at = round(o["limit"] + o["gap"] if buy else o["limit"] - o["gap"], 2)
        return (f"armed, nothing on Dhan: {'ask' if buy else 'bid'} {'-' if px is None else px}, "
                f"activates at {at} or {'lower' if buy else 'higher'}")

    def _budget_ok(self):
        return self.br.calls_last_hour() < self.cfg["max_calls_per_hour"]

    # ── states ─────────────────────────────────────────────
    def _waiting(self):
        o = self.o
        if o.get("trigger") and not o["fired"] and not self._check_trigger(): return
        if self.clock() - o["last_send"] < self.cfg["reprice_secs"]: return
        if o["gap"] is not None:
            _, dist = self.market()
            if dist is None or dist > o["gap"] + EPS: o["msg"] = self._away_msg(); return
        if not self._budget_ok(): return self._end("CANCELLED", "hourly order-call budget used up")
        px, why = self._target()
        if px is None: o["msg"] = why; return
        ql = o["quote_leg"]
        o["last_send"] = self.clock()
        if self.gate:                                  # checks that may have changed while waiting
            stop = self.gate()
            if stop: return self._end("CANCELLED", stop)
            if stop == "": o["msg"] = "cannot read Dhan positions, retrying"; return
        if self._send(ql, o["leg_sides"][ql], px):
            o.update(state="QUOTING", price=px, mods=0, msg="resting on Dhan" if o["live"] else "resting (SIM)")
        elif not self.halted:
            self._end("FAILED", "Dhan refused the order (see MCX_ORDERS.csv; a price outside the day's band is refused)")

    def _quoting(self):
        o = self.o
        st = self._status()
        if st:
            if st["filled"] >= 1: return self._quote_filled(st)
            if st["state"] in FINAL_BAD:
                return self._end("FAILED", f"quote order {st['state']} at Dhan {st['msg']}")
        if self.halted: return
        px, why = self._target()
        if px is None: return self._cancel_quote("WAITING", why)
        if not self._budget_ok(): return self._cancel_quote("CANCELLED", "hourly order-call budget used up")
        if o["gap"] is not None:
            _, dist = self.market()
            buffer = max(2 * o["tick"], 0.25 * o["gap"])
            if dist is not None and dist > o["gap"] + buffer and self.clock() - o["since"] >= self.cfg["reprice_secs"]:
                return self._cancel_quote("WAITING", "market moved away, pulling the order")
        move = px - o["price"]
        if abs(move) < o["tick"] / 2: return
        buy = o["leg_sides"][o["quote_leg"]] == "BUY"
        adverse = move < 0 if buy else move > 0          # resting order would now give a worse spread
        gap = self.clock() - o["last_send"]
        if adverse and gap < 0.3: return
        if not adverse and (gap < self.cfg["reprice_secs"] or
                            abs(move) < self.cfg["reprice_ticks"] * o["tick"] - EPS): return
        if o["mods"] >= MAX_MODS: return self._cancel_quote("WAITING", "replacing order (modify limit)")
        o["last_send"] = self.clock()
        if self.br.modify(o["oid"], px):
            o["price"] = px; o["mods"] += 1
        else:
            self._cancel_quote("WAITING", "modify failed")

    def _cancel_quote(self, after, why):
        self.o.update(state="CANCELLING", after_cancel=after, msg=why, tries=0, last_poll=0.0)
        self.br.cancel(self.o["oid"])

    def _cancelling(self):
        o = self.o
        st = self._status(0.3)
        if not st: return
        if st["filled"] >= 1: return self._quote_filled(st)       # filled while we were cancelling
        if st["state"] in FINAL_BAD:
            if o["after_cancel"] == "WAITING": o.update(state="WAITING", oid=None)
            else: self._end("CANCELLED", o["msg"])
            return
        o["tries"] += 1
        if o["tries"] >= 20: return self._halt(f"order {o['oid']} will not cancel")
        if o["tries"] % 3 == 0: self.br.cancel(o["oid"])

    def _quote_filled(self, st):
        o = self.o; ql = o["quote_leg"]; hl = 1 - ql
        fill = st["avg"] or o["price"]
        o["fills"][ql] = fill
        exact = fill - o["limit"] if ql == 0 else fill + o["limit"]
        side = o["leg_sides"][hl]
        slip = self.cfg["hedge_cap_ticks"] * o["tick"]
        cap = _tick_round(exact - slip if side == "SELL" else exact + slip, o["tick"],
                          "SELL" if side == "BUY" else "BUY")     # round towards the fill
        o.update(state="HEDGING", msg=f"leg 1 filled at {fill}; hedging", hedge_px=cap, tries=0)
        if not self._send(hl, side, cap) and not self.halted:
            self._start_unwind("hedge order refused")

    def _hedging(self):
        o = self.o; hl = 1 - o["quote_leg"]
        st = self._status(0.3)
        if st and st["filled"] >= 1:
            o["fills"][hl] = st["avg"] or o["hedge_px"]
            got = round(o["fills"][0] - o["fills"][1], 2)
            return self._end("DONE", f"both legs filled, spread {got} (your limit {o['limit']})")
        if st and st["state"] in FINAL_BAD: return self._start_unwind(f"hedge {st['state']} {st['msg']}")
        if self.halted: return
        if self.clock() - o["since"] > self.cfg["hedge_timeout"]:
            o["tries"] += 1
            if o["tries"] > 60: return self._halt(f"hedge order {o['oid']} neither fills nor cancels")
            if o["tries"] % 5 == 1: self.br.cancel(o["oid"])     # outcome is read on the next polls

    def _start_unwind(self, why):
        o = self.o; ql = o["quote_leg"]
        o.update(state="UNWINDING", msg=f"{why}; closing leg 1", tries=o.get("unwind_tries", 0))
        self.log(f"LADDER {o['symbol']}: {why} - closing the filled leg at MARKET")
        side = "SELL" if o["leg_sides"][ql] == "BUY" else "BUY"
        if not self._send(ql, side, 0.0) and not self.halted:
            self._halt("could not send the order that closes the filled leg")

    def _unwinding(self):
        o = self.o
        st = self._status(0.3)
        if st and st["filled"] >= 1:
            o["unwind_px"] = st["avg"]
            return self._end("CANCELLED", f"hedge missed; leg 1 closed ({o['fills'][o['quote_leg']]} -> {st['avg']})")
        if st and st["state"] in FINAL_BAD:
            o["unwind_tries"] = o.get("unwind_tries", 0) + 1
            if o["unwind_tries"] >= 3: return self._halt("closing order rejected 3 times, one leg is OPEN")
            return self._start_unwind(f"closing order {st['state']}")
        if not self.halted and self.clock() - o["since"] > 10:
            self._halt(f"closing order {o['oid']} still pending after 10s, one leg may be OPEN")
