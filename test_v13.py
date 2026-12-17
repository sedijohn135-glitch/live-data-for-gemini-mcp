"""V13 Zero Float checks on real and made-up candles, no network: python test_v13.py"""
import asyncio
import json

import v13
from test_v6 import UTC, real_day

MIN = v13.MIN
T0 = UTC(10, 0)
REG = T0 + 3 * MIN + 30_000  # registered in minute 3
SHORT = dict(side="SHORT", kurthi_extreme=4207.5, entry_zone_low=4200, entry_zone_high=4205, sl=4212,
             tps=[4185, 4170, 4150], invalidation=4207.5, bsl_levels=[4209.5, 4215, 4195, 4209.5], ssl_levels=[4180])
FLAT = [(4190, 4191, 4189, 4190)] * 5                                 # 0-4
RISE = [(4190, 4198, 4189.5, 4197), (4197, 4201.2, 4196.8, 4199)]  # 5, 6: the wick into the zone 4200-4205
WIN = [(4199, 4199.5, 4192, 4193), (4193, 4193.5, 4184.5, 4186), (4186, 4187, 4175, 4176),
       (4176, 4177, 4169, 4171), (4171, 4172, 4155, 4156), (4156, 4157, 4149, 4150), (4150, 4151, 4149, 4150)]
# the 4 Dec 2026 zone 3708-3715 as a Zero Float LONG; its SELL mirror around 7500
LONG = dict(side="LONG", kurthi_extreme=3706, entry_zone_low=3708, entry_zone_high=3715, sl=3700,
            tps=[3745, 3779, 3790], invalidation=3706, bsl_levels=[3760], ssl_levels=[3702.4, 3698, 3720])
MIRROR = dict(side="SHORT", kurthi_extreme=3794, entry_zone_low=3785, entry_zone_high=3792, sl=3800,
              tps=[3755, 3721, 3710], invalidation=3794, bsl_levels=[3797.6, 3802, 3780], ssl_levels=[3740])


def candles(rows):
    return [(T0 + i * MIN, o, h, l, c, 100.0) for i, (o, h, l, c) in enumerate(rows)]


def flipped(rows, c=7500):
    """The same day upside down: a SELL that is the BUY's mirror image."""
    return [(t, c - o, c - l, c - h, c - x, v) for t, o, h, l, x, v in rows]


async def run(m1, setup, start, end, every=10_000):
    """The server's 10 s loop: quote = the last closed M1 close; history = the candles opened before now, the forming
    one last (its whole range, as a wick seen while it forms). -> state, [(sent at, text)]."""
    clock, state, sent = [start], {}, []

    async def quote(symbol):
        return 2, [b for b in m1 if b[0] + MIN <= clock[0]][-1][4], None

    async def history(symbol, tf, count, bid, now):
        assert tf == "M1"
        return [b for b in m1 if b[0] < now][-count:]

    async def send(text):
        sent.append((clock[0], text))
        return True

    v13.register(state, "XAUUSD", 2, (await quote("XAUUSD"))[1], start, **setup)
    t = start + every
    while t < end and (state["v13"]["setups"] or state["v13"]["outbox"]):
        clock[0] = t
        await v13.step(state, t, quote, history, send, lambda: None)
        t += every
    return state, sent


async def check_real_day():
    """4 Dec 2026: the first wick into 3708-3715 at 10:23 NY fires at once; then TP1, TP2, TP3."""
    state, sent = await run(real_day(), LONG, UTC(15, 11) + 30_000, UTC(21, 59))
    texts = [x for _, x in sent]
    assert len(texts) == 5 and not state["v13"]["setups"], texts
    assert "Zero Float u regjistrua" in texts[0] and "Invalidimi: M5 mbyllet nën 3706.00" in texts[0], texts[0]
    assert "⚠️ PRE-CHECK: SSL e papastruar nën hyrjen 3715.00: 3702.40, 3698.00 (përtej SL-së)" in texts[0], texts[0]
    assert texts[1].startswith("🟢 V13 · XAUUSD BUY · ZONA U PREK → HYR TANI\nZero Float: BUY @ 3715.00 (prekja e "
                               "parë e zonës 3708.00–3715.00) · 16:23 Tiranë / 10:23 NY"), texts[1]
    assert sent[1][0] < UTC(15, 24), "HYR TANI goes while the touch candle still forms"
    assert "SL 3700.00 (15.00 pikë, nën kurthin 3706.00)" in texts[1], texts[1]
    assert "TP1 3745.00 (1:2.0) · TP2 3779.00 (1:4.3) · TP3 3790.00 (1:5.0)" in texts[1], texts[1]
    assert "Hyr vetëm nëse çmimi nuk ka kaluar 3718.75" in texts[1], texts[1]
    assert "TP1 U ARRIT" in texts[2] and "11:02 NY" in texts[2] and "SL-në në BE (3715.00)" in texts[2], texts[2]
    assert "TP2 U ARRIT" in texts[3] and "14:09 NY" in texts[3], texts[3]
    assert "TP3 U ARRIT" in texts[4] and "Rezultati i trade-it: +3.76R" in texts[4], texts[4]
    # the SELL mirror: the same events at the same times, at the mirrored prices
    _, mirror = await run(flipped(real_day(), 7500), MIRROR, UTC(15, 11) + 30_000, UTC(21, 59))
    assert [(t, x.splitlines()[0].replace("SELL", "BUY")) for t, x in mirror] == \
        [(t, x.splitlines()[0]) for t, x in sent], mirror
    assert "SELL @ 3785.00" in mirror[1][1] and "mbi kurthin 3794.00" in mirror[1][1], mirror[1][1]
    assert "BSL e papastruar mbi hyrjen 3785.00: 3797.60, 3802.00 (përtej SL-së)" in mirror[1][1], mirror[1][1]
    assert "Rezultati i trade-it: +3.76R" in mirror[4][1]


async def check_touch():
    """FIRE on the first wick, before its candle closes; the registration minute counts only by the live Bid."""
    early = FLAT[:3] + [(4190, 4202, 4189, 4190)] + FLAT[4:]  # minute 3 wicked into the zone, before the registration
    _, sent = await run(candles(early + RISE + WIN), SHORT, REG, T0 + 30 * MIN)
    assert "HYR TANI" in sent[1][1] and "· 11:06 Tiranë / 05:06 NY" in sent[1][1], sent[1][1]
    assert T0 + 6 * MIN < sent[1][0] < T0 + 7 * MIN, "fired inside the touch minute, no close awaited"
    # the Bid already inside the zone when registering: HYR TANI at the first look
    state, sent = {}, []

    async def quote(_):
        return 2, 4202.0, 4202.3

    async def history(symbol, tf, count, bid, now):
        return [b for b in candles(FLAT) if b[0] < now][-count:]

    async def send(x):
        sent.append(x)
        return True

    v13.register(state, "XAUUSD", 2, 4202.0, REG, **SHORT)
    await v13.step(state, REG + 10_000, quote, history, send, lambda: None)
    st = state["v13"]["setups"][0]
    assert "HYR TANI" in sent[1] and "Tani: Bid 4202.00 · Ask 4202.30" in sent[1], sent
    assert st["status"] == "open" and st["entry"]["t"] == T0 + 4 * MIN, st  # the trade from the next minute
    # never touched: ANULUA after 3 h
    state, sent = await run(candles([(4190, 4191, 4189, 4190)] * 200), SHORT, REG, T0 + 200 * MIN, every=60_000)
    assert len(sent) == 2 and sent[1][1].startswith("⚪ V13 · XAUUSD SELL · ANULUA\nZona 4200.00–4205.00 nuk u "
                                                    "prek brenda 3 orëve · 14:03 Tiranë / 08:03 NY"), sent
    assert not state["v13"]["setups"]


async def check_trade():
    """STAGE 2 once; INVALIDATION only on an M5 close; the stop before STAGE 2; no TP inside the touch candle."""
    run_ = lambda tail, setup=SHORT: run(candles(FLAT + RISE + tail), setup, REG, T0 + 40 * MIN)  # noqa: E731
    inv = [(4199, 4208.5, 4198, 4206),       # 7: wick beyond the zone, under the SL
           (4206, 4209, 4205, 4208.0),       # 8: an M1 close beyond 4207.50 inside the M5 candle: nothing
           (4208, 4208.6, 4207.0, 4208.2),   # 9: the M5 candle 10:05-10:10 closes 4208.20
           (4208, 4209, 4207, 4208)]
    _, sent = await run_(inv)
    texts = [x for _, x in sent]
    assert len(texts) == 4 and "STAGE 2 SWEEP" in texts[2] and "INVALIDATION" in texts[3], texts
    assert "Çmimi shkoi te 4208.50, mbi zonën 4200.00–4205.00 · 11:07 Tiranë" in texts[2], texts[2]
    assert "ende e papastruar: 4209.50, 4215.00 (përtej SL-së)" in texts[2] and "DD −0.71R" in texts[2], texts[2]
    assert "M5 u mbyll 4208.20 mbi 4207.50 · 11:10 Tiranë" in texts[3] and "-0.68R" in texts[3], texts[3]
    # the M5 candle closes back under the invalidation: the trade holds, STAGE 2 only once, then TP1
    hold = inv[:2] + [(4208, 4209.8, 4203.5, 4204), (4204, 4205, 4195, 4196)] + WIN[1:]
    _, sent = await run_(hold)
    texts = [x for _, x in sent]
    assert [x.splitlines()[0].split(" · ")[-1] for x in texts] == \
        ["Zero Float u regjistrua", "ZONA U PREK → HYR TANI", "STAGE 2 SWEEP", "TP1 U ARRIT", "TP2 U ARRIT",
         "TP3 U ARRIT"], texts
    # one candle beyond the SL: SL, no STAGE 2
    _, sent = await run_([(4199, 4212.5, 4198, 4211), (4211, 4212, 4209, 4210)])
    assert len(sent) == 3 and sent[2][1].startswith("🛑 V13 · XAUUSD SELL · SL U PREK\nSL 4212.00 · −1R"), sent
    # LONG: the touch candle opened near TP1 (4216 > 4215 came before the wick to 4199): no TP1 in it
    long = dict(side="LONG", kurthi_extreme=4192.5, entry_zone_low=4195, entry_zone_high=4200, sl=4188,
                tps=[4215, 4230, 0], invalidation=4192.5, bsl_levels=[], ssl_levels=[])
    rows = [(4210, 4211, 4209, 4210)] * 5 + [(4214, 4216, 4199, 4201)] + [(4201, 4202, 4200.5, 4201)] * 5
    _, sent = await run(candles(rows), long, REG, T0 + 11 * MIN)
    assert len(sent) == 2 and "HYR TANI" in sent[1][1], sent
    assert "✓ PRE-CHECK: asnjë SSL e listuar nën hyrjen 4200.00" in sent[1][1], sent[1][1]


def check_register_and_state():
    for change, msg in ((dict(side="UP"), "LONG or SHORT"), (dict(entry_zone_low=4206), "entry_zone_low < entry_zone_high"),
                        (dict(sl=4203), "SHORT needs sl > entry_zone_high"), (dict(tps=[4201, 0, 0]), "> tp1"),
                        (dict(sl=4207), "the SL must be above the kurthi extreme 4207.50"),
                        (dict(invalidation=4203), "at or above the zone's far edge 4205.00"),
                        (dict(LONG, sl=3709), "LONG needs sl < entry_zone_low")):
        try:
            v13.register({}, "XAUUSD", 2, 4190.0, REG, **dict(SHORT, **change))
            raise AssertionError(f"{change} was accepted")
        except ValueError as e:
            assert msg in str(e), (change, str(e))
    try:
        v13.register({}, "XAUUSD", 2, 4206.0, REG, **SHORT)
        raise AssertionError("a Bid above the zone was accepted")
    except ValueError as e:
        assert "Bid 4206.00 is already above the zone (4205.00)" in str(e), str(e)
    state = {}
    text = v13.register(state, "XAUUSD", 2, 4190.0, REG, **SHORT)
    assert text.startswith("XAUUSD SELL Zero Float zone 4200.00-4205.00, kurthi 4207.50, SL 4212.00, TP1 4185.00, "
                           "TP2 4170.00, TP3 4150.00, invalidation an M5 close above 4207.50: waiting, HYR TANI at "
                           "the first touch of 4200.00 until 04.12 14:03"), text
    assert "PRE-CHECK WARNING: unswept BSL above the entry: 4209.50, 4215.00." in text, text  # 4195 is below it
    text = v13.register(state, "XAUUSD", 2, 4190.0, REG + MIN, **dict(SHORT, bsl_levels=[]))
    assert "WARNING" not in text and "replaces 1 earlier XAUUSD V13 setup" in text, text
    box = state["v13"]
    assert len(box["setups"]) == 1 and len(box["outbox"]) == 1 \
        and "✓ PRE-CHECK: asnjë BSL e listuar mbi hyrjen 4200.00" in box["outbox"][0][1]
    assert all("4209.50, 4215.00" not in item[1] for item in box["outbox"]), box["outbox"]
    # the JSON state survives a restart; junk is dropped
    root = json.loads(json.dumps(state))
    root["v13"]["junk"], root["v13"]["setups"][0:0] = 1, [{"status": "won"}]
    box = v13.old.ensure_state(root, "v13")
    assert list(box) == ["setups", "outbox"] and len(box["setups"]) == 1 and len(box["outbox"]) == 1


async def check_shared_helpers():
    """old.py's helpers, with which V13 and the factory follow a trade: BE after TP1, the stop at TP1 after TP2, a
    late Telegram message (the removed Old Sniper bot's checks used to cover them)."""
    old = v13.old
    for bars, end, r in (([(104, 106.5, 103, 106), (106, 106.2, 103.9, 104)], "be", "+0.17R"),
                         ([(104, 110.5, 103, 110), (110, 110.2, 105.9, 106)], "locked", "+0.83R")):
        st = {"side": "BUY", "digits": 2, "tps": [106, 110, 115], "hit": 0, "status": "open", "stop": 100,
              "entry": {"px": 104, "sl": 100}}
        events = [ev for i, b in enumerate(bars) for ev in old.trade_bar(st, (i * MIN, *b), 1)]
        assert events[-1] == end == st["status"], (events, st)
        text = old.trade_text(st, end, "V13", "now")
        assert f"{r} (1/3 te çdo TP)" in text, text
    sent, box = [], {"outbox": [[0, "msg"]]}

    async def send(text):
        sent.append(text)
        return True
    await old.flush(box, 3 * MIN, send, lambda: None)
    assert sent == ["⚠️ I VONUAR 3 min (Telegram nuk e mori në kohë)\nmsg"] and not box["outbox"], sent


async def main():
    await check_real_day()
    await check_touch()
    await check_trade()
    check_register_and_state()
    await check_shared_helpers()
    print("v13 checks passed")


if __name__ == "__main__":
    asyncio.run(main())
