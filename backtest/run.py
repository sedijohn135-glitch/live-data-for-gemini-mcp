"""Phase 1 (docs/TASK_bot.md §5): strategy v1 over the downloaded M1 history. Every variant is tested on the
in-sample months only; one combination is picked by the rule declared below; it runs once on the out-of-sample
months; plus the walk-forward, the spread sensitivity, the reference examples and the gate. Writes report/out/.
Usage: python -m backtest.run   (RAW_URL set = also check the aggregated candles against API candles)"""
import csv
import os
import time
from collections import Counter
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path


import core
import strategy
from backtest.download import fetch, load
from backtest.engine import run as run_orders

MIN = core.MIN
IN_SAMPLE_MONTHS, MIN_TRADES = 16, 150
BASE = strategy.Params()
# Stage 1: the default and each variant of §3 alone (the rest at default), plus the reference / live configuration.
VARIANTS = {
    "default": BASE,
    "FVG M15": replace(BASE, fvg_tf="M15"),
    "e -0.10": replace(BASE, e=-0.10), "e +0.10": replace(BASE, e=0.10), "e +0.25": replace(BASE, e=0.25),
    "expiry 60": replace(BASE, expiry_min=60), "expiry 240": replace(BASE, expiry_min=240),
    "TP-touch cancel": replace(BASE, tp_touch_cancel=True),
    "SL beyond X": replace(BASE, sl_mode="x"), "SL max 2.0 ATR": replace(BASE, sl_max=2.0),
    "exit B": replace(BASE, exit="B"), "exit C": replace(BASE, exit="C"),
    "time KZ+07-09": replace(BASE, time_filter="kz+07-09"), "time all day": replace(BASE, time_filter="all_day"),
    "bias Judas": replace(BASE, bias="judas"), "bias DOL": replace(BASE, bias="dol"),
    "news excluded": replace(BASE, news="exclude"),
    "reference (live config)": replace(BASE, fvg_tf="M15", time_filter="kz+07-09"),
}
DIMENSIONS = ("fvg_tf", "e", "expiry_min", "tp_touch_cancel", "sl_mode", "sl_max", "exit", "time_filter", "bias", "news")
RULE = (f"Pre-declared selection rule: on the in-sample months only, the tested combination with the highest "
        f"expectancy in R among those with at least {MIN_TRADES} trades. Stage 1 = the default and each variant alone; "
        "stage 2 = one combination: for every setting, the variant that beat the default's in-sample expectancy (with "
        f">= {MIN_TRADES} trades), the best one when several did. The pick runs once on the out-of-sample months.")
GATE = {"expectancy": 0.15, "profit_factor": 1.25, "trades": 100, "max_dd": 15, "positive_months": 60}


def rows(frame):
    return list(zip(frame.t.astype("int64").tolist(), frame.open.tolist(), frame.high.tolist(), frame.low.tolist(),
                    frame.close.tolist(), frame.volume.astype("int64").tolist()))


def aggregate(m1, minutes):
    """M5 / M15 / H1 from M1, by UTC-aligned buckets (the MT5 offset is whole hours)."""
    f = m1.assign(k=m1.t // (minutes * MIN) * (minutes * MIN))
    g = f.groupby("k").agg(open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last"),
                           volume=("volume", "sum")).reset_index().rename(columns={"k": "t"})
    return g


def check_aggregation(base, m1):
    """Aggregated candles vs the API's own on a sample of the last full weeks: mismatching OHLC per timeframe."""
    end = datetime.fromtimestamp(m1.t.iloc[-1] / 1000, timezone.utc).date() - timedelta(days=2)
    start = end - timedelta(days=14)
    out = {}
    for tf, minutes in (("M5", 5), ("M15", 15), ("H1", 60)):
        api = fetch(base, tf, start, end).set_index("t")
        mine = aggregate(m1, minutes).set_index("t")
        both = api.join(mine, rsuffix="_m1", how="inner")
        diff = both[["open", "high", "low", "close"]].values - both[["open_m1", "high_m1", "low_m1", "close_m1"]].values
        bad = int((abs(diff) > 1e-6).any(axis=1).sum())
        out[tf] = {"api": len(api), "matched": len(both), "mismatched": bad, "missing_in_m1": len(api) - len(both)}
    out["sample"] = f"{start} → {end} (UTC)"
    return out


def month_start(t_ms):
    s = core.server_time(t_ms)
    return s.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def metrics(res, start, end, trading_days):
    """§5 metrics of the results whose order was placed in [start, end)."""
    placed = [r for r in res if start <= r["placed_t"] < end]
    trades = sorted((r for r in placed if r.get("r") is not None), key=lambda r: r["fill_t"])
    rs = [r["r"] for r in trades]
    out = {"orders": len(placed), "trades": len(trades), "statuses": dict(Counter(r["status"] for r in placed))}
    if not trades:
        return out
    wins, losses = [x for x in rs if x > 0], [x for x in rs if x <= 0]
    cum = peak = dd = 0.0
    streak = longest = 0
    equity, eq_peak, eq_dd = 1.0, 1.0, 0.0
    for x in rs:
        cum += x
        peak, dd = max(peak, cum), max(dd, peak - cum)
        streak = streak + 1 if x < 0 else 0
        longest = max(longest, streak)
        equity *= 1 + 0.005 * x
        eq_peak, eq_dd = max(eq_peak, equity), max(eq_dd, 1 - equity / eq_peak)
    months = {}
    m = month_start(start)
    while core.ny_ms(m) < end:
        months[m] = 0.0
        m = (m + timedelta(days=32)).replace(day=1)
    for r in trades:
        months[month_start(r["fill_t"])] = months.get(month_start(r["fill_t"]), 0.0) + r["r"]

    def q(xs):
        xs = sorted(xs)
        return {k: round(core.quantile(xs, v), 2) for k, v in (("p50", 0.5), ("p75", 0.75), ("p90", 0.9))} | {"max": round(max(xs), 2)} if xs else {}

    out.update({
        "trades_per_day": round(len(trades) / max(1, trading_days), 2), "win%": round(100 * len(wins) / len(trades), 1),
        "avg_R": round(sum(rs) / len(rs), 3), "expectancy": round(sum(rs) / len(rs), 3), "total_R": round(sum(rs), 1),
        "profit_factor": round(sum(wins) / -sum(losses), 2) if losses and sum(losses) < 0 else None,
        "max_dd_R": round(dd, 1), "longest_losing_streak": longest,
        "positive_months%": round(100 * sum(v > 0 for v in months.values()) / len(months), 1),
        "months": {f"{k:%Y-%m}": round(v, 1) for k, v in sorted(months.items())},
        "equity_0.5%": round(equity, 3), "equity_max_dd%": round(100 * eq_dd, 1),
        "fill%": round(100 * len(trades) / len(placed), 1),
        "mae_winners_pts": q([r["mae"] for r in trades if r["r"] > 0]),
        "mae_losers_pts": q([r["mae"] for r in trades if r["r"] <= 0]),
        "mae_winners_atr": q([r["mae_a"] for r in trades if r["r"] > 0]),
        "mae_losers_atr": q([r["mae_a"] for r in trades if r["r"] <= 0]),
        "news_tagged": sum(r["news"] for r in trades),
    })
    return out


def gate(m):
    """Every gate condition: (name, value, needed, passed)."""
    pf = m.get("profit_factor") or 0
    return [("expectancy (R/trade)", m.get("expectancy", 0), f">= +{GATE['expectancy']}", m.get("expectancy", -9) >= GATE["expectancy"]),
            ("profit factor", pf, f">= {GATE['profit_factor']}", pf >= GATE["profit_factor"]),
            ("trades", m["trades"], f">= {GATE['trades']}", m["trades"] >= GATE["trades"]),
            ("max drawdown (R)", m.get("max_dd_R", 0), f"<= {GATE['max_dd']}", m.get("max_dd_R", 99) <= GATE["max_dd"]),
            ("positive months %", m.get("positive_months%", 0), f">= {GATE['positive_months']}", m.get("positive_months%", 0) >= GATE["positive_months"])]


def window_of(ms):
    hour = core.server_time(ms).hour
    return "London KZ 09-12" if 9 <= hour < 12 else "NY KZ 14-17" if 14 <= hour < 17 else "07-09" if 7 <= hour < 9 else "other"


POOL_RANK = ("PDH/PDL", "prev NY KZ", "London KZ", "Asian", "EQH/EQL", "M15 swing")


def pool_type(names):
    """The most significant pool a sweep took: PDH/PDL first, M15 swings last."""
    kinds = []
    for name in names:
        kind = "PDH/PDL" if name.startswith(("PDH", "PDL")) else "EQH/EQL" if name.startswith(("EQH", "EQL")) else \
            next((k for k in POOL_RANK if name.startswith(k)), name)
        kinds.append(kind)
    return min(kinds, key=lambda k: POOL_RANK.index(k) if k in POOL_RANK else 99)


def splits(res, orders, start, end):
    """R by fill window, direction, pool type, day bias and news tag."""
    by_id = {o["id"]: o for o in orders}
    trades = [r for r in res if r.get("r") is not None and start <= r["placed_t"] < end]
    keys = {"window": lambda r: window_of(r["fill_t"]), "direction": lambda r: r["side"],
            "pool": lambda r: pool_type(by_id[r["id"]]["pools"]), "day bias": lambda r: by_id[r["id"]]["bias"],
            "news-tagged": lambda r: "yes" if r["news"] else "no"}
    out = {}
    for name, key in keys.items():
        groups = {}
        for r in trades:
            groups.setdefault(key(r), []).append(r["r"])
        out[name] = {k: {"trades": len(v), "win%": round(100 * sum(x > 0 for x in v) / len(v), 1),
                         "expectancy": round(sum(v) / len(v), 3), "total_R": round(sum(v), 1)}
                     for k, v in sorted(groups.items())}
    return out


class Lab:
    """Candles once, detections cached by the settings that change them, engine runs per variant."""

    def __init__(self, m1):
        self.m1 = rows(m1)
        self.m5, self.m15, self.h1 = (rows(aggregate(m1, n)) for n in (5, 15, 60))
        self.cache = {}
        self.day_of = lambda ms: core.bucket(ms, "D1")

    def orders(self, p):
        key = (p.fvg_tf, p.e, p.sl_mode, p.sl_max, p.exit, p.bias, p.spread, p.leg_half, p.sweep_type, p.no_wall,
               p.crt_bias)  # all that detect() reads
        if key not in self.cache:
            stats, trace = Counter(), []
            t0 = time.time()
            found = strategy.detect(self.m5, self.m15, self.h1, p, stats=stats, trace=trace)
            self.cache[key] = (found, stats, trace)
            print(f"  detect {key}: {len(found)} orders in {time.time() - t0:.0f} s", flush=True)
        return self.cache[key]

    def run(self, p, blackouts=(), news_times=None):
        found, stats, _ = self.orders(p)
        return run_orders(found, self.m1, p, self.day_of, blackouts, news_times), found, stats


def trading_days(m5, start, end):
    return len({core.bucket(b[0], "D1") for b in m5 if start <= b[0] < end})


def periods(lab):
    """In-sample = the first 16 months of data, out-of-sample = the rest: (month1, is_start, is_end, oos_end)."""
    month1 = month_start(lab.m5[0][0])  # the first month of data (2024-12: the market opened Monday 12-02)
    split = month1
    for _ in range(IN_SAMPLE_MONTHS):
        split = (split + timedelta(days=32)).replace(day=1)
    return month1, core.ny_ms(month1), core.ny_ms(split), lab.m5[-1][0] + 5 * MIN


def main():
    m1 = load("M1")
    first = datetime.fromtimestamp(m1.t.iloc[0] / 1000, timezone.utc)
    lab = Lab(m1)
    month1, is_start, is_end, oos_end = periods(lab)
    days_is, days_oos = trading_days(lab.m5, is_start, is_end), trading_days(lab.m5, is_end, oos_end)
    print(f"M1 {len(lab.m1)} · M5 {len(lab.m5)} · in-sample {core.when(is_start)} → {core.when(is_end)} ({days_is} days) · "
          f"out-of-sample → {core.when(oos_end)} ({days_oos} days)", flush=True)
    report = {"data": {"m1": len(lab.m1), "first_utc": f"{first:%Y-%m-%d %H:%M}", "in_sample": [core.when(is_start), core.when(is_end)],
                       "out_of_sample": [core.when(is_end), core.when(oos_end)], "days_is": days_is, "days_oos": days_oos},
              "rule": RULE, "variants": {}}
    if os.environ.get("RAW_URL"):
        report["aggregation_check"] = check_aggregation(os.environ["RAW_URL"].rstrip("/"), m1)

    results = {}
    for name, p in VARIANTS.items():  # stage 1, in-sample only
        res, found, stats = lab.run(p)
        results[name] = (p, res, found, stats)
        report["variants"][name] = {"params": asdict(p), "in_sample": metrics(res, is_start, is_end, days_is),
                                    "sweeps": dict(stats)}
    base_m = report["variants"]["default"]["in_sample"]
    combo = {}
    for dim in DIMENSIONS:  # stage 2: the variants that beat the default in-sample
        best = None
        for name, v in report["variants"].items():
            p, m = VARIANTS[name], v["in_sample"]
            if name in ("default", "reference (live config)") or getattr(p, dim) == getattr(BASE, dim):
                continue
            if m["trades"] >= MIN_TRADES and m.get("expectancy", -9) > base_m.get("expectancy", -9):
                if best is None or m["expectancy"] > best[1]:
                    best = (getattr(p, dim), m["expectancy"])
        if best:
            combo[dim] = best[0]
    if combo and len(combo) > 1:
        p = replace(BASE, **combo)
        res, found, stats = lab.run(p)
        name = "combination: " + ", ".join(f"{k}={v}" for k, v in combo.items())
        VARIANTS[name] = p
        results[name] = (p, res, found, stats)
        report["variants"][name] = {"params": asdict(p), "in_sample": metrics(res, is_start, is_end, days_is),
                                    "sweeps": dict(stats)}
    eligible = {n: v for n, v in report["variants"].items() if v["in_sample"]["trades"] >= MIN_TRADES}
    pick = max(eligible, key=lambda n: eligible[n]["in_sample"]["expectancy"]) if eligible else "default"
    report["selected"] = pick
    p, res, found, _ = results[pick]
    oos = metrics(res, is_end, oos_end, days_oos)  # the one out-of-sample run
    report["oos"] = oos
    report["gate"] = gate(oos)
    report["splits"] = {"in_sample": splits(res, found, is_start, is_end), "out_of_sample": splits(res, found, is_end, oos_end)}
    report["spread"] = {}
    for sp in (0.10, 0.15, 0.20, 0.30):
        r2, _, _ = lab.run(replace(p, spread=sp))
        report["spread"][sp] = {"in_sample": metrics(r2, is_start, is_end, days_is), "out_of_sample": metrics(r2, is_end, oos_end, days_oos)}

    blocks, b = [], month1  # walk-forward: 4 blocks of 6 months; blocks 2-4 picked on all earlier data
    for _ in range(4):
        nxt = b
        for _ in range(6):
            nxt = (nxt + timedelta(days=32)).replace(day=1)
        blocks.append((core.ny_ms(b), min(core.ny_ms(nxt), oos_end)))
        b = nxt
    report["walk_forward"] = []
    for k, (b0, b1) in enumerate(blocks):
        days_b = trading_days(lab.m5, b0, b1)
        row = {"block": f"{core.when(b0)[:5]} → {core.when(b1)[:5]}", "selected": report["selected"],
               "selected_result": metrics(results[pick][1], b0, b1, days_b)}
        if k:
            need = MIN_TRADES * k * 6 // IN_SAMPLE_MONTHS
            train = {n: metrics(results[n][1], is_start, b0, trading_days(lab.m5, is_start, b0)) for n in results}
            ok = {n: m for n, m in train.items() if m["trades"] >= need}
            wf = max(ok, key=lambda n: ok[n]["expectancy"]) if ok else "default"
            row.update(walk_forward_pick=wf, walk_forward_result=metrics(results[wf][1], b0, b1, days_b), min_trades=need)
        report["walk_forward"].append(row)

    ref = VARIANTS["reference (live config)"]
    ref_orders, _, trace = lab.orders(ref)
    ref_res = {r["id"]: r for r in results["reference (live config)"][1]}
    report["reference"] = reference_examples(ref_orders, trace, ref_res)
    report["examples"] = [r for r in res if r.get("r") is not None]
    from report import write  # matplotlib only here
    path = write(report, results, lab, pick, (is_start, is_end, oos_end))
    print(f"report: {path}")


EXAMPLES = (("a", "SELL", "12-01", 3677.38, "2026-12-01 SELL: 11-30 high 3676.84, X 3677.38 at 14:30; M15 bearish FVG 3653.83-3662.21; first retest 16:55"),
            ("b", "BUY", "12-02", 3570.77, "2026-12-02 BUY: PDL 3587.57, X 3570.77 at 05:15; M15 bullish FVG 3588.30-3594.07; first retest 07:45"),
            ("c", "BUY", "12-02", 3630.48, "2026-12-02 BUY: NY EQL 3631.39/3631.53, X 3630.48 at 15:12; M15 bullish FVG 3639.91-3645.42; first retest 16:20-16:40"))


def reference_examples(orders, trace, res):
    """§5 reference examples with the reference configuration: the order found, or how its sweeps ended."""
    out = []
    for key, side, day, x, text in EXAMPLES:
        hit = [o for o in orders if o["side"] == side and core.when(o["x_t"]).startswith(day) and abs(o["x"] - x) < 0.01]
        ended = [t for t in trace if t["side"] == side and core.when(t["x_t"]).startswith(day) and abs(t["x"] - x) < 0.01]
        row = {"example": key, "expected": text}
        if hit:
            o, r = hit[0], res.get(hit[0]["id"], {})
            row.update(found=True, pools=o["pools"], x=f"{o['x']:.2f} at {core.when(o['x_t'])}", choch=core.when(o["choch_t"]),
                       zone=f"{o['fvg']['lo']:.2f}-{o['fvg']['hi']:.2f} ({o['fvg']['tf']}, c1 {core.when(o['fvg']['c1_t'])})",
                       entry=round(o["entry"], 2), sl=round(o["sl"], 2), tp=round(o["tp"], 2),
                       placed=core.when(o["placed_t"]), result=r.get("status"),
                       fill=r.get("fill_t") and core.when(r["fill_t"]), r=r.get("r") and round(r["r"], 2))
        else:
            row.update(found=False, sweeps=[{"pools": t["pools"], "breach": core.when(t["breach_t"]), "x": f"{t['x']:.2f} at {core.when(t['x_t'])}",
                                             "choch": t["choch_t"] and core.when(t["choch_t"]), "ended": t["end"], "at": core.when(t["at"])}
                                            for t in ended])
        out.append(row)
    return out


def grouped(res, start, end, keys_of):
    """R per group of the trades placed in [start, end); keys_of(result) -> the groups it belongs to."""
    groups = {}
    for r in res:
        if r.get("r") is not None and start <= r["placed_t"] < end:
            for key in keys_of(r):
                groups.setdefault(key, []).append(r["r"])
    return {k: {"trades": len(v), "win%": round(100 * sum(x > 0 for x in v) / len(v), 1),
                "expectancy": round(sum(v) / len(v), 3), "total_R": round(sum(v), 1)} for k, v in sorted(groups.items())}


def check(name):
    """ONE run of the configuration in config.yaml (no variants, no selection): in-sample / out-of-sample, BUY /
    SELL, the V17 windows of the fill time and the reference examples. Writes report/out/v<version>/."""
    import live  # config.yaml -> Params
    p, version = live.params(), live.VERSION
    lab = Lab(load("M1"))
    _, is_start, is_end, oos_end = periods(lab)
    res, found, stats = lab.run(p)
    trace = lab.orders(p)[2]
    days = {"in_sample": trading_days(lab.m5, is_start, is_end), "out_of_sample": trading_days(lab.m5, is_end, oos_end)}
    spans = {"in_sample": (is_start, is_end), "out_of_sample": (is_end, oos_end)}
    rep = {"name": name, "version": version, "params": asdict(p), "sweeps": dict(stats),
           "data": {"in_sample": [core.when(is_start), core.when(is_end)], "out_of_sample": [core.when(is_end), core.when(oos_end)],
                    "days_is": days["in_sample"], "days_oos": days["out_of_sample"]}}
    for part, (a, b) in spans.items():
        rep[part] = metrics(res, a, b, days[part])
        rep[f"{part}_direction"] = grouped(res, a, b, lambda r: [r["side"]])
        rep[f"{part}_windows"] = grouped(res, a, b, lambda r: core.windows_at(r["fill_t"]) or ["jashtë dritareve V17"])
    rep["reference"] = reference_examples(found, trace, {r["id"]: r for r in res})
    from report import write_check
    print(f"report: {write_check(rep, res, is_end)}")


H_RULE = ("Rregulli i vendimit, i deklaruar para ekzekutimit (ai i Phase 1): vetëm mbi muajt in-sample, fiton "
          f"expectancy më e lartë mes v1.1 dhe H5 / H6 / H7 (secila veçmas mbi v1.1) që kanë të paktën {MIN_TRADES} "
          "trade. Vetëm fituesi ekzekutohet një herë mbi out-of-sample, me portën. Out-of-sample i të tjerave mbetet "
          "i paparë, që të mbetet i pastër për teste të ardhshme.")
INFO_SPANS = {"14:00–14:30": (840, 870), "15:00–15:30": (900, 930), "16:00–16:30": (960, 990), "15:30–18:00": (930, 1080)}


def hypotheses():
    """H5 / H6 / H7 each alone on top of v1.1 (config.yaml), decided by H_RULE on the in-sample months; the pick
    runs once on the out-of-sample months. Info only: v1.1 by fill-time spans. Writes report/out/hypotheses/."""
    import live
    base = live.params()
    lab = Lab(load("M1"))
    _, is_start, is_end, oos_end = periods(lab)
    days_is, days_oos = trading_days(lab.m5, is_start, is_end), trading_days(lab.m5, is_end, oos_end)
    sd = strategy.seek_destroy_blackouts(lab.m5)
    tests = {"v1.1": (base, ()), "H5 FVG në discount/premium të këmbës": (replace(base, leg_half=True), ()),
             "H6 Seek & Destroy (pa mbushje 14–18)": (base, sd),
             "H7 lunch 18:00–20:30": (replace(base, time_filter="all_day_lunch_18_2030"), ())}
    rep = {"rule": H_RULE, "params": asdict(base), "seek_destroy_days": len(sd), "in_sample": {}, "sweeps": {},
           "data": {"in_sample": [core.when(is_start), core.when(is_end)], "out_of_sample": [core.when(is_end), core.when(oos_end)],
                    "days_is": days_is, "days_oos": days_oos}}
    results = {}
    for name, (p, blackouts) in tests.items():
        res, _, stats = lab.run(p, blackouts)
        results[name] = res
        rep["in_sample"][name] = metrics(res, is_start, is_end, days_is)
        rep["sweeps"][name] = dict(stats)
    eligible = {n: m for n, m in rep["in_sample"].items() if m["trades"] >= MIN_TRADES}
    pick = max(eligible, key=lambda n: eligible[n]["expectancy"]) if eligible else "v1.1"
    rep["selected"] = pick
    rep["oos"] = metrics(results[pick], is_end, oos_end, days_oos)  # the one out-of-sample run
    rep["gate"] = gate(rep["oos"])

    def spans_of(r):
        s = core.server_time(r["fill_t"])
        minute = s.hour * 60 + s.minute
        return [k for k, (a, b) in INFO_SPANS.items() if a <= minute < b]

    rep["info"] = {part: grouped(results["v1.1"], a, b, spans_of)
                   for part, (a, b) in (("in_sample", (is_start, is_end)), ("out_of_sample", (is_end, oos_end)))}
    from report import write_hypotheses
    print(f"report: {write_hypotheses(rep)}")


CALENDAR = Path(__file__).parent / "usd_high_news_2020-2026.csv"  # ForexFactory USD high impact, MT5 times
CAL_RULE = ("Rregulli i vendimit, i deklaruar para ekzekutimit (ai i Phase 1): vendim vetëm mbi in-sample; fiton "
            f"expectancy-ja më e lartë mes v1.1-cal dhe H1a, H1b, H2, H3, H4 (secila veçmas mbi v1.1-cal) me të paktën "
            f"{MIN_TRADES} trade. Vetëm fituesi ekzekutohet një herë mbi out-of-sample (2020–2022, i paparë), me portën.")


def load_calendar(path=CALENDAR):
    """The USD high-impact news (TASK_bot §3.10) -> the sorted ms of their MT5 times."""
    with open(path) as f:
        return sorted(core.ny_ms(datetime.strptime(r["time_mt5"], "%Y-%m-%d %H:%M")) for r in csv.DictReader(f))


def calendar_research():
    """v1.1-cal (v1.1 with the real news calendar instead of the fixed US data times) and H1a / H1b / H2 / H3 / H4,
    each alone on top of it. In-sample 2023-01-01 -> the data end (already seen), out-of-sample 2020-01-01 ->
    2022-12-31 (unseen). Decided by CAL_RULE on in-sample; the pick runs once out-of-sample. Info (in-sample only):
    v1.1-cal by fill time, and the fills near real news had they not been excluded. Writes report/out/v1.1-cal/."""
    import live
    base, news = live.params(), load_calendar()
    lab = Lab(load("M1"))
    oos_start, is_start, end = core.ny_ms(datetime(2020, 1, 1)), core.ny_ms(datetime(2023, 1, 1)), lab.m5[-1][0] + 5 * MIN
    days_is, days_oos = trading_days(lab.m5, is_start, end), trading_days(lab.m5, oos_start, is_start)
    print(f"M1 {len(lab.m1)} · in-sample {core.when(is_start)} → {core.when(end)} ({days_is} days) · "
          f"out-of-sample 2020-01-01 → 2022-12-31 ({days_oos} days)", flush=True)
    rep = {"rule": CAL_RULE, "params": asdict(base), "news_events": len(news), "m1": len(lab.m1), "in_sample": {},
           "data": {"in_sample": ["2023-01-01", core.when(end)], "out_of_sample": ["2020-01-01", "2022-12-31"],
                    "days_is": days_is, "days_oos": days_oos}, "statuses": {}}

    def excluded(res):
        return sum(r["status"] == "news excluded" and is_start <= r["placed_t"] < end for r in res)

    fixed, _, _ = lab.run(base)  # v1.1 as before: the fixed 15:15 / 15:30 / 17:00 times
    results = {"v1.1-cal": lab.run(base, news_times=news)[0]}
    rep["news_exclusion_is"] = {"fixed times": excluded(fixed), "calendar": excluded(results["v1.1-cal"])}
    for name, p in (("H1a wick (mbyllje brenda nivelit)", replace(base, sweep_type="wick")),
                    ("H1b Type 7 / TBS", replace(base, sweep_type="tbs")),
                    ("H2 pa mur H1/H4", replace(base, no_wall=True)),
                    ("H3 bias CRT ditor", replace(base, crt_bias=True))):
        results[name] = lab.run(p, news_times=news)[0]
    taken, fp_stats = [], Counter()
    strategy.detect(lab.m5, lab.m15, lab.h1, base, taken_log=taken)
    fp = strategy.first_presented(lab.m1, lab.m15, lab.h1, taken, base, stats=fp_stats)
    results["H4 First Presented FVG"] = run_orders(fp, lab.m1, base, lab.day_of, news_times=news)
    rep["h4_windows"] = dict(fp_stats)
    for name, res in results.items():
        rep["in_sample"][name] = metrics(res, is_start, end, days_is)
    eligible = {n: m for n, m in rep["in_sample"].items() if m["trades"] >= MIN_TRADES}
    pick = max(eligible, key=lambda n: eligible[n]["expectancy"]) if eligible else "v1.1-cal"
    rep["selected"] = pick
    rep["oos"] = metrics(results[pick], oos_start, is_start, days_oos)  # the one out-of-sample run
    rep["gate"] = gate(rep["oos"])

    def spans_of(r):
        s = core.server_time(r["fill_t"])
        return [k for k, (a, b) in INFO_SPANS.items() if a <= s.hour * 60 + s.minute < b]

    rep["info_spans"] = grouped(results["v1.1-cal"], is_start, end, spans_of)
    tagged, _, _ = lab.run(replace(base, news="tag"), news_times=news)  # the news fills, had they been allowed
    rep["info_news"] = grouped(tagged, is_start, end, lambda r: ["±30 min nga lajmet"] if r["news"] else ["të tjerat"])
    from report import write_calendar
    print(f"report: {write_calendar(rep)}")


if __name__ == "__main__":
    import sys
    {"check": lambda: check("v1.1 (config.yaml)"), "hypotheses": hypotheses, "calendar": calendar_research}.get(
        sys.argv[1] if sys.argv[1:] else "", main)()
