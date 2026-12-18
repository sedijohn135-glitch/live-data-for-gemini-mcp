"""Agent 20 · False Confirmation: one process, the devil's advocate before ENTER NOW. Looks for closed-candle proof
that the push out of the zone is fake. The first 30 minutes after ENTER NOW belong to First30MinAgent
(agents/first30.py)."""
from core import atr

from ..contract import MIN, NEVER, Spec, body, fmt, hm, not_applicable, report, rng, since, up, upper

SPEC = Spec(
    name="FalseConfirmationAgent", key="falseConfirm",
    role="One process, pre-entry devil's advocate: tries to prove the push false (erased, engulfed, back in zone, "
         "rejected, dead-cat bounce, lower high).",
    prompt="""You are the False Confirmation Agent, the devil's advocate before an entry. Your one process is to try
to prove that the confirmation the other agents see is fake, using closed candles only: the last strong push candle
erased by a close below its midpoint, an opposite engulfing after the push, an M5 close back inside the zone after it
closed beyond it, a rejection wick on the push, a bounce too small against the drop into the zone, a lower high with a
close below the push. One proof is a warning; three points of proof with a major one is a false confirmation and blocks
the entry. Post-entry monitoring belongs to the First 30 Minutes Agent. You never decide the entry.""",
    inputs=("setup", "geo", "touch", "m1", "m5"),
    forbidden=NEVER + ("judge the HTF context or the RR", "invent a proof the candles do not show"),
    scoring="BUY terms, closed candles since the deepest point of the visit. Major proofs (2 points; 1 point on M1 "
            "while price holds outside the zone with >= 50% of the rally): PUSH_ERASED (a close below the midpoint of "
            "the last push candle - bullish, body >= 60% of its range, range >= ATR14 - within 3 candles), "
            "OPPOSITE_ENGULFING (an opposite candle engulfing the previous push body, on the last M5 or on one of the "
            "last 3 M1), BACK_INTO_ZONE (the last M5 closed back inside the zone after an M5 close beyond it, always "
            "2 points). Minor (1 point): UPPER_WICK_REJECTION (the last M5, >= 0.8 ATR, wick against >= 55%), "
            "WEAK_BOUNCE (10+ M1 after the low, the bounce < 25% of the drop into the zone), LOWER_HIGH_AFTER_PUSH "
            "(3+ candles after the push high and a close below the push candle's open). Score 85 - 15 per point. "
            "3+ points with a major one: FALSE_CONFIRMATION, BLOCK (AVOID); 1-2 points (or minor-only): CAUTION "
            "(WAIT); none with a push to judge: PASS (SUPPORT_ENTRY); no push yet: CAUTION.",
    output={"proofs": "[str]", "points": "int", "falseConfirmation": "bool"},
)


def engulfs(p, b):
    return up(p) and b[4] < b[1] and b[4] <= p[1] and b[1] >= p[4] and body(b) > body(p)


def run(ctx):
    t, g, m1, m5, st = ctx["touch"], ctx["geo"], ctx["m1"], ctx["m5"], ctx["setup"]
    base = dict(proofs=[], points=0, falseConfirmation=False,
                facts={"points": 0, "falseConfirmation": False, "majorProofs": []})
    if not t["touched"]:
        return not_applicable(SPEC, "zone not touched yet", **base)
    d = st["digits"]
    k0 = since(m1, t["visitStart"])
    if len(m1) - k0 < 3:
        return report(SPEC, "CAUTION", 70, 40, needs_more_data=True, recommendation="NO_OPINION",
                      evidence_against=["fewer than 3 closed M1 candles in the visit"], summary="measuring", **base)
    px = lambda x: fmt(g.px(x), d)  # noqa: E731
    k = min(range(k0, len(m1)), key=lambda j: m1[j][3])
    peak = max(b[2] for b in m1[k:])
    held_move = m1[-1][4] > g.near and peak > m1[k][3] and m1[-1][4] - m1[k][3] >= 0.5 * (peak - m1[k][3])
    pushes = [j for j in range(k + 1, len(m1)) if j >= 3 and up(m1[j]) and body(m1[j]) >= 0.6 * rng(m1[j])
              and rng(m1[j]) >= atr(m1, 14, j)]
    proofs = []
    if pushes:
        j = pushes[-1]
        mid = (m1[j][1] + m1[j][4]) / 2
        x = next((x for x in range(j + 1, min(j + 4, len(m1))) if m1[x][4] < mid), None)
        if x is not None:
            proofs.append((1 if held_move else 2, "PUSH_ERASED",
                           f"the push M1 {hm(m1[j][0])} was erased: M1 {hm(m1[x][0])} closed {px(m1[x][4])} below its "
                           f"midpoint {px(mid)}"))
    x = next((x for x in range(max(k + 1, len(m1) - 3), len(m1)) if engulfs(m1[x - 1], m1[x])
              and body(m1[x]) >= 0.5 * atr(m1, 14, x)), None)
    j0 = since(m5, t["visitStart"] // (5 * MIN) * (5 * MIN))
    if len(m5) >= 2 and len(m5) - 1 > j0 and engulfs(m5[-2], m5[-1]):
        proofs.append((2, "OPPOSITE_ENGULFING", f"M5 {hm(m5[-1][0])} engulfed the push candle before it"))
    elif x is not None:
        proofs.append((1 if held_move else 2, "OPPOSITE_ENGULFING",
                       f"M1 {hm(m1[x][0])} engulfed the push candle before it"))
    if j0 < len(m5) - 1 and any(b[4] > g.near for b in m5[j0:-1]) and m5[-1][4] <= g.near:
        proofs.append((2, "BACK_INTO_ZONE", f"M5 {hm(m5[-1][0])} closed {px(m5[-1][4])} back inside the zone after "
                                            "closing beyond it"))
    if j0 < len(m5) and m5 and rng(m5[-1]) >= 0.8 * atr(m5) and upper(m5[-1]) >= 0.55 * rng(m5[-1]):
        proofs.append((1, "UPPER_WICK_REJECTION", f"M5 {hm(m5[-1][0])} left a {upper(m5[-1]) / rng(m5[-1]):.0%} "
                                                  "rejection wick against the setup"))
    top = max(b[2] for b in m1[max(0, k0 - 15):k0 + 1])
    leg, bounce = top - m1[k][3], m1[-1][4] - m1[k][3]
    if len(m1) - k - 1 >= 10 and leg > 0 and bounce < 0.25 * leg:
        proofs.append((1, "WEAK_BOUNCE", f"{len(m1) - k - 1} candles after the low the bounce is {bounce / leg:.0%} "
                                         "of the drop into the zone (dead-cat)"))
    if pushes:
        j = pushes[-1]
        hi = max(range(j, len(m1)), key=lambda x: m1[x][2])
        if len(m1) - hi - 1 >= 3 and m1[-1][4] < m1[j][1]:
            proofs.append((1, "LOWER_HIGH_AFTER_PUSH", f"no new high for {len(m1) - hi - 1} candles after "
                                                       f"{px(m1[hi][2])} and a close below the push's open"))
    points = sum(p for p, _, _ in proofs)
    fake = points >= 3 and any(p == 2 for p, _, _ in proofs)
    texts = [x for _, _, x in proofs]
    flags = [f for _, f, _ in proofs] + ["FALSE_CONFIRMATION"] * fake
    if fake:
        status, rec = "BLOCK", "AVOID"
    elif proofs:
        status, rec = "CAUTION", "WAIT"
    elif pushes:
        status, rec = "PASS", "SUPPORT_ENTRY"
    else:
        status, rec = "CAUTION", "NO_OPINION"
    return report(SPEC, status, 85 - 15 * points, 75,
                  evidence_for=[] if proofs else ([f"the push M1 {hm(m1[pushes[-1]][0])} holds: no erase, engulfing, "
                                                   "return into the zone or rejection"] if pushes else []),
                  evidence_against=texts or ([] if pushes else ["no push candle since the low to judge yet"]),
                  flags=flags, hard_block=fake,
                  summary=("FALSE CONFIRMATION: " if fake else "") + (", ".join(f for _, f, _ in proofs).lower()
                                                                     or ("push holds" if pushes else "no push yet")),
                  recommendation=rec, proofs=texts, points=points, falseConfirmation=fake,
                  facts={"points": points, "falseConfirmation": fake,
                         "majorProofs": [f for p, f, _ in proofs if p >= 2]})
