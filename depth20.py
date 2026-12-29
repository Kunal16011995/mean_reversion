"""
Dhan 20-level depth feed (separate websocket). Display only: orders never use this.
Contracts for which nothing fresh arrives stay on the 5-level live feed.
"""
import json, struct, threading, time
import websocket

URL = "wss://depth-api-feed.dhan.co/twentydepth?token={}&clientId={}&authType=2"
HEADER = struct.Struct("<hBBiI")     # length, code (41 bid / 51 ask / 50 disconnect), segment, security id, seq
LEVEL = struct.Struct("<dII")        # price, quantity, orders
FRESH_SEC = 5.0


class Depth20:
    def __init__(self, client_id, token, security_ids, segment="MCX_COMM", log=print):
        self.url = URL.format(token, client_id)
        self.sids = [str(s) for s in security_ids][:50]     # Dhan limit per connection
        self.segment, self.log = segment, log
        self.books, self.app, self.stop = {}, None, False

    def get(self, sid):
        """{"bids","asks"} if BOTH sides arrived in the last few seconds, else None."""
        b = self.books.get(str(sid))
        if not b: return None
        old = time.time() - FRESH_SEC
        if b.get("bt", 0) < old or b.get("at", 0) < old: return None
        return {"bids": b["bids"], "asks": b["asks"]}

    def on_message(self, ws, msg):
        if not isinstance(msg, (bytes, bytearray)): return
        off = 0
        while off + HEADER.size <= len(msg):
            size, code, _, sid, _ = HEADER.unpack_from(msg, off)
            if size < HEADER.size or off + size > len(msg): break
            if code in (41, 51):
                levels = []
                for pos in range(off + HEADER.size, off + size - LEVEL.size + 1, LEVEL.size):
                    px, qty, _ = LEVEL.unpack_from(msg, pos)
                    if px > 0 and qty > 0: levels.append((round(px, 2), qty))
                levels.sort(reverse=(code == 41))
                side, stamp = ("bids", "bt") if code == 41 else ("asks", "at")
                book = dict(self.books.get(str(sid)) or {})
                book[side], book[stamp] = levels, time.time()
                self.books[str(sid)] = book                  # swapped whole: safe to read elsewhere
            elif code == 50:
                reason = struct.unpack_from("<h", msg, off + HEADER.size)[0] if size >= HEADER.size + 2 else 0
                self.log(f"20-level depth disconnected by Dhan (code {reason}); ladder uses 5 levels")
                if reason in (806, 807, 808, 809): self.stop = True
            off += size

    def _on_open(self, ws):
        ws.send(json.dumps({"RequestCode": 23, "InstrumentCount": len(self.sids),
                            "InstrumentList": [{"ExchangeSegment": self.segment, "SecurityId": s} for s in self.sids]}))

    def _run(self):
        wait = 2
        while not self.stop:
            self.app = websocket.WebSocketApp(self.url, on_open=self._on_open, on_message=self.on_message,
                                              on_error=lambda ws, e: None)
            started = time.time()
            try: self.app.run_forever()
            except Exception as exc: self.log(f"20-level depth error: {type(exc).__name__}")
            self.books.clear()
            wait = 2 if time.time() - started > 60 else min(wait * 2, 60)
            if not self.stop: time.sleep(wait)

    def _report(self):
        time.sleep(30)
        got = sum(1 for s in self.sids if s in self.books)
        self.log(f"20-level depth: data received for {got} of {len(self.sids)} contracts"
                 + ("" if got else " - ladder is on 5 levels (Dhan may not serve this segment)"))

    def start(self):
        threading.Thread(target=self._run, daemon=True, name="depth20").start()
        threading.Thread(target=self._report, daemon=True, name="depth20-report").start()
