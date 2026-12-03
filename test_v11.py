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


def check_next_window():
    """The next window where a SECTION 5 model can form (a time fact for the analysis and its alarms)."""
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


def check_missing():
    """Facts only, no decision: no entry / SL / TP, no verdict; per direction the measured confirmations, what each
    SECTION 5 model lacks, and what is missing with the exact level / time (every level on the side that has not
    happened yet)."""
    now, m1, m5, m15, h1 = walk()
    bid = m1[-1][4]
    out = v11.pack("EURUSD", m1, m5, m15, h1, bid, bid + 0.3, now, 2, ath=bid + 200, news=[])  # full V11
    assert not {"candidates", "checklist", "wait_for", "alarm"} & set(out) and len(json.dumps(out)) < 30_000
    assert set(out["structure_breaks"]) == {"D1", "H4", "H1", "M15", "M5"} and set(out["ltf_bias"]) == {"M15", "M5"}
    assert set(out["swing_points"]["M5"]) == {"bullish", "bearish"} and out["time"]["next_model_window"]
    for side in ("LONG", "SHORT"):
        conf = out["confirmations"][side]
        assert [k.split()[0] for k in conf] == ["M1", "M2", "M3", "M4", "S1", "S2", "S3", "S4", "S5", "S6", "S7"]
        assert all(v[0] in "✓✗" and len(v) > 2 for v in conf.values()), conf
        assert all(v == "all criteria met" or v.startswith("missing: ") for v in out["model_criteria"][side].values())
        for x in out["missing"][side]:
            assert x["need"] and x["item"] in ("M1", "M2", "M3", "S1", "S2", "S3", "S4", "S5", "S7", "SECTION 5"), x
            assert conf[next(k for k in conf if k.startswith(x["item"]))][0] == "✗" or x["item"] == "SECTION 5", x
            if x.get("when") == "price_above":
                assert x["level"] > bid, x
            if x.get("when") == "price_below":
                assert x["level"] < bid, x
            if str(x.get("when")).startswith("close"):
                assert x["timeframe"] in ("M5", "M15", "H1", "H4", "D1"), x
    assert out["confirmations"]["SHORT"]["M1 HTF bias D1 and H4"] == "✗ D1 BULLISH, H4 BULLISH"  # this walk
    d1 = [x for x in out["missing"]["SHORT"] if x["item"] == "M1"]
    assert d1 and (d1[0]["when"], d1[0]["timeframe"]) == ("close_below", "D1") and d1[0]["level"] < bid


def check_24_7():
    """XAUUSD and BTCUSD (the operator's rule): no clock, Kill Zone or session-time element at all (no M3 / M4, no
    CHECK F / I, no Silver Bullet / Opening Range / Model 2, no day profile); another symbol keeps them all. The
    same candles at 12:30 ET (NY Lunch, no Kill Zone)."""
    now, m1, m5, m15, h1 = walk()
    lunch = v11.at_et(date(2026, 12, 3), 750)
    rows = [[b for b in tfs if b[0] + v11.TF_MIN[tf] * v11.MIN <= lunch] for tf, tfs in
            (("M1", m1), ("M5", m5), ("M15", m15), ("H1", h1))]
    bid = rows[0][-1][4]
    eur = v11.pack("EURUSD", *rows, bid, bid + 0.3, lunch, 2, ath=bid + 200, news=[])
    assert eur["checks"]["F_time_distortion"] is True and "kill_zones" in eur["time"]
    assert eur["confirmations"]["LONG"]["M3 Kill Zone active"].startswith("✗")
    assert any(x["item"] == "M3" for x in eur["missing"]["LONG"] + eur["missing"]["SHORT"])
    for name in ("BTCUSD", "XAUUSD"):
        out = v11.pack(name, *rows, bid, bid + 0.3, lunch, 2, ath=bid + 200, news=[])
        assert out["time"] == {"et": "Thu 12-03 12:30"}, out["time"]
        assert not {"F_time_distortion", "I_large_range_day"} & set(out["checks"]) and list(out["sessions"]) == ["judas_swing"]
        assert "model_2" not in out["entry_models"] and not {"time_distortion", "hour_rules"} & set(out["rules"])
        for side in ("LONG", "SHORT"):
            assert [k.split()[0] for k in out["confirmations"][side]] == ["M1", "M2", "S1", "S2", "S3", "S4", "S5",
                                                                          "S6", "S7"], out["confirmations"][side]
            assert not {"Silver Bullet", "Opening Range", "Model 2"} & set(out["model_criteria"][side])
            assert "7-9 AM" not in out["model_criteria"][side]["2022 Model"]
            assert not [x for x in out["missing"][side] if x["item"] in ("M3", "SECTION 5")], out["missing"][side]
        text = json.dumps(out)
        for word in ("Kill Zone", "Silver Bullet", "Lunch", "Time Distortion", "macro", "7-9 AM"):
            assert word not in text, (name, word)
    for name in ("BTCUSD", "XAUUSD"):
        text = v11.plan_text(name, {"side": "LONG", "model": "Turtle Soup", "entry": 90000.0, "sl": 89500.0,
                                    "tp1": 91200.0, "rr": 2.4, "met": [lunch],
                                    "conditions": [{"when": "price_below", "level": 89900.0}]}, 90100.0, lunch, 2)
        assert "Kill Zone" not in text and "orari" not in text and "Bid 90100.00 · 18:30 Tiranë\n" in text, text
    assert "Kill Zone: —" in v11.plan_text("EURUSD", {"side": "LONG", "model": "x", "entry": 1.0, "sl": 0.9,
                                                       "tp1": 1.3, "rr": 3.0, "met": [lunch], "conditions": [
                                                           {"when": "price_below", "level": 0.95}]}, 1.0, lunch, 2)


def check_plans():
    """A watched plan completes only when all its conditions happened in order, the last one inside a Kill Zone when
    the plan asks; its invalidation, when it comes first, cancels it. And the Telegram texts."""
    d = date(2026, 12, 3)
    at = lambda minute: v11.at_et(d, minute)  # noqa: E731

    def plan(**kw):
        return {"side": "SHORT", "model": "2022 Model", "entry": 100, "sl": 102.2, "tp1": 95, "tp2": 93, "rr": 2.27,
                "conditions": [{"when": "price_above", "level": 101},
                               {"when": "close_below", "timeframe": "M15", "level": 99.5}],
                "invalidation": {"when": "close_above", "timeframe": "M5", "level": 102}, "in_kill_zone": True,
                "note": "SHORT te FVG", **kw}
    wick = [(at(601), 100, 101.2, 99.6, 100.1, 1)]  # 10:01 ET: a wick above 101 (London Close, AM Silver Bullet)
    m5 = [(at(600), 100, 100, 99, 99.4, 1),  # ends 10:05: no M15 close
          (at(610), 100, 100, 99, 99.4, 1)]  # ends 10:15: an M15 close below 99.5, after the wick
    p = plan()
    assert v11.advance(p, wick, m5, at(600), at(620)) == "done" and p["met"] == [at(601), at(615)], p["met"]
    p = plan()  # the close before the wick does not count: in order only
    assert v11.advance(p, wick, [(at(595), 100, 100, 99, 99.4, 1)], at(590), at(620)) is None and p["met"] == [at(601)]
    lunch = [(at(730), 100, 100, 99, 99.4, 1)]  # an M15 close below 99.5 at 12:15 ET: NY Lunch
    p = plan()
    assert v11.advance(p, [(at(715), 100, 101.2, 99.6, 100.1, 1)], lunch, at(710), at(740)) is None  # gold waits
    p = plan(in_kill_zone=False)  # 24/7
    assert v11.advance(p, [(at(715), 100, 101.2, 99.6, 100.1, 1)], lunch, at(710), at(740)) == "done"
    p = plan()  # the invalidation (an M5 close above 102 at 10:05) comes before the plan completes
    assert v11.advance(p, wick, [(at(600), 100, 103, 99, 102.5, 1)], at(600), at(620)) == "cancelled"
    text = v11.plan_text("XAUUSD", dict(plan(), met=[at(601), at(615)]), 99.3, at(620), 2)
    for part in ("🔔 ALARMI V11 · XAUUSD (xau) · Thu 12-03 10:20 ET", "Plani SHORT u plotësua (2022 Model):",
                 "✓ çmimi kaloi mbi 101.00 (10:01 ET)", "✓ M15 mbylli nën 99.50 (10:15 ET)",
                 "Plani: Entry 100.00 · SL 102.20 · TP1 95.00 · TP2 93.00 · RR 1:2.3", "Shënimi: SHORT te FVG",
                 "Bid 99.30 · 16:20 Tiranë\n",
                 "👉 Kopjoje gjithë këtë mesazh dhe dërgoja Claude-it ose Gemini-t."):
        assert part in text, (part, text)
    text = v11.cancel_text("BTCUSD", dict(plan(), cancelled=at(605)), at(606), 2)
    assert text.startswith("ℹ️ ALARMI V11 · BTCUSD (btc)") and \
        "Plani SHORT (2022 Model) u anulua: M5 mbylli mbi 102.00 (10:05 ET)" in text and "S'ka nevojë" in text, text


def check_real_candles():
    """The pack on IC Markets XAUUSD, 12-02 10:30 ET: the levels match the ones core/ was checked against."""
    m1, m5, m15, h1 = load("M1"), load("M5"), load("M15"), load("H1")
    now = core.ny_ms(datetime(2026, 12, 2, 17, 30))
    out = v11.pack("XAUUSD", m1, m5, m15, h1, 3639.80, 3640.10, now, 2, ath=4381.0, news=[])
    text = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
    assert len(text) < 25_000, len(text)
    assert out["time"] == {"et": "Wed 12-02 10:30"} and out["quote"]["spread"] == 0.3  # gold: no clock rule
    liq = out["liquidity"]
    assert (liq["PDH"], liq["PDL"], liq["ny_midnight_open"]) == (3677.38, 3587.57, 3601.48), liq
    assert (liq["asian_range"]["high"], liq["asian_range"]["low"]) == (3606.47, 3570.77)
    assert liq["asian_range"]["sd_up"]["1"] == 3642.17 and liq["taken_today"]["PDL"] == "Tue 12-01 19:35"
    assert out["rth_opening_range_gaps"] == [{"day": "Wed 12-02", "high": 3645.36, "low": 3606.69, "ce": 3626.03,
                                              "q25": 3616.36, "q75": 3635.69}]  # 12-01 16:10 close, 9:30 open
    assert out["checks"]["H_ath"] == {"ath": 4381.0, "at_or_above_ath": False, "source": "whole monthly history"}
    assert all(r["age_days"] <= 60 and r["status"] != "INVALID" for rows in out["pda_arrays"].values() for r in rows)
    assert not {"candidates", "checklist"} & set(out)  # the analysis decides entry / SL / TP and the trade
    assert "M3 Kill Zone active" not in out["confirmations"]["LONG"]  # gold: no hour rule
    assert all(set(out[k]) == {"LONG", "SHORT"} for k in ("confirmations", "model_criteria", "missing"))

if __name__ == "__main__":
    check_time()
    check_body_fvg()
    check_opening_gap()
    check_swing_points()
    check_next_window()
    check_break_level()
    check_missing()
    check_24_7()
    check_plans()
    check_real_candles()
    print("v11 checks passed")
