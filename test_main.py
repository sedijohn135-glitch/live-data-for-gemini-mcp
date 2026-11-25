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
    return True


main.telegram = fake_telegram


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


# A SELL zone 3516.14-3540.25 (50% at 3528.20), M1 candles from index -2. The first push to 3530 inverts its bullish
# gap and leaves a bearish one: the trap, 3530 is the first high in the zone. The second push sweeps 3530 (the
# inducement) to 3536, a close under the run's last bullish gap (3527-3531, iFVG) leaves the gap 3526-3531.
SELL_RUN = [(3512, 3513, 3511, 3512.5), (3512.5, 3514, 3510, 3513), (3513, 3515, 3512.5, 3514.5),
            (3514.5, 3519, 3514, 3518.5), (3518.5, 3526, 3518, 3525.5), (3525.5, 3530, 3524, 3529),
            (3529, 3529.5, 3523, 3523.5), (3523.5, 3524, 3517, 3517.5), (3517.5, 3519, 3516.5, 3518),
            (3518, 3527, 3517.8, 3526.5), (3526.5, 3534, 3526, 3533.5), (3533.5, 3536, 3531, 3531.5),
            (3531.5, 3532, 3524, 3524.5), (3524.5, 3526, 3522, 3525)]
TOUCH = (3525, 3527.5, 3524.5, 3527)  # candle 12: back into the gap, no wick
REJECT = (3527, 3530, 3526.2, 3527.2)  # candle 13: a wick up to 3530, closed back in the gap: the entry


async def check_plans():
    """ILOS plan: one HYR TANI at the real confirmation: the inducement swept in the zone's upper half, an MSS or
    iFVG inside the zone (Module 07.B), displacement that leaves an FVG, then the retracement into that FVG."""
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
    assert "retraces into the fair value gap" in reply and main.state["setups"]["XAUUSD"]["hours"] == 24
    P1, P5 = 60_000, 300_000
    t0 = (main.now_ms() // P5 - 60) * P5
    bar = lambda k, o, h, l, c, step=P1: (t0 + k * step, o, h, l, c, 1)  # noqa: E731
    run = [bar(k - 2, *c) for k, c in enumerate(SELL_RUN)]
    s = main.state["setups"]["XAUUSD"]
    s["created"], n = t0, len(sent)
    fake.data["M1"] = run[:3]
    assert await main.check_setup("XAUUSD", s, t0 + P1) is None  # still under the zone
    fake.data["M1"] = run[:9]  # the first push: iFVG and FVG 3519-3523, price back in it, but nothing swept yet
    fake.prices[1] = {"bid": 3519.5, "ask": 3519.6}
    assert await main.check_setup("XAUUSD", s, t0 + 7 * P1 + 30_000) is None
    fake.data["M1"] = run[:13]  # the sweep of 3530 and a close under the iFVG 3527: the gap is not done yet
    fake.prices[1] = {"bid": 3524.6, "ask": 3524.7}
    assert await main.check_setup("XAUUSD", s, t0 + 11 * P1) is None
    fake.data["M1"] = run[:14]  # the FVG 3526-3531, waiting for the retracement
    fake.prices[1] = {"bid": 3524.8, "ask": 3524.9}
    assert await main.check_setup("XAUUSD", s, t0 + 12 * P1) is None
    fake.data["M1"] = run[:14] + [bar(12, 3525, 3532, 3524.5, 3531.5)]
    fake.prices[1] = {"bid": 3527.0, "ask": 3527.1}
    assert await main.check_setup("XAUUSD", s, t0 + 13 * P1) is None  # a body closed through the gap: void
    fake.data["M1"] = run[:14] + [bar(12, *TOUCH)]
    assert await main.check_setup("XAUUSD", s, t0 + 13 * P1) is None  # a touch without a wick is no entry
    lull = [bar(12 + i, 3523.5, 3525, 3523, 3524) for i in range(20)]
    fake.data["M1"] = run[:14] + lull + [bar(32, *REJECT)]
    assert await main.check_setup("XAUUSD", s, t0 + 33 * P1) is None and len(sent) == n  # 21 candles late: no chase
    fake.data["M1"] = run[:14] + [bar(12, *TOUCH), bar(13, *REJECT)]
    fake.prices[1] = {"bid": 3527.1, "ask": 3527.2}
    assert await main.check_setup("XAUUSD", s, t0 + 13 * P1 + 30_000) is None  # the rejection candle still forming
    assert await main.check_setup("XAUUSD", s, t0 + 14 * P1 + 5_000) == "entered"
    assert sent[-1] == ("🎯 HYR TANI — SELL XAUUSD\nÇmimi: 3527.10\nSL: 3530.10\n"
                        "TP1: 3522.00 · TP2: 3485.05 · TP3: 3311.58 · TP4: 3268.14\n"
                        "(M1: IDM 3530.00 u fshi · iFVG nën 3527.00 · FVG 3526.00–3531.00 · wick 3530.00)"), sent[-1]
    assert s["sl"] == 3530.1 and s["tps"] == [3522.0, 3485.05, 3311.58, 3268.14]  # the journal takes these

    for data, why in [([bar(0, 3509, 3510, 3484, 3486)], "missed_tp1"), ([bar(0, 3509, 3541, 3508, 3530)], "failed_sl"),
                      ([bar(0, 3513, 3519, 3512, 3518), bar(1, 3518, 3518.5, 3484, 3485)], "missed_tp1")]:  # after a touch
        await main.watch_setup("XAUUSD", "sell", 3516.14, 3540.25, "H1", 3540.40, 3485.05)
        s = main.state["setups"]["XAUUSD"]
        s["created"], fake.data["M1"], n = t0, data, len(sent)
        assert await main.check_setup("XAUUSD", s, t0 + 2 * P1) == why and len(sent) == n, why  # silent
    s["created"] = main.now_ms() - 25 * H
    assert await main.check_setup("XAUUSD", s, main.now_ms()) == "expired"

    fake.prices[2] = {"bid": 59200.0, "ask": 59205.0}  # BUY BTCUSD from an M15 zone (50% at 59050), on M5
    await main.watch_setup("BTCUSD", "buy", 59000, 59100, "M15", 58950, 59400, 59600)
    s = main.state["setups"]["BTCUSD"]
    s["created"] = t0
    assert s["hours"] == 6
    # low 59045 in the zone, swept to 59010; a close above the run's last bearish gap (iFVG 59055) leaves 59028-59040
    fake.data["M5"] = [bar(k - 1, *c, P5) for k, c in enumerate([
        (59130, 59135, 59120, 59125), (59125, 59128, 59095, 59098), (59098, 59099, 59045, 59050),
        (59050, 59072, 59048, 59070), (59070, 59075, 59055, 59058), (59058, 59060, 59020, 59025),
        (59025, 59028, 59010, 59015), (59015, 59062, 59014, 59060), (59060, 59140, 59040, 59070)])]
    fake.prices[2] = {"bid": 59065.0, "ask": 59070.0}
    assert await main.check_setup("BTCUSD", s, t0 + 8 * P5) is None  # the gap is done, no retracement yet
    fake.data["M5"].append(bar(8, 59070, 59072, 59032, 59052, P5))  # a wick down to 59032, closed back up
    fake.prices[2] = {"bid": 59052.0, "ask": 59057.0}
    assert await main.check_setup("BTCUSD", s, t0 + 9 * P5 + 5_000) == "entered"
    assert sent[-1] == ("🎯 HYR TANI — BUY BTCUSD\nÇmimi: 59057.00\nSL: 59027.00\nTP1: 59140.00 · TP2: 59400.00 · "
                        "TP3: 59600.00\n(M5: IDM 59045.00 u fshi · iFVG mbi 59055.00 · FVG 59028.00–59040.00 · "
                        "wick 59032.00)"), sent[-1]
    main.state["setups"].clear()

    # 25 Nov, XAUUSD M1 from 18:45 Tirana, the live plan (SELL zone 3520.50-3585.76, 50% at 3553.13, saved before
    # plans had "hours"). The bot sent HYR TANI at 19:35 (reaction high 3541.66) and 19:52 would have been the first
    # high in the user's H1 supply (3550.07): both under the zone's 50%, both the trap. At 20:10 price swept the
    # highs to 3557.77; 20:14 closed under the last bullish gap (iFVG 3552.11) with the FVG 3553.15-3553.77; at
    # 20:22 a candle wicked through it to 3555.08 and closed back inside: the user's own entry, SL beyond the
    # wick, TP1 at the 3545.14 low the retest started from.
    run = [(3507.50, 3509.00, 3501.74, 3506.83), (3506.78, 3507.94, 3505.32, 3507.02), (3507.32, 3507.91, 3503.35, 3506.23),
           (3506.33, 3508.65, 3503.78, 3504.61), (3504.62, 3506.49, 3504.31, 3506.37), (3506.65, 3510.94, 3506.50, 3510.86),
           (3510.77, 3513.77, 3509.33, 3513.77), (3513.73, 3514.59, 3510.84, 3513.94), (3513.67, 3515.31, 3511.48, 3513.62),
           (3513.58, 3520.60, 3513.05, 3520.07), (3520.14, 3526.16, 3517.74, 3524.39), (3524.20, 3524.52, 3517.84, 3521.09),
           (3521.57, 3522.21, 3519.13, 3519.65), (3519.67, 3520.15, 3516.29, 3516.36), (3516.07, 3516.94, 3514.39, 3514.59),
           (3514.92, 3519.09, 3513.02, 3518.56), (3518.57, 3524.00, 3518.35, 3523.90), (3523.80, 3529.03, 3523.26, 3527.30),
           (3527.20, 3527.20, 3524.01, 3525.58), (3525.61, 3526.23, 3522.00, 3524.10), (3523.91, 3534.52, 3523.27, 3533.79),
           (3533.75, 3537.92, 3533.28, 3535.91), (3535.88, 3537.84, 3529.94, 3530.35), (3530.40, 3530.40, 3522.86, 3523.88),
           (3524.23, 3529.58, 3524.18, 3529.58), (3529.59, 3532.41, 3526.96, 3528.17), (3527.87, 3531.16, 3527.73, 3530.64),
           (3530.26, 3530.58, 3527.38, 3527.52), (3527.29, 3530.26, 3526.80, 3529.85), (3529.81, 3530.19, 3527.09, 3528.25),
           (3528.23, 3531.80, 3525.52, 3531.40), (3531.41, 3537.45, 3530.98, 3537.45), (3537.31, 3540.80, 3537.20, 3540.00),
           (3540.02, 3540.44, 3534.32, 3537.80), (3537.69, 3537.82, 3532.98, 3534.67), (3534.73, 3539.01, 3534.48, 3538.35),
           (3538.43, 3538.43, 3533.39, 3535.38), (3535.16, 3535.16, 3526.00, 3527.39), (3527.42, 3529.90, 3526.87, 3527.90),
           (3528.00, 3533.17, 3528.00, 3532.56), (3532.78, 3532.78, 3529.74, 3531.02), (3531.01, 3532.89, 3531.01, 3532.01),
           (3531.92, 3531.97, 3530.17, 3531.36), (3531.57, 3534.25, 3530.67, 3534.12), (3533.93, 3541.26, 3532.75, 3540.23),
           (3540.20, 3541.66, 3535.98, 3536.17), (3535.81, 3538.64, 3535.32, 3536.65), (3536.91, 3536.91, 3531.48, 3532.11),
           (3532.13, 3532.23, 3529.70, 3531.17), (3531.18, 3534.72, 3529.92, 3529.92), (3529.98, 3530.85, 3528.47, 3529.75),
           (3529.94, 3532.89, 3527.82, 3532.87), (3532.89, 3534.73, 3530.31, 3531.91), (3532.15, 3533.91, 3531.24, 3531.80),
           (3531.83, 3532.90, 3526.60, 3527.98), (3527.62, 3530.39, 3526.08, 3529.11), (3529.13, 3532.39, 3527.81, 3530.85),
           (3530.78, 3534.38, 3530.78, 3533.35), (3533.34, 3536.59, 3533.08, 3536.50), (3536.48, 3540.94, 3536.02, 3539.68),
           (3539.61, 3545.64, 3539.61, 3545.36), (3545.57, 3546.50, 3543.35, 3545.03), (3545.13, 3547.93, 3543.76, 3547.02),
           (3547.03, 3550.05, 3546.01, 3550.01), (3550.05, 3550.07, 3547.99, 3549.18), (3549.05, 3549.05, 3545.56, 3546.58),
           (3546.49, 3546.49, 3540.60, 3543.07), (3543.14, 3546.75, 3542.62, 3546.49), (3546.50, 3548.14, 3543.82, 3547.39),
           (3547.38, 3547.43, 3543.16, 3547.12), (3547.09, 3547.36, 3543.66, 3544.12), (3544.13, 3546.24, 3543.53, 3545.18),
           (3545.19, 3545.65, 3541.52, 3541.63), (3541.67, 3542.48, 3538.38, 3538.67), (3538.66, 3539.91, 3537.79, 3537.79),
           (3537.90, 3538.85, 3535.21, 3538.85), (3539.08, 3541.26, 3537.13, 3540.73), (3540.88, 3543.28, 3540.28, 3541.83),
           (3541.66, 3544.71, 3541.66, 3543.49), (3543.47, 3548.64, 3543.38, 3547.90), (3547.91, 3552.29, 3547.37, 3551.97),
           (3551.86, 3551.92, 3545.48, 3550.17), (3550.19, 3551.83, 3548.35, 3551.09), (3551.11, 3551.21, 3548.74, 3550.20),
           (3550.02, 3552.11, 3549.86, 3552.08), (3552.11, 3557.77, 3552.11, 3556.46), (3556.49, 3556.64, 3553.77, 3555.12),
           (3555.14, 3555.34, 3552.20, 3552.75), (3552.81, 3553.15, 3550.77, 3552.30), (3552.40, 3552.51, 3547.45, 3548.71),
           (3548.73, 3552.52, 3548.73, 3551.50), (3551.47, 3551.47, 3547.71, 3550.22), (3550.04, 3551.95, 3549.98, 3551.93),
           (3552.00, 3552.00, 3548.65, 3550.50), (3550.50, 3550.50, 3545.82, 3546.25), (3546.28, 3549.30, 3545.14, 3549.18),
           (3549.19, 3552.13, 3548.27, 3552.08),
           (3552.11, 3555.08, 3551.26, 3553.38)]
    live = {"side": "sell", "zone_low": 3520.50, "zone_high": 3585.76, "confirm_tf": "M5", "sl": 3585.81,
            "tps": [3426.60, 3311.58, 3268.14], "created": t0}
    for upto, bid in ((51, 3529.80), (68, 3546.60), (98, 3553.20)):  # 19:35, 19:52, 20:22 not yet closed
        fake.data["M1"] = [bar(k, *c) for k, c in enumerate(run[:upto])]
        fake.prices[1] = {"bid": bid, "ask": bid + 0.1}
        assert await main.check_setup("XAUUSD", live, t0 + (upto - 1) * P1 + 30_000) is None, upto
    fake.data["M1"] = [bar(k, *c) for k, c in enumerate(run)] + [bar(len(run), 3553.40, 3554.11, 3552.78, 3553.40)]
    fake.prices[1] = {"bid": 3553.40, "ask": 3553.50}
    assert await main.check_setup("XAUUSD", live, t0 + len(run) * P1 + 5_000) == "entered"  # 20:23:05
    assert sent[-1] == ("🎯 HYR TANI — SELL XAUUSD\nÇmimi: 3553.40\nSL: 3555.18\n"
                        "TP1: 3545.14 · TP2: 3426.60 · TP3: 3311.58 · TP4: 3268.14\n(M1: IDM 3552.29 u fshi · "
                        "iFVG nën 3552.11 · FVG 3553.15–3553.77 · wick 3555.08)"), sent[-1]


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
    fake.data["M1"] = [bar(k - 2, *c) for k, c in enumerate(SELL_RUN + [TOUCH, REJECT])]
    fake.prices[1] = {"bid": 3527.1, "ask": 3527.2}
    await main.step_plans(t0 + 14 * P1 + 5_000)  # HYR TANI: the plan leaves the watch list and becomes a logged trade
    assert "XAUUSD" not in main.state["setups"] and plan["status"] == "entered" and plan["entry"] == 3527.1
    assert plan["sl"] == 3530.1 and plan["tps"] == [3522.0, 3485.05, 3311.58]
    start = plan["checked"]
    fake.data["M1"] = [(start, 3526, 3527, 3521.9, 3522.5, 1), (start + P1, 3522.5, 3530, 3522, 3529.5, 1)]
    await main.follow(plan, start + 2 * P1)  # TP1 by the Ask (3521.9 + 0.1 <= 3522), then the stop (3530 + 0.1)
    assert plan["hits"][0] == start and plan["sl_hit"] == start + P1 and plan["status"] == "closed", plan
    assert round(main.r_at(plan, 0), 2) == 1.7 and main.r_at(plan, 1) == -1.0 and main.r_at(plan, 2) == -1.0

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

    await main.log_no_trade("XAUUSD", "sell", 3502.86)
    nt = main.state["journal"][-1]
    fake.data["M1"] = [(nt["checked"], 3510, 3511, 3502.5, 3503, 1)]
    await main.follow(nt, nt["checked"] + P1)
    assert nt["status"] == "done" and nt["dol_hit"] == nt["checked"], nt  # the first candle reached the DOL

    text = main.week_report(main.state["journal"], t0, main.now_ms())
    assert "Analiza: 4 · PLAN 1 · CONFIRMED 2 · NO TRADE 1" in text, text
    assert "PLAN-et: HYR 1 · SL para hyrjes 0" in text, text
    assert "Hyrjet (2): TP1 1/2 · TP2 0/1 · TP3 0/1 · SL para TP1 1 · ende hapur 0" in text, text
    assert "R me dalje te TP1: +0.7R · TP2: -1.0R · TP3: -1.0R" in text, text
    assert "Simboli: XAUUSD 1 · TP1 1/1 · +1.7R | BTCUSD 1 · TP1 0/1 · -1.0R" in text, text
    assert "Lloji: OB 1 · TP1 1/1 · +1.7R | other 1 · TP1 0/1 · -1.0R" in text, text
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
            assert set(tools) == {"get_prices", "get_market_data", "watch_setup", "log_no_trade"}
            assert {n for n, t in tools.items() if t.annotations.read_only_hint} == {"get_prices", "get_market_data"}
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
    asyncio.run(check_plans())
    asyncio.run(check_journal())
    asyncio.run(check_http())
    print("all checks passed")
