"""Old Sniper confirmation checks on real and made-up candles, no network: python test_old.py"""
import asyncio
import json

import old
from test_v6 import UTC, real_day

MIN = old.MIN
T0 = UTC(0, 0)
BUY = dict(bias="buy", zone_low=3708, zone_high=3715, entry_timeframe="M15", stop_loss=3695, tps=[3745, 3779, 3790],
           strategy="Impulse & Mitigation + Liquidity Sweep", confidence=8)
SYN = dict(bias="buy", zone_low=100, zone_high=101.5, entry_timeframe="M1", stop_loss=99, tps=[106, 110, 115])


def agg(m1, p):
    out = {}
    for t, o, h, l, c, v in m1:
        k = t // (p * MIN) * (p * MIN)
        q = out.get(k)
        out[k] = (k, o, h, l, c, v) if q is None else (k, q[1], max(q[2], h), min(q[3], l), c, q[5] + v)
    return list(out.values())


async def run(m1, setup, start, end, trend=True, every=10_000, send_ok=lambda t: True):
    """The server's 10 s loop: quote = the last closed M1 close; history = the candles opened before now."""
    tfs, clock, state, sent = {"M1": m1, "M5": agg(m1, 5), "M15": agg(m1, 15)}, [start], {}, []

    async def quote(symbol):
        return 2, [b for b in m1 if b[0] + MIN <= clock[0]][-1][4], None

    async def history(symbol, tf, count, bid, now):
        return [b for b in tfs[tf] if b[0] < now][-count:]

    async def h4_trend(*_):
        return trend

    async def send(text):
        if send_ok(clock[0]):
            sent.append(text)
            return True
        return False

    old.register(state, "XAUUSD", 2, (await quote("XAUUSD"))[1], start, **setup)
    t = start + every
    while t < end and (state["old"]["setups"] or state["old"]["outbox"]):
        clock[0] = t
        await old.step(state, t, quote, history, h4_trend, send, lambda: None)
        t += every
    return state, sent


def candles(rows, t0=T0):
    return [(t0 + i * MIN, o, h, l, c, 100.0) for i, (o, h, l, c) in enumerate(rows)]


def path(start, *closes):
    """Candles from one close to the next, 0.1 of wick each side."""
    out = []
    for c in closes:
        out.append((start, max(start, c) + 0.1, min(start, c) - 0.1, c))
        start = c
    return out


def context():
    """30 minutes falling from 110 to 103, a swing high every 6 candles (the last one 104.35), no swing low."""
    out = []
    for i in range(30):
        mid = 110 - i * 0.25 + (0.6 if i % 6 == 3 else 0)
        out.append((mid + 0.1, mid + 0.5, mid - 0.5, mid - 0.1))
    return out


TOUCH = [(102.6, 102.8, 101.3, 101.5),  # 30: into the zone 100-101.5
         (101.5, 101.7, 100.6, 100.8)]  # 31: the extreme
REVERSAL = [(100.8, 101.4, 100.7, 101.3),  # 32
            (101.3, 104.0, 101.2, 103.8),  # 33: displacement
            (103.8, 105.0, 103.6, 104.8)]  # 34: closes above 104.35 with the FVG 101.4-103.6 -> HYR TANI at 104.80


def flipped(rows, c=7500):
    """The same day upside down: a SELL that is the BUY's mirror image."""
    return [(t, c - o, c - l, c - h, c - x, v) for t, o, h, l, x, v in rows]


async def check_real_day():
    """4 Dec 2026: the zone 3708-3715 touched 10:23 NY, CHOCH on M5 with an FVG, then TP1, TP2, TP3."""
    state, sent = await run(real_day(), BUY, UTC(15, 11), UTC(21, 59))
    assert len(sent) == 6, sent
    assert "setup-i u regjistrua" in sent[0] and "Zona 3708.00–3715.00 (M15) · SL 3695.00" in sent[0], sent[0]
    assert "ZONA U PREK" in sent[1] and "u prek te 3714.33 · 16:23 Tiranë / 10:23 NY" in sent[1], sent[1]
    assert "HYR TANI" in sent[2] and "BUY @ 3729.32 (market) · 16:40 Tiranë / 10:40 NY" in sent[2], sent[2]
    assert "SL 3710.28 (19.04 pikë, nën ekstremin e reagimit 3712.19)" in sent[2], sent[2]
    assert "TP1 3745.00 (1:0.8) · TP2 3779.00 (1:2.6) · TP3 3790.00 (1:3.2)" in sent[2], sent[2]
    assert "u mbyll 3729.32 mbi 3728.94" in sent[2] and "FVG 3718.21–3725.31" in sent[2], sent[2]
    assert "✓ sweep: 3712.19 mori likuiditetin nën 3717.48" in sent[2], sent[2]
    assert "Hyr vetëm nëse çmimi nuk ka kaluar 3734.08" in sent[2], sent[2]
    assert "TP1 U ARRIT" in sent[3] and "çoje SL-në në BE (3729.32)" in sent[3], sent[3]
    assert "TP2 U ARRIT" in sent[4] and "20:09 Tiranë / 14:09 NY" in sent[4], sent[4]
    assert "TP3 U ARRIT" in sent[5] and "Rezultati i trade-it: +2.21R" in sent[5], sent[5]
    assert not state["old"]["setups"]
    # the SELL mirror of the same day: the same events at the same times, at the mirrored prices
    sell = dict(BUY, bias="sell", zone_low=3785, zone_high=3792, stop_loss=3805, tps=[3755, 3721, 3710])
    _, mirror = await run(flipped(real_day()), sell, UTC(15, 11), UTC(21, 59))
    assert [m.splitlines()[0].replace("SELL", "BUY") for m in mirror] == [m.splitlines()[0] for m in sent], mirror
    assert "SELL @ 3770.68 (market)" in mirror[2] and "SL 3789.72 (19.04 pikë, mbi" in mirror[2], mirror[2]
    assert "mori likuiditetin mbi 3782.52" in mirror[2] and "Rezultati i trade-it: +2.21R" in mirror[5]
    # against the H4 trend the sweep is required too: this day had one, so the entry still comes, with the warning
    _, sent = await run(real_day(), BUY, UTC(15, 11), UTC(17, 0), trend=False)
    assert "HYR TANI" in sent[2] and "⚠️ trendi H4: KUNDËR" in sent[2], sent


def check_confirm_rules():
    bars = candles(context() + TOUCH + REVERSAL)
    go = lambda rows, strict=False: old.confirm(candles(rows), T0 + 30 * MIN, MIN, 100, 99, 106, strict)  # noqa: E731
    r = go(context() + TOUCH + REVERSAL)
    assert r["event"] == "confirmed" and r["n"] == 34 and r["k"] == 31 and r["level"] == 104.35, r
    assert r["fvg"] == (101.4, 103.6) and not r["swept"], r
    # against the H4 trend: no swing low was swept (the context only falls), so no confirmation
    assert go(context() + TOUCH + REVERSAL, strict=True)["event"] is None
    # no gap in the leg: a close above the level is not enough
    slow = path(100.8, 101.6, 102.4, 103.2, 104.0, 104.6)
    assert go(context() + TOUCH + slow)["event"] is None
    # the candle that makes a new extreme cannot confirm, even with a close above the level
    assert go(context() + TOUCH + [(100.8, 104.7, 100.5, 104.6)])["event"] is None
    # failures: the SL touched, a close beyond the zone, TP1 before the confirmation
    assert go(context() + TOUCH + [(100.8, 101.0, 98.9, 100.5)])["event"] == "cancelled"
    assert go(context() + TOUCH + [(100.8, 101.0, 99.5, 99.8)])["event"] == "broken"
    assert go(context() + TOUCH + [(100.8, 106.2, 100.7, 103.0)])["event"] == "tp1_first"
    assert bars[34][4] == 104.8


async def check_trade_outcomes():
    rows = context() + TOUCH + REVERSAL
    start, end = T0 + 29 * MIN + 30_000, T0 + 60 * MIN
    for tail, last, word in ((path(104.8, 106.5, 108, 110.5, 112, 114, 115.5), "TP3 U ARRIT", "+1.25R"),
                             (path(104.8, 103, 101, 100), "SL U PREK", "−1R"),
                             (path(104.8, 105.5, 106.5, 105.5, 104.5), "BE U PREK", "+0.09R"),
                             (path(104.8, 106.5, 108, 110.5, 108, 106.5, 105.8), "SL TE TP1 U PREK", "+0.57R")):
        state, sent = await run(candles(rows + tail), SYN, start, end)
        assert "ZONA U PREK" in sent[1] and "u prek te 101.30" in sent[1], sent
        assert "HYR TANI" in sent[2] and "BUY @ 104.80" in sent[2] and "SL 100.36" in sent[2], sent[2]
        assert last in sent[-1] and word in sent[-1], (last, sent[-1])
        assert not state["old"]["setups"]
    # the last TP pays under 1:2 from the confirmation close: the setup fails, no entry
    _, sent = await run(candles(rows + path(104.8, 105.5)), dict(SYN, tps=[106, 107, 108]), start, end)
    assert len(sent) == 3 and "SETUP-I DËSHTOI (hyrje e vonë)" in sent[2] and "1:0.7 (< 1:2)" in sent[2], sent


async def check_failures():
    start = T0 + 29 * MIN + 30_000
    for tail, word in (([(100.8, 101.0, 98.7, 99.5)], "Çmimi preku SL-në 99.00 para konfirmimit"),
                       ([(100.8, 101.0, 99.5, 99.8)], "Zona u thye: qiri M1 u mbyll 99.80 nën 100.00"),
                       ([(100.8, 106.2, 100.7, 103.0)], "Çmimi arriti TP1 106.00 para konfirmimit"),
                       ([(101.0, 101.3, 100.8, 101.0)] * 60, "Konfirmimi nuk erdhi brenda 48 qirinj M1 (~48 min)")):
        state, sent = await run(candles(context() + TOUCH + tail), SYN, start, T0 + 120 * MIN)
        assert len(sent) == 3 and "ZONA U PREK" in sent[1] and word in sent[2], (word, sent)
        assert not state["old"]["setups"]
    # never touched: expired after 24 h
    flat = [(110, 110.3, 109.7, 110)] * (25 * 60)
    _, sent = await run(candles(flat), SYN, T0 + 2 * MIN, T0 + 25 * 60 * MIN, every=60_000)
    assert len(sent) == 2 and "nuk u prek brenda 24 orëve" in sent[1], sent


async def check_register_and_state():
    state = {}
    for change, msg in ((dict(stop_loss=100.5), "stop_loss < entry_zone_low"), (dict(bias="up"), "buy or sell"),
                        (dict(entry_timeframe="H2"), "one of H4, H1"), (dict(tps=[101, 0, 0]), "< tp1"),
                        (dict(zone_low=102), "0 < entry_zone_low < entry_zone_high"),
                        (dict(bias="sell"), "stop_loss > entry_zone_high")):
        try:
            old.register(state, "XAUUSD", 2, 103.0, T0, **dict(SYN, **change))
            raise AssertionError(f"{change} was accepted")
        except ValueError as e:
            assert msg in str(e), (change, str(e))
    try:
        old.register(state, "XAUUSD", 2, 99.5, T0, **SYN)
        raise AssertionError("a Bid below the zone was accepted")
    except ValueError as e:
        assert "already below the zone (100.00)" in str(e), str(e)
    text = old.register(state, "XAUUSD", 2, 103.0, T0, **SYN)
    assert text.startswith("XAUUSD BUY zone 100.00-101.50 (M1, confirmation on M1), SL 99.00, TP1 106.00"), text
    text = old.register(state, "XAUUSD", 2, 103.0, T0 + MIN, **dict(SYN, bias="Long", entry_timeframe="h1"))
    assert "confirmation on M15" in text and "replaces 1 earlier XAUUSD setup" in text, text
    box = state["old"]
    assert len(box["setups"]) == 1 and len(box["outbox"]) == 2 and "Zëvendëson 1 setup" in box["outbox"][1][1]
    # the JSON state survives a restart; junk is dropped
    root = json.loads(json.dumps(state))
    root["old"]["junk"], root["old"]["setups"][0:0] = 1, [{"status": "won"}]
    box = old.ensure_state(root)
    assert list(box) == ["setups", "outbox"] and len(box["setups"]) == 1 and len(box["outbox"]) == 2
    # Telegram down: the message waits and goes later, marked late
    down_until = T0 + 29 * MIN + 30_000 + 3 * MIN
    _, sent = await run(candles(context() + TOUCH), SYN, T0 + 29 * MIN + 30_000, T0 + 40 * MIN,
                        send_ok=lambda t: t >= down_until)
    assert sent[0].startswith("⚠️ I VONUAR 3 min") and "setup-i u regjistrua" in sent[0], sent[0]
    assert "ZONA U PREK" in sent[1] and "I VONUAR" not in sent[1], sent[1]  # 1.5 min late: under the 2 min mark


async def main():
    await check_real_day()
    check_confirm_rules()
    await check_trade_outcomes()
    await check_failures()
    await check_register_and_state()
    print("old sniper checks passed")


if __name__ == "__main__":
    asyncio.run(main())
