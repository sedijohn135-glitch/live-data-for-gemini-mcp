"""Agent 8 · Invalidation: clear, hard invalidation only. The only agent that may propose INVALIDATED (or EXPIRED);
when the evidence is not strong it says CAUTION / WAIT, never INVALIDATED."""
from core import displacement

from ..contract import MIN, NEVER, Spec, body, fmt, hm, report, rng, since, up

SPEC = Spec(
    name="InvalidationAgent", key="invalidation",
    role="Detects clear hard invalidation of the setup, and nothing weaker.",
    prompt="""You are the Invalidation Agent. Your responsibility is to detect clear hard invalidation only. You must
not invalidate from weak evidence. You must not be overly strict. You invalidate only when the setup is clearly no
longer valid: a close clearly beyond the invalidation level; the SL touched before confirmation; the zone fully broken
and accepted beyond; structure breaking clearly against the setup; the setup expired; strong, confirmed opposite
momentum; repeated consumption of the zone. If you are not sure, do not call it INVALIDATED: give CAUTION or WAIT.
invalidated=true with high confidence means the Final Decision Agent can never give ENTER NOW.""",
    inputs=("setup", "geo", "touch", "m1", "m5", "bid", "now", "maxAgeMin"),
    forbidden=NEVER + ("invalidate from weak or single-candle M1 evidence", "support an entry"),
    scoring="Hard (BLOCK, INVALIDATE, score 0), first match: SL touched by an M1 extreme or the live Bid (99); an M5 "
            "close beyond the invalidation level after registration, the operator's v6 rule (95); the zone broken "
            "and accepted: 2 consecutive M5 closes, or one M15 close, beyond the far edge after the touch (90); an "
            "opposite displacement M5 candle (body >= 60%, range >= 2 ATR10) closing beyond the far edge (85); a "
            "4th visit of the zone (80); setup older than CONFIRMATION_MAX_SETUP_AGE_MINUTES -> EXPIRED (100). "
            "Soft (CAUTION, WAIT): one M5 close beyond the far edge 60, an M1 close beyond it 75, price within "
            "0.25R of the invalidation 80, M5 missing while M1 closed beyond the invalidation 60. Else PASS 100.",
    output={"invalidated": "bool", "invalidationType": "SL_TOUCHED | CLOSE_BEYOND_INVALIDATION | "
            "ZONE_BROKEN_ACCEPTED | OPPOSITE_DISPLACEMENT | ZONE_CONSUMED | EXPIRED | null", "reason": "str",
            "evidence": "[str]"},
    recommendations=("INVALIDATE", "WAIT", "NO_INVALIDATION"),
)


def m15_closes(m5):
    """(start, close) of the M15 candles fully built from closed M5 candles."""
    groups = {}
    for b in m5:
        groups.setdefault(b[0] // (15 * MIN), []).append(b)
    return [(k * 15 * MIN, g[-1][4]) for k, g in sorted(groups.items()) if len(g) == 3]


def hard(g, t, m1, m5, bid, d, created):
    """-> (type, reason, confidence) of the first clear invalidation, or None."""
    p = g.px(bid)
    sl_bar = next((b for b in m1[since(m1, created):] if b[3] <= g.sl), None)
    if sl_bar or (p is not None and p <= g.sl):
        where = f"M1 {hm(sl_bar[0])}" if sl_bar else f"the live Bid {fmt(bid, d)}"
        return "SL_TOUCHED", f"the SL {fmt(g.px(g.sl), d)} was touched ({where}) before any confirmation", 99
    b = next((b for b in m5[since(m5, created):] if b[4] < g.inv), None)
    if b:
        return ("CLOSE_BEYOND_INVALIDATION", f"M5 {hm(b[0])} closed {fmt(g.px(b[4]), d)} beyond the invalidation "
                f"{fmt(g.px(g.inv), d)}", 95)
    if not t["touched"]:
        return None
    since5 = [b for b in m5 if b[0] + 5 * MIN > t["touchTime"]]
    pair = next((b for a, b in zip(since5, since5[1:]) if a[4] < g.far and b[4] < g.far and b[0] - a[0] == 5 * MIN),
                None)
    m15 = next(((t15, c) for t15, c in m15_closes(m5) if t15 + 15 * MIN > t["touchTime"] and c < g.far), None)
    if pair or m15:
        what = f"two M5 closes, the last {hm(pair[0])}" if pair else f"an M15 close {hm(m15[0])}"
        return ("ZONE_BROKEN_ACCEPTED", f"the zone broke and price was accepted beyond {fmt(g.px(g.far), d)} "
                f"({what})", 90)
    j0 = since(m5, t["touchTime"] // (5 * MIN) * (5 * MIN))
    j = next((j for j in range(max(j0, 10), len(m5)) if not up(m5[j]) and body(m5[j]) >= 0.6 * rng(m5[j])
              and displacement(m5, j) >= 2 and m5[j][4] < g.far), None)
    if j is not None:
        return ("OPPOSITE_DISPLACEMENT", f"M5 {hm(m5[j][0])} displacement candle ({displacement(m5, j):.1f}x ATR) "
                f"closed through the zone", 85)
    if t["touchCount"] >= 4:
        return "ZONE_CONSUMED", f"visit {t['touchCount']} of the zone: consumed", 80
    return None


def run(ctx):
    st, g, t, m1, m5, now = ctx["setup"], ctx["geo"], ctx["touch"], ctx["m1"], ctx["m5"], ctx["now"]
    d, created = st["digits"], st["timestamp"]
    found = hard(g, t, m1, m5, ctx["bid"], d, created)
    age = (now - created) / MIN
    if not found and age >= ctx["maxAgeMin"]:
        found = "EXPIRED", f"no confirmed entry within {ctx['maxAgeMin']} min of the analysis", 100
    if found:
        kind, reason, conf = found
        return report(SPEC, "BLOCK", 0, conf, evidence_against=[reason], flags=[kind], hard_block=True,
                      summary=f"INVALIDATED: {reason}", recommendation="INVALIDATE", invalidated=True,
                      invalidationType=kind, reason=reason, evidence=[reason])
    soft, score, after = [], 100, m5[since(m5, t["touchTime"] // (5 * MIN) * (5 * MIN)):] if t["touched"] else []
    if any(b[4] < g.far for b in after):
        soft.append("one M5 candle closed through the zone (not accepted yet)")
        score = 60
    elif t["touched"] and any(b[4] < g.far for b in m1[since(m1, t["touchTime"]):]):
        soft.append("an M1 candle closed through the zone")
        score = 75
    if not m5 and any(b[4] < g.inv for b in m1[since(m1, created):]):
        soft.append("M1 closed beyond the invalidation, M5 not available to confirm")
        score = min(score, 60)
    p = g.px(ctx["bid"])
    if p is not None and (p - g.inv) / g.risk < 0.25:
        soft.append(f"price within 0.25R of the invalidation {fmt(g.px(g.inv), d)}")
        score = min(score, 80)
    if soft:
        return report(SPEC, "CAUTION", score, 70, evidence_against=soft, flags=["INVALIDATION_RISK"],
                      summary="not invalidated, but: " + "; ".join(soft), recommendation="WAIT", invalidated=False,
                      invalidationType=None, reason="; ".join(soft), evidence=soft)
    return report(SPEC, "PASS", 100, 85, evidence_for=[f"SL {fmt(g.px(g.sl), d)} and invalidation "
                                                         f"{fmt(g.px(g.inv), d)} intact, zone not broken"],
                  summary="no hard invalidation", recommendation="NO_INVALIDATION", invalidated=False,
                  invalidationType=None, reason="", evidence=[])
