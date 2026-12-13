"""Agent 19 · Manipulation Detector: one process, pre-entry manipulation around the zone — stop hunts in favour,
liquidity traps (fake reclaims), stop runs on both sides and inducement, each proven on the candles. Post-SL / post-
break stop-hunt watching is the Stop Hunt Agent's process (agents/hunter.py)."""
from core import displacement

from ..contract import MIN, NEVER, Spec, fmt, hm, lower, not_applicable, report, rng, since, upper
from .liquidity import pools

SPEC = Spec(
    name="ManipulationDetectorAgent", key="manipulation",
    role="One process, pre-entry manipulation: stop hunts in favour, liquidity traps against, stop runs on both "
         "sides, and inducement around the zone.",
    prompt="""You are the Manipulation Detector Agent. Your one process is to see the pre-entry traps around the zone
that fool simple bots, and to prove each one on the candles, never to guess: a stop hunt in favour (the liquidity
beyond the zone swept and closed back within a few candles), a liquidity trap against (a reclaim lost again with a new
extreme beyond the sweep), a stop run on both sides (one candle wicking both ways on a spike) and inducement (untaken
liquidity between the zone and the SL that price may hunt first). Post-SL reclaim hunting belongs to the Stop Hunt
Agent. You never decide the entry.""",
    inputs=("setup", "geo", "touch", "m1", "m5"),
    forbidden=NEVER + ("judge the RR or the HTF context", "call a trap without the candles that prove it"),
    scoring="BUY terms. Before entry, from 15 min before the visit: base 55. A pool (liquidity.pools) swept and "
            "reclaimed by an M1 close within 10 candles: +25 (+10 an M5 pool or equal lows; reclaim after 10+ "
            "candles +10). Reclaim lost (a close back beyond) with a new extreme beyond the sweep, still not "
            "reclaimed: LIQUIDITY_TRAP_CONFIRMED, BLOCK (AVOID). An M5 candle of the last 3 with both wicks >= 35% "
            "and range >= 2.5 ATR10: STOP_RUN_BOTH_SIDES -20 (a temporary block: WAIT). Untaken pool between the far "
            "edge and the SL: INDUCEMENT_BELOW -10. PASS >= 75 (SUPPORT_ENTRY), FAIL < 40, else CAUTION.",
    output={"manipulation": "IN_FAVOUR | TRAP | STOP_RUN | NONE", "sweptLevel": "float or null"},
)
NONE = dict(manipulation="NONE", sweptLevel=None)
RECLAIM = 10  # M1 candles: a stop hunt closes back fast


def run(ctx):
    t, g, m1, m5, st = ctx["touch"], ctx["geo"], ctx["m1"], ctx["m5"], ctx["setup"]
    if not t["touched"]:
        return not_applicable(SPEC, "zone not touched yet", **NONE)
    d, cut = st["digits"], t["visitStart"] - 15 * MIN
    i0 = since(m1, cut)
    if i0 >= len(m1):
        return report(SPEC, "CAUTION", 55, 40, needs_more_data=True, recommendation="NO_OPINION",
                      evidence_against=["no closed M1 candle in the visit yet"], summary="measuring", **NONE)
    found = pools(m1, m5, g, cut)
    k = min(range(i0, len(m1)), key=lambda j: m1[j][3])
    score, pro, con, flags, kind, swept_level = 55, [], [], [], "NONE", None
    side = "low" if g.s > 0 else "high"
    swept = [p for p in found if m1[k][3] < p[0]]
    if swept:
        level, tf, n = max(swept, key=lambda p: (p[1] == "M5" or p[2] > 1, -p[0]))
        swept_level = g.px(level)
        j = next(j for j in range(i0, len(m1)) if m1[j][3] < level)
        back = next((r for r in range(j, len(m1)) if m1[r][4] > level), None)
        name = f"{'equal ' + side + 's' if n > 1 else tf + ' swing ' + side} {fmt(g.px(level), d)}"
        if back is not None:
            low = min(b[3] for b in m1[j:back + 1])
            lost = next((x for x in range(back + 1, len(m1)) if m1[x][4] < level), None)
            if lost is not None and min(b[3] for b in m1[lost:]) < low and m1[-1][4] < level:
                kind = "TRAP"
                flags.append("LIQUIDITY_TRAP_CONFIRMED")
                con.append(f"liquidity trap: swept the {name} at {hm(m1[j][0])}, reclaimed at {hm(m1[back][0])}, lost "
                           f"it at {hm(m1[lost][0])} and made a new {side} beyond the sweep")
            else:
                kind = "IN_FAVOUR"
                fast = back - j <= RECLAIM
                score += (25 + 10 * (tf == "M5" or n > 1)) if fast else 10
                wick = lower(m1[j]) / rng(m1[j]) if rng(m1[j]) else 0
                pro.append(f"stop hunt in favour: swept the {name} at {hm(m1[j][0])} (wick {wick:.0%}) and closed back "
                           f"at {hm(m1[back][0])}" + ("" if fast else f", after {back - j} candles"))
        elif len(m1) - j > RECLAIM:
            score -= 10
            con.append(f"swept the {name} at {hm(m1[j][0])}, no close back after {len(m1) - j - 1} candles")
    j5 = since(m5, cut // (5 * MIN) * (5 * MIN))
    for j in range(max(j5, 10, len(m5) - 3), len(m5)):
        b = m5[j]
        if rng(b) and lower(b) >= 0.35 * rng(b) and upper(b) >= 0.35 * rng(b) and displacement(m5, j) >= 2.5:
            score -= 20
            kind = "STOP_RUN" if kind == "NONE" else kind
            flags.append("STOP_RUN_BOTH_SIDES")
            con.append(f"stop run on both sides: M5 {hm(b[0])} wicked both ways ({displacement(m5, j):.1f}x ATR)")
            break
    below = [p for p in found if g.sl < p[0] < g.far and m1[k][3] >= p[0]]
    if below:
        score -= 10
        flags.append("INDUCEMENT_BELOW")
        con.append(f"inducement: untaken {side}s at {fmt(g.px(below[-1][0]), d)} between the zone and the SL (price "
                   "may hunt them first)")
    trap = kind == "TRAP"
    status = "BLOCK" if trap else "PASS" if score >= 75 else "FAIL" if score < 40 else "CAUTION"
    few = len(m1) - since(m1, t["visitStart"]) < 3
    return report(SPEC, status, score, 45 if few else 75, evidence_for=pro, evidence_against=con, flags=flags,
                  hard_block=trap, needs_more_data=few,
                  summary={"TRAP": "liquidity trap proven", "IN_FAVOUR": "stop hunt in favour, reclaimed",
                           "STOP_RUN": "stop run on both sides", "NONE": "no manipulation seen"}[kind]
                  + (f"; {len(below)} untaken pool(s) before the SL" if below else ""),
                  recommendation="AVOID" if trap or status == "FAIL" else "SUPPORT_ENTRY" if status == "PASS"
                  else "WAIT" if con else "NO_OPINION",
                  manipulation=kind, sweptLevel=swept_level)
