"""Runnable check: python test_main.py  (no cTrader or Telegram needed)."""
import asyncio
import json
import os
import tempfile
import urllib.error
import urllib.request
from datetime import datetime

os.environ["DATA_DIR"] = tempfile.mkdtemp()
os.environ.pop("TELEGRAM_BOT_TOKEN", None)

import uvicorn  # noqa: E402
from mcp import Client  # noqa: E402

import main  # noqa: E402
from ctrader import CTraderError, decode  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402

sent = []


async def fake_telegram(text):
    sent.append(text)


main.telegram = fake_telegram
P15, H = 15 * 60_000, 3_600_000


class FakeCT:
    live, account, error = True, {"traderLogin": 7}, None

    def __init__(self):
        self.ready = asyncio.Event()
        self.ready.set()
        self.prices = {1: {"bid": 100.25, "ask": 100.55}}
        self.data = {}

    async def symbol(self, name):
        if main.norm(name) not in ("XAUUSD", "BTCUSD"):
            raise CTraderError("SYMBOL_NOT_FOUND", name)
        return 1, 2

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
    d1 = main.aggregate(h1, "D1")
    assert d1 == [("11-19 Thu", 107, 127, 106, 126.5)], d1  # partial Wednesday dropped; Thu = Wed 17:00 → Thu 12:00
    assert [k for k, *_ in main.aggregate(h1, "H4")][:2] == ["11-18 13:00", "11-18 17:00"]
    now = int(datetime(2026, 11, 22, 16, 51, tzinfo=main.TIRANA).timestamp() * 1000)
    assert main.parse_deadline("17:51", now) == now + H
    assert main.parse_deadline("16:00", now) == now + 23 * H + 9 * 60_000
    assert main.parse_deadline("", now) == now + H
    for bad in ("25:00", "5pm"):
        try:
            main.parse_deadline(bad, now)
            raise AssertionError(bad)
        except ValueError:
            pass


async def check_flow():
    main.ct = fake = FakeCT()
    now = main.now_ms()
    base = now // P15 * P15  # the M15 candle open right now
    fake.data = {"H1": series(H, 1100, now // H * H), "M15": series(P15, 100, base),
                 "M5": series(300_000, 150, now // 300_000 * 300_000), "M1": series(60_000, 90, now // 60_000 * 60_000)}
    text = await main.get_market_data("xauusd")
    assert "Bid 100.25 · Ask 100.55 · Spread 0.30" in text and "## D1 — 40 candles" in text and "## M1 — 90 candles" in text
    assert text.count("*\n") + text.endswith("*") == 6, "one live candle per timeframe"

    good = dict(symbol="XAUUSD", trigger_side="below", trigger_level=99.0, cancel_side="above", cancel_level=101.0,
                sheet="XAUUSD — PRIT, NUK KA SETUP TANI")
    for bad, why in ((dict(cancel_side="below"), "opposite sides"), (dict(trigger_level=102.0), "contradict"),
                     (dict(deadline_tirana="9"), "HH:MM"), (dict(symbol="EURXYZ"), "SYMBOL_NOT_FOUND")):
        try:
            await main.register_setup(**{**good, **bad})
            raise AssertionError(bad)
        except ToolError as e:  # the reason reaches Gemini so it can fix the call
            assert why in str(e), e
    assert main.state["setups"] == [] and sent == []

    await main.register_setup(**good)
    s = main.state["setups"][-1]
    assert s["checked_trigger"] == s["checked_cancel"] == base - P15  # the candle open during the analysis counts
    assert s["status"] == "active" and sent[-1].startswith("📝 #1 XAUUSD")
    await main.check(s, now)  # nothing has closed since the analysis
    assert s["status"] == "active" and len(sent) == 1
    # the candle that was open during the analysis closes below PRIT -> one alert
    fake.data["M15"] = [(base - P15, 100, 101, 99.5, 100.2), (base, 100, 100.5, 98, 98.9), (base + P15, 98.9, 99, 97, 97.5)]
    await main.check(s, base + P15 + 4000)
    assert s["status"] == "triggered" and "✅ PRIT u aktivizua" in sent[-1] and "close 98.9" in sent[-1], sent[-1]
    assert len(sent) == 2  # watch() only checks active setups, so this was the only alert

    await main.register_setup(**{**good, "symbol": "BTCUSD"})
    s2 = main.state["setups"][-1]
    fake.data["M15"] = [(base, 100, 100.5, 99.5, 100.4), (base + P15, 100, 102, 99.6, 101.5)]
    await main.check(s2, base + 2 * P15 + 4000)
    assert s2["status"] == "cancelled" and "❌ ANULOHET" in sent[-1]

    await main.register_setup(**{**good, "deadline_tirana": main.at(now + 2 * H)})
    s3 = main.state["setups"][-1]
    await main.register_setup(**good)  # same symbol -> replaces s3
    s4 = main.state["setups"][-1]
    assert s3["status"] == "replaced" and "zëvendëson #3" in sent[-1]
    fake.data["M15"] = [(base, 100, 100.5, 99.5, 100.0)]
    await main.check(s4, s4["deadline"] + 1)
    assert s4["status"] == "expired" and sent[-1].startswith("⏰ #4 XAUUSD")
    listing = await main.list_setups()
    assert "#1 XAUUSD TRIGGERED" in listing and "What happened: PRIT" in listing and "#4 XAUUSD EXPIRED" in listing
    try:
        await main.cancel_setup(4)
        raise AssertionError("cancelled a closed setup")
    except ToolError:
        pass
    assert json.loads(main.STATE_FILE.read_text())["next_id"] == 5

    # PRIT on M5 (skill's choice), ANULOHET on M15: the earliest close wins, the deadline beats later closes
    P5, t0 = 300_000, (now // P15 + 10) * P15

    async def m5_case(m5, m15, at_ms, deadline=None):
        await main.register_setup(**{**good, "symbol": "BTCUSD", "trigger_timeframe": "M5"})
        s = main.state["setups"][-1]
        s.update(checked_trigger=t0 - P5, checked_cancel=t0 - P15, deadline=deadline or t0 + 2 * H)
        fake.data.update(M5=m5, M15=m15)
        await main.check(s, at_ms)
        return s["status"]

    up, down = (t0, 100, 102, 99.5, 101.5), lambda t: (t, 100, 100.5, 98, 98.9)
    assert await m5_case([down(t0)], [up], t0 + P15 + 4000) == "triggered"  # M5 closed at +5 min, M15 at +15
    assert "PRIT: M5 mbyllet nën 99.0" in sent[-2] and "M5 " in sent[-1] and "✅" in sent[-1], sent[-2:]
    assert await m5_case([(t0, 100, 100, 100, 100), down(t0 + 3 * P5)], [up], t0 + 4 * P5 + 4000) == "cancelled"
    assert await m5_case([down(t0 + 2 * P5)], [], t0 + 3 * P5 + 4000, deadline=t0 + 2 * P5) == "expired"
    old = {"id": 99, "symbol": "XAUUSD", "tf": "M15", "trigger": ["below", 99.0], "cancel": ["above", 101.0],
           "deadline": t0 + H, "sheet": "", "created": now, "status": "active", "checked": t0 - P15}  # setup #1's format
    fake.data["M15"] = [down(t0)]
    await main.check(old, t0 + P15 + 4000)
    assert old["status"] == "triggered"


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
            assert set(tools) == {"get_market_data", "register_setup", "list_setups", "cancel_setup"}
            assert tools["get_market_data"].annotations.read_only_hint is True
            result = await client.call_tool("get_market_data", {"symbol": "BTCUSD", "timeframes": "M15", "bars": 3})
            assert "## M15 — 3 candles" in result.content[0].text
            result = await client.call_tool("get_market_data", {"symbol": "EURXYZ"})
            assert result.is_error and "SYMBOL_NOT_FOUND" in result.content[0].text, result.content[0].text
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
    asyncio.run(check_flow())
    asyncio.run(check_http())
    print("all checks passed")
