"""Agent 20 · False Confirmation: the devil's advocate of every confirmation. Before ENTER NOW it looks for proof
that the push is fake; after ENTER NOW it watches the first 30 minutes for proof that the confirmation failed."""
from core import atr, displacement

from ..contract import MIN, NEVER, Spec, body, fmt, hm, not_applicable, report, rng, since, up, upper

SPEC = Spec(
    name="FalseConfirmationAgent", key="falseConfirm",
    role="Tries to prove the confirmation false: the push erased or engulfed, price back inside the zone, sellers' "
         "wicks on the push, a dead-cat bounce, a lower high; after the entry, a confirmation that collapses.",
    prompt="""You are the False Confirmation Agent, the devil's advocate. Your responsibility is to try to prove that
the confirmation the other agents see is fake, using closed candles only: the last strong push candle erased by a
close below its midpoint, an opposite engulfing after the push, an M5 close back inside the zone after it closed
beyond it, a rejection wick on the push, a bounce too small against the drop into the zone, a lower high with a close
below the push. One proof is a warning; three points of proof with a major one is a false confirmation and blocks the
entry. After an ENTER NOW you watch the first 30 minutes: an M5 close back inside the zone with an opposite engulfing
or a displacement against means the confirmation failed. You never decide the entry.""",
    inputs=("setup", "geo", "touch", "m1", "m5", "trade", "now"),
    forbidden=NEVER + ("judge the HTF context or the RR", "invent a proof the candles do not show"),
    scoring="BUY terms, closed candles since the deepest point of the visit. Major proofs (2 points): PUSH_ERASED (a "
            "close below the midpoint of the last push candle - bullish, body >= 60% of its range, range >= ATR14 - "
            "within 3 candles), OPPOSITE_ENGULFING (an opposite candle engulfing the previous push body, on one of the "
            "last 3 M1 or the last M5), BACK_INTO_ZONE (the last M5 closed back inside the zone after an M5 close "
            "beyond it). Minor (1 point): UPPER_WICK_REJECTION (the last M5, >= 0.8 ATR, wick against >= 55%), "
            "WEAK_BOUNCE (10+ M1 after the low, the bounce < 25% of the drop into the zone), LOWER_HIGH_AFTER_PUSH "
            "(3+ candles after the push high and a close below the push candle's open). Score 85 - 15 per point. "
            "3+ points with a major one: FALSE_CONFIRMATION, BLOCK (AVOID); 1-2 points: CAUTION (WAIT); none with a "
            "push to judge: PASS (SUPPORT_ENTRY); no push yet: CAUTION. After the entry (first 30 min): an M5 close "
            "back inside the zone plus an opposite engulfing or a displacement against (>= 1.8 ATR10, body >= 60%) = "
            "the confirmation failed.",
    output={"proofs": "[str]", "points": "int", "falseConfirmation": "bool", "phase": "BEFORE_ENTRY | AFTER_ENTRY"},
)
AFTER_MS = 30 * MIN


def engulfs(p, b):
    return up(p) and b[4] < b[1] and b[4] <= p[1] and b[1] >= p[4] and body(b) > body(p)


def run(ctx):
    t, g, m1, m5, st = ctx["touch"], ctx["geo"], ctx["m1"], ctx["m5"], ctx["setup"]
    base = dict(proofs=[], points=0, falseConfirmation=False, phase="BEFORE_ENTRY")
    if not t["touched"]:
        return not_applicable(SPEC, "zone not touched yet", **base)
    d = st["digits"]
    k0 = since(m1, t["visitStart"])
    if len(m1) - k0 < 3:
        return report(SPEC, "CAUTION", 70, 40, needs_more_data=True, recommendation="NO_OPINION",
                      evidence_against=["fewer than 3 closed M1 candles in the visit"], summary="measuring", **base)
    px = lambda x: fmt(g.px(x), d)  # noqa: E731
    k = min(range(k0, len(m1)), key=lambda j: m1[j][3])
    pushes = [j for j in range(k + 1, len(m1)) if j >= 3 and up(m1[j]) and body(m1[j]) >= 0.6 * rng(m1[j])
              and rng(m1[j]) >= atr(m1, 14, j)]
    proofs = []
    if pushes:
        j = pushes[-1]
        mid = (m1[j][1] + m1[j][4]) / 2
        x = next((x for x in range(j + 1, min(j + 4, len(m1))) if m1[x][4] < mid), None)
        if x is not None:
            proofs.append((2, "PUSH_ERASED", f"the push M1 {hm(m1[j][0])} was erased: M1 {hm(m1[x][0])} closed "
                                             f"{px(m1[x][4])} below its midpoint {px(mid)}"))
    x = next((x for x in range(max(k + 1, len(m1) - 3), len(m1)) if engulfs(m1[x - 1], m1[x])
              and body(m1[x]) >= 0.5 * atr(m1, 14, x)), None)
    j0 = since(m5, t["visitStart"] // (5 * MIN) * (5 * MIN))
    if x is not None:
        proofs.append((2, "OPPOSITE_ENGULFING", f"M1 {hm(m1[x][0])} engulfed the push candle before it"))
    elif len(m5) >= 2 and len(m5) - 1 > j0 and engulfs(m5[-2], m5[-1]):
        proofs.append((2, "OPPOSITE_ENGULFING", f"M5 {hm(m5[-1][0])} engulfed the push candle before it"))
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
                  recommendation=rec, proofs=texts, points=points, falseConfirmation=fake, phase="BEFORE_ENTRY")


def after_entry(ctx):
    """The first 30 min after ENTER NOW: did the confirmation collapse? ctx['trade']: the followed trade (real
    prices: entry {px, t}). -> a report with falseConfirmation True when it failed."""
    g, m5, tr, st = ctx["geo"], ctx["m5"], ctx["trade"], ctx["setup"]
    d, e_t = st["digits"], tr["entry"]["t"]
    post = [j for j in range(len(m5)) if m5[j][0] + 5 * MIN > e_t]
    back = next((m5[j] for j in post if m5[j][4] <= g.near), None)
    hits = []
    for j in post:
        b = m5[j]
        if j and engulfs(m5[j - 1], b):
            hits.append(f"M5 {hm(b[0])} engulfed the candle before it, against the trade")
        if j >= 10 and not up(b) and body(b) >= 0.6 * rng(b) and displacement(m5, j) >= 1.8:
            hits.append(f"M5 {hm(b[0])} displacement against the trade ({displacement(m5, j):.1f}x ATR)")
    failed = back is not None and bool(hits)
    proofs = ([f"M5 {hm(back[0])} closed {fmt(g.px(back[4]), d)} back inside the zone"] if back else []) + hits[:2]
    return report(SPEC, "FAIL" if failed else "PASS", 15 if failed else 80, 75,
                  evidence_for=[] if failed else ["the confirmation holds after the entry"],
                  evidence_against=proofs if failed else [], flags=["FALSE_CONFIRMATION"] * failed,
                  summary="the confirmation failed after the entry" if failed else "the confirmation holds",
                  recommendation="AVOID" if failed else "NO_OPINION", proofs=proofs, points=2 * len(proofs),
                  falseConfirmation=failed, phase="AFTER_ENTRY")
