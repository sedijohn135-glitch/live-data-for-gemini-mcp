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

P15, H = 15 * 60_000, 3_600_000


class FakeCT:
    live, account, error = True, {"traderLogin": 7}, None
    ids = {"XAUUSD": 1, "BTCUSD": 2}

    def __init__(self):
        self.ready = asyncio.Event()
        self.ready.set()
        self.prices = {1: {"bid": 2650.12, "ask": 2650.47}, 2: {"bid": 60650.12, "ask": 60668.40}}
        self.data = {}

    async def symbol(self, name):
        if name not in self.ids:
            raise CTraderError("SYMBOL_NOT_FOUND", name)
        return self.ids[name], 2

    async def bars(self, name, tf, count):
        return self.data.get(tf, [])[-count:]


def ny(*args):
    return int(datetime(*args, tzinfo=main.NY).timestamp() * 1000)


def series(period, n, last_start, price=100.0):
    return [(last_start - (n - 1 - i) * period, price, price + 1, price - 1, price + 0.5) for i in range(n)]


def check_pure():
    assert decode({"low": "265012000", "deltaOpen": "500", "deltaHigh": 1000, "deltaClose": 0,
                   "utcTimestampInMinutes": 29_000_000}) == (29_000_000 * 60_000, 2650.125, 2650.13, 2650.12, 2650.12)
    # New-York-close days: 16:00 NY belongs to the day, 17:00 NY opens the next one (winter and summer time)
    assert main.bucket(ny(2026, 11, 18, 16), "D1") == "11-18 Wed" and main.bucket(ny(2026, 11, 18, 17), "D1") == "11-19 Thu"
    assert main.bucket(ny(2026, 7, 15, 16), "D1") == "07-15 Wed" and main.bucket(ny(2026, 7, 15, 17), "D1") == "07-16 Thu"
    assert main.bucket(ny(2026, 11, 18, 20), "H4") == "11-18 17:00" and main.bucket(ny(2026, 11, 18, 21), "H4") == "11-18 21:00"
    h1 = [(ny(2026, 11, 18, 10) + i * H, 100 + i, 101 + i, 99 + i, 100.5 + i) for i in range(27)]  # Wed 10:00 → Thu 12:00
    assert main.aggregate(h1, "D1") == [("11-19 Thu", 107, 127, 106, 126.5)]  # partial Wednesday dropped
    assert [k for k, *_ in main.aggregate(h1, "H4")][:2] == ["11-18 13:00", "11-18 17:00"]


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
    assert c.prices[41] == {"bid": 2650.2} and c.live_bars[(41, "M15")] == (45 * 60_000, 2650.01, 2650.05, 2650.0, 2650.0)
    assert (41, "M1") in c.live_bars
    closed = [{"utcTimestampInMinutes": m, "low": "265000000"} for m in (15, 30)]

    async def symbol(name):
        return 41, 2

    async def history(payload):
        got = [b for b in closed if b["utcTimestampInMinutes"] * 60_000 <= payload["toTimestamp"]]
        return {"trendbar": got[-payload["count"]:]}

    c.symbol, c._history = symbol, history
    assert [b[0] // 60_000 for b in await c.bars("XAUUSD", "M15", 3)] == [15, 30, 45]  # forming candle appended
    c.live_bars[(41, "M15")] = (30 * 60_000, 1, 1, 1, 1)  # a live candle that has since closed: not doubled
    assert [b[0] // 60_000 for b in await c.bars("XAUUSD", "M15", 3)] == [15, 30]


async def check_tools():
    main.ct = fake = FakeCT()
    now = main.now_ms()
    fake.data = {"H1": series(H, 1100, now // H * H), "M15": series(P15, 100, now // P15 * P15),
                 "M5": series(300_000, 150, now // 300_000 * 300_000), "M1": series(60_000, 90, now // 60_000 * 60_000)}
    prices = await main.get_prices()
    assert "XAUUSD: Bid 2650.12 · Ask 2650.47 · Spread 0.35" in prices, prices
    assert "BTCUSD: Bid 60650.12 · Ask 60668.40 · Spread 18.28 (0.030%)" in prices and " UTC · " in prices, prices
    text = await main.get_market_data("XAUUSD")
    assert "XAUUSD: Bid 2650.12" in text and "## D1 — 40 candles" in text and "## M1 — 90 candles" in text
    assert text.count("*\n") + text.endswith("*") == 6, "one live candle per timeframe"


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
            assert set(tools) == {"get_prices", "get_market_data"}, set(tools)
            assert all(t.annotations.read_only_hint for t in tools.values())
            assert tools["get_market_data"].input_schema["properties"]["symbol"]["enum"] == ["XAUUSD", "BTCUSD"]
            result = await client.call_tool("get_market_data", {"symbol": "BTCUSD", "timeframes": "M15", "bars": 3})
            assert "## M15 — 3 candles" in result.content[0].text
            result = await client.call_tool("get_prices", {})
            assert "XAUUSD: Bid" in result.content[0].text and "BTCUSD: Bid" in result.content[0].text
            # the model sees why a call failed, so it can fix it
            result = await client.call_tool("get_market_data", {"symbol": "EURUSD"})
            assert result.is_error and "XAUUSD" in result.content[0].text, result.content[0].text
            result = await client.call_tool("get_market_data", {"symbol": "XAUUSD", "timeframes": "M30"})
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
    asyncio.run(check_http())
    print("all checks passed")
