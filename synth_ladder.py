"""
Synthetic calendar-spread ladder, built from the 5-level depth of each leg.

Spread = FRONT - BACK (same convention as the engine).
  Synthetic ASK (price you can BUY the spread at)  = lift FRONT asks, hit BACK bids
  Synthetic BID (price you can SELL the spread at) = hit FRONT bids,  lift BACK asks
Each resting lot is used only once, so the quantity on each level is really available
(at the instant of the snapshot - the two legs are still two separate orders).

Display only: nothing in this file places, modifies or cancels orders.
"""
import json, os, struct, time

_DEPTH = struct.Struct("<IIHHff")   # bid qty, ask qty, bid orders, ask orders, bid px, ask px
EPS = 1e-9


def parse_depth(buf, start, levels=5):
    """Depth block of a Dhan Full packet -> {"bids":[(px,qty)..], "asks":[(px,qty)..]}, best first."""
    bids, asks = [], []
    for i in range(levels):
        bq, aq, _, _, bp, ap = _DEPTH.unpack_from(buf, start + i * _DEPTH.size)
        if bp > 0 and bq > 0: bids.append((round(bp, 2), bq))
        if ap > 0 and aq > 0: asks.append((round(ap, 2), aq))
    return {"bids": bids, "asks": asks}


def combine(front, back, front_ratio=1, back_ratio=1):
    """Match one side of the front book against the opposite side of the back book.
    front/back: [(price, lots)..] best first. Returns [(spread_price, spread_units)..] best first.
    One spread unit = front_ratio front lots + back_ratio back lots."""
    f = [[p, q] for p, q in front]
    b = [[p, q] for p, q in back]
    out = []

    def add(px, units):
        px = round(px, 2)
        if out and abs(out[-1][0] - px) < EPS: out[-1][1] += units
        else: out.append([px, units])

    def take(book, need):
        """Consume `need` lots across levels, return their average price."""
        left, value = need, 0.0
        while left:
            n = min(left, book[0][1])
            value += n * book[0][0]; left -= n; book[0][1] -= n
            if not book[0][1]: book.pop(0)
        return value / need

    while f and b:
        units = min(f[0][1] // front_ratio, b[0][1] // back_ratio)
        if units:                                   # whole units at the current two levels
            add(f[0][0] - b[0][0], units)
            take(f, units * front_ratio); take(b, units * back_ratio)
        elif sum(q for _, q in f) >= front_ratio and sum(q for _, q in b) >= back_ratio:
            add(take(f, front_ratio) - take(b, back_ratio), 1)   # one unit spanning levels (ratio spreads)
        else:
            break
    return [(p, u) for p, u in out]


def synthetic_book(front_depth, back_depth, front_ratio=1, back_ratio=1):
    return {
        "asks": combine(front_depth["asks"], back_depth["bids"], front_ratio, back_ratio),
        "bids": combine(front_depth["bids"], back_depth["asks"], front_ratio, back_ratio),
    }


def snapshot(universe, live_quotes, quote_ts, stats, lot_sizes, tick_sizes, qty_unit, feed_up, deep=None):
    """Ladder data for every spread. qty_unit = how Dhan's feed counts quantity (LOTS | UNITS)."""
    now = time.time()

    def leg_view(leg):
        q = live_quotes.get(leg.ws_key) or {}
        full = deep(leg.scrip_code) if deep and feed_up else None
        d = full or q.get("depth") or {"bids": [], "asks": []}
        size = 1 if qty_unit == "LOTS" else max(1, int(lot_sizes.get(int(leg.scrip_code), 1) or 1))
        conv = lambda side: [(p, n // size) for p, n in side if n // size > 0]
        t = quote_ts.get(leg.ws_key)
        return {"name": f"{leg.base} {leg.expiry_label}", "levels": 20 if full else 5,
                "bids": conv(d["bids"]), "asks": conv(d["asks"]),
                "age": round(now - t, 1) if t else None}

    rows = []
    for sym, ci in sorted(universe.items()):
        front, back = leg_view(ci.front), leg_view(ci.back)
        book = synthetic_book(front, back, ci.front_ratio, ci.back_ratio)
        ticks = [t for t in (tick_sizes.get(int(l.scrip_code), 0) for l in ci.legs()) if t > 0]
        st = stats.get(sym) or {}
        rows.append({"symbol": sym, "label": ci.label, "kind": ci.kind,
                     "ratio": [ci.front_ratio, ci.back_ratio],
                     "tick": min(ticks) if ticks else None,
                     "asks": book["asks"], "bids": book["bids"],
                     "front": front, "back": back,
                     "mean": st.get("mean"), "upper": st.get("upper"), "lower": st.get("lower")})
    return {"ts": now, "feed_up": bool(feed_up), "spreads": rows}


def write_json(path, data):
    tmp = path + ".tmp"
    try:
        with open(tmp, "w") as fh: json.dump(data, fh, separators=(",", ":"))
        os.replace(tmp, path)        # the dashboard never sees a half-written file
    except OSError:
        pass                         # file busy (Windows) - next cycle writes it
