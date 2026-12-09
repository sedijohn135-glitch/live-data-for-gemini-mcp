"""Which confirmations make a zone entry work? Measured on real IC Markets M1 candles (backtest/data).

Zones stand in for the AI's scenarios: H1 / M15 FVGs, H1 swing liquidity and PDH / PDL. For every first touch of
a zone the plan is fixed like an analysis would write it: SL beyond the zone (+0.3 ATR_H1), and the AI's target
TP = zone CE + 3R. Each confirmation is the first closed candle after the touch where the pattern prints (before
the SL or TP is hit, at most W minutes); the entry is that candle's close. Outcomes on the following M1 candles:
TP first = win. Shorts run through the same code on mirrored prices (p -> -p).

Usage: python backtest/v6_confirmations.py XAUUSD XAGUSD   (M1 parquet in backtest/data, gitignored)
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

DATA = str(Path(__file__).parent / "data")
MIN = 60_000
W = 120            # minutes after the touch in which a confirmation may print
HORIZON = 4320     # M1 bars an entry is followed (3 days)
SPLIT = pd.Timestamp("2024-01-01", tz="UTC").value // 1_000_000
EVIDENCE = ("ENGULF M1", "BIG WICK M1", "VOLUME M1", "SWEEP M1", "MSS+DISP M1", "QM M1", "SMT M1", "ENGULF M5",
            "BIG WICK M5", "MSS M5", "QM M5")
PAIRS = (("SWEEP M1", "MSS+DISP M1"), ("QM M1", "MSS M5"), ("BIG WICK M1", "MSS M1"), ("ENGULF M1", "VOLUME M1"),
         ("SMT M1", "MSS M1"), ("ENGULF M5", "MSS M5"), ("QM M1", "VOLUME M1"), ("SWEEP M5", "MSS M5"))
COST = {"XAUUSD": 0.19, "BTCUSD": 5.0}  # spread + commission per round turn, price units


def load(sym):
    import glob, os
    files = sorted(glob.glob(f"{DATA}/{sym}_M1_*.parquet"))
    lo, hi = os.environ.get("FROM", "0000-00"), os.environ.get("TO", "9999-99")
    files = [f for f in files if lo <= f[-15:-8] <= hi]
    df = pd.concat([pd.read_parquet(f) for f in files]).drop_duplicates("t").sort_values("t").reset_index(drop=True)
    return df


def resample(df, minutes):
    key = (df.t.values // (minutes * MIN)) * (minutes * MIN)
    g = df.groupby(key, sort=True)
    out = pd.DataFrame({"t": g.t.first().index.values, "open": g.open.first().values, "high": g.high.max().values,
                        "low": g.low.min().values, "close": g.close.last().values, "volume": g.volume.sum().values})
    return out


def atr(h, l, c, n):
    pc = np.concatenate([[c[0]], c[:-1]])
    tr = np.maximum(h - l, np.maximum(np.abs(h - pc), np.abs(l - pc)))
    return pd.Series(tr).rolling(n, min_periods=1).mean().values


class Side:
    """Arrays in 'long space': shorts use mirrored prices, so every detector is written once, for longs."""

    def __init__(self, o, h, l, c, v, frac_n):
        self.o, self.h, self.l, self.c, self.v = o, h, l, c, v
        n = len(c)
        self.n = n
        self.a10 = atr(h, l, c, 10)
        rng = h - l
        body = np.abs(c - o)
        bull = c > o
        bear = c < o
        prev = lambda x: np.concatenate([[x[0]], x[:-1]])  # noqa: E731
        o1, h1, l1, c1 = prev(o), prev(h), prev(l), prev(c)
        cs = np.where(rng > 0, (c - l) / np.where(rng > 0, rng, 1), 0.5)
        self.cs = cs
        lw = np.minimum(o, c) - l
        vavg = pd.Series(v).rolling(30, min_periods=5).mean().shift(1).values
        self.volx = np.where(vavg > 0, v / np.where(vavg > 0, vavg, 1), 0)
        # --- bar patterns (event independent)
        self.ENG = bull & (c1 < o1) & (c >= o1) & (o <= c1)
        self.ENGS = self.ENG & (c > h1)
        self.PIN = (rng > 0) & (lw >= 2 * body) & (lw >= 0.5 * rng) & (cs >= 0.6) & (rng >= 0.8 * self.a10)
        self.VOL = bull & (self.volx >= 2.0) & (cs >= 0.6)
        h2 = np.concatenate([[h[0], h[0]], h[:-2]])
        self.FVG = bull & (l > h2) & ((l - h2) >= 0.25 * self.a10)   # wick FVG with candle k as candle 3
        self.DISP = bull & (rng >= 1.5 * self.a10) & (cs >= 0.6)
        l2 = np.concatenate([[l[0], l[0]], l[:-2]])
        bfvg = (l2 > h) & ((l2 - h) >= 0.25 * self.a10)     # opposing FVG: gap down, candle k = candle 3
        self.bfvg_top = np.where(bfvg, l2, np.nan)
        # --- fractals, confirmed frac_n bars later
        k = frac_n
        win = 2 * k + 1
        lmin = pd.Series(l).rolling(win, center=True, min_periods=win).min().values
        hmax = pd.Series(h).rolling(win, center=True, min_periods=win).max().values
        lo_f = (l == lmin) & (l < np.concatenate([[np.inf], l[:-1]]))
        hi_f = (h == hmax) & (h > np.concatenate([[-np.inf], h[:-1]]))
        # last swing high / low known before bar i (fractal j with j + k <= i - 1)
        self.lsh = np.full(n, np.nan)
        self.lsh_i = np.full(n, -1)
        self.lsl = np.full(n, np.nan)
        self.lsl_i = np.full(n, -1)
        cur_h, cur_hi, cur_l, cur_li = np.nan, -1, np.nan, -1
        for i in range(n):
            j = i - 1 - k
            if j >= 0:
                if hi_f[j]:
                    cur_h, cur_hi = h[j], j
                if lo_f[j]:
                    cur_l, cur_li = l[j], j
            self.lsh[i], self.lsh_i[i] = cur_h, cur_hi
            self.lsl[i], self.lsl_i[i] = cur_l, cur_li
        # previous swing low before each known swing high (for QM: L1 before H1)
        self.MSS = (c > self.lsh) & ~(c1 > self.lsh)
        self.SWP = (l < self.lsl) & (c > self.lsl)
        # CISD: close above the open of the latest bearish run
        run_open = np.full(n, np.nan)
        start = None
        last = np.nan
        for i in range(n):
            run_open[i] = last
            if bear[i]:
                if start is None:
                    start = i
                last = o[start]
            else:
                start = None
        self.cisd_lvl = run_open
        self.CISD = bull & (c > run_open) & ~(c1 > np.concatenate([[np.nan], run_open[:-1]]))

    def qm(self, i):
        """MSS at i that follows a lower low (QM / MSS after a sweep): L1 < H1, then L2 < L1, then close > H1."""
        j2 = self.lsh_i[i]
        if j2 < 0 or not self.MSS[i]:
            return False
        l1 = self.lsl[j2] if j2 >= 0 else np.nan          # swing low known before H1
        if np.isnan(l1):
            return False
        return self.l[j2 + 1:i + 1].min() < l1


def mirror(o, h, l, c):
    return -o, -l, -h, -c


def zones(m1, tf_df, kind, tfm):
    """Zone events: (t_active, side, zl, zh, atr_h1) in real prices."""
    o, h, l, c = (tf_df[x].values for x in ("open", "high", "low", "close"))
    t = tf_df.t.values
    a = atr(h, l, c, 14)
    out = []
    if kind == "FVG":
        for j in range(2, len(c)):
            if h[j - 2] < l[j] and c[j - 1] > o[j - 1]:
                size = l[j] - h[j - 2]
                if 0.25 * a[j] <= size <= 2.5 * a[j]:
                    out.append((t[j] + tfm * MIN, 1, h[j - 2], l[j], a[j]))
            if l[j - 2] > h[j] and c[j - 1] < o[j - 1]:
                size = l[j - 2] - h[j]
                if 0.25 * a[j] <= size <= 2.5 * a[j]:
                    out.append((t[j] + tfm * MIN, -1, h[j], l[j - 2], a[j]))
    elif kind == "SWING":
        for j in range(2, len(c) - 2):
            if l[j] < min(l[j - 2], l[j - 1], l[j + 1], l[j + 2]):
                out.append((t[j + 2] + tfm * MIN, 1, l[j] - 0.6 * a[j], l[j], a[j]))
            if h[j] > max(h[j - 2], h[j - 1], h[j + 1], h[j + 2]):
                out.append((t[j + 2] + tfm * MIN, -1, h[j], h[j] + 0.6 * a[j], a[j]))
    return out


def day_zones(m1, h1):
    """PDH / PDL of the New York trading day (18:00 -> 17:00 NY), live during the next trading day."""
    ts = pd.to_datetime(m1.t.values, unit="ms", utc=True).tz_convert("America/New_York")
    day = (ts + pd.Timedelta(hours=6)).date
    g = pd.DataFrame({"day": day, "h": m1.high.values, "l": m1.low.values, "t": m1.t.values}).groupby("day")
    d = pd.DataFrame({"h": g.h.max(), "l": g.l.min(), "t0": g.t.min()}).reset_index()
    a1 = atr(h1.high.values, h1.low.values, h1.close.values, 14)
    out = []
    for i in range(1, len(d)):
        t0 = d.t0.iloc[i]
        k = np.searchsorted(h1.t.values, t0) - 1
        a = a1[max(k, 0)]
        pdl, pdh = d.l.iloc[i - 1], d.h.iloc[i - 1]
        out.append((t0, 1, pdl - 0.6 * a, pdl, a, t0 + 23 * 3600_000))
        out.append((t0, -1, pdh, pdh + 0.6 * a, a, t0 + 23 * 3600_000))
    return out


def first_le(arr, val, start, stop):
    """First i in [start, stop) with arr[i] <= val, or -1 (compares only the slice)."""
    if start >= stop:
        return -1
    idx = np.flatnonzero(arr[start:stop] <= val)
    return start + idx[0] if len(idx) else -1


def first_ge(arr, val, start, stop):
    if start >= stop:
        return -1
    idx = np.flatnonzero(arr[start:stop] >= val)
    return start + idx[0] if len(idx) else -1


def first_index(mask, start, stop):
    if start >= stop:
        return -1
    idx = np.flatnonzero(mask[start:stop])
    return start + idx[0] if len(idx) else -1


def outcome(S, k, entry, sl, tp, cost):
    """R of a long entered at the close of bar k (long space), first of SL / TP after k (same bar -> SL)."""
    risk = entry - sl
    if risk <= 0 or tp <= entry:
        return None
    end = min(S.n, k + 1 + HORIZON)
    hit_sl = first_le(S.l, sl, k + 1, end)
    hit_tp = first_ge(S.h, tp, k + 1, end)
    cost_r = cost / risk
    if hit_sl < 0 and hit_tp < 0:
        return (S.c[end - 1] - entry) / risk - cost_r
    if hit_tp >= 0 and (hit_sl < 0 or hit_tp < hit_sl):
        return (tp - entry) / risk - cost_r
    return -1.0 - cost_r


def main():
    sym = sys.argv[1]
    corr = sys.argv[2] if len(sys.argv) > 2 else None
    cost = COST.get(sym, 0.0)
    m1 = load(sym)
    print(f"{sym}: {len(m1)} M1 candles", file=sys.stderr)
    if corr:
        cm = load(corr)
        m1 = m1.merge(cm[["t", "low", "high"]].rename(columns={"low": "xl", "high": "xh"}), on="t", how="left")
        m1[["xl", "xh"]] = m1[["xl", "xh"]].ffill(limit=3)   # no silver candle for longer -> no SMT there
    m5 = resample(m1, 5)
    m15 = resample(m1, 15)
    h1 = resample(m1, 60)
    t1 = m1.t.values
    t5 = m5.t.values
    h4 = resample(m1, 240)
    t4 = h4.t.values
    h4c_side = {1: h4.close.values, -1: -h4.close.values}
    arrs = {}
    for sgn in (1, -1):
        O, H, L, C = m1.open.values, m1.high.values, m1.low.values, m1.close.values
        o5, h5, l5, c5 = m5.open.values, m5.high.values, m5.low.values, m5.close.values
        if sgn < 0:
            O, H, L, C = mirror(O, H, L, C)
            o5, h5, l5, c5 = mirror(o5, h5, l5, c5)
        arrs[sgn] = (Side(O, H, L, C, m1.volume.values.astype(float), 2),
                     Side(o5, h5, l5, c5, m5.volume.values.astype(float), 1))
        print(f"side {sgn} arrays ready", file=sys.stderr)
    if corr:
        XL, XH = m1.xl.values, m1.xh.values
        corr_low = {1: XL, -1: -XH}
    m5_end_in_m1 = np.searchsorted(t1, t5 + 5 * MIN) - 1   # M1 index of the last M1 bar inside each M5 bar

    events = []
    for kind, df, tfm, fam in (("FVG", h1, 60, "H1 FVG"), ("FVG", m15, 15, "M15 FVG"), ("SWING", h1, 60, "H1 swing")):
        for (ta, sgn, zl, zh, a) in zones(m1, df, kind, tfm):
            events.append((fam, ta, sgn, zl, zh, a, ta + (5 if tfm == 60 else 2) * 86_400_000))
    for (ta, sgn, zl, zh, a, until) in day_zones(m1, h1):
        events.append(("PDH/PDL", ta, sgn, zl, zh, a, until))
    print(f"{len(events)} zones", file=sys.stderr)

    rows = []
    for fam, ta, sgn, zl, zh, a, until in events:
        S1, S5 = arrs[sgn]
        if sgn > 0:
            ZL, ZH = zl, zh
        else:
            ZL, ZH = -zh, -zl
        i0 = np.searchsorted(t1, ta)
        i9 = np.searchsorted(t1, until)
        if i0 >= len(t1) - 2 or S1.l[i0 - 1] <= ZH if i0 > 0 else True:
            continue                                   # price already inside the zone when it became active
        it = first_le(S1.l, ZH, i0, i9)
        if it < 0:
            continue
        buf = 0.3 * a
        sl = ZL - buf
        ce = (ZL + ZH) / 2
        tp = ce + 3 * (ce - sl)
        # zone fate: what price did after the touch
        end = min(S1.n, it + HORIZON)
        hs = first_le(S1.l, sl, it, end)
        ht = first_ge(S1.h, tp, it, end)
        fate = "win" if ht >= 0 and (hs < 0 or ht < hs) else ("loss" if hs >= 0 else "open")
        stop = min(S1.n, it + W)
        if hs >= 0:
            stop = min(stop, hs)
        if ht >= 0:
            stop = min(stop, ht)
        # approach: last 3 closed M5 candles before the touch, all against us, bodies >= 2 ATR_M5
        j5 = np.searchsorted(t5, t1[it], side="right") - 2
        fast = False
        if j5 >= 3:
            seg = slice(j5 - 2, j5 + 1)
            fast = bool(np.all(S5.c[seg] < S5.o[seg]) and (S5.o[seg] - S5.c[seg]).sum() >= 2 * S5.a10[j5])
        # premium / discount of the last 5 days
        lb = max(0, it - 7200)
        mid = (S1.h[lb:it].max() + S1.l[lb:it].min()) / 2 if it > lb else S1.c[it]
        disc = S1.c[it - 1] <= mid if it > 0 else False
        j4 = np.searchsorted(t4, t1[it], side="right") - 2      # last closed H4 candle
        h4c = h4c_side[sgn]
        trend = bool(j4 >= 30 and h4c[j4] > h4c[j4 - 30])
        day = bool(j4 >= 6 and h4c[j4] > h4c[j4 - 6])
        rec = {"fam": fam, "t": t1[it], "oos": t1[it] >= SPLIT, "side": sgn, "fate": fate, "fast": fast, "disc": disc,
               "trend": trend, "day": day}
        sig = {"TOUCH": (it, ZH)}
        lim_stop = min(S1.n, it + W)
        if ht >= 0:
            lim_stop = min(lim_stop, ht)
        if hs >= 0:
            lim_stop = min(lim_stop, hs + 1)
        ice = first_le(S1.l, ce, it, lim_stop)
        if ice >= 0:
            sig["LIMIT CE"] = (ice, ce)
        # M1 confirmations
        w1 = slice(it, max(it, stop))
        near = S1.l[w1] <= ZH + 0.5 * S1.a10[w1]   # the pattern's low reached the zone
        dets = {
            "ENGULF M1": S1.ENG[w1] & near, "ENGULF+ M1": S1.ENGS[w1] & near,
            "BIG WICK M1": S1.PIN[w1] & (S1.l[w1] <= ZH), "VOLUME M1": S1.VOL[w1] & near,
            "SWEEP M1": S1.SWP[w1] & near, "MSS M1": S1.MSS[w1],
            "MSS+DISP M1": S1.MSS[w1] & (S1.DISP[w1] | S1.FVG[w1]), "CISD M1": S1.CISD[w1], "FVG M1": S1.FVG[w1],
        }
        for name, mask in dets.items():
            idx = np.flatnonzero(mask)
            if len(idx):
                k = it + idx[0]
                sig[name] = (k, S1.c[k])
        for kk in np.flatnonzero(S1.MSS[it:stop]) + it:   # QM: an MSS that follows a lower low inside the zone
            if S1.qm(kk) and S1.l[it:kk + 1].min() <= ZH:
                sig["QM M1"] = (kk, S1.c[kk])
                break
        for kk in range(it + 2, stop):   # absorption: 3 of 5 candles wick in, close in the upper half, none below
            seg = slice(kk - 4, kk + 1)
            if np.sum((S1.l[seg] <= ZH) & (S1.c[seg] >= ce)) >= 3 and S1.c[it:kk + 1].min() >= ZL:
                sig["ABSORPTION M1"] = (kk, S1.c[kk])
                break
        if corr:   # SMT: we take the last swing low, the correlated symbol does not, then a close above the prior high
            XLo = corr_low[sgn]
            for kk in range(it, stop):
                j = S1.lsl_i[kk]
                if j < 0 or kk - j > 90:
                    continue
                if S1.l[j + 1:kk + 1].min() < S1.l[j] and S1.l[j + 1:kk + 1].min() <= ZH + 0.5 * S1.a10[kk]:
                    xlo = XLo[max(0, j - 1):j + 2]
                    xs = XLo[j + 1:kk + 1]
                    if np.all(np.isfinite(xlo)) and np.all(np.isfinite(xs)) and xs.min() >= xlo.min() \
                            and S1.c[kk] > S1.h[kk - 1] and S1.c[kk] > S1.o[kk]:
                        sig["SMT M1"] = (kk, S1.c[kk])
                        break
        # M5 confirmations (entry at the M5 close)
        a5 = np.searchsorted(t5, t1[it], side="right") - 1
        b5 = np.searchsorted(t5, t1[min(stop, S1.n - 1)], side="right") - 1
        w5 = slice(a5, max(a5, b5))
        near5 = S5.l[w5] <= ZH + 0.5 * S5.a10[w5]
        dets5 = {"ENGULF M5": S5.ENG[w5] & near5, "BIG WICK M5": S5.PIN[w5] & (S5.l[w5] <= ZH), "MSS M5": S5.MSS[w5],
                 "MSS+DISP M5": S5.MSS[w5] & (S5.DISP[w5] | S5.FVG[w5]), "SWEEP M5": S5.SWP[w5] & near5}
        for name, mask in dets5.items():
            idx = np.flatnonzero(mask)
            if len(idx):
                k5 = a5 + idx[0]
                sig[name] = (m5_end_in_m1[k5], S5.c[k5])
        for kk in np.flatnonzero(S5.MSS[a5:b5]) + a5:
            if S5.qm(kk) and S5.l[a5:kk + 1].min() <= ZH:
                sig["QM M5"] = (m5_end_in_m1[kk], S5.c[kk])
                break
        # no pattern at all: price simply closed 0.5R / 1R above the zone (the dumb control)
        for mult, nm in ((0.5, "PRICE ONLY +0.5R"), (1.0, "PRICE ONLY +1R")):
            k = first_ge(S1.c, ZH + mult * (ce - sl), it, stop)
            if k >= 0:
                sig[nm] = (k, S1.c[k])
        # opposing FVG left by the arrival (formed from 30 min before the touch): IFVG = first close above its top
        def ifvg_ok(SS, kk, lo):
            tops = SS.bfvg_top[max(0, lo):kk + 1]
            tops = tops[np.isfinite(tops)]
            return len(tops) == 0 or SS.c[kk] > tops[-1]

        for kk in range(it, stop):
            tops = S1.bfvg_top[max(0, it - 30):kk + 1]
            tops = tops[np.isfinite(tops)]
            if len(tops) and S1.c[kk] > tops[-1] and S1.c[kk] > S1.o[kk]:
                sig["IFVG M1"] = (kk, S1.c[kk])
                break
        # the skill's real confirm: sweep / big wick at the zone, then MSS with displacement (M1 or M5) that also
        # closes beyond the opposing FVG of the arrival when there is one
        p1 = [sig[n][0] for n in ("SWEEP M1", "BIG WICK M1", "SWEEP M5", "BIG WICK M5") if n in sig]
        if p1:
            ph1 = min(p1)
            for kk in np.flatnonzero(S1.MSS[ph1:stop] & (S1.DISP[ph1:stop] | S1.FVG[ph1:stop])) + ph1:
                if ifvg_ok(S1, kk, it - 30):
                    sig["SKILL CONFIRM M1"] = (kk, S1.c[kk])
                    break
            a5p = np.searchsorted(t5, t1[ph1], side="right") - 1
            for kk in np.flatnonzero(S5.MSS[a5p:b5] & (S5.DISP[a5p:b5] | S5.FVG[a5p:b5])) + a5p:
                if ifvg_ok(S5, kk, a5 - 6):
                    sig["SKILL CONFIRM M5"] = (m5_end_in_m1[kk], S5.c[kk])
                    break
        # several different pieces of evidence: entry when the 2nd / 3rd one prints
        ev = sorted(sig[n][0] for n in EVIDENCE if n in sig)
        for need in (2, 3):
            if len(ev) >= need:
                k = ev[need - 1]
                sig[f"{need}+ EVIDENCE"] = (k, S1.c[k])
        for x, y in PAIRS:
            if x in sig and y in sig:
                k = max(sig[x][0], sig[y][0])
                sig[f"{x} & {y}"] = (k, S1.c[k])
        for name, (k, e) in sig.items():
            rec[name + " t"] = k - it
            if name in ("TOUCH", "LIMIT CE") and S1.l[k] <= sl:     # the fill candle itself reached the SL
                rec[name] = rec[name + " 2R"] = -1.0 - cost / (e - sl)
                rec[name + " c"] = cost / (e - sl)
                continue
            r3 = outcome(S1, k, e, sl, tp, cost)
            r2 = outcome(S1, k, e, sl, e + 2 * (e - sl), cost)
            rec[name] = np.nan if r3 is None else r3
            rec[name + " 2R"] = np.nan if r2 is None else r2
            rec[name + " c"] = cost / (e - sl) if e > sl else np.nan
        rows.append(rec)
    df = pd.DataFrame(rows)
    (Path(DATA).parent / "out").mkdir(exist_ok=True)
    df.to_pickle(Path(DATA).parent / "out" / f"v6_confirmations_{sym}.pkl")
    print(f"{len(df)} touches", file=sys.stderr)


if __name__ == "__main__":
    main()
