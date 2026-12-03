"""Strategy v1, "sweep -> displacement -> first FVG retest" (docs/TASK_bot.md §3), built on core/.
detect() walks the closed M5 candles in time order and returns the limit orders the rules place. Each decision uses
only the candles closed by then, so the backtest and the live hybrid mode run the same code and get the same orders."""
import bisect
import heapq
import math
from collections import Counter
from dataclasses import dataclass
from datetime import timedelta

import core

MIN = core.MIN
TF_MS = {"M5": 5 * MIN, "M15": 15 * MIN}
# fill-time filters, MT5 hours [from, to): KZ = London 09-12 + NY 14-17; all_day = all but NY lunch and 23:00-01:00
TIME_FILTERS = {"kz": ((9, 12), (14, 17)), "kz+07-09": ((7, 12), (14, 17)), "all_day": ((1, 19), (20, 23)),
                "all_day_lunch_18_2030": ((1, 18), (20.5, 23))}  # H7: the lunch widened to 18:00-20:30
NEWS_TIMES = ((15, 15), (15, 30), (17, 0))  # MT5, weekdays: the US data times


@dataclass(frozen=True)
class Params:
    """Defaults first; the variants of §3 in the comments."""
    fvg_tf: str = "M5"  # entry FVG timeframe {M5, M15}
    e: float = 0.0  # entry shift into the zone, x ATR14(M15) {-0.10, 0, 0.10, 0.25}
    expiry_min: int = 120  # {60, 120, 240}
    tp_touch_cancel: bool = False  # cancel when the TP trades before the fill {off, on}
    sl_mode: str = "fvg"  # beyond {fvg: the FVG far edge, x: X}
    sl_max: float = 1.5  # skip when the SL is farther than this x ATR14(M15) {1.5, 2.0}
    exit: str = "A"  # {A: TP 2R, B: 50% at 1R then SL to BE, rest at 3R, C: the nearest opposing pool if >= 1.5R}
    time_filter: str = "kz"  # on the fill time {kz, kz+07-09, all_day}
    bias: str = "none"  # {none, judas: only the day bias direction, dol: judas + counter-bias once its pool is taken}
    news: str = "tag"  # fills within 30 min of the US data times {tag, exclude}
    first_test_tf: str = "M1"  # v1.1: M5 = the first test judged on closed M5 candles
    leg_half: bool = False  # H5: BUY only when the FVG bottom is <= 50% of the leg X -> highest high (SELL mirror)
    sweep_type: str = "any"  # H1a "wick": the breaching M5 closes back inside the level; H1b "tbs": it closes
    #                          beyond and the next M5 closes back inside (the sweep starts then)
    no_wall: bool = False  # H2: no untouched opposite H1/H4 FVG between the entry and the TP
    crt_bias: bool = False  # H3: yesterday's CRT of the day before's low / high decides BUY-only / SELL-only
    bid_levels: bool = False  # v1.1: True = every level in Bid for both sides, MT5 prices = BUY entry + spread,
    #                           SELL SL / TP + spread (v1: a BUY limit filled on the Ask at the Bid-level entry)
    spread: float = 0.15  # Ask = Bid + spread
    commission: float = 0.07  # points per round turn (USD 7 per lot of 100 oz)
    slippage: float = 0.05  # on stop exits


def in_windows(ms, windows):
    s = core.server_time(ms)
    hour = s.hour + s.minute / 60
    return any(a <= hour < b for a, b in windows)


def news_tagged(ms):
    s = core.server_time(ms)
    if s.weekday() >= 5:
        return False
    minutes = s.hour * 60 + s.minute
    return any(abs(minutes - (h * 60 + m)) <= 30 for h, m in NEWS_TIMES)


def seek_destroy_blackouts(m5):
    """H6 Seek & Destroy: on an MT5 day whose 09:00-12:00 traded beyond both the Asian range high and low (02:00-07:00),
    no fills 14:00-18:00. -> [(from_ms, to_ms)]: known at 12:00, so causal for every fill it blocks."""
    days = {}
    for b in m5:
        s = core.server_time(b[0])
        x = days.setdefault(s.replace(hour=0, minute=0, second=0, microsecond=0), {})
        for key, a, z in (("asian", 2, 7), ("london", 9, 12)):
            if a <= s.hour < z:
                hl = x.get(key)
                x[key] = (max(hl[0], b[2]), min(hl[1], b[3])) if hl else (b[2], b[3])
    return [(core.ny_ms(d + timedelta(hours=14)), core.ny_ms(d + timedelta(hours=18))) for d, x in sorted(days.items())
            if "asian" in x and "london" in x and x["london"][0] > x["asian"][0] and x["london"][1] < x["asian"][1]]


def trading_days(h1):
    """Closed H1 -> [(MT5 date, high, low, {session: (high, low)})] for Asian 02-07, London KZ 09-12, NY KZ 14-17."""
    days = {}
    for b in h1:
        s = core.server_time(b[0])
        d = s.replace(hour=0, minute=0, second=0, microsecond=0)
        x = days.setdefault(d, [b[2], b[3], {}])
        x[0], x[1] = max(x[0], b[2]), min(x[1], b[3])
        for name, a, z in (("Asian", 2, 7), ("London KZ", 9, 12), ("NY KZ", 14, 17)):
            if a <= s.hour < z:
                hl = x[2].get(name)
                x[2][name] = (max(hl[0], b[2]), min(hl[1], b[3])) if hl else (b[2], b[3])
    return [(d, *v) for d, v in sorted(days.items())]


def pool_events(days, m15):
    """Pools as they become known: (from_ms, seq, pool). A pool is a dict: name, side BSL/SSL, p, until (ms)."""
    starts = [core.ny_ms(d) for d, *_ in days]
    at = lambda i, h: core.ny_ms(days[i][0] + timedelta(hours=h)) if i < len(days) else math.inf  # noqa: E731
    out = []

    def add(t, name, side, p, until):
        out.append((t, len(out), {"name": name, "side": side, "p": p, "until": until, "t": t}))

    for i, (d, hi, lo, sessions) in enumerate(days):
        nxt = starts[i + 1] if i + 1 < len(days) else math.inf
        if i:
            add(starts[i], "PDH", "BSL", days[i - 1][1], nxt)
            add(starts[i], "PDL", "SSL", days[i - 1][2], nxt)
        for name, h in (("Asian", 7), ("London KZ", 12)):
            if name in sessions:
                add(at(i, h), f"{name} H", "BSL", sessions[name][0], nxt)
                add(at(i, h), f"{name} L", "SSL", sessions[name][1], nxt)
        if "NY KZ" in sessions:  # the previous NY KZ until the next one ends
            add(at(i, 17), "prev NY KZ H", "BSL", sessions["NY KZ"][0], at(i + 1, 17))
            add(at(i, 17), "prev NY KZ L", "SSL", sessions["NY KZ"][1], at(i + 1, 17))
    index = {d: i for i, (d, *_) in enumerate(days)}
    highs, lows = core.swings(m15)
    for side, idx, col in (("BSL", highs, 2), ("SSL", lows, 3)):
        for i in idx:
            day = index.get(core.bucket(m15[i][0], "D1"))
            if day is not None and i + 2 < len(m15):  # untaken M15 swings of the last 2 trading days
                until = starts[day + 2] if day + 2 < len(starts) else math.inf
                add(m15[i + 2][0] + 15 * MIN, f"M15 swing {'high' if side == 'BSL' else 'low'}", side, m15[i][col], until)
    out.sort(key=lambda x: (x[0], x[1]))
    return out, index, starts


def limit_levels(buy, zlo, zhi, far, a, spread, p):
    """v1 entry / SL / risk of a limit at an FVG zone: (entry, stop, risk), or why there is none. far = the level
    the SL goes beyond (the FVG far edge, or X)."""
    sgn = 1 if buy else -1
    entry = zhi - p.e * a if buy else zlo + p.e * a  # the near edge; e > 0 = deeper into the zone
    stop = far - sgn * (spread + 0.25 * a)
    risk = (entry - stop) * sgn
    if risk <= 0:
        return "SL not beyond the entry"
    if risk > p.sl_max * a:
        return "SL too far"
    if risk < 0.3 * a:
        return "SL too close"
    return entry, stop, risk


def htf_gaps(h1):
    """H1 and H4 (MT5-aligned, from H1) wick FVGs: (c3 close ms, side, lo, hi), oldest first."""
    h4 = [(core.ny_ms(k), *rest) for k, *rest in core.aggregate(h1, "H4")]
    out = []
    for bars, minutes in ((h1, 60), (h4, 240)):
        for k in range(2, len(bars)):
            if g := core.fvg_at(bars, k):
                out.append((bars[k][0] + minutes * MIN, *g))
    return sorted(out)


def crt_side(prev, before, prev_close):
    """H3: yesterday (prev) against the day before (before), as (high, low): took its low and closed above it ->
    BUY, closed below it -> SELL; took its high and closed below -> SELL, above -> BUY. None when the two disagree or
    nothing was taken."""
    votes = set()
    if prev_close is None:
        return None
    if prev[1] < before[1] and prev_close != before[1]:
        votes.add("BUY" if prev_close > before[1] else "SELL")
    if prev[0] > before[0] and prev_close != before[0]:
        votes.add("SELL" if prev_close < before[0] else "BUY")
    return votes.pop() if len(votes) == 1 else None


def detect(m5, m15, h1, p=Params(), spread=None, stats=None, trace=None, taken_log=None):
    """Closed M5 / M15 / H1 candles -> the orders strategy v1 places, oldest first. spread: the live spread (default
    p.spread). stats: a Counter of how each sweep ended; trace: a list that gets every ended sweep; taken_log: a
    list that gets every pool taken, as (M5 candle open ms, side, name, level)."""
    spread = p.spread if spread is None else spread
    stats = Counter() if stats is None else stats
    n = len(m5)
    if n < 20 or not m15 or not h1:
        return []
    t5 = [b[0] for b in m5]
    a15 = core.atr_known([(b[0] + 5 * MIN, *b[1:]) for b in m5], m15)  # ATR14(M15) known when each M5 candle closes
    disp = [core.displacement(m5, j) if j >= 10 else 0.0 for j in range(n)]
    sh, sl_ = core.swings(m5)
    swing_at = {i: 1 for i in sh} | {i: (-1 if i not in sh else 0) for i in sl_}  # 0 = both: high and low
    days = trading_days(h1)
    events, day_index, starts = pool_events(days, m15)
    tf_bars = m5 if p.fvg_tf == "M5" else m15
    gaps = []  # entry-zone candidates: (c3 close ms, side, lo, hi, c1 ms)
    for k in range(2, len(tf_bars)):
        if g := core.fvg_at(tf_bars, k):
            gaps.append((tf_bars[k][0] + TF_MS[p.fvg_tf], *g, tf_bars[k - 2][0]))
    gap_t = [g[0] for g in gaps]
    m15_end = [b[0] + 15 * MIN for b in m15]
    walls = htf_gaps(h1) if p.no_wall else []
    closes = {}  # MT5 day -> its last H1 close (H3)
    for b in h1:
        closes[core.bucket(b[0], "D1")] = b[4]
    pending = {}  # H1b: a breach that closed beyond, waiting for the next close

    pools = {"BSL": [], "SSL": []}  # heaps: BSL lowest first, SSL highest first
    m5_swings = {1: [], -1: []}  # untaken confirmed M5 swings for EQH / EQL: heaps like the pools
    seq = [len(events)]
    sweeps = {"BUY": None, "SELL": None}
    orders = []
    ev = 0

    def push(pool):
        seq[0] += 1
        heapq.heappush(pools[pool["side"]], ((pool["p"] if pool["side"] == "BSL" else -pool["p"]), seq[0], pool))

    def live_pools(side, now):
        heap = pools[side]
        while heap and heap[0][2]["until"] <= now:
            heapq.heappop(heap)
        return heap

    def day_of(ms):
        return day_index.get(core.bucket(ms, "D1"))

    def place(s, zone, j):
        """The limit order of an armed sweep at the close of candle j, or why there is none."""
        buy, sgn = s["side"] == "BUY", (1 if s["side"] == "BUY" else -1)
        t, c, a = t5[j], m5[j][4], a15[j]
        _, _, zlo, zhi, c1 = zone
        if not a:
            return "no ATR"
        if zlo <= c <= zhi:
            return "price inside the zone"
        if p.leg_half:  # H5 (2022 model): the FVG in the discount (BUY) / premium (SELL) of the leg X -> extreme so far
            leg = m5[s["xj"]:j + 1]
            mid = (s["x"] + (max(b[2] for b in leg) if buy else min(b[3] for b in leg))) / 2
            if (zlo > mid) if buy else (zhi < mid):
                return "FVG not in discount" if buy else "FVG not in premium"
        far = (zlo if buy else zhi) if p.sl_mode == "fvg" else s["x"]
        levels = limit_levels(buy, zlo, zhi, far, a, spread, p)
        if isinstance(levels, str):
            return levels
        entry, stop, risk = levels
        tp1 = None
        if p.exit == "A":
            tp = entry + sgn * 2 * risk
        elif p.exit == "B":
            tp1, tp = entry + sgn * risk, entry + sgn * 3 * risk
        else:
            heap = live_pools("BSL" if buy else "SSL", t)
            if not heap or (heap[0][2]["p"] - entry) * sgn < 1.5 * risk:
                return "no opposing pool at 1.5R"
            tp = heap[0][2]["p"]
        if p.no_wall:  # H2: an untouched opposite H1/H4 FVG between the entry and the TP is a wall
            lo_, hi_ = min(entry, tp), max(entry, tp)
            for c3, side, glo, ghi in walls[:bisect.bisect_right(walls, (t + 5 * MIN, 9))]:
                if side == sgn or glo >= hi_ or ghi <= lo_:
                    continue
                k0 = bisect.bisect_left(t5, c3)  # untouched from its third candle's close to now
                if all(m5[x][2] <= glo for x in range(k0, j + 1)) if buy else all(m5[x][3] >= ghi for x in range(k0, j + 1)):
                    return "wall: opposite H1/H4 FVG before the TP"
        d0 = day_of(t)
        if p.crt_bias and d0 is not None and d0 >= 2:  # H3: the daily CRT of yesterday
            prev, before = days[d0 - 1], days[d0 - 2]
            want = crt_side(prev[1:3], before[1:3], closes.get(prev[0]))
            if want and want != s["side"]:
                return "against the CRT bias"
        bias, dol, d = "UNCLEAR", False, day_of(t)
        if d:  # the Judas / midnight-open bias of the day, from the M15 candles closed by now
            pdh, pdl = days[d - 1][1], days[d - 1][2]
            k = bisect.bisect_right(m15_end, t + 5 * MIN)
            bias = core.day_bias(m15[max(0, k - 100):k], days[d][0], pdh, pdl)["bias"]
            today = m5[bisect.bisect_left(t5, starts[d]):j + 1]
            dol = (bias == "BULLISH" and max(b[2] for b in today) > pdh) or (bias == "BEARISH" and min(b[3] for b in today) < pdl)
        with_bias = bias == ("BULLISH" if buy else "BEARISH")
        if p.bias == "judas" and not with_bias or p.bias == "dol" and not (with_bias or dol):
            return "against the day bias"
        placed = t + 5 * MIN
        orders.append({"id": f"{s['side']}-{core.when(t5[s['breach']])}", "side": s["side"],
                       "pools": [f"{x['name']} {x['p']:.2f}" for x in s["pools"]], "pool": s["pools"][0]["name"],
                       "breach_t": t5[s["breach"]], "x": s["x"], "x_t": t5[s["xj"]], "choch_t": t5[s["choch"]],
                       "choch_level": s["choch_level"], "disp_t": t5[s["disp"]],
                       "fvg": {"tf": p.fvg_tf, "lo": zlo, "hi": zhi, "c1_t": c1, "c3_close_t": zone[0]},
                       "placed_t": placed, "entry": entry, "sl": stop, "tp": tp, "tp1": tp1, "a": a, "risk": risk,
                       "expiry_t": placed + p.expiry_min * MIN, "bias": bias, "dol": dol})
        return "order"

    for j in range(n):
        t, o, hi, lo, c, _ = m5[j]
        tc = t + 5 * MIN
        while ev < len(events) and events[ev][0] <= t:  # pools known by this candle's open
            push(events[ev][2])
            ev += 1
        i = j - 3  # an M5 swing confirmed when candle i + 2 closed: EQH / EQL with the untaken ones near it
        if i >= 0 and i in swing_at:
            d = day_of(t5[i])
            until = starts[d + 2] if d is not None and d + 2 < len(starts) else math.inf
            tol = max(0.30, 0.05 * (a15[j - 1] or 0))
            for sgn in ((1, -1) if swing_at[i] == 0 else (swing_at[i],)):
                level = m5[i][2] if sgn > 0 else m5[i][3]
                heap = m5_swings[sgn]
                near = [x for x in heap if x[2]["until"] > t and abs(x[2]["p"] - level) <= tol]
                if near:
                    side = "BSL" if sgn > 0 else "SSL"
                    members = [x[2]["p"] for x in near] + [level]
                    push({"name": "EQH" if sgn > 0 else "EQL", "side": side, "until": until, "t": tc,
                          "p": max(members) if sgn > 0 else min(members), "members": sorted(members)})
                heapq.heappush(heap, ((level if sgn > 0 else -level), i, {"p": level, "until": until}))
        for sgn, heap in m5_swings.items():  # swings traded through are taken
            while heap and (heap[0][2]["p"] < hi if sgn > 0 else heap[0][2]["p"] > lo):
                heapq.heappop(heap)

        taken = {"BSL": [], "SSL": []}
        for side, heap in pools.items():
            while heap and (heap[0][2]["p"] < hi if side == "BSL" else heap[0][2]["p"] > lo):
                pool = heapq.heappop(heap)[2]
                if pool["until"] > t:
                    taken[side].append(pool)
                    if taken_log is not None:
                        taken_log.append((t, side, pool["name"], pool["p"]))
        for trade, (j0, waiting) in list(pending.items()):  # H1b: the candle after a breach closed back inside?
            del pending[trade]
            back = [x for x in waiting if (c > x["p"] if trade == "BUY" else c < x["p"])]
            if back and sweeps[trade] is None:
                sweeps[trade] = {"side": trade, "pools": back, "breach": j0, "xj": j0, "state": "wait",
                                 "x": m5[j0][3] if trade == "BUY" else m5[j0][2]}
        for side, trade in (("SSL", "BUY"), ("BSL", "SELL")):
            got = taken[side]
            inside = [x for x in got if (c > x["p"] if side == "SSL" else c < x["p"])]  # closed back inside
            if p.sweep_type == "wick":
                got = inside
            elif p.sweep_type == "tbs":
                beyond = [x for x in got if x not in inside]
                if beyond and sweeps[trade] is None:
                    pending[trade] = (j, beyond)
                got = []
            if not got:
                continue
            taken[side] = got
            s = sweeps[trade]
            if s is None:
                sweeps[trade] = {"side": trade, "pools": taken[side], "breach": j, "x": lo if trade == "BUY" else hi,
                                 "xj": j, "state": "wait"}
            elif s["state"] == "wait":
                s["pools"] += taken[side]

        for trade, s in list(sweeps.items()):
            if s is None:
                continue
            buy = trade == "BUY"
            end = None
            if s["state"] == "wait":
                if (lo < s["x"]) if buy else (hi > s["x"]):
                    s["x"], s["xj"] = (lo if buy else hi), j
                opposite = sh if buy else sl_  # the most recent opposing swing centred before X, known by now
                k = bisect.bisect_left(opposite, min(s["xj"], j - 1)) - 1
                level = (m5[opposite[k]][2] if buy else m5[opposite[k]][3]) if k >= 0 else None
                if (level is not None and j - s["xj"] <= 12 and tc - t5[s["breach"]] <= 6 * 60 * MIN
                        and (c > level if buy else c < level)):
                    s.update(state="choch", choch=j, choch_level=level)
                elif j - s["xj"] >= 12 or tc - t5[s["breach"]] >= 6 * 60 * MIN:
                    end = "no CHoCH"
            if s["state"] == "choch":
                found = next((x for x in range(s["xj"], j + 1)
                              if disp[x] >= 2 and ((m5[x][4] > m5[x][1]) if buy else (m5[x][4] < m5[x][1]))), None)
                if found is not None:
                    s.update(state="armed", disp=found)
                elif j >= s["choch"] + 3:
                    end = "no displacement"
            if s["state"] == "armed":
                choch_close = t5[s["choch"]] + 5 * MIN
                first = bisect.bisect_left(gap_t, t5[s["xj"]] + 5 * MIN)
                last = bisect.bisect_right(gap_t, min(tc, choch_close + 60 * MIN))
                zone = None
                for g in gaps[first:last]:
                    if g[1] != (1 if buy else -1):
                        continue
                    k0 = bisect.bisect_left(t5, g[0])
                    after = m5[k0:j + 1]
                    if all(b[3] >= g[3] for b in after) if buy else all(b[2] <= g[2] for b in after):
                        zone = g
                        break
                if zone:
                    end = place(s, zone, j)
                elif tc >= choch_close + 60 * MIN:
                    end = "no unfilled FVG"
            if end:
                stats[end] += 1
                sweeps[trade] = None
                if trace is not None:
                    trace.append({"end": end, "at": tc, "side": trade, "pools": [f"{x['name']} {x['p']:.2f}" for x in s["pools"]],
                                  "breach_t": t5[s["breach"]], "x": s["x"], "x_t": t5[s["xj"]],
                                  "choch_t": t5[s["choch"]] if "choch" in s else None})

    return orders


FP_WINDOWS = ((510, 540), (840, 870), (1230, 1260))  # MT5 minutes: London OR 08:30-09, NY OR 14-14:30, PM OR 20:30-21


def first_presented(m1, m15, h1, taken, p=Params(), spread=None, stats=None):
    """H4 First Presented FVG: in each London OR 08:30-09:00, NY OR 14:00-14:30 and PM OR 20:30-21:00 (MT5), the
    first M1 FVG whose three candles are inside the window. It is traded only when a pool was taken (any side; an M5
    candle of detect's taken_log) in the 60 minutes before its first candle, and its middle candle's body is >= 2 x
    ATR10(M1) of the candles before; the direction is the FVG's. Entry, SL, TP and expiry as v1.1 (limit_levels)."""
    spread = p.spread if spread is None else spread
    stats = Counter() if stats is None else stats
    t1 = [b[0] for b in m1]
    taken = sorted(taken)
    taken_t = [x[0] for x in taken]
    found = []
    for d, *_ in trading_days(h1):
        for a_min, b_min in FP_WINDOWS:
            start, end = core.ny_ms(d + timedelta(minutes=a_min)), core.ny_ms(d + timedelta(minutes=b_min))
            k = bisect.bisect_left(t1, start) + 2
            while k < len(t1) and t1[k] < end:
                if t1[k - 2] >= start and (g := core.fvg_at(m1, k)):
                    found.append((k, g))
                    break
                k += 1
    a15 = core.atr_known([(m1[k][0] + MIN,) for k, _ in found], m15)  # ATR14(M15) known when its third candle closed
    orders = []
    for (k, (side, zlo, zhi)), a in zip(found, a15):
        c1, mid = m1[k - 2], m1[k - 1]
        x0, x1 = bisect.bisect_left(taken_t, c1[0] - 60 * MIN), bisect.bisect_left(taken_t, c1[0])
        atr10 = core.atr(m1, 10, k - 1)
        buy, sgn = side > 0, side
        if x0 == x1:
            stats["no pool taken in the 60 min before"] += 1
            continue
        if not atr10 or abs(mid[4] - mid[1]) < 2 * atr10:
            stats["middle candle body < 2 ATR10(M1)"] += 1
            continue
        if not a:
            stats["no ATR"] += 1
            continue
        if zlo <= m1[k][4] <= zhi:
            stats["price inside the zone"] += 1
            continue
        levels = limit_levels(buy, zlo, zhi, zlo if buy else zhi, a, spread, p)
        if isinstance(levels, str):
            stats[levels] += 1
            continue
        entry, stop, risk = levels
        tp1, tp = (entry + sgn * risk, entry + sgn * 3 * risk) if p.exit == "B" else (None, entry + sgn * 2 * risk)
        placed = m1[k][0] + MIN
        names = [f"{name} {level:.2f}" for _, _, name, level in taken[x0:x1]]
        stats["order"] += 1
        orders.append({"id": f"FP-{'BUY' if buy else 'SELL'}-{core.when(c1[0])}", "side": "BUY" if buy else "SELL",
                       "pools": names, "pool": names[0].rsplit(" ", 1)[0], "breach_t": taken_t[x0], "x": None,
                       "x_t": c1[0], "choch_t": None, "choch_level": None, "disp_t": mid[0],
                       "fvg": {"tf": "M1", "lo": zlo, "hi": zhi, "c1_t": c1[0], "c3_close_t": placed},
                       "placed_t": placed, "entry": entry, "sl": stop, "tp": tp, "tp1": tp1, "a": a, "risk": risk,
                       "expiry_t": placed + p.expiry_min * MIN, "bias": "UNCLEAR", "dol": False})
    return orders
