"""Runnable check: python test_main.py  (no cTrader account needed)."""
import asyncio
import json
import os
import tempfile
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

os.environ["DATA_DIR"] = tempfile.mkdtemp()
os.environ["NEWS_URL"] = "off"  # no calendar download in the tests

import uvicorn  # noqa: E402
from mcp import Client  # noqa: E402

import main  # noqa: E402
from ctrader import CTrader, CTraderError, decode  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402

P15, H = 15 * 60_000, 3_600_000
sent = []


async def fake_telegram(text):
    sent.append(text)
    return True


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

    async def range_bars(self, name, tf, start, end):
        return [b for b in self.data.get(tf, []) if start <= b[0] < end]

    async def all_time_high(self, name):
        return 2700.0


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


# A SELL zone 3516.14-3540.25 (H1). The M5 candles before the plan: two supply origins at 3519-3525 that price
# traded back into (stale), then a run to 3538 and a drop that left the fresh supply 3532-3538 and 3527-3538.
M5_BEFORE = [(3520, 3522, 3519, 3521.5), (3522, 3525, 3521, 3524), (3524, 3524.5, 3519, 3519.5),
             (3519.5, 3520, 3512, 3513), (3513, 3516, 3511, 3515), (3515, 3526, 3514, 3525.5),
             (3525.5, 3530, 3525, 3529.5), (3530, 3534, 3529, 3533), (3533, 3538, 3532, 3537),
             (3537, 3537.5, 3527, 3528), (3528, 3528.5, 3515, 3516), (3516, 3520, 3510, 3512),
             (3512, 3515, 3508, 3510), (3510, 3514, 3507, 3513), (3513, 3516, 3511, 3515),
             (3515, 3518, 3514, 3517), (3517, 3519, 3515, 3518)]
# M1 after the plan: a wick in the stale supply, a touch of the fresh one without a wick, a wick that closes under
# it, then the rejection: a wick to 3533, closed back inside at 3530
M1_AFTER = [(3518, 3521, 3517, 3520), (3520, 3524.5, 3519.5, 3521), (3521, 3528, 3520.5, 3527.8),
            (3527.8, 3531, 3526, 3526.5), (3526.5, 3530, 3525, 3529.5), (3529.5, 3533, 3529, 3530)]
STORY = json.loads((Path(__file__).parent / "test_xauusd_2026_11_25.json").read_text())  # real candles, UTC


async def check_plans():
    """ILOS plan: one HYR TANI at the refined entry, a wick rejection of the fresh M5 supply inside the zone."""
    main.ct = fake = FakeCT()
    main.state["setups"].clear()
    fake.prices[1] = {"bid": 3514.49, "ask": 3514.58}
    for args, why in [((3516.14, 3540.25, "H1", 3530.0, 3485.05), "a SELL needs"),  # stop inside the zone
                      ((3516.14, 3540.25, "H1", 3540.40, 3515.0), "beyond TP1")]:  # bid 3514.49 is past TP1
        try:
            await main.watch_setup("XAUUSD", "sell", *args)
            raise AssertionError(why)
        except ToolError as e:
            assert why in str(e), e
    reply = await main.watch_setup("XAUUSD", "sell", 3516.14, 3540.25, "H1", 3540.40, 3485.05, 3311.58, 3268.14)
    s = main.state["setups"]["XAUUSD"]
    assert "Plan saved" in reply and s["hours"] == 24 and s["zone_tf"] == "H1"
    P1, P5 = 60_000, 300_000
    t0 = (main.now_ms() // P5 - 60) * P5
    s["created"], n = t0, len(sent)
    fake.data["M5"] = [(t0 + (k - len(M5_BEFORE)) * P5, *c, 1) for k, c in enumerate(M5_BEFORE)]
    m1 = [(t0 + k * P1, *c, 1) for k, c in enumerate(M1_AFTER)]
    fake.prices[1] = {"bid": 3529.9, "ask": 3530.0}
    for k in range(1, len(M1_AFTER)):  # each candle as it closes: no entry yet
        fake.data["M1"] = m1[:k]
        assert await main.check_setup("XAUUSD", s, t0 + k * P1 + 5_000) is None, k
    fake.data["M1"] = m1[:4] + [(t0 + 4 * P1, 3526.5, 3539, 3525, 3539, 1)] + [m1[5]]
    assert await main.check_setup("XAUUSD", s, t0 + 6 * P1 + 5_000) is None  # the supply was closed through
    fake.data["M1"] = m1
    fake.data["M5"].append((t0, 3518, 3541, 3517, 3530, 1))  # a wick beyond the stop is a sweep, not a failure
    assert await main.check_setup("XAUUSD", s, t0 + 6 * P1 + 5_000) == "entered" and len(sent) == n + 1
    assert sent[-1] == ("🎯 HYR TANI — SELL XAUUSD\nÇmimi: 3529.90\nSL: 3533.10\n"
                        "TP1: 3525.00 · TP2: 3485.05 · TP3: 3311.58 · TP4: 3268.14\n"
                        "(M1: wick 3533.00 në supply-in e freskët M5 3527.00–3538.00)"), sent[-1]
    assert s["sl"] == 3533.1 and s["tps"] == [3525.0, 3485.05, 3311.58, 3268.14]  # the journal takes these

    for m5, m1s, why in [([(t0, 3518, 3542, 3517, 3541, 1)], [], "failed_sl"),  # an M5 body closed beyond the stop
                         ([], [(t0, 3509, 3510, 3484, 3486, 1)], "missed_tp1")]:
        await main.watch_setup("XAUUSD", "sell", 3516.14, 3540.25, "H1", 3540.40, 3485.05)
        s = main.state["setups"]["XAUUSD"]
        s["created"], n = t0, len(sent)
        fake.data["M5"] = [(t0 + (k - len(M5_BEFORE)) * P5, *c, 1) for k, c in enumerate(M5_BEFORE)] + m5
        fake.data["M1"] = m1s
        assert await main.check_setup("XAUUSD", s, t0 + P5 + 5_000) == why and len(sent) == n, why  # silent
    s["created"] = main.now_ms() - 25 * H
    assert await main.check_setup("XAUUSD", s, main.now_ms()) == "expired"

    fake.prices[2] = {"bid": 59200.0, "ask": 59205.0}  # BUY BTCUSD from an M15 zone: the zone is its own level, on M5
    await main.watch_setup("BTCUSD", "buy", 59000, 59100, "M15", 58950, 59400, 59600)
    s = main.state["setups"]["BTCUSD"]
    s["created"] = t0
    assert s["hours"] == 6
    fake.data["M5"] = [(t0 + k * P5, *c, 1) for k, c in enumerate([
        (59120, 59125, 59110, 59122), (59130, 59135, 59110, 59115), (59115, 59120, 59080, 59095),
        (59095, 59098, 59040, 59090)], -1)]
    fake.prices[2] = {"bid": 59090.0, "ask": 59095.0}
    assert await main.check_setup("BTCUSD", s, t0 + 2 * P5 + 5_000) is None  # in the zone, a 37% wick
    assert await main.check_setup("BTCUSD", s, t0 + 3 * P5 + 5_000) == "entered"  # an 86% wick, closed inside
    assert sent[-1] == ("🎯 HYR TANI — BUY BTCUSD\nÇmimi: 59095.00\nSL: 59035.00\nTP1: 59135.00 · TP2: 59400.00 · "
                        "TP3: 59600.00\n(M5: wick 59040.00 në zonën M15 59000.00–59100.00)"), sent[-1]
    main.state["setups"].clear()

    # 25 Nov, XAUUSD, every minute as it closes (UTC). The ILOS plan (H4 breaker 3520.50-3585.76, 16:34 Tirana): the
    # first entry is the user's 20:22, the wick to 3555.08 in the fresh H1 supply 3552.65-3557.54; the bot's 19:35
    # entry and the user's trap at 19:49 are no longer entries. A plan on the H4 FVG 3568.78-3614.93: the first entry
    # is the user's 21:29, the wick to 3587.90 in the supply 3580.37-3588.73 left on 24 Nov, not the flushed H1
    # supply at 21:13 or the touch at 21:27. TP2 is where the user takes profit before the bounce: the M5 bullish
    # gap that holds a broken M30 resistance (3534.73-3539.61 with 3537.58; 3565.31-3566.95 with 3565.59).
    m1_open = {b[0]: b[1] for b in STORY["M1"]}
    for zone, sl, created, when, why in [
            ((3520.50, 3585.76), 3585.81, "15:34", "19:23", "\nÇmimi: 3553.40\nSL: 3555.18\nTP1: 3545.14 · TP2: 3539.61"
             " · TP3: 3426.60 · TP4: 3311.58 · TP5: 3268.14\n(M1: wick 3555.08 në supply-in e freskët M5 3552.65–3557.54)"),
            ((3568.78, 3614.93), 3614.98, "19:40", "20:30", "\nÇmimi: 3584.83\nSL: 3588.00\nTP1: 3575.21 · TP2: 3566.95"
             " · TP3: 3426.60 · TP4: 3311.58 · TP5: 3268.14\n(M1: wick 3587.90 në supply-in e freskët M5 3580.37–3588.73)")]:
        start = int(datetime.fromisoformat(f"2026-11-25T{created}+00:00").timestamp() * 1000)
        s = {"side": "sell", "zone_low": zone[0], "zone_high": zone[1], "zone_tf": "H4", "hours": 24, "sl": sl,
             "tps": [3426.60, 3311.58, 3268.14], "created": start}
        for minute in sorted(t for t in m1_open if t > start):
            for tf in ("M30", "M5", "M1"):
                fake.data[tf] = [(*b, 1) for b in STORY[tf] if b[0] < minute]
            fake.prices[1] = {"bid": m1_open[minute], "ask": round(m1_open[minute] + 0.1, 2)}
            if (out := await main.check_setup("XAUUSD", s, minute + 5_000)) is not None:
                break
        stamp = datetime.fromtimestamp(minute / 1000, main.timezone.utc).strftime("%H:%M")
        assert out == "entered" and stamp == when, (zone, out, stamp)
        assert sent[-1] == "🎯 HYR TANI — SELL XAUUSD" + why, sent[-1]


async def check_qm_limit():
    """After an entry, its Quasimodo: one SELL LIMIT at the shoulder with SL beyond the head; the journal follows
    the limit until it fills (or two hours pass), then the trade, with break-even at TP1."""
    main.ct = fake = FakeCT()
    main.state["setups"].clear()
    main.state["journal"] = []
    P1, P5 = 60_000, 300_000
    t0 = (main.now_ms() // P5 - 60) * P5
    fake.prices[1] = {"bid": 3514.49, "ask": 3514.58}
    await main.watch_setup("XAUUSD", "sell", 3516.14, 3540.25, "H1", 3540.40, 3485.05, 3311.58, zone_type="OB")
    main.state["setups"]["XAUUSD"]["created"] = t0
    fake.data["M5"] = [(t0 + (k - len(M5_BEFORE)) * P5, *c, 1) for k, c in enumerate(M5_BEFORE)]
    m1 = [(t0 + k * P1, *c, 1) for k, c in enumerate(M1_AFTER)]
    fake.data["M1"] = m1
    fake.prices[1] = {"bid": 3529.9, "ask": 3530.0}
    await main.step_plans(t0 + 6 * P1 + 5_000)  # HYR TANI on the wick to 3533: its QM watch starts
    q = main.state["setups"]["XAUUSD"]
    assert q["stage"] == "qm" and q["head"] == 3533.0 and q["head_t"] == t0 + 5 * P1
    n = len(sent)
    await main.step_plans(t0 + 6 * P1 + 30_000)
    assert len(sent) == n and main.state["setups"]["XAUUSD"] is q  # no MSS yet
    fake.data["M1"] = m1 + [(t0 + 6 * P1, 3530, 3530.5, 3524, 3524.5, 1)]  # closes under 3525, the low between
    fake.prices[1] = {"bid": 3524.6, "ask": 3524.7}
    await main.step_plans(t0 + 7 * P1 + 5_000)
    assert "XAUUSD" not in main.state["setups"] and len(sent) == n + 1
    assert sent[-1] == ("🎯 SELL LIMIT — XAUUSD\nLimit: 3527.80\nSL: 3533.10\nTP1: 3525.00 · TP2: 3485.05 · "
                        "TP3: 3311.58\n(M1: QM — supi 3531.00, koka 3533.00, MSS nën 3525.00)"), sent[-1]
    limit = main.state["journal"][-1]
    assert limit["kind"] == "qm" and limit["status"] == "pending" and limit["zone_type"] == "OB"
    start = limit["checked"]
    fake.data["M1"] = [(start, 3524.5, 3526, 3525.2, 3525.5, 1), (start + P1, 3525.5, 3528, 3525.4, 3527, 1),
                       (start + 2 * P1, 3527, 3527.2, 3524.8, 3524.9, 1), (start + 3 * P1, 3525, 3527.9, 3524.9, 3527.5, 1)]
    await main.follow(limit, start + 4 * P1)  # the second candle fills it at 3527.80
    assert limit["status"] == "entered" and limit["entry"] == 3527.8
    assert sent[-1] == "✅ SELL LIMIT u mbush — XAUUSD @ 3527.80", sent[-1]
    await main.follow(limit, start + 4 * P1)  # TP1 by the Ask (3524.8 + 0.1 <= 3525), then back to the entry
    assert sent[-2:] == ["✅ TP1 u arrit — SELL XAUUSD\nÇmimi: 3525.00\nLëvize SL-në në BE: 3527.80",
                         "⚖️ BE u prek — SELL XAUUSD\nTrade-i u mbyll te hyrja 3527.80, pa humbje."], sent[-2:]
    assert limit["status"] == "closed" and round(main.r_at(limit, 0), 2) == 0.53 and main.r_at(limit, 1) == 0.0
    late = main.journal_add("qm", "XAUUSD", "sell", sl=3540, tps=[3500], limit=3530, spread=0.1, status="pending",
                            checked=main.now_ms())
    late["created"] -= 3 * H
    await main.follow(late, main.now_ms())
    assert late["status"] == "cancelled" and sent[-1] == "❌ Anuloje SELL LIMIT 3530 — XAUUSD\n(kaluan 2 orë pa u mbushur)"

    # 25 Nov: the 21:29 entry's wick (3587.90) heads an M1 QM: shoulder 3581.00 at 21:24 (body top 3579.56), low
    # 3575.21 at 21:26, MSS at 21:30. The SELL LIMIT goes out at 21:31, fills at 21:57 (3579.58), as the user traded
    # it, and TP1 comes at 21:58: break-even. TP2 is the RBS + FVG support 3566.95 (times UTC below).
    utc = lambda hm: int(datetime.fromisoformat(f"2026-11-25T{hm}+00:00").timestamp() * 1000)  # noqa: E731
    main.state["journal"] = []
    main.state["setups"]["XAUUSD"] = {"stage": "qm", "side": "sell", "head": 3587.90, "head_t": utc("20:29"),
                                      "plan_tps": [3426.60, 3311.58, 3268.14], "journal": None, "created": utc("20:30")}
    for tf in ("M30", "M5", "M1"):
        fake.data[tf] = [(*b, 1) for b in STORY[tf] if b[0] < utc("20:31")]
    fake.prices[1] = {"bid": 3570.45, "ask": 3570.55}
    await main.step_plans(utc("20:31") + 5_000)
    assert sent[-1] == ("🎯 SELL LIMIT — XAUUSD\nLimit: 3579.56\nSL: 3588.00\nTP1: 3575.21 · TP2: 3566.95 · "
                        "TP3: 3426.60 · TP4: 3311.58 · TP5: 3268.14\n(M1: QM — supi 3581.00, koka 3587.90, "
                        "MSS nën 3575.21)"), sent[-1]
    limit = main.state["journal"][-1]
    for minute in range(utc("20:32"), utc("21:11"), P1):
        fake.data["M1"] = [(*b, 1) for b in STORY["M1"] if b[0] < minute]
        await main.follow(limit, minute + 5_000)
    assert limit["entered"] == utc("20:57") and limit["hits"][0] == utc("20:58") and limit["be"] == utc("20:58")
    assert sent[-2:] == ["✅ SELL LIMIT u mbush — XAUUSD @ 3579.56",
                         "✅ TP1 u arrit — SELL XAUUSD\nÇmimi: 3575.21\nLëvize SL-në në BE: 3579.56"], sent[-2:]
    main.state["journal"] = []


async def check_journal():
    """Every plan, entry and NO TRADE is logged; trades are followed on M1; one report on Sunday evening."""
    main.ct = fake = FakeCT()
    main.state["setups"].clear()
    main.state["journal"] = []
    main.state.pop("last_report", None)
    P5, P1 = 300_000, 60_000
    t0 = (main.now_ms() // P5 - 20) * P5
    bar = lambda k, o, h, l, c: (t0 + k * P1, o, h, l, c, 1)  # noqa: E731
    fake.prices[1] = {"bid": 3514.49, "ask": 3514.58}
    await main.watch_setup("XAUUSD", "sell", 3516.14, 3540.25, "H1", 3540.40, 3485.05, 3311.58, zone_type="OB", conviction="B")
    plan = main.state["journal"][-1]
    assert plan["kind"] == "plan" and plan["status"] == "waiting" and main.state["setups"]["XAUUSD"]["journal"] == plan["id"]
    main.state["setups"]["XAUUSD"]["created"] = t0
    fake.data["M5"] = [(t0 + (k - len(M5_BEFORE)) * P5, *c, 1) for k, c in enumerate(M5_BEFORE)]
    fake.data["M1"] = [bar(k, *c) for k, c in enumerate(M1_AFTER)]
    fake.prices[1] = {"bid": 3529.9, "ask": 3530.0}
    await main.step_plans(t0 + 6 * P1 + 5_000)  # HYR TANI: the plan leaves the watch list and becomes a logged trade
    assert main.state["setups"]["XAUUSD"]["stage"] == "qm" and plan["status"] == "entered" and plan["entry"] == 3529.9
    assert plan["sl"] == 3533.1 and plan["tps"] == [3525.0, 3485.05, 3311.58]
    start = plan["checked"]
    fake.data["M1"] = [(start, 3529, 3530, 3524.8, 3525.5, 1), (start + P1, 3525.5, 3533.1, 3525, 3532, 1)]
    await main.follow(plan, start + 2 * P1)  # TP1 by the Ask (3524.8 + 0.1 <= 3525): stop to break-even; then back
    assert sent[-2:] == ["✅ TP1 u arrit — SELL XAUUSD\nÇmimi: 3525.00\nLëvize SL-në në BE: 3529.90",
                         "⚖️ BE u prek — SELL XAUUSD\nTrade-i u mbyll te hyrja 3529.90, pa humbje."], sent[-2:]
    assert plan["hits"][0] == start and plan["be_hit"] == start + P1 and plan["sl_hit"] is None, plan
    assert plan["status"] == "closed" and round(main.r_at(plan, 0), 2) == 1.53 and main.r_at(plan, 1) == 0.0

    fake.prices[2] = {"bid": 59200.0, "ask": 59205.0}
    # CONFIRMED, but the analysis took minutes: price ran 85 from the entry 59120, more than a third of the 120 stop
    # distance -> no chase, it waits like a plan for the zone and a new confirmation
    n = len(sent)
    reply = await main.watch_setup("BTCUSD", "buy", 59100, 59190, "H1", 59000, 59400, entry=59120, confirmed=True)
    assert "no chase" in reply and len(sent) == n and main.state["setups"]["BTCUSD"]["hours"] == 24
    waiting = main.state["journal"][-1]
    # CONFIRMED still at the entry (5 away, stop 200): HYR TANI at once at the live Ask; it replaces the waiting one
    await main.watch_setup("BTCUSD", "buy", 59100, 59190, "H1", 59000, 59400, entry=59200, confirmed=True)
    trade = main.state["journal"][-1]
    assert waiting["status"] == "replaced" and "BTCUSD" not in main.state["setups"]
    assert len(sent) == n + 1 and sent[-1] == ("🎯 HYR TANI — BUY BTCUSD\nÇmimi: 59205.00\nSL: 59000.00\n"
                                              "TP1: 59400.00\n(ILOS: CONFIRMED)"), sent[-1]
    assert trade["kind"] == "confirmed" and trade["entry"] == 59205.0
    fake.data["M1"] = [(trade["checked"], 59200, 59210, 58990, 59000, 1)]
    await main.follow(trade, trade["checked"] + P1)
    assert trade["status"] == "closed" and main.r_at(trade, 0) == -1.0
    assert sent[-1] == "🛑 SL u prek — BUY BTCUSD\nSL: 59000.00", sent[-1]

    await main.log_no_trade("XAUUSD", "sell", 3502.86)
    nt = main.state["journal"][-1]
    fake.data["M1"] = [(nt["checked"], 3510, 3511, 3502.5, 3503, 1)]
    await main.follow(nt, nt["checked"] + P1)
    assert nt["status"] == "done" and nt["dol_hit"] == nt["checked"], nt  # the first candle reached the DOL

    text = main.week_report(main.state["journal"], t0, main.now_ms())
    assert "Analiza: 4 · PLAN 1 · CONFIRMED 2 · NO TRADE 1" in text, text
    assert "PLAN-et: HYR 1 · SL para hyrjes 0" in text, text
    assert "Hyrjet (2): TP1 1/2 · TP2 0/1 · TP3 0/1 · SL para TP1 1 · ende hapur 0" in text, text
    assert "R me dalje te TP1: +0.5R · TP2: +0.0R · TP3: +0.0R" in text, text
    assert "Simboli: XAUUSD 1 · TP1 1/1 · +1.5R | BTCUSD 1 · TP1 0/1 · -1.0R" in text, text
    assert "Lloji: OB 1 · TP1 1/1 · +1.5R | other 1 · TP1 0/1 · -1.0R" in text, text
    assert "NO TRADE me DOL: 1 · çmimi e arriti DOL-in pa ne: 1" in text, text

    week = 7 * 86_400_000  # once a week on Sunday 21:00 Tirana; the very first start sends nothing
    due = main.report_due(main.now_ms())
    assert datetime.fromtimestamp(due / 1000, main.TIRANA).strftime("%a %H:%M") == "Sun 21:00"
    for e in main.state["journal"]:
        e["created"] = due + 3_600_000
    n = len(sent)
    await main.weekly_report(due + 3_600_000)
    assert len(sent) == n and main.state["last_report"] == due
    await main.weekly_report(due + week + 60_000)
    assert len(sent) == n + 1 and sent[-1].startswith("📊 ILOS — java") and "Analiza: 4" in sent[-1]
    await main.weekly_report(due + week + 120_000)
    assert len(sent) == n + 1  # not twice
    main.state["journal"] = []


async def check_downloads():
    """/raw/<secret>/history: candles as CSV for the offline backtest; /spreads: the hour-of-day spread table."""
    base = "http://127.0.0.1:8765/raw/test-secret-0123456789"
    main.ct.data["M1"] = series(60_000, 600, main.now_ms() // 60_000 * 60_000)  # the last 10 hours of M1
    day = datetime.fromtimestamp(main.ct.data["M1"][0][0] / 1000, main.timezone.utc).date()
    span = f"from={day}&to={day + main.timedelta(days=2)}"  # covers all 10 hours, whatever the time of day

    def get(url):
        try:
            with urllib.request.urlopen(url if url.startswith("http") else base + url) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    status, text = await asyncio.to_thread(get, f"/history?symbol=xauusd&tf=M1&{span}")
    rows = text.splitlines()
    assert status == 200 and rows[0] == "t,open,high,low,close,volume" and len(rows) > 2, (status, rows[:3])
    assert int(rows[1].split(",")[0]) >= int(datetime(day.year, day.month, day.day, tzinfo=main.timezone.utc).timestamp() * 1000)
    assert (await asyncio.to_thread(get, f"/history?tf=M1&from={day}&to=2099-01-01"))[0] == 400  # > 32 days
    assert (await asyncio.to_thread(get, f"/history?tf=H4&{span}"))[0] == 400
    assert (await asyncio.to_thread(get, f"http://127.0.0.1:8765/raw/wrong/history?tf=M1&{span}"))[0] == 404
    main.state["spreads"] = {"9": [0.6, 3], "15": [0.4, 2]}
    status, text = await asyncio.to_thread(get, "/spreads")
    assert json.loads(text) == {"9": {"mean": 0.2, "n": 3}, "15": {"mean": 0.2, "n": 2}}, text


async def check_http():
    """The endpoints the connectors call: secret path, stateless JSON, any Host header (Railway domain). /mcp/ for
    ILOS (data, LEVELS, plans), /raw/ for an AI that analyses on its own (quotes and candles only)."""
    path = "/mcp/test-secret-0123456789"
    main.ct = FakeCT()
    main.ct.data["M15"] = series(P15, 10, main.now_ms() // P15 * P15)
    app = main.build_app("test-secret-0123456789")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8765, log_level="warning"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    try:
        def read_health():
            with urllib.request.urlopen("http://127.0.0.1:8765/health", timeout=5) as response:
                return json.loads(response.read())

        health = await asyncio.to_thread(read_health)
        assert health["trading"] is False
        assert {"enabled", "mode", "ctrader_connected", "telegram_configured", "next_step"} <= \
            health["confirmation"].keys(), health
        async with Client(f"http://127.0.0.1:8765{path}") as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert set(tools) == {"get_prices", "get_market_data", "watch_setup", "log_no_trade", "watch_v6", "clear_v6",
                                  "get_v6_status", "get_v6_contract_schema", "get_confirmation_status"}
            assert {n for n, t in tools.items() if t.annotations.read_only_hint} == {"get_prices", "get_market_data",
                                                                                   "get_v6_status", "get_v6_contract_schema",
                                                                                   "get_confirmation_status"}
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
        async with Client("http://127.0.0.1:8765/raw/test-secret-0123456789") as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert set(tools) == {"get_prices", "get_market_data", "get_v11_data", "set_alarms", "watch_v6", "clear_v6",
                                  "get_v6_status", "get_v6_contract_schema", "get_confirmation_status", "watch_v13",
                                  "clear_v13", "get_v13_status"}
            assert all(tools[n].annotations.read_only_hint for n in ("get_prices", "get_market_data", "get_v11_data",
                                                                     "get_v6_status", "get_v6_contract_schema",
                                                                     "get_confirmation_status", "get_v13_status"))
            assert tools["watch_v13"].annotations.read_only_hint is False
            v13_args = tools["watch_v13"].input_schema["properties"]  # Zero Float only: no model_type
            assert v13_args["side"]["enum"] == ["LONG", "SHORT"] and "model_type" not in v13_args, v13_args
            alarm_tool = tools["set_alarms"].annotations  # the analysis' alarms: a write, never destructive
            assert alarm_tool.read_only_hint is False and alarm_tool.destructive_hint is False
            v6_tool = tools["watch_v6"].annotations
            assert v6_tool.read_only_hint is False and v6_tool.destructive_hint is False
            words = " ".join(tools[n].description or "" for n in ("get_prices", "get_market_data"))
            assert not any(w in words for w in ("ILOS", "FVG", "BSL", "liquidity", "LEVELS", "skill")), words
            text = (await client.call_tool("get_market_data", {"symbol": "BTCUSD", "timeframes": "M15", "bars": 3})).content[0].text
            assert "## M15 — 3 candles" in text and "LEVELS" not in text and "FVG" not in text, text
            assert "XAUUSD: Bid" in (await client.call_tool("get_prices", {})).content[0].text
            main.ct.ids = {**main.ct.ids, "US30": 3}  # any symbol of the account, as the user names it
            main.ct.symbols["US30"] = 3
            main.ct.prices[3] = {"bid": 44000.5, "ask": 44002.5}
            text = (await client.call_tool("get_market_data", {"symbol": "us 30", "timeframes": "M15", "bars": 3})).content[0].text
            assert text.startswith("US30 — IC Markets live data") and "US30: Bid 44000.50" in text, text
            text = (await client.call_tool("get_prices", {"symbols": "us30, xauusd"})).content[0].text
            assert "US30: Bid" in text and "XAUUSD: Bid" in text, text
            result = await client.call_tool("get_market_data", {"symbol": "EURJPY"})
            assert result.is_error and "EURJPY is not a symbol on this IC Markets account" in result.content[0].text
            now = main.now_ms()  # V11 on flat candles (no swings, no gaps): every part answers, nothing crashes
            for tf, period, n in (("M1", 60_000, 1500), ("M5", 300_000, 2200), ("H1", H, 1600)):
                main.ct.data[tf] = series(period, n, now // period * period - period, 2650.0)
            main.ct.data["M15"] = series(P15, 600, now // P15 * P15 - P15, 2650.0)
            v = json.loads((await client.call_tool("get_v11_data", {"symbol": "xauusd"})).content[0].text)
            assert v["instrument"] == "XAUUSD" and v["quote"] == {"bid": 2650.12, "ask": 2650.47, "spread": 0.35}, v
            assert v["checks"]["H_ath"]["ath"] == 2700.0 and v["news_usd_high"]["news_status"] == "unavailable"
            assert v["htf_bias"]["D1"] == {"bias": "UNCLEAR"} and v["checks"]["B_C_candles"]["M1"] > 1000
            assert not {"candidates", "checklist", "wait_for", "alarm"} & set(v)  # measurements only, no decision
            assert set(v["confirmations"]) == set(v["missing"]) == {"LONG", "SHORT"}
            # the plans an analysis decides on: checked as V11 would take them, armed, cleared
            short = {"side": "SHORT", "model": "2022 Model", "entry": 2655, "sl": 2662, "tp1": 2640,
                     "conditions": [{"when": "price_above", "level": 2660},
                                    {"when": "close_below", "timeframe": "M5", "level": 2655}]}
            bad = await client.call_tool("set_alarms", {"symbol": "XAUUSD", "plans": [dict(short, tp1=2650)]})
            assert bad.is_error and "RR 1:0.71 is below 1:2" in bad.content[0].text, bad.content[0].text
            bad = await client.call_tool("set_alarms", {"symbol": "XAUUSD", "plans": [dict(short, conditions=[
                {"when": "close_below", "level": 2655}])]})
            assert bad.is_error and "needs timeframe" in bad.content[0].text, bad.content[0].text
            bad = await client.call_tool("set_alarms", {"symbol": "XAUUSD", "plans": [dict(short, conditions=[
                {"when": "price_above", "level": 2600}])]})
            assert bad.is_error and "already true at the Bid 2650.12" in bad.content[0].text, bad.content[0].text
            bad = await client.call_tool("set_alarms", {"symbol": "XAUUSD", "plans": [dict(short, sl=2650)]})
            assert bad.is_error and "needs SL > entry > TP1" in bad.content[0].text, bad.content[0].text
            text = (await client.call_tool("set_alarms", {"symbol": "xauusd", "plans": [short]})).content[0].text
            assert text.startswith("XAUUSD: 1 plan(s) watched until ") and \
                "- SHORT 2022 Model: çmimi kaloi mbi 2660.00 → M5 mbylli nën 2655.00 (any time); " \
                "entry 2655.00, SL 2662.00, TP1 2640.00, RR 1:2.1" in text, text
            assert (await client.call_tool("set_alarms", {"symbol": "XAUUSD", "plans": []})).content[0].text == \
                "XAUUSD: no plans watched (cleared)."
            assert "XAUUSD" not in main.state["v11_alarms"]
            # v6: the analysis' Scenario A / B, followed by the server (Bid 2650.12)
            a = {"a_side": "LONG", "a_zone_low": 2630, "a_zone_high": 2640, "a_entry": 2635, "a_sl": 2620,
                 "a_tp1": 2670, "a_tp2": 2700, "a_invalidation": 0, "a_required_ifvg_level": 2645}
            b = {"b_side": "SHORT", "b_zone_low": 2660, "b_zone_high": 2668, "b_entry": 2664, "b_sl": 2675,
                 "b_tp1": 2640, "b_invalidation": 0}
            missing_inv = dict(a)
            missing_inv.pop("a_invalidation")
            bad = await client.call_tool("watch_v6", {"symbol": "XAUUSD", **missing_inv})
            assert bad.is_error and "a_invalidation" in bad.content[0].text and "explicitly supplied" in bad.content[0].text, bad.content[0].text
            bad = await client.call_tool("watch_v6", {"symbol": "XAUUSD", **a, "a_sl": 2636})
            assert bad.is_error and "SL < entry" in bad.content[0].text, bad.content[0].text
            bad = await client.call_tool("watch_v6", {"symbol": "XAUUSD", **a, "a_sl": 2631, "a_entry": 2633})
            assert bad.is_error and "the SL must be beyond the zone" in bad.content[0].text, bad.content[0].text
            text = (await client.call_tool("watch_v6", {"symbol": "xauusd", **a, **b})).content[0].text
            assert text.startswith("XAUUSD: 2 legacy_v0 scenario(s) watched until ") and \
                "- A LONG zone 2630.00-2640.00: waiting; legacy_v0 NON-EXECUTABLE" in text and \
                "- B SHORT zone 2660.00-2668.00: waiting; legacy_v0 NON-EXECUTABLE" in text and \
                "HYR TANI" not in text, text
            status = (await client.call_tool("get_v6_status", {})).content[0].text
            assert "A LONG zone 2630.00-2640.00" in status and "MULTISNIPER07 v6.0 Zero Float Engine" in status, status
            schema_txt = (await client.call_tool("get_v6_contract_schema", {})).content[0].text
            schema_obj = json.loads(schema_txt)
            assert len(schema_obj["models"]) == 22 and len(schema_obj["conflicts"]) == 14, schema_obj.keys()
            old_confirmation_flag = os.environ.get("CONFIRMATION_SYSTEM_ENABLED")
            os.environ["CONFIRMATION_SYSTEM_ENABLED"] = "false"
            main.confirmation.config.settings.cache_clear()
            try:
                diagnostic = (await client.call_tool("get_confirmation_status", {})).content[0].text
                assert "Confirmation enabled: False" in diagnostic and "MULTISNIPER07 v6.0 active setups: 0" in diagnostic, diagnostic
                assert "CONFIRMATION_SYSTEM_ENABLED=true" in diagnostic and "Telegram credentials configured:" in diagnostic
            finally:
                if old_confirmation_flag is None:
                    os.environ.pop("CONFIRMATION_SYSTEM_ENABLED", None)
                else:
                    os.environ["CONFIRMATION_SYSTEM_ENABLED"] = old_confirmation_flag
                main.confirmation.config.settings.cache_clear()
            text = (await client.call_tool("clear_v6", {"symbol": "XAUUSD"})).content[0].text
            assert text == "XAUUSD: v6 scenarios cleared (zf_v6=0)." and not main.state["v6"]["watches"], text
            # V13 Zero Float: the analysis' levels, fired at the first touch of the zone (Bid 2650.12)
            zf = {"symbol": "xauusd", "side": "SHORT", "kurthi_extreme": 2667, "entry_zone_low": 2660,
                  "entry_zone_high": 2665, "sl": 2672, "tp1": 2640, "tp2": 2630, "tp3": 0, "invalidation": 2667,
                  "bsl_levels": [2675, 2669], "ssl_levels": [2645]}
            bad = await client.call_tool("watch_v13", dict(zf, sl=2666))
            assert bad.is_error and "the SL must be above the kurthi extreme 2667.00" in bad.content[0].text, \
                bad.content[0].text
            text = (await client.call_tool("watch_v13", zf)).content[0].text
            assert text.startswith("XAUUSD SELL Zero Float zone 2660.00-2665.00, kurthi 2667.00, SL 2672.00, TP1 "
                                   "2640.00, TP2 2630.00, invalidation an M5 close above 2667.00: waiting, HYR TANI "
                                   "at the first touch of 2660.00 until ") and \
                "PRE-CHECK WARNING: unswept BSL above the entry: 2669.00, 2675.00." in text, text
            assert main.state["v13"]["outbox"][-1][1].startswith("📝 V13 · XAUUSD SELL · Zero Float u regjistrua")
            assert "XAUUSD SELL Zero Float zone" in (await client.call_tool("get_v13_status", {})).content[0].text
            text = (await client.call_tool("clear_v13", {"symbol": "XAUUSD"})).content[0].text
            assert text == "XAUUSD: 1 V13 setup(s) cleared." and not main.state["v13"]["setups"], text
            main.state["v13"]["outbox"].clear()
            # Default merge compatibility (OPERATING_MODE unset): preserves PR #35 confirmation pipeline!
            os.environ.pop("OPERATING_MODE", None)
            os.environ.pop("ZF_V6_MODE", None)
            os.environ.pop("CONFIRMATION_ALLOW_LEGACY_V6", None)
            os.environ["CONFIRMATION_SYSTEM_ENABLED"] = "true"
            main.confirmation.config.settings.cache_clear()
            try:
                assert main.confirmation.settings().allow_legacy_v6 is True
                await client.call_tool("watch_v6", {"symbol": "xauusd", **a})
                reply = (await client.call_tool("watch_v13", zf)).content[0].text
                assert "- V13 SELL: WAITING_FOR_ZONE_TOUCH" in reply and not main.state["v13"]["outbox"], reply
                st_txt = (await client.call_tool("get_v13_status", {})).content[0].text
                assert "V13-XAUUSD-" in st_txt and ":A BUY" in st_txt, st_txt
                clr = (await client.call_tool("clear_v13", {"symbol": "XAUUSD"})).content[0].text
                assert "1 V13 setup(s) cancelled" in clr, clr
                assert any(r["state"] == "WAITING_FOR_ZONE_TOUCH" for r in main.state["confirm"]["records"].values())
            finally:
                main.state["v6"]["watches"].clear()
                main.state["confirm"]["records"].clear()
                main.state["confirm"]["outbox"].clear()
            # Explicit UNIFIED_PAPER disables legacy v6 entry registration!
            os.environ["OPERATING_MODE"] = "UNIFIED_PAPER"
            main.confirmation.config.settings.cache_clear()
            try:
                assert main.confirmation.settings().allow_legacy_v6 is False
                await client.call_tool("watch_v6", {"symbol": "xauusd", **a})
                assert not main.state["confirm"]["records"]
            finally:
                os.environ.pop("OPERATING_MODE", None)
                os.environ.pop("CONFIRMATION_SYSTEM_ENABLED", None)
                main.confirmation.config.settings.cache_clear()
                main.state["v6"]["watches"].clear()
                main.state["confirm"]["records"].clear()
                main.state["confirm"]["outbox"].clear()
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
        assert await asyncio.to_thread(post, "/raw/test-secret-0123456789") == 200
        assert await asyncio.to_thread(post, "/raw/wrong") == 404
        await check_downloads()
    finally:
        server.should_exit = True
        await task


async def check_h4_trend():
    """The H4 trend of v6 and Old Sniper: H4 built from H1 (cTrader serves up to H1), the forming H4 left out."""
    main.ct, main.HISTORY = FakeCT(), {}
    now = main.now_ms()
    last = now // H * H
    main.ct.data["H1"] = [(last - (199 - i) * H, 100 + i, 101 + i, 99 + i, 100.5 + i, 10) for i in range(200)]
    assert await main.v6_trend("XAUUSD", "LONG", 300.0, now) is True
    assert await main.v6_trend("XAUUSD", "SHORT", 300.0, now) is False
    main.ct.data["H1"], main.HISTORY = main.ct.data["H1"][-40:], {}
    assert await main.v6_trend("XAUUSD", "LONG", 300.0, now) is None  # too little history: unknown, not a guess


def check_env_file():
    """A .env file fills only what the environment does not set (Railway's variables win)."""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / ".env"
        f.write_text("# comment\nV6_TEST_A=from-file\nV6_TEST_B = 'quoted'\nV6_TEST_C=from-file\nbroken line\n")
        os.environ["V6_TEST_C"] = "from-env"
        main.load_env_file(f)
        main.load_env_file(Path(d) / "missing.env")
        assert main.env("V6_TEST_A") == "from-file" and main.env("V6_TEST_B") == "quoted"
        assert os.environ["V6_TEST_C"] == "from-env"


async def check_tunnel():
    """ngrok only with NGROK_AUTHTOKEN; the static domain is used as given; a failure never stops the server."""
    import sys
    import types
    calls, sent = [], []

    class Listener:
        def url(self):
            return "https://bot-name.ngrok-free.app"

    async def forward(port, **opts):
        calls.append((port, opts))
        if opts["authtoken"] == "bad":
            raise ValueError("failed to connect session")
        return Listener()

    async def fake_telegram(text):
        sent.append(text)
        return True

    real_telegram, main.telegram = main.telegram, fake_telegram
    sys.modules["ngrok"] = types.SimpleNamespace(forward=forward)
    try:
        for k in ("NGROK_AUTHTOKEN", "NGROK_DOMAIN"):
            os.environ.pop(k, None)
        await main.tunnel(17505)
        assert calls == [] and sent == []
        os.environ["NGROK_AUTHTOKEN"], os.environ["NGROK_DOMAIN"] = "tok", "bot-name.ngrok-free.app"
        await main.tunnel(17505)
        assert calls == [(17505, {"authtoken": "tok", "domain": "bot-name.ngrok-free.app"})] and sent == []
        assert main.TUNNEL and main.TUNNEL[-1].url() == "https://bot-name.ngrok-free.app"
        del os.environ["NGROK_DOMAIN"]
        await main.tunnel(17505)
        assert calls[-1] == (17505, {"authtoken": "tok"}) and "https://bot-name.ngrok-free.app" in sent[-1]
        os.environ["NGROK_AUTHTOKEN"] = "bad"
        await main.tunnel(17505)
        assert "tuneli https (ngrok) nuk u hap" in sent[-1]
    finally:
        main.telegram = real_telegram
        del sys.modules["ngrok"]
        os.environ.pop("NGROK_AUTHTOKEN", None)
        main.TUNNEL.clear()


async def check_v11_alarms():
    """The analysis' plans: one Telegram message when a whole plan has completed, or when its invalidation came
    first; then it is no longer watched; [] clears them; they end at their close time; they survive a restart."""
    main.ct, n = FakeCT(), len(sent)
    main.HISTORY.clear()
    now = main.now_ms()
    main.ct.data["M1"] = series(60_000, 30, now // 60_000 * 60_000, 2650.0)  # highs 2651, lows 2649
    main.ct.data["M5"] = series(300_000, 10, now // 300_000 * 300_000, 2650.0)
    done = main.Plan(side="SHORT", model="Turtle Soup", entry=2650.5, sl=2655, tp1=2640, in_kill_zone=False,
                     conditions=[main.Condition(when="price_above", level=2650.5)], note="SHORT nga BSL")
    off = main.Plan(side="LONG", model="2022 Model", entry=1990, sl=1980, tp1=2020, in_kill_zone=False,
                    conditions=[main.Condition(when="close_below", timeframe="M5", level=2000)],
                    invalidation=main.Condition(when="price_above", level=2650.5))
    reply = await main.raw_set_alarms("XAUUSD", [done, off])
    assert reply.startswith("XAUUSD: 2 plan(s) watched until ") and "17:10 ET, Telegram " in reply, reply
    assert "v11_alarms" in main.STATE_KEYS and json.loads(main.STATE_FILE.read_text())["v11_alarms"]["XAUUSD"]
    main.state["v11_alarms"]["XAUUSD"]["checked"] = now - 120_000  # the wick above 2650.5 came after the arming
    await main.v11_alarm_step(now)
    assert len(sent) == n + 2, sent[n:]
    for part in ("🔔 ALARMI V11 · XAUUSD (xau) · ", "Plani SHORT u plotësua (Turtle Soup):",
                 "✓ çmimi kaloi mbi 2650.50", "Plani: Entry 2650.50 · SL 2655.00 · TP1 2640.00 · RR 1:2.3",
                 "Shënimi: SHORT nga BSL", "Bid 2650.12", "👉 Kopjoje gjithë këtë mesazh"):
        assert part in sent[-2], (part, sent[-2])
    assert "Plani LONG (2022 Model) u anulua: çmimi kaloi mbi 2650.50" in sent[-1], sent[-1]
    await main.v11_alarm_step(now + 30_000)
    assert len(sent) == n + 2  # once each; nothing left to watch
    assert "XAUUSD" not in main.state["v11_alarms"]
    await main.raw_set_alarms("XAUUSD", [off])
    assert await main.raw_set_alarms("XAUUSD", []) == "XAUUSD: no plans watched (cleared)."
    await main.raw_set_alarms("XAUUSD", [off])
    main.state["v11_alarms"]["XAUUSD"]["until"] = now - 1  # past its close: dropped without a message
    await main.v11_alarm_step(now)
    assert "XAUUSD" not in main.state["v11_alarms"] and len(sent) == n + 2
    main.state["v11_alarms"]["XAUUSD"] = {"items": [{"when": "price_above", "level": 1.0}],  # an older server's
                                          "checked": now, "until": now + 3_600_000, "digits": 2}
    await main.v11_alarm_step(now)
    assert "XAUUSD" not in main.state["v11_alarms"] and len(sent) == n + 2


if __name__ == "__main__":
    main.telegram = fake_telegram  # script mode only: never at import time (pytest imports this file)
    check_pure()
    check_levels()
    check_env_file()
    asyncio.run(check_live_candles())
    asyncio.run(check_tools())
    asyncio.run(check_plans())
    asyncio.run(check_qm_limit())
    asyncio.run(check_journal())
    asyncio.run(check_http())
    asyncio.run(check_v11_alarms())
    asyncio.run(check_tunnel())
    asyncio.run(check_h4_trend())
    print("all checks passed")
