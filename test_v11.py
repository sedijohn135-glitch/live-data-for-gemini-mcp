"""Runnable check of v11/ (the V11 calculator behind get_v11_data): python test_v11.py
Synthetic candles for the V11 definitions, then the real XAUUSD candles in fixtures/."""
import json
import random
from datetime import date, datetime

import core
import v11
from test_core import load

T0 = v11.at_et(date(2026, 12, 2), 0)


def bars(rows, minutes=5):
    """(open, high, low, close) rows -> candles every `minutes` from midnight ET, 2026-12-02."""
    return [(T0 + i * minutes * v11.MIN, o, h, l, c, 1) for i, (o, h, l, c) in enumerate(rows)]


def check_time():
    at = lambda h, m: v11.time_context(v11.at_et(date(2026, 12, 2), h * 60 + m))  # noqa: E731
    t = at(10, 30)
    assert t["et"] == "Wed 12-02 10:30" and t["kill_zones"] == ["London Close", "Silver Bullet AM"], t
    assert t["silver_bullet"] == "AM Session Silver Bullet" and t["kill_zone_active"] and not t["time_distortion"]
    t = at(12, 5)
    assert t["ny_lunch"] and t["time_distortion"] and t["macros"] == ["NY Lunch 12:00"] and not t["kill_zone_active"]
    t = at(2, 30)
    assert t["kill_zones"] == ["London Open KZ"] and t["macros"] == ["London Open 2:33"], t
    t = at(16, 30)
    assert t["kill_zones"] == [] and t["time_distortion"] and t["next_kill_zone"] == "London Opening Range in 540 min"
    t = at(20, 0)  # the Asian range: a session (no distortion), but no Kill Zone to trade (M3)
    assert t["kill_zones"] == ["Asian Range"] and not t["time_distortion"] and not t["kill_zone_active"]
    assert v11.session_day(v11.at_et(date(2026, 12, 2), 19 * 60)) == date(2026, 12, 3)
    assert v11.et(v11.at_et(date(2026, 3, 9), 570)).strftime("%H:%M %Z") == "09:30 EDT"  # DST


def check_body_fvg():
    """The V11 FVG is the gap between BODIES (11-13 here; the wick gap would be 11.5-12.5), fill% by wicks."""
    base = [(10, 11.5, 9.5, 11), (11, 15.2, 10.9, 15), (13, 14.5, 12.5, 14)]
    status = lambda rows: [(g["pda"], g["lo"], g["hi"], g.get("fill%"), g["status"]) for g in v11.body_fvgs(bars(rows))]  # noqa: E731
    assert status(base) == [("bull FVG (BISI)", 11, 13, 0, "VALID")]
    assert status(base + [(14, 14.2, 12, 13.5)]) == [("bull FVG (BISI)", 11, 13, 50, "CE REACHED")]
    assert status(base + [(14, 14.2, 11.9, 13.5)]) == [("bull FVG (BISI)", 11, 13, 55, "PARTIALLY INVALIDATED")]
    assert status(base + [(14, 14.2, 10.9, 13.5)]) == [("bull FVG (BISI)", 11, 13, 100, "INVALID")]
    inv = v11.body_fvgs(bars(base + [(14, 14.2, 10, 10.5)]))  # a body closes below 11: inversion
    assert [(g["pda"], g["side"], g["status"]) for g in inv] == [("bear inversion FVG", -1, "INVERSION")]
    back = v11.body_fvgs(bars(base + [(14, 14.2, 10, 10.5), (10.5, 13.6, 10.4, 13.5)]))  # a close back above 13
    assert back[0]["status"] == "INVALID"


def check_opening_gap():
    """NDOG: the latest break in trading since the session opened; an older one does not count."""
    rows = bars([(10, 11, 9, 10.5)] * 3)
    rows += [(rows[-1][0] + 65 * v11.MIN, 11, 12, 10.8, 11.5, 1), (rows[-1][0] + 70 * v11.MIN, 11.5, 12, 11, 11.2, 1)]
    g = v11.opening_gap(rows, 30 * v11.MIN, v11.DAY, rows[0][0])
    assert (g["close"], g["open"], g["size"], g["filled"]) == (10.5, 11, 0.5, False), g
    assert v11.opening_gap(rows, 30 * v11.MIN, v11.DAY, rows[-1][0]) is None


def check_swing_points():
    """1.2: a high (20), a low (15), a higher high (22) and a close below 15 = STOP RUN / BREAKER; the block is the
    up-close candle of the swing low, full range. A lower high (19.8) instead = FAILURE SWING."""
    rows = [(16, 17, 15.5, 16.5), (16.5, 20, 16.4, 19), (19, 19.5, 17, 17.5), (17.5, 17.8, 15, 15.2),
            (15.2, 18, 15.1, 17.8), (17.8, 22, 17.7, 21.5), (21.5, 21.6, 16, 16.2), (16.2, 16.3, 14, 14.5),
            (14.5, 15, 13.8, 14.2)]
    sp = v11.swing_points(bars(rows))
    assert [(x["type"], x["pda"], x["lo"], x["hi"], x["level"], x["extreme"]) for x in sp] == \
        [("STOP RUN / BREAKER", "bear breaker", 15.1, 18, 15, 22)], sp
    rows[5], rows[6] = (17.8, 19.8, 17.7, 19.5), (19.5, 19.6, 16, 16.2)
    sp = v11.swing_points(bars(rows))
    assert [(x["type"], x["pda"], x["extreme"]) for x in sp] == [("FAILURE SWING", "bear mitigation block", 19.8)], sp
    rows.append((14.2, 18.5, 14.1, 18.4))  # a body close above the block: inversion breaker, the other side
    sp = v11.swing_points(bars(rows))
    assert [(x["pda"], x["side"], x["mt"]) for x in sp] == [("bull inversion mitigation block", 1, 16.5)], sp


def check_entry_pda():
    """SECTION 3 / 4: a PDA that holds the price can be the primary (the H1 bear breaker around the bid, not the FVG
    above it); the SL anchor is a swing point of the trade's side valid for the PDA's timeframe, beyond the whole PDA."""
    breaker = {"pda": "bear breaker", "lo": 95, "hi": 105, "side": -1, "dir": -1, "tf": "H1", "status": "valid",
               "extreme": 110, "type": "STOP RUN / BREAKER", "t": 1}
    fvg = {"pda": "bear FVG (SIBI)", "lo": 101, "hi": 103, "side": -1, "tf": "M15", "status": "VALID", "t": 2}
    primary, anchors = v11.entry_pda([breaker, fvg], {}, 100, -1, 0.01)
    assert primary is breaker and anchors == [breaker]  # the breaker's own stop-run high, beyond the zone
    bull_fvg = {"pda": "bull FVG (BISI)", "lo": 97, "hi": 99, "side": 1, "tf": "M5", "status": "VALID", "t": 3}
    bull_ob = {"pda": "bull OB", "lo": 101, "hi": 102, "side": 1, "tf": "M5", "status": "valid", "t": 4}  # above: out
    sp = lambda tf, extreme, t: {"dir": 1, "extreme": extreme, "t": t, "type": "FAILURE SWING", "tf": tf}  # noqa: E731
    sps = {"M1": [sp("M1", 96, 5)], "H1": [sp("H1", 95, 6)], "M5": [sp("M5", 98, 7)]}
    primary, anchors = v11.entry_pda([bull_fvg, bull_ob], sps, 100, 1, 0.01)
    # M5 at 98 sits inside the FVG; H1 is no timeframe for an M5 PDA; M1 at 96 is below the whole FVG
    assert primary is bull_fvg and [a["tf"] for a in anchors] == ["M1"], anchors
    assert v11.entry_pda([bull_ob], sps, 100, 1, 0.01) == (None, [])


def check_model_helpers():
    """5.4.1: a wick into the PDA no deeper than its CE with the body outside; the next window where a SECTION 5
    model can form."""
    fvg = {"lo": 97, "hi": 99}  # CE 98
    assert v11.deferred(fvg, bars([(100, 100.5, 98.5, 100.2)]), 1)  # wick to 98.5, body above 99
    assert not v11.deferred(fvg, bars([(100, 100.5, 97.5, 100.2)]), 1)  # wick below the CE
    assert not v11.deferred(fvg, bars([(100, 100.5, 98.5, 98.8)]), 1)  # body inside
    assert v11.deferred(fvg, bars([(96, 97.6, 95.5, 96.5)]), -1) and not v11.deferred(None, bars([(1, 2, 0, 1)]), 1)
    at = lambda h, m: v11.at_et(date(2026, 12, 3), h * 60 + m)  # noqa: E731
    assert v11.next_window(at(11, 8), "XAUUSD") == ("PM OR", at(13, 30))
    assert v11.next_window(at(8, 0), "XAUUSD") == ("AM Session Silver Bullet", at(10, 0))  # no Equities OR for gold
    assert v11.next_window(at(8, 0), "US30") == ("Equities OR", at(9, 30))


def check_break_level():
    """The close that breaks the structure next: the last strict swing high / low nobody closed beyond yet."""
    rows = [(10, 11, 9.5, 10.5), (10.5, 12, 10.4, 11.8), (11.8, 11.9, 10.8, 11), (11, 11.2, 10.2, 10.4),
            (10.4, 10.9, 10.3, 10.8)]
    assert (v11.break_level(bars(rows), 1), v11.break_level(bars(rows), -1)) == (12, 10.2)
    assert v11.break_level(bars(rows + [(10.8, 12.5, 10.7, 12.3)]), 1) is None  # closed above 12: already broken


def walk(seed=7, days=100):
    """A deterministic gold-like random walk ending Thu 12-03 10:42 ET, with the daily break and the weekend."""
    rnd = random.Random(seed)
    now = v11.at_et(date(2026, 12, 3), 642)
    t, p, m1 = now - now % v11.MIN - days * v11.DAY, 4000.0, []
    while t < now - v11.MIN:
        d = v11.et(t)
        if not (d.weekday() == 5 or (d.weekday() == 4 and d.hour >= 17) or (d.weekday() == 6 and d.hour < 18)
                or d.hour == 17):
            path = [p]
            for _ in range(4):
                path.append(path[-1] + rnd.gauss(0, 0.35))
            m1.append((t, path[0], max(path), min(path), path[-1], 10))
            p = path[-1]
        t += v11.MIN

    def agg(minutes):
        out = []
        for b in m1:
            k = b[0] - b[0] % (minutes * v11.MIN)
            if out and out[-1][0] == k:
                o = out[-1]
                out[-1] = (k, o[1], max(o[2], b[2]), min(o[3], b[3]), b[4], o[5] + b[5])
            else:
                out.append((k, *b[1:]))
        return out
    return now, m1[-1500:], agg(5)[-2200:], agg(15)[-600:], agg(60)[-1600:]


def check_wait_for():
    """NO TRADE -> what each side waits for: the side against the D1 bias only its D1 close, the other side what its
    checklist lacks plus the close that breaks its PDA; every level on the side that has not happened yet."""
    now, m1, m5, m15, h1 = walk()
    bid = m1[-1][4]
    out = v11.pack("XAUUSD", m1, m5, m15, h1, bid, bid + 0.3, now, 2, ath=bid + 200, news=[])
    assert set(out["wait_for"]) == {"LONG", "SHORT"} and len(json.dumps(out)) < 30_000
    for side, items in out["wait_for"].items():
        aligned = out["checklist"][side]["M1 HTF bias clear on D1 and H4"] == "✓"
        for x in items:
            assert x["what"] and x["type"] in ("close_above", "close_below", "trade_above", "trade_below", "time"), x
            assert x["check"] in (("TIME", "S5", "S2", "S1", "RR", "INV") if aligned else ("M1",)), (side, x)
            if x["type"] == "trade_above":
                assert x["level"] > bid, x
            if x["type"] == "trade_below":
                assert x["level"] < bid, x
            if x["type"].startswith("close"):
                assert x["tf"] in ("M5", "M15", "H1", "H4", "D1"), x
    assert [x["check"] for x in out["wait_for"]["LONG"]] == ["S5", "INV"], out["wait_for"]  # this walk: D1 bullish
    assert [(x["check"], x["tf"]) for x in out["wait_for"]["SHORT"]] == [("M1", "D1")], out["wait_for"]


def check_alarms():
    """The alarm checks: a wick beyond a level (M1), a close beyond a level on the candle that ends a timeframe
    (M15 at :15, D1 at 17:00 ET), the time; and the Telegram text."""
    d = date(2026, 12, 3)
    at = lambda minute: v11.at_et(d, minute)  # noqa: E731
    items = [{"check": "S2", "type": "trade_above", "tf": "M1", "level": 101, "name": "PDH"},
             {"check": "S1", "type": "trade_below", "tf": "M1", "level": 99},
             {"check": "S5", "type": "close_below", "tf": "M15", "level": 99.5},
             {"check": "M1", "type": "close_above", "tf": "D1", "level": 100.5},
             {"check": "TIME", "type": "time", "at": at(810), "name": "PM Opening Range"}]
    m1 = [(at(601), 100, 101.2, 99.6, 100.1, 1)]  # a wick above 101, never below 99
    m5 = [(at(600), 100, 100, 99, 99.4, 1),  # ends 10:05: not the end of an M15 candle
          (at(610), 100, 100, 99, 99.4, 1),  # ends 10:15: an M15 close below 99.5
          (at(1015), 100, 101, 100, 100.6, 1)]  # ends 17:00 ET: the D1 close, above 100.5
    fired = v11.due(items, m1, m5, at(600), at(1025))
    assert [x["check"] for x in fired] == ["S2", "S5", "M1", "TIME"], fired
    assert v11.due(items, m1, m5, at(600), at(612)) == [items[0]]  # only the wick so far
    rr = {"check": "RR", "type": "trade_above", "tf": "M1", "level": 3763.13, "sl": 3790.75, "tp1": 3707.9}
    text = v11.alarm_text("XAUUSD", [dict(items[2], side="SHORT", level=3754.34),
                                     dict(items[3], side="LONG", level=3704.69), dict(rr, side="SHORT")],
                          3752.1, at(1025), 2, 1)
    for part in ("🔔 XAUUSD", "• SHORT: M15 mbylli nën 3754.34 → BMS poshtë në M15, swing point i ri bearish",
                 "• LONG: D1 mbylli mbi 3704.69 → bias-i D1 bëhet BULLISH", "Bid 3752.10 · 17:05 ET · 23:05 Tiranë",
                 "• SHORT: çmimi u ngjit mbi 3763.13 → SHORT arrin RR 1:2 (SL 3790.75, TP1 3707.90)",
                 "jashtë Kill Zone (e radhës: London Opening Range pas 8h25m)", "Alarme të tjera në pritje: 1",
                 "shkruaj xau."):
        assert part in text, (part, text)


def check_real_candles():
    """The pack on IC Markets XAUUSD, 12-02 10:30 ET: the levels match the ones core/ was checked against."""
    m1, m5, m15, h1 = load("M1"), load("M5"), load("M15"), load("H1")
    now = core.ny_ms(datetime(2026, 12, 2, 17, 30))
    out = v11.pack("XAUUSD", m1, m5, m15, h1, 3639.80, 3640.10, now, 2, ath=4381.0, news=[])
    text = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
    assert len(text) < 25_000, len(text)
    assert out["time"]["silver_bullet"] == "AM Session Silver Bullet" and out["quote"]["spread"] == 0.3
    liq = out["liquidity"]
    assert (liq["PDH"], liq["PDL"], liq["ny_midnight_open"]) == (3677.38, 3587.57, 3601.48), liq
    assert (liq["asian_range"]["high"], liq["asian_range"]["low"]) == (3606.47, 3570.77)
    assert liq["asian_range"]["sd_up"]["1"] == 3642.17 and liq["taken_today"]["PDL"] == "Tue 12-01 19:35"
    assert out["rth_opening_range_gaps"] == [{"day": "Wed 12-02", "high": 3645.36, "low": 3606.69, "ce": 3626.03,
                                              "q25": 3616.36, "q75": 3635.69}]  # 12-01 16:10 close, 9:30 open
    assert out["checks"]["H_ath"] == {"ath": 4381.0, "at_or_above_ath": False, "source": "whole monthly history"}
    assert all(r["age_days"] <= 60 and r["status"] != "INVALID" for rows in out["pda_arrays"].values() for r in rows)
    for side in ("LONG", "SHORT"):
        c = out["checklist"][side]
        assert sum(k[0] == "M" for k in c) == 4 and sum(k[0] == "S" for k in c) == 7
        cand = out["candidates"][side]
        if cand:  # the SL sits beyond the entry, the TPs on the other side, RR = TP1 / risk
            s = 1 if side == "LONG" else -1
            far = cand["entry_zone"][0] if s > 0 else cand["entry_zone"][1]  # SL beyond the whole PDA, never inside
            assert (cand["entry"] - cand["sl"]) * s > 0 and (far - cand["sl"]) * s > 0 and (cand["tp1"] - cand["entry"]) * s > 0
            assert abs(cand["rr_tp1"] - (cand["tp1"] - cand["entry"]) / (cand["entry"] - cand["sl"])) < 0.02


if __name__ == "__main__":
    check_time()
    check_body_fvg()
    check_opening_gap()
    check_swing_points()
    check_entry_pda()
    check_model_helpers()
    check_break_level()
    check_wait_for()
    check_alarms()
    check_real_candles()
    print("v11 checks passed")
