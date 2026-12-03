"""Universal live prices: an MCP server that gives Gemini (or any MCP client, with any trading skill or prompt)
the exact IC Markets quotes and candles of XAUUSD and BTCUSD, read live from the user's cTrader account, with the
liquidity levels computed exactly from those candles. It never trades. Its other jobs, for the ILOS skill: watch a
plan's entry zone and send the user one Telegram message, HYR TANI with SL and TPs, when the entry confirms; and log
every plan, entry and NO TRADE silently for one Telegram report on Sunday evening."""
import asyncio
import difflib
import functools
import hashlib
import json
import logging
import os
import re
import time
import urllib.parse
import urllib.request
from collections import Counter
from types import SimpleNamespace
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field
from starlette.applications import Starlette
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route

import core
import live
from core import aggregate, bucket, ny_ms, server_time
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
LEVEL_TFS = ("W1", "D1", "H4", "H1", "M15", "M5")  # timeframes that get computed liquidity levels
PLAN_HOURS = {"W1": 24, "D1": 24, "H4": 24, "H1": 24, "M15": 6, "M5": 6}  # how long a plan waits for its entry, by zone
TRIGGER_TF = {"XAUUSD": "M1", "BTCUSD": "M5"}  # entry trigger timeframe; BTC's M1 is too noisy (deep research)
WICK_SHARE = 0.4  # a rejection candle's wick against the trade, as a share of its range (the user's 20:22 had 0.45)
ORIGIN_BARS = 1000  # M5 candles (~3.5 days) searched for the fresh supply / demand that refines a zone
QM_BARS = 60  # trigger candles after an entry's wick in which its Quasimodo must break structure
QM_LIMIT_HOURS = 2  # an unfilled QM limit is cancelled after this long
SESSIONS = (("Asia 20:00–00:00", 3, 7), ("London 02:00–05:00", 9, 12), ("NY AM 07:00–10:00", 14, 17))  # h after 17:00 NY
LEVELS_HEADER = """## LEVELS — computed exactly from the candles above: use these prices as they are
Swing = a candle whose high (low) is beyond the 2 candles before and after it. Untouched = no later candle traded
beyond it: resting liquidity, BSL above and SSL below the price. EQ×n = untouched swings within 0.1 ATR of each other
(equal highs / lows). FVG = the gap between candle 1 and candle 3, labelled with the middle candle; open = not fully
filled since. Liquidity event = the first candle that traded beyond a swing: SWEEP = its wick went beyond and it closed
back inside; BREAK = it closed beyond (BOS / MSS). Order block = the last opposite candle (last up-close before a down
leg, last down-close before an up leg) up to the extreme of a leg that made a BREAK, as its full low–high with its
open; untouched / tapped = whether price has come back into it since the break. Breaker = an order block a later
candle closed through: it now works the other way (a broken bearish OB is bullish support, a broken bullish OB is
bearish resistance)."""
DATA = Path(env("DATA_DIR", "data"))
STATE_FILE = DATA / "state.json"


def load_state():
    try:
        return json.loads(STATE_FILE.read_text())
    except FileNotFoundError:
        return {}


state = {k: v for k, v in load_state().items()
         if k in ("ctrader_tokens", "setups", "telegram_checked", "journal", "last_report", "hybrid", "spreads",
                  "hybrid_report")}
state.setdefault("setups", {})  # symbol -> ILOS plan waiting for its entry confirmation
state.setdefault("journal", [])  # every ILOS plan, entry and NO TRADE, for the Sunday-evening report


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
    """-> True when Telegram took the message."""
    log.info("telegram: %s", text.splitlines()[0][:200])
    token, chat = env("TELEGRAM_BOT_TOKEN"), env("TELEGRAM_CHAT_ID")
    if not (token and chat):
        log.warning("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set: message not sent")
        return False
    body = json.dumps({"chat_id": chat, "text": text[:4000], "disable_web_page_preview": True}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", body,
                                 {"Content-Type": "application/json"})
    for attempt in range(3):  # an entry alert must not be lost to one network hiccup
        try:
            await asyncio.to_thread(lambda: urllib.request.urlopen(req, timeout=20).close())
            return True
        except Exception as e:
            log.error("telegram attempt %d failed: %s", attempt + 1, e)
            await asyncio.sleep(5)
    return False


def now_ms():
    return int(time.time() * 1000)


def at(ms, tz=TIRANA, fmt="%H:%M"):
    return datetime.fromtimestamp(ms / 1000, tz).strftime(fmt)


def stamp(ms, zone):
    """Candle open time as MM-DD HH:MM in the chosen zone."""
    tz = ZONES[zone][1]
    return (server_time(ms) if tz is None else datetime.fromtimestamp(ms / 1000, tz)).strftime("%m-%d %H:%M")


def clock(ms):
    return (f"{at(ms, timezone.utc, '%Y-%m-%d %H:%M')} UTC · {at(ms)} Tirana · {at(ms, NY)} New York "
            f"({at(ms, NY, '%a')}) · {server_time(ms):%H:%M} MT5 server")


def label(start, tf, zone):
    if tf == "D1":
        return start.strftime("%m-%d %a")  # the trading day
    if tf == "W1":
        return start.strftime("week %Y-%m-%d")  # its Monday
    if tf == "MN1":
        return start.strftime("%Y-%m")
    return stamp(ny_ms(start), zone)  # H4: open time in the chosen zone


def live_close(rows, minutes, bid, now):
    """The newest bar may still be open: its close is the current bid (bars are Bid prices)."""
    if rows and bid and rows[-1][0] + minutes * 60_000 > now:
        t, o, h, l, _, v = rows[-1]
        rows = rows[:-1] + [(t, o, max(h, bid), min(l, bid), bid, v)]
    return rows


def day_levels(h1, now, num):
    """Today's open/high/low, PDH/PDL, PWH/PWL, the New York midnight open and today's sessions, from H1."""
    days, weeks = aggregate(h1, "D1"), aggregate(h1, "W1")
    if not days:
        return []
    key, o, h, l = days[-1][:4]
    line = f"Day {key:%m-%d} (opens 17:00 New York): open {num(o)} · high {num(h)} · low {num(l)}"
    if len(days) > 1:
        line += f" | PDH {num(days[-2][2])} · PDL {num(days[-2][3])}"
    if len(weeks) > 1:
        line += f" | PWH {num(weeks[-2][2])} · PWL {num(weeks[-2][3])}"
    out, bars = [line], {t: (op, hi, lo) for t, op, hi, lo, *_ in h1}
    if midnight := bars.get(ny_ms(key, 7)):
        out.append(f"New York midnight open (00:00): {num(midnight[0])}")
    ranges = []
    for name, a, b in SESSIONS:
        if inside := [v for t, v in bars.items() if ny_ms(key, a) <= t < ny_ms(key, b)]:
            ranges.append(f"{name} H {num(max(v[1] for v in inside))} L {num(min(v[2] for v in inside))}"
                          + (" (in progress)" if now < ny_ms(key, b) else ""))
    if ranges:
        out.append(f"Sessions {key:%m-%d} (New York time): " + " · ".join(ranges))
    return out


def tf_levels(tf, rows, price, num):
    """Untouched swings (BSL/SSL, equal highs/lows), open FVGs and the last liquidity events of one timeframe.
    rows: (label, open, high, low, close, volume, forming), oldest first."""
    closed = [r for r in rows if not r[6]][-14:]
    if len(rows) < 5 or not closed:
        return []
    n, size = len(rows), sum(r[2] - r[3] for r in closed) / len(closed)  # ATR14 as the average range
    lo_after, hi_after, lo, hi = [0.0] * n, [0.0] * n, float("inf"), float("-inf")
    for i in range(n - 1, -1, -1):  # lowest low / highest high of the candles after i
        lo_after[i], hi_after[i] = lo, hi
        lo, hi = min(lo, rows[i][3]), max(hi, rows[i][2])
    pools, events, breaks = {"BSL": [], "SSL": []}, [], []
    for i in range(2, n - 2):
        for kind, up, p in (("BSL", True, rows[i][2]), ("SSL", False, rows[i][3])):
            near = [r[2] if up else r[3] for r in rows[i - 2:i + 3]]
            if p != (max(near) if up else min(near)) or p in near[:2]:
                continue  # not a swing; of equal extremes only the first counts
            j = next((j for j in range(i + 1, n) if (rows[j][2] > p if up else rows[j][3] < p)), None)
            if j is None:
                pools[kind].append((p, rows[i][0]))
            else:
                beyond = rows[j][4] > p if up else rows[j][4] < p
                events.append((j, f"{rows[j][0]} {'BREAK' if beyond else 'SWEEP'} {'up' if up else 'down'} through "
                                  f"{kind} {num(p)} (swing {rows[i][0]})" + (" — candle still forming" if rows[j][6] else "")))
                if beyond and not rows[j][6]:
                    breaks.append((i, j, up))

    def dist(bottom, top):
        return 0 if bottom <= price <= top else min(abs(price - bottom), abs(price - top))

    def zone_state(bottom, top, support, start):
        """How a zone held from candle `start` on: (status, index of the first close through it or None)."""
        end = next((x for x in range(start, n) if (rows[x][4] < bottom if support else rows[x][4] > top)), None)
        seen = rows[start:end] if end is not None else rows[start:]
        if support:
            reach = min((r[3] for r in seen), default=float("inf"))
            return (f"tapped to {num(max(reach, bottom))}" if reach <= top else "untouched"), end
        reach = max((r[2] for r in seen), default=float("-inf"))
        return (f"tapped to {num(min(reach, top))}" if reach >= bottom else "untouched"), end

    origin = {}  # order block candle -> (first break it led to, bullish?)
    for i, j, up in breaks:  # the leg that broke the swing: its extreme, then the last opposite candle up to it
        span = range(i + 1, j + 1)
        m = min(span, key=lambda x: rows[x][3]) if up else max(span, key=lambda x: rows[x][2])
        k = next((x for x in range(m, i, -1) if (rows[x][4] < rows[x][1] if up else rows[x][4] > rows[x][1])), None)
        if k is not None and (k not in origin or j < origin[k][0]):
            origin[k] = (j, up)
    blocks, breakers = [], []
    for k, (j, up) in sorted(origin.items()):
        bottom, top, side = rows[k][3], rows[k][2], "bullish" if up else "bearish"
        status, end = zone_state(bottom, top, up, j + 1)  # a bullish order block is support
        if end is None:
            blocks.append((dist(bottom, top), f"{side} {num(bottom)}–{num(top)} open {num(rows[k][1])} [{rows[k][0]}] {status}"))
            continue
        status, gone = zone_state(bottom, top, not up, end + 1)  # closed through: it now works the other way
        if gone is None:
            breakers.append((dist(bottom, top), f"{'bearish' if up else 'bullish'} {num(bottom)}–{num(top)} "
                             f"[{side} OB {rows[k][0]}, closed through {rows[end][0]}] {status}"
                             + (" — candle still forming" if rows[end][6] else "")))

    def show(levels, below):  # nearest first; neighbours within 0.1 ATR are one equal-highs/lows cluster
        groups = []
        for p, t in sorted(levels, reverse=below):
            if groups and abs(p - groups[-1][-1][0]) <= 0.1 * size:
                groups[-1].append((p, t))
            else:
                groups.append([(p, t)])
        return " · ".join("/".join(num(p) for p, _ in g) + (f" EQ×{len(g)}" if len(g) > 1 else "")
                          + f" [{', '.join(t for _, t in g)}]" for g in groups[:5]) or "none"

    gaps = []
    for i in range(2, n - (1 if rows[-1][6] else 0)):  # the third candle must be closed
        a, c = rows[i - 2], rows[i]
        for side, bottom, top, fill in (("bullish", a[2], c[3], lo_after[i]), ("bearish", c[2], a[3], hi_after[i])):
            if top - bottom < 0.1 * size or top <= bottom:
                continue
            bull = side == "bullish"
            if fill <= bottom if bull else fill >= top:
                continue  # fully filled since
            status = f"partly filled to {num(fill)}" if (fill < top if bull else fill > bottom) else "untouched"
            gaps.append((dist(bottom, top), f"{side} {num(bottom)}–{num(top)} CE {num((bottom + top) / 2)} "
                                            f"[{rows[i - 1][0]}] {status}"))
    nearest = lambda items, count: " · ".join(g for _, g in sorted(items)[:count]) or "none"  # noqa: E731
    return [f"{tf} (ATR14 {num(size)})",
            f"  BSL above — untouched swing highs: {show(pools['BSL'], False)}",
            f"  SSL below — untouched swing lows: {show(pools['SSL'], True)}",
            f"  Open FVGs, nearest first: {nearest(gaps, 4)}",
            f"  Order blocks, nearest first: {nearest(blocks, 3)}",
            f"  Breakers, nearest first: {nearest(breakers, 3)}",
            "  Last liquidity events: " + (" · ".join(e for _, e in sorted(events)[-5:]) or "none")]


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


async def market_data(symbol, timeframes, bars, zone, levels=True):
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
    h1, found = [], {}
    if need := max([want[t] * BUILT[t] + BUILT[t] for t in want if t in BUILT] + [want.get("H1", 0)]):
        h1 = live_close(await ct.bars(symbol, "H1", need), 60, bid, now)
    for tf in tfs:
        if tf in BUILT:
            current = bucket(now, tf)
            rows = [(label(k, tf, zone), *ohlcv, k == current) for k, *ohlcv in aggregate(h1, tf)[-want[tf]:]]
        else:
            raw = h1 if tf == "H1" else live_close(await ct.bars(symbol, tf, want[tf]), PERIOD_MIN[tf], bid, now)
            rows = [(stamp(t, zone), *ohlcv, t + PERIOD_MIN[tf] * 60_000 > now) for t, *ohlcv in raw[-want[tf]:]]
        found[tf] = rows
        out += ["", f"## {tf} — {len(rows)} candles", "time,open,high,low,close,volume"]
        out += [f"{k},{num(o)},{num(h)},{num(l)},{num(c)},{v}{'*' if live else ''}" for k, o, h, l, c, v, live in rows]
    if not levels:
        return "\n".join(out)
    levels = day_levels(h1, now, num) if h1 else []
    for tf in LEVEL_TFS:
        if found.get(tf):
            levels += tf_levels(tf, found[tf], bid or found[tf][-1][4], num)
    return "\n".join(out + (["", LEVELS_HEADER, *levels] if levels else []))


mcp = MCPServer(
    "IC Markets Live Data",
    instructions="Exact live market data of XAUUSD (gold) and BTCUSD (bitcoin) from the user's IC Markets account, "
                 "for any trading skill or prompt. get_prices gives the current quotes; get_market_data gives candles "
                 "from MN1 down to M1 plus the liquidity levels computed exactly from them (untouched swing highs and "
                 "lows, equal highs/lows, open FVGs, session ranges, PDH/PDL, PWH/PWL, sweeps and breaks). They are the "
                 "same candles as the user's IC Markets MT5 charts, so when a skill asks for chart screenshots of these "
                 "two symbols, call get_market_data instead. Use watch_setup and log_no_trade only when the active skill "
                 "says so (ILOS).",
)
# The same data with no method in it, for an AI that analyses on its own (/raw/<MCP_SECRET>): quotes and candles,
# no LEVELS, no ICT words, no ILOS tools.
raw = MCPServer(
    "IC Markets Raw Data",
    instructions="Live market data of any symbol of the user's IC Markets account (gold, crypto, forex, indices...): "
                 "the current quotes and the candles, the same as the user's MT5 charts. Raw data only.",
)
READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)
SYMBOL = Annotated[Literal["XAUUSD", "BTCUSD"], Field(description="XAUUSD (gold) or BTCUSD (bitcoin)")]


def tool(fn=None, annotations=READ, on=None, name=None):
    """mcp.tool (or the `on` server's) that tells the model WHY a call failed (MCP v2 hides the text of any
    exception but ToolError), e.g. 'cTrader is not connected' or a bad timeframe."""
    def register(fn):
        @functools.wraps(fn)
        async def run(*args, **kwargs):
            try:
                return await fn(*args, **kwargs)
            except (ValueError, CTraderError) as e:
                raise ToolError(str(e)) from e
        return (on or mcp).tool(name=name, annotations=annotations, structured_output=False)(run)
    return register(fn) if fn else register


@tool
async def get_prices() -> str:
    """Exact live prices right now for XAUUSD (gold) and BTCUSD (bitcoin) from the user's IC Markets account:
    bid, ask and spread, with the current time in UTC, Tirana, New York and MT5 server time. Use this, never a
    web search, for these prices."""
    now = now_ms()
    return "\n".join([f"IC Markets live quotes · {clock(now)}"] + [quote_line(s, *await quote(s)) for s in SYMBOLS])


@tool
async def get_market_data(
    symbol: Annotated[Literal["XAUUSD", "BTCUSD"], Field(description="XAUUSD (gold) or BTCUSD (bitcoin)")],
    timeframes: Annotated[str, Field(description="Comma list from MN1,W1,D1,H4,H1,M30,M15,M5,M1")] = "D1,H4,H1,M15,M5,M1",
    bars: Annotated[int, Field(ge=0, le=2000, description="Candles per timeframe (M1 back to ~33 h at 2000); 0 = MN1 12, W1 26, D1 40, H4 60, H1 72, M30 96, M15 96, M5 144, M1 90")] = 0,
    time_zone: Annotated[Literal["new_york", "mt5_server", "utc", "tirana"], Field(description="Clock of the candle times; mt5_server = the time axis of the MT5 charts")] = "new_york",
) -> str:
    """Live candles (Bid OHLC + tick volume) and the current quote of XAUUSD or BTCUSD from the user's IC Markets
    account, for any trading skill or chart analysis. They are the same candles as the IC Markets MT5 charts: use
    this instead of chart screenshots, and never search the web for these prices or levels (web pages quote other
    feeds, and older). The newest candle of each timeframe is the one still forming, marked *. A LEVELS section
    follows, computed exactly from these candles: day, week and session highs/lows, the New York midnight open,
    and per W1/D1/H4/H1/M15/M5 the untouched swing highs (BSL) and lows (SSL), equal highs/lows, open FVGs, order
    blocks, breakers and the last sweeps / breaks."""
    return await market_data(symbol, timeframes, bars, time_zone)


DAY = 86_400_000
TRADE_DAYS = 7  # a logged trade is followed until SL, its last TP, or this many days


def journal_add(kind, symbol, side, **fields):
    """A new line of the user's trading journal; it only feeds the Sunday-evening report."""
    jid = max([now_ms()] + [e["id"] + 1 for e in state["journal"]])
    e = {"id": jid, "kind": kind, "symbol": symbol, "side": side, "created": now_ms(), **fields}
    state["journal"].append(e)
    return e


def journal_entry(jid):
    return next((e for e in state["journal"] if e["id"] == jid), None)


def enter(e, price, spread, when):
    """The journal line becomes a trade, followed silently on closed M1 candles until SL or its last TP."""
    e.update(status="entered", entry=price, spread=spread, entered=when, checked=(when // 60_000 + 1) * 60_000,
             hits=[None] * len(e["tps"]), sl_hit=None)


@tool(annotations=WRITE)
async def watch_setup(
    symbol: SYMBOL,
    side: Annotated[Literal["sell", "buy"], Field(description="SELL or BUY of the ILOS plan")],
    zone_low: Annotated[float, Field(gt=0, description="Entry Zone low")],
    zone_high: Annotated[float, Field(gt=0, description="Entry Zone high")],
    zone_timeframe: Annotated[Literal["W1", "D1", "H4", "H1", "M15", "M5"], Field(description="Timeframe of the Entry Zone's PDA")],
    stop_loss: Annotated[float, Field(gt=0, description="STOP LOSS")],
    tp1: Annotated[float, Field(gt=0, description="TP1")],
    tp2: Annotated[float, Field(ge=0, description="TP2; 0 = none")] = 0.0,
    tp3: Annotated[float, Field(ge=0, description="TP3; 0 = none")] = 0.0,
    zone_type: Annotated[Literal["OB", "FVG", "breaker", "other"], Field(description="PDA type of the Entry Zone")] = "other",
    conviction: Annotated[Literal["A", "B", "C", ""], Field(description="Module 07.C conviction, if rated")] = "",
    confirmed: Annotated[bool, Field(description="True when Zero Float is CONFIRMED (Module 07 entry now)")] = False,
    entry: Annotated[float, Field(ge=0, description="With confirmed=true: the Module 07 entry price")] = 0.0,
) -> str:
    """Only when the active skill says so (ILOS). confirmed=false is the PLAN while Zero Float waits for price: watch
    the Entry Zone and send the user ONE Telegram message, HYR TANI with SL and TP1-TP3, at the refined entry: the
    bot finds the fresh M5 supply (demand for a BUY) inside the zone, untouched when the plan was made, and waits
    for an M1 candle (M5 for BTCUSD) to reject it with a wick and close back inside it. HYR TANI carries the trade's
    own SL just beyond that wick and TP1 at the last swing, then the plan's targets. The plan fails only when an M5
    candle closes beyond its stop loss (a wick beyond the zone is a sweep). If the reaction then forms a Quasimodo,
    the user also gets one SELL/BUY LIMIT at its shoulder, SL beyond the head; every trade sends a message at each
    TP (at TP1: move the stop to break-even), at the stop and at break-even. Nothing is sent either if the stop level trades first, TP1
    is reached before the entry, or the plan expires (24 h; 6 h for M15/M5 zones); a new plan replaces the symbol's
    previous one.
    confirmed=true is a Zero Float CONFIRMED entry. The analysis took time, so the bot judges it at the live price:
    still within a third of the stop distance from `entry` -> HYR TANI now at the live price; further away -> it waits,
    like a plan, for price to come back into the zone and confirm again. Both are followed silently for the user's
    weekly report on Sunday evening."""
    sell = side == "sell"
    tps = [tp1] + [t for t in (tp2, tp3) if t]
    chain = [stop_loss, zone_high, zone_low, *tps] if sell else [stop_loss, zone_low, zone_high, *tps]
    if not all(a > b if sell else a < b for a, b in zip(chain, chain[1:])):
        raise ValueError("a SELL needs stop_loss > zone_high > zone_low > tp1 > tp2 > tp3" if sell else
                         "a BUY needs stop_loss < zone_low < zone_high < tp1 < tp2 < tp3")
    digits, bid, ask = await quote(symbol)
    if not (bid and ask):
        raise ValueError(f"No live {symbol} quote yet (market closed?)")
    if bid <= tp1 if sell else bid >= tp1:
        raise ValueError(f"Bid {bid} is already beyond TP1 {tp1}: the move has gone, analyse again")
    if ask >= stop_loss if sell else bid <= stop_loss:
        raise ValueError(f"Price is already beyond the stop loss {stop_loss}: analyse again")
    if entry and not (stop_loss > entry > tp1 if sell else stop_loss < entry < tp1):
        raise ValueError("the entry must lie between the stop loss and TP1")
    if (old := state["setups"].pop(symbol, None)) and (oe := journal_entry(old.get("journal"))) and oe["status"] == "waiting":
        oe["status"] = "replaced"  # the newest ILOS answer for the symbol is the only one watched
    e = journal_add("confirmed" if confirmed else "plan", symbol, side, zone_tf=zone_timeframe, zone_type=zone_type,
                    conviction=conviction, sl=stop_loss, tps=tps, status="waiting")
    price = bid if sell else ask
    if confirmed and (not entry or (entry - price if sell else price - entry) <= abs(stop_loss - entry) / 3):
        enter(e, price, ask - bid, now_ms())  # still at the entry: go now, at the live price
        save()
        await send_hyr(symbol, side, price, stop_loss, tps, digits, "ILOS: CONFIRMED")
        return f"HYR TANI sent to the user at the live price {price}."
    state["setups"][symbol] = {"side": side, "zone_low": zone_low, "zone_high": zone_high, "zone_tf": zone_timeframe,
                               "hours": PLAN_HOURS[zone_timeframe],
                               "sl": stop_loss, "tps": tps, "created": e["created"], "journal": e["id"]}
    save()
    if confirmed:
        return (f"Price {price} has already moved more than a third of the stop distance from the entry {entry}: no chase. "
                "The bot waits for price to come back into the zone and confirm inside it, then sends HYR TANI.")
    return (f"Plan saved: {side.upper()} {symbol}, zone {zone_low}-{zone_high}, SL {stop_loss}, TP {' / '.join(map(str, tps))}. "
            "The user gets one Telegram message, HYR TANI, when price reaches the zone, confirms inside it and retraces "
            "into the fair value gap.")


@tool(annotations=WRITE)
async def log_no_trade(
    symbol: SYMBOL,
    side: Annotated[Literal["sell", "buy", "none"], Field(description="Direction of the DOL ILOS expects; none = no direction")] = "none",
    dol: Annotated[float, Field(ge=0, description="The DOL price; 0 = none")] = 0.0,
) -> str:
    """Only when the active skill says so (ILOS NO TRADE): log it for the user's weekly report. With a DOL, the bot
    checks silently whether price reaches it within 24 h, a move ILOS stayed out of. Sends nothing."""
    watching = side != "none" and dol > 0
    journal_add("no_trade", symbol, side, dol=dol, dol_hit=None, status="watching" if watching else "done",
                checked=(now_ms() // 60_000 + 1) * 60_000)
    save()
    return "NO TRADE logged for the weekly report."


async def send_hyr(symbol, side, price, sl, tps, digits, why, limit=False):
    num = lambda x: f"{x:.{digits}f}"  # noqa: E731
    head = f"{side.upper()} LIMIT — {symbol}\nLimit" if limit else f"HYR TANI — {side.upper()} {symbol}\nÇmimi"
    await telegram(f"🎯 {head}: {num(price)}\nSL: {num(sl)}\n"
                   + " · ".join(f"TP{i}: {num(t)}" for i, t in enumerate(tps, 1)) + f"\n({why})")


def last_swing_low(bars, before):
    """The most recent three-candle swing low before index `before`: a low under the lows on both sides."""
    for i in range(before - 1, 0, -1):
        if bars[i][3] < bars[i - 1][3] and bars[i][3] < bars[i + 1][3]:
            return bars[i][3]
    return None


def origins(bars):
    """Supply origins, as (bottom, top, index of the candle that completed the gap): for each bearish fair value
    gap, from its far edge (the low of the candle before the displacement) up to the swing high the leg started
    from. That is where the sellers were, the drop-base-drop base or order block above the imbalance."""
    out = []
    for k in range(2, len(bars)):
        if bars[k][2] < bars[k - 2][3]:
            for i in range(k - 2, 0, -1):
                if bars[i][2] > bars[i - 1][2] and bars[i][2] > bars[i + 1][2]:
                    if bars[i][2] > bars[k - 2][3]:
                        out.append((bars[k - 2][3], bars[i][2], k))
                    break
    return out


def confluence(m5, m30, below):
    """The nearest support under `below`, in closed (SELL-oriented) candles: the top of an M5 bullish fair value
    gap, not yet filled, that holds an M30 resistance price has since closed above (resistance became support,
    RBS). Price reacts there, so a TP sits there, before the move turns against the trade."""
    rbs = [m30[i][2] for i in range(1, len(m30) - 1)
           if m30[i - 1][2] < m30[i][2] > m30[i + 1][2] and any(b[4] > m30[i][2] for b in m30[i + 1:])]
    tops = [m5[k][3] for k in range(2, len(m5))
            if m5[k - 2][2] < m5[k][3] < below and not any(b[3] <= m5[k - 2][2] for b in m5[k + 1:])
            and any(m5[k - 2][2] <= r <= m5[k][3] for r in rbs)]
    return max(tops, default=None)


async def check_setup(symbol, s, now):
    """One look at a waiting ILOS plan -> None while it waits, else how it ended: 'entered' (HYR TANI sent), or
    silently 'failed_sl', 'missed_tp1' or 'expired'. Written for a SELL; a BUY reads its candles upside down.
    The user's entry: a big zone is refined to the fresh supply inside it, and the entry is a wick rejection there.
    1. refined levels: the M5 supply origins (see origins) whose bottom lies in the zone and that price had not
       touched since they formed, when ILOS made the plan; an M15/M5 zone is also its own level;
    2. the entry: a closed trigger candle (M1; M5 for BTCUSD) reaches a level, a WICK_SHARE of its range is upper
       wick, and it closes back inside the level, never above it before. HYR TANI goes out at the live price, with
       the trade's own SL just beyond the wick; its targets, nearest first: the last swing low, the support where
       an M5 bullish gap holds an M30 resistance turned support (see confluence), then the plan's targets;
    3. the plan fails only when an M5 body closes beyond its stop loss: a wick beyond the zone is a sweep."""
    sell, tf = s["side"] == "sell", TRIGGER_TF[symbol]
    f, period, p5 = (1 if sell else -1), PERIOD_MIN[tf] * 60_000, PERIOD_MIN["M5"] * 60_000
    created = s["created"]
    if now - created > s.get("hours", 24) * 3_600_000:  # plans saved before "hours" existed were H1+ zones
        return "expired"
    m5 = await ct.bars(symbol, "M5", ORIGIN_BARS)
    bars = await ct.bars(symbol, tf, (now - created) // period + 20)
    if not sell:
        m5, bars = ([(t, -o, -lo, -hi, -c, v) for t, o, hi, lo, c, v in rows] for rows in (m5, bars))
    low, high = sorted((f * s["zone_low"], f * s["zone_high"]))
    sl, tp1 = f * s["sl"], f * s["tps"][0]
    if any(b[0] >= created and b[0] + p5 <= now and b[4] >= sl for b in m5):
        return "failed_sl"  # a body closed beyond the stop: the zone failed
    if any(b[3] <= tp1 for b in bars if b[0] + period > created):
        return "missed_tp1"  # TP1 came before the entry: the move went without us
    before = [b for b in m5 if b[0] + p5 <= created]  # the structure there when ILOS made the plan
    levels = [(bot, top, "M5") for bot, top, k in origins(before)
              if low <= bot <= high and not any(b[2] >= bot for b in before[k + 1:])]
    if s.get("zone_tf") in ("M15", "M5"):
        levels.append((low, high, s["zone_tf"]))
    mine = [x for x in range(len(bars)) if bars[x][0] >= created and bars[x][0] + period <= now]
    if not mine:
        return None
    j = mine[-1]  # the newest closed candle
    _, o, h, lo, c, _ = bars[j]
    if not h - max(o, c) >= WICK_SHARE * (h - lo) > 0:
        return None  # no rejection wick
    level = next(((bot, top, src) for bot, top, src in levels
                  if h >= bot and bot <= c <= top and not any(bars[x][4] > top for x in mine[:-1])), None)
    if level is None:
        return None  # the wick is not in a fresh level, or the candle closed outside it
    digits, bid, ask = await quote(symbol)
    price = bid if sell else ask
    stop = h + ask - bid  # the Ask reaches it when the Bid passes the wick again
    target = last_swing_low(bars, j)
    if not price or target is None or not target < f * price < stop:
        return None  # already through the wick or down at TP1: wait for the next rejection
    m30 = await ct.bars(symbol, "M30", 200)  # ~4 days of resistances that became support
    p30 = PERIOD_MIN["M30"] * 60_000
    if not sell:
        m30 = [(t, -o, -lo, -hi, -c, v) for t, o, hi, lo, c, v in m30]
    support = confluence([b for b in m5 if b[0] + p5 <= now], [b for b in m30 if b[0] + p30 <= now], f * price)
    near = sorted({target, support} - {None}, reverse=True)
    beyond = [f * x for x in s["tps"] if f * x < near[-1]]  # the plan's targets past those
    s.update(entry=price, spread=ask - bid, entered=now, sl=round(f * stop, digits), plan_tps=s["tps"],
             tps=[round(f * t, digits) for t in [*near, *beyond]], head=round(f * h, digits), head_t=bars[j][0])
    num = lambda x: f"{f * x:.{digits}f}"  # noqa: E731
    bot, top, src = level
    edges = "–".join(sorted((num(bot), num(top)), key=float))
    where = f"{'supply' if sell else 'demand'}-in e freskët {src} {edges}" if src == "M5" else f"zonën {src} {edges}"
    await send_hyr(symbol, s["side"], price, s["sl"], s["tps"], digits, f"{tf}: wick {num(h)} në {where}")
    return "entered"


async def check_qm(symbol, q, now):
    """After an entry at a refined level, its reaction can form a Quasimodo on the trigger timeframe: the shoulder
    (the last swing high before the head, lower than it), the head (the entry's wick), then a close below the low
    between them (MSS). Price tends to come back to the shoulder, and a QM touch needs no other confirmation: one
    SELL LIMIT message at the shoulder's body top, SL just beyond the head. -> None while waiting, 'armed' once
    sent (the journal follows the limit), 'void' when price takes the head or no MSS comes in QM_BARS candles."""
    sell, tf = q["side"] == "sell", TRIGGER_TF[symbol]
    f, period, p5, p30 = (1 if sell else -1), PERIOD_MIN[tf] * 60_000, 300_000, 1_800_000
    if now - q["head_t"] > QM_BARS * period:
        return "void"
    bars = await ct.bars(symbol, tf, (now - q["head_t"]) // period + 40)
    if not sell:
        bars = [(t, -o, -lo, -hi, -c, v) for t, o, hi, lo, c, v in bars]
    head = f * q["head"]
    i = next((x for x, b in enumerate(bars) if b[0] == q["head_t"]), None)
    if i is None or i < 2:
        return None
    if any(b[2] > head for b in bars[i + 1:]):
        return "void"  # price took the head
    sh = next((x for x in range(i - 1, 0, -1) if bars[x - 1][2] < bars[x][2] > bars[x + 1][2] and bars[x][2] < head),
              None)
    if sh is None:
        return "void"
    low1 = min(b[3] for b in bars[sh:i + 1])  # the low between the shoulder and the head
    if not any(bars[x][0] + period <= now and bars[x][4] < low1 for x in range(i + 1, len(bars))):
        return None  # no MSS yet
    limit = max(bars[sh][1], bars[sh][4])  # the shoulder's body top
    digits, bid, ask = await quote(symbol)
    if not bid or f * (bid if sell else ask) >= limit:
        return "void"  # already back at the shoulder
    m5, m30 = await ct.bars(symbol, "M5", ORIGIN_BARS), await ct.bars(symbol, "M30", 200)
    if not sell:
        m5, m30 = ([(t, -o, -lo, -hi, -c, v) for t, o, hi, lo, c, v in rows] for rows in (m5, m30))
    support = confluence([b for b in m5 if b[0] + p5 <= now], [b for b in m30 if b[0] + p30 <= now], limit)
    near = sorted({low1, support} - {None}, reverse=True)
    beyond = [f * x for x in q["plan_tps"] if f * x < near[-1]]
    num = lambda x: round(f * x, digits)  # noqa: E731
    tps, stop = [num(t) for t in [*near, *beyond]], num(head + ask - bid)
    plan = journal_entry(q.get("journal")) or {}
    journal_add("qm", symbol, q["side"], zone_tf=plan.get("zone_tf", ""), zone_type=plan.get("zone_type", ""),
                conviction=plan.get("conviction", ""), sl=stop, tps=tps, limit=num(limit), spread=ask - bid,
                status="pending", checked=(now // 60_000 + 1) * 60_000)
    save()
    await send_hyr(symbol, q["side"], num(limit), stop, tps, digits, limit=True,
                   why=f"{tf}: QM — supi {num(bars[sh][2]):.{digits}f}, koka {q['head']:.{digits}f}, "
                       f"MSS {'nën' if sell else 'mbi'} {num(low1):.{digits}f}")
    return "armed"


async def step_plans(now):
    """Each waiting plan (or the QM watch after its entry) once; a finished plan leaves the watch list and its
    outcome goes to the journal; an entry starts the watch for its Quasimodo."""
    for symbol, s in list(state["setups"].items()):
        try:
            outcome = await (check_qm if s.get("stage") == "qm" else check_setup)(symbol, s, now)
        except Exception as ex:
            log.warning("plan %s failed: %s", symbol, ex)
            continue
        if outcome and state["setups"].get(symbol) is s:
            del state["setups"][symbol]
            if s.get("stage") != "qm" and (e := journal_entry(s.get("journal"))):
                e["status"] = outcome
                if outcome == "entered":  # the trade's own stop and targets, set at HYR TANI
                    e.update(sl=s["sl"], tps=s["tps"])
                    enter(e, s["entry"], s["spread"], s["entered"])
            if outcome == "entered" and "head" in s:
                state["setups"][symbol] = {"stage": "qm", "side": s["side"], "head": s["head"], "head_t": s["head_t"],
                                           "plan_tps": s["plan_tps"], "journal": s.get("journal"), "created": now}
            save()


async def follow(e, now):
    """A logged trade (or a NO TRADE's DOL check, or a pending QM limit) over the M1 candles closed since its last
    look, with a Telegram message at each event: the limit filled (or cancelled after QM_LIMIT_HOURS), each TP (at
    TP1 the stop moves to break-even), the stop, break-even. A candle that reaches both the stop and a TP counts
    the stop: the report errs on the safe side."""
    start, sell = e["checked"], e["side"] == "sell"
    side, sym = e["side"].upper(), e["symbol"]
    if now - start >= 60_000:
        digits = (await quote(sym))[0] if e["kind"] != "no_trade" else 2
        num = lambda x: f"{x:.{digits}f}"  # noqa: E731
        for t, _, h, low, _, _ in await ct.bars(sym, "M1", min((now - start) // 60_000 + 2, 1500)):
            if t < start or t + 60_000 > now:
                continue
            if e["kind"] == "no_trade":
                if low <= e["dol"] if sell else h >= e["dol"]:
                    e.update(dol_hit=t, status="done")
                    break
            elif e["status"] == "pending":  # a SELL LIMIT fills at the Bid, a BUY LIMIT at the Ask
                if h >= e["limit"] if sell else low + e["spread"] <= e["limit"]:
                    enter(e, e["limit"], e["spread"], t)
                    await telegram(f"✅ {side} LIMIT u mbush — {sym} @ {num(e['limit'])}")
                    break  # the QM leg often runs past its targets before the retest: only time cancels it
            else:  # a SELL closes at the Ask (Bid + spread), a BUY at the Bid
                stop = e["entry"] if e.get("be") else e["sl"]
                if h + e["spread"] >= stop if sell else low <= stop:
                    if e.get("be"):
                        e.update(be_hit=t, status="closed")
                        await telegram(f"⚖️ BE u prek — {side} {sym}\nTrade-i u mbyll te hyrja {num(e['entry'])}, pa humbje.")
                    else:
                        e.update(sl_hit=t, status="closed")
                        await telegram(f"🛑 SL u prek — {side} {sym}\nSL: {num(e['sl'])}")
                    break
                for k, tp in enumerate(e["tps"]):
                    if e["hits"][k] is None and (low + e["spread"] <= tp if sell else h >= tp):
                        e["hits"][k] = t
                        last = all(e["hits"])
                        if k == 0 and not last:
                            e["be"] = t
                        await telegram(f"✅ TP{k + 1} u arrit — {side} {sym}\nÇmimi: {num(tp)}"
                                       + (f"\nLëvize SL-në në BE: {num(e['entry'])}" if k == 0 and e.get("be") else "")
                                       + ("\nTrade-i mbaroi." if last else ""))
                if all(e["hits"]):
                    e["status"] = "closed"
                    break
            e["checked"] = t + 60_000
    if e["status"] == "pending" and now - e["created"] > QM_LIMIT_HOURS * 3_600_000:
        e["status"] = "cancelled"
        await telegram(f"❌ Anuloje {side} LIMIT {e['limit']} — {sym}\n(kaluan {QM_LIMIT_HOURS} orë pa u mbushur)")
    if e["status"] in ("entered", "watching") and now - e.get("entered", e["created"]) > (
            DAY if e["kind"] == "no_trade" else TRADE_DAYS * DAY):
        e["status"] = "done" if e["kind"] == "no_trade" else "closed"


def r_at(e, k):
    """R of a logged trade had it closed at TP k+1: that TP's R if it came before the stop, -1 if the stop came
    first, 0 if neither (break-even after TP1, still open, or timed out); None when the trade has no such TP."""
    if k >= len(e["tps"]):
        return None
    hit, stop = e["hits"][k], e.get("sl_hit")
    if hit is not None and (stop is None or hit < stop) and (e.get("be_hit") is None or hit < e["be_hit"]):
        return abs(e["tps"][k] - e["entry"]) / abs(e["entry"] - e["sl"])
    return -1.0 if stop is not None else 0.0


def session_of(ms):
    t = datetime.fromtimestamp(ms / 1000, NY)
    h = t.hour + t.minute / 60
    if t.weekday() == 5 or (t.weekday() == 6 and h < 17) or (t.weekday() == 4 and h >= 17):
        return "Fundjavë"
    return ("Asia" if h >= 20 else "London" if 2 <= h < 5 else "NY AM" if 7 <= h < 10 else "NY PM" if 13.5 <= h < 16
            else "Jashtë kill zone")


def week_report(entries, start, end):
    """The Sunday-evening Telegram report: what ILOS planned, what entered, and what each choice earned."""
    kinds = Counter(e["kind"] for e in entries)
    trades = [e for e in entries if "entry" in e]
    out = [f"📊 ILOS — java {at(start, TIRANA, '%d.%m')}–{at(end, TIRANA, '%d.%m')}",
           f"Analiza: {len(entries) - kinds['qm']} · PLAN {kinds['plan']} · CONFIRMED {kinds['confirmed']} · "
           f"NO TRADE {kinds['no_trade']}" + (f" · QM limit {kinds['qm']}" if kinds["qm"] else "")]
    if kinds["plan"]:
        st = Counter(e["status"] for e in entries if e["kind"] == "plan")
        hyr = sum(1 for e in entries if e["kind"] == "plan" and "entry" in e)
        out.append(f"PLAN-et: HYR {hyr} · SL para hyrjes {st['failed_sl']} · TP1 para zonës {st['missed_tp1']} · "
                   f"vonë {st['late']} · skaduan {st['expired']} · zëvendësuar {st['replaced']}"
                   + (f" · ende në pritje {st['waiting']}" if st["waiting"] else ""))
    if not trades:
        out.append("Asnjë hyrje këtë javë.")
    else:
        depth = max(len(e["tps"]) for e in trades)
        out.append(f"Hyrjet ({len(trades)}): " + " · ".join(
            f"TP{k + 1} {sum((r_at(e, k) or 0) > 0 for e in trades)}/{sum(len(e['tps']) > k for e in trades)}"
            for k in range(depth)) + f" · SL para TP1 {sum(r_at(e, 0) < 0 for e in trades)}"
            + f" · ende hapur {sum(e['status'] == 'entered' for e in trades)}")
        out.append("R me dalje te " + " · ".join(
            f"TP{k + 1}: {sum(r_at(e, k) for e in trades if r_at(e, k) is not None):+.1f}R" for k in range(depth)))
        for title, key in (("Simboli", lambda e: e["symbol"]), ("Drejtimi", lambda e: e["side"].upper()),
                           ("Hyrja", lambda e: {"plan": "HYR", "qm": "QM"}.get(e["kind"], "CONFIRMED")),
                           ("Zona", lambda e: e["zone_tf"]), ("Lloji", lambda e: e["zone_type"]),
                           ("Sesioni", lambda e: session_of(e["entered"])), ("Conviction", lambda e: e["conviction"] or "—")):
            groups = {}
            for e in trades:
                groups.setdefault(key(e), []).append(e)
            out.append(f"{title}: " + " | ".join(
                f"{name} {len(es)} · TP1 {sum(r_at(e, 0) > 0 for e in es)}/{len(es)} · {sum(r_at(e, 0) for e in es):+.1f}R"
                for name, es in sorted(groups.items(), key=lambda kv: -len(kv[1]))))
    nt = [e for e in entries if e["kind"] == "no_trade" and e.get("dol")]
    if nt:
        out.append(f"NO TRADE me DOL: {len(nt)} · çmimi e arriti DOL-in pa ne: {sum(e['dol_hit'] is not None for e in nt)}")
    out.append("(R me dalje te TP1 = sikur çdo hyrje të mbyllej e gjitha te TP1; po kështu TP2 dhe TP3.)")
    return "\n".join(out)


def report_due(now):
    """The last Sunday 21:00 in Tirana at or before `now`: the weekly report's moment."""
    t = datetime.fromtimestamp(now / 1000, TIRANA)
    d = (t - timedelta(days=(t.weekday() + 1) % 7)).replace(hour=21, minute=0, second=0, microsecond=0)
    return int((d if d <= t else d - timedelta(days=7)).timestamp() * 1000)


async def weekly_report(now):
    due = report_due(now)
    if state.setdefault("last_report", due) >= due:  # the first start does not send last week's report
        return
    start = due - 7 * DAY
    entries = [e for e in state["journal"] if start <= e["created"] < due]
    if entries and not await telegram(week_report(entries, start, due)):
        return  # Telegram failed: try again at the next look
    state["last_report"] = due
    state["journal"] = [e for e in state["journal"]
                        if e["created"] > due - 180 * DAY or e["status"] in ("waiting", "entered", "watching")]
    save()


async def watch():
    """Every 10 s the waiting plans, the open trades and the pending limits; every minute the NO TRADE checks and
    the Sunday-evening report."""
    tick = 0
    while True:
        await asyncio.sleep(10)
        tick += 1
        if not ct.ready.is_set():
            continue
        now = now_ms()
        await step_plans(now)
        for e in state["journal"]:
            if e["status"] in ("entered", "pending") or (e["status"] == "watching" and tick % 6 == 0):
                before = (e["status"], e.get("checked"))
                try:
                    await follow(e, now)
                except Exception as ex:
                    log.warning("journal %s %s failed: %s", e["symbol"], e["kind"], ex)
                if (e["status"], e.get("checked")) != before:
                    save()
        if tick % 6 == 0:
            await weekly_report(now)


async def telegram_check():
    """One message when the Telegram settings are new, so a wrong token shows up now, not at the first entry."""
    key = hashlib.sha256(f"{env('TELEGRAM_BOT_TOKEN', '')}|{env('TELEGRAM_CHAT_ID', '')}".encode()).hexdigest()[:16]
    if env("TELEGRAM_BOT_TOKEN") and env("TELEGRAM_CHAT_ID") and state.get("telegram_checked") != key:
        if await telegram("✅ IC Markets Live Data: Telegram-i u lidh. Këtu do të vijë vetëm HYR TANI me SL dhe TP-të."):
            state["telegram_checked"] = key
            save()


async def warm_up():
    """Subscribe both assets once connected, so the first answer already has the forming candles."""
    await ct.ready.wait()
    for s in SYMBOLS:
        try:
            await ct.symbol(s)
        except Exception as e:
            log.warning("warm-up %s: %s", s, e)
    try:  # the gold history of get_sniper_context, so its first call is already fast
        for tf, count in (("M1", 2000), ("M5", 20 * 288 + 300), ("M15", 20 * 96 + 100), ("H1", 1500)):
            await history("XAUUSD", tf, count, None, now_ms())
    except Exception as e:
        log.warning("warm-up sniper history: %s", e)


RAW_SYMBOL = Annotated[str, Field(description="Any symbol of the user's IC Markets account, named as there, "
                                               "e.g. XAUUSD, BTCUSD, EURJPY, US30")]


def account_symbol(name):
    """The account's own name for `name` ("us 30" -> US30, "eur/jpy" -> EURJPY), or a ValueError naming the closest
    ones, so the model can retry."""
    key = name.strip().upper().replace("/", "").replace(" ", "")
    if key in ct.symbols:
        return key
    if not ct.symbols:
        raise ValueError("The IC Markets connection is starting; try again in a minute")
    close = difflib.get_close_matches(key, list(ct.symbols), n=8, cutoff=0.5)
    raise ValueError(f"{name} is not a symbol on this IC Markets account" + (f"; closest: {', '.join(close)}" if close else ""))


@tool(on=raw, name="get_prices")
async def raw_prices(
    symbols: Annotated[str, Field(description="Comma list of symbols of the user's IC Markets account")] = "XAUUSD,BTCUSD",
) -> str:
    """Live quotes right now from the user's IC Markets account: bid, ask and spread of each symbol, with the
    current time in UTC, Tirana, New York and MT5 server time."""
    names = [account_symbol(x) for x in symbols.split(",") if x.strip()]
    return "\n".join([f"IC Markets live quotes · {clock(now_ms())}"] + [quote_line(n, *await quote(n)) for n in names])


@tool(on=raw, name="get_market_data")
async def raw_market_data(
    symbol: RAW_SYMBOL,
    timeframes: Annotated[str, Field(description="Comma list from MN1,W1,D1,H4,H1,M30,M15,M5,M1")] = "D1,H4,H1,M15,M5,M1",
    bars: Annotated[int, Field(ge=0, le=2000, description="Candles per timeframe; 0 = MN1 12, W1 26, D1 40, H4 60, H1 72, M30 96, M15 96, M5 144, M1 90")] = 0,
    time_zone: Annotated[Literal["new_york", "mt5_server", "utc", "tirana"], Field(description="Clock of the candle times; mt5_server = the time axis of the MT5 charts")] = "new_york",
) -> str:
    """Live candles (Bid OHLC + tick volume) and the current quote of any symbol of the user's IC Markets account
    (gold, crypto, forex, indices...), the same candles as its MT5 charts. The newest candle of each timeframe is
    the one still forming, marked *."""
    return await market_data(account_symbol(symbol), timeframes, bars, time_zone, levels=False)


HISTORY = {}  # (symbol, tf) -> closed candles, oldest first: a call only fetches the candles closed since the last one
ZERO_FLOAT = {}  # (symbol, lookback_days) -> (last closed M5 start, zero_float block): it changes once per M5 candle
NEWS_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"  # ForexFactory's public weekly calendar export
news_cache = {"at": 0, "events": None}


async def history(symbol, tf, count, bid, now):
    """The newest `count` candles of a cTrader timeframe (the forming one last, close = bid), from the cache plus
    only the candles that closed since."""
    period = PERIOD_MIN[tf] * 60_000
    have = HISTORY.get((symbol, tf), [])
    if len(have) >= count:
        new = await ct.bars(symbol, tf, min(count, (now - have[-1][0]) // period + 2))
        # no overlap with the cache (a gap) -> fetch it all again
        have = [b for b in have if b[0] < new[0][0]] + new if new and new[0][0] <= have[-1][0] else await ct.bars(symbol, tf, count)
    else:
        have = await ct.bars(symbol, tf, count)
    HISTORY[(symbol, tf)] = [b for b in have if b[0] + period <= now][-20_000:]
    return live_close(have[-count:], PERIOD_MIN[tf], bid, now)


def fetch_json(url):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (market-data-client)"})
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read())


async def news(now):
    """High-impact USD events from 60 min ago to 180 min ahead. The calendar is fetched at most once an hour
    (every 5 minutes after a failure); NEWS_URL=off turns it off. Never an empty list when the source failed."""
    url = env("NEWS_URL", NEWS_URL)
    if url.lower() == "off":
        return {"news_status": "unavailable", "reason": "NEWS_URL=off"}
    if now - news_cache["at"] > (3_600_000 if news_cache["events"] is not None else 300_000):
        news_cache["at"] = now
        try:
            items = await asyncio.to_thread(fetch_json, url)
            news_cache["events"] = [(int(datetime.fromisoformat(x["date"]).timestamp() * 1000), x["title"], x["impact"])
                                    for x in items if x.get("country") == "USD" and x.get("impact") == "High"]
        except Exception as e:
            log.warning("news calendar: %s", e)
            news_cache["events"] = None
    if news_cache["events"] is None:
        return {"news_status": "unavailable", "reason": "the calendar could not be read: check the news elsewhere"}
    return {"news_status": "ok", "source": urllib.parse.urlparse(url).hostname,
            "events": [{"t": core.when(t), "title": title, "impact": impact} for t, title, impact in news_cache["events"]
                       if now - 3_600_000 <= t <= now + 3 * 3_600_000]}


def mt5_input(text, now):
    """'MM-DD HH:MM' MT5 server time -> ms (this year, or last year for a date far ahead of now)."""
    try:
        moment = datetime.strptime(f"{server_time(now).year}-{text.strip()}", "%Y-%m-%d %H:%M")
    except ValueError:
        raise ValueError(f"Time {text!r} must be MM-DD HH:MM in MT5 server time, e.g. 12-02 15:30") from None
    return ny_ms(moment.replace(year=moment.year - 1) if moment > server_time(now) + timedelta(days=180) else moment)


class CheckOrder(BaseModel):
    side: Literal["BUY", "SELL"]
    entry: float = Field(description="The limit price as placed in MT5 (a BUY fills when the Ask reaches it)")
    placed_at: str = Field(description="MM-DD HH:MM, MT5 server time")
    expires_at: str = Field(description="MM-DD HH:MM, MT5 server time")


@tool(on=raw, name="get_sniper_context")
async def sniper_context(
    symbol: RAW_SYMBOL = "XAUUSD",
    lookback_days: Annotated[int, Field(ge=1, le=60, description="Trading days of M5 history for zero_float")] = 20,
    range_atr_mult: Annotated[float, Field(gt=0, le=20, description="Pools and PDAs within this many ATR14(H1) of the bid")] = 3.0,
    check_order: Annotated[CheckOrder | None, Field(description="A pending limit order to check, or null")] = None,
) -> str:
    """Every number a gold sniper analysis needs, computed in one call from the user's IC Markets candles:
    compact JSON. Call it once per analysis instead of re-computing from get_market_data.
    Read-only. Prices are Bid (as the MT5 chart), points = price units; times are MT5 server time (New York + 7h),
    MM-DD HH:MM, candle open times; HH:MM alone = today. Closed candles only for ATR, swings, structure, displacement
    and statistics; the forming candle counts for filled / taken / touched.
    - meta: bid, ask, spread, time, last_m1, market_open (last M1 candle <= 5 min old), window = the V17 windows
      now (ICT Asian range 02-07, Asia session 01-09, London OR 08:30-09, London KZ 09-12, London Silver Bullet
      10-11, NY OR 14-14:30, NY KZ 14-17, NY AM Silver Bullet 17-18, NY lunch 19-20, PM OR 20:30-21, PM Silver
      Bullet 21-22, Last Hour 22-23, ICT macro HH:MM = ±10 min around 09:33, 11:03, 15:00, 16:00, 17:00, 18:00,
      20:20, 22:00, 22:15, 22:40, 22:50), trading_day.
    - atr: ATR14 (simple mean true range) of H1, M15, M5; ADR5 = mean range of the last 5 closed days.
    - levels: day open/high/low, midnight_open (open of the 07:00 candle), PDH/PDL, PWH/PWL, PMH/PML; sessions
      today (asian 02-07, london_kz 09-12, ny_kz 14-17; done=false while still running) and prev_ny_kz.
    - pools: liquidity within range_atr_mult x ATR14(H1) of the bid, nearest first, one line each: name, price,
      xN members, timeframes, swing time(s), then "taken HH:MM" (the first trade beyond it today) or "untaken".
      Names: the levels above and the finished sessions' H / L; swing high / low = untaken swings (beyond the 2
      candles on each side, no later trade beyond) of M5/M15/H1/H4, 8 nearest per timeframe, one line when the same
      price is a swing on several timeframes; EQH / EQL = untaken M1/M5/M15 swings within max(0.30, 0.05 x ATR14
      M15) of each other, at the extreme one; round = xx00 / xx50. Highs hold buy stops (BSL), lows sell stops (SSL).
    - pdas: per H4/H1/M15/M5/M1, the 8 nearest within range. FVG (wick: bull when High c1 < Low c3; t = c1): zone,
      ce, q = [25%, 75%], unfilled = the part no later candle has traded into (null when filled), status unfilled /
      partial / filled / inverted (inverted_at = the first later close beyond the far edge). OB = the last opposite
      candle before a displacement candle that closed beyond the last swing: zone = its low-high, open, mt = 50% of
      its body, status valid / mitigated (traded into) / broken (broken_at = the first close beyond the far side): a
      broken OB is a breaker, now the opposite role. PB = propulsion block, the opposite candle right before a
      displacement candle: zone = its body, mt. rebalance = [level, candle price points (any OHLC) within 0.20 of it
      since the PDA formed] for the edges and CE / mt with >= 2.
    - displacement: per timeframe the last 3 candles with range >= 2 x ATR10 of the candles before:
      [time, up/down, range / ATR10]; >= 3 = institutional.
    - strong_zones: where an unfilled H1/M15 FVG overlaps an unfilled M5/M1 FVG or a M5/M1 OB: zone and members.
    - structure: per D1/H4/H1/M15/M5 trend (direction of the last break), high / low = the last swing [price, time],
      bos = the last close beyond the last swing with the trend, mss = the last MSS/CHoCH (the first close beyond the
      last swing against the trend), as [up/down, swing level, time of that close].
    - premium_discount: position % of the bid in today's, the previous day's, the H4 dealing (last H4 swing low to
      high), the IPDA 20/40/60-day and this week's range: 0 = at the low, 100 = at the high (outside = beyond).
    - day_bias: the Judas / midnight-open bias BULLISH / BEARISH / UNCLEAR of today, with AH, AL (Asian range
      02-07), MO, ssl_taken, bsl_taken and every move (time, M15 close, new bias).
    - runs_today: pools taken today in time order (one line when several pools are the same price).
    - zero_float: every M5 swing level L of the last lookback_days. A = ATR14(M15) at the test. First test = the
      first candle back within 0.2 A of L; it is a BREAK when price goes more than 0.5 A beyond L, a REV when it
      comes back 0.5 A from its extreme; d = how far it went beyond L before a REV (negative = it turned before L).
      Counts of first and second tests, quantiles of d/A, entries = the table per offset e/A (fill% = REVs reaching
      e, win% = those fills / (fills + all BREAKs), avg/max float = d - e, in A and in points at A_now) and
      recommended = e* = the 30th percentile of d/A (fills ~70% of the reactions), e_pts in points. Entry from e:
      BUY at an SSL level = L - e, SELL at a BSL level = L + e (negative e = before the level). by_window = the
      same per Asia session (01-09) / London KZ (09-12) / NY KZ (14-17) when it has >= 30 first tests.
    - news: high-impact USD events from 60 min ago to 180 min ahead (MT5 time), or news_status unavailable: then
      check the news elsewhere, never assume there are none.
    - order_check (with check_order): untouched / filled (time) / first_test_missed (judged on closed M5 candles: one
      came within 0.2 A of the entry, a later one 0.5 A away, without a fill: cancel it) / expired (now is past
      expires_at)."""
    now = now_ms()
    order = check_order and (check_order.side, check_order.entry, mt5_input(check_order.placed_at, now),
                             mt5_input(check_order.expires_at, now))
    out = await sniper_json(account_symbol(symbol), lookback_days, range_atr_mult, order)
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"))


async def sniper_json(name, lookback_days=20, range_atr_mult=3.0, order=None):
    """The get_sniper_context JSON as a dict (the tool, and the hybrid mode's snapshot)."""
    digits, bid, ask = await quote(name)
    now = now_ms()
    m1 = await history(name, "M1", 2000, bid, now)
    m5 = await history(name, "M5", lookback_days * 288 + 300, bid, now)
    m15 = await history(name, "M15", max(500, lookback_days * 96 + 100), bid, now)
    h1 = await history(name, "H1", 1500, bid, now)
    if not (m1 and m5 and m15 and h1):
        raise ValueError(f"No candles for {name} yet; try again in a minute")
    last_m5 = next((b[0] for b in reversed(m5) if b[0] + 300_000 <= now), None)
    cached = ZERO_FLOAT.get((name, lookback_days))
    out = core.context(m1, m5, m15, h1, bid, ask, now, digits=digits, lookback_days=lookback_days,
                       range_mult=range_atr_mult, symbol=name, order=order, news=await news(now),
                       zf=cached[1] if cached and cached[0] == last_m5 else None)
    ZERO_FLOAT[(name, lookback_days)] = (last_m5, out["zero_float"])
    return out


SENT = []  # times of the send_telegram messages in the last hour


@tool(on=raw, name="send_telegram", annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                                                idempotent_hint=False, open_world_hint=True))
async def send_telegram(
    text: Annotated[str, Field(min_length=1, max_length=4000, description="The message, in Albanian")],
    candidate_id: Annotated[str, Field(min_length=1, max_length=100, description="The candidate_id of the bot's JSON this answers")],
) -> str:
    """Send a message to the operator's Telegram (the one chat set on the server). For the sniper checker scheduled
    task: its single answer to a candidate of the bot (ORDER ... or NO TRADE ...). At most 20 messages per hour."""
    now = time.time()
    SENT[:] = [t for t in SENT if now - t < 3600]
    if len(SENT) >= 20:
        raise ValueError("Limit reached: 20 Telegram messages per hour. Try again later.")
    if not await telegram(text):
        raise ValueError("Telegram did not take the message (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID on the server)")
    SENT.append(now)
    live.record(HYBRID_LOG, {"event": "claude answer", "candidate_id": candidate_id, "text": text})
    return "sent"


HYBRID_LOG = DATA / "hybrid.jsonl"


async def hybrid_news(now):
    """news() with each event's ms, for the hybrid pre-filter."""
    out = await news(now)
    if out.get("news_status") != "ok":
        return out
    return {**out, "events": [{"ms": t, "title": title} for t, title, _ in news_cache["events"]]}


HYBRID = SimpleNamespace(  # the hybrid mode shares this process's cTrader connection, candle cache and core/
    ready=lambda: ct.ready.is_set(), quote=quote, news=hybrid_news, env=env, state=state, save=save,
    log_path=HYBRID_LOG, telegram=lambda text: telegram(text),
    candles=lambda symbol, tf, count: history(symbol, tf, count, None, now_ms()),
    snapshot=lambda symbol: sniper_json(symbol))


@tool(on=raw, name="bot_status")
async def bot_status() -> str:
    """The XAUUSD sniper bot (hybrid mode) right now, read-only: the time of its last M5 step (and its last error),
    today's candidates (MT5 trading day: placed time, BUY/SELL, why the bot skipped it, whether Claude was woken),
    today's calls to the Claude scheduled task (ok with the session_url, or the error) and how many calls are left
    today. Times in MT5 server time and Tirana."""
    return json.dumps(live.status(HYBRID, now_ms()), ensure_ascii=False, separators=(",", ":"))


async def history_csv(request):
    """GET /raw/<secret>/history?symbol=XAUUSD&tf=M1&from=2025-01-01&to=2025-02-01 (UTC dates, at most 32 days):
    closed Bid candles as CSV (open time in UTC ms), for the offline backtest. Read-only."""
    q = request.query_params
    try:
        name, tf = account_symbol(q.get("symbol", "XAUUSD")), q.get("tf", "M1")
        if tf not in PERIOD_MIN:
            raise ValueError(f"tf must be one of {', '.join(PERIOD_MIN)}")
        start, end = (int(datetime.fromisoformat(q[k]).replace(tzinfo=timezone.utc).timestamp() * 1000) for k in ("from", "to"))
        if not 0 < end - start <= 32 * 86_400_000:
            raise ValueError("from < to, at most 32 days apart")
        rows = await ct.range_bars(name, tf, start, end)
    except (KeyError, ValueError, CTraderError) as e:
        return PlainTextResponse(f"error: {e}", status_code=400)
    return PlainTextResponse("t,open,high,low,close,volume\n" + "".join(f"{t},{o},{h},{l},{c},{v}\n" for t, o, h, l, c, v in rows))


async def spreads_json(request):
    """GET /raw/<secret>/spreads: the live XAUUSD spread by MT5 hour (mean, samples), recorded every M5 close."""
    return JSONResponse({h: {"mean": round(s / n, 3), "n": n} for h, (s, n) in sorted(state.get("spreads", {}).items(), key=lambda x: int(x[0]))})


def build_app(secret):
    """The HTTP app: the ILOS connector at /mcp/<secret>, the raw one at /raw/<secret>, and /health."""
    apps = [server.streamable_http_app(streamable_http_path=f"/{prefix}/{secret}", stateless_http=True,
                                       json_response=True, host="0.0.0.0") for server, prefix in ((mcp, "mcp"), (raw, "raw"))]

    @asynccontextmanager
    async def lifespan(_):
        async with apps[0].router.lifespan_context(apps[0]), apps[1].router.lifespan_context(apps[1]):
            yield

    downloads = [Route(f"/raw/{secret}/history", history_csv), Route(f"/raw/{secret}/spreads", spreads_json)]
    return Starlette(routes=downloads + [r for a in apps for r in a.routes], lifespan=lifespan)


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
    app = build_app(secret)
    # access_log off: every request line would print the secret URL into the logs
    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=int(env("PORT", "8080")), access_log=False))
    tasks = [asyncio.create_task(c) for c in (ct.run(), warm_up(), watch(), telegram_check(), live.run(HYBRID))]
    try:
        await server.serve()
    finally:
        for t in tasks:
            t.cancel()


if __name__ == "__main__":
    asyncio.run(main())
