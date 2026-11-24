"""Runnable check: python test_main.py  (no cTrader account needed)."""
import asyncio
import json
import os
import tempfile
import urllib.error
import urllib.request
from datetime import datetime

os.environ["DATA_DIR"] = tempfile.mkdtemp()

import uvicorn  # noqa: E402
from mcp import Client  # noqa: E402

import main  # noqa: E402
from ctrader import CTrader, CTraderError, decode  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402

P15, H = 15 * 60_000, 3_600_000
sent = []


async def fake_telegram(text):
    sent.append(text)


main.telegram = fake_telegram


class FakeCT:
    live, account, error = True, {"traderLogin": 7}, None
    ids = {"XAUUSD": 1, "BTCUSD": 2}

    def __init__(self):
        self.ready = asyncio.Event()
        self.ready.set()
        self.prices = {1: {"bid": 2650.12, "ask": 2650.47}, 2: {"bid": 60650.12, "ask": 60668.40}}
        self.data, self.extremes, self.symbols = {}, {}, dict(self.ids)

    async def symbol(self, name):
        if name not in self.ids:
            raise CTraderError("SYMBOL_NOT_FOUND", name)
        return self.ids[name], 2

    async def bars(self, name, tf, count):
        return self.data.get(tf, [])[-count:]


def ny(*args):
    return int(datetime(*args, tzinfo=main.NY).timestamp() * 1000)


def series(period, n, last_start, price=100.0):
    return [(last_start - (n - 1 - i) * period, price, price + 1, price - 1, price + 0.5, 10) for i in range(n)]


def day(ms, tf):
    return main.label(main.bucket(ms, tf), tf, "new_york")


def check_pure():
    assert decode({"low": "265012000", "deltaOpen": "500", "deltaHigh": 1000, "deltaClose": 0, "volume": "42",
                   "utcTimestampInMinutes": 29_000_000}) == (29_000_000 * 60_000, 2650.125, 2650.13, 2650.12, 2650.12, 42)
    # New-York-close days like the IC Markets MT5 charts: 16:00 NY belongs to the day, 17:00 NY opens the next one
    assert day(ny(2026, 11, 18, 16), "D1") == "11-18 Wed" and day(ny(2026, 11, 18, 17), "D1") == "11-19 Thu"
    assert day(ny(2026, 7, 15, 16), "D1") == "07-15 Wed" and day(ny(2026, 7, 15, 17), "D1") == "07-16 Thu"  # summer
    assert day(ny(2026, 11, 18, 20), "H4") == "11-18 17:00" and day(ny(2026, 11, 18, 21), "H4") == "11-18 21:00"
    # the week opens Sunday 17:00 NY, the month at the New York close of its last day
    assert day(ny(2026, 11, 20, 16), "W1") == "week 2026-11-16" and day(ny(2026, 11, 22, 18), "W1") == "week 2026-11-23"
    assert day(ny(2026, 11, 30, 16), "MN1") == "2026-11" and day(ny(2026, 11, 30, 17), "MN1") == "2026-12"
    h1 = [(ny(2026, 11, 18, 10) + i * H, 100 + i, 101 + i, 99 + i, 100.5 + i, 1) for i in range(27)]  # Wed 10:00 → Thu 12:00
    thursday = [(main.label(k, "D1", "new_york"), *rest) for k, *rest in main.aggregate(h1, "D1")]
    assert thursday == [("11-19 Thu", 107, 127, 106, 126.5, 20)]  # partial Wednesday dropped; 20 H1 tick volumes
    assert [main.label(k, "H4", "new_york") for k, *_ in main.aggregate(h1, "H4")][:2] == ["11-18 13:00", "11-18 17:00"]
    t = ny(2026, 11, 18, 10)  # the chosen clock for candle times
    assert [main.stamp(t, z) for z in ("new_york", "mt5_server", "utc", "tirana")] == \
        ["11-18 10:00", "11-18 17:00", "11-18 15:00", "11-18 16:00"]


async def check_live_candles():
    """History holds only closed candles; the forming one comes from spot events and is appended once."""
    c = CTrader("id", "secret", {"access": "a", "refresh": "r"})

    class WS:  # spot event with live M15 (period sent back as a number) and M1 (as a name) candles
        def __aiter__(self):
            async def gen():
                yield json.dumps({"payloadType": 2131, "payload": {"symbolId": "41", "bid": "265020000", "trendbar": [
                    {"period": 7, "low": "265000000", "deltaOpen": "1000", "deltaHigh": "5000", "utcTimestampInMinutes": 45},
                    {"period": "M1", "low": "265010000", "utcTimestampInMinutes": 59}]}})
            return gen()

    await c._read(WS())
    assert c.prices[41] == {"bid": 2650.2} and c.live_bars[(41, "M15")] == (45 * 60_000, 2650.01, 2650.05, 2650.0, 2650.0, 0)
    assert (41, "M1") in c.live_bars
    closed = [{"utcTimestampInMinutes": m, "low": "265000000"} for m in (15, 30)]

    async def symbol(name):
        return 41, 2

    async def history(payload):
        got = [b for b in closed if b["utcTimestampInMinutes"] * 60_000 <= payload["toTimestamp"]]
        return {"trendbar": got[-payload["count"]:]}

    c.symbol, c._history = symbol, history
    assert [b[0] // 60_000 for b in await c.bars("XAUUSD", "M15", 3)] == [15, 30, 45]  # forming candle appended
    c.live_bars[(41, "M15")] = (30 * 60_000, 1, 1, 1, 1, 0)  # a live candle that has since closed: not doubled
    assert [b[0] // 60_000 for b in await c.bars("XAUUSD", "M15", 3)] == [15, 30]


async def check_tools():
    main.ct = fake = FakeCT()
    now = main.now_ms()
    fake.data = {"H1": series(H, 1100, now // H * H), "M30": series(2 * P15, 100, now // (2 * P15) * 2 * P15),
                 "M15": series(P15, 100, now // P15 * P15), "M5": series(300_000, 150, now // 300_000 * 300_000),
                 "M1": series(60_000, 90, now // 60_000 * 60_000)}
    prices = await main.get_prices()
    assert "XAUUSD: Bid 2650.12 · Ask 2650.47 · Spread 0.35" in prices, prices
    assert "BTCUSD: Bid 60650.12 · Ask 60668.40 · Spread 18.28 (0.030%)" in prices and " UTC · " in prices, prices
    text = await main.get_market_data("XAUUSD")
    assert "XAUUSD: Bid 2650.12" in text and "## D1 — 40 candles" in text and "## M1 — 90 candles" in text
    assert text.count("*\n") + text.endswith("*") == 6, "one live candle per timeframe"
    assert "time,open,high,low,close,volume" in text and ",100.50,10\n" in text, text[:900]
    text = await main.get_market_data("BTCUSD", "MN1,W1,M30", 0, "mt5_server")
    assert "## MN1 — " in text and "## W1 — " in text and "## M30 — 96 candles" in text and "MT5 server time" in text


async def check_alerts():
    """Map + alerts (GEM 1 → GEM 2): the map reaches the executor; mapped levels and the PRIT close alert on Telegram."""
    main.ct = fake = FakeCT()
    fake.prices[1] = {"bid": 3614.0, "ask": 3614.1}
    the_map = {"bias": "sell", "htf_liquidity_alerts": [
        {"alert_price": "3502.86", "alert_trigger": "CROSS_DOWN", "label": "D1 PWL", "importance": "CRITICAL"},
        {"alert_price": "approx. 3,689.73", "alert_trigger": "CROSS_UP", "label": "D1 PDH", "importance": "HIGH"},
        {"alert_price": "3650.00", "alert_trigger": "CROSS_DOWN", "label": "beyond", "importance": "LOW"},
        {"alert_price": None, "alert_trigger": "CROSS_UP", "label": "no price"}],
        "alarms": [{"trigger_price": "3648.05", "trigger_type": "CROSS_UP", "label": "CHAIN_A H1 FVG CE"},
                   {"trigger_price": "3648.05", "trigger_type": "CROSS_UP", "label": "duplicate"}]}
    try:
        await main.save_map("XAUUSD", "no json here")
        raise AssertionError("accepted a map without JSON")
    except ToolError as e:
        assert "map JSON" in str(e)
    reply = await main.save_map("XAUUSD", "```json\n" + json.dumps(the_map) + "\n```\n(sheet text after the JSON)")
    m = main.state["maps"]["XAUUSD"]
    levels = m["levels"]
    assert [(lv["price"], lv["armed"]) for lv in levels] == [(3502.86, True), (3689.73, True), (3650.0, False), (3648.05, True)]
    assert sent[-1].startswith("🗺 XAUUSD — harta u ruajt, 4 nivele") and "3650.0" in reply
    assert "No mapped level reached yet." in await main.get_map("XAUUSD")

    async def window(lo, hi):  # the bids (and asks) seen between two checks
        fake.extremes[1] = (lo, hi, lo + 0.1, hi + 0.1)
        await main.check_ticks("XAUUSD", main.now_ms())
        return [lv["price"] for lv in levels if lv["hit"]]

    assert await window(3610.0, 3649.0) == [3648.05]  # a spike reaches only the chain CE
    assert sent[-1].startswith("🔔 XAUUSD — niveli u prek") and "3648.05" in sent[-1] and "@gem-2-execution XAUUSD" in sent[-1]
    assert await window(3500.0, 3612.0) == [3502.86, 3648.05]  # 3650 CROSS_DOWN was beyond: not armed yet
    assert await window(3655.0, 3660.0) == [3502.86, 3648.05]  # price comes back above 3650: armed
    assert await window(3640.0, 3641.0) == [3502.86, 3650.0, 3648.05]
    text = await main.get_map("XAUUSD")
    assert "Reached since: CHAIN_A H1 FVG CE @ 3648.05" in text and '"bias": "sell"' in text

    P5 = 300_000
    try:
        await main.watch_wait("XAUUSD", "M15", "below", 3600.0, cancel_side="below", cancel_level=3650.0)
        raise AssertionError("PRIT and ANULOHET on the same side")
    except ToolError as e:
        assert "opposite side" in str(e)

    async def prit(tf, m5, m15, at_ms, deadline=""):
        await main.watch_wait("XAUUSD", tf, "below", 3600.0, cancel_side="above", cancel_level=3640.0,
                              deadline_tirana=deadline, why="MSS")
        w = main.state["waits"]["XAUUSD"]
        for r in w["rules"]:
            r["checked"] = t0 - main.PERIOD_MIN[r["tf"]] * 60_000
        fake.data.update(M5=m5, M15=m15)
        await main.check_wait("XAUUSD", w, at_ms)
        return w["status"]

    t0 = (main.now_ms() // P15 + 10) * P15
    down, up = (lambda t: (t, 3605, 3606, 3598, 3599.5, 1)), (lambda t: (t, 3630, 3645, 3629, 3641.0, 1))
    assert await prit("M5", [down(t0)], [up(t0)], t0 + P15 + 4000) == "met"  # M5 closed at +5 min, M15 at +15
    assert sent[-2].startswith("⏳ XAUUSD — PRIT\nPRIT: M5 mbyllet nën 3600.0\nANULOHET: M15 mbyllet mbi 3640.0")
    assert sent[-1].startswith("✅ PRIT u plotësua · XAUUSD") and "close 3599.5" in sent[-1]
    assert await prit("M5", [(t0, 3620, 3621, 3619, 3620.0, 1), down(t0 + 3 * P5)], [up(t0)], t0 + 4 * P5 + 4000) == "cancelled"
    assert sent[-1].startswith("❌ ANULOHET — ideja ra · XAUUSD")
    assert "Last WAIT: PRIT: M5 close below 3600.0 · ANULOHET: M15 close above 3640.0 — CANCELLED" in await main.get_map("XAUUSD")
    soon = main.at(main.now_ms() + 2 * 60_000)  # deadline before any close beyond a level
    assert await prit("M5", [], [], main.now_ms() + 3 * 60_000, soon) == "expired" and sent[-1].startswith("⏰ XAUUSD")

    await main.watch_wait("XAUUSD", "H4", "above", 3700.0)  # GEM 2 style: one condition, no cancel, no deadline
    w = main.state["waits"]["XAUUSD"]
    s0 = w["rules"][0]["checked"] + H
    while main.server_time(s0).hour % 4:  # first H1 of an MT5 H4 block
        s0 += H
    w["rules"][0]["checked"] = s0 - H
    fake.data["H1"] = [(s0 + i * H, 3690, 3705, 3685, c, 1) for i, c in enumerate((3701, 3699, 3698, 3702))]
    await main.check_wait("XAUUSD", w, s0 + 4 * H + 4000)
    assert w["status"] == "met" and w["met"]["close"] == 3702  # only the block's last hour is the H4 close
    await main.save_map("XAUUSD", json.dumps(the_map))
    assert "XAUUSD" not in main.state["waits"]  # a new map is a new thesis


async def check_orders():
    """GEM 2 sniper order, tracked like the broker: a SELL limit fills at the Bid and closes at the Ask, a BUY the
    other way round; TP1 before the fill or the session end means cancel the order."""
    main.ct = fake = FakeCT()
    main.state["orders"].clear()
    fake.prices[1] = {"bid": 3625.0, "ask": 3625.2}
    later = main.at(main.now_ms() + 2 * H)

    async def ticks(lo_b, hi_b, spread=0.2):  # the first line of each alert sent for this tick window
        n = len(sent)
        fake.extremes[1] = (lo_b, hi_b, lo_b + spread, hi_b + spread)
        await main.check_ticks("XAUUSD", main.now_ms())
        return [t.split("\n")[0] for t in sent[n:]]

    for args, why in [((3633.0, 3632.0, 3617.0), "stop_loss > entry"), ((3633.0, 3634.0, 3626.0), "beyond TP1"),
                      ((3640.0, 3641.0, 3617.0), "nearer to the price")]:  # bid 3625: TP1 8 away, the entry 15
        try:
            await main.watch_order("XAUUSD", "sell", *args)
            raise AssertionError(why)
        except ToolError as e:
            assert why in str(e), e
    await main.save_map("XAUUSD", "{}")
    await main.watch_wait("XAUUSD", "M15", "above", 3640.0)
    reply = await main.watch_order("XAUUSD", "sell", 3633.0, 3634.0, 3617.0, 3596.0, 3559.0, later)
    assert "PENDING" in reply and "XAUUSD" not in main.state["waits"]  # the trade supersedes the wait
    assert sent[-1] == f"📌 XAUUSD — SELL LIMIT 3633.00 në ndjekje\nSL 3634.00 · TP1 3617.00 · TP2 3596.00 · " \
                      f"TP3 3559.00\nAnulohet nëse nuk mbushet deri në {later} Tiranë", sent[-1]
    assert await ticks(3620.0, 3632.9) == []  # under the entry, above TP1
    assert await ticks(3628.0, 3633.1) == ["✅ XAUUSD — LIMIT-i u mbush: SELL 3633.00, trade aktiv"]
    assert "ACTIVE since" in await main.get_map("XAUUSD")
    assert await ticks(3617.0, 3625.0) == []  # the Bid touched TP1 but the Ask (3617.20) did not
    assert await ticks(3616.7, 3620.0) == ["🎯 XAUUSD — TP1 3617.00 u kap: +16.00 (16.0R)"]
    assert await ticks(3550.0, 3600.0) == ["🎯 XAUUSD — TP2 3596.00 u kap: +37.00 (37.0R)",
                                           "🏁 XAUUSD — TP3 3559.00 u kap: +74.00 (74.0R)"]
    assert main.state["orders"] == [] and sent[-1].endswith("@gem-2-execution XAUUSD")

    await main.watch_order("XAUUSD", "sell", 3633.0, 3634.0, 3617.0, cancel_tirana=later)  # TP1 only
    assert await ticks(3616.9, 3630.0) == ["❌ XAUUSD — TP1 3617.00 u prek para hyrjes: ANULO urdhrin SELL LIMIT 3633.00"]
    await main.watch_order("XAUUSD", "sell", 3633.0, 3634.0, 3617.0, cancel_tirana=later)
    main.state["orders"][0]["expires"] = main.now_ms() - 1
    out = await ticks(3624.0, 3626.0)
    assert len(out) == 1 and out[0].startswith("⏰ XAUUSD") and out[0].endswith("nuk u mbush në sesion: ANULOJE")
    await main.watch_order("XAUUSD", "sell", 3633.0, 3634.0, 3617.0)
    assert await ticks(3624.0, 3634.5) == ["✅ XAUUSD — LIMIT-i u mbush: SELL 3633.00, trade aktiv",  # one spike
                                           "🛑 XAUUSD — SL 3634.00 u prek: SELL 3633.00 u mbyll"]
    assert main.state["orders"] == []

    fake.prices[1] = {"bid": 3610.0, "ask": 3610.2}
    await main.watch_order("XAUUSD", "buy", 3600.0, 3595.0, 3620.0)
    assert await ticks(3599.85, 3605.0) == []  # the Bid went under 3600, the Ask (3600.05) did not
    assert await ticks(3599.7, 3605.0) == ["✅ XAUUSD — LIMIT-i u mbush: BUY 3600.00, trade aktiv"]
    assert await ticks(3594.9, 3600.0) == ["🛑 XAUUSD — SL 3595.00 u prek: BUY 3600.00 u mbyll"]

    fake.prices[1] = {"bid": 3625.0, "ask": 3625.2}
    await main.watch_order("XAUUSD", "sell", 3633.0, 3634.0, 3617.0)
    await ticks(3630.0, 3633.5)  # filled
    await main.watch_order("XAUUSD", "sell", 3640.0, 3641.0, 3600.0)
    await main.watch_order("XAUUSD", "sell", 3645.0, 3646.0, 3600.0)  # a new pending order replaces the pending one
    assert [(o["entry"], o["status"]) for o in main.state["orders"]] == [(3633.0, "active"), (3645.0, "pending")]
    assert sent[-1].endswith("♻️ Zëvendëson urdhrin në pritje SELL LIMIT 3640.00")
    main.state["orders"].clear()
    fake.prices[1] = {"bid": 3633.5, "ask": 3633.7}
    assert "ACTIVE" in await main.watch_order("XAUUSD", "sell", 3633.0, 3634.0, 3617.0)
    assert sent[-1].startswith("📌 XAUUSD — SELL 3633.00: çmimi është te hyrja, trade aktiv")
    main.state["orders"].clear()


async def check_http():
    """The endpoint the Gemini connector calls: secret path, stateless JSON, any Host header (Railway domain)."""
    path = "/mcp/test-secret-0123456789"
    main.ct = FakeCT()
    main.ct.data["M15"] = series(P15, 10, main.now_ms() // P15 * P15)
    app = main.mcp.streamable_http_app(streamable_http_path=path, stateless_http=True, json_response=True, host="0.0.0.0")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8765, log_level="warning"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    try:
        async with Client(f"http://127.0.0.1:8765{path}") as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert set(tools) == {"get_prices", "get_market_data", "save_map", "get_map", "watch_wait", "watch_order"}
            assert {n for n, t in tools.items() if t.annotations.read_only_hint} == {"get_prices", "get_market_data", "get_map"}
            assert tools["get_market_data"].input_schema["properties"]["symbol"]["enum"] == ["XAUUSD", "BTCUSD"]
            result = await client.call_tool("get_market_data", {"symbol": "BTCUSD", "timeframes": "M15", "bars": 3})
            assert "## M15 — 3 candles" in result.content[0].text
            result = await client.call_tool("get_prices", {})
            assert "XAUUSD: Bid" in result.content[0].text and "BTCUSD: Bid" in result.content[0].text
            # the model sees why a call failed, so it can fix it
            result = await client.call_tool("get_market_data", {"symbol": "EURUSD"})
            assert result.is_error and "XAUUSD" in result.content[0].text, result.content[0].text
            assert tools["get_market_data"].input_schema["properties"]["time_zone"]["enum"] == \
                ["new_york", "mt5_server", "utc", "tirana"]
            result = await client.call_tool("get_market_data", {"symbol": "XAUUSD", "timeframes": "H2"})
            assert result.is_error and "Unknown timeframe" in result.content[0].text, result.content[0].text
        init = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}).encode()
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   "Host": "ict-live-data.up.railway.app"}

        def post(p):
            try:
                return urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:8765{p}", init, headers)).status
            except urllib.error.HTTPError as e:
                return e.code

        assert await asyncio.to_thread(post, path) == 200
        assert await asyncio.to_thread(post, "/mcp") == 404 and await asyncio.to_thread(post, "/mcp/wrong") == 404
    finally:
        server.should_exit = True
        await task


if __name__ == "__main__":
    check_pure()
    asyncio.run(check_live_candles())
    asyncio.run(check_tools())
    asyncio.run(check_alerts())
    asyncio.run(check_orders())
    asyncio.run(check_http())
    print("all checks passed")
