"""Agent 15 · Candlestick Patterns: the classic candlestick patterns on the closed M1 and M5 candles of the visit,
each rated strong / medium / weak, with its location, size and the next candle's confirmation measured.

Detectors are written once, for the setup's side in BUY terms; the opposite patterns are the same detectors run on
the mirrored candles, which is why each catalog row names a pattern and its mirror (Hammer <-> Shooting Star)."""
from core import atr

from ..contract import MIN, NEVER, Spec, hm, not_applicable, report, since
from ..contract import lower as lw
from ..contract import upper as uw

SPEC = Spec(
    name="CandlestickPatternAgent", key="patterns",
    role="Recognises every classic candlestick pattern at the zone (not only engulfing), rates it strong / medium / "
         "weak and measures its location, size and confirmation; reports patterns with and against the setup.",
    prompt="""You are the Candlestick Pattern Agent. Your responsibility is to recognise the candlestick patterns on
the closed M1 and M5 candles of the zone visit: single-candle (hammer, shooting star, inverted hammer, hanging man,
dragonfly / gravestone doji, marubozu, belt hold, doji, spinning top), two-candle (engulfing, harami, harami cross,
piercing line, dark cloud cover, tweezers, counterattack, matching low / high, outside and inside bar) and multi-candle
(morning / evening star, three white soldiers, three black crows, three inside / outside up / down, three-line strike,
rising / falling three methods, stick sandwich). Rate each one strong, medium or weak, measure whether it formed at
the zone, whether it is big enough against ATR and whether the next candle confirmed or failed it. A failed pattern is
evidence for the other side. You never decide the entry.""",
    inputs=("geo", "touch", "m1", "m5"),
    forbidden=NEVER + ("judge structure, liquidity or RR", "invalidate a setup", "count a pattern the candles do not "
                                                                               "show"),
    scoring="Points: strong 3, medium 2, weak 1; x1.5 on M5; x1.3 confirmed by the next close; x0.5 away from the "
            "zone (setup-side patterns) or older than the last 3 candles (opposite patterns); a failed pattern (a "
            "close beyond its extreme within 3 candles) counts 1 point for the other side. Score = 50 + 8 x min(with, "
            "5) - 10 x min(against, 5). Opposite patterns count only once the visit's extreme is behind them (the "
            "candles that bring price into the zone are the arrival, not a signal). PASS >= 70 with a medium or "
            "strong pattern at the zone (SUPPORT_ENTRY); FAIL "
            "below 40 or STRONG_OPPOSITE_PATTERN: a strong opposite pattern on the last closed M5, or on M1 ending one "
            "of the last 2 candles and confirmed by the close after it (AVOID; the Final Decision Agent treats it as "
            "a major risk); else CAUTION. Strong: engulfing, morning / evening (doji) star, three white soldiers / "
            "black crows, three outside up / down, three-line strike, rising / falling three methods, marubozu. "
            "Medium: hammer / shooting star, piercing line / dark cloud cover, tweezers, three inside up / down, belt "
            "hold, dragonfly / gravestone doji, outside bar. Weak: inverted hammer / hanging man, harami (cross), "
            "counterattack, matching low / high, stick sandwich; doji, long-legged doji, spinning top and inside bar "
            "are indecision only. Gap patterns (kicker, abandoned baby, tasuki gap, island, gap two crows, separating "
            "lines) cannot form on gapless 24h FX / gold candles and are not counted.",
    output={"patternsWith": "[pattern: name, tf, t, strength, atZone, confirmed, failed]",
            "patternsAgainst": "[pattern]", "indecision": "[pattern]", "strongestWith": "str",
            "strongestAgainst": "str", "bias": "WITH_SETUP | AGAINST_SETUP | MIXED | NONE"},
)
STRONG, MEDIUM, WEAK = "strong", "medium", "weak"
POINTS = {STRONG: 3, MEDIUM: 2, WEAK: 1}


def rg(b):
    return b[2] - b[3]


def bd(b):
    return abs(b[4] - b[1])


def bull(b):
    return b[4] > b[1]


def bear(b):
    return b[4] < b[1]


def mid(b):
    return (b[1] + b[4]) / 2


def fell(c, i):
    """The closes fell into candle i (the context a reversal needs)."""
    return i >= 2 and c[max(0, i - 5)][4] > c[i - 1][4]


def hammer(c, i, a):
    b, r = c[i], rg(c[i])
    return r >= 0.5 * a and bd(b) <= 0.35 * r and lw(b) >= max(2 * bd(b), 0.55 * r) and uw(b) <= 0.15 * r \
        and fell(c, i)


def inverted_hammer(c, i, a):
    b, r = c[i], rg(c[i])
    return r >= 0.5 * a and bd(b) <= 0.35 * r and uw(b) >= max(2 * bd(b), 0.55 * r) and lw(b) <= 0.15 * r \
        and fell(c, i)


def dragonfly(c, i, a):
    b, r = c[i], rg(c[i])
    return r >= 0.5 * a and bd(b) <= 0.1 * r and lw(b) >= 0.7 * r and uw(b) <= 0.1 * r and fell(c, i)


def marubozu(c, i, a):
    b = c[i]
    return bull(b) and rg(b) >= 1.2 * a and bd(b) >= 0.9 * rg(b)


def belt_hold(c, i, a):
    b, r = c[i], rg(c[i])
    return bull(b) and r >= a and lw(b) <= 0.05 * r and bd(b) >= 0.6 * r and fell(c, i)


def engulfing(c, i, a):
    p, b = c[i - 1], c[i]
    return bear(p) and bull(b) and b[4] >= p[1] and b[1] <= p[4] and bd(b) > bd(p) and bd(p) >= 0.1 * a


def harami(c, i, a):
    p, b = c[i - 1], c[i]
    return bear(p) and bd(p) >= 0.6 * a and max(b[1], b[4]) <= p[1] and min(b[1], b[4]) >= p[4] \
        and bd(b) <= 0.5 * bd(p) and (bull(b) or bd(b) <= 0.1 * rg(b))


def piercing(c, i, a):
    p, b = c[i - 1], c[i]
    return bear(p) and bd(p) >= 0.6 * a and bd(p) >= 0.5 * rg(p) and bull(b) and b[1] <= p[4] \
        and mid(p) < b[4] < p[1]


def tweezer(c, i, a):
    p, b = c[i - 1], c[i]
    return bear(p) and bull(b) and abs(p[3] - b[3]) <= 0.1 * a and min(rg(p), rg(b)) >= 0.5 * a and fell(c, i - 1)


def counterattack(c, i, a):
    p, b = c[i - 1], c[i]
    return bear(p) and bull(b) and min(bd(p), bd(b)) >= 0.6 * a and abs(b[4] - p[4]) <= 0.1 * a


def matching_low(c, i, a):
    p, b = c[i - 1], c[i]
    return bear(p) and bear(b) and min(bd(p), bd(b)) >= 0.3 * a and abs(b[4] - p[4]) <= 0.05 * a and fell(c, i - 1)


def outside_bar(c, i, a):
    p, b = c[i - 1], c[i]
    return b[2] > p[2] and b[3] < p[3] and bull(b) and b[4] - b[3] >= 0.75 * rg(b) and rg(b) >= a \
        and not engulfing(c, i, a)


def morning_star(c, i, a):
    x, p, b = c[i - 2], c[i - 1], c[i]
    return bear(x) and bd(x) >= 0.6 * a and bd(x) >= 0.5 * rg(x) and bd(p) <= 0.3 * bd(x) \
        and max(p[1], p[4]) <= x[4] + 0.1 * a and bull(b) and b[4] > mid(x) and bd(b) >= 0.5 * bd(x)


def three_soldiers(c, i, a):
    xs = c[i - 2:i + 1]
    return all(bull(b) and bd(b) >= 0.5 * rg(b) and bd(b) >= 0.4 * a and uw(b) <= 0.3 * rg(b) for b in xs) \
        and xs[0][4] < xs[1][4] < xs[2][4] and all(xs[k - 1][1] <= xs[k][1] <= xs[k - 1][4] for k in (1, 2))


def three_inside(c, i, a):
    return harami(c, i - 1, a) and bull(c[i]) and c[i][4] > c[i - 2][1]


def three_outside(c, i, a):
    return engulfing(c, i - 1, a) and bull(c[i]) and c[i][4] > c[i - 1][4]


def stick_sandwich(c, i, a):
    x, p, b = c[i - 2], c[i - 1], c[i]
    return bear(x) and bull(p) and bear(b) and p[4] > x[1] and abs(b[4] - x[4]) <= 0.05 * a and fell(c, i - 2)


def three_line_strike(c, i, a):
    xs, b = c[i - 3:i], c[i]
    return all(bear(x) and bd(x) >= 0.3 * a for x in xs) and xs[0][4] > xs[1][4] > xs[2][4] and bull(b) \
        and b[1] <= xs[2][4] and b[4] >= xs[0][1]


def rising_three(c, i, a):
    x, ms, b = c[i - 4], c[i - 3:i], c[i]
    return bull(x) and bd(x) >= a and all(m[2] <= x[2] and m[3] >= x[3] and bd(m) <= 0.5 * bd(x) for m in ms) \
        and sum(bear(m) for m in ms) >= 2 and bull(b) and b[4] > x[4] and bd(b) >= 0.5 * a


# (pattern on the setup's side, its mirror on the other side, strength, candles, detector) - BUY terms
CATALOG = (("Bullish Engulfing", "Bearish Engulfing", STRONG, 2, engulfing),
           ("Morning Star", "Evening Star", STRONG, 3, morning_star),
           ("Three White Soldiers", "Three Black Crows", STRONG, 3, three_soldiers),
           ("Three Outside Up", "Three Outside Down", STRONG, 3, three_outside),
           ("Bullish Three-Line Strike", "Bearish Three-Line Strike", STRONG, 4, three_line_strike),
           ("Rising Three Methods", "Falling Three Methods", STRONG, 5, rising_three),
           ("Bullish Marubozu", "Bearish Marubozu", STRONG, 1, marubozu),
           ("Hammer", "Shooting Star", MEDIUM, 1, hammer),
           ("Piercing Line", "Dark Cloud Cover", MEDIUM, 2, piercing),
           ("Tweezer Bottom", "Tweezer Top", MEDIUM, 2, tweezer),
           ("Three Inside Up", "Three Inside Down", MEDIUM, 3, three_inside),
           ("Bullish Belt Hold", "Bearish Belt Hold", MEDIUM, 1, belt_hold),
           ("Dragonfly Doji", "Gravestone Doji", MEDIUM, 1, dragonfly),
           ("Bullish Outside Bar", "Bearish Outside Bar", MEDIUM, 2, outside_bar),
           ("Inverted Hammer", "Hanging Man", WEAK, 1, inverted_hammer),
           ("Bullish Harami", "Bearish Harami", WEAK, 2, harami),
           ("Bullish Counterattack", "Bearish Counterattack", WEAK, 2, counterattack),
           ("Matching Low", "Matching High", WEAK, 2, matching_low),
           ("Bullish Stick Sandwich", "Bearish Stick Sandwich", WEAK, 3, stick_sandwich))
INDECISION = (("Long-Legged Doji", lambda b, a: rg(b) >= 1.2 * a and bd(b) <= 0.1 * rg(b) and min(lw(b), uw(b))
               >= 0.35 * rg(b)),
              ("Doji", lambda b, a: rg(b) >= 0.3 * a and bd(b) <= 0.1 * rg(b) and min(lw(b), uw(b)) >= 0.2 * rg(b)),
              ("Spinning Top", lambda b, a: rg(b) >= 0.5 * a and 0.1 * rg(b) < bd(b) <= 0.3 * rg(b)
               and min(lw(b), uw(b)) >= 0.25 * rg(b)))


def mirror(c):
    return [(b[0], -b[1], -b[3], -b[2], -b[4]) + tuple(b[5:]) for b in c]


def scan(c, start, real, g=None):
    """Patterns (BUY terms) whose last candle is at index >= start; real(name pair) -> the name on the real chart;
    g: the geometry, for the location of the setup-side patterns."""
    out = []
    for i in range(max(start, 1), len(c)):
        a = atr(c, 14, i) if i >= 3 else rg(c[i]) or 1e-9
        for pair, strength, n, fn in ((p[:2], p[2], p[3], p[4]) for p in CATALOG):
            if i - n + 1 < 0 or not fn(c, i, a):
                continue
            span = c[i - n + 1:i + 1]
            low, close = min(b[3] for b in span), c[i][4]
            nxt = c[i + 1:i + 4]
            name = real(pair)
            if name in ("Morning Star", "Evening Star") and bd(c[i - 1]) <= 0.1 * rg(c[i - 1]):
                name = name.replace("Star", "Doji Star")
            if name.endswith("Harami") and bd(c[i]) <= 0.1 * rg(c[i]):
                name = name.replace("Harami", "Harami Cross")
            out.append({"name": name, "tf": None, "t": c[i][0], "i": i, "strength": strength,
                        "atZone": low <= g.near + 0.25 * g.width if g else None,
                        "confirmed": bool(nxt) and nxt[0][4] > close, "failed": any(b[4] < low for b in nxt)})
    return out


def run(ctx):
    t, g, m1, m5 = ctx["touch"], ctx["geo"], ctx["m1"], ctx["m5"]
    empty = dict(patternsWith=[], patternsAgainst=[], indecision=[], strongestWith="none", strongestAgainst="none",
                 bias="NONE")
    if not t["touched"]:
        return not_applicable(SPEC, "zone not touched yet", **empty)
    real = (lambda pair: pair[0]) if g.s > 0 else (lambda pair: pair[1])
    real_mirror = (lambda pair: pair[1]) if g.s > 0 else (lambda pair: pair[0])
    withs, against, undecided = [], [], []
    for tf, bars, span in (("M1", m1, MIN), ("M5", m5, 5 * MIN)):
        k0 = since(bars, t["visitStart"] // span * span)
        if k0 >= len(bars):
            continue
        for p in scan(bars, max(1, k0 - 2), real, g):
            withs.append(dict(p, tf=tf, recent=p["i"] >= len(bars) - 3))
        low = min(range(k0, len(bars)), key=lambda j: bars[j][3])  # the arrival ends at the visit's extreme
        for p in scan(mirror(bars), low + 1, real_mirror):  # an opposite pattern counts only after it
            against.append(dict(p, tf=tf, recent=p["i"] >= len(bars) - 3, last=p["i"] == len(bars) - 1,
                                lastConfirmed=p["i"] == len(bars) - 2 and p["confirmed"]))
        for j in range(k0, len(bars)):
            a = atr(bars, 14, j) if j >= 3 else rg(bars[j]) or 1e-9
            name = next((n for n, fn in INDECISION if fn(bars[j], a)), None) or (
                "Inside Bar" if j and bars[j][2] <= bars[j - 1][2] and bars[j][3] >= bars[j - 1][3] else None)
            if name:
                undecided.append({"name": name, "tf": tf, "t": bars[j][0], "strength": WEAK})

    def points(p, recent_only=False):
        x = POINTS[p["strength"]] * (1.5 if p["tf"] == "M5" else 1) * (1.3 if p["confirmed"] else 1)
        return x * (0.5 if (p["atZone"] is False) or (recent_only and not p["recent"]) else 1)

    pro = sum(points(p) for p in withs if not p["failed"]) + sum(1 for p in against if p["failed"])
    con = sum(points(p, True) for p in against if not p["failed"]) + sum(1 for p in withs if p["failed"])
    score = 50 + 8 * min(pro, 5) - 10 * min(con, 5)
    veto = [p for p in against if p["strength"] == STRONG and not p["failed"]
            and ((p["tf"] == "M5" and p["last"]) or (p["tf"] == "M1" and p["lastConfirmed"]))]
    good = [p for p in withs if not p["failed"] and p["atZone"] and POINTS[p["strength"]] >= 2]
    text = lambda p: (f"{p['name']} {p['tf']} {hm(p['t'])} ({p['strength']}"  # noqa: E731
                      + (", confirmed" if p.get("confirmed") else "") + (", at the zone" if p.get("atZone") else "")
                      + (", FAILED" if p.get("failed") else "") + ")")
    key = lambda p: (POINTS[p["strength"]] * (1.5 if p["tf"] == "M5" else 1), p["t"])  # noqa: E731
    best_with = max((p for p in withs if not p["failed"]), key=key, default=None)
    best_against = max((p for p in against if not p["failed"]), key=key, default=None)
    flags, ev_against = [], [text(p) for p in sorted(against, key=key, reverse=True)[:3] if not p["failed"]]
    ev_against += [f"failed: {text(p)}" for p in withs if p["failed"]][:2]
    if veto:
        flags.append("STRONG_OPPOSITE_PATTERN")
    status = "FAIL" if veto or score < 40 else "PASS" if score >= 70 and good else "CAUTION"
    few = sum(b[0] >= t["visitStart"] for b in m1) < 3
    clean = lambda ps: [{k: p[k] for k in ("name", "tf", "t", "strength", "atZone", "confirmed", "failed")}  # noqa: E731
                        for p in ps]
    return report(SPEC, status, score, 45 if few else 75 if m5 else 60,
                  evidence_for=[text(p) for p in sorted(withs, key=key, reverse=True)[:3] if not p["failed"]]
                  + [f"failed against: {text(p)}" for p in against if p["failed"]][:2],
                  evidence_against=ev_against, flags=flags, needs_more_data=few,
                  summary=(f"with: {text(best_with)}" if best_with else "no pattern with the setup")
                  + (f"; against: {text(best_against)}" if best_against else "")
                  + (f"; indecision: {undecided[-1]['name']} {undecided[-1]['tf']}" if undecided else ""),
                  recommendation={"PASS": "SUPPORT_ENTRY", "CAUTION": "WAIT", "FAIL": "AVOID"}[status],
                  patternsWith=clean(withs), patternsAgainst=clean(against), indecision=undecided[-5:],
                  strongestWith=text(best_with) if best_with else "none",
                  strongestAgainst=text(best_against) if best_against else "none",
                  bias="NONE" if not (pro or con) else "WITH_SETUP" if pro >= 2 * con else
                  "AGAINST_SETUP" if con >= 2 * pro else "MIXED")
