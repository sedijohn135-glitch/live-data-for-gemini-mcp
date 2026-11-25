"""Universal live prices: an MCP server that gives Gemini (or any MCP client, with any trading skill or prompt)
the exact IC Markets quotes and candles of XAUUSD and BTCUSD, read live from the user's cTrader account, with the
liquidity levels computed exactly from those candles. It never trades. Its other jobs, for the ILOS skill: watch a
plan's entry zone and send the user one Telegram message, HYR TANI with SL and TPs, when the entry confirms; and log
every plan, entry and NO TRADE silently for one Telegram report on Sunday evening."""
import asyncio
import functools
import hashlib
import json
import logging
import os
import re
import time
import urllib.request
from collections import Counter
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
LEVEL_TFS = ("W1", "D1", "H4", "H1", "M15", "M5")  # timeframes that get computed liquidity levels
PLAN_HOURS = {"W1": 24, "D1": 24, "H4": 24, "H1": 24, "M15": 6, "M5": 6}  # how long a plan waits for its entry, by zone
TRIGGER_TF = {"XAUUSD": "M1", "BTCUSD": "M5"}  # entry trigger timeframe; BTC's M1 is too noisy (deep research)
RETRACE_BARS = 20  # trigger candles the retracement into the FVG may take; later would be chasing
WICK_SHARE = 0.4  # a rejection candle's wick against the trade, as a share of its range (the user's 20:22 had 0.45)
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
         if k in ("ctrader_tokens", "setups", "telegram_checked", "journal", "last_report")}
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


def server_time(ms):
    """Clock of the IC Markets MT5 server (New-York-close): New York + 7h all year."""
    return datetime.fromtimestamp(ms / 1000, NY).replace(tzinfo=None) + timedelta(hours=7)


def ny_ms(start, hours=0):
    """ms of an MT5-server time, plus some hours of New York wall clock."""
    return int(((start - timedelta(hours=7)).replace(tzinfo=NY) + timedelta(hours=hours)).timestamp() * 1000)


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
    return stamp(ny_ms(start), zone)  # H4: open time in the chosen zone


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
READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)
SYMBOL = Annotated[Literal["XAUUSD", "BTCUSD"], Field(description="XAUUSD (gold) or BTCUSD (bitcoin)")]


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
    bars: Annotated[int, Field(ge=0, le=2000, description="Candles per timeframe (M1 back to ~33 h at 2000); 0 = MN1 12, W1 26, D1 40, H4 60, H1 72, M30 96, M15 96, M5 144, M1 90")] = 0,
    time_zone: Annotated[Literal["new_york", "mt5_server", "utc", "tirana"], Field(description="Clock of the candle times; mt5_server = the time axis of the MT5 charts")] = "new_york",
) -> str:
    """Live candles (Bid OHLC + tick volume) and the current quote of XAUUSD or BTCUSD from the user's IC Markets
    account, for any trading skill or chart analysis. They are the same candles as the IC Markets MT5 charts: use
    this instead of chart screenshots. The newest candle of each timeframe is the one still forming, marked *.
    A LEVELS section follows, computed exactly from these candles: day, week and session highs/lows, the New York
    midnight open, and per D1/H4/H1/M15/M5 the untouched swing highs (BSL) and lows (SSL), equal highs/lows, open
    FVGs and the last sweeps / breaks."""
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
    the Entry Zone and send the user ONE Telegram message, HYR TANI with SL and TP1-TP3, at ICT's entry, on M1 (M5
    for BTCUSD): price reaches the zone's far half and sweeps a high (a low for a BUY) that formed inside it, the
    inducement; an MSS or iFVG forms INSIDE the zone (Module 07.B) with displacement that leaves a fair value gap;
    then, within 20 candles, price retraces into that gap and a candle rejects it with a wick. HYR TANI carries the
    trade's own SL just beyond that wick and TP1 at the low (high) the retracement started from, then the plan's
    targets; the plan's stop loss only voids the plan before the entry. No gap or no rejection, no trade. Nothing is sent either if the stop level trades first, TP1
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
    state["setups"][symbol] = {"side": side, "zone_low": zone_low, "zone_high": zone_high, "hours": PLAN_HOURS[zone_timeframe],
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


async def send_hyr(symbol, side, price, sl, tps, digits, why):
    num = lambda x: f"{x:.{digits}f}"  # noqa: E731
    await telegram(f"🎯 HYR TANI — {side.upper()} {symbol}\nÇmimi: {num(price)}\nSL: {num(sl)}\n"
                   + " · ".join(f"TP{i}: {num(t)}" for i, t in enumerate(tps, 1)) + f"\n({why})")


def last_swing_low(bars, before):
    """The most recent three-candle swing low before index `before`: a low under the lows on both sides."""
    for i in range(before - 1, 0, -1):
        if bars[i][3] < bars[i - 1][3] and bars[i][3] < bars[i + 1][3]:
            return bars[i][3]
    return None


def bearish_fvg(bars, k):
    """The gap candle k completes under the low two candles earlier, as (near edge, far edge), or None."""
    return (bars[k][2], bars[k - 2][3]) if bars[k][2] < bars[k - 2][3] else None


async def check_setup(symbol, s, now):
    """One look at a waiting ILOS plan -> None while it waits, else how it ended: 'entered' (HYR TANI sent), or
    silently 'failed_sl', 'missed_tp1' or 'expired'. Written for a SELL; a BUY reads its candles upside down. On
    the trigger timeframe (the deep research and the user's own entries):
    1. the reaction high: price touches the zone, reaches its upper half (premium: at or above its 50%) and sweeps
       a swing high that formed inside the zone after the touch, the inducement (IDM) where early sellers put
       their stops. The first high in the zone is the trap, not the entry;
    2. the trigger, inside the zone (ILOS Module 07.B): a candle body closes below the last swing low before the
       reaction high (MSS) or below the last bullish fair value gap of the run into it (iFVG), whichever first;
    3. displacement: that leg leaves a bearish fair value gap, completed at most one candle after the close
       (no FVG, no trade);
    4. the entry: within RETRACE_BARS candles price retraces into that gap and a candle rejects it: its wick
       reaches the gap, a WICK_SHARE of its range is upper wick, and it closes no higher than the gap's top. HYR TANI
       goes out when it closes, at the live price: SL just beyond the wick, TP1 the low the retracement started
       from, then the plan's targets beyond it. A touch without a wick is no entry; no rejection in time, or a
       body close through the gap, voids the trigger, and a new high starts over."""
    sell, tf = s["side"] == "sell", TRIGGER_TF[symbol]
    f, period = (1 if sell else -1), PERIOD_MIN[tf] * 60_000
    if now - s["created"] > s.get("hours", 24) * 3_600_000:  # plans saved before "hours" existed were H1+ zones
        return "expired"
    bars = await ct.bars(symbol, tf, (now - s["created"]) // period + 20)
    if not sell:
        bars = [(t, -o, -lo, -hi, -c, v) for t, o, hi, lo, c, v in bars]
    low, high = sorted((f * s["zone_low"], f * s["zone_high"]))
    sl, tp1 = f * s["sl"], f * s["tps"][0]  # the plan's stop and TP1 void it before any entry
    first = next((x for x, b in enumerate(bars) if b[0] + period > s["created"]), None)  # the plan's own candles
    if first is None:
        return None
    life = bars[first:]
    if any(b[2] >= sl for b in life):
        return "failed_sl"  # the stop level traded before any entry
    if any(b[3] <= tp1 for b in life):
        return "missed_tp1"  # TP1 came before the entry: the move went without us
    touch = next((x for x in range(first, len(bars)) if bars[x][2] >= low), None)
    if touch is None:
        return None
    peak = max(range(touch, len(bars)), key=lambda x: bars[x][2])  # the reaction high
    if bars[peak][2] < (low + high) / 2:
        return None  # not yet in the premium half of the zone
    idm = max((bars[i][2] for i in range(max(touch, 1), peak)
               if bars[i][2] >= low and bars[i - 1][2] < bars[i][2] > bars[i + 1][2]), default=None)
    if idm is None:
        return None  # nothing swept inside the zone: the first high there traps the early sellers
    mss = last_swing_low(bars, peak)
    ups = [x for x in range(max(touch, 2), min(peak + 2, len(bars))) if bars[x][3] > bars[x - 2][2]]
    ifvg = bars[ups[-1] - 2][2] if ups else None  # the lower edge of the run's last bullish gap
    lines = [(v, name) for v, name in ((mss, "MSS"), (ifvg, "iFVG")) if v is not None and v >= low]
    if not lines:
        return None  # no structure inside the zone (yet)
    line, name = max(lines)  # the one a falling close crosses first
    done = lambda x: x < len(bars) and bars[x][0] + period <= now  # noqa: E731
    brk = next((x for x in range(peak + 1, len(bars)) if done(x) and bars[x][4] < line), None)
    if brk is None:
        return None
    gap = None
    for k in (brk + 1, brk, brk - 1):  # the gap the breaking leg left, the most recent first
        if k >= peak + 2 and done(k) and (gap := bearish_fvg(bars, k)):
            break
    if gap is None:
        return None  # no gap yet, or none at all: a break without displacement is no trigger
    near, far = gap
    if any(done(x) and bars[x][4] > far for x in range(k + 1, len(bars))):
        return None  # a body closed through the gap: this trigger failed
    trig, last = max(brk, k), max(x for x in range(len(bars)) if done(x))
    if last <= trig or last - trig > RETRACE_BARS:
        return None  # waiting for the retracement, or it took too long: do not chase
    _, o, h, lo, c, _ = bars[last]
    if not (h >= near and c <= far and h - max(o, c) >= WICK_SHARE * (h - lo) > 0):
        return None  # the newest closed candle is no rejection of the gap
    digits, bid, ask = await quote(symbol)
    price = bid if sell else ask
    stop = h + ask - bid  # the Ask reaches it when the Bid passes the wick again
    target = min(b[3] for b in bars[brk:last + 1])  # the low the retracement started from
    if not price or not target < f * price < stop:
        return None  # already through the wick or down at TP1: wait for the next setup
    beyond = [f * x for x in s["tps"] if f * x < target]  # the plan's targets past TP1
    s.update(entry=price, spread=ask - bid, entered=now, sl=round(f * stop, digits),
             tps=[round(f * t, digits) for t in [target, *beyond]])
    num = lambda x: f"{f * x:.{digits}f}"  # noqa: E731
    edges = "–".join(sorted((num(near), num(far)), key=float))
    await send_hyr(symbol, s["side"], price, s["sl"], s["tps"], digits,
                   f"{tf}: IDM {num(idm)} u fshi · {name} {'nën' if sell else 'mbi'} {num(line)} · FVG {edges}"
                   f" · wick {num(h)}")
    return "entered"


async def step_plans(now):
    """Each waiting plan once; a finished one leaves the watch list and its outcome goes to the journal."""
    for symbol, s in list(state["setups"].items()):
        try:
            outcome = await check_setup(symbol, s, now)
        except Exception as ex:
            log.warning("plan %s failed: %s", symbol, ex)
            continue
        if outcome and state["setups"].get(symbol) is s:
            del state["setups"][symbol]
            if e := journal_entry(s.get("journal")):
                e["status"] = outcome
                if outcome == "entered":  # the trade's own stop and targets, set at HYR TANI
                    e.update(sl=s["sl"], tps=s["tps"])
                    enter(e, s["entry"], s["spread"], s["entered"])
            save()


async def follow(e, now):
    """A logged trade (or a NO TRADE's DOL check) over the M1 candles closed since its last look. A candle that
    reaches both the stop and a TP counts the stop: the report errs on the safe side."""
    start, sell = e["checked"], e["side"] == "sell"
    if now - start >= 60_000:
        for t, _, h, low, _, _ in await ct.bars(e["symbol"], "M1", min((now - start) // 60_000 + 2, 1500)):
            if t < start or t + 60_000 > now:
                continue
            if e["kind"] == "no_trade":
                if low <= e["dol"] if sell else h >= e["dol"]:
                    e.update(dol_hit=t, status="done")
                    break
            else:  # a SELL closes at the Ask (Bid + spread), a BUY at the Bid
                if h + e["spread"] >= e["sl"] if sell else low <= e["sl"]:
                    e.update(sl_hit=t, status="closed")
                    break
                for k, tp in enumerate(e["tps"]):
                    if e["hits"][k] is None and (low + e["spread"] <= tp if sell else h >= tp):
                        e["hits"][k] = t
                if all(e["hits"]):
                    e["status"] = "closed"
                    break
            e["checked"] = t + 60_000
    if e["status"] in ("entered", "watching") and now - e.get("entered", e["created"]) > (
            DAY if e["kind"] == "no_trade" else TRADE_DAYS * DAY):
        e["status"] = "done" if e["kind"] == "no_trade" else "closed"


def r_at(e, k):
    """R of a logged trade had it closed at TP k+1: that TP's R if it came before the stop, -1 if the stop came
    first, 0 if neither (still open or timed out); None when the trade has no such TP."""
    if k >= len(e["tps"]):
        return None
    hit, stop = e["hits"][k], e.get("sl_hit")
    if hit is not None and (stop is None or hit < stop):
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
           f"Analiza: {len(entries)} · PLAN {kinds['plan']} · CONFIRMED {kinds['confirmed']} · NO TRADE {kinds['no_trade']}"]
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
                           ("Hyrja", lambda e: "HYR" if e["kind"] == "plan" else "CONFIRMED"),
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
    """Every 10 s the waiting plans; every minute the logged trades and the Sunday-evening report."""
    tick = 0
    while True:
        await asyncio.sleep(10)
        tick += 1
        if not ct.ready.is_set():
            continue
        now = now_ms()
        await step_plans(now)
        if tick % 6 == 0:
            for e in state["journal"]:
                if e["status"] in ("entered", "watching"):
                    try:
                        await follow(e, now)
                    except Exception as ex:
                        log.warning("journal %s %s failed: %s", e["symbol"], e["kind"], ex)
            save()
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
    tasks = [asyncio.create_task(c) for c in (ct.run(), warm_up(), watch(), telegram_check())]
    try:
        await server.serve()
    finally:
        for t in tasks:
            t.cancel()


if __name__ == "__main__":
    asyncio.run(main())
