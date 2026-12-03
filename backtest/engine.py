"""Backtest engine (docs/TASK_bot.md §4): event-driven on M1 Bid candles, Ask = Bid + spread. Pure Python, so the
server can reuse simulate() to record what price did after each live candidate."""
import bisect

import core
from strategy import MIN, TIME_FILTERS, in_windows, news_tagged

CANCELLED = {"first test missed": "first test missed", "expired": "expired", "tp touched": "tp touched",
             "pending": "pending at data end"}


def simulate(o, m1, k0, p, news_times=None, blackouts=()):
    """One order from M1 index k0 (the first candle after placement) -> its result dict.
    Pricing: v1 (p.bid_levels False) treats the BUY entry as an Ask price and SELL SL / TP as Ask prices; v1.1
    (True) has every level in Bid for both sides, so a BUY fills when the Bid reaches the entry (MT5 price = entry +
    spread) and SELL SL / TP trigger when the Bid reaches them (MT5 = + spread). The spread is paid in the price.
    Before the fill (core.pending_limit): expiry, the first test (on M1 or closed M5 candles), the TP touch variant.
    After it: stops plus slippage; worst case in one candle: SL before TP, a fill and an SL = a loss, no TP in the
    fill candle. news_times: high-impact news (ms) for the ±30 min check, default the US data times. blackouts:
    [(from_ms, to_ms)] with no fills (H6)."""
    buy, sp, a = o["side"] == "BUY", p.spread, o["a"]
    sgn, entry = (1 if buy else -1), o["entry"]
    res = {"id": o["id"], "side": o["side"], "placed_t": o["placed_t"], "fill_t": None, "exit_t": None, "r": None,
           "mae": None, "mae_a": None, "news": False}
    ask = 0.0 if p.bid_levels else sp  # added to the Bid where v1 compares Ask prices
    expiry = o["placed_t"] + p.expiry_min * MIN  # from the variant's params, not the detection cache
    status, at = core.pending_limit(o["side"], entry, expiry, m1, k0, a, ask, o["tp"], p.tp_touch_cancel,
                                    5 if p.first_test_tf == "M5" else 1)
    if status != "filled":
        return {**res, "status": CANCELLED[status], "exit_t": at}
    fill = at
    t_fill = m1[fill][0]
    if news_times is None:
        tagged = news_tagged(t_fill)
    else:  # the calendar (sorted ms): any event within 30 min of the fill
        x = bisect.bisect_left(news_times, t_fill - 30 * MIN)
        tagged = x < len(news_times) and news_times[x] <= t_fill + 30 * MIN
    res.update(fill_t=t_fill, news=tagged)
    if not in_windows(t_fill, TIME_FILTERS[p.time_filter]):
        return {**res, "status": "fill outside the time filter", "fill_t": None}
    if p.news == "exclude" and tagged:
        return {**res, "status": "news excluded", "fill_t": None}
    if any(a_ <= t_fill < b_ for a_, b_ in blackouts):
        return {**res, "status": "seek & destroy: no fills 14-18", "fill_t": None}

    cost = sp if p.bid_levels else 0.0  # v1.1: the spread is paid in the fill (BUY) or the exit (SELL) price
    price = entry + cost if buy else entry  # what the fill cost
    exit_add = 0.0 if buy else cost  # SELL exits at the Ask
    risk = o["risk"] + cost + p.commission + p.slippage  # 1R: entry to SL plus costs
    stop, half, worst = o["sl"], None, entry
    hit = lambda level, b: (b[2] >= level) if buy else (b[3] + ask <= level)  # noqa: E731  TP side
    stopped = lambda level, b: (b[3] <= level) if buy else (b[2] + ask >= level)  # noqa: E731  SL side
    for k in range(fill, len(m1)):
        b = m1[k]
        t = b[0]
        worst = min(worst, b[3]) if buy else max(worst, b[2] + sp)
        if stopped(stop, b):
            out = stop - sgn * p.slippage + exit_add
            status = "SL" if half is None else "BE"
            break
        if k == fill:
            continue
        if o.get("tp1") is not None and half is None and hit(o["tp1"], b):
            half = (o["tp1"] + exit_add - price) * sgn  # 50% out at 1R, the rest to break-even
            stop = price if buy else price - exit_add  # the SL moved to the fill price
            if stopped(stop, b):  # back at the entry in the same candle: worst case
                out, status = stop - sgn * p.slippage + exit_add, "BE"
                break
        if hit(o["tp"], b):
            out, status = o["tp"] + exit_add, "TP"
            break
    else:
        return {**res, "status": "open at data end"}
    pnl = (out - price) * sgn
    if half is not None:
        pnl = 0.5 * half + 0.5 * pnl
    mae = max(0.0, (price - worst) * sgn)
    return {**res, "status": status, "exit_t": t, "exit": out, "r": (pnl - p.commission) / risk,
            "mae": mae, "mae_a": mae / a}


def run(orders, m1, p, day_of, blackouts=(), news_times=None):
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
        res = simulate(o, m1, bisect.bisect_left(t1, o["placed_t"]), p, news_times, blackouts)
        if res["fill_t"] is not None and sum(x["fill_t"] < res["fill_t"] for x in d) >= 2:
            res = {**res, "status": "daily limit", "fill_t": None, "r": None}
        if res["fill_t"] is not None and res["r"] is not None:
            d.append(res)
        out.append(res)
    return out
