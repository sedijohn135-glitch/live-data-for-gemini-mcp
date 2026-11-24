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


async def check_gem():
    """GEM exception: the mapper's map reaches the executor; mapped levels and the WAIT close alert on Telegram."""
    main.ct = fake = FakeCT()
    fake.prices[1] = {"bid": 3614.0, "ask": 3614.1}
    gem_map = {"active_causal_chain": {"root_liquidity_id": "LIQ_003"}, "htf_liquidity_alerts": [
        {"alert_price": "3502.86", "alert_trigger": "CROSS_DOWN", "label": "D1 PWL", "importance": "CRITICAL"},
        {"alert_price": "approx. 3,689.73", "alert_trigger": "CROSS_UP", "label": "D1 PDH", "importance": "HIGH"},
        {"alert_price": "3650.00", "alert_trigger": "CROSS_DOWN", "label": "beyond", "importance": "LOW"},
        {"alert_price": None, "alert_trigger": "CROSS_UP", "label": "no price"}],
        "alarms": [{"trigger_price": "3648.05", "trigger_type": "CROSS_UP", "label": "CHAIN_C CE"},
                   {"trigger_price": "3648.05", "trigger_type": "CROSS_UP", "label": "duplicate"}]}
    try:
        await main.gem1_save_map("XAUUSD", "no json here")
        raise AssertionError("accepted a map without JSON")
    except ToolError as e:
        assert "Strategic JSON" in str(e)
    reply = await main.gem1_save_map("XAUUSD", "```json\n" + json.dumps(gem_map) + "\n```\n🚨 LIQUIDITY INTELLIGENCE BRIEF")
    m = main.state["maps"]["XAUUSD"]
    levels = m["levels"]
    assert [(lv["price"], lv["armed"]) for lv in levels] == [(3502.86, True), (3689.73, True), (3650.0, False), (3648.05, True)]
    assert sent[-1].startswith("🗺 GEM1 · XAUUSD") and "4 nivele" in sent[-1] and "beyond" in reply and "3650.0" in reply
    assert "No mapped level reached yet." in await main.gem1_get_map("XAUUSD")

    async def window(lo, hi):  # the bids seen between two checks
        fake.extremes[1] = (lo, hi)
        await main.check_levels("XAUUSD", m, main.now_ms())
        return [lv["price"] for lv in levels if lv["hit"]]

    assert await window(3610.0, 3649.0) == [3648.05]  # a spike reaches only the CHAIN_C CE
    assert "🔔 GEM1 · XAUUSD" in sent[-1] and "3648.05" in sent[-1] and "@gem-2-execution XAUUSD" in sent[-1]
    assert await window(3500.0, 3612.0) == [3502.86, 3648.05]  # 3650 CROSS_DOWN was beyond: not armed yet
    assert await window(3655.0, 3660.0) == [3502.86, 3648.05]  # price comes back above 3650: armed
    assert await window(3640.0, 3641.0) == [3502.86, 3650.0, 3648.05]
    text = await main.gem1_get_map("XAUUSD")
    assert "Reached since: CHAIN_C CE @ 3648.05" in text and '"root_liquidity_id": "LIQ_003"' in text

    P5 = 300_000
    await main.gem2_watch_wait("XAUUSD", "M5", "below", 3600.0, "MSS confirmation")
    w = main.state["waits"]["XAUUSD"]
    assert sent[-1].startswith("⏳ GEM2 · XAUUSD — WAIT: M5 body close nën 3600.0")
    t0 = w["checked"] + P5  # the candle that was open when the data was read
    fake.data["M5"] = [(t0, 3605, 3606, 3598, 3599.5, 1)]
    await main.check_wait("XAUUSD", w, t0 + P5 + 4000)
    assert w["status"] == "met" and sent[-1].startswith("✅ GEM2 · XAUUSD") and "close 3599.5" in sent[-1]
    assert "Last WAIT: M5 body close below 3600.0 — MET" in await main.gem1_get_map("XAUUSD")

    await main.gem2_watch_wait("XAUUSD", "H4", "above", 3700.0)
    w = main.state["waits"]["XAUUSD"]
    s0 = w["checked"] + H
    while main.server_time(s0).hour % 4:  # first H1 of an MT5 H4 block
        s0 += H
    w["checked"] = s0 - H
    fake.data["H1"] = [(s0 + i * H, 3690, 3705, 3685, c, 1) for i, c in enumerate((3701, 3699, 3698, 3702))]
    await main.check_wait("XAUUSD", w, s0 + 4 * H + 4000)
    assert w["status"] == "met" and w["met"]["close"] == 3702  # only the block's last hour is the H4 close
    await main.gem1_save_map("XAUUSD", json.dumps(gem_map))
    assert "XAUUSD" not in main.state["waits"]  # a new map is a new thesis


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
            assert set(tools) == {"get_prices", "get_market_data", "gem1_save_map", "gem1_get_map", "gem2_watch_wait"}
            assert {n for n, t in tools.items() if t.annotations.read_only_hint} == {"get_prices", "get_market_data", "gem1_get_map"}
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
    asyncio.run(check_gem())
    asyncio.run(check_http())
    print("all checks passed")
