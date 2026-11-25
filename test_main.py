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
        self.data, self.symbols = {}, dict(self.ids)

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


def num(x):
    return f"{x:.2f}"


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


def check_levels():
    """The liquidity facts Gemini gets instead of reading them off a chart."""
    hlc = [(10, 8, 9), (11, 9, 10), (15, 10, 14), (13, 11, 12), (12, 7, 8), (11, 8, 10), (14.95, 9, 14), (13, 10, 12),
           (12, 9, 11), (16, 11, 14.98), (14, 12, 13), (13, 12.5, 12.8), (15.98, 12, 15), (15, 13, 14), (14.5, 13, 14)]
    rows = [(f"t{i}", (h + l) / 2, h, l, c, 1, False) for i, (h, l, c) in enumerate(hlc)]
    text = "\n".join(main.tf_levels("H1", rows, 14.0, num))
    assert text.startswith("H1 (ATR14 3.14)"), text
    assert "untouched swing highs: 15.98/16.00 EQ×2 [t12, t9]" in text, text  # within 0.1 ATR: equal highs
    assert "untouched swing lows: 7.00 [t4]" in text, text
    # t9 wicks above the 15 swing and closes back below it (sweep), but closes above the 14.95 swing (break)
    assert "events: t9 BREAK up through BSL 14.95 (swing t6) · t9 SWEEP up through BSL 15.00 (swing t2)" in text, text
    assert "Open FVGs, nearest first: none" in text, text

    hlc = [(10, 9, 9.5), (13, 9.5, 12.8), (14, 11.5, 13.5), (14.2, 11.0, 12), (13, 11.8, 12.5), (12.5, 11.9, 12.2)]
    rows = [(f"t{i}", (h + l) / 2, h, l, c, 1, False) for i, (h, l, c) in enumerate(hlc)]
    assert "bullish 10.00–11.50 CE 10.75 [t1] partly filled to 11.00" in "\n".join(main.tf_levels("M5", rows, 12.2, num))
    rows.append(("t6", 11, 12, 9.8, 10, 1, True))  # trading through the bottom of the gap fills it
    assert "Open FVGs, nearest first: none" in "\n".join(main.tf_levels("M5", rows, 10.0, num))

    # swing low 98 (t2); up candles t3–t4, leg top t5 (105); the down leg closes below 98 at t7 (BREAK)
    ohlc = [(100, 101, 99, 100.5), (100.5, 101.5, 99.5, 100), (100, 100.5, 98, 98.5), (98.5, 102, 98.5, 101.5),
            (101.5, 104, 101, 103.5), (103.5, 105, 102.5, 103), (103, 103.2, 99, 99.5), (99.5, 99.8, 96, 96.5),
            (96.5, 97.5, 95.5, 97), (97, 98, 96.5, 97.8)]

    def levels(extra=()):
        rows = [(f"t{i}", o, h, l, c, 1, False) for i, (o, h, l, c) in enumerate(ohlc + list(extra))]
        return "\n".join(main.tf_levels("M5", rows, rows[-1][4], num))

    text = levels()
    assert "t7 BREAK down through SSL 98.00 (swing t2)" in text, text
    # the last up-close candle up to the leg's top (t5 is a down candle, so t4) is the order block
    assert "Order blocks, nearest first: bearish 101.00–104.00 open 101.50 [t4] untouched" in text, text
    assert "Breakers, nearest first: none" in text, text
    text = levels([(97.8, 102.5, 97.5, 102)])  # price comes back into it without closing above it
    assert "bearish 101.00–104.00 open 101.50 [t4] tapped to 102.50" in text, text
    text = levels([(97.8, 102.5, 97.5, 102), (102, 104.8, 101.8, 104.5)])  # a close above 104: the OB failed
    assert "Order blocks, nearest first: none" in text, text
    assert "Breakers, nearest first: bullish 101.00–104.00 [bearish OB t4, closed through t11] untouched" in text, text
    text = levels([(97.8, 102.5, 97.5, 102), (102, 104.8, 101.8, 104.5), (104.5, 104.6, 102.8, 103)])
    assert "[bearish OB t4, closed through t11] tapped to 102.80" in text, text  # now support: tapped from above

    start = ny(2026, 11, 22, 17)  # Sunday 17:00 New York: the week opens
    bars = {start + k * H: [100, 101, 99, 100] for k in range(66)}  # to Wednesday 11:00 New York
    bars[ny(2026, 11, 24, 9)][1], bars[ny(2026, 11, 24, 12)][2] = 110, 90  # Tuesday's trading day
    bars[ny(2026, 11, 24, 21)][1], bars[ny(2026, 11, 25, 0)][0], bars[ny(2026, 11, 25, 3)][2] = 105, 102, 95
    h1 = [(t, *v, 1) for t, v in sorted(bars.items())]
    text = "\n".join(main.day_levels(h1, ny(2026, 11, 25, 11), num))
    assert "Day 11-25 (opens 17:00 New York): open 100.00 · high 105.00 · low 95.00 | PDH 110.00 · PDL 90.00" in text, text
    assert "New York midnight open (00:00): 102.00" in text, text
    assert "Sessions 11-25 (New York time): Asia 20:00–00:00 H 105.00 L 99.00 · London 02:00–05:00 H 101.00 L 95.00 · " \
           "NY AM 07:00–10:00 H 101.00 L 99.00" in text and "in progress" not in text, text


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
    assert "## LEVELS" in text and "\nDay " in text and "PWH" in text and "\nM5 (ATR14 " in text, text[-1500:]
    text = await main.get_market_data("BTCUSD", "MN1,W1,M30", 0, "mt5_server")
    assert "## MN1 — " in text and "## W1 — " in text and "## M30 — 96 candles" in text and "MT5 server time" in text
    assert "\nW1 (ATR14 " in text and "Order blocks, nearest first:" in text, text[-1200:]  # W1 gets levels too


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
            assert set(tools) == {"get_prices", "get_market_data"}  # live data only, all read only
            assert all(t.annotations.read_only_hint for t in tools.values())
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
    check_levels()
    asyncio.run(check_live_candles())
    asyncio.run(check_tools())
    asyncio.run(check_http())
    print("all checks passed")
