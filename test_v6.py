"""v6 checks on real and made-up candles, no network: python test_v6.py"""
import asyncio
import calendar
import csv
import json
from pathlib import Path

import v6

MIN = v6.MIN
REPO = Path(__file__).parent
UTC = lambda h, m: calendar.timegm((2026, 12, 4, h, m, 0)) * 1000  # noqa: E731
A = ("A", dict(side="LONG", zone_low=3708, zone_high=3715, entry=3712, sl=3695, tps=[3745, 3779, 0], invalidation=0,
               name=""))
B = ("B", dict(side="SHORT", zone_low=3779, zone_high=3787, entry=3783, sl=3792, tps=[3745, 3712, 0],
               invalidation=0, name=""))


def real_day():
    rows = csv.DictReader(open(REPO / "fixtures" / "XAUUSD_M1_2026-12-04.csv"))
    return [(int(float(r["t"])), float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]),
             float(r["volume"])) for r in rows]


def m5_of(m1):
    out = {}
    for t, o, h, l, c, v in m1:
        k = t // (5 * MIN) * (5 * MIN)
        p = out.get(k)
        out[k] = (k, o, h, l, c, v) if p is None else (k, p[1], max(p[2], h), min(p[3], l), c, p[5] + v)
    return list(out.values())


async def run(m1, scenarios, start, end, trend=True, every=10_000):
    """The server's 10 s loop over candles: quotes = the last closed M1 close; history = candles opened before now."""
    m5, clock, state, sent = m5_of(m1), [start], {}, []

    async def quote(symbol):
        return 2, [b for b in m1 if b[0] + MIN <= clock[0]][-1][4], None

    async def history(symbol, tf, count, bid, now):
        return [b for b in (m1 if tf == "M1" else m5) if b[0] < now][-count:]

    async def h4_trend(*_):
        return trend

    async def send(text):
        sent.append(text)
        return True

    bid = (await quote("XAUUSD"))[1]
    v6.register(state, "XAUUSD", 2, bid, scenarios, start)
    t = start + every
    while t < end and state["v6"]["watches"]:
        clock[0] = t
        await v6.step(state, t, quote, history, h4_trend, send, lambda: None)
        t += every
    return state, sent


def flat(start, minutes, price, wick=0.3):
    return [(start + i * MIN, price, price + wick, price - wick, price, 100.0) for i in range(minutes)]


async def check_real_day():
    """4 Dec 2026: legacy_v0 tracks touch / TP1-first / invalidation and NEVER emits HYR TANI (0.5R removed)."""
    m1 = real_day()
    state, sent = await run(m1, [A, B], UTC(15, 11), UTC(21, 59))
    assert len(sent) == 4, sent
    assert "ZONA U PREK 3708.00–3715.00" in sent[0] and "Skenari A" in sent[0] and "10:23 NY" in sent[0], sent[0]
    assert "legacy_v0" in sent[0] and "nuk lëshon REAL CONFIRMATION" in sent[0], sent[0]
    assert not any("HYR TANI" in x or "REAL CONFIRMATION — ENTER NOW" in x for x in sent), sent
    assert "TP1 3745.00 pa sinjal hyrjeje" in sent[1], sent[1]
    assert "Skenari B" in sent[2] and "ZONA U PREK" in sent[2] and "14:09 NY" in sent[2], sent[2]
    assert "U ANULUA" in sent[3] and "16:37 NY" in sent[3], sent[3]
    assert not state["v6"]["watches"]
    # Regardless of H4 trend flag, legacy_v0 NEVER emits HYR TANI or against_trend!
    _, sent = await run(m1, [A], UTC(15, 11), UTC(17, 0), trend=False)
    assert len(sent) == 2 and "ZONA U PREK" in sent[0] and "TP1 3745.00 pa sinjal hyrjeje" in sent[1], sent
    assert not any("HYR TANI" in x or "against_trend" in x for x in sent), sent


async def check_time_windows():
    t0 = UTC(0, 0)
    not_before = "2026-12-03T19:05:00-05:00"
    not_after = "2026-12-03T19:12:00-05:00"
    # Price is already inside the zone at registration, but the explicit session gate prevents an early touch.
    m1 = flat(t0, 20, 3712)
    constrained = ("A", dict(A[1], not_before=not_before, not_after=not_after, require_mss=True,
                              required_sweep=3700.0))
    state, sent = await run(m1, [constrained], t0 + MIN, t0 + 4 * MIN, every=30_000)
    assert not sent and state["v6"]["watches"]["XAUUSD"]["scenarios"][0]["status"] == "waiting", sent
    state, sent = await run(m1, [constrained], t0 + MIN, t0 + 13 * MIN, every=30_000)
    assert sent[0].startswith("🟡") and "19:05 NY" in sent[0]
    assert sent[-1].endswith("19:12 NY"), sent[-1]
    # A generic +0.5R M1 close NEVER triggers HYR TANI on legacy_v0.
    touch_and_trigger = flat(t0, 10, 3740) + flat(t0 + 10 * MIN, 1, 3712) + [
        (t0 + 11 * MIN, 3722, 3726, 3721, 3725, 100)] + flat(t0 + 12 * MIN, 2, 3725)
    state, sent = await run(touch_and_trigger,
                            [("A", dict(A[1], require_mss=True, required_sweep=3700.0, required_ifvg_level=3730.0))],
                            t0 + 2 * MIN, t0 + 14 * MIN)
    assert len(sent) == 1 and "ZONA U PREK" in sent[0] and "legacy_v0" in sent[0], sent
    sc = state["v6"]["watches"]["XAUUSD"]["scenarios"][0]
    assert sc["status"] == "touched" and sc["trigger"] is None and sc["non_executable"] is True, sc
    try:
        v6.register({}, "XAUUSD", 2, 3712, [("A", dict(A[1], not_before="2026-12-04T07:00:00"))], t0)
        raise AssertionError("timezone-free entry window was accepted")
    except ValueError as e:
        assert "UTC offset" in str(e)


async def check_endings():
    t0 = UTC(0, 0)
    # never touched -> expired after 24 h
    state, sent = await run(flat(t0, 25 * 60, 3750), [A], t0 + 2 * MIN, t0 + 25 * 60 * MIN, every=60_000)
    assert sent == [sent[0]] and "skenari u mbyll pa konfirmim" in sent[0], sent
    # touched, then flat inside the zone for 4 h -> NO silent 3h momentum expiry override!
    m1 = flat(t0, 10, 3740) + flat(t0 + 10 * MIN, 240, 3712)
    _, sent = await run(m1, [A], t0 + 2 * MIN, t0 + 250 * MIN, every=60_000)
    assert len(sent) == 1 and "ZONA U PREK" in sent[0], sent
    # touched, then a spike to TP1 -> TP1 first, no entry
    spike = [(t0 + 20 * MIN, 3712, 3746, 3711, 3720, 100.0)]
    m1 = flat(t0, 10, 3740) + flat(t0 + 10 * MIN, 10, 3712) + spike + flat(t0 + 21 * MIN, 10, 3720)
    _, sent = await run(m1, [A], t0 + 2 * MIN, t0 + 30 * MIN)
    assert len(sent) == 2 and "arriti TP1 3745.00 pa sinjal hyrjeje" in sent[1], sent
    # an M5 close beyond the invalidation before any entry -> ANULUA
    inv = ("A", dict(A[1], invalidation=3700))
    m1 = flat(t0, 10, 3740) + flat(t0 + 10 * MIN, 5, 3712) + flat(t0 + 15 * MIN, 10, 3699, wick=0.2)
    _, sent = await run(m1, [inv], t0 + 2 * MIN, t0 + 25 * MIN)
    assert len(sent) == 2 and "U ANULUA" in sent[1] and "3699.00" in sent[1], sent


async def check_rules_and_state():
    state = {}
    for change, msg in ((dict(sl=3713), "SL < entry"), (dict(sl=3709, entry=3711), "SL must be beyond the zone"),
                        (dict(side="UP"), "LONG or SHORT"), (dict(tps=[3700, 0, 0]), "SL < entry < TP1"),
                        (dict(zone_low=3716), "zone_low < zone_high")):
        try:
            v6.register(state, "XAUUSD", 2, 3730.0, [("A", dict(A[1], **change))], 0)
            raise AssertionError(f"{change} was accepted")
        except ValueError as e:
            assert msg in str(e), (change, str(e))
    try:
        v6.register(state, "XAUUSD", 2, 3690.0, [A], 0)
        raise AssertionError("a Bid beyond the invalidation was accepted")
    except ValueError as e:
        assert "already beyond the invalidation" in str(e)
    text = v6.register(state, "XAUUSD", 2, 3730.0, [A, B], 0)
    assert "legacy_v0 NON-EXECUTABLE" in text and "0.5R trigger & H4-only auth removed" in text, text
    assert "HYR TANI" not in text, text
    # the JSON state survives a restart; junk from older versions is dropped
    root = json.loads(json.dumps(state))
    root["v6"]["history"] = [1]
    box = v6.ensure_state(root)
    assert list(box) == ["watches", "sent"] and len(box["watches"]["XAUUSD"]["scenarios"]) == 2
    # a message is sent once even if the step runs again on the same event
    m1 = flat(UTC(0, 0), 10, 3740) + flat(UTC(0, 10), 3, 3712)
    sent = []

    async def send(x):
        sent.append(x)
        return True

    async def quote(_):
        return 2, 3712.0, None

    async def history(symbol, tf, count, bid, now):
        return [b for b in (m1 if tf == "M1" else m5_of(m1)) if b[0] < now][-count:]

    async def trend(*_):
        return True

    st = {}
    v6.register(st, "XAUUSD", 2, 3740.0, [A], UTC(0, 1))
    for now in (UTC(0, 12), UTC(0, 12) + 10_000):
        await v6.step(st, now, quote, history, trend, send, lambda: None)
    assert len(sent) == 1 and "ZONA U PREK" in sent[0], sent


async def main():
    await check_real_day()
    await check_time_windows()
    await check_endings()
    await check_rules_and_state()
    print("v6 checks passed")


if __name__ == "__main__":
    asyncio.run(main())
