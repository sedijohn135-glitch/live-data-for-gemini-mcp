"""ICT Sniper V11 (skill/v11-original) computed from live candles: every element of the V11 protocol that can be
measured, so Claude / Gemini receive it ready and only judge it. Pure functions on CLOSED Bid candles (start_ms, open,
high, low, close, volume), oldest first (V11 CHECK D: the caller leaves out the forming candle). Clock: ET = New York,
as in V11. V11's own definitions where they differ from core/: swings = the strict 3-candle formation, FVG = the gap
between candle BODIES, a PDA older than 60 days is expired."""
import bisect
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import core

NY = ZoneInfo("America/New_York")
MIN, HOUR, DAY = 60_000, 3_600_000, 86_400_000
INF = float("inf")
TF_MIN = {"M1": 1, "M5": 5, "M15": 15, "H1": 60, "H4": 240, "D1": 1440}
# V11 3.2 Kill Zones, ET minutes of the day [from, to)
KILL_ZONES = (("Asian Range", 1140, 1440), ("London Opening Range", 90, 120), ("London Open KZ", 120, 300),
              ("London Silver Bullet", 180, 240), ("NY Opening Range", 420, 450), ("NY Open KZ", 420, 600),
              ("Equities Opening Range", 570, 600), ("London Close", 600, 720), ("Silver Bullet AM", 600, 660),
              ("NY Lunch", 720, 780), ("PM Opening Range", 810, 840), ("Silver Bullet PM", 840, 900),
              ("PM Session", 810, 960), ("Last Hour", 900, 960))
TRADE_ZONES = frozenset(n for n, _, _ in KILL_ZONES) - {"Asian Range", "NY Lunch"}  # M3: not consolidation / lunch
# V11 3.3 macros: 10 minutes before and after the stated ET time
MACROS = (("London Open 2:33", 153), ("London Continuation 4:03", 243), ("Pre-NY Open 8:00", 480),
          ("Pre-Open 9:00", 540), ("NY Open 10:00", 600), ("London Close 11:00", 660), ("NY Lunch 12:00", 720),
          ("PM Session Start 1:20", 800), ("PM Macro 3:00", 900), ("Last Hour 3:15", 915), ("Last Hour 3:40", 940),
          ("Last Hour 3:50", 950), ("Last Hour 4:00", 960))
SILVER_BULLETS = (("London Open Silver Bullet", 180, 240), ("AM Session Silver Bullet", 600, 660),
                  ("PM Session Silver Bullet", 840, 900))
OPENING_RANGES = (("London OR", 90, 120), ("NY KZ OR", 420, 450), ("Equities OR", 570, 600), ("PM OR", 810, 840))
RANK = (("breaker", 1), ("mitigation", 2), ("FVG", 4), ("OB", 5), ("rejection", 6))  # STEP 2 priority
PDA_MAX_DAYS = 60  # CHECK E
# SECTION 4: a swing point is valid for a PDA on its own timeframe or one below (an M1 one also for M15 context)
SP_FOR = {"D1": ("D1", "H4"), "H4": ("H4", "H1"), "H1": ("H1", "M15"), "M15": ("M15", "M5", "M1"),
          "M5": ("M5", "M1"), "M1": ("M1",)}
USABLE = ("VALID", "CE REACHED", "INVERSION", "valid", "mitigated")  # usable as the primary entry PDA
RULES = {  # what V11 leaves open, as computed here
    "swings": "strict 3-candle formation (one candle each side)",
    "fvg": "gap between the bodies of candles 1 and 3; fill% by later wicks; a body close beyond the far edge = "
           "inversion FVG (opposite side), then a body close back beyond the other edge = INVALID",
    "order_block": "last opposite-close candle (up to 5) before a move that left a body FVG; level = open, "
                   "MT = 50% of the body; left out once a later body closes beyond the MT",
    "swing_point": "1.2: swing highs a, c around swing low b, then a close beyond b before the next swing; c beyond a "
                   "= STOP RUN / BREAKER, else FAILURE SWING (mitigation block); block = the opposite-close candle "
                   "at b, full range; a body close through the block = inversion breaker",
    "premium_discount": "range from the earlier of the last strict swing high / low to now; 45-55% = AT EQUILIBRIUM",
    "time_distortion": "NY Lunch 12-1 PM, or outside every Kill Zone and macro",
    "large_gap": "NDOG / NWOG >= ATR14(H1) and not filled yet",
    "ath": "within 0.25 x ATR14(H1) of the all-time high = at the ATH",
    "large_range_day": "previous D1 range >= 1.5 x ADR20",
    "equal_highs_lows": "untaken M5 swings within 0.05 x ATR14(M15)",
    "immediate_rebalance": "2+ later independent M5 candles with a price point within 0.005% of the same PDA level",
    "displacement": "the FVG's middle candle range >= 2 x ATR10 (M1)",
    "swing_point_tf": "valid for the PDA timeframe or one below; an M1 swing point only for M5/M15 context",
    "entry_model": "SECTION 5 models checked on the data: 2022 Model (raid, BOS after it, FVG after it, 7-9 AM), "
                   "Turtle Soup (old high / low swept, back inside, premium / discount, Kill Zone; Deferred: a wick "
                   "into the PDA up to its CE, body outside), Silver Bullet (its window's FVG, BMS), Venom, Anchor "
                   "(ATH, SSL swept, inversion FVG), Opening Range (First Presented FVG meeting all 3 criteria), "
                   "Model 2 (Tuesday, beyond the 6 AM price, W1 bias, a PDA); none = NOT IDENTIFIED. Lunch Macro is "
                   "left to the reader",
    "primary_pda": "the nearest usable STEP 2 array below the price (long) / above it (short) or holding it; "
                   "equal distance -> the higher priority",
    "sl_anchor": "S6 and the SL: a swing point of the trade's side valid for the primary PDA's timeframe, beyond the "
                 "whole PDA (the PDA's own breaker / mitigation swing first, then the most recent)",
    "wait_for": "NO TRADE: the side the D1/H4 bias allows lists what its checklist still lacks (next Kill Zone, an M5 "
                "close beyond the last M5 swing = BMS, the nearest opposing liquidity, the 45/55% line of the H4 range, "
                "the price inside the PDA where RR reaches 1:2 = (TP1 + 2 x SL) / 3) and the close that breaks its "
                "primary PDA; the other side lists the D1 close that turns the D1 bias",
    "levels": "Bid prices as on the MT5 chart; a BUY limit fills on the Ask (Bid + spread)",
}


# ---------- time ----------

def et(ms):
    return datetime.fromtimestamp(ms / 1000, NY)


def et_minute(ms):
    d = et(ms)
    return d.hour * 60 + d.minute


def at_et(day, minute):
    """ms of an ET wall-clock minute of a date (negative = the evening before); DST handled by the zone."""
    return int((datetime(day.year, day.month, day.day, tzinfo=NY) + timedelta(minutes=minute)).timestamp() * 1000)


def stamp(ms):
    return et(ms).strftime("%a %m-%d %H:%M")


def session_day(ms):
    """The ET date of the session holding this moment: it opens 18:00 ET the evening before (Asia 19:00)."""
    d = et(ms)
    return (d + timedelta(days=1)).date() if d.hour >= 18 else d.date()


def next_zone(now):
    """The next trade Kill Zone (M3) to start after this minute: (name, start ms, minutes to wait)."""
    minute = et_minute(now)
    wait, name = min(((a - minute - 1) % 1440 + 1, n) for n, a, _ in KILL_ZONES if n in TRADE_ZONES)
    return name, now - now % MIN + wait * MIN, wait


def next_window(now, symbol):
    """The next window where a SECTION 5 model can form (an Opening Range, a Silver Bullet, the 2022 Model's 7 AM
    Kill Zone) after this minute: (name, start ms)."""
    minute = et_minute(now)
    starts = [(n, a) for n, a, _ in OPENING_RANGES + SILVER_BULLETS
              if not (n == "Equities OR" and symbol.upper() in ("XAUUSD", "BTCUSD"))] + [("2022 Model window", 420)]
    wait, name = min(((a - minute - 1) % 1440 + 1, n) for n, a in starts)
    return name, now - now % MIN + wait * MIN


def time_context(now):
    """STEP 0, 3.2, 3.3, CHECK F."""
    minute = et_minute(now)
    inside = lambda a, b: a <= minute < b  # noqa: E731
    zones = [n for n, a, b in KILL_ZONES if inside(a, b)]
    macros = [n for n, c in MACROS if inside(c - 10, c + 10)]
    lunch = inside(720, 780)
    name, _, wait = next_zone(now)
    return {"et": stamp(now), "kill_zones": zones, "macros": macros,
            "silver_bullet": next((n for n, a, b in SILVER_BULLETS if inside(a, b)), None),
            "opening_range": next((n for n, a, b in OPENING_RANGES if inside(a, b)), None),
            "kill_zone_active": bool(TRADE_ZONES.intersection(zones)), "ny_lunch": lunch,
            "time_distortion": lunch or not (zones or macros), "next_kill_zone": f"{name} in {wait} min"}


# ---------- candles ----------

def body(b):
    return min(b[1], b[4]), max(b[1], b[4])


def window(bars, start, end):
    return bars[bisect.bisect_left(bars, (start,)):bisect.bisect_left(bars, (end,))]


def first_from(bars, ms):
    i = bisect.bisect_left(bars, (ms,))
    return bars[i] if i < len(bars) else None


def hl(rows):
    return (max(b[2] for b in rows), min(b[3] for b in rows)) if rows else (None, None)


def first_take(bars, level, up, since):
    """ms of the first candle from `since` that traded beyond `level`, or None."""
    return next((b[0] for b in window(bars, since, INF) if (b[2] > level if up else b[3] < level)), None)


def gap3(c1, c3):
    """V11 FVG between the BODIES of candles 1 and 3: (side, lo, hi) or None."""
    (lo1, hi1), (lo3, hi3) = body(c1), body(c3)
    return (1, hi1, lo3) if hi1 < lo3 else (-1, hi3, lo1) if lo1 > hi3 else None


def first_gap(rows):
    """(k, side, lo, hi) of the first body FVG in rows (k = candle 3), or None."""
    return next(((k, *g) for k in range(2, len(rows)) if (g := gap3(rows[k - 2], rows[k]))), None)


def opening_gap(bars, longer, shorter, since):
    """NDOG / NWOG: the latest break in trading since `since` (consecutive candles more than `longer` ms apart):
    the close before, the open after, and whether price has traded back to that close since."""
    for i in range(len(bars) - 1, 0, -1):
        if bars[i][0] < since:
            break
        if longer < bars[i][0] - bars[i - 1][0] < shorter:
            c, o = bars[i - 1][4], bars[i][1]
            return {"close": c, "open": o, "size": o - c, "ce": (c + o) / 2, "opened": stamp(bars[i][0]),
                    "filled": any(b[3] <= c <= b[2] for b in bars[i:])}
    return None


# ---------- structure (1.1, 1.2, SECTION 2) ----------

def swings(bars):
    return core.swings(bars, 1)


def bias(bars):
    s = core.structure(bars, 1)
    out = {"bias": {"bull": "BULLISH", "bear": "BEARISH"}.get(s["trend"], "UNCLEAR")}
    for key in ("bos", "mss"):
        if e := s[key]:
            out[key] = f"{'up' if e[0] > 0 else 'down'} through {e[1]} at {stamp(bars[e[2]][0])}"
    return out


def break_level(bars, s):
    """The close beyond which the structure breaks toward s: the last strict swing high (s > 0) / low (s < 0) that
    no later candle closed beyond (a close beyond it = BOS / MSS that way); None when there is none."""
    idx = swings(bars)[0 if s > 0 else 1]
    if not idx:
        return None
    level = bars[idx[-1]][2 if s > 0 else 3]
    return None if any((b[4] - level) * s > 0 for b in bars[idx[-1] + 1:]) else level


def dealing_range(bars, price):
    """SECTION 2: the range from the earlier of the last strict swing high / low to now, and price's place in it."""
    highs, lows = swings(bars)
    if not highs or not lows:
        return None
    hi, lo = hl(bars[min(highs[-1], lows[-1]):])
    if hi <= lo:
        return None
    pct = 100 * (price - lo) / (hi - lo)
    return {"high": hi, "low": lo, "eq": (hi + lo) / 2, "pct": pct,
            "position": "AT EQUILIBRIUM" if 45 <= pct <= 55 else "PREMIUM" if pct > 55 else "DISCOUNT"}


def ote(bars, price):
    """5.6 OTE on the last completed leg, anchored on BODIES: LONG after an up leg (low, then high), SHORT after a
    down leg."""
    highs, lows = swings(bars)
    if not highs or not lows:
        return None
    h, l_ = highs[-1], lows[-1]
    up = l_ < h
    top, bottom = max(bars[h][1], bars[h][4]), min(bars[l_][1], bars[l_][4])
    rng = top - bottom
    if rng <= 0:
        return None
    lv = (lambda f: top - f * rng) if up else (lambda f: bottom + f * rng)
    a, b = sorted((lv(0.618), lv(0.79)))
    return {"side": "LONG" if up else "SHORT", "leg": f"{stamp(bars[min(h, l_)][0])} -> {stamp(bars[max(h, l_)][0])}",
            "anchor_1.0": lv(1.0), "0.618": lv(0.618), "0.705": lv(0.705), "0.79": lv(0.79), "tp1_-0.5": lv(-0.5),
            "tp2_-1.0": lv(-1.0), "in_zone": a <= price <= b}


# ---------- PDA arrays (STEP 2, STEP 6) ----------

def rank(pda):
    return next((r for key, r in RANK if key in pda), None)


def body_fvgs(bars):
    """STEP 2 / 6.2 FVGs from candle BODIES (bull = BISI, bear = SIBI) with the V11 fill check, and inversions."""
    n, out = len(bars), []
    for k in range(2, n):
        g = gap3(bars[k - 2], bars[k])
        if not g:
            continue
        side, lo, hi = g
        later = bars[k + 1:]
        far, near = (lo, hi) if side > 0 else (hi, lo)
        inv = next((j for j, b in enumerate(later) if (b[4] - far) * side < 0), None)
        x = {"dir": side, "lo": lo, "hi": hi, "ce": (lo + hi) / 2, "q25": lo + (hi - lo) / 4,
             "q75": lo + 3 * (hi - lo) / 4, "t": bars[k - 1][0], "k": k,
             "confidence": "HIGH" if n - 1 - k >= 2 else "MED"}
        if inv is None:
            reach = min((b[3] for b in later), default=hi) if side > 0 else max((b[2] for b in later), default=lo)
            pct = round(100 * min(1.0, max(0.0, ((hi - reach) if side > 0 else (reach - lo)) / (hi - lo))))
            x.update({"pda": "bull FVG (BISI)" if side > 0 else "bear FVG (SIBI)", "side": side, "fill%": pct,
                      "status": "INVALID" if pct >= 100 else "PARTIALLY INVALIDATED" if pct > 50 else
                      "CE REACHED" if pct == 50 else "VALID",
                      "bodies_beyond_ce": sum((b[4] - x["ce"]) * side < 0 for b in later),
                      "wick_only": pct > 0 and not any(body(b)[0] < hi and body(b)[1] > lo for b in later)})
        else:
            back = any((b[4] - near) * side > 0 for b in later[inv + 1:])
            x.update(pda=("bear" if side > 0 else "bull") + " inversion FVG", side=-side,
                     status="INVALID" if back else "INVERSION", inverted=stamp(later[inv][0]))
        out.append(x)
    return out


def order_blocks(bars, gaps):
    """6.3: the last opposite-close candle (up to 5 back) before a move that left a body FVG. Level = its OPEN,
    MT = 50% of its body (tolerance); CISD = the first later close beyond the open."""
    out, seen = [], set()
    for g in gaps:
        side, k = g["dir"], g["k"]
        x = next((x for x in range(k - 2, max(-1, k - 8), -1) if (bars[x][4] - bars[x][1]) * side < 0), None)
        if x is None or x in seen:
            continue
        seen.add(x)
        o, mt = bars[x][1], (bars[x][1] + bars[x][4]) / 2
        if any((b[4] - mt) * side < 0 for b in bars[k + 1:]):
            continue  # a body closed beyond 50%: the OB failed
        cisd = next((b[0] for b in bars[x + 1:] if (b[4] - o) * side > 0), None)
        touched = any(((b[3] if side > 0 else b[2]) - o) * side <= 0 for b in bars[k + 1:])
        out.append({"pda": ("bull" if side > 0 else "bear") + " OB", "side": side, "lo": min(o, mt), "hi": max(o, mt),
                    "open": o, "mt": mt, "t": bars[x][0], "cisd_t": cisd,
                    "status": "mitigated" if touched else "valid", "confidence": "HIGH" if cisd else "MED"})
    return out


def swing_points(bars):
    """1.2 institutional swing points with their blocks, oldest first (RULES["swing_point"])."""
    highs, lows = swings(bars)
    out = []
    for side, tops, bottoms, ext, lvl in ((-1, highs, lows, 2, 3), (1, lows, highs, 3, 2)):
        for ci, c in enumerate(tops):
            x = bisect.bisect_left(bottoms, c) - 1
            if x < 0:
                continue
            b = bottoms[x]
            y = bisect.bisect_left(tops, b) - 1
            if y < 0:
                continue
            a, level = tops[y], bars[b][lvl]
            stop = tops[ci + 1] if ci + 1 < len(tops) else len(bars)
            d = next((j for j in range(c + 1, stop) if (bars[j][4] - level) * side > 0), None)
            if d is None:
                continue
            ran = (bars[c][ext] - bars[a][ext]) * side < 0
            near = [j for j in (b - 1, b, b + 1) if 0 <= j < c and (bars[j][4] - bars[j][1]) * side < 0]
            blk = (min(near, key=lambda j: bars[j][3]) if side < 0 else max(near, key=lambda j: bars[j][2])) if near else b
            lo, hi = bars[blk][3], bars[blk][2]
            kind = "breaker" if ran else "mitigation block"
            inv = next((j for j in range(d + 1, len(bars)) if (bars[j][4] > hi if side < 0 else bars[j][4] < lo)), None)
            x = {"type": "STOP RUN / BREAKER" if ran else "FAILURE SWING", "dir": side, "lo": lo, "hi": hi,
                 "extreme": bars[c][ext], "t": bars[d][0], "status": "valid", "confidence": "HIGH"}
            if inv is None:
                x.update(pda=("bull " if side > 0 else "bear ") + kind, side=side, level=level)
            else:
                x.update(pda=("bear " if side > 0 else "bull ") + "inversion " + kind, side=-side,
                         mt=(bars[blk][1] + bars[blk][4]) / 2, inverted=stamp(bars[inv][0]))
            out.append(x)
    return sorted(out, key=lambda x: x["t"])


def rejection_blocks(bars):
    """STEP 2: at a strict swing whose wick is at least half its range, the wick beyond the body (bearish: body top
    to high, bullish: low to body low); left out once a body closes beyond the wick."""
    highs, lows = swings(bars)
    out = []
    for side, idx in ((-1, highs), (1, lows)):
        for i in idx:
            lo_b, hi_b = body(bars[i])
            h, l_ = bars[i][2], bars[i][3]
            lo, hi = (hi_b, h) if side < 0 else (l_, lo_b)
            if h > l_ and hi - lo >= 0.5 * (h - l_) and not any(
                    (b[4] > hi if side < 0 else b[4] < lo) for b in bars[i + 1:]):
                out.append({"pda": ("bear" if side < 0 else "bull") + " rejection block", "side": side, "lo": lo,
                            "hi": hi, "t": bars[i][0], "status": "valid", "confidence": "MED"})
    return out


def suspension_blocks(bars):
    """A candle with a volume imbalance (body gap) below and above it; CE = the middle of the block."""
    out = []
    for i in range(1, len(bars) - 1):
        (l0, h0), (l1, h1), (l2, h2) = body(bars[i - 1]), body(bars[i]), body(bars[i + 1])
        for side, ok, lo, hi in ((1, h0 < l1 and h1 < l2, h0, l2), (-1, l0 > h1 and l1 > h2, h2, l0)):
            if ok:
                out.append({"pda": ("bull" if side > 0 else "bear") + " suspension block", "side": side, "lo": lo,
                            "hi": hi, "ce": (lo + hi) / 2, "t": bars[i][0], "status": "valid", "confidence": "MED"})
    return out


def bprs(gaps):
    """Balanced price ranges: the overlap of a usable bull and bear body FVG; MT = its middle."""
    live = [g for g in gaps if g["status"] in ("VALID", "CE REACHED", "PARTIALLY INVALIDATED")]
    out = []
    for g in live:
        for h in live:
            lo, hi = max(g["lo"], h["lo"]), min(g["hi"], h["hi"])
            if g["side"] > 0 > h["side"] and lo < hi:
                out.append({"pda": "BPR", "side": 0, "lo": lo, "hi": hi, "mt": (lo + hi) / 2,
                            "t": max(g["t"], h["t"]), "status": "valid", "confidence": "MED"})
    return out


def entry_pda(every, sps, bid, s, tol):
    """One direction (s = 1 long, -1 short): the primary PDA and the swing points that can anchor its SL
    (RULES["primary_pda"], RULES["sl_anchor"]) -> (primary or None, anchors)."""
    mine = [x for x in every if x["side"] == s and rank(x["pda"]) and x["status"] in USABLE and
            (x["lo"] <= bid + tol if s > 0 else x["hi"] >= bid - tol)]
    primary = min(mine, key=lambda x: (max(bid - x["hi"], x["lo"] - bid, 0.0), rank(x["pda"])), default=None)
    if primary is None:
        return None, []
    far = primary["lo"] if s > 0 else primary["hi"]  # the SL sits beyond the whole PDA, never inside it
    own = [primary] if "extreme" in primary and "inverted" not in primary else []
    valid = sorted((x for k in SP_FOR[primary["tf"]] for x in sps.get(k, [])[-3:] if x["dir"] == s),
                   key=lambda x: -x["t"])
    return primary, [x for x in own + valid if (far - x["extreme"]) * s > 0]


def deferred(primary, rows, s):
    """5.4.1 rejection: one of the last 3 closed candles wicked into the PDA no deeper than its CE, body outside."""
    if primary is None:
        return False
    lo, hi = primary["lo"], primary["hi"]
    ce = (lo + hi) / 2
    for b in rows[-3:]:
        b_lo, b_hi = body(b)
        if (s > 0 and ce <= b[3] <= hi < b_lo) or (s < 0 and b_hi < lo <= b[2] <= ce):
            return True
    return False


def row(x, now, m5, tol):
    """A PDA as listed in SECTION 3, with its immediate rebalance count (later M5 price points on one level)."""
    out = {"pda": x["pda"], "rank": rank(x["pda"]), "zone": [x["lo"], x["hi"]], "status": x["status"],
           "age_days": (now - x["t"]) / DAY, "confidence": x["confidence"], "t": stamp(x["t"])}
    for key in ("ce", "q25", "q75", "mt", "open", "level", "extreme", "fill%", "bodies_beyond_ce", "wick_only",
                "inverted"):
        if x.get(key) is not None and x.get(key) is not False and not (key == "extreme" and "inverted" in x):
            out[key] = x[key]
    if x.get("cisd_t"):
        out["cisd"] = stamp(x["cisd_t"])
    later = window(m5[-864:], x["t"] + 3 * TF_MIN[x["tf"]] * MIN, INF)
    levels = [x[key] for key in ("lo", "hi", "ce", "mt", "open", "level") if x.get(key) is not None]
    n, level = max((sum(any(abs(v - lv) <= tol for v in b[1:5]) for b in later), lv) for lv in levels)
    if n >= 2:
        out["immediate_rebalance"] = {"level": level, "candles": n}
    return out


# ---------- liquidity (1.3) ----------

def untaken(bars, idx, up):
    nxt = core.first_beyond(bars, up)
    return [(bars[i][2] if up else bars[i][3], bars[i][0]) for i in idx if nxt[i] is None]


def clusters(levels, tol, up):
    """EQH / EQL: untaken swings within tol of each other, at the extreme one."""
    pts, out = sorted(levels, key=lambda x: x[0], reverse=up), []
    while pts:
        group = [p for p in pts if abs(p[0] - pts[0][0]) <= tol]
        if len(group) > 1:
            out.append({"level": pts[0][0], "touches": len(group), "t": [stamp(t) for _, t in group]})
        pts = [p for p in pts if p not in group]
    return out


# ---------- the whole pack ----------

def pack(symbol, m1, m5, m15, h1, bid, ask, now, digits=2, ath=None, week_fvg=None, news=None):
    """Every measurable V11 element for one instrument, JSON-ready. m1..h1: CLOSED Bid candles, oldest first."""
    tf = {"M1": m1, "M5": m5, "M15": m15, "H1": h1}
    for name in ("H4", "D1", "W1"):  # built from H1 like the IC Markets MT5 charts; the forming one left out
        current = core.ny_ms(core.bucket(now, name))
        tf[name] = [g for g in ((core.ny_ms(k), *rest) for k, *rest in core.aggregate(h1, name)) if g[0] != current]
    atr = {k: core.atr(v) for k, v in tf.items() if v}
    tol = 0.00005 * bid  # 1-2 pips on gold: SL buffer, immediate rebalance
    day = session_day(now)
    t_ = lambda minute, d=day: at_et(d, minute)  # noqa: E731
    clock = time_context(now)
    minute = et_minute(now)
    out = {"instrument": symbol, "quote": {"bid": bid, "ask": ask, "spread": ask - bid}, "time": clock,
           "atr14": atr}

    # PRE-ANALYSIS CHECKS (A-C: the candles came back; D: only closed candles are used)
    days, weeks = tf["D1"], tf["W1"]
    prev = days[-1] if days else None
    ranges = [b[2] - b[3] for b in days[-21:-1]]
    adr20 = sum(ranges) / len(ranges) if ranges else None
    ndog = opening_gap(m5, 30 * MIN, DAY, t_(-420))  # this session's daily open (none for a 24/7 symbol)
    nwog = opening_gap(m5, DAY, INF, now - 7 * DAY)
    big = lambda g: bool(g and not g["filled"] and abs(g["size"]) >= atr.get("H1", INF))  # noqa: E731
    top = max([b[2] for b in h1] + ([ath] if ath else []))
    at_ath = bid >= top - 0.25 * atr.get("H1", 0)
    large = bool(prev and adr20 and prev[2] - prev[3] >= 1.5 * adr20)
    btc_block = large and symbol.upper().startswith("BTC") and 570 <= minute < 630
    out["checks"] = {
        "B_C_candles": {k: len(tf[k]) for k in ("D1", "H4", "H1", "M15", "M5", "M1")},
        "D_live_candle": "the forming candle of every timeframe is left out",
        "E_pda_staleness": f"PDAs older than {PDA_MAX_DAYS} days are left out",
        "F_time_distortion": clock["time_distortion"],
        "G_gap_risk": {"large_gap_active": big(ndog) or big(nwog), "ndog": ndog, "nwog": nwog},
        "H_ath": {"ath": top, "at_or_above_ath": at_ath,
                  "source": "whole monthly history" if ath else "the H1 candles only (monthly history failed)"},
        "I_large_range_day": {"prev_day_range": prev and prev[2] - prev[3], "adr20": adr20, "large": large,
                              "btc_no_trade_now": btc_block}}

    # SECTION 1, 2, OTE
    htf = {k: bias(tf[k][-300:]) for k in ("D1", "H4", "H1")}
    d1b, h4b = htf["D1"]["bias"], htf["H4"]["bias"]
    htf["d1_h4_conflict"] = "UNCLEAR" not in (d1b, h4b) and d1b != h4b
    out["htf_bias"] = htf
    pd_ = {k: dealing_range(tf[k][-300:], bid) for k in ("D1", "H4", "H1")}
    out["premium_discount"] = pd_
    otes = {k: ote(tf[k][-300:], bid) for k in ("H1", "M15", "M5")}
    out["ote"] = otes

    # SECTION 3: PDA arrays per timeframe, the nearest 6 within reach (60 days)
    out["pda_arrays"], every, gaps_of = {}, [], {}
    for k in ("D1", "H4", "H1", "M15", "M5", "M1"):
        bars = tf[k][-400:]
        if len(bars) < 5:
            continue
        gaps_of[k] = gaps = body_fvgs(bars)
        items = gaps + order_blocks(bars, gaps) + swing_points(bars) + rejection_blocks(bars) + \
            suspension_blocks(bars) + bprs(gaps)
        reach = max(3 * atr.get(k, 0), atr.get("H1", 0))
        near, seen = [], set()
        for x in items:
            key = (x["pda"], round(x["lo"], digits), round(x["hi"], digits))
            if key in seen or now - x["t"] > PDA_MAX_DAYS * DAY or x["status"] == "INVALID":
                continue
            seen.add(key)
            dist = max(x["lo"] - bid, bid - x["hi"], 0.0)
            if dist <= reach:
                x["tf"] = k
                near.append((dist, rank(x["pda"]) or 9, x))
        near.sort(key=lambda d: d[:2])
        every += [x for *_, x in near]
        out["pda_arrays"][k] = [row(x, now, m5, tol) for *_, x in near[:6]]

    # SECTION 4: the latest institutional swing point per timeframe
    sps = {k: swing_points(tf[k][-300:]) for k in ("D1", "H4", "H1", "M15", "M5", "M1")}
    out["swing_points"] = {k: {"type": v[-1]["type"], "side": "bullish" if v[-1]["dir"] > 0 else "bearish",
                               "block": [v[-1]["lo"], v[-1]["hi"]], "sl_beyond": v[-1]["extreme"],
                               "confirmed": stamp(v[-1]["t"]), "inverted": v[-1].get("inverted")}
                           for k, v in sps.items() if v}

    # liquidity: day / week / sessions, BSL / SSL, EQH / EQL, what was taken since the session opened
    ah, al = hl(window(m5, t_(-300), t_(0)))
    lh, ll = hl(window(m5, t_(120), t_(300)))
    nh, nl = hl(window(m5, t_(420), t_(600)))
    mo_bar = first_from(m5, t_(0))
    mo = mo_bar[1] if mo_bar and mo_bar[0] < t_(5) else None
    start = t_(-360)
    pools = [("PDH", prev and prev[2], 1, start), ("PDL", prev and prev[3], -1, start),
             ("PWH", weeks[-1][2] if weeks else None, 1, start), ("PWL", weeks[-1][3] if weeks else None, -1, start)]
    if now >= t_(0) and ah is not None:
        pools += [("Asian high", ah, 1, t_(0)), ("Asian low", al, -1, t_(0))]
    if now >= t_(300) and lh is not None:
        pools += [("London high", lh, 1, t_(300)), ("London low", ll, -1, t_(300))]
    if now >= t_(600) and nh is not None:
        pools += [("NY AM high", nh, 1, t_(600)), ("NY AM low", nl, -1, t_(600))]
    pools = [p for p in pools if p[1] is not None]
    taken = {n: first_take(m5, lv, side > 0, since) for n, lv, side, since in pools}
    rng_a = ah - al if ah is not None else None
    liq = {"PDH": prev and prev[2], "PDL": prev and prev[3], "PWH": weeks[-1][2] if weeks else None,
           "PWL": weeks[-1][3] if weeks else None, "ny_midnight_open": mo,
           "asian_range": {"high": ah, "low": al, "complete": now >= t_(0),
                           "sd_up": {str(s): ah + s * rng_a for s in (1, 1.5, 2, 2.5)},
                           "sd_down": {str(s): al - s * rng_a for s in (1, 1.5, 2, 2.5)}} if ah is not None else None,
           "london": {"high": lh, "low": ll, "complete": now >= t_(300)} if lh is not None else None,
           "ny_am": {"high": nh, "low": nl, "complete": now >= t_(600)} if nh is not None else None}
    for k in ("D1", "H4", "H1", "M15"):
        bars = tf[k][-300:]
        hs, ls = swings(bars)
        liq[f"BSL_{k}"] = [[p, stamp(t)] for p, t in sorted(x for x in untaken(bars, hs, True) if x[0] > bid)[:3]]
        liq[f"SSL_{k}"] = [[p, stamp(t)] for p, t in sorted((x for x in untaken(bars, ls, False) if x[0] < bid),
                                                             reverse=True)[:3]]
    hs5, ls5 = swings(m5[-600:])
    eq_tol = 0.05 * atr.get("M15", 0)
    liq["EQH"] = clusters(untaken(m5[-600:], hs5, True), eq_tol, True)[:3]
    liq["EQL"] = clusters(untaken(m5[-600:], ls5, False), eq_tol, False)[:3]
    liq["taken_today"] = {n: stamp(t) for n, t in taken.items() if t}
    out["liquidity"] = liq
    swept = {s: [n for n, _, side, _ in pools if side == -s and taken.get(n)] for s in (1, -1)}  # longs: SSL swept

    # 1.4 RTH opening range gaps: the 4:14 PM close (the 16:10 M5 candle) to the 9:30 open, 3 days back and today
    by_t = {b[0]: b for b in m5}
    weekdays = [d for d in (day - timedelta(days=i) for i in range(7)) if d.weekday() < 5]
    orgs = []
    for d, before in zip(weekdays[:4], weekdays[1:5]):
        c, o = by_t.get(at_et(before, 970)), by_t.get(at_et(d, 570))
        if c and o:
            hi, lo = max(c[4], o[1]), min(c[4], o[1])
            orgs.append({"day": d.strftime("%a %m-%d"), "high": hi, "low": lo, "ce": (hi + lo) / 2,
                         "q25": lo + (hi - lo) / 4, "q75": lo + 3 * (hi - lo) / 4})
    out["rth_opening_range_gaps"] = orgs

    # STEP 3: Judas swing, 6:30 AM reference, opening ranges, Silver Bullet, Lunch Macro, PM inversion, day profile
    sess = {}
    since_mid = window(m5, t_(0), INF)
    judas = None
    if ah is not None and mo is not None:
        first = next(((i, b[3] < al) for i, b in enumerate(since_mid) if b[3] < al or b[2] > ah), None)
        if first:
            i, bull = first
            lvl = max(ah, mo) if bull else min(al, mo)
            j = next((j for j in range(i, len(since_mid)) if (since_mid[j][2] > lvl if bull else since_mid[j][3] < lvl)), None)
            seg = since_mid[i:(len(since_mid) if j is None else j + 1)]
            judas = {"type": "BULLISH (short trap)" if bull else "BEARISH (long trap)",
                     "fake_run": ("below the Asian low" if bull else "above the Asian high") + " at " + stamp(since_mid[i][0]),
                     "extreme": hl(seg)[1] if bull else hl(seg)[0],
                     "confirmed": stamp(since_mid[j][0]) if j is not None else None}
    sess["judas_swing"] = judas
    if now >= t_(0):
        until = min(now, t_(390))
        sess["ref_6_30"] = {"until": stamp(until),
                            "bsl_taken": [n for n, _, s, _ in pools if s > 0 and taken.get(n) and taken[n] < until],
                            "ssl_taken": [n for n, _, s, _ in pools if s < 0 and taken.get(n) and taken[n] < until]}
    ors = {}
    for name, a, b in OPENING_RANGES:
        if (name == "Equities OR" and symbol.upper() in ("XAUUSD", "BTCUSD")) or now < t_(a):
            continue  # V11: the Equities OR is for indices only
        rows = window(m1, t_(a), min(t_(b), now))
        e = {"first_candle_bearish": bool(rows) and rows[0][4] < rows[0][1], "first_presented_fvg": None}
        if g := first_gap(rows):
            k, side, lo, hi = g
            ix = bisect.bisect_left(m1, (rows[k - 1][0],))
            a10 = core.atr(m1, 10, ix)
            hs1, ls1 = swings(m1[max(0, ix - 30):ix])
            e.update(first_presented_fvg={"side": "bull" if side > 0 else "bear", "zone": [lo, hi],
                                          "ce": (lo + hi) / 2, "t": stamp(rows[k - 1][0])},
                     opposing_liquidity_taken=[n for n in swept[side] if taken[n] < rows[k - 2][0]],
                     displacement=bool(a10 and rows[k - 1][2] - rows[k - 1][3] >= 2 * a10),
                     tethered_to_swing=bool(ls1 if side > 0 else hs1),
                     ninety_pct_rule=e["first_candle_bearish"] and side > 0)
        ors[name] = e
    sess["opening_ranges"] = ors
    if week_fvg:
        sess["first_presented_fvg_of_week"] = week_fvg
    sbs = {}
    for name, a, b in SILVER_BULLETS:
        if now >= t_(a):
            found = body_fvgs(window(m1, t_(a), min(t_(b), now)))
            g = found[-1] if found else None
            sbs[name] = g and {"fvg": g["pda"], "zone": [g["lo"], g["hi"]], "ce": g["ce"], "status": g["status"],
                               "t": stamp(g["t"])}
    sess["silver_bullet"] = sbs
    am = window(m5, t_(570), t_(600))
    if now >= t_(600) and am:
        bear = am[-1][4] < am[0][1]
        after = window(m5, t_(600), INF)
        hs_, ls_ = swings(after)
        pick = hs_ if bear else ls_
        in_am = lambda names: any(t_(570) <= taken[n] < t_(720) for n in names)  # noqa: E731
        org = next((o for o in orgs if o["day"] == day.strftime("%a %m-%d")), None)
        sess["lunch_macro"] = {
            "am_move_9_30_10": "bearish" if bear else "bullish",
            "target": {"level": after[pick[0]][2] if bear else after[pick[0]][3], "t": stamp(after[pick[0]][0])}
            if pick else None,
            "am_took_both_sides": in_am(swept[1]) and in_am(swept[-1]),
            "org_ce_reached_am": bool(org and any(b[3] <= org["ce"] <= b[2] for b in window(m5, t_(570), t_(720))))}
    if now >= t_(720):
        am_gaps = [g for g in body_fvgs(window(m5, t_(570), t_(720))) if g["dir"] > 0]
        sess["pm_inversion_levels"] = [{"zone": [g["lo"], g["hi"]], "lower_half": [g["lo"], g["ce"]],
                                        "t": stamp(g["t"])} for g in sorted(am_gaps, key=lambda g: -g["hi"])]
    profile = {}
    for part, a, b in (("am", 570, 720), ("lunch", 720, 810), ("pm", 810, 960)):
        rows = window(m5, t_(a), t_(b))
        if rows:
            move, ref = rows[-1][4] - rows[0][1], 0.5 * atr.get("H1", 0)
            profile[part] = {"move": move, "range": hl(rows)[0] - hl(rows)[1], "complete": now >= t_(b),
                             "label": "rally" if move > ref else "drop" if move < -ref else "consolidation"}
    sess["day_profile"] = profile
    out["sessions"] = sess

    # STEP 5: entry-model signals
    models = {}
    lv_of = {n: lv for n, lv, _, _ in pools}
    for name, s in (("LONG", 1), ("SHORT", -1)):
        raid = max((taken[n] for n in swept[s]), default=None)
        e = {"liquidity_raid": swept[s]}
        if raid:
            seg = window(m5, raid - 3 * HOUR, INF)
            st = core.structure(seg, 1)
            brk = [x for x in (st["bos"], st["mss"]) if x and x[0] == s and seg[x[2]][0] > raid]
            fvg = [g for g in body_fvgs(seg) if g["side"] == s and g["t"] > raid and g["status"] in USABLE]
            e["model_2022"] = {"bos_after_raid": bool(brk), "fvg_after_raid": {
                "zone": [fvg[-1]["lo"], fvg[-1]["hi"]], "ce": fvg[-1]["ce"], "status": fvg[-1]["status"]} if fvg else None,
                "ny_kz_7_9_now": 420 <= minute < 540}
            e["turtle_soup"] = [{"pool": n, "level": lv_of[n], "back_inside": (bid - lv_of[n]) * s > 0} for n in swept[s]]
        iofed = None
        for k in ("H1", "M15"):
            for g in gaps_of.get(k, []):
                if g["side"] == s and g["status"] in ("VALID", "CE REACHED") and g["fill%"] > 0:
                    inner = [h for kk in ("M5", "M1") for h in gaps_of.get(kk, []) if h["side"] == s
                             and h["t"] > g["t"] and g["lo"] <= h["lo"] and h["hi"] <= g["hi"]]
                    if inner:
                        iofed = {"outer": f"{k} {g['lo']}-{g['hi']}", "inner": [inner[-1]["lo"], inner[-1]["hi"]],
                                 "t": stamp(inner[-1]["t"])}
        e["iofed"] = iofed
        models[name] = e
    venom = None
    for label, rows in (("M1", m1[-120:]), ("M5", window(m5, start, INF))):
        for k in range(len(rows) - 2, 1, -1):
            sibi = gap3(rows[k - 2], rows[k])
            if not sibi or sibi[0] > 0:
                continue
            for m in (k + 1, k + 2):
                bisi = m < len(rows) and gap3(rows[m - 2], rows[m])
                if bisi and bisi[0] > 0:
                    low = min(b[3] for b in rows[k - 2:m + 1])
                    venom = {"tf": label, "sibi": [sibi[1], sibi[2]], "bisi": [bisi[1], bisi[2]],
                             "entry_at_or_below": rows[m - 1][4], "sl_below": low, "t": stamp(rows[m - 1][0]),
                             "sell_side_taken": low < min((b[3] for b in rows[max(0, k - 22):k - 2]), default=INF)}
                    break
        if venom:
            break
    models["venom_bullish"] = venom
    inv_bull = [x for x in every if "inversion FVG" in x["pda"] and x["side"] > 0 and x["hi"] <= bid + tol]
    models["market_anchor"] = {"at_ath": at_ath, "ssl_swept": swept[1], "bull_inversion_fvg":
                               [(z := min(inv_bull, key=lambda x: bid - x["hi"]))["lo"], z["hi"]] if inv_bull else None}
    six = first_from(m5, t_(360))
    models["model_2"] = {"weekday": et(now).strftime("%A"), "price_6am": six[1] if six and six[0] < t_(365) else None}
    out["entry_models"] = models

    # SECTION 7 checklist, SECTION 9 candidate levels and, for a NO TRADE, what to wait for: per direction
    out["checklist"], out["candidates"], out["wait_for"] = {}, {}, {}
    r = lambda v: round(v, digits)  # noqa: E731
    w1b = bias(tf["W1"][-300:])["bias"] if len(tf["W1"]) > 3 else "UNCLEAR"
    six_price = models["model_2"]["price_6am"]
    h4pd = pd_.get("H4") or {}
    for name, s in (("LONG", 1), ("SHORT", -1)):
        want = "BULLISH" if s > 0 else "BEARISH"
        primary, anchors = entry_pda(every, sps, bid, s, tol)
        o15 = otes.get("M15")
        checks = {
            "M1 HTF bias clear on D1 and H4": d1b == want and h4b != "UNCLEAR",
            "M2 primary PDA active (MED/HIGH)": primary is not None,
            "M3 Kill Zone active": clock["kill_zone_active"],
            "M4 Time Distortion not active": not clock["time_distortion"],
            "S1 " + ("Discount" if s > 0 else "Premium") + " (H4 range)":
                h4pd.get("position") == ("DISCOUNT" if s > 0 else "PREMIUM"),
            "S2 " + ("SSL" if s > 0 else "BSL") + " swept today": bool(swept[s]),
            "S3 CISD in the last 6 h": any(x["pda"].endswith(" OB") and x["side"] == s and x.get("cisd_t")
                                           and now - x["cisd_t"] <= 6 * HOUR for x in every),
            "S4 FVG below CE (fill < 50%)": any(x.get("fill%") is not None and x["side"] == s and x["fill%"] < 50
                                                for x in every),
            "S5 BMS on M15/M5": any(bias(tf[k][-200:])["bias"] == want for k in ("M15", "M5")),
            "S6 swing point TF-valid, beyond the PDA": bool(anchors),
            "S7 OTE 0.618-0.79 reached (M15)": bool(o15 and o15["side"] == name and o15["in_zone"])}
        m = sum(v for k, v in checks.items() if k[0] == "M")
        sup = sum(v for k, v in checks.items() if k[0] == "S")
        ok = {k.split()[0]: v for k, v in checks.items()}  # "M1".."S7" -> passed
        up, word = s > 0, "above" if s > 0 else "below"
        e, found = models[name], []  # SECTION 5: the models whose criteria the data meets (RULES["entry_model"])
        m22 = e.get("model_2022")
        if m22 and m22["bos_after_raid"] and m22["fvg_after_raid"] and m22["ny_kz_7_9_now"]:
            found.append("2022 Model")
        if any(t["back_inside"] for t in e.get("turtle_soup", [])) and ok["S1"] and ok["M3"]:
            found += ["Turtle Soup"] + (["Turtle Soup Deferred"] if deferred(primary, m5, s) else [])
        sb = sess["silver_bullet"].get(clock["silver_bullet"]) if clock["silver_bullet"] else None
        if sb and sb["fvg"].startswith("bull" if up else "bear") and sb["status"] in USABLE and ok["S5"]:
            found.append("Silver Bullet")
        if up and venom and venom["sell_side_taken"] and bid <= venom["entry_at_or_below"]:
            found.append("Venom")
        if up and at_ath and swept[1] and inv_bull:
            found.append("Anchor")
        for or_name, o in sess["opening_ranges"].items():
            fp = o["first_presented_fvg"]
            if fp and fp["side"] == ("bull" if up else "bear") and o["opposing_liquidity_taken"] and \
                    o["displacement"] and o["tethered_to_swing"]:
                found.append("Opening Range PM" if or_name == "PM OR" else "Opening Range")
        if et(now).weekday() == 1 and six_price and (bid - six_price) * s < 0 and primary is not None and w1b == want:
            found.append("Model 2")
        found = list(dict.fromkeys(found))
        cand = None
        if primary is not None:
            level = next((primary[k] for k in ("level", "open", "ce", "mt") if k in primary),
                         primary["hi"] if s > 0 else primary["lo"])
            entry = min(level, bid) if s > 0 else max(level, bid)
            if anchors:
                anchor = anchors[0]
                sl = anchor["extreme"] - s * tol
                beyond = lambda v: v is not None and (v - entry) * s > 0  # noqa: E731
                side_name = "BSL" if s > 0 else "SSL"
                named = [lv for n, lv, side, _ in pools if side == s and not taken.get(n)]
                eqs = [c["level"] for c in liq["EQH" if s > 0 else "EQL"]]
                pools_tf = lambda tfs: [p for k in tfs for p, _ in liq[f"{side_name}_{k}"]]  # noqa: E731
                fvgs = [x["lo"] if s > 0 else x["hi"] for x in every
                        if "FVG" in x["pda"] and x["side"] == -s and x["tf"] not in ("M1", "M5")]
                eq = h4pd.get("eq")
                near = sorted({v for v in named + eqs + pools_tf(("M15", "H1", "H4", "D1")) + fvgs + [eq] if beyond(v)},
                              key=lambda v: (v - entry) * s)
                htf_t = sorted({v for v in [liq["PDH" if s > 0 else "PDL"], liq["PWH" if s > 0 else "PWL"]] + eqs +
                                pools_tf(("H4", "D1")) + ([top] if s > 0 else []) if beyond(v)},
                               key=lambda v: (v - entry) * s)
                deep = h4pd.get("pct") is not None and (h4pd["pct"] < 25 if s > 0 else h4pd["pct"] > 75)
                tp1 = eq if deep and beyond(eq) else (near[0] if near else None)
                if tp1 is not None:
                    tp2 = next((v for v in near if (v - tp1) * s > 0), None)
                    tp3 = next((v for v in htf_t if (v - (tp2 or tp1)) * s > 0), None)
                    rr = (tp1 - entry) / (entry - sl)
                    cand = {"entry_pda": f"{primary['tf']} {primary['pda']} {round(primary['lo'], digits)}-"
                                         f"{round(primary['hi'], digits)}",
                            "entry_zone": [primary["lo"], primary["hi"]], "entry": entry,
                            "entry_type": "limit" if entry == level else "market (level passed)",
                            "sl": sl, "sl_anchor": f"{anchor['type']} extreme {round(anchor['extreme'], digits)}",
                            "tp1": tp1, "tp2": tp2, "tp3": tp3, "rr_tp1": rr, "rr_ok": rr >= 2}
        blocks = [k for k, v in checks.items() if k[0] == "M" and not v]
        if sup < 4:
            blocks.append(f"supporting {sup}/7 < 4")
        if at_ath and s < 0:
            blocks.append("CHECK H: at the ATH, no shorts")
        if btc_block:
            blocks.append("CHECK I: BTCUSD after a large range day, no trade 9:30-10:30 AM")
        if not found:
            blocks.append("SECTION 5: no entry model identified")
        if cand is None:
            blocks.append("no entry / SL / TP anchored on the data")
        elif not cand["rr_ok"]:
            blocks.append("RR below 1:2")
        out["checklist"][name] = {**{k: "✓" if v else "✗" for k, v in checks.items()}, "mandatory": f"{m}/4",
                                  "supporting": f"{sup}/7", "entry_models": found, "blocking": blocks}
        out["candidates"][name] = cand
        wait = []
        if not ok["M1"]:  # against the HTF bias: only a D1 (or an unclear H4) close beyond its last swing turns it
            for k in ("D1", "H4"):
                if (k == "D1" and d1b != want) or (k == "H4" and h4b == "UNCLEAR"):
                    lvl = break_level(tf[k][-300:], s)
                    if lvl is not None:
                        wait.append({"check": "M1", "type": f"close_{word}", "tf": k, "level": lvl,
                                     "what": f"{an(k)} {k} candle closes {word} {r(lvl)}: the {k} bias turns {want}"
                                             + (" (the D1 closes at 17:00 ET)" if k == "D1" else "")})
        elif not (s < 0 and at_ath):  # the side the bias allows (never a short at the ATH): what it still lacks
            if not (ok["M3"] and ok["M4"]):
                zone, at, _ = next_zone(now)
                wait.append({"check": "TIME", "type": "time", "at": at, "name": zone,
                             "what": f"{zone} starts at {stamp(at)} ET (M3 Kill Zone, M4 no Time Distortion)"})
            if not found:
                window_name, at = next_window(now, symbol)
                if all(x.get("at") != at for x in wait):
                    wait.append({"check": "TIME", "type": "time", "at": at, "name": window_name,
                                 "what": f"{window_name} starts at {stamp(at)} ET: a window where a SECTION 5 "
                                         f"entry model can form"})
            if not (ok["S5"] and ok["S6"]) or cand is None or not cand["rr_ok"] or not found:
                lvl = break_level(m5[-300:], s)
                if lvl is not None:
                    wait.append({"check": "S5", "type": f"close_{word}", "tf": "M5", "level": lvl,
                                 "what": f"an M5 candle closes {word} {r(lvl)}: BMS {'up' if up else 'down'} on M5, "
                                         f"a new {'bullish' if up else 'bearish'} swing point (S5 / S6, a closer SL)"})
            if not ok["S2"]:
                side_liq = "SSL" if up else "BSL"
                opp = [(lv, n) for n, lv, side, _ in pools if side == -s and not taken.get(n)] + \
                      [(c["level"], "EQL" if up else "EQH") for c in liq["EQL" if up else "EQH"]] + \
                      [(p_, f"{k} swing {'low' if up else 'high'}") for k in ("M15", "H1") for p_, _ in liq[f"{side_liq}_{k}"]]
                opp = [x for x in opp if (bid - x[0]) * s > 0]  # below the price for a long, above it for a short
                if opp:
                    lvl, pool = max(opp) if up else min(opp)  # the nearest
                    wait.append({"check": "S2", "type": f"trade_{'below' if up else 'above'}", "tf": "M1",
                                 "level": lvl, "name": pool,
                                 "what": f"price trades {'below' if up else 'above'} {r(lvl)} ({pool}): {side_liq} "
                                         f"swept, the opposing run (S2)"})
            if not ok["S1"] and h4pd.get("high") is not None:
                lvl = h4pd["low"] + (0.45 if up else 0.55) * (h4pd["high"] - h4pd["low"])
                if (bid - lvl) * s > 0:
                    wait.append({"check": "S1", "type": f"trade_{'below' if up else 'above'}", "tf": "M1",
                                 "level": lvl, "what": f"price trades {'below' if up else 'above'} {r(lvl)}: "
                                                       f"{'discount' if up else 'premium'} of the H4 range (S1)"})
            if cand is not None and not cand["rr_ok"]:  # the entry where TP1 pays twice the risk, still in the PDA
                e2 = (cand["tp1"] + 2 * cand["sl"]) / 3
                if (e2 - bid) * s < 0 and (e2 - (primary["lo"] if up else primary["hi"])) * s >= 0:
                    wait.append({"check": "RR", "type": f"trade_{'below' if up else 'above'}", "tf": "M1",
                                 "level": e2, "sl": cand["sl"], "tp1": cand["tp1"],
                                 "what": f"price trades {'below' if up else 'above'} {r(e2)}, still inside the "
                                         f"{primary['tf']} {primary['pda']}: the {name} reaches RR 1:2 (entry "
                                         f"{r(e2)}, SL {r(cand['sl'])}, TP1 {r(cand['tp1'])})"})
            if primary is not None:
                far = primary["lo"] if up else primary["hi"]
                ptf = "M5" if primary["tf"] == "M1" else primary["tf"]
                pda = f"{primary['tf']} {primary['pda']} {r(primary['lo'])}-{r(primary['hi'])}"
                wait.append({"check": "INV", "type": f"close_{'below' if up else 'above'}", "tf": ptf, "level": far,
                             "name": pda, "what": f"{an(ptf)} {ptf} candle closes {'below' if up else 'above'} {r(far)}: "
                                                 f"the {pda} fails and the {name} idea is off"})
        out["wait_for"][name] = wait
    out["news_usd_high"] = news
    out["rules"] = RULES
    return clean(out, digits)


def an(tf):
    return "a" if tf.startswith("D") else "an"


# ---------- Telegram alarms on a NO TRADE (main.py arms them from wait_for and checks them every 30 s) ----------

def ends(ms, tf):
    """True when a candle of `tf` (MT5 chart alignment: the day opens 17:00 ET) closes at `ms`."""
    if tf in ("M1", "M5", "M15", "H1"):
        return ms % (TF_MIN[tf] * MIN) == 0
    return core.ny_ms(core.bucket(ms, tf)) == ms


def due(items, m1, m5, since, now):
    """The wait_for items that happened in (since, now]: a price traded beyond its level (the M1 highs / lows, the
    forming candle included), a candle of its timeframe closed beyond it (judged on the M5 candle that ends that
    candle), or its time came."""
    hi, lo = hl([b for b in m1 if b[0] + MIN > since])
    closes = [b for b in m5 if since < b[0] + 5 * MIN <= now]
    out = []
    for x in items:
        kind, lvl = x["type"], x.get("level")
        if kind == "time":
            hit = now >= x["at"]
        elif kind.startswith("trade_"):
            hit = (hi is not None and hi > lvl) if kind == "trade_above" else (lo is not None and lo < lvl)
        else:
            hit = any(ends(b[0] + 5 * MIN, x["tf"]) and (b[4] > lvl if kind == "close_above" else b[4] < lvl)
                      for b in closes)
        if hit:
            out.append(x)
    return out


def sq(x, digits):
    """One alarm in Albanian, for Telegram."""
    up = x["type"].endswith("above")
    lv = f"{x['level']:.{digits}f}" if x.get("level") is not None else ""
    over = "mbi" if up else "nën"
    return {
        "TIME": lambda: f"filloi {x.get('name')} ({stamp(x['at'])[-5:]} ET)",
        "M1": lambda: f"{x['tf']} mbylli {over} {lv} → bias-i {x['tf']} bëhet {'BULLISH' if up else 'BEARISH'}",
        "S5": lambda: f"{x['tf']} mbylli {over} {lv} → BMS {'lart' if up else 'poshtë'} në {x['tf']}, swing point i ri "
                      f"{'bullish' if up else 'bearish'}",
        "S2": lambda: f"çmimi {'kaloi mbi' if up else 'ra nën'} {lv} ({x.get('name')}) → u mor "
                      f"{'BSL' if up else 'SSL'}",
        "S1": lambda: f"çmimi {'u ngjit mbi' if up else 'ra nën'} {lv} → {'premium' if up else 'discount'} i H4",
        "RR": lambda: f"çmimi {'u ngjit mbi' if up else 'ra nën'} {lv} → {x['side']} arrin RR 1:2 (SL "
                      f"{x['sl']:.{digits}f}, TP1 {x['tp1']:.{digits}f})",
        "INV": lambda: f"{x['tf']} mbylli {over} {lv} → {x.get('name')} u thye: kjo ide anulohet",
    }.get(x["check"], lambda: x.get("what", ""))()


def alarm_text(symbol, hits, bid, now, digits, left):
    """The Telegram message of the alarms that went off together for one symbol."""
    zones = [z for z in time_context(now)["kill_zones"] if z in TRADE_ZONES]
    name, _, wait = next_zone(now)
    later = f"{wait // 60}h{wait % 60:02d}m" if wait >= 60 else f"{wait} min"
    kz = "Kill Zone: " + ", ".join(zones) if zones else f"jashtë Kill Zone (e radhës: {name} pas {later})"
    tirana = datetime.fromtimestamp(now / 1000, ZoneInfo("Europe/Tirane")).strftime("%H:%M")
    word = {"XAUUSD": "xau", "BTCUSD": "btc"}.get(symbol.upper(), symbol.lower())
    lines = [f"🔔 {symbol} · V11: ndodhi ajo që prisnim"] + [f"• {x['side']}: {sq(x, digits)}" for x in hits]
    lines.append((f"Bid {bid:.{digits}f} · " if bid else "") + f"{et(now):%H:%M} ET · {tirana} Tiranë · {kz}")
    if left:
        lines.append(f"Alarme të tjera në pritje: {left}")
    lines.append(f"Kthehu te Claude ose Gemini dhe shkruaj {word}.")
    return "\n".join(lines)


def clean(x, digits):
    """Every float rounded to the symbol's digits, through the whole JSON."""
    if isinstance(x, float):
        return round(x, digits)
    if isinstance(x, dict):
        return {k: clean(v, digits) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v, digits) for v in x]
    return x
