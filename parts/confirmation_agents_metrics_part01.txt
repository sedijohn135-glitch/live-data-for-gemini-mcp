"""Agent 14 · Candle Mathematician: measures every closed candle of the visit and every number of the trade right
now. Facts only: no opinion, no decision."""
from core import atr, displacement

from ..contract import MIN, NEVER, Spec, body, fmt, lower, not_applicable, report, rng, since, up, upper

SPEC = Spec(
    name="CandleMathematicianAgent", key="metrics",
    role="Measures every candle (body, wicks, close, range vs ATR, rejection, engulfing, displacement, closes beyond "
         "the zone) and the trade's numbers now (R, RR to each TP, distance to the SL). Facts, never an opinion.",
    prompt="""You are the Candle Mathematician Agent. Your responsibility is to measure, not to guess: every closed
candle of the zone visit on M1 and M5 (body, upper and lower wick, close position, range against ATR), every
rejection, every engulfing, every displacement, every close beyond the zone, and the numbers of the trade right now:
price in R from the entry, the distance to the SL, the RR to each TP after the spread, the TP distances in ATR. You
give the other agents and the human exact numbers. You never recommend an entry and you never decide.""",
    inputs=("setup", "geo", "touch", "m1", "m5", "bid", "ask"),
    forbidden=NEVER + ("give an opinion or a recommendation", "estimate what it did not measure"),
    scoring="No score of the setup: PASS with the measurements once the zone is touched (NOT_APPLICABLE before; no "
            "live quote: CAUTION, needs data). BUY terms. Per candle: body / upper wick / lower wick in % of the "
            "range, "
            "close position (0 = low, 100 = high), range / ATR14 of its timeframe, and tags: rejection (lower wick >= "
            "50%, close in the top 40%), upperRejection (the mirror), bullEngulfing / bearEngulfing (the body engulfs "
            "the previous opposite body), displacementUp / displacementDown (body >= 60% of the range, range >= 1.8 "
            "ATR10), doji (body <= 10%), marubozu (body >= 90%), closeBeyondNear, closeThroughFar. Counts over the "
            "whole visit. Trade now: R = (exit price - entry) / risk, SL distance in R, RR to each TP from the live "
            "entry price (Ask BUY / Bid SELL) after the spread, TP distance / ATR M5, deepest penetration of the zone.",
    output={"m1Candles": "[candle: t, tf, dir, body, upper, lower, close, atr, tags]", "m5Candles": "[candle]",
            "counts": "{tag: n} over the visit", "rNow": "float", "slDistanceR": "float", "rrLive": "[float]",
            "tpDistanceAtr": "[float]", "depthPct": "int", "atrM1": "float", "atrM5": "float"},
    recommendations=("NO_OPINION",),
)
TAGS = ("rejection", "upperRejection", "bullEngulfing", "bearEngulfing", "displacementUp", "displacementDown", "doji",
        "marubozu", "closeBeyondNear", "closeThroughFar")


def anatomy(bars, j, g, tf):
    """One closed candle measured, in BUY terms (dir +1 = with the setup)."""
    b, r = bars[j], rng(bars[j])
    a = atr(bars, 14, j) if j else r
    pct = lambda x: round(100 * x / r) if r else 0  # noqa: E731
    tags = []
    if r:
        tags += ["rejection"] * (lower(b) >= 0.5 * r and b[4] - b[3] >= 0.6 * r)
        tags += ["upperRejection"] * (upper(b) >= 0.5 * r and b[2] - b[4] >= 0.6 * r)
        tags += ["doji"] * (body(b) <= 0.1 * r) + ["marubozu"] * (body(b) >= 0.9 * r)
        if j >= 10 and body(b) >= 0.6 * r and displacement(bars, j) >= 1.8:
            tags.append("displacementUp" if up(b) else "displacementDown")
    if j:
        p = bars[j - 1]
        if up(b) and p[4] < p[1] and b[4] >= p[1] and b[1] <= p[4] and body(b) > body(p):
            tags.append("bullEngulfing")
        if b[4] < b[1] and up(p) and b[4] <= p[1] and b[1] >= p[4] and body(b) > body(p):
            tags.append("bearEngulfing")
    tags += ["closeBeyondNear"] * (b[4] > g.near) + ["closeThroughFar"] * (b[4] < g.far)
    return {"t": b[0], "tf": tf, "dir": (b[4] > b[1]) - (b[4] < b[1]), "body": pct(body(b)), "upper": pct(upper(b)),
            "lower": pct(lower(b)), "close": pct(b[4] - b[3]), "atr": round(r / a, 2) if a else None, "tags": tags}


def run(ctx):
    t, g, m1, m5, st = ctx["touch"], ctx["geo"], ctx["m1"], ctx["m5"], ctx["setup"]
    if not t["touched"]:
        return not_applicable(SPEC, "zone not touched yet", m1Candles=[], m5Candles=[], counts={}, rNow=None,
                              slDistanceR=None, rrLive=[], tpDistanceAtr=[], depthPct=0, atrM1=None, atrM5=None)
    d = st["digits"]
    k0, j0 = since(m1, t["visitStart"]), since(m5, t["visitStart"] // (5 * MIN) * (5 * MIN))
    c1 = [anatomy(m1, j, g, "M1") for j in range(max(0, k0 - 3), len(m1))]
    c5 = [anatomy(m5, j, g, "M5") for j in range(max(0, j0 - 3), len(m5))]
    visit = [c for c in c1 if c["t"] >= t["visitStart"]]
    counts = {tag: sum(tag in c["tags"] for c in visit) for tag in TAGS}
    counts.update(withCandles=sum(c["dir"] > 0 for c in visit), againstCandles=sum(c["dir"] < 0 for c in visit),
                  closed=len(visit))
    a1, a5 = atr(m1), (atr(m5) if m5 else None)
    deepest = min([b[3] for b in m1[k0:]] or [g.near])
    depth = round(100 * (g.near - deepest) / g.width)
    bid, ask = ctx["bid"], ctx["ask"]
    facts = [f"{len(visit)} closed M1 in the visit: {counts['rejection']} rejection(s), {counts['bullEngulfing']} "
             f"engulfing(s) with / {counts['bearEngulfing']} against, {counts['withCandles']} candles with / "
             f"{counts['againstCandles']} against; deepest {depth}% into the zone"]
    if c5:
        x = c5[-1]
        facts.append(f"last M5: body {x['body']}%, upper wick {x['upper']}%, lower wick {x['lower']}%, close at "
                     f"{x['close']}% of its range, {x['atr']}x ATR")
    if bid is None:
        return report(SPEC, "CAUTION", 60, 40, evidence_for=facts, needs_more_data=True,
                      summary="no live quote: candles measured, trade numbers not", recommendation="NO_OPINION",
                      m1Candles=c1[-30:], m5Candles=c5[-12:], counts=counts, rNow=None, slDistanceR=None, rrLive=[],
                      tpDistanceAtr=[], depthPct=depth, atrM1=round(a1, d), atrM5=a5 and round(a5, d))
    entry_px = g.px(ask if g.s > 0 and ask else bid)  # what a manual entry now pays (Ask BUY / Bid SELL)
    exit_px = g.px(bid if g.s > 0 or not ask else ask)
    r_now, to_sl = (exit_px - g.entry) / g.risk, (exit_px - g.sl) / g.risk
    rr = [round((tp - entry_px) / (entry_px - g.sl), 2) for tp in g.tps] if entry_px > g.sl else []
    dist = [round((tp - exit_px) / a5, 1) for tp in g.tps] if a5 else []
    facts.append(f"now {r_now:+.2f}R from the entry {fmt(g.px(g.entry), d)}, {to_sl:.2f}R above the SL"
                 + (f"; RR from {fmt(g.px(entry_px), d)}: " + " / ".join(f"TP{i} {x:.1f}" for i, x in
                                                                        enumerate(rr, 1)) if rr else ""))
    return report(SPEC, "PASS", 100, 90, evidence_for=facts,
                  summary=f"R now {r_now:+.2f}, RR TP1 {rr[0] if rr else 'n/a'}, depth {depth}%, "
                          f"{counts['rejection']} rejection(s), {counts['bullEngulfing']}/{counts['bearEngulfing']} "
                          f"engulfing(s) with/against",
                  recommendation="NO_OPINION", m1Candles=c1[-30:], m5Candles=c5[-12:], counts=counts,
                  rNow=round(r_now, 2), slDistanceR=round(to_sl, 2), rrLive=rr, tpDistanceAtr=dist, depthPct=depth,
                  atrM1=round(a1, d), atrM5=a5 and round(a5, d))
