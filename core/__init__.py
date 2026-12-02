"""Shared sniper definitions (CLAUDE_CODE_TASK_sniper_context.md = the gold-sniper-entry skill), as pure functions on
IC Markets Bid candles (start_ms, open, high, low, close, volume), oldest first. get_sniper_context uses them, and so
will the sniper bot, so the bot and the operator's Claude see the same numbers. Time = MT5 server time (New York
+ 7h); a trading day is MT5 00:00-24:00. A candle list may end with the forming candle: `closed` counts the others."""
import bisect
import functools
import math
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
MIN = 60_000
MACROS = ("09:33", "11:03", "15:00", "16:00", "17:00", "18:00", "20:20", "22:00", "22:15", "22:40", "22:50")  # ICT, MT5
# The V17 windows, MT5 time, in minutes of the day [from, to): context, never a filter by themselves.
WINDOWS = tuple((name, int(a * 60), int(b * 60)) for name, a, b in (
    ("ICT Asian range", 2, 7), ("Asia session", 1, 9), ("London OR", 8.5, 9), ("London KZ", 9, 12),
    ("London Silver Bullet", 10, 11), ("NY OR", 14, 14.5), ("NY KZ", 14, 17), ("NY AM Silver Bullet", 17, 18),
    ("NY lunch", 19, 20), ("PM OR", 20.5, 21), ("PM Silver Bullet", 21, 22), ("Last Hour", 22, 23))) + tuple(
    (f"ICT macro {m}", int(m[:2]) * 60 + int(m[3:]) - 10, int(m[:2]) * 60 + int(m[3:]) + 10) for m in MACROS)
ZF_WINDOWS = (("Asia", 1, 9), ("London", 9, 12), ("NY", 14, 17))  # zero-float split: Asia session, London KZ, NY KZ
OFFSETS = (-0.20, -0.15, -0.10, -0.07, -0.05, -0.03, 0, 0.05, 0.10, 0.15, 0.20)  # entry offsets e/A
PDA_BARS = 500  # newest candles per timeframe searched for PDAs and structure
NEAREST = 8  # PDAs / swing pools per timeframe, nearest to the bid
REBALANCE = 0.20  # points: candle prices this close to a PDA edge / CE count as an immediate rebalance


def server_time(ms):
    """Clock of the IC Markets MT5 server (New-York-close): New York + 7h all year."""
    return datetime.fromtimestamp(ms / 1000, NY).replace(tzinfo=None) + timedelta(hours=7)


def ny_ms(start, hours=0):
    """ms of an MT5-server time, plus some hours of New York wall clock."""
    return int(((start - timedelta(hours=7)).replace(tzinfo=NY) + timedelta(hours=hours)).timestamp() * 1000)


def bucket(ms, tf):
    """MT5-server start of the H4/D1/W1/MN1 candle holding this moment. The MT5 server runs at New York + 7h,
    so the day opens 17:00 New York and the week Sunday 17:00 New York, as on the IC Markets MT5 charts."""
    s = server_time(ms)
    if tf == "H4":
        return s.replace(hour=s.hour // 4 * 4, minute=0, second=0, microsecond=0)
    day = s.replace(hour=0, minute=0, second=0, microsecond=0)
    if tf == "W1":
        return day - timedelta(days=day.weekday())
    return day.replace(day=1) if tf == "MN1" else day


def aggregate(h1, tf):
    """H4/D1/W1/MN1 candles built from H1, aligned like the IC Markets MT5 charts.
    The oldest group is dropped because it may be partial."""
    groups = []
    for t, o, h, l, c, v in h1:
        key = bucket(t, tf)
        if groups and groups[-1][0] == key:
            _, o0, h0, l0, _, v0 = groups[-1]
            groups[-1] = (key, o0, max(h0, h), min(l0, l), c, v0 + v)
        else:
            groups.append((key, o, h, l, c, v))
    return groups[1:]


def when(ms):
    return f"{server_time(ms):%m-%d %H:%M}"


def windows_at(ms):
    s = server_time(ms)
    minute = s.hour * 60 + s.minute
    return [name for name, a, b in WINDOWS if a <= minute < b]


def true_range(bars, i):
    h, l = bars[i][2], bars[i][3]
    if i:
        c = bars[i - 1][4]
        h, l = max(h, c), min(l, c)
    return h - l


def atr(bars, n=14, end=None):
    """ATR(n): simple mean of the true range of the n candles before index `end` (default: the last n)."""
    end = len(bars) if end is None else end
    tr = [true_range(bars, i) for i in range(max(0, end - n), end)]
    return sum(tr) / len(tr) if tr else 0.0


def swings(bars, k=2):
    """(highs, lows): indexes of the candles whose high (low) is strictly beyond the k candles on each side."""
    highs, lows = [], []
    for i in range(k, len(bars) - k):
        near = bars[i - k:i] + bars[i + 1:i + k + 1]
        if all(b[2] < bars[i][2] for b in near):
            highs.append(i)
        if all(b[3] > bars[i][3] for b in near):
            lows.append(i)
    return highs, lows


def first_beyond(bars, up):
    """Per candle: index of the first later candle that traded beyond its high (up) or low; None = untaken."""
    out, stack = [None] * len(bars), []
    for j, b in enumerate(bars):
        while stack and (b[2] > bars[stack[-1]][2] if up else b[3] < bars[stack[-1]][3]):
            out[stack.pop()] = j
        stack.append(j)
    return out


def fvg_at(bars, k):
    """The wick FVG whose third candle is k: (side +1 bull / -1 bear, lo, hi), or None."""
    a, c = bars[k - 2], bars[k]
    if a[2] < c[3]:
        return 1, a[2], c[3]
    if a[3] > c[2]:
        return -1, c[2], a[3]
    return None


def fvgs(bars, closed):
    """Wick FVGs (c1, c2, c3) whose c3 is closed: dict(side +1 bull / -1 bear, i = c1 index, lo, hi, part = the
    unfilled (lo, hi) or None, status unfilled / partial / filled / inverted, inv = index of the first closed candle
    whose close went beyond the far edge). Fills are checked with every later candle, the forming one too."""
    n, out = len(bars), []
    low_after, high_after = [math.inf] * (n + 1), [-math.inf] * (n + 1)
    for i in range(n - 1, -1, -1):
        low_after[i], high_after[i] = min(low_after[i + 1], bars[i][3]), max(high_after[i + 1], bars[i][2])
    for k in range(2, closed):
        if not (g := fvg_at(bars, k)):
            continue
        side, lo, hi = g
        if side > 0:
            reach = low_after[k + 1]
            part = (lo, hi) if reach >= hi else (lo, reach) if reach > lo else None
        else:
            reach = high_after[k + 1]
            part = (lo, hi) if reach <= lo else (reach, hi) if reach < hi else None
        inv = next((j for j in range(k + 1, closed) if (bars[j][4] < lo if side > 0 else bars[j][4] > hi)), None)
        status = "inverted" if inv is not None else "filled" if part is None else "unfilled" if part == (lo, hi) else "partial"
        out.append({"side": side, "i": k - 2, "lo": lo, "hi": hi, "part": part, "status": status, "inv": inv})
    return out


def displacement(bars, j, n=10):
    """Range of candle j over the ATR(n) of the n candles before it: >= 2 displacement, >= 3 institutional."""
    a = atr(bars, n, j) if j >= n else 0
    return (bars[j][2] - bars[j][3]) / a if a else 0.0


def blocks(bars, closed, k=2):
    """Order blocks and propulsion blocks left by the displacement candles (range >= 2 ATR10), oldest first.
    OB: the last opposite-close candle before a displacement candle that closes beyond the most recent swing (bullish:
    the last down-close candle before a displacement up closing above the last swing high), as its low-high.
    PB: the opposite-close candle right before a displacement candle, as its body.
    dict(kind OB/PB, side, i, j = displacement index, lo, hi, open, mt = 50% of the body, status, broken)."""
    highs, lows = swings(bars[:closed], k)
    out, seen, last, nxt = [], set(), {1: None, -1: None}, {1: 0, -1: 0}
    for j in range(closed):
        for side, idx in ((1, highs), (-1, lows)):  # the most recent swing confirmed before candle j
            while nxt[side] < len(idx) and idx[nxt[side]] + k < j:
                last[side] = idx[nxt[side]]
                nxt[side] += 1
        o, c = bars[j][1], bars[j][4]
        side = (c > o) - (c < o)
        if not side or displacement(bars, j) < 2:
            continue
        opposite = lambda x: (bars[x][4] - bars[x][1]) * side < 0  # noqa: E731
        s = last[side]
        found = []
        if s is not None and (c > bars[s][2] if side > 0 else c < bars[s][3]):
            x = next((x for x in range(j - 1, -1, -1) if opposite(x)), None)
            if x is not None:
                found.append(("OB", x, bars[x][3], bars[x][2]))
        if j and opposite(j - 1) and not (found and found[0][1] == j - 1):
            found.append(("PB", j - 1, min(bars[j - 1][1], bars[j - 1][4]), max(bars[j - 1][1], bars[j - 1][4])))
        for kind, x, lo, hi in found:
            if (kind, x) in seen:
                continue
            seen.add((kind, x))
            status, broken = block_status(bars, closed, side, j, lo, hi)
            out.append({"kind": kind, "side": side, "i": x, "j": j, "lo": lo, "hi": hi, "open": bars[x][1],
                        "mt": (bars[x][1] + bars[x][4]) / 2, "status": status, "broken": broken})
    return out


def block_status(bars, closed, side, j, lo, hi):
    """After candle j: (valid / mitigated = price traded into lo-hi / broken = a close beyond the far side, index)."""
    brk = next((y for y in range(j + 1, closed) if (bars[y][4] < lo if side > 0 else bars[y][4] > hi)), None)
    if brk is not None:
        return "broken", brk
    return ("mitigated" if any((b[3] <= hi if side > 0 else b[2] >= lo) for b in bars[j + 1:]) else "valid"), None


def structure(bars, k=2):
    """Closed candles -> last swing high / low, last BOS (a close beyond the last swing in the trend's direction),
    last MSS/CHoCH (the first close beyond the last swing against the prior trend) and the trend = direction of the
    last break. Events: (side, level, break index, swing index)."""
    highs, lows = swings(bars, k)
    hs, ls = set(highs), set(lows)
    last, used, trend, bos, mss = {1: None, -1: None}, set(), 0, None, None
    for j, b in enumerate(bars):
        if j - k in hs:
            last[1] = j - k
        if j - k in ls:
            last[-1] = j - k
        for side in (1, -1):
            s = last[side]
            if s is None or (side, s) in used:
                continue
            level = bars[s][2] if side > 0 else bars[s][3]
            if (b[4] - level) * side > 0:
                used.add((side, s))
                if trend == -side:
                    mss = (side, level, j, s)
                else:
                    bos = (side, level, j, s)
                trend = side
    return {"trend": {1: "bull", -1: "bear", 0: "unclear"}[trend], "high": highs[-1] if highs else None,
            "low": lows[-1] if lows else None, "bos": bos, "mss": mss}


def day_bias(m15, day, pdh, pdl):
    """Judas / midnight-open bias of the MT5 trading day `day` (datetime 00:00) from CLOSED M15 candles (§3.7)."""
    at = lambda h: ny_ms(day + timedelta(hours=h))  # noqa: E731
    today = [b for b in m15 if at(0) <= b[0] < at(24)]
    asian = [b for b in today if at(2) <= b[0] < at(7)]
    mo = next((b[1] for b in today if b[0] == at(7)), None)
    out = {"bias": "UNCLEAR", "AH": None, "AL": None, "MO": mo, "ssl_taken": False, "bsl_taken": False, "moves": []}
    if not asian or mo is None:
        return out
    ah, al = max(b[2] for b in asian), min(b[3] for b in asian)
    ssl = any(b[3] < pdl for b in today if b[0] < at(7))
    bsl = any(b[2] > pdh for b in today if b[0] < at(7))
    bias, moves = "UNCLEAR", []
    for b in today:
        if b[0] < at(7):
            continue
        ssl = ssl or b[3] < pdl or b[3] < al
        bsl = bsl or b[2] > pdh or b[2] > ah
        c = b[4]
        if bias != "BULLISH" and ssl and c > max(ah, mo):
            bias = "BULLISH"
        elif bias != "BEARISH" and bsl and c < min(al, mo):
            bias = "BEARISH"
        elif bias == "BULLISH" and c < mo or bias == "BEARISH" and c > mo:
            bias = "UNCLEAR"
        else:
            continue
        moves.append((b[0], c, bias))
    return {**out, "bias": bias, "AH": ah, "AL": al, "ssl_taken": ssl, "bsl_taken": bsl, "moves": moves}


def atr_known(m5, m15, n=14):
    """Per M5 candle: ATR(n) of M15 known when it opened (the M15 candles closed by then), None if too few."""
    ends = [b[0] + 15 * MIN for b in m15]
    tr = [true_range(m15, i) for i in range(len(m15))]
    total = [0.0]
    for x in tr:
        total.append(total[-1] + x)
    out = []
    for b in m5:
        x = bisect.bisect_right(ends, b[0])
        out.append((total[x] - total[x - n]) / n if x >= n else None)
    return out


def probe(m5, a5, start, L, sgn, fixed):
    """One test of level L (§3.9) from index `start`: the first candle back within B of L, then measured until
    BREAK (beyond L by more than S) or REV (back RV from the extreme). -> (kind, d, A, test index, end index)."""
    n = len(m5)
    for j in range(start, n):
        a = 1.0 if fixed else a5[j]
        if a and sgn * (L - (m5[j][3] if sgn > 0 else m5[j][2])) >= -(fixed[0] if fixed else 0.2 * a):
            break
    else:
        return None
    b_, rv, s = fixed or (0.2 * a, 0.5 * a, 0.5 * a)
    m = -math.inf
    for q in range(j, n):
        x, y = (m5[q][3], m5[q][2]) if sgn > 0 else (m5[q][2], m5[q][3])
        m = max(m, sgn * (L - x))
        if m > s:  # the break is checked first: a candle hitting both thresholds is a BREAK
            return "BREAK", m, a, j, q
        if sgn * (y - (L - sgn * m)) >= rv:
            return "REV", m, a, j, q
    return None


def zero_float_tests(m5, m15, start=0, fixed=None, k=2):
    """First and second tests of every M5 swing (k=2) from index `start`, closed candles only. fixed = (B, RV, S)
    in points (the points variant), else 0.2 / 0.5 / 0.5 x the ATR14(M15) known at the test.
    -> (first, second): lists of (kind, d/A, MT5 hour of the test)."""
    a5 = None if fixed else atr_known(m5, m15)
    highs, lows = swings(m5, k)
    first, second = [], []
    for sgn, idx in ((1, lows), (-1, highs)):
        for i in idx:
            if i < start:
                continue
            L = m5[i][3] if sgn > 0 else m5[i][2]
            t1 = probe(m5, a5, i + k + 1, L, sgn, fixed)
            if not t1:
                continue
            first.append((t1[0], t1[1] / t1[2], server_time(m5[t1[3]][0]).hour))
            if t1[0] == "REV" and (t2 := probe(m5, a5, t1[4] + 1, L, sgn, fixed)):
                second.append((t2[0], t2[1] / t2[2], server_time(m5[t2[3]][0]).hour))
    return first, second


def quantile(xs, q):
    """Linear interpolation between the sorted values (numpy's default)."""
    xs = sorted(xs)
    pos = q * (len(xs) - 1)
    lo = int(pos)
    return xs[lo] + (xs[min(lo + 1, len(xs) - 1)] - xs[lo]) * (pos - lo)


def entry_row(revs, breaks, e, a_now):
    """Entry at offset e (A units): fill% of the REVs, win% = REV fills / (REV fills + all BREAKs), float d - e."""
    fills = [d - e for d in revs if d >= e]
    avg, top = (sum(fills) / len(fills), max(fills)) if fills else (0.0, 0.0)
    return {"e_A": e, "fill%": round(100 * len(fills) / len(revs), 1) if revs else 0,
            "win%": round(100 * len(fills) / (len(fills) + breaks), 1) if fills or breaks else 0,
            "avg_float_A": round(avg, 3), "max_float_A": round(top, 3),
            "avg_float_pts": round(avg * a_now, 2), "max_float_pts": round(top * a_now, 2)}


def zero_float_block(first, second, a_now, table=True):
    revs = [d for kind, d, _ in first if kind == "REV"]
    breaks = len(first) - len(revs)
    out = {"first_tests": {"n": len(first), "REV": len(revs), "BREAK": breaks},
           "second_tests": {"n": len(second), "REV": sum(kind == "REV" for kind, *_ in second),
                            "BREAK": sum(kind == "BREAK" for kind, *_ in second)}}
    if not revs:
        return out
    qs = {f"p{round(q * 100)}": round(quantile(revs, q), 3) for q in (0.10, 0.25, 0.30, 0.50, 0.75, 0.90)}
    out["d_over_A"] = {**qs, "max": round(max(revs), 3)}
    if table:
        rows = [entry_row(revs, breaks, e, a_now) for e in OFFSETS]
        out["entries"] = {"cols": list(rows[0]), "rows": [list(r.values()) for r in rows]}
    best = entry_row(revs, breaks, qs["p30"], a_now)
    out["recommended"] = {**best, "e_pts": round(qs["p30"] * a_now, 2)}
    return out


def zero_float(m5, m15, a_now, start=0):
    """§3.9 on closed M5 / M15 candles: counts, d/A quantiles, the entry table, e* = p30 and the split by window."""
    first, second = zero_float_tests(m5, m15, start)
    out = zero_float_block(first, second, a_now)
    split = {}
    for name, a, b in ZF_WINDOWS:
        f = [t for t in first if a <= t[2] < b]
        if len(f) >= 30:
            split[name] = zero_float_block(f, [t for t in second if a <= t[2] < b], a_now, table=False)
    return {**out, "by_window": split}


def pending_limit(side, entry, expires, m1, k0, a, ask_offset, tp=None, tp_touch=False, test_minutes=5):
    """A resting limit on M1 candles from index k0 (the first candle after placement). Fills: BUY when Bid low +
    ask_offset <= entry (ask_offset = the spread for an MT5 order price, 0 for a Bid-level entry), SELL when Bid high
    >= entry. First test only, judged on CLOSED candles of test_minutes: one that came within 0.2 a of the entry
    without filling, then a later one 0.5 a away from it -> cancelled at that candle's close. tp_touch: cancel when
    the TP trades first (SELL TP on the Bid + ask_offset).
    -> (status, M1 index of the fill or ms): filled / first test missed / expired / tp touched / pending."""
    buy, span = side == "BUY", test_minutes * MIN
    near, cell, c_hi, c_lo = False, None, 0.0, 0.0
    for k in range(k0, len(m1)):
        t, _, hi, lo, _, _ = m1[k]
        if cell is not None and t // span != cell:  # a test candle closed without a fill
            if near and ((c_hi >= entry + 0.5 * a) if buy else (c_lo <= entry - 0.5 * a)):
                return "first test missed", (cell + 1) * span
            near = near or ((c_lo <= entry + 0.2 * a) if buy else (c_hi >= entry - 0.2 * a))
            cell = None
        if t >= expires:
            return "expired", t
        lo_, hi_ = (lo + ask_offset, hi + ask_offset) if buy else (lo, hi)
        if (lo_ <= entry) if buy else (hi_ >= entry):
            return "filled", k
        if tp_touch and tp is not None and ((hi >= tp) if buy else (lo + ask_offset <= tp)):
            return "tp touched", t
        if cell is None:
            cell, c_hi, c_lo = t // span, hi_, lo_
        else:
            c_hi, c_lo = max(c_hi, hi_), min(c_lo, lo_)
    return "pending", None


def order_status(side, entry, placed, expires, bars, a, spread, now):
    """check_order: a pending MT5 limit since `placed` (ms) on M1 candles (M5 when M1 does not reach back), the
    forming one included: filled (BUY when the Ask = Bid + spread reaches the entry, SELL when the Bid does) /
    first_test_missed (judged on closed M5 candles: within B = 0.2 ATR14(M15) of the entry, then RV = 0.5 ATR away
    without filling: cancel) / expired / untouched."""
    k0 = bisect.bisect_left([b[0] for b in bars], placed)
    status, at = pending_limit(side, entry, expires, bars, k0, a, spread)
    if status == "filled":
        return {"status": "filled", "t": when(bars[at][0])}
    if status == "first test missed":
        return {"status": "first_test_missed", "t": when(at), "rule": "cancel the order"}
    return {"status": "expired" if now >= expires else "untouched"}


# ----- get_sniper_context: everything above, assembled into one compact JSON-ready dict -----

class Frame:
    """One timeframe: candles (the forming one last, if any) and how many are closed."""
    def __init__(self, bars, closed):
        self.bars, self.closed = bars, closed
        self.c = bars[:closed]


def frames(m1, m5, m15, h1, now):
    """M1/M5/M15/H1 as fetched (forming candle last) plus H4/D1/W1/MN1 built from H1 like the MT5 charts."""
    out = {}
    for tf, bars, minutes in (("M1", m1, 1), ("M5", m5, 5), ("M15", m15, 15), ("H1", h1, 60)):
        out[tf] = Frame(bars, len(bars) - (1 if bars and bars[-1][0] + minutes * MIN > now else 0))
    for tf in ("H4", "D1", "W1", "MN1"):
        groups = [(ny_ms(k), *rest) for k, *rest in aggregate(h1, tf)]
        current = ny_ms(bucket(now, tf))
        out[tf] = Frame(groups, len(groups) - (1 if groups and groups[-1][0] == current else 0))
    return out


def context(m1, m5, m15, h1, bid, ask, now, digits=2, lookback_days=20, range_mult=3.0, symbol="XAUUSD",
            order=None, news=None, zf=None):
    """The get_sniper_context JSON (§3). order = (side, entry, placed_ms, expires_ms); news = the news block;
    zf = a cached zero_float result (it only changes when an M5 candle closes)."""
    r = lambda x: None if x is None else round(x, digits)  # noqa: E731
    f = frames(m1, m5, m15, h1, now)
    bid = bid or f["M1"].bars[-1][4]
    ask = ask or bid
    day = bucket(f["M5"].bars[-1][0], "D1")  # the trading day of the newest candle (the last one at weekends)
    at = lambda h, d=day: ny_ms(d + timedelta(hours=h))  # noqa: E731
    start = at(0)
    a = {tf: atr(f[tf].c) for tf in ("H1", "M15", "M5")}
    reach = range_mult * a["H1"]
    m5_today = [b for b in f["M5"].bars if b[0] >= start]

    def taken(p, side, since):
        """Time of the first trade beyond p today (M5, from `since`), or False."""
        b = next((b for b in m5_today if b[0] >= since and (b[2] > p if side == "BSL" else b[3] < p)), None)
        return f"{server_time(b[0]):%H:%M}" if b else False

    def group(tf, key_ms):
        g = f[tf].bars
        x = next((x for x in range(len(g) - 1, -1, -1) if g[x][0] <= key_ms), None)
        return (g[x] if x is not None else None), (g[x - 1] if x else None)

    today, prev = group("D1", start)
    week, prev_week = group("W1", ny_ms(bucket(start, "W1")))
    _, prev_month = group("MN1", ny_ms(bucket(start, "MN1")))

    def session(a_h, b_h, d=day):
        inside = [b for b in f["M5"].bars if at(a_h, d) <= b[0] < at(b_h, d)]
        if not inside:
            return None
        return {"H": r(max(b[2] for b in inside)), "L": r(min(b[3] for b in inside)), "done": now >= at(b_h, d)}

    prev_day = bucket(prev[0], "D1") if prev else None
    sessions = {"asian": session(2, 7), "london_kz": session(9, 12), "ny_kz": session(14, 17),
                "prev_ny_kz": session(14, 17, prev_day) if prev_day else None}
    mo = next((b[1] for b in f["M5"].bars if b[0] == at(7)), None)
    levels = {"day_open": r(today[1]) if today else None, "day_high": r(today[2]) if today else None,
              "day_low": r(today[3]) if today else None, "midnight_open": r(mo),
              "PDH": r(prev[2]) if prev else None, "PDL": r(prev[3]) if prev else None,
              "PWH": r(prev_week[2]) if prev_week else None, "PWL": r(prev_week[3]) if prev_week else None,
              "PMH": r(prev_month[2]) if prev_month else None, "PML": r(prev_month[3]) if prev_month else None,
              "sessions": sessions}

    # pools: named levels, untaken swings, equal highs / lows, round numbers
    pools = []
    named = [("PDH", "BSL", prev and prev[2], start), ("PDL", "SSL", prev and prev[3], start),
             ("PWH", "BSL", prev_week and prev_week[2], start), ("PWL", "SSL", prev_week and prev_week[3], start),
             ("PMH", "BSL", prev_month and prev_month[2], start), ("PML", "SSL", prev_month and prev_month[3], start)]
    for name, key, end in (("Asian", "asian", 7), ("London KZ", "london_kz", 12), ("NY KZ", "ny_kz", 17)):
        if (s := sessions[key]) and s["done"]:
            named += [(f"{name} H", "BSL", s["H"], at(end)), (f"{name} L", "SSL", s["L"], at(end))]
    if s := sessions["prev_ny_kz"]:
        named += [("prev NY KZ H", "BSL", s["H"], start), ("prev NY KZ L", "SSL", s["L"], start)]
    for name, side, p, since in named:
        if p is not None:
            pools.append({"pool": name, "p": r(p), "side": side, "taken": taken(p, side, since)})

    @functools.cache
    def swing_pools(tf, minutes):
        """Swings untaken now or taken today: (price, side, swing time, taken time or False)."""
        fr, out = f[tf], []
        highs, lows = swings(fr.c)
        for side, idx, up in (("BSL", highs, True), ("SSL", lows, False)):
            nxt = first_beyond(fr.bars, up)
            for i in idx:
                p, j = fr.bars[i][2 if up else 3], nxt[i]
                if j is None:
                    out.append((p, side, fr.bars[i][0], False))
                elif fr.bars[j][0] + minutes * MIN > start:
                    since = max(start, fr.bars[i][0] + minutes * MIN)
                    base = fr.bars if tf == "M1" else m5_today
                    b = next((b for b in base if b[0] >= since and (b[2] > p if up else b[3] < p)), None)
                    if b:
                        out.append((p, side, fr.bars[i][0], f"{server_time(b[0]):%H:%M}"))
        return out

    runs = [(x["taken"], x["pool"], x["p"]) for x in pools if x["taken"]]
    merged = {}  # (price, side) -> the swing pool: the same high on M5 and M15 is one pool
    for tf, minutes in (("M5", 5), ("M15", 15), ("H1", 60), ("H4", 240)):
        found = swing_pools(tf, minutes)
        runs += [(tk, f"{tf} swing {'high' if side == 'BSL' else 'low'}", r(p)) for p, side, _, tk in found if tk]
        near = sorted((x for x in found if not x[3] and abs(x[0] - bid) <= reach), key=lambda x: abs(x[0] - bid))
        for p, side, t, _ in near[:NEAREST]:
            pool = merged.setdefault((p, side), {"pool": f"swing {'high' if side == 'BSL' else 'low'}", "p": r(p),
                                                 "side": side, "tfs": [], "t": when(t), "taken": False})
            pool["tfs"].append(tf)
    pools += merged.values()

    tol = max(0.30, 0.05 * a["M15"])
    members = []  # one entry per price point: the same high on M15, M5 and M1 counts once
    for tf, minutes in (("M15", 15), ("M5", 5), ("M1", 1)):
        for p, side, t, tk in swing_pools(tf, minutes):
            if not any(m[0] == p and m[1] == side and m[2] < t + minutes * MIN and t < m[2] + m[5] * MIN for m in members):
                members.append((p, side, t, tk, tf, minutes))
    for side in ("BSL", "SSL"):
        pts = sorted((m for m in members if m[1] == side), key=lambda m: m[0], reverse=side == "BSL")
        while pts:
            anchor = pts[0][0]  # the extreme: highest high / lowest low
            cluster = [m for m in pts if abs(m[0] - anchor) <= tol]
            pts = pts[len(cluster):]
            if len(cluster) < 2:
                continue
            name = "EQH" if side == "BSL" else "EQL"
            tk = cluster[0][3]
            if tk:
                runs.append((tk, name, r(anchor)))
            elif abs(anchor - bid) <= reach:
                pools.append({"pool": name, "p": r(anchor), "side": side, "n": len(cluster),
                              "tfs": sorted({m[4] for m in cluster}), "t": sorted(when(m[2]) for m in cluster),
                              "taken": tk})
    rounds = [x * 50 for x in range(math.ceil((bid - reach) / 50), math.floor((bid + reach) / 50) + 1)]
    for p in rounds:
        side = "BSL" if p > bid else "SSL"
        pools.append({"pool": "round", "p": r(p), "side": side, "taken": taken(p, side, start)})
    pools = sorted((x for x in pools if abs(x["p"] - bid) <= reach), key=lambda x: abs(x["p"] - bid))
    today_ = f"{day:%m-%d} "

    def pool_text(x):
        """One line per pool: name, price, [xN members], [timeframes], [swing times], taken HH:MM / untaken."""
        times = x.get("t", [])
        parts = [x["pool"], f"{x['p']:.{digits}f}", f"x{x['n']}" if "n" in x else "", "/".join(x.get("tfs", [])),
                 ",".join(t.removeprefix(today_) for t in ([times] if isinstance(times, str) else times)),
                 f"taken {x['taken']}" if x["taken"] else "untaken"]
        return " ".join(part for part in parts if part)
    by_run = {}  # the same price taken at the same time: one run with all its names
    for t, name, p in runs:
        by_run.setdefault((t, p), []).append(name)

    # PDAs per timeframe
    def touches(level, after):
        """Candle price points (OHLC of M1, or M5 before the M1 history) after `after` within REBALANCE of level."""
        base = f["M1"].bars if f["M1"].bars and f["M1"].bars[0][0] <= after else f["M5"].bars
        x = bisect.bisect_left([b[0] for b in base], after)
        return sum(abs(v - level) <= REBALANCE for b in base[x:] for v in b[1:5])

    def dist(lo, hi):
        return 0.0 if lo <= bid <= hi else min(abs(bid - lo), abs(bid - hi))

    pdas, strong_htf, strong_ltf, disp = {}, [], [], {}
    for tf, minutes in (("H4", 240), ("H1", 60), ("M15", 15), ("M5", 5), ("M1", 1)):
        fr = f[tf]
        cut = max(0, len(fr.bars) - PDA_BARS)
        bars, closed = fr.bars[cut:], fr.closed - cut
        items = []
        for g in fvgs(bars, closed):
            lo, hi = g["part"] if g["part"] else (g["lo"], g["hi"])
            d = dist(lo, hi)
            if d > reach:
                continue
            size = g["hi"] - g["lo"]
            item = {"pda": f"{'bull' if g['side'] > 0 else 'bear'} FVG", "zone": [r(g["lo"]), r(g["hi"])],
                    "ce": r(g["lo"] + size / 2), "q": [r(g["lo"] + size / 4), r(g["lo"] + 3 * size / 4)],
                    "unfilled": g["part"] and [r(lo), r(hi)], "status": g["status"], "t": when(bars[g["i"]][0])}
            if g["inv"] is not None:
                item["inverted_at"] = when(bars[g["inv"]][0])
            elif not g["part"]:
                pass
            elif tf in ("H1", "M15"):
                strong_htf.append((lo, hi, g["side"], f"{tf} {item['pda']} {item['t']}"))
            elif tf in ("M5", "M1"):
                strong_ltf.append((lo, hi, g["side"], f"{tf} {item['pda']} {item['t']}"))
            items.append((d, item, (g["lo"], item["ce"], g["hi"]), bars[g["i"] + 2][0] + minutes * MIN))
        for b in blocks(bars, closed):
            up = b["side"] > 0
            name = f"{'bull' if up else 'bear'} {b['kind']}"
            item = {"pda": name, "zone": [r(b["lo"]), r(b["hi"])], "open": r(b["open"]), "mt": r(b["mt"]),
                    "status": b["status"], "t": when(bars[b["i"]][0])}
            if b["status"] == "broken":
                item["broken_at"] = when(bars[b["broken"]][0])
                if b["kind"] == "OB":  # a broken OB is a breaker, with the opposite role
                    item["pda"] = f"{'bear' if up else 'bull'} breaker (was {name})"
            d = dist(b["lo"], b["hi"])
            if d > reach:
                continue
            if b["kind"] == "OB" and b["status"] != "broken" and tf in ("M5", "M1"):
                strong_ltf.append((b["lo"], b["hi"], b["side"], f"{tf} {name} {item['t']}"))
            items.append((d, item, (b["lo"], b["mt"], b["hi"]), bars[b["j"]][0] + minutes * MIN))
        items.sort(key=lambda x: x[0])
        for _, item, lv, after in items[:NEAREST]:
            if reb := [[r(v), n] for v in lv if (n := touches(v, after)) >= 2]:
                item["rebalance"] = reb
        pdas[tf] = [item for _, item, _, _ in items[:NEAREST]]
        disp[tf] = [[when(bars[j][0]), "up" if bars[j][4] > bars[j][1] else "down", round(x, 3)]
                    for j in range(closed) if (x := displacement(bars, j)) >= 2][-3:]
    strong = []
    for lo1, hi1, side1, m1_ in strong_htf:
        for lo2, hi2, side2, m2_ in strong_ltf:
            if max(lo1, lo2) <= min(hi1, hi2):
                lo, hi = max(lo1, lo2), min(hi1, hi2)
                strong.append((dist(lo, hi), {"zone": [r(lo), r(hi)], "members": [m1_, m2_]}))
    strong = [z for _, z in sorted(strong, key=lambda x: x[0])[:NEAREST]]

    # structure, premium / discount, bias
    def event(fr, e):
        return e and ["up" if e[0] > 0 else "down", r(e[1]), when(fr[e[2]][0])]

    struct = {}
    for tf in ("D1", "H4", "H1", "M15", "M5"):
        c = f[tf].c[-PDA_BARS:]
        s = structure(c)
        struct[tf] = {"trend": s["trend"],
                      "high": s["high"] is not None and [r(c[s["high"]][2]), when(c[s["high"]][0])] or None,
                      "low": s["low"] is not None and [r(c[s["low"]][3]), when(c[s["low"]][0])] or None,
                      "bos": event(c, s["bos"]), "mss": event(c, s["mss"])}

    def position(lo, hi):
        return round(100 * (bid - lo) / (hi - lo), 1) if lo is not None and hi is not None and hi > lo else None

    h4 = f["H4"].c
    h4_hi, h4_lo = swings(h4)
    dealing = (h4[h4_lo[-1]][3], h4[h4_hi[-1]][2]) if h4_lo and h4_hi else (None, None)
    days = f["D1"].bars
    pd_ = {"today": position(today and today[3], today and today[2]),
           "prev_day": position(prev and prev[3], prev and prev[2]),
           "h4_dealing_range": {"pos": position(*dealing), "L": r(dealing[0]), "H": r(dealing[1])},
           "week": position(week and week[3], week and week[2])}
    for n in (20, 40, 60):
        lo, hi = min(b[3] for b in days[-n:]), max(b[2] for b in days[-n:])
        pd_[f"ipda{n}"] = {"pos": position(lo, hi), "H": r(hi), "L": r(lo), "days": len(days[-n:])}
    bias = day_bias(f["M15"].c, day, prev[2], prev[3]) if prev else {"bias": "UNCLEAR", "moves": []}
    bias = {**{k: (r(v) if isinstance(v, float) else v) for k, v in bias.items() if k != "moves"},
            "moves": [{"t": when(t), "close": r(c), "bias": b} for t, c, b in bias["moves"]]}

    last_m1 = f["M1"].bars[-1][0]
    out = {
        "meta": {"symbol": symbol, "bid": r(bid), "ask": r(ask), "spread": r(ask - bid), "time": when(now),
                 "last_m1": when(last_m1), "market_open": now - last_m1 <= 5 * MIN,
                 "window": windows_at(now) or ["none"], "trading_day": f"{day:%m-%d}"},
        "atr": {"H1": r(a["H1"]), "M15": r(a["M15"]), "M5": r(a["M5"]),
                "ADR5": r(sum(b[2] - b[3] for b in f["D1"].c[-5:]) / max(1, len(f["D1"].c[-5:])))},
        "levels": levels, "pools": [pool_text(x) for x in pools], "pdas": pdas, "displacement": disp, "strong_zones": strong,
        "structure": struct, "premium_discount": pd_, "day_bias": bias,
        "runs_today": [f"{'/'.join(dict.fromkeys(names))} {p} {t}" for (t, p), names in sorted(by_run.items())],
        "zero_float": zf if zf is not None else zero_float_now(f, lookback_days),
        "news": news or {"news_status": "unavailable"},
    }
    if order:
        side, entry, placed, expires = order
        base = "M1" if f["M1"].bars and f["M1"].bars[0][0] <= placed else "M5"
        bars = f[base].bars
        a_placed = atr_known([(placed,)], f["M15"].c)[0] or a["M15"]  # ATR14(M15) known when the order was placed
        out["order_check"] = {**order_status(side, entry, placed, expires, bars, a_placed, ask - bid, now), "candles": base}
    return out


def zero_float_now(f, lookback_days):
    """zero_float on the closed M5 of the last `lookback_days` trading days, at the current ATR14(M15)."""
    m5 = f["M5"].c
    dates = sorted({bucket(b[0], "D1") for b in m5})[-lookback_days:]
    start = bisect.bisect_left([b[0] for b in m5], ny_ms(dates[0])) if dates else 0
    a_now = atr(f["M15"].c)
    zf = zero_float(m5, f["M15"].c, a_now, start)
    return {"lookback": f"{when(m5[start][0])} → {when(m5[-1][0])}" if m5 else None, "A_now": round(a_now, 2), **zf}
