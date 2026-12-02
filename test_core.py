"""Runnable check of core/ (CLAUDE_CODE_TASK_sniper_context.md §5): python test_core.py
Unit tests on small synthetic candles, then the regression on the real XAUUSD candles in fixtures/."""
import csv
from datetime import datetime
from pathlib import Path

import core

DAY = datetime(2026, 12, 2)
FIXTURES = Path(__file__).parent / "fixtures"


def candles(rows, minutes=5, start=DAY):
    """(open, high, low, close) rows -> candles every `minutes`, from `start` (MT5 time)."""
    t0 = core.ny_ms(start)
    return [(t0 + i * minutes * core.MIN, o, h, l, c, 1) for i, (o, h, l, c) in enumerate(rows)]


def load(tf):
    """A fixture CSV (MT5 open times MM-DD HH:MM, year 2026) -> candles."""
    with open(FIXTURES / f"XAUUSD_{tf}.csv") as f:
        return [(core.ny_ms(datetime.strptime("2026-" + r["time"], "%Y-%m-%d %H:%M")), float(r["open"]),
                 float(r["high"]), float(r["low"]), float(r["close"]), int(r["volume"])) for r in csv.DictReader(f)]


def check_fvg():
    base = [(9, 10, 8, 9.5), (9.5, 14, 9.4, 13.8), (13.8, 15, 12, 14.5)]  # bull FVG 10-12
    g = core.fvgs(candles(base), 3)
    assert [(x["side"], x["lo"], x["hi"], x["status"], x["part"]) for x in g] == [(1, 10, 12, "unfilled", (10, 12))]
    part = candles(base + [(14.5, 14.6, 11, 13)])  # a wick to 11: 10-11 left
    assert core.fvgs(part, 4)[0]["status"] == "partial" and core.fvgs(part, 4)[0]["part"] == (10, 11)
    assert core.fvgs(part, 3)[0]["part"] == (10, 11)  # a forming candle fills too
    filled = candles(base + [(14.5, 14.6, 11, 13), (13, 13.1, 9.9, 10.5)])  # wick through, close inside
    assert (core.fvgs(filled, 5)[0]["status"], core.fvgs(filled, 5)[0]["inv"]) == ("filled", None)
    inverted = candles(base + [(14.5, 14.6, 11, 13), (13, 13.1, 9, 9.5)])  # a close below the far edge
    assert (core.fvgs(inverted, 5)[0]["status"], core.fvgs(inverted, 5)[0]["inv"]) == ("inverted", 4)
    assert core.fvgs(inverted, 4)[0]["status"] == "filled"  # the forming candle cannot invert
    bear = core.fvgs(candles([(20, 21, 19, 19.5), (19.5, 19.6, 15, 15.2), (15.2, 17, 14, 14.5)]), 3)
    assert [(x["side"], x["lo"], x["hi"]) for x in bear] == [(-1, 17, 19)]


def check_swings():
    bars = candles([(1, h, 0, 1) for h in (1, 2, 5, 3, 2, 4, 6, 6, 1, 0)])
    assert core.swings(bars)[0] == [2]  # equal highs (6, 6) are not strictly above their neighbours
    lows = candles([(9, 10, x, 9) for x in (5, 4, 1, 3, 4, 2, 6)])
    assert core.swings(lows)[1] == [2]
    nxt = core.first_beyond(bars, True)
    assert nxt[2] == 6 and nxt[6] is None  # high 5 taken by the 6; the first 6 never traded above


def check_day_bias():
    m15 = candles([(100, 102, 99, 101)] * 4 + [(100, 101, 93, 98)] * 4  # 00:00-01:45, the 01:00 one below PDL
                  + [(98, 105, 95, 100)] * 20  # 02:00-06:45: Asian range AH 105 / AL 95
                  + [(100, 103, 99, 101),  # 07:00: MO 100, close 101 not above AH
                     (101, 107, 100, 106),  # 07:15 close 106 > max(AH, MO) with SSL taken -> BULLISH
                     (106, 106, 98, 99),  # 07:30 close 99 < MO -> UNCLEAR
                     (99, 111, 93.5, 94),  # 07:45 above PDH (BSL), close 94 < min(AL, MO) -> BEARISH
                     (94, 102, 94, 101)], 15)  # 08:00 close 101 > MO -> UNCLEAR
    b = core.day_bias(m15, DAY, 110, 94)
    assert (b["AH"], b["AL"], b["MO"], b["ssl_taken"], b["bsl_taken"]) == (105, 95, 100, True, True), b
    assert [(core.when(t), c, x) for t, c, x in b["moves"]] == [
        ("12-02 07:15", 106, "BULLISH"), ("12-02 07:30", 99, "UNCLEAR"), ("12-02 07:45", 94, "BEARISH"),
        ("12-02 08:00", 101, "UNCLEAR")], b["moves"]
    assert core.day_bias(m15[:28], DAY, 110, 94)["bias"] == "UNCLEAR"  # no 07:00 candle yet


def check_zero_float():
    fixed = (1.0, 3.0, 3.0)  # B, RV, S in points
    bars = candles([(103, 104, 103, 103.5), (102.5, 103, 102, 102.5), (101, 101.5, 100, 101),  # swing low L = 100
                    (102, 103, 102, 102.5), (103, 104, 103, 103.5),
                    (101, 101.5, 100.5, 101),  # 5: first test, back within B = 1 of L
                    (100, 102.5, 99, 102.5),  # 6: 1.0 below L, then up 3.5 from 99 -> REV, d = 1
                    (104, 105, 103, 104),
                    (100, 100.5, 96.5, 97)])  # 8: second test: 3.5 beyond L (BREAK) and 4 up from 96.5 (REV)
    assert core.probe(bars, None, 5, 100, 1, fixed) == ("REV", 1.0, 1.0, 5, 6)
    assert core.probe(bars, None, 7, 100, 1, fixed) == ("BREAK", 3.5, 1.0, 8, 8)  # the break wins
    assert core.probe(bars, None, 9, 100, 1, fixed) is None  # unresolved: not counted
    high = [(97, 97.5, 96.5, 97), (98, 98.5, 97.5, 98), (99, 100, 98.5, 99.5), (98, 98.5, 97.5, 98),
            (97, 97.5, 96.5, 97), (98, 99.5, 98, 99), (99.5, 100.2, 97, 97.2)]  # swing high L = 100
    kind, d, _, j, q = core.probe(candles(high), None, 5, 100, -1, fixed)  # swing high: the mirror
    assert (kind, round(d, 9), j, q) == ("REV", 0.2, 5, 6)
    first, second = core.zero_float_tests(bars, [], fixed=fixed)  # the low at 100 and the high at 104 (index 4)
    assert [k for k, *_ in first] == ["REV", "REV"] and [k for k, *_ in second] == ["BREAK"], (first, second)


def check_order():
    """check_order: the first test is judged on closed M5 candles (here 5-minute candles: each one is closed once
    the next one starts); fills on every candle, the forming one too."""
    bars = candles([(105, 106, 104, 105), (104, 104.5, 102.1, 103), (103, 106, 103, 105.5), (104, 104, 101.9, 102),
                    (102, 102.5, 101.95, 102)])
    placed, expires = bars[0][0], bars[-1][0] + 5 * core.MIN
    status = lambda side, entry, now=expires - 1: core.order_status(side, entry, placed, expires, bars, 10.0, 0.2, now)  # noqa: E731
    assert status("BUY", 101.5)["status"] == "untouched"  # Ask low 102.3 within 2 of 101.5, never 5 away
    assert status("BUY", 100.5) == {"status": "first_test_missed", "t": "12-02 00:15", "rule": "cancel the order"}
    assert status("BUY", 102.2) == {"status": "filled", "t": "12-02 00:15"}  # Ask = 101.9 + 0.2
    assert status("BUY", 101.5, expires)["status"] == "expired"
    assert status("SELL", 106)["status"] == "filled" and status("SELL", 109)["status"] == "untouched"
    assert status("SELL", 107)["status"] == "first_test_missed"  # high 106 within 2, then the low 101.9 <= 102
    # on M1: the approach and the bounce inside ONE M5 candle are not a missed test; the fill comes in the next one
    m1 = candles([(104, 104.5, 103.5, 104), (103, 103.5, 100.6, 101), (101, 106, 101, 105.5), (105, 105, 104, 104.5),
                  (104, 104.2, 103, 103.5), (103, 103.2, 102, 102.5), (102, 102.2, 99.7, 100)], 1)
    assert core.order_status("BUY", 100, m1[0][0], m1[0][0] + 60 * core.MIN, m1, 10.0, 0.2, m1[-1][0]) == \
        {"status": "filled", "t": "12-02 00:06"}


def check_real_candles():
    """§5.2 on IC Markets XAUUSD, 12-01 13:10 -> 12-02 17:25 MT5."""
    m5, m15, h1 = load("M5"), load("M15"), load("H1")
    assert core.when(m5[0][0]) == "12-01 13:10" and core.when(m5[-1][0]) == "12-02 17:25"
    days = core.aggregate(h1, "D1")
    assert f"{days[-2][0]:%m-%d}" == "12-01" and days[-2][3] == 3587.57  # PDL
    b = core.day_bias(m15, DAY, days[-2][2], days[-2][3])
    assert (b["AH"], b["AL"], b["MO"]) == (3606.47, 3570.77, 3601.48), b
    assert [(core.when(t), c, x) for t, c, x in b["moves"]] == [
        ("12-02 07:15", 3613.81, "BULLISH"), ("12-02 08:00", 3596.89, "UNCLEAR"), ("12-02 08:30", 3613.02, "BULLISH")]
    first, second = core.zero_float_tests(m5, m15, fixed=(1.0, 3.0, 3.0))
    counts = lambda tests: (len(tests), sum(k == "REV" for k, *_ in tests), sum(k == "BREAK" for k, *_ in tests))  # noqa: E731
    assert counts(first) == (74, 63, 11) and counts(second) == (63, 36, 27), (counts(first), counts(second))
    gap = [g for g in core.fvgs(m15, len(m15)) if core.when(m15[g["i"]][0]) == "12-02 15:00"]
    assert [(g["side"], g["lo"], g["hi"], g["status"]) for g in gap] == [(1, 3639.91, 3645.42, "inverted")], gap
    assert core.when(m15[gap[0]["inv"]][0]) == "12-02 17:15" and m15[gap[0]["inv"]][4] == 3639.80
    m1 = load("M1")
    out = core.context(m1, m5, m15, h1, 3639.80, 3640.10, core.ny_ms(datetime(2026, 12, 2, 17, 30)))
    assert out["day_bias"]["bias"] == "BULLISH" and out["levels"]["PDL"] == 3587.57
    assert "PDL/H1 swing low/H4 swing low 3587.57 02:35" in out["runs_today"], out["runs_today"]
    assert any(z["zone"] == [3639.91, 3645.42] and z["status"] == "inverted" for z in out["pdas"]["M15"])


def check_windows():
    """The V17 windows, MT5 time, with the ICT macros ±10 min."""
    at = lambda h, m: core.windows_at(core.ny_ms(datetime(2026, 12, 2, h, m)))  # noqa: E731
    assert at(8, 45) == ["Asia session", "London OR"]
    assert at(9, 30) == ["London KZ", "ICT macro 09:33"] and at(9, 22) == ["London KZ"]
    assert at(14, 10) == ["NY OR", "NY KZ"]
    assert "PM OR" in at(20, 35) and "ICT macro 20:20" not in at(20, 35) and "ICT macro 20:20" in at(20, 29)
    assert at(22, 45) == ["Last Hour", "ICT macro 22:40", "ICT macro 22:50"] and at(19, 30) == ["NY lunch"]
    assert at(23, 30) == []


if __name__ == "__main__":
    check_fvg()
    check_swings()
    check_day_bias()
    check_zero_float()
    check_order()
    check_windows()
    check_real_candles()
    print("core checks passed")
