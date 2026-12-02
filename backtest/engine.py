"""Backtest engine (docs/TASK_bot.md §4): event-driven on M1 Bid candles, Ask = Bid + spread. Pure Python, so the
server can reuse simulate() to record what price did after each live candidate."""
import bisect

from strategy import MIN, TIME_FILTERS, in_windows, news_tagged


def simulate(o, m1, k0, p):
    """One order from M1 index k0 (the first candle after placement) -> its result dict.
    Fills: BUY when Bid low + spread <= entry, SELL when Bid high >= entry, at the entry. Before the fill: cancel at
    expiry, after a missed first test (within 0.2 A, then 0.5 A away), or on a TP touch (variant). Stops: BUY when
    Bid low <= SL, SELL when Bid high + spread >= SL, plus slippage. Worst case in one candle: SL before TP, a fill
    and an SL = a loss, and no TP in the fill candle."""
    buy, sp, a = o["side"] == "BUY", p.spread, o["a"]
    sgn, entry = (1 if buy else -1), o["entry"]
    res = {"id": o["id"], "side": o["side"], "placed_t": o["placed_t"], "fill_t": None, "exit_t": None, "r": None,
           "mae": None, "mae_a": None, "news": False}
    near, fill = False, None
    expiry = o["placed_t"] + p.expiry_min * MIN  # from the variant's params, not the detection cache
    for k in range(k0, len(m1)):
        t, _, hi, lo, _, _ = m1[k]
        if t >= expiry:
            return {**res, "status": "expired", "exit_t": t}
        lo_, hi_ = (lo + sp, hi + sp) if buy else (lo, hi)  # the side of the book a limit fills on
        if (lo_ <= entry) if buy else (hi_ >= entry):
            fill = k
            break
        if p.tp_touch_cancel and ((hi >= o["tp"]) if buy else (lo + sp <= o["tp"])):
            return {**res, "status": "tp touched", "exit_t": t}
        if near and ((hi_ >= entry + 0.5 * a) if buy else (lo_ <= entry - 0.5 * a)):
            return {**res, "status": "first test missed", "exit_t": t}
        near = near or ((lo_ <= entry + 0.2 * a) if buy else (hi_ >= entry - 0.2 * a))
    if fill is None:
        return {**res, "status": "pending at data end"}
    t_fill = m1[fill][0]
    res.update(fill_t=t_fill, news=news_tagged(t_fill))
    if not in_windows(t_fill, TIME_FILTERS[p.time_filter]):
        return {**res, "status": "fill outside the time filter", "fill_t": None}
    if p.news == "exclude" and res["news"]:
        return {**res, "status": "news excluded", "fill_t": None}

    risk = o["risk"] + p.commission + p.slippage  # 1R: entry to SL plus costs
    stop, half, worst = o["sl"], None, entry
    for k in range(fill, len(m1)):
        t, _, hi, lo, _, _ = m1[k]
        worst = min(worst, lo) if buy else max(worst, hi + sp)
        if (lo <= stop) if buy else (hi + sp >= stop):
            out = stop - sgn * p.slippage
            pnl = (out - entry) * sgn
            status = "SL" if half is None else "BE"
            break
        if k == fill:
            continue
        if o.get("tp1") is not None and half is None and ((hi >= o["tp1"]) if buy else (lo + sp <= o["tp1"])):
            half, stop = (o["tp1"] - entry) * sgn, entry  # 50% out at 1R, the rest to break-even
            if (lo <= stop) if buy else (hi + sp >= stop):  # back at the entry in the same candle: worst case
                out, status = stop - sgn * p.slippage, "BE"
                pnl = (out - entry) * sgn
                break
        if (hi >= o["tp"]) if buy else (lo + sp <= o["tp"]):
            out, status = o["tp"], "TP"
            pnl = (out - entry) * sgn
            break
    else:
        return {**res, "status": "open at data end"}
    if half is not None:
        pnl = 0.5 * half + 0.5 * pnl
    mae = max(0.0, (entry - worst) * sgn)
    return {**res, "status": status, "exit_t": t, "exit": out, "r": (pnl - p.commission) / risk,
            "mae": mae, "mae_a": mae / a}


def run(orders, m1, p, day_of):
    """All orders in placement order, with the daily limits: at most 2 trades (fills) a day, and no new orders once
    the day is at -2R. day_of(ms) -> the trading day key."""
    t1 = [b[0] for b in m1]
    out, days = [], {}
    for o in sorted(orders, key=lambda x: x["placed_t"]):
        d = days.setdefault(day_of(o["placed_t"]), [])  # results of the day's trades
        done = [x for x in d if x["exit_t"] is not None and x["exit_t"] <= o["placed_t"]]
        if sum(x["fill_t"] < o["placed_t"] for x in d) >= 2 or sum(x["r"] for x in done) <= -2:
            out.append({"id": o["id"], "side": o["side"], "placed_t": o["placed_t"], "status": "daily limit",
                        "fill_t": None, "r": None})
            continue
        res = simulate(o, m1, bisect.bisect_left(t1, o["placed_t"]), p)
        if res["fill_t"] is not None and sum(x["fill_t"] < res["fill_t"] for x in d) >= 2:
            res = {**res, "status": "daily limit", "fill_t": None, "r": None}
        if res["fill_t"] is not None and res["r"] is not None:
            d.append(res)
        out.append(res)
    return out
