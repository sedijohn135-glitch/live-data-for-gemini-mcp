"""Agent 2 · Zone Touch: classifies how price interacts with the registered zone. The only agent that can move a
setup to ZONE_TOUCHED."""
from core import atr

from ..contract import MIN, NEVER, Spec, fmt, hm, report, since

SPEC = Spec(
    name="ZoneTouchAgent", key="zoneTouch",
    role="Detects and classifies the interaction of price with the zone: touched, entered, rejected, consumed, broken.",
    prompt="""You are the Zone Touch Agent. Your responsibility is to detect if price has touched, entered, rejected,
consumed, or fully broken the registered zone. You do not confirm entries. You do not analyze full structure. You only
classify zone interaction: NOT_TOUCHED, EDGE_TOUCH, CLEAN_TOUCH, DEEP_TOUCH, FULL_BREAK, ZONE_CONSUMED or MISSED_MOVE,
from the live Bid / Ask, closed M1 / M5 candles, the touch count, the time inside the zone, the penetration depth and
whether price left without confirmation.""",
    inputs=("setup", "geo", "m1", "m5", "bid", "now"),
    forbidden=NEVER + ("confirm an entry", "judge structure, momentum or RR", "invalidate a setup"),
    scoring="Touch = a closed M1 low (SELL: high) or the live Bid at / beyond the near edge after registration. "
            "Depth = penetration of the current visit as a share of the zone (0 near edge, 1 far edge). Class, in "
            "priority: FULL_BREAK (an M5 close beyond the far edge in this visit) 5 > MISSED_MOVE (TP1 traded "
            "after the touch) 10 > ZONE_CONSUMED (3+ visits; a visit ends when price leaves by max(0.25 zone, 0.5 "
            "ATR M1)) 25 > DEEP_TOUCH (depth >= 0.75) 75 > CLEAN_TOUCH (>= 0.25) 90 > EDGE_TOUCH 70; -15 dangerous "
            "penetration (depth >= 0.9), -10 more than 45 min inside, -5 second visit. PASS >= 70, CAUTION >= 50.",
    output={"touched": "bool", "touchTime": "ms", "touchPrice": "price", "visitStart": "ms", "touchCount": "int",
            "touchQuality": "class", "depthPct": "int", "dangerousPenetration": "bool", "minutesInZone": "int",
            "movedAway": "bool"},
)
BASE = {"EDGE_TOUCH": 70, "CLEAN_TOUCH": 90, "DEEP_TOUCH": 75, "ZONE_CONSUMED": 25, "FULL_BREAK": 5, "MISSED_MOVE": 10}


def run(ctx):
    st, g, m1, m5, now = ctx["setup"], ctx["geo"], ctx["m1"], ctx["m5"], ctx["now"]
    d = st["digits"]
    px = g.px(ctx["bid"])
    hit = next((j for j in range(since(m1, st["timestamp"]), len(m1)) if m1[j][3] <= g.near), None)
    live = hit is None and px is not None and px <= g.near
    if hit is None and not live:
        return report(SPEC, "CAUTION", 0, 90 if m1 else 40, needs_more_data=not m1,
                      evidence_against=[f"price has not reached the zone edge {fmt(g.px(g.near), d)} yet"],
                      summary="zone not touched yet", recommendation="WAIT", touched=False, touchTime=None,
                      touchPrice=None, visitStart=None, touchCount=0, touchQuality="NOT_TOUCHED", depthPct=0,
                      dangerousPenetration=False, minutesInZone=0, movedAway=False)
    touch_t = m1[hit][0] if hit is not None else now // MIN * MIN
    touch_px = g.px(m1[hit][3]) if hit is not None else ctx["bid"]
    away = max(0.25 * g.width, 0.5 * atr(m1))
    visits, start, inside = 1, touch_t, True
    for b in (m1[hit + 1:] if hit is not None else []):
        if inside and b[3] > g.near + away:
            inside = False
        elif not inside and b[3] <= g.near:
            visits, start, inside = visits + 1, b[0], True
    if not inside and px is not None and px <= g.near:
        visits, start, inside = visits + 1, now // MIN * MIN, True
    visit = m1[since(m1, start):]
    deepest = min([b[3] for b in visit] + ([px] if px is not None and inside else []))
    depth = (g.near - deepest) / g.width
    after = m1[since(m1, touch_t):]
    tp1 = g.tps[0] if g.tps else None
    missed = tp1 is not None and (any(b[2] >= tp1 for b in after) or (px is not None and px >= tp1))
    broke = [b for b in m5 if b[0] + 5 * MIN > start and b[4] < g.far]
    minutes = sum(b[3] <= g.near for b in visit)
    moved = bool(m1) and m1[-1][4] > g.near + away
    ev_for, ev_against, flags = [], [], []
    if broke:
        cls = "FULL_BREAK"
        ev_against.append(f"M5 {hm(broke[0][0])} closed {fmt(g.px(broke[0][4]), d)} beyond the far edge "
                          f"{fmt(g.px(g.far), d)}")
        flags.append("ZONE_BROKEN")
    elif missed:
        cls = "MISSED_MOVE"
        ev_against.append(f"TP1 {fmt(g.px(tp1), d)} traded after the touch without a confirmed entry")
        flags.append("TP1_REACHED")
    elif visits >= 3:
        cls = "ZONE_CONSUMED"
        ev_against.append(f"visit {visits} of the zone: its orders are likely used up")
        flags.append("ZONE_CONSUMED")
    else:
        cls = "DEEP_TOUCH" if depth >= 0.75 else "CLEAN_TOUCH" if depth >= 0.25 else "EDGE_TOUCH"
        ev_for.append(f"zone touched {hm(touch_t)} at {fmt(touch_px, d)}; {cls.lower().replace('_', ' ')}, "
                      f"depth {depth:.0%}")
    score = BASE[cls]
    danger = depth >= 0.9
    if danger and cls not in ("FULL_BREAK",):
        score -= 15
        ev_against.append(f"penetration {depth:.0%} of the zone (wick to {fmt(g.px(deepest), d)})")
        flags.append("DANGEROUS_PENETRATION")
    if minutes > 45:
        score -= 10
        ev_against.append(f"{minutes} min inside the zone without leaving")
        flags.append("LINGERING_IN_ZONE")
    if visits == 2:
        score -= 5
        ev_against.append("second visit of the zone")
    if moved:
        ev_for.append(f"price left the zone (last close {fmt(g.px(m1[-1][4]), d)})")
    status = "PASS" if score >= 70 else "CAUTION" if score >= 50 else "FAIL"
    return report(SPEC, status, score, 90 if hit is not None else 60, evidence_for=ev_for, evidence_against=ev_against,
                  flags=flags, needs_more_data=hit is None,
                  summary=f"{cls}, visit {visits}, depth {depth:.0%}" + (" (live Bid only)" if hit is None else ""),
                  recommendation={"PASS": "SUPPORT_ENTRY", "CAUTION": "WAIT", "FAIL": "AVOID"}[status],
                  touched=True, touchTime=touch_t, touchPrice=touch_px, visitStart=start, touchCount=visits,
                  touchQuality=cls, depthPct=round(100 * depth), dangerousPenetration=danger, minutesInZone=minutes,
                  movedAway=moved)
