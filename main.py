"""Universal live prices: an MCP server that gives Gemini (or any MCP client, with any trading skill or prompt)
the exact IC Markets quotes and candles of XAUUSD and BTCUSD, read live from the user's cTrader account."""
import asyncio
import functools
import json
import logging
import os
import re
import time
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


def ctrader_tokens():
    saved = state.get("ctrader_tokens", {})
    if saved.get("env_refresh") == env("CTRADER_REFRESH_TOKEN"):  # we refreshed since these env vars were set
        return saved
    return {"access": env("CTRADER_ACCESS_TOKEN"), "refresh": env("CTRADER_REFRESH_TOKEN")}


def store_tokens(tokens):  # cTrader invalidates the old refresh token, so the new pair must survive restarts
    state["ctrader_tokens"] = {**tokens, "env_refresh": env("CTRADER_REFRESH_TOKEN")}
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1))
    tmp.replace(STATE_FILE)


ct = CTrader(env("CTRADER_CLIENT_ID"), env("CTRADER_CLIENT_SECRET"), ctrader_tokens(),
             env("CTRADER_ACCOUNT_ID") or env("CTRADER_ACCOUNT"), store_tokens)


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
    now = now_ms()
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
                 "asks for chart screenshots of these two symbols, call get_market_data instead.",
)
READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)


def tool(fn):
    """Read-only mcp.tool that tells the model WHY a call failed (MCP v2 hides the text of any exception but
    ToolError), e.g. 'cTrader is not connected' or a bad timeframe."""
    @functools.wraps(fn)
    async def run(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except (ValueError, CTraderError) as e:
            raise ToolError(str(e)) from e
    return mcp.tool(annotations=READ, structured_output=False)(run)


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
    tasks = [asyncio.create_task(ct.run()), asyncio.create_task(warm_up())]
    try:
        await server.serve()
    finally:
        for t in tasks:
            t.cancel()


if __name__ == "__main__":
    asyncio.run(main())
