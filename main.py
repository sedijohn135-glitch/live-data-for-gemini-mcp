"""ICT Live Data: an MCP server for the Gemini app (live IC Markets cTrader prices for the
analyze-ict-xau-btc skill) plus a watcher that sends a Telegram alert when a PRIT setup fires."""
import asyncio
import functools
import hashlib
import json
import logging
import os
import re
import time
import urllib.request
from datetime import datetime, timedelta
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
log = logging.getLogger("bot")


def env(key, default=None):
    """Env var without the stray spaces, line breaks or quotes a phone copy-paste adds."""
    return os.environ.get(key, "").strip().strip("\"'").strip() or default


NY, TIRANA = ZoneInfo("America/New_York"), ZoneInfo("Europe/Tirane")
DEFAULT_BARS = {"D1": 40, "H4": 60, "H1": 72, "M15": 96, "M5": 144, "M1": 90}
SIDE_AL = {"below": "nën", "above": "mbi"}
CANCEL_TF = "M15"  # ANULOHET is judged on M15 closes: they filter the sweeps and news wicks an M5 close would not
DATA = Path(env("DATA_DIR", "data"))
STATE_FILE = DATA / "state.json"
LAST_FETCH = {}  # symbol -> ms of the last get_market_data call (the snapshot Gemini analysed)


def load_state():
    try:
        return json.loads(STATE_FILE.read_text())
    except FileNotFoundError:
        return {"next_id": 1, "setups": []}


state = load_state()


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
    log.info("telegram: %s", text.splitlines()[0][:200])  # first line only: the start message holds the secret URL
    token, chat = env("TELEGRAM_BOT_TOKEN"), env("TELEGRAM_CHAT_ID")
    if not (token and chat):
        return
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
    """Clock of an MT5 New-York-close broker (the skill's SERVER_TIME): New York + 7h all year."""
    return datetime.fromtimestamp(ms / 1000, NY).replace(tzinfo=None) + timedelta(hours=7)


def bucket(ms, tf):
    """Label of the D1/H4 candle that contains this moment, on New-York-close days."""
    s = server_time(ms)
    if tf == "D1":
        return s.strftime("%m-%d %a")  # the trading day
    return (s.replace(hour=s.hour // 4 * 4, minute=0) - timedelta(hours=7)).strftime("%m-%d %H:%M")  # NY open time


def aggregate(h1, tf):
    """D1/H4 candles from H1 so they match the skill's MT5 broker (D1 opens 17:00 NY).
    The oldest group is dropped because it may be partial."""
    groups = []
    for t, o, h, l, c in h1:
        key = bucket(t, tf)
        if groups and groups[-1][0] == key:
            _, o0, h0, l0, _ = groups[-1]
            groups[-1] = (key, o0, max(h0, h), min(l0, l), c)
        else:
            groups.append((key, o, h, l, c))
    return groups[1:]


def live_close(rows, minutes, bid, now):
    """The newest bar may still be open: its close is the current bid (bars are Bid prices)."""
    if rows and bid and rows[-1][0] + minutes * 60_000 > now:
        t, o, h, l, _ = rows[-1]
        rows = rows[:-1] + [(t, o, max(h, bid), min(l, bid), bid)]
    return rows


def norm(symbol):
    return symbol.strip().upper().replace("/", "")


async def market_data(symbol, timeframes, bars):
    sid, digits = await ct.symbol(symbol)
    tfs = [t.strip().upper() for t in timeframes.split(",") if t.strip()]
    if bad := [t for t in tfs if t not in DEFAULT_BARS]:
        raise ValueError(f"Unknown timeframe {bad}. Use D1,H4,H1,M15,M5,M1")
    want = {t: bars or DEFAULT_BARS[t] for t in tfs}
    for _ in range(30):  # the first spot event comes right after subscribing
        price = ct.prices.get(sid, {})
        if "bid" in price and "ask" in price:
            break
        await asyncio.sleep(0.1)
    bid, ask, now = price.get("bid"), price.get("ask"), now_ms()
    LAST_FETCH[norm(symbol)] = now
    num = lambda x: f"{x:.{digits}f}"  # noqa: E731
    out = [
        f"{norm(symbol)} — live data from IC Markets cTrader ({'live' if ct.live else 'demo'} account {ct.account.get('traderLogin')})",
        f"Now: {at(now)} Tiranë · {at(now, NY)} NY · {server_time(now):%H:%M} server (NY+7) · {at(now, NY, '%a %Y-%m-%d')} in NY",
        f"Bid {num(bid)} · Ask {num(ask)} · Spread {num(ask - bid)} ({(ask - bid) / bid * 100:.3f}%)"
        if bid and ask else "Bid/Ask: no quote received yet",
        "Rows are Bid OHLC, oldest → newest; time = candle OPEN time in New York. "
        "A row ending with * is the live candle — not closed, never a body close.",
        "D1 and H4 are built from H1 on New-York-close days (D1 opens 17:00 NY and is labelled with its trading day), "
        "exactly like an MT5 New-York-close broker.",
    ]
    h1 = []
    if want.keys() & {"H1", "H4", "D1"}:
        need = max(want.get("H1", 0), want.get("H4", 0) * 4 + 8, want.get("D1", 0) * 24 + 48)
        h1 = live_close(await ct.bars(symbol, "H1", need), 60, bid, now)
    for tf in tfs:
        if tf in ("D1", "H4"):
            current = bucket(now, tf)
            rows = [(k, o, h, l, c, k == current) for k, o, h, l, c in aggregate(h1, tf)[-want[tf]:]]
        else:
            raw = h1 if tf == "H1" else live_close(await ct.bars(symbol, tf, want[tf]), PERIOD_MIN[tf], bid, now)
            rows = [(at(t, NY, "%m-%d %H:%M"), o, h, l, c, t + PERIOD_MIN[tf] * 60_000 > now)
                    for t, o, h, l, c in raw[-want[tf]:]]
        out += ["", f"## {tf} — {len(rows)} candles", "time,open,high,low,close"]
        out += [f"{k},{num(o)},{num(h)},{num(l)},{num(c)}{'*' if live else ''}" for k, o, h, l, c, live in rows]
    return "\n".join(out)


def parse_deadline(text, now):
    if not text.strip():
        return now + 60 * 60_000
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", text)
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        raise ValueError("deadline_tirana must be HH:MM in Tirana time, e.g. 17:51")
    d = datetime.fromtimestamp(now / 1000, TIRANA).replace(hour=int(m[1]), minute=int(m[2]), second=0, microsecond=0)
    if d.timestamp() * 1000 <= now:
        d += timedelta(days=1)
    return int(d.timestamp() * 1000)


def describe(s):
    (ts, tl), (cs, cl) = s["trigger"], s["cancel"]
    text = (f"#{s['id']} {s['symbol']} {s['status'].upper()} — PRIT: {rule_tf(s, 'trigger')} close {ts} {tl} · "
            f"ANULOHET: {rule_tf(s, 'cancel')} close {cs} {cl} · deadline {at(s['deadline'])} Tiranë · saved {at(s['created'], TIRANA, '%m-%d %H:%M')} Tiranë")
    if s.get("event"):
        text += f"\nWhat happened: {s['event']}"
    return text + (f"\nSheet:\n{s['sheet']}" if s.get("sheet") else "")


mcp = MCPServer(
    "ICT Live Data",
    instructions="Live prices from the user's IC Markets cTrader account (Bid OHLC D1→M1, bid/ask/spread) and a "
                 "Telegram watcher for PRIT setups. Use get_market_data instead of asking for screenshots; after a "
                 "PRIT sheet call register_setup.",
)
READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)


def tool(annotations):
    """mcp.tool that tells Gemini WHY a call failed (MCP v2 hides the text of any exception but ToolError),
    so it can fix its arguments or report e.g. 'cTrader not connected'."""
    def register(fn):
        @functools.wraps(fn)
        async def run(*args, **kwargs):
            try:
                return await fn(*args, **kwargs)
            except (ValueError, CTraderError) as e:
                raise ToolError(str(e)) from e
        return mcp.tool(annotations=annotations, structured_output=False)(run)
    return register


@tool(READ)
async def get_market_data(
    symbol: Annotated[str, Field(description="XAUUSD or BTCUSD (any symbol of the account works)")],
    timeframes: Annotated[str, Field(description="Comma list from D1,H4,H1,M15,M5,M1")] = "D1,H4,H1,M15,M5,M1",
    bars: Annotated[int, Field(ge=0, le=1000, description="Candles per timeframe; 0 = D1 40, H4 60, H1 72, M15 96, M5 144, M1 90")] = 0,
) -> str:
    """Live market data from the user's IC Markets cTrader account — use it INSTEAD of screenshots.
    Returns the current time (Tirana, New York, MT5 server), real bid/ask/spread and Bid OHLC candles for each timeframe."""
    return await market_data(symbol, timeframes, bars)


@tool(WRITE)
async def register_setup(
    symbol: Annotated[str, Field(description="XAUUSD or BTCUSD")],
    trigger_side: Annotated[Literal["below", "above"], Field(description="PRIT line: the candle must CLOSE below/above trigger_level")],
    trigger_level: Annotated[float, Field(description="PRIT price")],
    cancel_side: Annotated[Literal["below", "above"], Field(description="ANULOHET line: a close below/above cancel_level kills the idea")],
    cancel_level: Annotated[float, Field(description="ANULOHET price")],
    deadline_tirana: Annotated[str, Field(description="DËRGO time in Tirana time, HH:MM (e.g. 17:51); empty = 60 minutes from now")] = "",
    sheet: Annotated[str, Field(description="The whole PRIT sheet exactly as shown to the user")] = "",
    trigger_timeframe: Annotated[Literal["M15", "M5"], Field(description="Candle of the PRIT line, as chosen by the skill: M15 (safer, filters fake breaks) or M5 (earlier confirmation)")] = "M15",
) -> str:
    """Save a PRIT (wait) setup. The bot checks every candle close on the live cTrader feed and sends the user ONE
    Telegram alert at the first of: PRIT close (on trigger_timeframe), ANULOHET close (always M15), or the DËRGO
    deadline. Then the user comes back to this chat for a new analysis. A new setup replaces the active one of the
    same symbol."""
    if trigger_side == cancel_side:
        raise ValueError("PRIT and ANULOHET must be on opposite sides (e.g. PRIT below X, ANULOHET above Y)")
    if (trigger_level >= cancel_level) if trigger_side == "below" else (trigger_level <= cancel_level):
        raise ValueError(f"PRIT {trigger_side} {trigger_level} and ANULOHET {cancel_side} {cancel_level} contradict each other")
    now, sym = now_ms(), norm(symbol)
    deadline = parse_deadline(deadline_tirana, now)
    await ct.symbol(sym)  # rejects unknown symbols
    snapshot = LAST_FETCH.get(sym, 0)
    since = snapshot if now - snapshot < 30 * 60_000 else now  # candles closing after the analysed data count
    replaced = [s for s in state["setups"] if s["status"] == "active" and s["symbol"] == sym]
    for s in replaced:
        s.update(status="replaced", closed=now)
    setup = {"id": state["next_id"], "symbol": sym, "tf": trigger_timeframe, "cancel_tf": CANCEL_TF,
             "trigger": [trigger_side, trigger_level], "cancel": [cancel_side, cancel_level], "deadline": deadline,
             "sheet": sheet.strip(), "created": now, "status": "active",
             "checked_trigger": closed_candle(since, trigger_timeframe), "checked_cancel": closed_candle(since, CANCEL_TF)}
    state["next_id"] += 1
    active = [s for s in state["setups"] if s["status"] == "active"]
    state["setups"] = [s for s in state["setups"] if s["status"] != "active"][-30:] + active + [setup]
    save()
    note = f"\n(zëvendëson #{replaced[0]['id']})" if replaced else ""
    await telegram(f"📝 #{setup['id']} {sym} në pritje{note}\n"
                   f"PRIT: {trigger_timeframe} mbyllet {SIDE_AL[trigger_side]} {trigger_level}\n"
                   f"ANULOHET: {CANCEL_TF} mbyllet {SIDE_AL[cancel_side]} {cancel_level}\n"
                   f"Afati: {at(deadline)} Tiranë" + (f"\n\n{setup['sheet']}" if setup["sheet"] else ""))
    return (f"Setup #{setup['id']} saved. The bot now watches {sym} on the live feed — PRIT: {trigger_timeframe} close "
            f"{trigger_side} {trigger_level}, ANULOHET: {CANCEL_TF} close {cancel_side} {cancel_level}, deadline "
            f"{at(deadline)} Tiranë — and alerts the user on Telegram at the first event."
            + (f" It replaced setup #{replaced[0]['id']}." if replaced else ""))


@tool(READ)
async def list_setups() -> str:
    """Active and recent PRIT setups with what happened (PRIT, ANULOHET or deadline) and the closing price.
    Call it when the user says the Telegram alert came ("rifresko", "u aktivizua")."""
    return "\n\n".join(describe(s) for s in sorted(state["setups"], key=lambda s: s["id"])[-6:]) or "No setups yet."


@tool(WRITE)
async def cancel_setup(setup_id: int) -> str:
    """Stop watching an active setup (no more alerts for it)."""
    for s in state["setups"]:
        if s["id"] == setup_id and s["status"] == "active":
            s.update(status="removed", closed=now_ms())
            save()
            await telegram(f"🗑 #{setup_id} {s['symbol']} u hoq — nuk monitorohet më.")
            return f"Setup #{setup_id} removed."
    raise ValueError(f"No active setup #{setup_id}")


@mcp.custom_route("/health", methods=["GET"])
async def health(request):
    return JSONResponse({"ctrader": "connected" if ct.ready.is_set() else "disconnected",
                         "active_setups": sum(s["status"] == "active" for s in state["setups"])})


async def fire(s, kind, start=None, close=None):
    if s["status"] != "active":  # replaced or removed while its candles were being fetched
        return
    s.update(status={"trigger": "triggered", "cancel": "cancelled", "deadline": "expired"}[kind], closed=now_ms())
    sym, tf_t, tf_c = s["symbol"], rule_tf(s, "trigger"), rule_tf(s, "cancel")
    if kind == "deadline":
        s["event"] = f"deadline {at(s['deadline'])} Tiranë passed with no PRIT ({tf_t}) or ANULOHET ({tf_c}) close"
        head = f"⏰ #{s['id']} {sym} — ora {at(s['deadline'])}: as PRIT ({tf_t}), as ANULOHET ({tf_c}) nuk u mbyllën"
    else:
        (side, level), tf = s[kind], rule_tf(s, kind)
        span = f"{at(start)}–{at(start + PERIOD_MIN[tf] * 60_000)}"
        s["event"] = f"{'PRIT' if kind == 'trigger' else 'ANULOHET'}: the {tf} candle {span} Tiranë closed at {close} ({side} {level})"
        head = (f"{'✅ PRIT u aktivizua' if kind == 'trigger' else '❌ ANULOHET — ideja ra'} · #{s['id']} {sym}\n"
                f"{tf} {span} Tiranë u mbyll {SIDE_AL[side]} {level}: close {close}")
    save()
    await telegram(f"{head}\n\n👉 Te i njëjti chat në Gemini shkruaj:\n@analyze-ict-xau-btc {sym} rifresko\n"
                   "(Gemini i merr vetë M15/M5/M1 live — pa screenshot.)")


def closed_candle(ms, tf):
    """Start of the newest tf candle that had already closed at moment ms."""
    period = PERIOD_MIN[tf] * 60_000
    return ms // period * period - period


def rule_tf(s, kind):
    return s["tf"] if kind == "trigger" else s.get("cancel_tf", s["tf"])  # older setups used one timeframe


async def crossed(s, kind, now):
    """First candle of this rule's timeframe that closed beyond its level since the last check:
    (end_ms, start_ms, close), or None after moving the rule's checked marker forward."""
    (side, level), tf = s[kind], rule_tf(s, kind)
    period, key = PERIOD_MIN[tf] * 60_000, f"checked_{kind}"
    checked = s.get(key, s.get("checked"))
    last_closed = closed_candle(now - 3000, tf)  # 3 s grace for the last ticks
    if last_closed <= checked:
        return None
    count = min(500, (last_closed - checked) // period + 2)  # also catches up after a restart
    for t, _, _, _, c in await ct.bars(s["symbol"], tf, count):
        if checked < t <= last_closed and ((c < level) if side == "below" else (c > level)):
            return t + period, t, c
    s[key] = last_closed
    save()
    return None


async def check(s, now):
    hits = []
    for kind in ("trigger", "cancel"):
        if hit := await crossed(s, kind, now):
            hits.append((hit, kind))
    if hits and min(hits)[0][0] <= s["deadline"]:  # PRIT (M5/M15) and ANULOHET (M15): the earliest close wins
        (_, start, close), kind = min(hits)
        return await fire(s, kind, start, close)
    if now >= s["deadline"]:
        await fire(s, "deadline")


async def watch():
    down_since, warned = None, False
    while True:
        await asyncio.sleep(5)
        now = now_ms()
        if not ct.ready.is_set():
            down_since = down_since or now
            if not warned and now - down_since > 5 * 60_000:
                warned = True
                await telegram(f"⚠️ cTrader nuk është i lidhur prej 5 minutash ({ct.error}). Setup-et nuk kontrollohen.")
            continue
        if warned:
            await telegram("✅ cTrader u lidh përsëri — setup-et po kontrollohen.")
        down_since, warned = None, False
        for s in [s for s in state["setups"] if s["status"] == "active"]:
            try:
                await check(s, now)
            except Exception as e:
                log.warning("check #%s failed: %s", s["id"], e)


async def main():
    required = ("CTRADER_CLIENT_ID", "CTRADER_CLIENT_SECRET", "CTRADER_ACCESS_TOKEN", "CTRADER_REFRESH_TOKEN",
                "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")
    if missing := [k for k in required if not env(k)]:
        raise SystemExit("Missing environment variables: " + ", ".join(missing))
    cid = env("CTRADER_CLIENT_ID")  # not a secret (it appears in OAuth links); the shape explains auth failures
    log.info("cTrader client id %s…%s, %d chars, %s", cid[:6], cid[-3:], len(cid),
             "format ok" if re.fullmatch(r"\d+_[A-Za-z0-9]+", cid) else "UNEXPECTED format (expected 12345_abc…)")
    # The secret is part of the connector URL. Default: stable and unguessable, derived from two secrets the
    # user already set, so there is nothing to invent on a phone; the full URL is sent to Telegram below.
    seed = f"mcp:{env('CTRADER_CLIENT_SECRET')}:{env('TELEGRAM_BOT_TOKEN')}".encode()
    secret = env("MCP_SECRET") or hashlib.sha256(seed).hexdigest()[:32]
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,}", secret):
        raise SystemExit("MCP_SECRET must be 20+ characters of letters, digits, - or _ (it is part of the URL)")
    app = mcp.streamable_http_app(streamable_http_path=f"/mcp/{secret}", stateless_http=True, json_response=True,
                                  host="0.0.0.0")
    # access_log off: every request line would print the secret URL into the logs
    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=int(env("PORT", "8080")), access_log=False))
    domain = env("RAILWAY_PUBLIC_DOMAIN")
    hello = "✅ Boti ICT Live Data u nis.\n" + (
        f"Linku për Gemini (Connect to an MCP server):\nhttps://{domain}/mcp/{secret}" if domain
        else "Krijo domain publik në Railway (Settings → Networking → Generate Domain) dhe bëj Redeploy.")
    tasks = [asyncio.create_task(c) for c in (ct.run(), watch(), telegram(hello))]
    try:
        await server.serve()
    finally:
        for t in tasks:
            t.cancel()


if __name__ == "__main__":
    asyncio.run(main())
