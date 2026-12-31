"""Universal live prices: an MCP server that gives Gemini (or any MCP client, with any trading skill or prompt)
the exact IC Markets quotes and candles of XAUUSD and BTCUSD, read live from the user's cTrader account, with the
liquidity levels computed exactly from those candles. It never trades. Its other jobs, for the ILOS skill: watch a
plan's entry zone and send the user one Telegram message, HYR TANI with SL and TPs, when the entry confirms; and log
every plan, entry and NO TRADE silently for one Telegram report on Sunday evening."""
import asyncio
import contextvars
import difflib
import functools
import hashlib
import json
import logging
import os
import re
import sqlite3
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

import confirmation
import core
import live
import old
import v11
import v13
import v6
import telegram_commands
from core import aggregate, bucket, ny_ms, server_time
from ctrader import PERIOD_MIN, CTrader, CTraderError
from zf_v6.config import (
    check_unified_live_readiness as zf_check_live_readiness,
    consolidated_policy_enabled,
    load_config as zf_load_config,
)
from zf_v6.conflicts import conflict_report as zf_conflict_report
from zf_v6.contract import export_json_schema as zf_export_schema
from zf_v6.db import ZFDatabase
from zf_v6.decimal_utils import SymbolSpec, default_symbol_spec, fmt_price
from decimal import Decimal
from zf_v6.emission_authority import UNIFIED_AUTHORITY
from zf_v6.event_stream import EventMarketCache, LatencyTracker, OrderedEventQueue
from zf_v6.market_feed import Bar as ZFBar, Tick as ZFTick
from zf_v6.models import list_model_registry as zf_model_registry
from zf_v6.outbox import OutboxDispatcher, find_stuck_dispatch_rows
from zf_v6.policy import export_policy_matrix as zf_policy_matrix
from zf_v6 import storage_cleanup as zf_storage_cleanup
from zf_v6 import lir as zf_lir
from zf_v6 import mode_store as zf_mode_store
from zf_v6 import zone_models as zf_zone_models
from zf_v6.standard_profile import (
    STANDARD_DISPLACEMENT_PROFILE_ID,
    standard_displacement_profile_report,
    verify_supported_feed_ticks,
)
from zf_v6.post_signal import PostSignalMonitor
from zf_v6.registration_ack import maybe_enqueue_registration_ack
from zf_v6.shadow import (
    format_shadow_report as zf_format_shadow_report,
    legacy_raw_from_v61_contract as zf_legacy_raw_from_contract,
    record_incomplete_legacy_shadow as zf_record_incomplete_shadow,
    record_unified_shadow_comparison as zf_record_shadow_comparison,
)
from zf_v6.unified_authority import UnifiedV6Pipeline

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logging.getLogger("mcp.server.streamable_http").setLevel(logging.WARNING)  # one "Terminating session" line per request
log = logging.getLogger("prices")


def env(key, default=None):
    """Env var without the stray spaces, line breaks or quotes a phone copy-paste adds."""
    return os.environ.get(key, "").strip().strip("\"'").strip() or default


def load_env_file(path):
    """Hosts without a variables page (panels such as Wispbyte): KEY=value lines in a .env file next to main.py.
    Real environment variables win."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return
    for line in lines:
        key, sep, value = line.strip().partition("=")
        if sep and key and not key.startswith("#"):
            os.environ.setdefault(key.strip(), value.strip())


load_env_file(Path(__file__).with_name(".env"))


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
        loaded = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, OSError) as e:
        log.warning("state.json unreadable (%s): backing up and starting clean", type(e).__name__)
        try:
            STATE_FILE.replace(STATE_FILE.with_suffix(".corrupt.json"))
        except OSError:
            pass
        return {}


STATE_KEYS = ("ctrader_tokens", "setups", "telegram_checked", "journal", "last_report", "hybrid", "spreads",
              "hybrid_report", "v11_alarms", "v6", "v13", "confirm", "telegram_archive", "telegram_update_offset")  # an old "old" (Old Sniper) box is dropped
state = {k: v for k, v in load_state().items() if k in STATE_KEYS}
state.setdefault("setups", {})  # symbol -> ILOS plan waiting for its entry confirmation
state.setdefault("journal", [])  # every ILOS plan, entry and NO TRADE, for the Sunday-evening report
v6.ensure_state(state)
old.ensure_state(state, "v13")
confirmation.ensure_state(state)  # the multi-agent confirmation of v6 setups (off unless enabled)


def save():
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    payload = json.dumps(state, indent=1, ensure_ascii=False)
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())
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


# Set only around the individual send_fn invocation after OutboxDispatcher has completed its
# persisted/fresh proof checks.  Context variables are task-local, so unrelated ILOS/V13/report
# tasks and other callbacks in the drain never inherit this permit.
_ZF_VALIDATED_OUTBOX_SEND = contextvars.ContextVar("zf_validated_outbox_send", default=False)


def _consolidated_transport_required() -> bool:
    """Fail closed during flag/config mismatch; only a full legacy restart rolls transport back."""
    if consolidated_policy_enabled():
        return True
    runtime = globals().get("_ZF_RUNTIME") or {}
    cfg = runtime.get("config") or getattr(runtime.get("engine"), "config", None)
    return getattr(cfg, "agent_policy", "legacy") == "consolidated"


async def _telegram_send(text, archive=True, _trusted_v13=False):
    """Send text; archive only delivered, setup-identified messages, never command responses."""
    if (_consolidated_transport_required() and old.is_v6_enter_now_text(text)
            and not _trusted_v13):
        # No title/source/setup label is a strategy permit.  Only the explicit trusted V13
        # record-queue sender below may deliver the shared confirmation title outside Unified.
        log.warning("consolidated authority: suppressed non-Unified ENTER NOW ticket")
        return False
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
            if archive:
                try:
                    if telegram_commands.archive_sent(state, text[:4000], now_ms()):
                        save()
                except Exception:
                    log.exception("Could not archive delivered Telegram message")
            return True
        except Exception as e:
            safe_msg = str(e).replace(token, "[REDACTED]")
            log.error("telegram attempt %d failed: %s", attempt + 1, safe_msg)
            await asyncio.sleep(5)
    return False


async def telegram(text):
    return await _telegram_send(text)


async def _telegram_v13_confirmation(text):
    """Transport for the confirmation package's trusted V13-record queue only.

    This private path is wired through CONFIRM.telegram_v13; message text alone never selects it.
    """
    return await _telegram_send(text, _trusted_v13=True)


async def telegram_reply(text):
    return await _telegram_send(text, archive=False)


async def telegram_once(text):
    """One delivery attempt for the Unified outbox (send_fn=telegram_once).

    The OutboxDispatcher contract marks an ambiguous transport failure
    AMBIGUOUS_MANUAL_CHECK and NEVER blind-retries, because a resend could
    duplicate a delivered ENTER NOW. Transport errors therefore propagate to
    the dispatcher instead of being retried or swallowed here.
    """
    if (_consolidated_transport_required() and old.is_v6_enter_now_text(text)
            and not _ZF_VALIDATED_OUTBOX_SEND.get()):
        # A text "Authority" label is forgeable and is NOT a permit.  Only the task-local
        # scope around the dispatcher's individual post-proof send can deliver a V6 entry ticket.
        log.warning("consolidated authority: refused non-Unified ENTER NOW transport")
        return False
    token, chat = env("TELEGRAM_BOT_TOKEN"), env("TELEGRAM_CHAT_ID")
    if not (token and chat):
        log.warning("TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID missing")
        return False
    body = json.dumps({"chat_id": chat, "text": text[:4000], "disable_web_page_preview": True}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", body,
                                 {"Content-Type": "application/json"})
    await asyncio.to_thread(lambda: urllib.request.urlopen(req, timeout=20).close())
    try:
        if telegram_commands.archive_sent(state, text[:4000], now_ms()):
            save()
    except Exception:
        log.exception("Could not archive delivered Telegram message")
    return True


def telegram_note():
    """The last line of a watch tool's answer when the server cannot send Telegram messages."""
    return "" if env("TELEGRAM_BOT_TOKEN") and env("TELEGRAM_CHAT_ID") else \
        "\nTelegram is OFF (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set): nothing will be sent."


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
                 "says so (ILOS), and watch_v6 / clear_v6 / get_v6_status only for MULTISNIPER07 v6.0 (master-v6). "
                 "get_confirmation_status is read-only diagnostics for the confirmation service.",
)
# The same data with no method in it, for an AI that analyses on its own (/raw/<MCP_SECRET>): quotes and candles,
# no LEVELS, no ICT words, no ILOS tools.
raw = MCPServer(
    "IC Markets Raw Data",
    instructions="Live market data of any symbol of the user's IC Markets account (gold, crypto, forex, indices...): "
                 "the current quotes and the candles, the same as the user's MT5 charts; get_v11_data and set_alarms "
                 "for V11; watch_v6 / clear_v6 / get_v6_status for MULTISNIPER07 v6.0 (master-v6): the server follows "
                 "the analysis' Scenario A / B and sends Telegram (zone touched, HYR TANI on momentum); watch_v13 / "
                 "clear_v13 / get_v13_status for the V13 Zero Float Sniper: the server fires HYR TANI at the first "
                 "touch of the zone and follows the trade on Telegram (BSL / SSL pre-check, STAGE 2 SWEEP, "
                 "INVALIDATION, TP / SL). get_confirmation_status reports enablement, feed/Telegram readiness and "
                 "registered setup counts. Never places orders.",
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


def setup_ages_min(collection, now):
    """Minutes sweep -> MSS -> entry. Recorded only: there is no time limit until real numbers justify one."""
    sweep = ((collection or {}).get("sweep") or {}).get("sweep_ts_ms")
    mss = ((collection or {}).get("structure_shift") or {}).get("timestamp_ms")
    if sweep is None or mss is None:
        return None
    return {"sweep_mss": round((mss - sweep) / 60_000, 1), "mss_entry": round((now - mss) / 60_000, 1)}


def follow_unified_entry(db, item, audit, when):
    """A delivered REAL CONFIRMATION joins the journal, so follow() reports its TPs and SL like any other entry."""
    if any(e.get("dedup") == item["dedup_key"] for e in state["journal"]):
        return
    sig = next((x for x in db.list_signals(setup_id=item["setup_id"]) if x["dedup_key"] == item["dedup_key"]), None)
    if sig is None:
        log.warning("no signal row for %s: TP/SL will not be followed", item["dedup_key"])
        return
    # every value that could fail is read before the journal line exists: no half-made entry
    price = float((audit or {}).get("dispatch_quote") or item["candidate_exec_price"])
    spread = float((audit or {}).get("dispatch_spread") or sig["spread"])
    e = journal_add("v6", item["symbol"], "buy" if item["side"] == "LONG" else "sell", dedup=item["dedup_key"],
                    zone_tf="v6", zone_type=sig["primary_model_name"], conviction=sig["conviction"],
                    ages_min=(audit or {}).get("ages_min"),
                    sl=float(sig["sl"]), tps=[float(sig[k]) for k in ("tp1", "tp2", "tp3") if sig[k]])
    enter(e, price, spread, when)
    save()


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
    # ILOS/QM (and their limits/follow-ups) are a separate required strategy, not independent
    # consolidated V6 confirmation tickets; their existing sender must remain unchanged.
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
           f"NO TRADE {kinds['no_trade']}" + (f" · QM limit {kinds['qm']}" if kinds["qm"] else "")
           + (f" · ENTER NOW {kinds['v6']}" if kinds["v6"] else "")]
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
                           ("Hyrja", lambda e: {"plan": "HYR", "qm": "QM", "v6": "ENTER NOW"}.get(e["kind"], "CONFIRMED")),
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
    """Every 10 s the v6 scenarios, the waiting plans, the open trades and the pending limits; every 30 s V11 alarms;
    every minute the NO TRADE checks and the Sunday-evening report."""
    tick = 0
    while True:
        await asyncio.sleep(10)
        tick += 1
        if not ct.ready.is_set():
            continue
        now = now_ms()
        if tick % 3 == 0:
            try:
                await v11_alarm_step(now)
            except Exception as e:
                log.warning("V11 alarms: %s", e)
        if state["v6"]["watches"]:
            try:
                await v6_step(now)
            except Exception as e:
                log.warning("v6: %s", e)
        if state["v13"]["setups"] or state["v13"]["outbox"]:
            try:
                await v13_step(now)
            except Exception as e:
                log.warning("v13: %s", e)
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
        if await telegram("✅ IC Markets Live Data: Telegram-i u lidh. Këtu vijnë njoftimet e v6 (zona u prek, "
                          "HYR TANI me momentum), HYR TANI (ILOS) dhe alarmet e V11."):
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


async def resolve_symbol(name):
    """Wait briefly if cTrader is still completing handshake right after a Railway restart, then resolve `name`."""
    if not ct.symbols and not ct.ready.is_set():
        try:
            await asyncio.wait_for(ct.ready.wait(), 5.0)
        except TimeoutError:
            pass
    return account_symbol(name)


@tool(on=raw, name="get_prices")
async def raw_prices(
    symbols: Annotated[str, Field(description="Comma list of symbols of the user's IC Markets account")] = "XAUUSD,BTCUSD",
) -> str:
    """Live quotes right now from the user's IC Markets account: bid, ask and spread of each symbol, with the
    current time in UTC, Tirana, New York and MT5 server time."""
    names = [await resolve_symbol(x) for x in symbols.split(",") if x.strip()]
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
    return await market_data(await resolve_symbol(symbol), timeframes, bars, time_zone, levels=False)


ATH = {}  # symbol -> (fetched at, all-time high from the whole monthly history): refetched every 6 h
WEEK_FVG = {}  # (symbol, Monday 9:30 ET) -> the First Presented FVG of the week (V11 3.8), once its hour is over


async def all_time_high(name, now):
    got = ATH.get(name)
    if got is None or now - got[0] > 6 * 3_600_000:
        try:  # an extra: when it fails, CHECK H says so and the rest of V11 still comes out
            if top := await ct.all_time_high(name):
                ATH[name] = got = (now, top)
        except Exception as e:
            log.warning("all-time high of %s: %s", name, e)
    return got and got[1]


async def week_fvg(name, now):
    """V11 3.8: the first body FVG on M1 from Monday 9:30 AM ET, valid all week (from Sunday's 18:00 ET open the
    new week has none yet)."""
    d = v11.session_day(now)
    monday = v11.at_et(d - timedelta(days=d.weekday()), 570)
    if now < monday + 3 * v11.MIN:
        return None
    if (name, monday) in WEEK_FVG:
        return WEEK_FVG[(name, monday)]
    rows = await ct.range_bars(name, "M1", monday, min(now, monday + 3_600_000))
    g = v11.first_gap(rows)
    found = g and {"side": "bull" if g[1] > 0 else "bear", "zone": [g[2], g[3]], "ce": (g[2] + g[3]) / 2,
                   "t": v11.stamp(rows[g[0] - 1][0])}
    if found or now >= monday + 3_600_000:
        WEEK_FVG[(name, monday)] = found
    return found


async def news_et(now):
    """High-impact USD events, 1 h ago to 12 h ahead, in ET (the ForexFactory calendar, read once an hour)."""
    out = await news(now)
    if out.get("news_status") != "ok":
        return out
    return [{"et": v11.stamp(t), "in_min": round((t - now) / v11.MIN), "title": title}
            for t, title, _ in news_cache["events"] if -3_600_000 <= t - now <= 12 * 3_600_000]


ALARM = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)


def alarms_end(now):
    """Plans last until the next daily close (17:10 ET); with less than 6 hours to it, until the one after, so an
    evening analysis can wait for the next sessions."""
    day = v11.session_day(now)
    until = v11.at_et(day, 17 * 60 + 10)
    while until - now < 6 * 3_600_000:
        day += timedelta(days=1)
        until = v11.at_et(day, 17 * 60 + 10)
    return until


class Condition(BaseModel):
    when: Literal["price_above", "price_below", "close_above", "close_below"] = Field(
        description="price_above / price_below: price trades beyond `level` (a wick is enough); close_above / "
                    "close_below: a `timeframe` candle closes beyond `level`")
    level: float = Field(gt=0, description="A Bid price, e.g. one get_v11_data lists under missing")
    timeframe: Literal["M5", "M15", "H1", "H4", "D1"] | None = Field(None, description="For close_*: whose close")


class Plan(BaseModel):
    side: Literal["LONG", "SHORT"]
    model: str = Field(max_length=60, description="The SECTION 5 model of the setup")
    conditions: list[Condition] = Field(min_length=1, max_length=5, description=(
        "EVERY condition still missing for a TRADE, in the order they must happen: when the last one happens, V11 "
        "gives TRADE with this plan. Never a single partial condition."))
    invalidation: Condition | None = Field(None, description="If this happens first, the plan is off")
    entry: float = Field(gt=0)
    sl: float = Field(gt=0)
    tp1: float = Field(gt=0)
    tp2: float | None = Field(None, gt=0)
    tp3: float | None = Field(None, gt=0)
    in_kill_zone: bool | None = Field(None, description=(
        "The last condition counts only inside a trade Kill Zone with no Time Distortion. Default: no for XAUUSD "
        "and crypto (no hour rule), yes for other symbols"))
    note: str = Field("", max_length=200, description="Short, in the user's language: it goes in the Telegram message")


def check_plan(i, p, bid):
    """A plan as V11 would take it when it completes, or a ValueError saying what is wrong with it."""
    s = 1 if p.side == "LONG" else -1
    for c in p.conditions + ([p.invalidation] if p.invalidation else []):
        if c.when.startswith("close_") and not c.timeframe:
            raise ValueError(f"plan {i}: {c.when} {c.level} needs timeframe: M5, M15, H1, H4 or D1")
    first = p.conditions[0]
    if bid and (first.when == "price_above" and first.level <= bid or first.when == "price_below" and first.level >= bid):
        raise ValueError(f"plan {i}: {first.when} {first.level} is already true at the Bid {bid}: "
                         "list only what is still missing")
    tps = [t for t in (p.tp1, p.tp2, p.tp3) if t]
    if not ((p.entry - p.sl) * s > 0 and all((b - a) * s > 0 for a, b in zip([p.entry] + tps, tps))):
        raise ValueError(f"plan {i}: a {p.side} needs SL {'<' if s > 0 else '>'} entry {'<' if s > 0 else '>'} "
                         "TP1, then TP2, TP3 further")
    rr = (p.tp1 - p.entry) / (p.entry - p.sl)
    if rr < 2:
        raise ValueError(f"plan {i}: RR 1:{rr:.2f} is below 1:2, so V11 would refuse it when it completes")
    return rr


def describe(p, digits):
    """A watched plan in words, for the tool's answer."""
    f = lambda v: f"{v:.{digits}f}"  # noqa: E731
    conds = " → ".join(v11.what(c, digits) for c in p["conditions"])
    inv = f"; off if {v11.what(p['invalidation'], digits)}" if p.get("invalidation") else ""
    zone = " (the last one in a Kill Zone)" if p["in_kill_zone"] else " (any time)"
    return (f"{p['side']} {p['model']}: {conds}{zone}{inv}; entry {f(p['entry'])}, SL {f(p['sl'])}, "
            f"TP1 {f(p['tp1'])}, RR 1:{p['rr']:.1f}")


async def v11_alarm_step(now):
    """The watched plans (every 30 s from watch): each plan's conditions in order; a completed plan or one its
    invalidation cancelled -> one Telegram message, and it is no longer watched."""
    book = state.get("v11_alarms", {})
    for name in list(book):
        a = book.get(name)  # set_alarms may have replaced or cleared it while this step awaited
        if a is None:
            continue
        if now >= a["until"] or not a.get("plans"):  # ended, emptied, or set by an older server
            del book[name]
            save()
            continue
        _, bid, _ = await quote(name)
        m1 = await history(name, "M1", min(600, (now - a["checked"]) // 60_000 + 3), bid, now)
        m5 = await history(name, "M5", min(300, (now - a["checked"]) // 300_000 + 3), bid, now)
        before = sum(len(p.get("met", [])) for p in a["plans"])
        texts, keep = [], []
        for p in a["plans"]:
            result = v11.advance(p, m1, m5, a["checked"], now)
            if result == "done":
                texts.append(v11.plan_text(name, p, bid, now, a["digits"]))
            elif result == "cancelled":
                texts.append(v11.cancel_text(name, p, now, a["digits"]))
            else:
                keep.append(p)
        a["checked"], a["plans"] = now, keep
        if texts or sum(len(p.get("met", [])) for p in keep) != before:
            save()
        for text in texts:
            await telegram(text)


@tool(annotations=ALARM, on=raw, name="set_alarms")
async def raw_set_alarms(
    symbol: RAW_SYMBOL,
    plans: Annotated[list[Plan], Field(max_length=4, description="The complete plans of a NO TRADE; [] clears")],
) -> str:
    """Telegram alarms for the complete plans of a NO TRADE: a plan is the setup the analysis would take, with every
    condition still missing for a TRADE in order, its invalidation, and entry / SL / TP (RR at least 1:2). The server
    only watches: it sends one Telegram message when a whole plan has completed (each condition after the one
    before, at any time for XAUUSD and crypto) or when its invalidation came first, never for a single
    condition. Replaces the symbol's plans; [] clears them (after a TRADE). Plans end at the next daily close (17:10
    ET), or the one after when that is less than 6 hours away. Levels are Bid prices."""
    name = await resolve_symbol(symbol)
    book = state.setdefault("v11_alarms", {})
    if not plans:
        book.pop(name, None)
        save()
        return f"{name}: no plans watched (cleared)."
    digits, bid, _ = await quote(name)
    now = now_ms()
    watched = []
    for i, p in enumerate(plans, 1):
        rr = check_plan(i, p, bid)
        x = p.model_dump()
        x.update(rr=rr, met=[], in_kill_zone=(not v11.no_hours(name)) if p.in_kill_zone is None
                 else p.in_kill_zone)
        watched.append(x)
    until = alarms_end(now)
    book[name] = {"plans": watched, "checked": now, "until": until, "digits": digits}
    save()
    tg = "on" if env("TELEGRAM_BOT_TOKEN") and env("TELEGRAM_CHAT_ID") else \
        "OFF: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID are not set on the server"
    return "\n".join([f"{name}: {len(watched)} plan(s) watched until {v11.stamp(until)} ET, Telegram {tg}:"] +
                     [f"- {describe(x, digits)}" for x in watched])


@tool(on=raw, name="get_v11_data")
async def raw_v11_data(symbol: RAW_SYMBOL) -> str:
    """ICT Sniper Analysis V11 measured on the live IC Markets candles of a symbol: every level exact, ready for the
    V11 output, so the analysis computes nothing. It decides nothing: the PDA, the model, TRADE / NO TRADE and entry /
    SL / TP are the analysis' own. JSON: ET time, Kill Zones, macros, Time Distortion, the next model window; checks
    D-I (gaps, ATH from the whole history, large range day); bias D1/H4/H1 and M15/M5 with BOS/MSS; structure_breaks
    (the exact close that breaks structure next, per timeframe); premium/discount; OTE; PDA arrays per timeframe (body
    FVGs with fill % and status, inversion FVGs, order blocks with CISD, breakers, mitigation, rejection and
    suspension blocks, BPRs, ages, immediate rebalance); the latest bullish and bearish swing point per timeframe;
    liquidity (PDH/PDL, PWH/PWL, Asian range with SDs, session highs/lows, BSL/SSL, EQH/EQL, what was taken today);
    RTH opening range gaps; Judas swing; opening ranges; Silver Bullet; Lunch Macro; day profile; entry-model
    signals; per direction: confirmations (M1-M4, S1-S7 measured, with their basis), model_criteria (what each SECTION
    5 model still lacks) and missing (what is missing, with the exact level / time, ready for set_alarms);
    high-impact USD news. Prices are Bid, closed candles only. Read-only."""
    name = await resolve_symbol(symbol)
    digits, bid, ask = await quote(name)
    if not (bid and ask):
        raise ValueError(f"No live quote for {name} yet (market closed?); try again in a minute")
    now = now_ms()
    closed = {}
    for tf, count in (("M1", 1500), ("M5", 2200), ("M15", 600), ("H1", 1600)):
        rows = await history(name, tf, count, bid, now)
        closed[tf] = [b for b in rows if b[0] + PERIOD_MIN[tf] * 60_000 <= now]
    if not all(closed.values()):
        raise ValueError(f"No candles for {name} yet; try again in a minute")
    try:
        week = await week_fvg(name, now)
    except Exception as e:  # an extra, like the ATH
        log.warning("first presented FVG of the week, %s: %s", name, e)
        week = None
    out = v11.pack(name, closed["M1"], closed["M5"], closed["M15"], closed["H1"], bid, ask, now, digits,
                   ath=await all_time_high(name, now), week_fvg=week, news=await news_et(now))
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"))


async def v6_trend(symbol, side, bid, now):
    """The H4 trend on the trade's side: the last closed H4 close beyond the one 30 candles earlier (None: unknown).
    cTrader serves candles up to H1 here, so H4 is built from H1 as on the MT5 charts."""
    h1 = await history(symbol, "H1", (v6.TREND_BARS + 3) * 4 + 8, bid, now)
    h4 = [x for x in aggregate(h1, "H4") if x[0] != bucket(now, "H4")]
    if len(h4) <= v6.TREND_BARS:
        return None
    up = h4[-1][4] > h4[-1 - v6.TREND_BARS][4]
    return up if side == "LONG" else not up


async def v6_step(now):
    await v6.step(state, now, quote, history, v6_trend, confirmation.muted(telegram), save)


_ZF_RUNTIME = {
    "db": None,
    "engine": None,
    "queue": None,
    "cache": None,
    "outbox": None,
    "post_signal": None,
    "latency": None,
    "ab_runner": None,
    "wakeup": None,
    "dispatch_wakeup": None,
    "last_cache_sync_ms": {},
    "cache_sync_backoff_until_ms": {},
    "init_error": None,
    "config": None,
}


_CACHE_SYNC_BACKOFF_MS = 30_000


def _zf_cache_sync_due(symbol: str, now: int) -> bool:
    backoff = _ZF_RUNTIME.setdefault("cache_sync_backoff_until_ms", {})
    return now >= backoff.get(symbol.upper(), 0)


async def _zf_sync_symbol_cache(
    symbol: str, now: int, bid: float | None = None
) -> bool:
    """Attempt one cache sync; suppress retries for 30s after any failure."""
    sym = symbol.upper()
    if not _zf_cache_sync_due(sym, now):
        return False
    try:
        if bid is None:
            _, bid, _ = await quote(sym)
        if not bid:
            return False
        await _zf_warm_symbol_cache(sym, float(bid), now)
    except asyncio.CancelledError:
        raise
    except Exception:
        _ZF_RUNTIME.setdefault("cache_sync_backoff_until_ms", {})[sym] = (
            now + _CACHE_SYNC_BACKOFF_MS
        )
        raise
    cache_obj = _ZF_RUNTIME.get("cache")
    if cache_obj is None or cache_obj.is_warmed(sym):
        _ZF_RUNTIME.setdefault("cache_sync_backoff_until_ms", {}).pop(sym, None)
    return True


def _zf_cache_sync_plan(active_syms: set[str], now: int) -> list[str]:
    """Sync stale active symbols and every symbol with unresolved queue evidence."""
    q = _ZF_RUNTIME["queue"]
    metrics = q.metrics()
    candidates = set(active_syms)
    for key in (
        "overflow_symbols",
        "out_of_order_symbols",
        "reconnect_uncertain_symbols",
    ):
        candidates.update(metrics.get(key) or ())
    planned = []
    for sym in candidates:
        if not _zf_cache_sync_due(sym, now):
            continue
        last_sync = _ZF_RUNTIME.setdefault("last_cache_sync_ms", {}).get(sym, 0)
        if q.resync_required(sym) or (
            sym in active_syms and now - last_sync >= 60_000
        ):
            planned.append(sym)
    return sorted(planned)


def _zf_broker_specs() -> dict[str, dict]:
    specs = {}
    fn = getattr(ct, "symbol_spec", None)
    if not callable(fn):
        return specs
    for sym in SYMBOLS:
        s = fn(sym)
        if s:
            specs[sym] = s
    return specs


def _zf_refresh_unified_correlation_ids(db) -> list[str]:
    """Persist the correlation ids ("<setup_id>:v<version>") of every persisted Unified v6.1
    contract on the confirmation box (state.json). The legacy pipeline uses this set to
    recognize records that track a persisted Unified contract (Task 21 notification-authority
    cutover: Unified is the sole user-facing Telegram authority for them)."""
    try:
        ids = sorted({f"{r['setup_id']}:v{r['setup_version']}" for r in db.list_setups()})
    except Exception as e:
        log.warning("zf_v6 correlation id refresh failed: %s", e)
        ids = None
    if ids is not None:
        box = confirmation.ensure_state(state)
        box["unifiedCorrelationIds"] = ids
    return ids or []


def _get_zf():
    """Initialize SQLite + UnifiedV6Pipeline lazily or at startup.

    Startup resilience (Section 4):
    - If SQLite init or migration fails, NEVER corrupts/touches state.json and NEVER silently
      permits unsafe unified execution.
    - Sets `_ZF_RUNTIME["init_error"]` explicitly and raises RuntimeError ONLY to unified callers;
      in LEGACY_COMPATIBILITY / UNIFIED_SHADOW, `main()`, `/health`, and the existing confirmation
      pipeline keep operating safely!
    """
    if _ZF_RUNTIME["engine"] is None:
        cfg = zf_load_config(DATA)
        zf_mode_store.configure(DATA)
        _ZF_RUNTIME["config"] = cfg
        try:
            db = ZFDatabase(cfg.db_path)
            eng = UnifiedV6Pipeline(db, cfg)
            _ZF_RUNTIME["db"] = db
            _ZF_RUNTIME["engine"] = eng
            _ZF_RUNTIME["queue"] = OrderedEventQueue(maxsize=cfg.event_queue_maxsize, max_clock_skew_ms=cfg.max_clock_skew_ms)
            _ZF_RUNTIME["cache"] = EventMarketCache()
            _ZF_RUNTIME["outbox"] = OutboxDispatcher(db, cfg)
            _ZF_RUNTIME["post_signal"] = PostSignalMonitor(db)
            _ZF_RUNTIME["latency"] = LatencyTracker()
            _ZF_RUNTIME["ab_runner"] = zf_zone_models.build_ab_runner(db, cfg)
            _ZF_RUNTIME["init_error"] = None
            _zf_refresh_unified_correlation_ids(db)
            db_info = db.readiness_info()
            c_cfg = confirmation.settings()
            live_check = zf_check_live_readiness(cfg, _zf_broker_specs())
            log.info(
                "zf_v6 ready: operating_mode=%s zf_mode=%s live_enter_now=%s allow_legacy_v6=%s "
                "lir_mode=%s "
                "db_path=%s db_source=%s journal_mode=%s schema_v=%d live_ready=%s blockers=%s",
                cfg.operating_mode, cfg.mode, cfg.live_enter_now_enabled, c_cfg.allow_legacy_v6,
                zf_mode_store.current_mode(),
                db_info["path"], cfg.db_path_source, db_info["journal_mode"], db_info["schema_version"],
                live_check["ready"], live_check["blockers"],
            )
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            _ZF_RUNTIME["init_error"] = err
            log.critical(
                "zf_v6 SQLite init/migration FAILED (state.json untouched; unified engine disabled/fail-closed): "
                "operating_mode=%s db_path=%s error=%s",
                cfg.operating_mode, cfg.db_path, err,
            )
            raise RuntimeError(f"Unified v6.1 SQLite unavailable ({err})") from exc
    return _ZF_RUNTIME["db"], _ZF_RUNTIME["engine"]


def _get_zf_safe():
    """Return (db, engine, init_error) without crashing callers when unified DB is degraded."""
    try:
        db, eng = _get_zf()
        return db, eng, None
    except Exception as exc:
        return None, None, _ZF_RUNTIME.get("init_error") or f"{type(exc).__name__}: {exc}"


def _zf_symbol_spec(symbol: str, digits: int) -> SymbolSpec:
    raw_spec = ct.symbol_spec(symbol)
    if raw_spec:
        return SymbolSpec.from_digits(
            symbol,
            int(raw_spec["digits"]),
            pip_position=int(raw_spec["pip_position"]),
            tick_size=raw_spec["tick_size"],
        )
    return default_symbol_spec(symbol, digits)


def _on_spot_event(meta: dict) -> None:
    """Read-only cTrader SPOT_EVENT listener: enqueues EVERY tick in strict chronological order
    with independent per-side BID/ASK timestamps and connection epoch (NO latest-quote coalescing!).
    Overflow fails closed in OrderedEventQueue."""
    _get_zf()
    q: OrderedEventQueue = _ZF_RUNTIME["queue"]
    sid = meta.get("symbolId")
    sym = next((name for name, s in ct.symbols.items() if s == sid), None)
    if not sym:
        return
    bid, ask = meta.get("bid"), meta.get("ask")
    if not (bid and ask):
        return
    q.push_tick(
        sym,
        bid,
        ask,
        meta.get("timestamp_ms"),
        meta.get("received_ms") or now_ms(),
        int(meta.get("broker_sequence") or 0),
        event_id=meta.get("event_id"),
        bid_broker_ts_ms=meta.get("bid_broker_ts_ms"),
        ask_broker_ts_ms=meta.get("ask_broker_ts_ms"),
        bid_receive_ts_ms=meta.get("bid_receive_ts_ms"),
        ask_receive_ts_ms=meta.get("ask_receive_ts_ms"),
        last_bid_update_event_id=meta.get("last_bid_update_event_id"),
        last_ask_update_event_id=meta.get("last_ask_update_event_id"),
        quote_pair_skew_ms=meta.get("quote_pair_skew_ms"),
        quote_validity=meta.get("quote_validity", "VALID"),
        connection_epoch=int(meta.get("connection_epoch") or 0),
        local_ingress_sequence=int(meta.get("local_ingress_sequence") or meta.get("sequence") or 0),
        broker_sequence=meta.get("broker_sequence"),
    )


def _on_bar_close_event(sid: int, tf: str, bar_tuple: tuple, recv_ms: int) -> None:
    """Prompt trendbar-close listener (Phase 5D): delivers finalized closed bars to OrderedEventQueue
    immediately on rollover — ZERO 60s wait for periodic cache refresh!"""
    _get_zf()
    sym = next((name for name, s in ct.symbols.items() if s == sid), None)
    if not sym:
        return
    bar = ZFBar.from_tuple(tf, bar_tuple, recv_ms)
    if bar.closed:
        _ZF_RUNTIME["queue"].push_bar_close(sym, bar, recv_ms)


async def _zf_warm_symbol_cache(symbol: str, bid: float, now: int) -> None:
    """Warm & sync the in-memory closed-bar cache (plus twin SMT partner bars) BEFORE hot-path tick eval."""
    _, engine = _get_zf()
    cache: EventMarketCache = _ZF_RUNTIME["cache"]
    q: OrderedEventQueue = _ZF_RUNTIME["queue"]
    m1_raw = await history(symbol, "M1", 120, bid, now)
    m5_raw = await history(symbol, "M5", 100, bid, now)
    m15_raw = await history(symbol, "M15", 64, bid, now)
    h1_raw = await history(symbol, "H1", 240, bid, now)
    h4_raw = aggregate(h1_raw, "H4")
    d1_raw = aggregate(h1_raw, "D1")
    bars_by_tf = {
        "M1": [ZFBar.from_tuple("M1", b, now) for b in m1_raw],
        "M5": [ZFBar.from_tuple("M5", b, now) for b in m5_raw],
        "M15": [ZFBar.from_tuple("M15", b, now) for b in m15_raw],
        "H1": [ZFBar.from_tuple("H1", b, now) for b in h1_raw],
        "H4": [ZFBar.from_tuple("H4", b, now) for b in h4_raw],
        "D1": [ZFBar.from_tuple("D1", b, now) for b in d1_raw],
    }
    cache.warm_from_bars(symbol, bars_by_tf, now)
    if not cache.is_warmed(symbol.upper()):
        # Empty/partial history is not ready: bound retries with the existing sync backoff so
        # the tick hot path never hammers history() while no closed candles exist yet.
        _ZF_RUNTIME.setdefault("cache_sync_backoff_until_ms", {})[symbol.upper()] = (
            now + _CACHE_SYNC_BACKOFF_MS
        )
    _ZF_RUNTIME["last_cache_sync_ms"][symbol.upper()] = now
    # Twin-symbol SMT partner bars (off hot path)
    twin_map = {"EURUSD": ("GBPUSD",), "GBPUSD": ("EURUSD",), "XAUUSD": ("XAGUSD",), "XAGUSD": ("XAUUSD",)}
    for partner in twin_map.get(symbol.upper(), ()):
        if partner in ct.symbols:
            try:
                _, pbid, _ = await quote(partner)
                if pbid:
                    pm5 = await history(partner, "M5", 80, pbid, now)
                    cache.set_partner_bars(partner, [ZFBar.from_tuple("M5", b, now) for b in pm5])
            except Exception:
                pass
    try:
        got = await news(now)
        if got.get("news_status") == "ok" and news_cache.get("events") is not None:
            cache.set_news(
                [{"ms": int(t), "title": title} for t, title, _ in news_cache["events"]
                 if now - 3_600_000 <= t <= now + 3 * 3_600_000],
                now,
            )
        else:
            cache.set_news(None, now)
    except Exception:
        cache.set_news(None, now)
    q.mark_resynced(symbol)


# #7 (approved option A): a setup that stays WATCHING only because price already ran beyond TP1
# (U23 MISSED_ENTRY, "never chase") is re-evaluated at most once per interval on TICKS. Closed-bar
# and non-tick events always evaluate (force). Throttling only SKIPS an evaluation; a skipped setup
# is never marked PASS, and a setup whose U23 is no longer MISSED_ENTRY is evaluated every tick again.
MISSED_ENTRY_EVAL_INTERVAL_MS = 5_000
_ZF_MISSED_LAST_EVAL: dict[tuple[str, int], int] = {}


def _zf_u23_missed_entry(outcome) -> bool:
    gate = (getattr(outcome, "gate_matrix", None) or {}).get("U23_MODEL_TRIGGER_AND_PRICE") or {}
    return gate.get("status") == "FAIL" and "MISSED_ENTRY" in str(gate.get("detail", ""))


def _zf_skip_missed_entry(key: tuple[str, int], now: int, *, force: bool) -> bool:
    if force:
        return False
    last = _ZF_MISSED_LAST_EVAL.get(key)
    if last is None:
        return False
    elapsed = now - last
    # A negative elapsed time (clock went backwards, e.g. replay) is never throttled.
    return 0 <= elapsed < MISSED_ENTRY_EVAL_INTERVAL_MS


def _zf_note_missed_entry(key: tuple[str, int], outcome, now: int) -> None:
    if _zf_u23_missed_entry(outcome):
        _ZF_MISSED_LAST_EVAL[key] = now
    else:
        _ZF_MISSED_LAST_EVAL.pop(key, None)


async def _zf_evaluate_symbol(
    symbol: str,
    now: int,
    tick: ZFTick | None = None,
    *,
    allow_dispatch: bool = True,
    ingest_tick: bool = True,
    partner_bars: dict[str, list[ZFBar]] | None = None,
    run_ab: bool = True,
    force_eval: bool = False,
) -> None:
    """Hot-path evaluation using strictly the warmed EventMarketCache (ZERO history() calls inside tick path!).
    When `allow_dispatch=False` (inside batch drain), candidate outbox rows are staged WITHOUT sending until
    the entire drained batch has updated `cache` (the latest authoritative market state)!
    """
    import time as _time
    t0 = _time.perf_counter() * 1000.0
    db, engine = _get_zf()
    cache: EventMarketCache = _ZF_RUNTIME["cache"]
    q: OrderedEventQueue = _ZF_RUNTIME["queue"]
    outbox: OutboxDispatcher = _ZF_RUNTIME["outbox"]
    ps: PostSignalMonitor = _ZF_RUNTIME["post_signal"]
    lat: LatencyTracker = _ZF_RUNTIME["latency"]

    # PHASE 5D FIX: ALWAYS ingest the incoming tick into `latest_market_state` BEFORE the `active` early-return,
    # so post-stage ticks (e.g. OUTSIDE right after EXECUTABLE_ALERTED) ALWAYS update dispatch revalidation state!
    if tick is not None and ingest_tick:
        cache.ingest_tick(tick)
    active = db.list_setups(symbol=symbol, active_only=True)
    if not active:
        # /lir: A/B keep following zones the old system stopped evaluating (NEEDS_REANALYSIS,
        # MISSED_ENTRY) even when NO active setup remains for this symbol.
        if run_ab:
            _lir_ab_tick(symbol, tick, now)
        return
    if tick is None:
        meta = ct.latest_tick_meta(symbol)
        if meta and meta.get("bid") and meta.get("ask"):
            tick = ZFTick.from_raw(
                symbol, meta["bid"], meta["ask"], meta.get("timestamp_ms"),
                meta["received_ms"], int(meta.get("broker_sequence") or 0),
                event_id=meta.get("event_id"),
                bid_broker_ts_ms=meta.get("bid_broker_ts_ms"),
                ask_broker_ts_ms=meta.get("ask_broker_ts_ms"),
                bid_receive_ts_ms=meta.get("bid_receive_ts_ms"),
                ask_receive_ts_ms=meta.get("ask_receive_ts_ms"),
                last_bid_update_event_id=meta.get("last_bid_update_event_id"),
                last_ask_update_event_id=meta.get("last_ask_update_event_id"),
                quote_pair_skew_ms=meta.get("quote_pair_skew_ms"),
                quote_validity=meta.get("quote_validity", "VALID"),
                connection_epoch=int(meta.get("connection_epoch") or 0),
                local_ingress_sequence=int(meta.get("local_ingress_sequence") or meta.get("sequence") or 0),
                broker_sequence=meta.get("broker_sequence"),
            )
            if ingest_tick:
                cache.ingest_tick(tick)
    if not cache.is_warmed(symbol) and tick is not None:
        await _zf_sync_symbol_cache(symbol, now, bid=float(tick.bid))

    bars_by_tf = cache.bars_by_tf(symbol, now)
    fault = q.fault_for(symbol)
    reconn = q.is_reconnect_uncertain(symbol)
    news_ev = cache.get_news()
    sp_base = cache.get_spread_baseline(symbol)
    p_bars = partner_bars if partner_bars is not None else cache.get_partner_bars()

    for row in active:
        key = (row["setup_id"], row["setup_version"])
        if _zf_skip_missed_entry(key, now, force=force_eval):
            continue
        out = engine.evaluate(
            row["setup_id"], row["setup_version"],
            tick=tick, raw_bars_by_tf=bars_by_tf,
            connected=ct.ready.is_set(), now_ms=now,
            queue_fault=fault, reconnect_uncertain=reconn, wall_now_ms=now_ms(),
            news_events=news_ev, spread_baseline=sp_base,
            partner_bars=p_bars,
            daily_losses_today=ps.user_confirmed_daily_losses(now),
            persist=True,
        )
        _zf_note_missed_entry(key, out, now)
        # Phase 5B.4: NEVER call record_signal_emitted / SIGNAL_SENT here before delivery ACK!
        if out.should_enqueue_outbox and out.outbox_item and engine.config.operating_mode != "UNIFIED_SHADOW":
            init_st = "SUPPRESSED_PAPER" if engine.config.mode != "live" or not engine.config.live_enter_now_enabled else "OUTBOX_PENDING"
            ps.record_lifecycle_event(
                setup_id=out.setup_id, setup_version=out.setup_version,
                symbol=out.symbol, side=out.side, status=init_st,
                reference_alert_price=out.outbox_item["candidate_exec_price"],
                sl=out.evidence["risk"]["sl"], tp1=out.evidence["risk"]["tp1"],
                tp2=out.evidence["risk"].get("tp2"), tp3=out.evidence["risk"].get("tp3"),
                now_ms=now, note=f"staged:{init_st}",
            )
        # UNIFIED_SHADOW: exact 1:1 correlated shadow comparison (NO symbol guesswork, isolated from trade accounting!)
        if engine.config.operating_mode == "UNIFIED_SHADOW":
            corr_id = f"{out.setup_id}:v{out.setup_version}"
            records = (state.get("confirm") or {}).get("records") or {}
            correlated_legacy = records.get(corr_id)
            if correlated_legacy is None:
                correlated_legacy = next(
                    (r for r in records.values()
                     if (r.get("setup") or {}).get("shadowCorrelationId") == corr_id),
                    None,
                )
            zf_record_shadow_comparison(
                db,
                setup_id=out.setup_id,
                setup_version=out.setup_version,
                symbol=symbol,
                eval_out=out,
                legacy_record=correlated_legacy,
                now_ms=now,
            )

    # /lir: the independent zone models A/B run on EVERY price, outside the old gate chain.
    # They keep following zones the old system refuses (NEEDS_REANALYSIS / MISSED_ENTRY) and
    # are suppressed entirely in /vjeter. Alerting only — the bot never opens orders.
    if run_ab:
        _lir_ab_tick(symbol, tick, now, bars_by_tf)

    if allow_dispatch:
        _zf_notify_dispatch()
    t1 = _time.perf_counter() * 1000.0
    lat.record(
        broker_ts_ms=tick.timestamp_ms if tick else None,
        receive_ts_ms=tick.received_ms if tick else now,
        process_start_ms=t0,
        process_done_ms=t1,
    )


def _zf_notify_dispatch() -> None:
    wakeup = _ZF_RUNTIME.get("dispatch_wakeup")
    if wakeup is not None:
        wakeup.set()


def _lir_ab_tick(symbol: str, tick: ZFTick | None, now: int, bars_by_tf: dict | None = None) -> None:
    """/lir: run the zone models A/B for one symbol on one price (alerting only, no orders)."""
    if not zf_mode_store.lir_active() or tick is None:
        return
    runner = _ZF_RUNTIME.get("ab_runner")
    if runner is None:
        return
    try:
        runner.sync(now)
        cache = _ZF_RUNTIME["cache"]
        bars = bars_by_tf if bars_by_tf is not None else cache.bars_by_tf(symbol, now)
        news_ev = cache.get_news() if zf_mode_store.mes_active() else None
        if runner.on_tick(symbol, tick, bars, now, ct.ready.is_set(), news_events=news_ev):
            _zf_notify_dispatch()
    except Exception:
        log.exception("lir zone models A/B failed for %s", symbol)


def _lir_revalidate_ab_dispatch(item: dict, fresh_tick: ZFTick | None, ts_now: int,
                                runner, *, connected: bool) -> tuple[bool, str, str | None, dict]:
    """/lir pre-send recheck for zone-model A/B rows: ONLY the point-3 conditions —
    fresh quote, spread within the contract maximum, the entry price still inside the
    ticket's zone, and never beyond SL/TP1. The old gate chain is intentionally NOT
    consulted for these rows (module-level so tests can call it directly)."""
    audit: dict = {
        "dispatch_timestamp": ts_now,
        "authority": "LIR_ZONE_MODELS",
        "dispatch_validation_result": "ABORTED",
    }
    if fresh_tick is None or fresh_tick.bid <= 0 or fresh_tick.ask <= 0:
        audit["blocking_reasons"] = ["no fresh quote before dispatch"]
        return False, "no fresh quote before dispatch", item["telegram_text"], audit
    price = fresh_tick.ask if str(item.get("quote_side") or "ASK").upper() == "ASK" else fresh_tick.bid
    audit.update({"dispatch_quote": price, "dispatch_spread": fresh_tick.spread})
    tr = runner.zones.get(zf_zone_models.zone_key_of(item["setup_id"], item["setup_version"])) if runner else None
    reasons: list[str] = []
    if tr is not None and tr.max_spread > 0 and fresh_tick.spread > tr.max_spread:
        reasons.append(f"spread {fmt_price(fresh_tick.spread, tr.digits)} > max {fmt_price(tr.max_spread, tr.digits)}")
    low, high = item.get("valid_entry_low"), item.get("valid_entry_high")
    if not (isinstance(low, str) and isinstance(high, str) and low and high):
        reasons.append("missing valid entry band")
    else:
        in_band = Decimal(str(low)) <= Decimal(str(price)) <= Decimal(str(high))
        if zf_zone_models.is_ab_warning(item):
            in_band = True  # informational rows carry no entry price
        elif not in_band:
            reasons.append(f"entry price {price} outside valid entry {low}–{high}")
        if tr is not None and tr.tps and not zf_zone_models.is_ab_warning(item):
            px, f = Decimal(str(price)), tr.f()
            if f > 0 and (px > tr.tps[0] or px <= tr.sl):
                reasons.append("entry beyond TP1/SL before dispatch")
            if f < 0 and (px < tr.tps[0] or px >= tr.sl):
                reasons.append("entry beyond TP1/SL before dispatch")
    audit["dispatch_validation_result"] = "APPROVED" if not reasons else "ABORTED"
    audit["blocking_reasons"] = reasons[:6]
    return (not reasons), (", ".join(reasons[:3]) or "OK"), item["telegram_text"], audit


async def _zf_dispatch_outbox(now_hint: int | None = None) -> list[dict]:
    """Full dispatch-time safety revalidation against the LATEST authoritative `cache` snapshot (Phase 5B.1/5B.2/5B.4)."""
    db, engine = _get_zf()
    cache: EventMarketCache = _ZF_RUNTIME["cache"]
    q: OrderedEventQueue = _ZF_RUNTIME["queue"]
    outbox: OutboxDispatcher = _ZF_RUNTIME["outbox"]
    ps: PostSignalMonitor = _ZF_RUNTIME["post_signal"]

    def _safety_ok(sid: str, sym: str, ver: int) -> tuple[bool, str]:
        r = db.get_setup(sid, ver)
        if r is None or r["permanent_invalidation"] or r["engine_status"] in ("INVALIDATED", "CANCELLED", "EXPIRED", "SUPERSEDED"):
            return False, "setup invalidated/cancelled/expired/superseded before dispatch"
        if not ct.ready.is_set():
            return False, "broker disconnected before dispatch"
        if q.fault_for(sym) or q.is_reconnect_uncertain(sym):
            return False, "queue fault or reconnect uncertainty before dispatch"
        if zf_mode_store.lir_active():
            # /lir: point-3 conditions only — spread, fresh price, connection, no duplication
            # (session/news/HTF/RR/SL-limit/touch/shadow checks are removed in /lir).
            return True, "lir: point-3 conditions only"
        if engine.config.operating_mode == "UNIFIED_LIVE":
            chk = zf_check_live_readiness(engine.config, _zf_broker_specs(), critical_symbols=(sym.upper(),))
            if not chk["ready"]:
                return False, "UNIFIED_LIVE readiness blocked: " + "; ".join(chk["blockers"])
        return True, "ok"

    def _revalidate_dispatch(item: dict, latest_tick: ZFTick, ts_now: int) -> tuple[bool, str, str | None, dict]:
        sym = item["symbol"]
        sid = item["setup_id"]
        ver = item["setup_version"]
        if zf_mode_store.lir_active() and zf_zone_models.is_ab_item(item):
            # /lir zone-model A/B tickets: the pre-send recheck verifies ONLY the point-3
            # conditions — fresh quote, spread within the contract maximum, the entry price
            # still inside the ticket's zone, and never beyond SL/TP1. The old gate chain
            # (engine.evaluate) is intentionally NOT consulted for these rows.
            return _lir_revalidate_ab_dispatch(item, latest_tick, ts_now, _ZF_RUNTIME.get("ab_runner"),
                                               connected=ct.ready.is_set())
        fresh_out = engine.evaluate(
            sid, ver,
            tick=latest_tick,
            raw_bars_by_tf=cache.bars_by_tf(sym, ts_now),
            connected=ct.ready.is_set(),
            now_ms=ts_now,
            wall_now_ms=now_ms(),
            queue_fault=q.fault_for(sym),
            reconnect_uncertain=q.is_reconnect_uncertain(sym),
            news_events=cache.get_news(),
            spread_baseline=cache.get_spread_baseline(sym),
            partner_bars=cache.get_partner_bars(),
            daily_losses_today=ps.user_confirmed_daily_losses(ts_now),
            persist=False,
            for_dispatch_revalidation=True,
        )
        ok = (fresh_out.final_decision == "ENTER NOW" and fresh_out.inspector_result.get("approved", False))
        audit = {
            "dispatch_snapshot_id": fresh_out.trace_event.get("snapshot_id"),
            "dispatch_quote": fresh_out.evidence.get("risk", {}).get("executable_price"),
            "dispatch_spread": fresh_out.evidence.get("risk", {}).get("spread"),
            "dispatch_timestamp": ts_now,
            "ages_min": setup_ages_min(fresh_out.evidence.get("collection"), ts_now),
            "dispatch_validation_result": "APPROVED" if ok else "ABORTED",
            "blocking_reasons": fresh_out.blocking_reasons[:6],
        }
        if getattr(engine.config, "agent_policy", "legacy") == "consolidated":
            audit.update({
                "authority": UNIFIED_AUTHORITY,
                "final_decision": fresh_out.final_decision,
                "inspector_approved": fresh_out.inspector_result.get("approved") is True,
                "dispatch_quote_ts_ms": fresh_out.trace_event.get("quote_ts_ms"),
                "emission_provenance": fresh_out.evidence.get("emission_provenance"),
            })
        return ok, (", ".join(fresh_out.blocking_reasons[:3]) if not ok else "OK"), fresh_out.telegram_text, audit

    def _on_delivery(item: dict, delivery: str, ts_done: int, audit: dict | None) -> None:
        st_map = {
            "DELIVERY_ACKNOWLEDGED": "DELIVERY_ACKNOWLEDGED",
            "SUPPRESSED_PAPER": "PAPER_SIMULATED_ENTRY",
            "DELIVERY_AMBIGUOUS": "DELIVERY_AMBIGUOUS",
        }
        ps_st = st_map.get(delivery, delivery)
        ps.record_lifecycle_event(
            setup_id=item["setup_id"], setup_version=item["setup_version"],
            symbol=item["symbol"], side=item["side"], status=ps_st,
            reference_alert_price=(audit or {}).get("dispatch_quote") or item["candidate_exec_price"],
            sl=None, tp1=None, tp2=None, tp3=None, now_ms=ts_done, note=f"outbox:{delivery}",
        )
        # an ambiguous send may well have reached the user, so it is followed too —
        # but /lir zone-model A/B rows are alerts, not unified entries: no follow record.
        if delivery in ("DELIVERY_ACKNOWLEDGED", "DELIVERY_AMBIGUOUS") and not zf_zone_models.is_ab_item(item):
            try:
                follow_unified_entry(db, item, audit, ts_done)
            except Exception:
                log.exception("TP/SL follow not started for %s", item["dedup_key"])

    def _on_abort(item: dict, reason: str, ts_done: int) -> None:
        if not zf_zone_models.is_ab_item(item):
            # /lir A/B rows are independent of the old candidate: an aborted alert must not
            # re-arm or re-label the old system's candidate.
            engine.rearm_after_aborted_dispatch(item["setup_id"], item["setup_version"], reason, ts_done)
        ps.record_lifecycle_event(
            setup_id=item["setup_id"], setup_version=item["setup_version"],
            symbol=item["symbol"], side=item["side"], status="DISPATCH_ABORTED",
            reference_alert_price=item["candidate_exec_price"],
            sl=None, tp1=None, tp2=None, tp3=None, now_ms=ts_done, note=reason,
        )

    ack_results = await outbox.dispatch_registration_acks(send_fn=telegram_once, now_ms_fn=now_ms)
    ack_results += await outbox.dispatch_lifecycle_notifications(send_fn=telegram_once, now_ms_fn=now_ms)
    validated_consolidated = (
        consolidated_policy_enabled()
        and getattr(engine.config, "agent_policy", "legacy") == "consolidated"
    )

    async def _send_validated_outbox(text: str) -> bool:
        # The dispatcher invokes this only after all persisted and fresh dispatch checks pass.
        # Keeping the permit inside this wrapper prevents revalidation/delivery callbacks or a
        # later item in the same drain from borrowing authority for an unrelated direct send.
        permit = _ZF_VALIDATED_OUTBOX_SEND.set(validated_consolidated)
        try:
            return await telegram_once(text)
        finally:
            _ZF_VALIDATED_OUTBOX_SEND.reset(permit)

    results = await outbox.dispatch_pending(
        send_fn=_send_validated_outbox,
        latest_tick_fn=cache.latest_tick,
        safety_ok_fn=_safety_ok,
        now_ms_fn=now_ms,
        revalidate_dispatch_fn=_revalidate_dispatch,
        on_delivery_fn=_on_delivery,
        on_abort_fn=_on_abort,
    )
    return ack_results + results


async def _zf_process_event_batch(events: list, now: int) -> list[dict]:
    """Apply each event once in chronological order, then notify dispatch.

    Coalescing (queue-lag fix): every TICK is ingested into the cache and given to the
    zone models A/B IN ORDER (their sweep / extreme tracking stays per tick). The v6 engine
    (33 gates) is evaluated ONCE per symbol per batch, on that symbol's latest tick, instead
    of once per tick. A BAR_CLOSE, DISCONNECT, RECONNECT or OVERFLOW event is never coalesced:
    the pending engine evaluation is flushed before it is applied.

    Transport/dispatch must never block the ordered market queue.
    """
    cache: EventMarketCache = _ZF_RUNTIME["cache"]
    pending: dict[str, tuple[ZFTick, int]] = {}  # symbol -> (latest tick, its receive ts)

    async def _flush(symbol: str, *, force: bool = False) -> None:
        item = pending.pop(symbol, None)
        if item is None:
            return
        tick, ts = item
        await _zf_evaluate_symbol(
            symbol, ts, tick=tick, allow_dispatch=False, ingest_tick=False, run_ab=False,
            force_eval=force,
        )

    for item in events:
        try:
            if item.kind == "TICK" and item.tick is not None:
                cache.ingest_tick(item.tick)
                _lir_ab_tick(item.symbol, item.tick, item.receive_ts_ms)  # every tick, in order
                pending[item.symbol] = (item.tick, item.receive_ts_ms)
            elif item.kind == "BAR_CLOSE" and item.bar is not None:
                await _flush(item.symbol, force=True)  # never coalesce across a closed candle
                cache.ingest_closed_bar(item.symbol, item.bar)
                # Evaluate with the latest tick available at this replay step.
                # Never fetch a newer external quote for a historical bar event.
                await _zf_evaluate_symbol(
                    item.symbol,
                    item.receive_ts_ms,
                    tick=cache.latest_tick(item.symbol),
                    allow_dispatch=False,
                    ingest_tick=False,
                    force_eval=True,
                )
            else:
                # DISCONNECT / RECONNECT / OVERFLOW: never coalesced, flush everything first.
                for sym in list(pending):
                    await _flush(sym, force=True)
        except Exception as e:
            log.warning("zf_v6 event error %s: %s", item.symbol, e)
    for sym in list(pending):
        try:
            await _flush(sym)
        except Exception as e:
            log.warning("zf_v6 event error %s: %s", sym, e)
    _zf_notify_dispatch()
    return []


async def _zf_prune_once(phase: str = "periodic"):
    """Run both allowlisted cleanups off the event loop; preserve the report result shape."""
    cfg = _ZF_RUNTIME.get("config") or zf_load_config(DATA)
    results = {}
    for table in zf_storage_cleanup.PRUNABLE_TABLES:
        results[table] = await asyncio.to_thread(
            zf_storage_cleanup.cleanup_agent_reports, cfg.db_path, phase=phase, table=table,
        )
    report_result = results.get("zf_agent_reports") or {"ok": False, "completed": False}
    combined = dict(report_result)
    combined.update({
        "ok": all(isinstance(result, dict) and result.get("ok") is True
                  for result in results.values()),
        "completed": all(isinstance(result, dict) and result.get("completed", True) is True
                         for result in results.values()),
        "rows_deleted": sum(int(result.get("rows_deleted", 0)) for result in results.values()),
        "tables": results,
    })
    return combined


async def zf_v6_prune_worker():
    """Startup pruning happens in ZFDatabase; subsequent runs are six hours apart."""
    while True:
        await asyncio.sleep(zf_storage_cleanup.PRUNE_INTERVAL_SECONDS)
        if not zf_storage_cleanup.prune_reports_enabled():
            continue
        try:
            await _zf_prune_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            cfg = _ZF_RUNTIME.get("config")
            zf_storage_cleanup.log_cleanup_failure(
                "periodic_worker", exc, getattr(cfg, "db_path", None),
            )


async def _zf_volume_alert_check(gate, *, send_fn=None, directory=None, now=None, usage=None):
    """Send a direct, non-archived Telegram alert above 80%, at most once per Tirana day."""
    if usage is None:
        cfg = _ZF_RUNTIME.get("config")
        runtime_db = _ZF_RUNTIME.get("db")
        usage = zf_storage_cleanup.volume_usage(
            directory or DATA,
            db_path=getattr(cfg, "db_path", None),
            conn=getattr(runtime_db, "conn", None),
        )
    percent = usage.get("used_percent_exact")
    if percent is None:
        percent = usage.get("used_percent")
    if percent is None:
        log.warning("STORAGE_CLEANUP volume usage unavailable: %s", usage.get("error", "UNKNOWN"))
        return False
    now = now_ms() if now is None else now
    if percent <= zf_storage_cleanup.VOLUME_ALERT_THRESHOLD_PERCENT or not gate.allows(now):
        return False
    text = (
        f"STORAGE_CLEANUP ⚠️ volumi {usage.get('path')} është {percent:.2f}% plot "
        f"({usage.get('used_mib')} / {usage.get('total_mib')} MiB; "
        f"free {usage.get('free_mib')} MiB, përfshirë "
        f"{usage.get('sqlite_freelist_mib', 0.0)} MiB SQLite freelist). "
        f"Filesystem pa rregullimin: {usage.get('filesystem_used_percent', percent):.2f}%. "
        "Kontrolloni hapësirën; pastrimi automatik prek vetëm zf_agent_reports dhe "
        "zf_agent_policy_shadow dhe nuk bën VACUUM/backup."
    )
    sender = send_fn or telegram_reply  # archive=False: no state.json save and no DB dependency
    sent = await sender(text)
    if sent:
        gate.mark(now)  # memory-first; a failed state-file write cannot block future alerts
    else:
        log.warning("STORAGE_CLEANUP volume alert was not delivered; will retry next check")
    return bool(sent)


async def zf_v6_volume_alert_worker(gate=None):
    """Independent of SQLite init/cleanup, so volume alerts still work on a full disk."""
    if gate is None:
        gate = zf_storage_cleanup.DailyAlertGate(DATA / zf_storage_cleanup.ALERT_STATE_FILENAME)
    while True:
        try:
            await _zf_volume_alert_check(gate)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("STORAGE_CLEANUP volume alert worker failed error=%s; bot continues", exc)
        await asyncio.sleep(zf_storage_cleanup.ALERT_CHECK_INTERVAL_SECONDS)


async def zf_v6_dispatch_worker():
    wakeup = asyncio.Event()
    _ZF_RUNTIME["dispatch_wakeup"] = wakeup
    try:
        while True:
            await wakeup.wait()
            wakeup.clear()
            if not ct.ready.is_set():
                continue
            try:
                await _zf_dispatch_outbox(now_ms())
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("zf_v6 dispatch worker error")
    finally:
        _ZF_RUNTIME["dispatch_wakeup"] = None


def _zf_report_stuck_outbox_rows(db) -> None:
    """Startup audit, read-only: rows left in DISPATCH_REVALIDATING / IN_FLIGHT are never re-sent.

    IN_FLIGHT may already have been accepted by Telegram, so they are only reported for a manual check.
    """
    try:
        # Threshold 0 at startup: this process has no dispatch in flight yet, so every claimed row
        # is an orphan from an earlier run, including one claimed seconds before a fast restart.
        rows = find_stuck_dispatch_rows(db, now_ms(), threshold_ms=0)
    except Exception:
        log.exception("zf_outbox stuck-row audit failed")
        return
    for r in rows:
        log.warning(
            "zf_outbox MANUAL CHECK: outbox_id=%s state=%s attempts=%s setup_id=%s symbol=%s updated_at_ms=%s (not retried automatically)",
            r["outbox_id"], r["state"], r["attempts"], r["setup_id"], r["symbol"], r["updated_at_ms"],
        )
    if rows:
        log.warning("zf_outbox: %d stuck row(s) need a manual check", len(rows))


async def zf_v6_event_loop():
    """Ordered event-driven Unified V6 loop:
    1. Replays every event strictly chronologically (`cache` updated at each event's own step —
       zero future-data leakage from later ticks/bars in the same drained batch!).
    2. Holds dispatch until the end of the batch (`allow_dispatch=False`), then runs full
       dispatch-time safety revalidation ONCE against the latest authoritative post-batch state.
    """
    _db, _eng, zf_err = _get_zf_safe()
    if zf_err or _db is None or _eng is None:
        log.critical("zf_v6_event_loop disabled due to SQLite init/migration error: %s", zf_err)
        return
    _zf_report_stuck_outbox_rows(_db)
    q: OrderedEventQueue = _ZF_RUNTIME["queue"]
    ev = asyncio.Event()
    _ZF_RUNTIME["wakeup"] = ev
    q.bind_loop_event(ev)
    _zf_notify_dispatch()
    ct.add_spot_listener(_on_spot_event)
    ct.add_bar_close_listener(_on_bar_close_event)
    was_connected = ct.ready.is_set()
    try:
        while True:
            try:
                await asyncio.wait_for(ev.wait(), timeout=15.0)
                ev.clear()
            except TimeoutError:
                pass
            now = now_ms()
            is_conn = ct.ready.is_set()
            db, _ = _get_zf()
            active_syms = {r["symbol"] for r in db.list_setups(active_only=True)}
            if was_connected and not is_conn:
                q.mark_disconnected(active_syms, now)
            was_connected = is_conn
            if not is_conn:
                continue
            # Refresh stale active caches and resolve faults, including inactive symbols.
            for sym in _zf_cache_sync_plan(active_syms, now):
                try:
                    await _zf_sync_symbol_cache(sym, now)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    log.warning(
                        "zf_v6 cache sync %s: %s; retry after 30s", sym, e
                    )
            # Drain queued events strictly in chronological order
            events = q.drain_all()
            if not events:
                for sym in active_syms:
                    try:
                        await _zf_evaluate_symbol(sym, now, allow_dispatch=True)
                    except Exception as e:
                        log.warning("zf_v6 periodic check %s: %s", sym, e)
                continue
            try:
                await _zf_process_event_batch(events, now)
            except Exception as e:
                log.warning("zf_v6 dispatch error: %s", e)
    finally:
        ct.remove_spot_listener(_on_spot_event)
        ct.remove_bar_close_listener(_on_bar_close_event)
        _ZF_RUNTIME["wakeup"] = None


V6_SIDE = Literal["LONG", "SHORT", ""]


_DOTTED_PATH_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*(?:(?:\.[A-Za-z_][A-Za-z0-9_]*)|(?:\[\d+\]))*)(?=[\s:])")


def _extract_dotted_path(message: str) -> str | None:
    """The exact dotted field path a contract-validation message starts with, if any."""
    m = _DOTTED_PATH_RE.match(str(message).strip())
    if not m:
        return None
    path = m.group(1)
    # "execution_json" is the one legitimate single-token top-level field of this tool;
    # other bare words (e.g. "Missing") are not dotted paths and must not be reported as one.
    return path if ("." in path or "[" in path or path == "execution_json") else None


def _contract_problem_scan(raw: dict) -> list[dict]:
    """Diagnostic-only structural scan of a SUBMITTED contract payload: reports additional
    missing/misnamed nested fields with their exact dotted paths. Reads the caller's payload
    only - it never invents values, never fills anything in and never changes validation
    (the authoritative rejection is always the real validator's own message)."""
    problems: list[dict] = []

    def add(path: str, message: str) -> None:
        problems.append({"field": path, "message": message})

    trap = raw.get("trap_context")
    if isinstance(trap, dict) and isinstance(trap.get("required_liquidity_events"), list):
        for i, ev in enumerate(trap["required_liquidity_events"]):
            base = f"trap_context.required_liquidity_events[{i}]"
            if not isinstance(ev, dict):
                add(base, f"{base} must be an object with required fields 'side' (BSL|SSL) and 'level'")
                continue
            if "side" not in ev:
                add(f"{base}.side", f"{base}.side: missing required field (must be 'BSL' or 'SSL')")
            if "level" not in ev:
                add(f"{base}.level", f"{base}.level: missing required field (tick-aligned price)")
    pda = raw.get("pda_context")
    if isinstance(pda, dict) and isinstance(pda.get("existing_opposing_fvgs"), list):
        for i, fg in enumerate(pda["existing_opposing_fvgs"]):
            base = f"pda_context.existing_opposing_fvgs[{i}]"
            if not isinstance(fg, dict):
                add(base, f"{base} must be an object with required fields 'lower' and 'upper'")
                continue
            if "lower" not in fg:
                if "low" in fg:
                    add(f"{base}.lower", f"{base}.lower: missing required field (use 'lower'/'upper', not 'low'/'high')")
                else:
                    add(f"{base}.lower", f"{base}.lower: missing required field (tick-aligned price)")
            if "upper" not in fg:
                if "high" in fg:
                    add(f"{base}.upper", f"{base}.upper: missing required field (use 'lower'/'upper', not 'low'/'high')")
                else:
                    add(f"{base}.upper", f"{base}.upper: missing required field (tick-aligned price)")
    fg_sec = raw.get("final_gates")
    if isinstance(fg_sec, dict):
        mrr = fg_sec.get("minimum_rr")
        if mrr is not None:
            try:
                from decimal import Decimal
                Decimal(str(mrr).strip())
            except Exception:
                add("final_gates.minimum_rr",
                    f"final_gates.minimum_rr: must be a plain positive decimal number or null "
                    f"(e.g. \"2.0\"), got {mrr!r} — ratio notation like \"2:1\" or \"2.0R\" is rejected")
        dual = fg_sec.get("dual_target_rr")
        if isinstance(dual, dict):
            for key in ("tp1_min_rr", "dol_min_rr"):
                if key in dual and dual[key] is not None:
                    try:
                        from decimal import Decimal
                        Decimal(str(dual[key]).strip())
                    except Exception:
                        add(f"final_gates.dual_target_rr.{key}",
                            f"final_gates.dual_target_rr.{key}: must be a plain decimal number, got {dual[key]!r}")
    return problems


def _is_storage_failure(exc: BaseException) -> bool:
    """True for SQLite/OS-level persistence failures (Task 23).

    These are STORAGE problems (volume full, disk I/O error, read-only or unavailable
    database) - they must NEVER be reported as a contract validation problem, because the
    submitted contract may be perfectly valid.
    """
    return isinstance(exc, (sqlite3.Error, OSError))


def _committed_registration_state(db, setup_id, setup_version) -> tuple[str, str | None]:
    """Truthfully determine the COMMITTED registration state for setup_id/version.

    Returns (state, engine_status) where state is one of:
      "REGISTERED"  - a committed Unified row was actually read;
      "ABSENT"      - the database answered and no such row exists;
      "UNKNOWN"     - the committed state could NOT be verified (e.g. the database itself is
                      failing, as when the volume is full). NEVER silently reported as ABSENT:
                      claiming "no registration was persisted" without a successful committed
                      read is exactly the false statement this function exists to prevent.
    """
    if db is None or setup_id is None or setup_version is None:
        return "UNKNOWN", None
    try:
        row = db.get_setup(setup_id, setup_version)
    except Exception:
        return "UNKNOWN", None
    if row is None:
        return "ABSENT", None
    return "REGISTERED", row.get("engine_status")


def _watch_v6_rejection_text(execution_json: str, exc: Exception, db=None, stage: str = "contract_validation",
                             existed_before: bool | None = None) -> str:
    """Concise structured report for a failed structured watch_v6 request (Task 22A + Task 23).

    Never returns secrets, the full contract or a traceback - only the code, the exact dotted
    field path(s), the actual message(s), the setup_id/version when safely available from the
    submitted payload, and a TRUTHFUL statement about whether a registration was persisted.

    Task 23 corrections:
      * a SQLite/OS-level failure is reported as STORAGE_ERROR / stage "persistence" - it is
        NOT an INVALID_REQUEST and the contract is NOT implied to be invalid;
      * the persistence statement is based on an actual committed-state read. When that read
        itself fails the state is reported as UNKNOWN instead of falsely claiming that no
        registration occurred."""
    raw: dict | None = None
    setup_id = setup_version = None
    try:
        parsed = json.loads(execution_json) if isinstance(execution_json, str) else None
        if isinstance(parsed, dict):
            raw = parsed
            ident = parsed.get("identity")
            if isinstance(ident, dict):
                sid = ident.get("setup_id")
                ver = ident.get("setup_version")
                if isinstance(sid, str) and sid.strip() and len(sid.strip()) <= 120:
                    setup_id = sid.strip()
                if isinstance(ver, int) and not isinstance(ver, bool) and ver >= 1:
                    setup_version = ver
    except Exception:
        raw = None

    storage_failure = _is_storage_failure(exc)
    if isinstance(exc, ValueError) and not storage_failure:
        message = str(exc)
    else:
        # Unexpected (non-ValueError) failure: name the type and message, never a traceback.
        message = f"{type(exc).__name__}: {exc}"

    # Task 23: a storage failure is never a contract problem. Reclassify the stage so the
    # caller is not told its contract was invalid when the database/volume actually failed.
    if storage_failure and stage in ("contract_validation", "runtime"):
        stage = "persistence"

    field = _extract_dotted_path(message) if not storage_failure else None
    if field is None and not storage_failure and message.startswith("Missing or invalid required section: "):
        field = message.split(": ", 1)[1].strip()
    fields = [field] if field else []

    # ---- Truthful persistence statement -------------------------------------------------
    # The committed state is read from the database. If it cannot be read we say UNKNOWN -
    # we never assert that no registration occurred without a successful committed read.
    committed, committed_status = _committed_registration_state(db, setup_id, setup_version)
    registered: bool | str
    if stage == "post_registration":
        registered = True
        note = ("The Unified contract IS registered and persisted (WATCHING); a later reporting/"
                "acknowledgement step failed. No duplicate registration was created.")
    elif committed == "REGISTERED":
        registered = True
        if existed_before is True:
            note = ("A Unified row for this setup_id/version already existed BEFORE this request "
                    "(engine_status=%s); this request created no additional registration "
                    "(registration is idempotent and never overwrites existing contracts)."
                    % (committed_status or "unknown"))
        else:
            note = ("A Unified row for this setup_id/version IS committed in the database "
                    "(engine_status=%s) - this request DID persist the registration; a later step "
                    "failed. Do not resubmit blindly: the setup may already be monitored."
                    % (committed_status or "unknown"))
    elif committed == "ABSENT":
        registered = False
        if storage_failure:
            note = ("No registration is committed for this setup_id/version (verified by reading "
                    "the database). The failure was a STORAGE/persistence error, not a contract "
                    "problem - the submitted contract itself was not rejected.")
        elif stage == "runtime":
            note = ("No registration was persisted for this request (verified by reading the "
                    "database): the failure occurred before contract registration (no Unified "
                    "row, no correlated legacy record, no outbox item, no Telegram acknowledgement).")
        else:
            note = ("No registration was persisted for this request (verified by reading the "
                    "database): contract validation fails before any database write (no Unified "
                    "row, no correlated legacy record, no outbox item, no Telegram "
                    "acknowledgement).")
    else:  # committed == "UNKNOWN"
        registered = "UNKNOWN"
        note = ("The committed registration state could NOT be verified (the database read itself "
                "failed). This request may or may not have persisted a registration - do NOT "
                "assume nothing was stored. Re-check with get_v6_status once storage is healthy.")

    code = {"contract_validation": "INVALID_REQUEST",
            "runtime": "RUNTIME_ERROR",
            "persistence": "STORAGE_ERROR",
            "post_registration": "REGISTRATION_POST_PROCESSING_ERROR"}.get(stage, "INVALID_REQUEST")

    report: dict = {
        "code": code,
        "tool": "watch_v6",
        "stage": stage,
        "fields": fields,
        "messages": [message],
    }
    if storage_failure:
        report["contract_validated"] = "UNKNOWN"
        report["storage_hint"] = (
            "SQLite/OS persistence failure (for example 'database or disk is full' when the "
            "mounted volume has no free space). Free/reclaim storage before retrying; the "
            "submitted contract was NOT rejected by validation."
        )
    additional = _contract_problem_scan(raw) if isinstance(raw, dict) else []
    additional = [p for p in additional if p["field"] not in fields]
    if additional:
        report["additional_problems"] = additional[:10]
    if setup_id is not None:
        report["setup_id"] = setup_id
    if setup_version is not None:
        report["setup_version"] = setup_version
    report["registered"] = registered
    report["registration_note"] = note
    return json.dumps(report, ensure_ascii=False)


async def _run_watch_v6(
    symbol: RAW_SYMBOL,
    a_side: Annotated[V6_SIDE, Field(description="Legacy Scenario A side (optional when execution_json is provided)")] = "",
    a_zone_low: Annotated[float, Field(ge=0, description="Legacy Scenario A zone (Zona Reale) low, Bid")] = 0.0,
    a_zone_high: Annotated[float, Field(ge=0, description="Legacy Scenario A zone high, Bid")] = 0.0,
    a_entry: Annotated[float, Field(ge=0, description="Legacy Scenario A projected entry")] = 0.0,
    a_sl: Annotated[float, Field(ge=0, description="Legacy Scenario A SL, beyond the zone")] = 0.0,
    a_tp1: Annotated[float, Field(ge=0, description="Legacy Scenario A TP1")] = 0.0,
    a_tp2: Annotated[float, Field(ge=0, description="Legacy Scenario A TP2; 0 = none")] = 0.0,
    a_tp3: Annotated[float, Field(ge=0, description="Legacy Scenario A TP3; 0 = none")] = 0.0,
    a_invalidation: Annotated[float | None, Field(ge=0, description="Legacy Scenario A invalidation; explicitly pass 0 to use the SL. Omission is rejected.")] = None,
    a_name: Annotated[str, Field(max_length=80, description="Legacy Scenario A display label (never parsed)")] = "",
    b_side: Annotated[V6_SIDE, Field(description="Legacy Scenario B side; '' when none")] = "",
    b_zone_low: Annotated[float, Field(ge=0)] = 0.0,
    b_zone_high: Annotated[float, Field(ge=0)] = 0.0,
    b_entry: Annotated[float, Field(ge=0)] = 0.0,
    b_sl: Annotated[float, Field(ge=0)] = 0.0,
    b_tp1: Annotated[float, Field(ge=0)] = 0.0,
    b_tp2: Annotated[float, Field(ge=0)] = 0.0,
    b_tp3: Annotated[float, Field(ge=0)] = 0.0,
    b_invalidation: Annotated[float | None, Field(ge=0, description="Explicitly pass 0 to use Scenario B's SL. Omission is rejected.")] = None,
    b_name: Annotated[str, Field(max_length=80)] = "",
    a_not_before: Annotated[str, Field(max_length=40, description="Optional earliest valid entry time, ISO-8601 with NY UTC offset")]= "",
    a_not_after: Annotated[str, Field(max_length=40, description="Optional latest valid entry time, ISO-8601 with NY UTC offset")]= "",
    a_require_mss: Annotated[bool, Field(description="Legacy flag (use execution_json for v6.0 Zero Float)")]= False,
    a_required_sweep: Annotated[float, Field(ge=0, description="Legacy flag (use execution_json for v6.0 Zero Float)")]= 0.0,
    a_required_ifvg_level: Annotated[float, Field(ge=0, description="Legacy flag (use execution_json for v6.0 Zero Float)")]= 0.0,
    b_not_before: Annotated[str, Field(max_length=40, description="Optional earliest valid entry time, ISO-8601 with NY UTC offset")]= "",
    b_not_after: Annotated[str, Field(max_length=40, description="Optional latest valid entry time, ISO-8601 with NY UTC offset")]= "",
    b_require_mss: Annotated[bool, Field(description="Legacy flag (use execution_json for v6.0 Zero Float)")]= False,
    b_required_sweep: Annotated[float, Field(ge=0, description="Legacy flag (use execution_json for v6.0 Zero Float)")]= 0.0,
    b_required_ifvg_level: Annotated[float, Field(ge=0, description="Legacy flag (use execution_json for v6.0 Zero Float)")]= 0.0,
    execution_json: Annotated[str, Field(description="Structured MULTISNIPER07 v6.0 Zero Float Execution Contract JSON (call get_v6_contract_schema first). Required for executable REAL CONFIRMATION — ENTER NOW.")] = "",
) -> str:
    """MULTISNIPER07 v6.0 Zero Float Live Execution Engine registration (manual MT5 execution only; zero order code).

    Pass `execution_json` conforming to `get_v6_contract_schema` for full Zero Float execution monitoring
    (ILOS, Trap Cycle, 3/3 Collection, non-repainting MSS, Opposing FVG/IFVG, single real PDA, 22-model registry,
    exact Decimal ASK/BID live RR, ADDITIONS 3 Rule 4 permanent invalidation).
    Legacy payloads without `execution_json` are tracked as `legacy_v0` (non-executable) and NEVER emit
    `HYR TANI` or `REAL CONFIRMATION — ENTER NOW` (fixed 0.5R and H4-only logic have been removed)."""
    if execution_json.strip():
        # Reject mixed legacy flat arguments + execution_json immediately (prevents silent disagreement!)
        mixed = any([
            bool(a_side), a_zone_low > 0, a_zone_high > 0, a_entry > 0, a_sl > 0, a_tp1 > 0,
            bool(b_side), b_zone_low > 0, b_zone_high > 0, b_entry > 0, b_sl > 0, b_tp1 > 0,
            a_require_mss, a_required_sweep > 0, a_required_ifvg_level > 0,
            b_require_mss, b_required_sweep > 0, b_required_ifvg_level > 0,
        ])
        if mixed:
            raise ValueError(
                "Ambiguous watch_v6 call: do NOT mix legacy flat a_*/b_* arguments with execution_json. "
                "Provide execution_json alone (contract_version='6.1')."
            )
    name = await resolve_symbol(symbol)
    digits, bid, ask = await quote(name)
    if not (bid and ask):
        raise ValueError(f"No live quote for {name} yet (market closed?); try again in a minute")
    now = now_ms()
    if execution_json.strip():
        # Task 22A: every failure in the structured branch returns a concise structured,
        # actionable error (exact dotted field path(s) + actual message(s) + truthful
        # registration status) instead of the MCP SDK's masked generic INVALID_REQUEST.
        try:
            db, engine = _get_zf()
            spec = _zf_symbol_spec(name, digits)
        except Exception as exc:
            raise ToolError(_watch_v6_rejection_text(execution_json, exc, db=None, stage="runtime")) from exc
        # Task 23: record whether this setup_id/version was ALREADY committed before this attempt,
        # so a later failure can truthfully distinguish "this request created the row" from
        # "the row already existed". Never fatal: an unreadable DB simply leaves it unknown.
        existed_before: bool | None = None
        try:
            _pre = json.loads(execution_json)
            _ident = _pre.get("identity") if isinstance(_pre, dict) else None
            if isinstance(_ident, dict) and isinstance(_ident.get("setup_id"), str) \
                    and isinstance(_ident.get("setup_version"), int):
                try:
                    existed_before = db.get_setup(_ident["setup_id"], _ident["setup_version"]) is not None
                except Exception:
                    existed_before = None
        except Exception:
            existed_before = None
        try:
            contract = engine.register_contract(
                execution_json, spec, now, supersede_previous_analyses=True,
            )
        except Exception as exc:
            # Task 23: log storage/unexpected failures WITH the traceback (that is what the
            # production log is for); an ordinary contract rejection is a normal user-facing
            # validation answer and is logged compactly without a traceback.
            if _is_storage_failure(exc) or not isinstance(exc, ValueError):
                log.exception("watch_v6 structured registration failed (storage_failure=%s)",
                              _is_storage_failure(exc))
            else:
                log.info("watch_v6 structured registration rejected: %s", exc)
            raise ToolError(_watch_v6_rejection_text(execution_json, exc, db=db,
                                                      stage="contract_validation",
                                                      existed_before=existed_before)) from exc
        # Unified owns the single authoritative registration acknowledgement: exactly one
        # "SETUP REGISTERED — WATCHING" message per setup_id + setup_version, enqueued through
        # the existing outbox AFTER durable registration and AFTER the stored row is confirmed
        # actively monitored (WATCHING, not invalidated). Informational only — it never
        # authorizes entry, and repeated registrations / status reads / reevaluations never
        # produce another one (deterministic outbox_id, INSERT OR IGNORE).
        ack_note = ""
        try:
            if maybe_enqueue_registration_ack(db, contract, now, mode=engine.config.mode):
                _zf_notify_dispatch()
                ack_note = " Telegram registration acknowledgement queued: SETUP REGISTERED — WATCHING."
        except Exception as e:
            log.warning("zf_v6 registration acknowledgement enqueue failed for %s: %s",
                        contract["identity"]["setup_id"], e)
        try:
            submitted = json.loads(execution_json)
            submitted_levels = submitted.get("original_levels") if isinstance(submitted, dict) else {}
            stored_levels = contract["original_levels"]
            log.info(
                "watch_v6 structured registration setup=%s version=%s invalidation_input=%s invalidation_stored=%s "
                "timeframes=%s operator=%s",
                contract["identity"]["setup_id"], contract["identity"]["setup_version"],
                (submitted_levels or {}).get("invalidation_level"), stored_levels["invalidation_level"],
                stored_levels["invalidation_timeframes"], stored_levels["invalidation_operator"],
            )
            try:
                await _zf_warm_symbol_cache(name, bid, now)
            except Exception as e:
                log.warning("zf_v6 initial cache warm %s: %s", name, e)
            ident = contract["identity"]
            corr_id = f"{ident['setup_id']}:v{ident['setup_version']}"
            # The persisted Unified contract's correlation id is recorded for the legacy
            # notification-authority cutover (Task 21): Unified is the sole Telegram authority.
            try:
                box_ids = confirmation.ensure_state(state).get("unifiedCorrelationIds")
                if isinstance(box_ids, list) and corr_id not in box_ids:
                    box_ids.append(corr_id)
            except Exception as e:
                log.warning("zf_v6 correlation id persist failed for %s: %s", corr_id, e)
            shadow_note = ""
            # UNIFIED_SHADOW: ALSO register a 1:1 correlated legacy confirmation record using the
            # contract's EXACT unmodified original levels (zero fabricated rules!) so the existing
            # production confirmation keeps its evaluation, Supervisor processing and persisted
            # shadow comparison - while Unified v6.1 is the sole user-facing Telegram authority for
            # correlated contracts (legacy Telegram output for them is suppressed).
            if engine.config.operating_mode == "UNIFIED_SHADOW":
                c_cfg = confirmation.settings()
                if c_cfg.enabled:
                    box = confirmation.ensure_state(state)
                    raw_corr = zf_legacy_raw_from_contract(contract, digits)
                    leg_rec, leg_rep = confirmation.register(box, raw_corr, now, c_cfg)
                    if leg_rec is not None:
                        leg_rec["setup"]["shadowCorrelationId"] = corr_id
                        leg_rec["shadowCorrelationId"] = corr_id
                        save()
                        shadow_note = (
                            f" [UNIFIED_SHADOW] Correlated legacy record {corr_id} registered "
                            f"({leg_rec['state']}); comparison/evaluation continues, legacy Telegram "
                            f"notifications for it are suppressed (Unified v6.1 is sole authority)."
                        )
                    else:
                        shadow_note = (
                            f" [UNIFIED_SHADOW] Correlated legacy intake rejected ({leg_rep.get('summary')}); "
                            "shadow runs paper-only without live authority."
                        )
                else:
                    shadow_note = " [UNIFIED_SHADOW] Legacy confirmation disabled; shadow runs paper-only."
            return (
                f"{name}: Unified v6.1 contract registered — {ident['setup_id']} v{ident['setup_version']} "
                f"({ident['side']}, model #{contract['execution_model']['primary_entry_model']} "
                f"{contract['execution_model'].get('primary_entry_model_name', '')}, "
                f"operating_mode={engine.config.operating_mode}, mode={engine.config.mode}, "
                f"live_enter_now={engine.config.live_enter_now_enabled}). "
                "Monitoring with unified 32-agent + Supervisor + Zero Float pipeline (no order code)."
                + ack_note
                + shadow_note
            )
        except ToolError:
            raise
        except Exception as exc:
            log.exception("watch_v6 post-registration step failed for %s v%s",
                          contract["identity"]["setup_id"], contract["identity"]["setup_version"])
            raise ToolError(_watch_v6_rejection_text(execution_json, exc, db=db, stage="post_registration")) from exc
    if not (a_side and a_zone_low > 0 and a_zone_high > 0 and a_entry > 0 and a_sl > 0 and a_tp1 > 0):
        raise ValueError("Provide either `execution_json` (preferred v6.0 contract) or full legacy Scenario A levels.")
    if a_invalidation is None:
        raise ValueError("Scenario A: `a_invalidation` must be explicitly supplied; pass 0 to use the SL.")
    if b_side and b_invalidation is None:
        raise ValueError("Scenario B: `b_invalidation` must be explicitly supplied; pass 0 to use the SL.")
    raw_sc = [("A", dict(side=a_side, zone_low=a_zone_low, zone_high=a_zone_high, entry=a_entry, sl=a_sl,
                         tps=[a_tp1, a_tp2, a_tp3], invalidation=a_invalidation, name=a_name,
                         not_before=a_not_before, not_after=a_not_after, require_mss=a_require_mss,
                         required_sweep=a_required_sweep, required_ifvg_level=a_required_ifvg_level))]
    if b_side:
        raw_sc.append(("B", dict(side=b_side, zone_low=b_zone_low, zone_high=b_zone_high, entry=b_entry, sl=b_sl,
                                 tps=[b_tp1, b_tp2, b_tp3], invalidation=b_invalidation, name=b_name,
                                 not_before=b_not_before, not_after=b_not_after, require_mss=b_require_mss,
                                 required_sweep=b_required_sweep, required_ifvg_level=b_required_ifvg_level)))
    zf_db, zf_engine, zf_err = _get_zf_safe()
    out = v6.register(state, name, digits, bid, raw_sc, now)
    watch_rec = v6.ensure_state(state)["watches"][name]
    for slot, raw in raw_sc:
        stored = next(sc for sc in watch_rec["scenarios"] if sc["slot"] == slot)
        log.info(
            "watch_v6 legacy registration setup=%s slot=%s invalidation_input=%s invalidation_stored=%s source=%s",
            watch_rec["id"], slot, raw["invalidation"], stored["inv"], stored["invalidation_source"],
        )
    out += confirmation.on_register(state, name, watch_rec, now)
    if zf_db is not None and zf_engine is not None:
        for slot, d in raw_sc:
            zf_db.record_legacy_watch(name, slot, d["side"], d, now)
        if zf_engine.config.operating_mode == "UNIFIED_SHADOW":
            for slot, d in raw_sc:
                zf_record_incomplete_shadow(zf_db, name, slot, d, watch_rec.get("id"), now)
            out += "\n[UNIFIED_SHADOW] Incomplete legacy flat watch logged as SHADOW_CONTRACT_INCOMPLETE (zero fabricated rules)."
    elif zf_err:
        log.warning("Legacy watch saved to state.json; zf_v6 SQLite unavailable (%s)", zf_err)
        out += f"\n[UNIFIED_DB_DEGRADED] Legacy watch preserved in state.json; zf_v6 SQLite unavailable."
    save()
    return out + telegram_note()


async def _run_clear_v6(symbol: RAW_SYMBOL) -> str:
    """Only for MULTISNIPER07 v6.0: stop following the symbol's scenarios (after a TRADE, or a new analysis)."""
    name = await resolve_symbol(symbol)
    gone = v6.ensure_state(state)["watches"].pop(name, None)
    db, _ = _get_zf()
    zf_cleared = db.clear_symbol(name, now_ms())
    note = confirmation.on_clear(state, name, now_ms())
    save()
    return ((f"{name}: v6 scenarios cleared (zf_v6={zf_cleared})." if (gone or zf_cleared)
             else f"{name}: no v6 scenarios were watched.") + note)


async def _run_v6_status() -> str:
    """Read-only: the MULTISNIPER07 v6.0 Zero Float & legacy_v0 scenarios currently tracked."""
    _, engine = _get_zf()
    zf_summary = engine.status_summary()
    box = v6.ensure_state(state)
    legacy = "\n".join(v6.summary(s, w) for s, w in box["watches"].items()) or "No legacy_v0 scenarios watched."
    extra = "legacy_v0 confirmation section (the v6.0 setups are listed above):\n" + confirmation.status_text(state)
    return (
        f"MULTISNIPER07 v6.0 Zero Float Engine (mode={zf_summary['mode']}, "
        f"live_enter_now={zf_summary['live_enter_now_enabled']}, schema_v={zf_summary['db_schema_version']}):\n"
        + json.dumps(zf_summary["setups"], ensure_ascii=False, indent=2)
        + f"\n\nLegacy watches:\n{legacy}"
        + ("\n\n" + extra if extra else "")
    )


async def _run_v6_contract_schema() -> str:
    """Read-only: returns the canonical JSON Schema for `watch_v6(execution_json=...)`,
    the 22-model entry registry (SUPPORTED / NEEDS_CLARIFICATION / UNSUPPORTED),
    the C01-C14 strategy conflict report (default fail-closed), and the versioned standard
    executor displacement profile (Task 22C) whose values must be copied UNCHANGED."""
    return json.dumps({
        "schema": zf_export_schema(),
        "models": zf_model_registry(),
        "conflicts": zf_conflict_report(),
        "policy_matrix": zf_policy_matrix(),
        "standard_displacement_profile": standard_displacement_profile_report(),
        "standard_displacement_profile_id": STANDARD_DISPLACEMENT_PROFILE_ID,
        "standard_displacement_profile_tick_verification": verify_supported_feed_ticks(),
    }, ensure_ascii=False, indent=2)


async def _run_confirmation_status() -> str:
    """Read-only diagnostics: whether live confirmations can run, their Telegram readiness and
    the active setup counts. v6.0 setups (watch_v6 / SQLite) and the legacy_v0 confirmation
    records are counted SEPARATELY so the v6.0 count is never hidden behind a legacy-only one."""
    cfg = confirmation.settings()
    box = confirmation.ensure_state(state)
    legacy_active = sum(r["state"] not in confirmation.state.TERMINAL for r in box["records"].values())
    db, _ = _get_zf()
    v6_rows = db.list_setups(active_only=True)
    v6_active = len(v6_rows)
    v6_by_status: dict[str, int] = {}
    for r in v6_rows:
        key = str(r.get("engine_status") or "UNKNOWN")
        v6_by_status[key] = v6_by_status.get(key, 0) + 1
    feed_ready = ct.ready.is_set()
    telegram_ready = bool(env("TELEGRAM_BOT_TOKEN") and env("TELEGRAM_CHAT_ID"))
    if not cfg.enabled:
        next_step = "enable CONFIRMATION_SYSTEM_ENABLED=true and CONFIRMATION_MODE=live, then redeploy"
    elif cfg.mode != "live":
        next_step = "set CONFIRMATION_MODE=live to deliver messages to Telegram"
    elif not telegram_ready:
        next_step = "configure TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID"
    elif not feed_ready:
        next_step = "restore the cTrader connection; confirmations require live market data"
    elif not (v6_active or legacy_active):
        next_step = "ask Gemini to call watch_v6 or watch_v13 with a valid setup"
    else:
        next_step = "setups are being evaluated; check the status tool for verdicts"
    by_status = ", ".join(f"{k}={v}" for k, v in sorted(v6_by_status.items())) or "none"
    return "\n".join([
        f"Confirmation enabled: {cfg.enabled}",
        f"Mode: {cfg.mode} (live sends Telegram; simulation only logs)",
        f"cTrader market feed connected: {feed_ready} (live connection flag, same one v6.0 evaluates with)",
        f"Telegram credentials configured: {telegram_ready}",
        f"MULTISNIPER07 v6.0 active setups: {v6_active} ({by_status})",
        f"legacy_v0 confirmation records active: {legacy_active}",
        f"Next step: {next_step}",
        confirmation.status_text(state),
    ])


for _server in (raw, mcp):
    tool(_run_watch_v6, annotations=ALARM, on=_server, name="watch_v6")
    tool(_run_clear_v6, annotations=ALARM, on=_server, name="clear_v6")
    tool(_run_v6_status, annotations=READ, on=_server, name="get_v6_status")
    tool(_run_v6_contract_schema, annotations=READ, on=_server, name="get_v6_contract_schema")
    tool(_run_confirmation_status, annotations=READ, on=_server, name="get_confirmation_status")


LEVELS = list[Annotated[float, Field(gt=0)]]


async def v13_step(now):
    await v13.step(state, now, quote, history, telegram, save, confirmation.muted(telegram, "v13"))


async def _run_watch_v13(
    symbol: RAW_SYMBOL,
    side: Annotated[Literal["LONG", "SHORT"], Field(description="DIRECTION: LONG or SHORT")],
    kurthi_extreme: Annotated[float, Field(gt=0, description="The kurthi (trap) wick extreme, predicted or fired")],
    entry_zone_low: Annotated[float, Field(gt=0, description="ENTRY ZONE low, Bid")],
    entry_zone_high: Annotated[float, Field(gt=0, description="ENTRY ZONE high, Bid")],
    sl: Annotated[float, Field(gt=0, description="STOP LOSS, beyond the zone and the kurthi extreme")],
    tp1: Annotated[float, Field(gt=0, description="TARGET 1")],
    tp2: Annotated[float, Field(ge=0, description="TARGET 2; 0 = none")],
    tp3: Annotated[float, Field(ge=0, description="TARGET 3; 0 = none")],
    invalidation: Annotated[float, Field(gt=0, description=(
        "The level of '⛔ INVALIDATION: M5 close above / below [level]', at or beyond the zone's far edge"))],
    bsl_levels: Annotated[LEVELS, Field(max_length=20, description=(
        "Every unswept BSL of the BSL/SSL CHECK (24 h H1/M15 highs, PDH, session highs, EQH, kurthi wick); [] = none"))],
    ssl_levels: Annotated[LEVELS, Field(max_length=20, description=(
        "Every unswept SSL of the BSL/SSL CHECK (24 h H1/M15 lows, PDL, session lows, EQL, kurthi wick); [] = none"))],
) -> str:
    """Only for the V13 Zero Float Sniper skill, after a Zero Float setup (V13 is Zero Float only: a Turtle Soup
    Deferred or momentum setup goes to watch_v6). Exact levels from the analysis, Bid prices; the server
    never changes them and never places orders. Telegram: the registration with the BSL/SSL pre-check (unswept BSL
    above a SHORT's entry, SSL below a LONG's: where a Stage 2 sweep goes); ZONA U PREK -> HYR TANI at the FIRST touch
    of the zone's near edge (a wick is enough, no close is awaited; the entry is that edge, where a LIMIT fills); then
    STAGE 2 SWEEP when a wick goes beyond the zone short of the SL, INVALIDATION when an M5 candle closes beyond the
    invalidation (close the trade), TP1-TP3 / SL / BE. ANULUA when the zone is not touched within 3 h. Replaces the
    symbol's V13 setups not entered yet."""
    name = await resolve_symbol(symbol)
    digits, bid, ask = await quote(name)
    if not (bid and ask):
        raise ValueError(f"No live quote for {name} yet (market closed?); try again in a minute")
    now = now_ms()
    out = v13.register(state, name, digits, bid, now, side, kurthi_extreme, entry_zone_low, entry_zone_high, sl,
                       [tp1, tp2, tp3], invalidation, bsl_levels, ssl_levels)
    out += confirmation.on_register_v13(state, name, old.ensure_state(state, "v13")["setups"][-1], now)
    save()
    return out + telegram_note()


async def _run_clear_v13(symbol: RAW_SYMBOL) -> str:
    """Only for V13: stop following the symbol's Zero Float setups, an open trade included."""
    name = await resolve_symbol(symbol)
    box = old.ensure_state(state, "v13")
    gone = [x for x in box["setups"] if x["symbol"] == name]
    box["setups"] = [x for x in box["setups"] if x["symbol"] != name]
    note = confirmation.on_clear_v13(state, name, now_ms())
    save()
    return (f"{name}: {len(gone)} V13 setup(s) cleared." if gone else f"{name}: no V13 setups were watched.") + note


async def _run_v13_status() -> str:
    """Read-only: the V13 Zero Float setups the server follows now, with their status."""
    out = "\n".join(v13.summary(x) for x in old.ensure_state(state, "v13")["setups"]) or "No V13 setups watched."
    extra = confirmation.status_text(state)
    return out + ("\n\n" + extra if extra else "")


tool(_run_watch_v13, annotations=ALARM, on=raw, name="watch_v13")
tool(_run_clear_v13, annotations=ALARM, on=raw, name="clear_v13")
tool(_run_v13_status, annotations=READ, on=raw, name="get_v13_status")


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


async def sniper_json(name, lookback_days=20, range_atr_mult=3.0, order=None):
    """The get_sniper_context JSON as a dict, for the hybrid mode's snapshot (the bot, now stopped)."""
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
CONFIRM = SimpleNamespace(  # the multi-agent confirmation reads the same read-only helpers; it has no order code
    state=state, save=save, quote=quote, history=history, trend=v6_trend, news=hybrid_news,
    telegram=lambda text: telegram(text), telegram_v13=lambda text: _telegram_v13_confirmation(text),
    ready=lambda: ct.ready.is_set(), now=now_ms, log_path=DATA / "confirmation.jsonl")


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


def _build_v6_telegram_diagnostics() -> dict:
    """Owner-only read-only Telegram diagnostic callbacks.
    NEVER exposes secrets, NEVER invents simulated metrics as real broker values,
    and NEVER provides live activation commands.
    """
    def _diag_status() -> str:
        db, eng = _get_zf()
        db_info = db.readiness_info()
        c_cfg = confirmation.settings()
        live_chk = zf_check_live_readiness(eng.config, _zf_broker_specs())
        s = eng.status_summary()
        active_cnt = sum(1 for x in s["setups"] if x["engine_status"] in ("WATCHING", "CONFIRMED_AWAITING_ENTRY"))
        return "\n".join([
            "ZERO FLOAT v6.1 STATUS (read-only)",
            f"Operating mode: {eng.config.operating_mode}",
            f"ZF mode: {s['mode']} | live_enter_now: {s['live_enter_now_enabled']}",
            f"Legacy confirmation: enabled={c_cfg.enabled} mode={c_cfg.mode} profile={c_cfg.profile} allow_legacy_v6={c_cfg.allow_legacy_v6}",
            f"Policy: {s['policy_version']} | Contract: {s['contract_version']}",
            f"DB: {db_info['path']} (source={eng.config.db_path_source}, journal={db_info['journal_mode']}, schema_v={db_info['schema_version']})",
            f"Active v6.1 setups: {active_cnt} / total={len(s['setups'])}",
            f"UNIFIED_LIVE ready: {live_chk['ready']}" + (f" | blockers: {'; '.join(live_chk['blockers'])}" if live_chk["blockers"] else ""),
            "Trading: OFF (manual MT5 execution only; no order code).",
        ])

    def _diag_agents() -> str:
        db, eng = _get_zf()
        mat = zf_policy_matrix()
        agents = mat.get("agents") or []
        ps = _ZF_RUNTIME.get("post_signal")
        lines = [f"AGENTS MATRIX ({len(agents)} modules accounted, policy={eng.config.operating_mode}):"]
        for a in agents:
            lines.append(f"• {a['key']}: {a['policy_status']} ({a['ownership']})")
        if ps is not None:
            lines.append("Post-signal invocations: " + json.dumps(ps.invocations, sort_keys=True))
        return "\n".join(lines)

    def _diag_models() -> str:
        reg = zf_model_registry()
        lines = [f"22-MODEL REGISTRY (SKILL.md §07.B, total={len(reg)}):"]
        for m in reg:
            lines.append(f"• #{m['model_id']} {m['name']}: {m['support_status']}")
        return "\n".join(lines)

    def _diag_watch() -> str:
        db, eng = _get_zf()
        rows = db.list_setups(active_only=True)
        lines = [f"UNIFIED WATCHES (mode={eng.config.operating_mode}, active={len(rows)}):"]
        if not rows:
            lines.append("No active v6.1 contracts registered.")
        for r in rows[:20]:
            lines.append(f"• {r['setup_id']} v{r['setup_version']} · {r['symbol']} {r['side']} · {r['engine_status']} · zf={r['zero_float_status']}")
        # Why-it-left history: nothing is ever deleted — a setup only changes status. Show the
        # most recent non-active rows WITH the recorded reason, so a sudden active=0 explains itself.
        inactive = sorted((r for r in db.list_setups() if r["engine_status"]
                           not in ("WATCHING", "CONFIRMED_AWAITING_ENTRY")),
                          key=lambda r: r["updated_at_ms"] or 0, reverse=True)
        if inactive:
            lines.append("")
            lines.append("Të hequra së fundmi (asgjë nuk fshihet — vetëm ndryshon statusi; /v6why <SIMBOL> për detaje):")
            for r in inactive[:5]:
                reason = (r.get("needs_reanalysis_reason") or r.get("invalidation_reason")
                          or {"EXPIRED": "skadoi sipas valid_until të kontratës",
                              "EXECUTABLE_ALERTED": "alerta u dërgua — kaloi në ndjekje pas-sinjali",
                              "MISSED_ENTRY": "hyrja u humb (çmimi iku pa konfirmim të plotë)",
                              "CANCELLED": "anuluar"}.get(r["engine_status"], r["engine_status"]))
                when = time.strftime("%d.%m %H:%M", time.gmtime((r["updated_at_ms"] or 0) / 1000))
                lines.append(f"• {r['setup_id']} v{r['setup_version']} · {r['symbol']} {r['side']} · "
                             f"{r['engine_status']} ({when} UTC) — {reason}")
        leg = v6.ensure_state(state)["watches"]
        if leg:
            lines.append("")
            lines.append("Legacy watches:")
            for sym, w in leg.items():
                lines.append(v6.summary(sym, w))
        return "\n".join(lines)

    def _diag_why(symbol: str) -> str:
        db, eng = _get_zf()
        sym = symbol.upper()
        rows = db.list_setups(symbol=sym)
        if not rows:
            leg_recs = [
                r for r in ((state.get("confirm") or {}).get("records") or {}).values()
                if str((r.get("setup") or {}).get("symbol", "")).upper() == sym
            ]
            if not leg_recs:
                return f"WHY {sym}: no unified v6.1 setups or legacy confirmation records found."
            lr = leg_recs[-1]
            return f"WHY {sym}: no unified v6.1 setup. Legacy record {lr.get('id')} state={lr.get('state')} decision={lr.get('decision') or 'PENDING'}."
        row = max(rows, key=lambda r: r["updated_at_ms"] or 0)  # the most recently touched setup
        st = json.loads(row.get("state_json") or "{}")
        blocks = st.get("blocking_reasons") or []
        lines = [
            f"WHY {sym} · {row['setup_id']} v{row['setup_version']} ({row['side']})",
            f"Status: {row['engine_status']} | zf={row['zero_float_status']} | perm_inv={bool(row['permanent_invalidation'])}",
            f"Trap phase: {st.get('last_trap_phase') or 'n/a'}",
            f"First conf TS: {st.get('technical_confirmation_available_at_ms') or 'n/a'} | First eligible px: {st.get('first_eligible_quote') or 'n/a'}",
            f"Blocking reasons ({len(blocks)}): " + ("; ".join(blocks[:8]) if blocks else "none"),
        ]
        if row.get("invalidation_reason"):
            lines.append(f"Invalidation reason: {row['invalidation_reason']}")
        return "\n".join(lines)

    def _diag_latency() -> str:
        _get_zf()
        lat: LatencyTracker = _ZF_RUNTIME["latency"]
        q: OrderedEventQueue = _ZF_RUNTIME["queue"]
        summary = lat.summary()
        return "\n".join([
            "LATENCY METRICS (real runtime measurements only; null = no events observed yet):",
            json.dumps(summary, ensure_ascii=False, indent=2),
            "Queue metrics: " + json.dumps(q.metrics(), ensure_ascii=False),
        ])

    def _diag_feed() -> str:
        _get_zf()
        q: OrderedEventQueue = _ZF_RUNTIME["queue"]
        lines = [
            "FEED DIAGNOSTICS (real cTrader runtime state):",
            f"Connected: {ct.ready.is_set()} | epoch={ct.connection_epoch} | "
            f"connected_at_ms={ct.connected_at_ms} | last_event_ms={ct.last_event_ms}",
            f"Queue: {json.dumps(q.metrics(), ensure_ascii=False)}",
        ]
        for sym in SYMBOLS:
            meta = ct.latest_tick_meta(sym)
            spec = ct.symbol_spec(sym) or {}
            verified = spec.get("tick_size_verified", False)
            verification = (
            f"tick_size_verified={verified} "
            f"status={spec.get('tick_size_verification_status', 'UNKNOWN')} "
            f"source={spec.get('tick_size_source', 'UNKNOWN')} "
            f"reason={spec.get('tick_size_verification_reason', 'NOT_AVAILABLE')} "
                f"raw_tick_size={spec.get('raw_tick_size')} "
                f"digits={spec.get('digits')} "
                f"pip_position={spec.get('pip_position')} "
                f"pip_from_broker={spec.get('pip_position_from_broker')} "
                f"samples={spec.get('tick_size_quote_samples', 0)} "
                f"observed_gcd={spec.get('tick_size_observed_gcd')}"
            )
            if not meta:
                lines.append(f"• {sym}: no tick received yet | {verification}")
            else:
                lines.append(
                    f"• {sym}: bid={meta.get('bid')} ask={meta.get('ask')} "
                    f"validity={meta.get('quote_validity')} "
                    f"skew_ms={meta.get('quote_pair_skew_ms')} "
                    f"broker_seq={meta.get('broker_sequence')} "
                    f"local_seq={meta.get('local_ingress_sequence')} | {verification}"
                )
        return "\n".join(lines)

    def _diag_shadow(symbol: str) -> str:
        db, eng = _get_zf()
        return zf_format_shadow_report(symbol, db, state, eng.config.operating_mode)

    return {
        "status": _diag_status,
        "agents": _diag_agents,
        "models": _diag_models,
        "watch": _diag_watch,
        "why": _diag_why,
        "latency": _diag_latency,
        "feed": _diag_feed,
        "shadow": _diag_shadow,
    }


@mcp.custom_route("/health", methods=["GET"])
async def health(request):
    confirm_health = confirmation.health(state)
    cfg = confirmation.settings()
    telegram_ready = bool(env("TELEGRAM_BOT_TOKEN") and env("TELEGRAM_CHAT_ID"))
    confirm_health.update(ctrader_connected=ct.ready.is_set(), telegram_configured=telegram_ready, allow_legacy_v6=cfg.allow_legacy_v6)
    if not cfg.enabled:
        confirm_health["next_step"] = "set CONFIRMATION_SYSTEM_ENABLED=true and CONFIRMATION_MODE=live, then redeploy"
    elif not ct.ready.is_set():
        confirm_health["next_step"] = "restore the cTrader connection; confirmations need live market data"
    elif cfg.mode == "live" and not telegram_ready:
        confirm_health["next_step"] = "configure TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID, then redeploy"
    elif not confirm_health["active"]:
        confirm_health["next_step"] = "call watch_v6 or watch_v13 to register a setup"
    else:
        confirm_health["next_step"] = "evaluating registered setups"
    zf_db, zf_engine, zf_err = _get_zf_safe()
    if zf_err or zf_engine is None or zf_db is None:
        cfg_fallback = _ZF_RUNTIME.get("config") or zf_load_config(DATA)
        zf_health = {
            "status": "UNIFIED_DB_DEGRADED",
            "operating_mode": cfg_fallback.operating_mode,
            "mode": "paper",
            "live_enter_now_enabled": False,
            "init_error": zf_err,
            "live_readiness": {"ready": False, "blockers": [f"SQLite init/migration failed: {zf_err}"]},
            "db_path_source": cfg_fallback.db_path_source,
            "connected_at_ms": getattr(ct, "connected_at_ms", None),
            "last_event_ms": getattr(ct, "last_event_ms", None),
        }
        return JSONResponse({
            "status": "ok" if cfg_fallback.operating_mode in ("LEGACY_COMPATIBILITY", "UNIFIED_SHADOW") else "degraded",
            "operating_mode": cfg_fallback.operating_mode,
            "ctrader": "connected" if ct.ready.is_set() else "disconnected",
            "trading": False,
            "v6_watches": len(v6.ensure_state(state)["watches"]),
            "v13_setups": len(old.ensure_state(state, "v13")["setups"]),
            "confirmation": confirm_health,
            "zf_v6": zf_health,
        })
    zf_sum = zf_engine.status_summary()
    live_chk = zf_check_live_readiness(zf_engine.config, _zf_broker_specs())
    return JSONResponse({
        "status": "ok",
        "operating_mode": zf_engine.config.operating_mode,
        "ctrader": "connected" if ct.ready.is_set() else "disconnected",
        "trading": False,
        "v6_watches": len(v6.ensure_state(state)["watches"]),
        "v13_setups": len(old.ensure_state(state, "v13")["setups"]),
        "confirmation": confirm_health,
        "zf_v6": {
            "operating_mode": zf_engine.config.operating_mode,
            "mode": zf_sum["mode"],
            "policy_version": zf_sum["policy_version"],
            "contract_version": zf_sum["contract_version"],
            "live_enter_now_enabled": zf_sum["live_enter_now_enabled"],
            "live_readiness": live_chk,
            "db": zf_db.readiness_info(),
            "db_path_source": zf_engine.config.db_path_source,
            "db_schema_version": zf_sum["db_schema_version"],
            "active_setups": sum(
                1 for s in zf_sum["setups"] if s["engine_status"] in ("WATCHING", "CONFIRMED_AWAITING_ENTRY")
            ),
            "queue": _ZF_RUNTIME["queue"].metrics() if _ZF_RUNTIME.get("queue") else {},
            "latency": _ZF_RUNTIME["latency"].summary() if _ZF_RUNTIME.get("latency") else {},
            "connected_at_ms": getattr(ct, "connected_at_ms", None),
            "last_event_ms": getattr(ct, "last_event_ms", None),
        },
    })


TUNNEL = []  # the ngrok listener, kept referenced so the tunnel stays open


async def tunnel(port):
    """Hosts that give only http on IP:port (e.g. Wispbyte): an https address from ngrok when NGROK_AUTHTOKEN is set.
    NGROK_DOMAIN = the free static domain of the ngrok account, so the connectors' address never changes; without
    it ngrok picks a new address at every start, sent to Telegram (without the secret path)."""
    token, domain = env("NGROK_AUTHTOKEN"), env("NGROK_DOMAIN")
    if not token:
        return
    try:
        import ngrok
        listener = await ngrok.forward(port, authtoken=token, **({"domain": domain} if domain else {}))
    except Exception as e:  # the server still runs on IP:port; only the https address is missing
        log.warning("ngrok tunnel failed: %s", e)
        await telegram(f"⚠️ IC Markets Live Data: tuneli https (ngrok) nuk u hap: {e}")
        return
    TUNNEL.append(listener)
    log.info("ngrok tunnel: %s", listener.url())
    if not domain:
        await telegram(f"ℹ️ IC Markets Live Data: adresa https e re është {listener.url()} "
                       "(shtoji /raw/ dhe MCP_SECRET te konektorët).")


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
    # Create the alert gate without SQLite. If DB initialization fails on a full disk, make a
    # direct archive=False delivery attempt BEFORE the existing Unified fail-closed abort.
    volume_alert_gate = zf_storage_cleanup.DailyAlertGate(
        DATA / zf_storage_cleanup.ALERT_STATE_FILENAME,
    )
    boot_cfg = zf_load_config(DATA)
    boot_volume_usage = zf_storage_cleanup.volume_usage(DATA, db_path=boot_cfg.db_path)
    _, _, zf_boot_err = _get_zf_safe()  # initialize SQLite migrations & log readiness immediately (fail-safe for LEGACY_COMPATIBILITY!)
    if zf_boot_err:
        try:
            await _zf_volume_alert_check(volume_alert_gate, usage=boot_volume_usage)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("STORAGE_CLEANUP boot volume alert failed error=%s; existing boot handling continues", exc)
        boot_cfg = _ZF_RUNTIME.get("config") or boot_cfg
        if boot_cfg.operating_mode in ("UNIFIED_PAPER", "UNIFIED_LIVE"):
            log.critical("Aborting startup in %s because SQLite initialization failed: %s", boot_cfg.operating_mode, zf_boot_err)
            raise SystemExit(f"zf_v6 SQLite initialization failed in {boot_cfg.operating_mode}: {zf_boot_err}")
        log.warning("Continuing in %s with unified engine degraded (state.json untouched): %s", boot_cfg.operating_mode, zf_boot_err)
    app = build_app(secret)
    # access_log off: every request line would print the secret URL into the logs
    port = int(env("PORT") or env("SERVER_PORT") or "8080")   # SERVER_PORT: the port a panel such as Wispbyte assigns
    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=port, access_log=False))
    tasks = [asyncio.create_task(c) for c in (ct.run(), warm_up(), watch(), zf_v6_event_loop(), zf_v6_dispatch_worker(),
                                              zf_v6_prune_worker(), zf_v6_volume_alert_worker(volume_alert_gate), telegram_check(), live.run(HYBRID),
                                              confirmation.run(CONFIRM), tunnel(port),
                                              telegram_commands.poll(state, lambda: env("TELEGRAM_BOT_TOKEN"),
                                                                     lambda: env("TELEGRAM_CHAT_ID"), save,
                                                                     _run_clear_v6, _run_clear_v13, telegram_reply,
                                                                     v6_diag=_build_v6_telegram_diagnostics()))]
    try:
        await server.serve()
    finally:
        for t in tasks:
            t.cancel()


if __name__ == "__main__":
    asyncio.run(main())
