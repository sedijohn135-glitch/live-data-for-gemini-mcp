"""Minimal read-only cTrader Open API client: JSON over WebSocket (port 5036).

Docs: https://help.ctrader.com/open-api/  (payload types, ProtoOATrendbar, auth flow)
"""
import asyncio
import itertools
import json
import logging
import time

import websockets

log = logging.getLogger("ctrader")

HOSTS = {True: "live.ctraderapi.com", False: "demo.ctraderapi.com"}
PERIOD_MIN = {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 60}
# Window per history request. The server rejects too-wide windows (INCORRECT_BOUNDARIES) but does not
# document the limit, so windows stay small and bars() walks back page by page.
SPAN_MIN = {"M1": 1440, "M5": 5 * 1440, "M15": 10 * 1440, "M30": 20 * 1440, "H1": 30 * 1440}

APP_AUTH, ACCOUNT_AUTH, SYMBOLS, SYMBOL_BY_ID = 2100, 2102, 2114, 2116
SUBSCRIBE_SPOTS, SPOT_EVENT, SUBSCRIBE_LIVE_TRENDBAR, TRENDBARS, ACCOUNTS = 2127, 2131, 2135, 2137, 2149
REFRESH_TOKEN, TOKEN_INVALIDATED, CLIENT_DISCONNECT, ACCOUNT_DISCONNECT = 2173, 2147, 2148, 2164
ERROR, OA_ERROR, HEARTBEAT = 50, 2142, 51
# trendbar period as it may come back in JSON: enum name or ProtoOATrendbarPeriod number
PERIOD_OF = {**{k: k for k in PERIOD_MIN}, "1": "M1", "5": "M5", "7": "M15", "8": "M30", "9": "H1"}


class CTraderError(Exception):
    def __init__(self, code, description=""):
        super().__init__(f"{code}: {description}" if description else code)
        self.code = code


def decode(bar):
    """ProtoOATrendbar -> (start_ms, open, high, low, close, tick volume). Prices come in 1/100000 of a unit."""
    low = int(bar.get("low", 0))
    return (int(bar["utcTimestampInMinutes"]) * 60_000,
            (low + int(bar.get("deltaOpen", 0))) / 1e5,
            (low + int(bar.get("deltaHigh", 0))) / 1e5,
            low / 1e5,
            (low + int(bar.get("deltaClose", 0))) / 1e5,
            int(bar.get("volume", 0)))


class CTrader:
    def __init__(self, client_id, client_secret, tokens, account=None, on_tokens=None):
        self.client_id, self.client_secret = client_id, client_secret
        self.tokens = tokens              # {"access", "refresh", optional "expires_at" (ms)}
        self.account_pref = (account or "").strip()  # traderLogin or ctidTraderAccountId; empty = first live
        self.on_tokens = on_tokens        # called with new tokens after a refresh, to persist them
        self.live = True
        self.account = {}
        self.ready = asyncio.Event()
        self.error = None
        self.ws = None
        self.pending = {}
        self.ids = itertools.count(1)
        self.need_refresh = False
        self.symbols = {}                 # NAME -> symbolId
        self.digits = {}                  # symbolId -> price digits
        self.symbol_specs = {}            # symbolId -> {digits, pip_position, tick_size, min_volume, step_volume}
        self.prices = {}                  # symbolId -> {"bid": float, "ask": float}
        self.tick_meta = {}               # symbolId -> {bid, ask, timestamp_ms, received_ms, sequence}
        self.live_bars = {}               # (symbolId, tf) -> the candle still forming, from spot events
        self.subscribed = set()
        self.hist_lock = asyncio.Lock()
        self.last_hist = 0.0
        self.connected_at_ms = None
        self.last_event_ms = None
        self._tick_seq = 0
        self._spot_listeners = []         # sync callbacks receiving tick_meta dicts (read-only)

    def add_spot_listener(self, fn):
        """Register a read-only callback invoked on each SPOT_EVENT tick update."""
        if fn not in self._spot_listeners:
            self._spot_listeners.append(fn)

    def remove_spot_listener(self, fn):
        if fn in self._spot_listeners:
            self._spot_listeners.remove(fn)

    def latest_tick_meta(self, name):
        """Return latest tick metadata dict (bid, ask, timestamp_ms, received_ms, sequence) for symbol."""
        sid = self.symbols.get(name.strip().upper().replace("/", ""))
        if sid is None:
            return None
        return self.tick_meta.get(sid)

    def symbol_spec(self, name):
        """Return broker precision spec dict for symbol, or None if not yet fetched."""
        sid = self.symbols.get(name.strip().upper().replace("/", ""))
        if sid is None:
            return None
        return self.symbol_specs.get(sid)

    async def run(self):
        """Keep one authorised connection alive forever (reconnects with backoff)."""
        delay = 2
        while True:
            started = time.monotonic()
            try:
                await self._session()
            except CTraderError as e:
                self.error = str(e)
                self.need_refresh |= "TOKEN" in e.code
            except Exception as e:  # network errors, server closed the socket, ...
                self.error = f"{type(e).__name__}: {e}"
            log.warning("cTrader disconnected: %s", self.error)
            delay = 2 if time.monotonic() - started > 60 else min(delay * 2, 60)
            await asyncio.sleep(delay)

    async def _session(self):
        url = f"wss://{HOSTS[self.live]}:5036"
        async with websockets.connect(url, max_size=None, ping_interval=None, open_timeout=20) as ws:
            self.ws = ws
            reader = asyncio.create_task(self._read(ws))
            beat = asyncio.create_task(self._beat(ws))
            try:
                await self._login()
                self.error = None
                self.connected_at_ms = int(time.time() * 1000)
                self.ready.set()
                log.info("cTrader ready: %s account %s", "live" if self.live else "demo",
                         self.account.get("traderLogin"))
                await reader
                self.error = "connection closed"
            finally:
                self.ready.clear()
                self.connected_at_ms = None
                beat.cancel()
                reader.cancel()

    async def _read(self, ws):
        try:
            async for raw in ws:
                msg = json.loads(raw)
                kind, payload = msg.get("payloadType"), msg.get("payload") or {}
                fut = self.pending.pop(msg.get("clientMsgId"), None)
                if fut and not fut.done():
                    if kind in (ERROR, OA_ERROR):
                        fut.set_exception(CTraderError(payload.get("errorCode", "ERROR"), payload.get("description", "")))
                    else:
                        fut.set_result(payload)
                elif kind == SPOT_EVENT:
                    sid = int(payload["symbolId"])
                    now_ms = int(time.time() * 1000)
                    self.last_event_ms = now_ms
                    price = self.prices.setdefault(sid, {})
                    for side in ("bid", "ask"):
                        if side in payload:
                            price[side] = int(payload[side]) / 1e5
                    raw_ts = payload.get("timestamp")
                    ts_ms = int(raw_ts) if raw_ts is not None else None
                    if "bid" in price and "ask" in price:
                        self._tick_seq += 1
                        meta = {
                            "symbolId": sid,
                            "bid": f"{int(payload['bid']) / 1e5:.5f}" if "bid" in payload else f"{price['bid']:.5f}",
                            "ask": f"{int(payload['ask']) / 1e5:.5f}" if "ask" in payload else f"{price['ask']:.5f}",
                            "timestamp_ms": ts_ms,
                            "received_ms": now_ms,
                            "sequence": self._tick_seq,
                        }
                        self.tick_meta[sid] = meta
                        for listener in list(self._spot_listeners):
                            try:
                                listener(meta)
                            except Exception:
                                log.exception("spot listener error")
                    for bar in payload.get("trendbar", []):  # live candles: no close yet, the caller uses the bid
                        tf = PERIOD_OF.get(str(bar.get("period")))
                        if tf and "utcTimestampInMinutes" in bar:
                            self.live_bars[(sid, tf)] = decode(bar)
                elif kind in (TOKEN_INVALIDATED, CLIENT_DISCONNECT, ACCOUNT_DISCONNECT):
                    log.warning("cTrader event %s: %s", kind, payload)
                    self.need_refresh |= kind == TOKEN_INVALIDATED
                    return
                elif kind in (ERROR, OA_ERROR):
                    log.warning("cTrader error: %s", payload)
        finally:
            for fut in self.pending.values():
                if not fut.done():
                    fut.set_exception(ConnectionError("cTrader connection lost"))
            self.pending.clear()

    async def _beat(self, ws):
        try:
            while True:  # the server drops idle connections; docs ask for a heartbeat every 10 s
                await asyncio.sleep(10)
                await ws.send(json.dumps({"payloadType": HEARTBEAT}))
        except websockets.ConnectionClosed:
            pass

    async def _call(self, kind, payload, timeout=20):
        mid = f"m{next(self.ids)}"
        fut = asyncio.get_running_loop().create_future()
        self.pending[mid] = fut
        await self.ws.send(json.dumps({"clientMsgId": mid, "payloadType": kind, "payload": payload}))
        try:
            return await asyncio.wait_for(fut, timeout)
        finally:
            self.pending.pop(mid, None)

    async def _login(self):
        await self._call(APP_AUTH, {"clientId": self.client_id, "clientSecret": self.client_secret})
        expiring = self.tokens.get("expires_at", float("inf")) < time.time() * 1000 + 2 * 86_400_000
        if self.need_refresh or expiring:
            res = await self._call(REFRESH_TOKEN, {"refreshToken": self.tokens["refresh"]})
            self.tokens = {"access": res["accessToken"], "refresh": res["refreshToken"],
                           "expires_at": int(time.time() * 1000) + int(res.get("expiresIn", 2_628_000)) * 1000}
            self.need_refresh = False
            log.info("cTrader access token refreshed")
            if self.on_tokens:
                self.on_tokens(self.tokens)
        accounts = (await self._call(ACCOUNTS, {"accessToken": self.tokens["access"]})).get("ctidTraderAccount", [])
        account = self._pick(accounts)
        if bool(account.get("isLive")) != self.live:  # live and demo accounts live on different hosts
            self.live = not self.live
            raise CTraderError("SWITCH_HOST", f"account is {'live' if self.live else 'demo'}, reconnecting")
        self.account = account
        await self._call(ACCOUNT_AUTH, {"ctidTraderAccountId": self.account_id, "accessToken": self.tokens["access"]})
        res = await self._call(SYMBOLS, {"ctidTraderAccountId": self.account_id})
        self.symbols = {s["symbolName"].upper(): int(s["symbolId"]) for s in res.get("symbol", []) if s.get("symbolName")}
        if self.subscribed:
            await self._call(SUBSCRIBE_SPOTS, {"ctidTraderAccountId": self.account_id, "symbolId": sorted(self.subscribed)})
            for sid in self.subscribed:
                await self._subscribe_bars(sid)

    def _pick(self, accounts):
        if not accounts:
            raise CTraderError("NO_ACCOUNTS", "this access token has no trading accounts")
        if self.account_pref:
            for a in accounts:
                if self.account_pref in (str(a.get("traderLogin")), str(a.get("ctidTraderAccountId"))):
                    return a
            raise CTraderError("ACCOUNT_NOT_FOUND", f"{self.account_pref} not in {[a.get('traderLogin') for a in accounts]}")
        return next((a for a in accounts if a.get("isLive")), accounts[0])

    @property
    def account_id(self):
        return int(self.account["ctidTraderAccountId"])

    async def wait_ready(self):
        if not self.ready.is_set():
            try:
                await asyncio.wait_for(self.ready.wait(), 30)
            except TimeoutError:
                raise CTraderError("NOT_CONNECTED", self.error or "cTrader is not connected") from None

    async def request(self, kind, payload, timeout=20):
        await self.wait_ready()
        return await self._call(kind, {"ctidTraderAccountId": self.account_id, **payload}, timeout)

    async def symbol(self, name):
        """-> (symbolId, digits). Also subscribes to live bid/ask for that symbol."""
        await self.wait_ready()
        sid = self.symbols.get(name.strip().upper().replace("/", ""))
        if sid is None:
            raise CTraderError("SYMBOL_NOT_FOUND", f"{name} is not a symbol on this cTrader account")
        if sid not in self.digits:
            res = await self.request(SYMBOL_BY_ID, {"symbolId": [sid]})
            sym_info = res["symbol"][0]
            digits = int(sym_info["digits"])
            self.digits[sid] = digits
            pip_pos = sym_info.get("pipPosition")
            tick_size = sym_info.get("tickSize")
            min_vol = sym_info.get("minVolume")
            step_vol = sym_info.get("stepVolume")
            self.symbol_specs[sid] = {
                "symbol": name.strip().upper().replace("/", ""),
                "digits": digits,
                "pip_position": int(pip_pos) if pip_pos is not None else max(0, digits - 1 if digits >= 3 else digits),
                "pip_position_from_broker": pip_pos is not None,
                "tick_size": str(tick_size) if tick_size is not None else f"{10 ** -digits:.{digits}f}",
                "raw_tick_size": str(tick_size) if tick_size is not None else None,
                "tick_size_verified": False,  # Live IC Markets SYMBOL_BY_ID unit check required before live cutover
                "min_volume": str(int(min_vol) / 100) if min_vol is not None else "0.01",
                "step_volume": str(int(step_vol) / 100) if step_vol is not None else "0.01",
            }
        if sid not in self.subscribed:
            self.subscribed.add(sid)
            try:
                await self.request(SUBSCRIBE_SPOTS, {"symbolId": [sid]})
            except CTraderError as e:
                if e.code != "ALREADY_SUBSCRIBED":
                    self.subscribed.discard(sid)
                    raise
            await self._subscribe_bars(sid)
        return sid, self.digits[sid]

    async def _subscribe_bars(self, sid):
        """History only holds closed candles; the forming one of each timeframe comes with the spot events."""
        for tf in PERIOD_MIN:
            try:
                await self._call(SUBSCRIBE_LIVE_TRENDBAR, {"ctidTraderAccountId": self.account_id, "symbolId": sid, "period": tf})
            except CTraderError as e:
                log.warning("live %s candles for symbol %s: %s", tf, sid, e)

    async def bars(self, name, tf, count):
        """Last `count` bars of a PERIOD_MIN timeframe, oldest first: (start_ms, open, high, low, close, volume).
        The newest one is the candle still forming, when the live subscription has delivered it."""
        sid, _ = await self.symbol(name)
        period, span = PERIOD_MIN[tf] * 60_000, SPAN_MIN[tf] * 60_000
        to, out, empty = int(time.time() * 1000), [], 0
        for _ in range(40):  # walks back page by page, over weekends and daily breaks
            try:
                res = await self._history({"period": tf, "symbolId": sid, "fromTimestamp": to - span,
                                           "toTimestamp": to, "count": count - len(out)})
            except CTraderError as e:
                if e.code == "INCORRECT_BOUNDARIES" and span > 60 * period:
                    span //= 2
                    continue
                raise
            got = sorted(decode(b) for b in res.get("trendbar", []))
            out = got + out
            empty = 0 if got else empty + 1
            if len(out) >= count or empty == 5:  # five empty windows in a row: the history ends here
                break
            to = (got[0][0] if got else to - span) - 1
        live = self.live_bars.get((sid, tf))
        if live and (not out or live[0] > out[-1][0]):
            out.append(live)  # the candle still forming; its close is set from the bid by the caller
        return out[-count:]

    async def range_bars(self, name, tf, start, end):
        """Closed bars with start <= open time < end, oldest first, page by page (downloads for the backtest)."""
        sid, _ = await self.symbol(name)
        period, span = PERIOD_MIN[tf] * 60_000, SPAN_MIN[tf] * 60_000
        out, t = {}, start
        while t < end:
            res = await self._history({"period": tf, "symbolId": sid, "fromTimestamp": t,
                                       "toTimestamp": min(t + span, end), "count": span // period + 1})
            for bar in map(decode, res.get("trendbar", [])):
                if start <= bar[0] < end and bar[0] + period <= time.time() * 1000:
                    out[bar[0]] = bar
            t += span
        return [out[k] for k in sorted(out)]

    async def all_time_high(self, name):
        """Highest high of the symbol's whole history, from monthly candles in 5-year windows walked back."""
        sid, _ = await self.symbol(name)
        to, top, span = int(time.time() * 1000), None, 5 * 365 * 86_400_000
        for _ in range(12):
            try:
                res = await self._history({"period": "MN1", "symbolId": sid, "fromTimestamp": to - span,
                                           "toTimestamp": to, "count": 100})
            except CTraderError as e:
                if e.code == "INCORRECT_BOUNDARIES" and span > 365 * 86_400_000:
                    span //= 2
                    continue
                raise
            got = [decode(b) for b in res.get("trendbar", [])]
            if not got:
                break
            top = max([b[2] for b in got] + ([top] if top else []))
            to = min(b[0] for b in got) - 1
        return top

    async def _history(self, payload):
        async with self.hist_lock:  # ponytail: one global throttle, server allows 5 history requests/s
            wait = self.last_hist + 0.25 - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self.last_hist = time.monotonic()
        return await self.request(TRENDBARS, payload)
