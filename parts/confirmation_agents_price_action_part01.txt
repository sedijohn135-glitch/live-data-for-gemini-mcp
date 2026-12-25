"""Agent 3 · Price Action: the quality of the candle reaction after the zone is touched (closed candles only)."""
from core import atr, displacement

from ..contract import MIN, NEVER, Spec, body, fmt, hm, not_applicable, report, rng, since, up

SPEC = Spec(
    name="PriceActionAgent", key="priceAction",
    role="Judges the candle reaction at the zone: rejection, closes, bodies, wicks, engulfing, displacement, failure.",
    prompt="""You are the Price Action Agent. Your responsibility is to judge the quality of candle reaction after the
zone is touched. You focus only on price action behavior: rejection, candle close, body strength, wick behavior,
engulfing, displacement, and failure reaction. You do not make the final decision.
For BUY look for a rejection wick, a close back above the zone, bullish engulfing, displacement up, failure to
continue lower, a strong bullish body. For SELL the mirror. Negative: no reaction, weak candles, doji / chop, a close
through the zone, a strong opposite candle. Closed candles only; the forming candle proves nothing.""",
    inputs=("setup", "geo", "touch", "m1", "m5"),
    forbidden=NEVER + ("judge structure, liquidity or RR", "invalidate a setup"),
    scoring="Base 40, on closed candles since the current visit (BUY terms). + rejection wick at the zone (lower "
            "wick >= 50% of range, close in the top 40%): M5 20 / M1 12; + close back beyond the near edge: M1 12, "
            "M5 +8; + engulfing: M5 15 / M1 10; + displacement (body >= 60% of range, range >= 1.8 ATR10): M5 20 / "
            "M1 15; + failure to continue (3+ candles without a new extreme, close beyond the extreme candle) 10; + "
            "strong M5 body 8. - no reaction after 15 M1 candles 15; - chop (last 6 bodies < 30% of range) 10; - M1 "
            "close through the far edge 20; - M5 close through it 35; - opposite displacement in the last 5 M1 "
            "after the touch candle 25. PASS >= 75 (SUPPORT_ENTRY), CAUTION >= 55 (WAIT), FAIL below (AVOID under "
            "35) only with negative evidence: no reaction yet is CAUTION, not FAIL. The scale is the Final Decision "
            "Agent's: 75+ supports, 85+ strongly.",
    output={"signals": "[str]"},
)


def rejection(b, g):
    r = rng(b)
    return r > 0 and min(b[1], b[4]) - b[3] >= 0.5 * r and b[4] - b[3] >= 0.6 * r and b[3] <= g.near + 0.25 * g.width


def engulfing(p, b):
    return not up(p) and up(b) and b[4] >= p[1] and b[1] <= p[4] and body(b) >= body(p)


def impulse(bars, j, bull=True):
    b = bars[j]
    return up(b) == bull and body(b) >= 0.6 * rng(b) and displacement(bars, j) >= 1.8


def run(ctx):
    t, g, m1, m5 = ctx["touch"], ctx["geo"], ctx["m1"], ctx["m5"]
    if not t["touched"]:
        return not_applicable(SPEC, "zone not touched yet", signals=[], facts={"requiredFvgInversionConfirmed": False,
                                                                              "displacementM5": False,
                                                                              "displacementTime": None})
    d = ctx["setup"]["digits"]
    required_ifvg = ctx["setup"].get("requiredIfvgLevel")
    ifvg_confirmed = False
    if required_ifvg is not None:
        start1 = since(m1, t["visitStart"])
        start5 = since(m5, t["visitStart"] // (5 * MIN) * (5 * MIN))
        closes = [b[4] for b in m1[start1:]] + [b[4] for b in m5[start5:]]
        # orchestrator.py flips SELL candles by -1, so compare in flipped BUY space via g.s * target.
        ifvg_confirmed = any(c > g.s * float(required_ifvg) for c in closes)
    k0, j0 = since(m1, t["visitStart"]), since(m5, t["visitStart"] // (5 * MIN) * (5 * MIN))
    post, post5 = range(k0, len(m1)), range(j0, len(m5))
    if not post:
        return report(SPEC, "CAUTION", 45, 40, needs_more_data=True, recommendation="WAIT",
                      evidence_against=["no closed M1 candle since the touch yet"],
                      summary="waiting for the first closed candle after the touch", signals=[],
                      facts={"requiredFvgInversionConfirmed": ifvg_confirmed, "displacementM5": False,
                             "displacementTime": None})
    pos, neg, signals = {}, [], []
    disp = {}  # timeframe -> the time of its latest displacement candle: real confirmation wants the M5

    def best(name, points, text):
        if points > pos.get(name, (0, ""))[0]:
            pos[name] = (points, text)

    for tf, bars, idx, w in (("M5", m5, post5, 20), ("M1", m1, post, 12)):
        b = next((bars[j] for j in idx if rejection(bars[j], g)), None)
        if b:
            best("rejection", w, f"{tf} {hm(b[0])} rejection wick at the zone (low {fmt(g.px(b[3]), d)}, close "
                                 f"{fmt(g.px(b[4]), d)})")
        j = next((j for j in idx if j > idx[0] and engulfing(bars[j - 1], bars[j])), None)
        if j is not None:
            best("engulfing", 15 if tf == "M5" else 10, f"{tf} {hm(bars[j][0])} engulfing candle")
        j = next((j for j in idx if j >= 10 and impulse(bars, j)), None)
        if j is not None:
            best("displacement", 20 if tf == "M5" else 15,
                 f"{tf} {hm(bars[j][0])} displacement {'up' if g.s > 0 else 'down'} "
                 f"({displacement(bars, j):.1f}x ATR, close {fmt(g.px(bars[j][4]), d)})")
            disp[tf] = bars[j][0]
    if m1[-1][4] > g.near:
        best("reclaim", 12, f"M1 closed back {'above' if g.s > 0 else 'below'} the zone ({fmt(g.px(m1[-1][4]), d)})")
    if post5 and m5[-1][4] > g.near:
        best("reclaimM5", 8, f"M5 closed back {'above' if g.s > 0 else 'below'} the zone")
    k = min(post, key=lambda j: m1[j][3])
    if len(m1) - k > 3 and m1[-1][4] > m1[k][2]:
        best("failure", 10, f"no new {'low' if g.s > 0 else 'high'} after {fmt(g.px(m1[k][3]), d)} for "
                            f"{len(m1) - k - 1} candles; close beyond that candle")
    if post5 and up(m5[-1]) and body(m5[-1]) >= max(0.6 * rng(m5[-1]), 0.8 * atr(m5)):
        best("body", 8, f"strong M5 {'bullish' if g.s > 0 else 'bearish'} body {hm(m5[-1][0])}")
    score = 40 + sum(p for p, _ in pos.values())
    signals = sorted(pos)
    if len(post) >= 15 and not pos:
        score -= 15
        neg.append(("NO_REACTION", f"no reaction after {len(post)} M1 candles at the zone"))
    last = [m1[j] for j in post][-6:]
    if len(last) == 6 and sum(body(b) for b in last) < 0.3 * sum(rng(b) for b in last):
        score -= 10
        neg.append(("CHOP", "last 6 M1 candles are dojis / chop"))
    if any(m1[j][4] < g.far for j in post):
        score -= 20
        neg.append(("CLOSE_THROUGH_ZONE", "an M1 candle closed through the far edge"))
    if any(m5[j][4] < g.far for j in post5):
        score -= 35
        neg.append(("ZONE_BROKEN", "an M5 candle closed through the far edge"))
    # the reaction only: the arrival candle itself is the Momentum Agent's ARRIVAL_PIERCING, not counted twice
    j = next((j for j in range(max(post[0] + 1, len(m1) - 5), len(m1)) if j >= 10 and impulse(m1, j, bull=False)),
             None)
    if j is not None:
        score -= 25
        neg.append(("OPPOSITE_DISPLACEMENT", f"strong opposite candle {hm(m1[j][0])}"))
    status = "PASS" if score >= 75 else "CAUTION" if score >= 55 or not neg else "FAIL"
    conf = 40 if len(post) < 3 else 80 if post5 else 65
    if pos and neg:
        conf -= 15
    return report(SPEC, status, score, conf, evidence_for=[x for _, x in pos.values()],
                  evidence_against=[x for _, x in neg] or ([] if pos else [
                      "no rejection, engulfing, displacement or reclaim yet"]),
                  flags=[f for f, _ in neg], needs_more_data=len(post) < 3,
                  summary=(", ".join(signals) or "no reaction yet") + f" ({len(post)} M1 since the touch)"
                  + (f"; against: {', '.join(f for f, _ in neg)}" if neg else ""),
                  recommendation="SUPPORT_ENTRY" if status == "PASS" else "WAIT" if score >= 35 else "AVOID",
                  signals=signals, facts={"requiredFvgInversionConfirmed": ifvg_confirmed,
                                          "displacementM5": "M5" in disp,
                                          "displacementTime": max(disp.values()) if disp else None})
