"""Runnable check of v11/ (the V11 calculator behind get_v11_data): python test_v11.py
Synthetic candles for the V11 definitions, then the real XAUUSD candles in fixtures/."""
import json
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
    check_real_candles()
    print("v11 checks passed")
