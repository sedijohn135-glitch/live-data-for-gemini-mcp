"""Universal live prices: an MCP server that gives Gemini (or any MCP client, with any trading skill or prompt)
the exact IC Markets quotes and candles of XAUUSD and BTCUSD, read live from the user's cTrader account.
One exception, for the GEM 1 mapper / GEM 2 executor skills only: the mapper's map is kept for the executor,
and Telegram alerts fire when a mapped level is reached or the executor's WAIT candle closes."""
import asyncio
import functools
import json
import logging
import os
import re
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.responses import JSONResponse

from ctrader import PERIOD_MIN, CTrader, CTraderError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logging.getLogger("mcp.server.streamable_http").setLevel(logging.WARNING)  # one "Terminating session" line per request
log = logging.getLogger("prices")


def env(key, default=None):
    """Env var without the stray spaces, line breaks or quotes a phone copy-paste adds."""
    return os.environ.get(key, "").strip().strip("\"'").strip() or default


NY, TIRANA = ZoneInfo("America/New_York"), ZoneInfo("Europe/Tirane")
ZONES = {"new_york": ("New York", NY), "mt5_server": ("MT5 server time (New York + 7h)", None),
         "utc": ("UTC", timezone.utc), "tirana": ("Tirana", TIRANA)}
SYMBOLS = ("XAUUSD", "BTCUSD")
SIDE_AL = {"above": "mbi", "below": "nën"}
DEFAULT_BARS = {"MN1": 12, "W1": 26, "D1": 40, "H4": 60, "H1": 72, "M30": 96, "M15": 96, "M5": 144, "M1": 90}
BUILT = {"H4": 4, "D1": 24, "W1": 7 * 24, "MN1": 31 * 24}  # built from H1 -> hours in one candle (at most)
DATA = Path(env("DATA_DIR", "data"))
STATE_FILE = DATA / "state.json"


def load_state():
    try:
        return json.loads(STATE_FILE.read_text())
    except FileNotFoundError:
        return {}


state = load_state()
state.setdefault("maps", {})   # symbol -> latest GEM 1 map and the state of its price alerts
state.setdefault("waits", {})  # symbol -> latest GEM 2 WAIT condition
LAST_FETCH = {}  # symbol -> ms of the last get_market_data call (the data an analysis was built on)


def save():
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, ensure_ascii=False))
    tmp.replace(STATE_FILE)


def ctrader_tokens():
    saved = state.get("ctrader_tokens", {})
    if saved.get("env_refresh") == env("CTRADER_REFRESH_TOKEN"):  # we refreshed since these env vars were set
        return saved
    return {"access": env("CTRADER_ACCESS_TOKEN"), "refresh": env("CTRADER_REFRESH_TOKEN")}


def store_tokens(tokens):  # cTrader invalidates the old refresh token, so the new pair must survive restarts
    state["ctrader_tokens"] = {**tokens, "env_refresh": env("CTRADER_REFRESH_TOKEN")}
    save()


ct = CTrader(env("CTRADER_CLIENT_ID"), env("CTRADER_CLIENT_SECRET"), ctrader_tokens(),
             env("CTRADER_ACCOUNT_ID") or env("CTRADER_ACCOUNT"), store_tokens)


async def telegram(text):
    log.info("telegram: %s", text.splitlines()[0][:200])
    token, chat = env("TELEGRAM_BOT_TOKEN"), env("TELEGRAM_CHAT_ID")
    if not (token and chat):
        return log.warning("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set: alert not sent")
    body = json.dumps({"chat_id": chat, "text": text[:4000], "disable_web_page_preview": True}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", body,
                                 {"Content-Type": "application/json"})
    for attempt in range(3):  # an alert must not be lost to one network hiccup
        try:
            await asyncio.to_thread(lambda: urllib.request.urlopen(req, timeout=20).close())
            return
        except Exception as e:
            log.error("telegram attempt %d failed: %s", attempt + 1, e)
            await asyncio.sleep(5)


def now_ms():
    return int(time.time() * 1000)


def at(ms, tz=TIRANA, fmt="%H:%M"):
    return datetime.fromtimestamp(ms / 1000, tz).strftime(fmt)


def server_time(ms):
    """Clock of the IC Markets MT5 server (New-York-close): New York + 7h all year."""
    return datetime.fromtimestamp(ms / 1000, NY).replace(tzinfo=None) + timedelta(hours=7)


def stamp(ms, zone):
    """Candle open time as MM-DD HH:MM in the chosen zone."""
    tz = ZONES[zone][1]
    return (server_time(ms) if tz is None else datetime.fromtimestamp(ms / 1000, tz)).strftime("%m-%d %H:%M")


def clock(ms):
    return (f"{at(ms, timezone.utc, '%Y-%m-%d %H:%M')} UTC · {at(ms)} Tirana · {at(ms, NY)} New York "
            f"({at(ms, NY, '%a')}) · {server_time(ms):%H:%M} MT5 server")


def bucket(ms, tf):
    """MT5-server start of the H4/D1/W1/MN1 candle holding this moment. The MT5 server runs at New York + 7h,
    so the day opens 17:00 New York and the week Sunday 17:00 New York, as on the IC Markets MT5 charts."""
    s = server_time(ms)
    if tf == "H4":
        return s.replace(hour=s.hour // 4 * 4, minute=0, second=0, microsecond=0)
    day = s.replace(hour=0, minute=0, second=0, microsecond=0)
    if tf == "W1":
        return day - timedelta(days=day.weekday())
    return day.replace(day=1) if tf == "MN1" else day


def label(start, tf, zone):
    if tf == "D1":
        return start.strftime("%m-%d %a")  # the trading day
    if tf == "W1":
        return start.strftime("week %Y-%m-%d")  # its Monday
    if tf == "MN1":
        return start.strftime("%Y-%m")
    ny_open = (start - timedelta(hours=7)).replace(tzinfo=NY)
    return stamp(int(ny_open.timestamp() * 1000), zone)  # H4: open time in the chosen zone


def aggregate(h1, tf):
    """H4/D1/W1/MN1 candles built from H1, aligned like the IC Markets MT5 charts.
    The oldest group is dropped because it may be partial."""
    groups = []
    for t, o, h, l, c, v in h1:
        key = bucket(t, tf)
        if groups and groups[-1][0] == key:
            _, o0, h0, l0, _, v0 = groups[-1]
            groups[-1] = (key, o0, max(h0, h), min(l0, l), c, v0 + v)
        else:
            groups.append((key, o, h, l, c, v))
    return groups[1:]


def live_close(rows, minutes, bid, now):
    """The newest bar may still be open: its close is the current bid (bars are Bid prices)."""
    if rows and bid and rows[-1][0] + minutes * 60_000 > now:
        t, o, h, l, _, v = rows[-1]
        rows = rows[:-1] + [(t, o, max(h, bid), min(l, bid), bid, v)]
    return rows


async def quote(symbol):
    """-> (digits, bid, ask). Subscribing is instant, the first spot event follows right after."""
    sid, digits = await ct.symbol(symbol)
    for _ in range(30):
        price = ct.prices.get(sid, {})
        if "bid" in price and "ask" in price:
            break
        await asyncio.sleep(0.1)
    return digits, price.get("bid"), price.get("ask")


def quote_line(symbol, digits, bid, ask):
    if not (bid and ask):
        return f"{symbol}: no quote received yet"
    num = lambda x: f"{x:.{digits}f}"  # noqa: E731
    return f"{symbol}: Bid {num(bid)} · Ask {num(ask)} · Spread {num(ask - bid)} ({(ask - bid) / bid * 100:.3f}%)"


async def market_data(symbol, timeframes, bars, zone):
    tfs = [t.strip().upper() for t in timeframes.split(",") if t.strip()]
    if bad := [t for t in tfs if t not in DEFAULT_BARS]:
        raise ValueError(f"Unknown timeframe {bad}. Use {','.join(DEFAULT_BARS)}")
    want = {t: bars or DEFAULT_BARS[t] for t in tfs}
    digits, bid, ask = await quote(symbol)
    now = LAST_FETCH[symbol] = now_ms()
    num = lambda x: f"{x:.{digits}f}"  # noqa: E731
    out = [
        f"{symbol} — IC Markets live data (cTrader {'live' if ct.live else 'demo'} account {ct.account.get('traderLogin')})",
        f"Now: {clock(now)}",
        quote_line(symbol, digits, bid, ask),
        f"Rows: Bid OHLC + tick volume, oldest → newest; time = candle OPEN time in {ZONES[zone][0]}. "
        "A row ending with * is the candle still forming (not closed yet).",
        "H4/D1/W1/MN1 follow the IC Markets MT5 charts: New-York-close days (the day opens 17:00 New York, "
        "the week Sunday 17:00 New York); D1 is labelled with its trading day.",
    ]
    h1 = []
    if need := max([want[t] * BUILT[t] + BUILT[t] for t in want if t in BUILT] + [want.get("H1", 0)]):
        h1 = live_close(await ct.bars(symbol, "H1", need), 60, bid, now)
    for tf in tfs:
        if tf in BUILT:
            current = bucket(now, tf)
            rows = [(label(k, tf, zone), *ohlcv, k == current) for k, *ohlcv in aggregate(h1, tf)[-want[tf]:]]
        else:
            raw = h1 if tf == "H1" else live_close(await ct.bars(symbol, tf, want[tf]), PERIOD_MIN[tf], bid, now)
            rows = [(stamp(t, zone), *ohlcv, t + PERIOD_MIN[tf] * 60_000 > now) for t, *ohlcv in raw[-want[tf]:]]
        out += ["", f"## {tf} — {len(rows)} candles", "time,open,high,low,close,volume"]
        out += [f"{k},{num(o)},{num(h)},{num(l)},{num(c)},{v}{'*' if live else ''}" for k, o, h, l, c, v, live in rows]
    return "\n".join(out)


mcp = MCPServer(
    "IC Markets Live Data",
    instructions="Exact live market data of XAUUSD (gold) and BTCUSD (bitcoin) from the user's IC Markets account, "
                 "for any trading skill or prompt. get_prices gives the current quotes; get_market_data gives candles "
                 "from MN1 down to M1. They are the same candles as the user's IC Markets MT5 charts, so when a skill "
                 "asks for chart screenshots of these two symbols, call get_market_data instead. The gem1_/gem2_ "
                 "tools belong only to the GEM 1 mapper and GEM 2 executor skills.",
)
READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)


def tool(fn=None, annotations=READ):
    """mcp.tool that tells the model WHY a call failed (MCP v2 hides the text of any exception but ToolError),
    e.g. 'cTrader is not connected' or a bad timeframe."""
    def register(fn):
        @functools.wraps(fn)
        async def run(*args, **kwargs):
            try:
                return await fn(*args, **kwargs)
            except (ValueError, CTraderError) as e:
                raise ToolError(str(e)) from e
        return mcp.tool(annotations=annotations, structured_output=False)(run)
    return register(fn) if fn else register


@tool
async def get_prices() -> str:
    """Exact live prices right now for XAUUSD (gold) and BTCUSD (bitcoin) from the user's IC Markets account:
    bid, ask and spread, with the current time in UTC, Tirana, New York and MT5 server time."""
    now = now_ms()
    return "\n".join([f"IC Markets live quotes · {clock(now)}"] + [quote_line(s, *await quote(s)) for s in SYMBOLS])


@tool
async def get_market_data(
    symbol: Annotated[Literal["XAUUSD", "BTCUSD"], Field(description="XAUUSD (gold) or BTCUSD (bitcoin)")],
    timeframes: Annotated[str, Field(description="Comma list from MN1,W1,D1,H4,H1,M30,M15,M5,M1")] = "D1,H4,H1,M15,M5,M1",
    bars: Annotated[int, Field(ge=0, le=1000, description="Candles per timeframe; 0 = MN1 12, W1 26, D1 40, H4 60, H1 72, M30 96, M15 96, M5 144, M1 90")] = 0,
    time_zone: Annotated[Literal["new_york", "mt5_server", "utc", "tirana"], Field(description="Clock of the candle times; mt5_server = the time axis of the MT5 charts")] = "new_york",
) -> str:
    """Live candles (Bid OHLC + tick volume) and the current quote of XAUUSD or BTCUSD from the user's IC Markets
    account, for any trading skill or chart analysis. They are the same candles as the IC Markets MT5 charts: use
    this instead of chart screenshots. The newest candle of each timeframe is the one still forming, marked *."""
    return await market_data(symbol, timeframes, bars, time_zone)


def parse_price(value):
    """'3390.00', 'approx. 3390', '3,390.00' -> 3390.0; None when there is no number."""
    m = re.search(r"\d+(?:\.\d+)?", str(value or "").replace(",", ""))
    return float(m[0]) if m else None


def map_levels(data):
    """Price alerts of a GEM 1 map: htf_liquidity_alerts[] (sweep levels) and alarms[] (chain entry levels)."""
    items = lambda key: [a for a in data.get(key) or [] if isinstance(a, dict)]  # noqa: E731
    raw = [(a.get("alert_price") or a.get("price_level"), a.get("alert_trigger"),
            a.get("label") or f"{a.get('timeframe', '')} {a.get('type', '')}", a.get("importance") or "")
           for a in items("htf_liquidity_alerts")]
    raw += [(a.get("trigger_price"), a.get("trigger_type"), a.get("label") or "alarm", "CHAIN") for a in items("alarms")]
    levels, seen = [], set()
    for price, trigger, label, importance in raw:
        price = parse_price(price)
        if price is None or trigger not in ("CROSS_UP", "CROSS_DOWN") or (price, trigger) in seen:
            continue
        seen.add((price, trigger))
        levels.append({"price": price, "trigger": trigger, "label": str(label)[:90], "importance": str(importance)})
    return levels


def level_line(lv):
    return f"{'⬆️' if lv['trigger'] == 'CROSS_UP' else '⬇️'} {lv['price']} {lv['label']} ({lv['importance']})"


def base_tf(tf):
    return "H1" if tf == "H4" else tf  # an MT5 H4 candle closes with the last H1 of its block


def closed_candle(ms, tf):
    """Start of the newest tf candle that had already closed at moment ms."""
    period = PERIOD_MIN[tf] * 60_000
    return ms // period * period - period


@tool(annotations=WRITE)
async def gem1_save_map(
    symbol: Annotated[Literal["XAUUSD", "BTCUSD"], Field(description="The asset this map is for")],
    map_json: Annotated[str, Field(description="The whole Strategic JSON block, exactly as emitted")],
) -> str:
    """GEM 1 mapper only: save the Strategic JSON so GEM 2 loads it with gem1_get_map (no copy-paste), and watch
    every htf_liquidity_alerts[] and alarms[] level: the user gets a Telegram alert when price reaches one.
    A new map replaces the symbol's previous map and its GEM 2 WAIT."""
    try:
        data = json.loads(map_json[map_json.index("{"):map_json.rindex("}") + 1])
    except ValueError as e:
        raise ValueError(f"map_json must hold the Strategic JSON object ({e})") from None
    if not isinstance(data, dict):
        raise ValueError("map_json must hold the Strategic JSON object")
    levels = map_levels(data)
    _, bid, _ = await quote(symbol)
    ct.extremes.pop(ct.symbols.get(symbol), None)  # ticks from before the map do not count
    for lv in levels:  # like an MT5 cross alert: armed while price is on the near side of the level
        lv["armed"] = bid is not None and ((bid < lv["price"]) if lv["trigger"] == "CROSS_UP" else (bid > lv["price"]))
        lv["hit"] = None
    state["maps"][symbol] = {"saved": now_ms(), "map": data, "levels": levels}
    state["waits"].pop(symbol, None)  # a WAIT belongs to the thesis of the old map
    save()
    beyond = [lv for lv in levels if not lv["armed"]]
    await telegram(f"🗺 GEM1 · {symbol} — harta u ruajt, {len(levels)} nivele në monitorim\n"
                   + "\n".join(level_line(lv) + ("" if lv["armed"] else " · çmimi është tashmë përtej") for lv in levels)
                   + f"\n\nGEM 2 e merr vetë hartën: @gem-2-execution {symbol}")
    return (f"Map saved for {symbol}: {len(levels)} levels watched; the user gets a Telegram alert when price reaches "
            f"one. GEM 2 loads the map with gem1_get_map." + (
                f" Already beyond the price (alert only after price comes back): {', '.join(str(lv['price']) for lv in beyond)}."
                if beyond else ""))


@tool
async def gem1_get_map(symbol: Annotated[Literal["XAUUSD", "BTCUSD"], Field(description="The asset")]) -> str:
    """GEM 2 executor only: the latest GEM 1 Strategic JSON of the symbol — use it as INPUT A instead of asking the
    user to paste it — with the mapped levels price has reached since, and the last WAIT."""
    m = state["maps"].get(symbol)
    if not m:
        raise ValueError(f"No GEM 1 map saved for {symbol} yet: run the mapper first (@gem-1-mapper {symbol}).")
    hours = (now_ms() - m["saved"]) / 3_600_000
    lines = [f"GEM 1 map of {symbol}, saved {at(m['saved'], TIRANA, '%Y-%m-%d %H:%M')} Tirana ({hours:.1f} h ago)."]
    lines += [f"Reached since: {lv['label']} @ {lv['price']} ({lv['trigger']}) at "
              f"{at(lv['hit']['at'], TIRANA, '%m-%d %H:%M')} Tirana, bid {lv['hit']['bid']}"
              for lv in m["levels"] if lv["hit"]] or ["No mapped level reached yet."]
    if w := state["waits"].get(symbol):
        lines.append(f"Last WAIT: {w['tf']} body close {w['side']} {w['level']} — " + (
            f"MET at {at(w['met']['at'], TIRANA, '%m-%d %H:%M')} Tirana, close {w['met']['close']}"
            if w["status"] == "met" else "still waiting"))
    return "\n".join(lines + ["", "Strategic JSON (INPUT A):", json.dumps(m["map"], ensure_ascii=False)])


@tool(annotations=WRITE)
async def gem2_watch_wait(
    symbol: Annotated[Literal["XAUUSD", "BTCUSD"], Field(description="The asset")],
    timeframe: Annotated[Literal["H4", "H1", "M15", "M5", "M1"], Field(description="Timeframe of the WAIT candle")],
    side: Annotated[Literal["above", "below"], Field(description="Body close ABOVE or BELOW the level")],
    level: Annotated[float, Field(description="The WAIT price")],
    why: Annotated[str, Field(description="The WAIT 'Why' line")] = "",
) -> str:
    """GEM 2 executor only: watch the single WAIT condition — a body close above/below a price on one timeframe —
    and send the user a Telegram alert when that candle closes. Replaces the symbol's previous WAIT."""
    await ct.symbol(symbol)
    now = now_ms()
    fetched = LAST_FETCH.get(symbol, 0)
    since = fetched if now - fetched < 30 * 60_000 else now  # candles closing after the analysed data count
    state["waits"][symbol] = {"tf": timeframe, "side": side, "level": level, "why": why.strip(), "created": now,
                              "status": "active", "checked": closed_candle(since, base_tf(timeframe))}
    save()
    await telegram(f"⏳ GEM2 · {symbol} — WAIT: {timeframe} body close {SIDE_AL[side]} {level}"
                   + (f"\n{why.strip()}" if why.strip() else ""))
    return f"WAIT saved: the user gets a Telegram alert when a {timeframe} candle body closes {side} {level}."


async def check_levels(symbol, m, now):
    pending = [lv for lv in m["levels"] if not lv["hit"]]
    if not pending:
        return
    sid, _ = await ct.symbol(symbol)
    bid = ct.prices.get(sid, {}).get("bid")
    lo, hi = ct.extremes.pop(sid, (bid, bid))  # every tick since the last check
    if lo is None:
        return
    for lv in pending:
        up = lv["trigger"] == "CROSS_UP"
        lv["armed"] = lv["armed"] or ((lo < lv["price"]) if up else (hi > lv["price"]))
        if lv["armed"] and ((hi >= lv["price"]) if up else (lo <= lv["price"])) and state["maps"].get(symbol) is m:
            lv["hit"] = {"at": now, "bid": hi if up else lo}
            save()
            await telegram(f"🔔 GEM1 · {symbol} — niveli u prek\n{level_line(lv)}\nbid {lv['hit']['bid']} · {at(now)} Tiranë"
                           f"\n\n👉 Në Gemini shkruaj: @gem-2-execution {symbol}")


async def check_wait(symbol, w, now):
    tf = base_tf(w["tf"])
    last = closed_candle(now - 3000, tf)  # 3 s grace for the last ticks
    if last <= w["checked"]:
        return
    count = min(500, (last - w["checked"]) // (PERIOD_MIN[tf] * 60_000) + 2)  # also catches up after a restart
    for t, _, _, _, close, _ in await ct.bars(symbol, tf, count):
        block_end = w["tf"] != "H4" or server_time(t).hour % 4 == 3
        crossed = (close > w["level"]) if w["side"] == "above" else (close < w["level"])
        if w["checked"] < t <= last and block_end and crossed and state["waits"].get(symbol) is w:
            w.update(status="met", met={"at": now, "close": close})
            save()
            return await telegram(f"✅ GEM2 · {symbol} — WAIT u plotësua\n{w['tf']} u mbyll {SIDE_AL[w['side']]} {w['level']}: "
                                  f"close {close} · {at(t + PERIOD_MIN[tf] * 60_000)} Tiranë"
                                  f"\n\n👉 Në Gemini shkruaj: @gem-2-execution {symbol}")
    w["checked"] = last
    save()


async def watch():
    """GEM exception: mapped levels every 2 s (with every tick in between), WAIT closes once per candle."""
    while True:
        await asyncio.sleep(2)
        if not ct.ready.is_set():
            continue
        now = now_ms()
        jobs = [(check_levels, s, m) for s, m in state["maps"].items()]
        jobs += [(check_wait, s, w) for s, w in state["waits"].items() if w["status"] == "active"]
        for check, symbol, item in jobs:
            try:
                await check(symbol, item, now)
            except Exception as e:
                log.warning("%s %s failed: %s", check.__name__, symbol, e)


async def warm_up():
    """Subscribe both assets once connected, so the first answer already has the forming candles."""
    await ct.ready.wait()
    for s in SYMBOLS:
        try:
            await ct.symbol(s)
        except Exception as e:
            log.warning("warm-up %s: %s", s, e)


@mcp.custom_route("/health", methods=["GET"])
async def health(request):
    return JSONResponse({"ctrader": "connected" if ct.ready.is_set() else "disconnected"})


async def main():
    required = ("MCP_SECRET", "CTRADER_CLIENT_ID", "CTRADER_CLIENT_SECRET", "CTRADER_ACCESS_TOKEN", "CTRADER_REFRESH_TOKEN")
    if missing := [k for k in required if not env(k)]:
        raise SystemExit("Missing environment variables: " + ", ".join(missing))
    secret = env("MCP_SECRET")
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,}", secret):
        raise SystemExit("MCP_SECRET must be 20+ characters of letters, digits, - or _ (it is part of the URL)")
    cid = env("CTRADER_CLIENT_ID")  # not a secret (it appears in OAuth links); the shape explains auth failures
    log.info("cTrader client id %s…%s, %d chars, %s", cid[:6], cid[-3:], len(cid),
             "format ok" if re.fullmatch(r"\d+_[A-Za-z0-9]+", cid) else "UNEXPECTED format (expected 12345_abc…)")
    app = mcp.streamable_http_app(streamable_http_path=f"/mcp/{secret}", stateless_http=True, json_response=True,
                                  host="0.0.0.0")
    # access_log off: every request line would print the secret URL into the logs
    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=int(env("PORT", "8080")), access_log=False))
    tasks = [asyncio.create_task(c) for c in (ct.run(), warm_up(), watch())]
    try:
        await server.serve()
    finally:
        for t in tasks:
            t.cancel()


if __name__ == "__main__":
    asyncio.run(main())
