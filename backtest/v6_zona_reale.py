"""Zona Reale (skill master-v6_1, rule 1) measured on real IC Markets M1 candles, with late momentum entries.

Every new H1 leg (confirmed H1 swing low -> swing high for longs; shorts on mirrored prices) gives one zone in its
OTE (0.618-0.79). Confluences counted inside the OTE band: an unmitigated M15 FVG whose CE is in the band, an
internal M15 swing low in the band (liquidity to sweep), an opening price (midnight / daily / weekly open) in the
band. The zone is that FVG clipped to the band, else the deep OTE 0.705-0.79. Plan: SL below the leg low (+0.3
ATR_H1), TP = the leg high (buy-side liquidity). It dies when price makes a new leg high before touching it.
Entries: at the touch, and late momentum entries after it (MSS M5, MSS+displacement M5, the skill's real confirm,
price already 0.5R / 1R away). Result = TP first (win) or SL first, net of costs; also TP at 2R from the entry.

Usage: python backtest/v6_zona_reale.py XAUUSD
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
from v6_confirmations import COST, MIN, SPLIT, Side, atr, first_ge, first_le, load, mirror, outcome, resample  # noqa: E402

W = 180  # minutes after the touch in which an entry may print
H = 3_600_000


def fractals(h, l, k):
    win = 2 * k + 1
    lmin = pd.Series(l).rolling(win, center=True, min_periods=win).min().values
    hmax = pd.Series(h).rolling(win, center=True, min_periods=win).max().values
    lo = (l == lmin) & (l < np.concatenate([[np.inf], l[:-1]]))
    hi = (h == hmax) & (h > np.concatenate([[-np.inf], h[:-1]]))
    return lo, hi


def opens_table(m1):
    """M1 indices of the midnight (00:00 NY), daily (reopen after the 17:00 NY break) and weekly opens."""
    t = m1.t.values
    ny = pd.to_datetime(t, unit="ms", utc=True).tz_convert("America/New_York")
    hour = np.asarray(ny.hour)
    date = np.asarray(ny.date)
    newdate = np.concatenate([[True], date[1:] != date[:-1]])
    gap = np.diff(t, prepend=t[0])
    midnight = np.flatnonzero(newdate & (hour == 0))
    daily = np.flatnonzero((gap > 30 * MIN) & (hour >= 17))
    weekly = np.flatnonzero(gap > 24 * H)
    return midnight, daily, weekly


def run(sym):
    cost = COST.get(sym, 0.0)
    m1 = load(sym)
    m5, m15, h1, h4 = resample(m1, 5), resample(m1, 15), resample(m1, 60), resample(m1, 240)
    t1, t5, t15, th, t4 = m1.t.values, m5.t.values, m15.t.values, h1.t.values, h4.t.values
    mid_i, day_i, week_i = opens_table(m1)
    m5_end_in_m1 = np.searchsorted(t1, t5 + 5 * MIN) - 1
    rows = []
    for sgn in (1, -1):
        O, Hh, L, C = m1.open.values, m1.high.values, m1.low.values, m1.close.values
        o5, h5, l5, c5 = m5.open.values, m5.high.values, m5.low.values, m5.close.values
        o15, h15, l15, c15 = m15.open.values, m15.high.values, m15.low.values, m15.close.values
        oh, hh, lh, ch = h1.open.values, h1.high.values, h1.low.values, h1.close.values
        c4 = h4.close.values
        if sgn < 0:
            O, Hh, L, C = mirror(O, Hh, L, C)
            o5, h5, l5, c5 = mirror(o5, h5, l5, c5)
            o15, h15, l15, c15 = mirror(o15, h15, l15, c15)
            oh, hh, lh, ch = mirror(oh, hh, lh, ch)
            c4 = -c4
        S1 = Side(O, Hh, L, C, m1.volume.values.astype(float), 2)
        S5 = Side(o5, h5, l5, c5, m5.volume.values.astype(float), 1)
        ah = atr(hh, lh, ch, 14)
        a15 = atr(h15, l15, c15, 14)
        lo_h, hi_h = fractals(hh, lh, 2)
        lo_15, _ = fractals(h15, l15, 1)
        # M15 bullish FVGs (long space): candle j: low[j] > high[j-2]
        fvg15 = np.flatnonzero((l15[2:] > h15[:-2]) & ((l15[2:] - h15[:-2]) >= 0.2 * a15[2:])) + 2
        last_low = -1
        for i in range(len(ch)):
            j = i - 2                       # fractal at j is confirmed when candle i closes
            if j < 2:
                continue
            if lo_h[j]:
                last_low = j
            if not hi_h[j] or last_low < 0 or last_low >= j:
                continue
            jl, jh = last_low, j
            leg_lo, leg_hi = lh[jl], hh[jh]
            leg = leg_hi - leg_lo
            if leg < 1.5 * ah[i]:
                continue
            born = th[i] + H                 # the close of candle i
            b_lo, b_hi = leg_hi - 0.79 * leg, leg_hi - 0.618 * leg
            deep = (leg_hi - 0.79 * leg, leg_hi - 0.705 * leg)
            # FVG with CE in the band, formed inside the leg, not traded back into before `born`
            f_lo = f_hi = None
            k0 = np.searchsorted(t15, th[jl])
            k9 = np.searchsorted(t15, born)
            for f in fvg15[(fvg15 >= k0) & (fvg15 < k9)][::-1]:
                lo_f, hi_f = h15[f - 2], l15[f]
                ce = (lo_f + hi_f) / 2
                if b_lo <= ce <= b_hi and (f + 1 >= k9 or l15[f + 1:k9].min() > hi_f):
                    f_lo, hi_f2 = max(lo_f, b_lo), min(hi_f, b_hi)
                    f_lo, f_hi = (f_lo, hi_f2) if hi_f2 > f_lo else (lo_f, hi_f)
                    break
            # internal M15 swing low inside the band (liquidity a retracement would sweep)
            sw = np.flatnonzero(lo_15[k0 + 1:max(k0 + 1, k9 - 2)]) + k0 + 1   # confirmed by `born`
            pool = bool(np.any((l15[sw] >= b_lo) & (l15[sw] <= b_hi))) if len(sw) else False
            # opening prices in the band
            i1 = np.searchsorted(t1, born) - 1
            opens = []
            for arr in (mid_i, day_i, week_i):
                p = np.searchsorted(arr, i1, side="right") - 1
                if p >= 0:
                    opens.append(S1.o[arr[p]])
            opn = any(b_lo <= x <= b_hi for x in opens)
            score = int(f_lo is not None) + int(pool) + int(opn)
            ZL, ZH = (f_lo, f_hi) if f_lo is not None else deep
            sl = leg_lo - 0.3 * ah[i]
            tp = leg_hi
            ce = (ZL + ZH) / 2
            # first touch before a new leg high; the zone dies if price makes a new high first
            i0 = i1 + 1
            if S1.c[i1] <= ZH:
                continue
            i9 = min(S1.n, i0 + 3 * 1440)
            it = first_le(S1.l, ZH, i0, i9)
            ih = first_ge(S1.h, leg_hi, i0, i9)
            if it < 0 or (0 <= ih < it):
                continue
            end = min(S1.n, it + 4320)
            hs = first_le(S1.l, sl, it, end)
            ht = first_ge(S1.h, tp, it, end)
            fate = "win" if ht >= 0 and (hs < 0 or ht < hs) else ("loss" if hs >= 0 else "open")
            stop = min(S1.n, it + W)
            for x in (hs, ht):
                if x >= 0:
                    stop = min(stop, x)
            j5 = np.searchsorted(t5, t1[it], side="right") - 2
            fast = bool(j5 >= 3 and np.all(S5.c[j5 - 2:j5 + 1] < S5.o[j5 - 2:j5 + 1])
                        and (S5.o[j5 - 2:j5 + 1] - S5.c[j5 - 2:j5 + 1]).sum() >= 2 * S5.a10[j5])
            j4 = np.searchsorted(t4, t1[it], side="right") - 2
            trend = bool(j4 >= 30 and c4[j4] > c4[j4 - 30])
            rec = {"t": t1[it], "oos": t1[it] >= SPLIT, "side": sgn, "score": score, "fvg": f_lo is not None,
                   "pool": pool, "open": opn, "fate": fate, "fast": fast, "trend": trend,
                   "rr_touch": (tp - ZH) / (ZH - sl)}
            sig = {"TOUCH": (it, ZH)}
            ice = first_le(S1.l, ce, it, min(stop if hs < 0 else hs + 1, S1.n))
            if ice >= 0:
                sig["LIMIT CE"] = (ice, ce)
            w1 = slice(it, max(it, stop))
            for name, mask in (("MSS M1", S1.MSS[w1]), ("MSS+DISP M1", S1.MSS[w1] & (S1.DISP[w1] | S1.FVG[w1]))):
                idx = np.flatnonzero(mask)
                if len(idx):
                    sig[name] = (it + idx[0], S1.c[it + idx[0]])
            a5 = np.searchsorted(t5, t1[it], side="right") - 1
            b5 = np.searchsorted(t5, t1[min(stop, S1.n - 1)], side="right") - 1
            w5 = slice(a5, max(a5, b5))
            for name, mask in (("MSS M5", S5.MSS[w5]), ("MSS+DISP M5", S5.MSS[w5] & (S5.DISP[w5] | S5.FVG[w5]))):
                idx = np.flatnonzero(mask)
                if len(idx):
                    k5 = a5 + idx[0]
                    sig[name] = (m5_end_in_m1[k5], S5.c[k5])
            for mult, nm in ((0.5, "PRICE +0.5R"), (1.0, "PRICE +1R")):
                k = first_ge(S1.c, ZH + mult * (ce - sl), it, stop)
                if k >= 0:
                    sig[nm] = (k, S1.c[k])
            # momentum start: first M5 displacement candle (range >= 1.5 ATR, strong close) after the touch
            idx = np.flatnonzero(S5.DISP[w5])
            if len(idx):
                k5 = a5 + idx[0]
                sig["DISPLACEMENT M5"] = (m5_end_in_m1[k5], S5.c[k5])
            for name, (k, e) in sig.items():
                if name in ("TOUCH", "LIMIT CE") and S1.l[k] <= sl:
                    rec[name] = rec[name + " 2R"] = -1.0 - cost / (e - sl)
                    rec[name + " c"] = cost / (e - sl)
                    continue
                r1 = outcome(S1, k, e, sl, tp, cost)
                r2 = outcome(S1, k, e, sl, e + 2 * (e - sl), cost)
                rec[name] = np.nan if r1 is None else r1
                rec[name + " 2R"] = np.nan if r2 is None else r2
                rec[name + " c"] = cost / (e - sl) if e > sl else np.nan
                rec[name + " rr"] = (tp - e) / (e - sl) if e > sl else np.nan
            rows.append(rec)
        print(f"side {sgn}: {len(rows)} zones touched so far", file=sys.stderr)
    df = pd.DataFrame(rows)
    (Path(__file__).parent / "out").mkdir(exist_ok=True)
    df.to_pickle(Path(__file__).parent / "out" / f"v6_zona_reale_{sym}.pkl")
    return df


if __name__ == "__main__":
    run(sys.argv[1])
