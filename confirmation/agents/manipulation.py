"""Agent 19 · Manipulation Detector: stop hunts, liquidity traps (fake reclaims), stop runs on both sides and
inducement around the zone, each proven on the candles. After the SL is taken or the zone breaks it hunts the reclaim
that turns the manipulation into a new setup (hunt), or declares the setup dead."""
from core import displacement, swings

from ..contract import MIN, NEVER, Spec, body, fmt, hm, lower, not_applicable, report, rng, since, up, upper
from .liquidity import pools

SPEC = Spec(
    name="ManipulationDetectorAgent", key="manipulation",
    role="Detects manipulation with proof: stop hunts in favour, liquidity traps against, stop runs on both sides, "
         "inducement; after an SL / a broken zone, hunts the reclaim (a new setup) or calls the setup dead.",
    prompt="""You are the Manipulation Detector Agent. Your responsibility is to see the traps that fool simple bots,
and to prove each one on the candles, never to guess. Before an entry: a stop hunt in favour (the liquidity beyond the
zone swept and closed back within a few candles), a liquidity trap against (a reclaim lost again with a new extreme
beyond the sweep), a stop run on both sides (one candle wicking both ways on a spike) and inducement (untaken
liquidity between the zone and the SL that price may hunt first). After the SL is taken or the zone breaks you watch
for the reclaim: an M5 close back beyond the swept level with at least two more proofs (the sweep candle rejected,
displacement back, a structure shift, two closes back) makes a new setup the other agents judge from zero; a real
break or no reclaim makes the setup dead. You never decide the entry.""",
    inputs=("setup", "geo", "touch", "m1", "m5", "hunt", "now"),
    forbidden=NEVER + ("judge the RR or the HTF context", "call a trap without the candles that prove it"),
    scoring="BUY terms. Before entry, from 15 min before the visit: base 55. A pool (liquidity.pools) swept and "
            "reclaimed by an M1 close within 10 candles: +25 (+10 an M5 pool or equal lows; reclaim after 10+ "
            "candles +10). Reclaim lost (a close back beyond) with a new extreme beyond the sweep, still not "
            "reclaimed: LIQUIDITY_TRAP_CONFIRMED, BLOCK (AVOID). An M5 candle of the last 3 with both wicks >= 35% "
            "and range >= 2.5 ATR10: STOP_RUN_BOTH_SIDES -20 (a temporary block: WAIT). Untaken pool between the far "
            "edge and the SL: INDUCEMENT_BELOW -10. PASS >= 75 (SUPPORT_ENTRY), FAIL < 40, else CAUTION. Hunt (after "
            "the SL / a break): extreme = the deepest point since the hunt began; level = the SL if taken, else the "
            "far edge. Dead: the extreme > 1R beyond the level (a real break), 6 M5 closes beyond the level without a "
            "reclaim (accepted), or no reclaim within the window. Trap: an M5 close back beyond the level after the "
            "extreme and after the last M5 close beyond it (a reclaim before the break is no reclaim) + 2 of: sweep "
            "candle wick >= 50% (or its M5 closed back), M5 displacement back (>= 1.5 ATR10, body >= 60%), an M1 "
            "close beyond the last swing before the extreme, two M1 closes back (these after the last close beyond). "
            "New setup: zone extreme-level, entry the level, SL 0.1R beyond the extreme, the same TPs.",
    output={"manipulation": "IN_FAVOUR | TRAP | STOP_RUN | NONE", "sweptLevel": "float", "trapDetected": "bool",
            "dead": "bool", "deadReason": "str", "level": "float", "extreme": "float", "sweepStart": "ms",
            "reclaimAt": "ms", "proofs": "[str]", "newSetup": "{zoneLow, zoneHigh, entry, stopLoss} or None"},
)
NONE = dict(manipulation="NONE", sweptLevel=None, trapDetected=False, dead=False, deadReason="", level=None,
            extreme=None, sweepStart=None, reclaimAt=None, proofs=[], newSetup=None)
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
                  **dict(NONE, manipulation=kind, sweptLevel=swept_level))


def hunt(ctx):
    """After the SL was taken or the zone broke. ctx['hunt'] = {'from': ms the move began, 'until': ms}. -> a report
    with trapDetected + newSetup (real prices), or dead + deadReason, or neither (still watching)."""
    g, m1, m5, h, now, st = ctx["geo"], ctx["m1"], ctx["m5"], ctx["hunt"], ctx["now"], ctx["setup"]
    d = st["digits"]
    bars = m1[since(m1, h["from"]):]

    def out(status, summary, **kw):
        return report(SPEC, status, 0 if kw.get("dead") else 60, 75, summary=summary,
                      evidence_for=kw.get("proofs", []) if kw.get("trapDetected") else [],
                      evidence_against=[kw["deadReason"]] if kw.get("dead") else [], recommendation="NO_OPINION",
                      **dict(NONE, **kw))

    if not bars or min(b[3] for b in bars) >= g.far:
        if now >= h["until"]:
            return out("FAIL", "dead: no sweep", dead=True, deadReason="price never went beyond the zone again")
        return out("CAUTION", "watching: no sweep beyond the zone yet")
    k = min(range(len(bars)), key=lambda j: bars[j][3])
    low = bars[k][3]
    level = g.sl if low <= g.sl else g.far
    what = "the SL" if level == g.sl else "the zone's far edge"
    start = next(b[0] for b in bars if b[3] < level)
    depth = (level - low) / g.risk
    base = dict(level=g.px(level), extreme=g.px(low), sweepStart=start)
    if depth > 1:
        return out("FAIL", "dead: a real break", dead=True, **base,
                   deadReason=f"price ran {depth:.1f}R beyond {what} {fmt(g.px(level), d)} (to {fmt(g.px(low), d)}): "
                              "a real break, not a stop hunt")
    k5 = bars[k][0] // (5 * MIN) * (5 * MIN)
    beyond = [j for j in range(since(m5, start // (5 * MIN) * (5 * MIN)), len(m5)) if m5[j][4] < level]
    jr = max(since(m5, k5), beyond[-1] + 1 if beyond else 0)  # a reclaim counts only after the last close beyond
    rc = next((m5[j] for j in range(jr, len(m5)) if m5[j][4] > level), None)
    if rc is None:
        if len(beyond) >= 6:
            return out("FAIL", "dead: accepted beyond the level", dead=True, **base,
                       deadReason=f"{len(beyond)} M5 closes beyond {what} {fmt(g.px(level), d)} without a close back: "
                                  "price accepted the break")
        if now >= h["until"]:
            return out("FAIL", "dead: no reclaim", dead=True, **base,
                       deadReason=f"no M5 close back beyond {what} {fmt(g.px(level), d)} within "
                                  f"{(h['until'] - h['from']) // 60_000} min")
        return out("CAUTION", f"watching: {what} swept to {fmt(g.px(low), d)}, no reclaim yet", **base)
    t0 = max(bars[k][0], m5[beyond[-1]][0] + 5 * MIN if beyond else 0)  # the proofs come after the acceptance
    late = [b for b in bars if b[0] >= t0]
    proofs = [f"M5 {hm(rc[0])} closed {fmt(g.px(rc[4]), d)} back beyond {what} {fmt(g.px(level), d)}"]
    sweep, sweep5 = bars[k], m5[since(m5, k5)] if since(m5, k5) < len(m5) else None
    if rng(sweep) and lower(sweep) >= 0.5 * rng(sweep) or (sweep5 and sweep5[4] > level):
        proofs.append(f"the sweep was rejected: M1 {hm(sweep[0])} wicked to {fmt(g.px(low), d)}"
                      + (f" ({lower(sweep) / rng(sweep):.0%} wick)" if rng(sweep) else ""))
    jd = next((j for j in range(max(jr, 10), len(m5)) if up(m5[j]) and body(m5[j]) >= 0.6 * rng(m5[j])
               and displacement(m5, j) >= 1.5), None)
    if jd is not None:
        proofs.append(f"M5 {hm(m5[jd][0])} displacement back ({displacement(m5, jd):.1f}x ATR)")
    w = m1[max(0, since(m1, h["from"]) - 30):since(m1, bars[k][0])]
    hs = swings(w)[0]
    if hs:
        sh = w[hs[-1]][2]
        x = next((b for b in late if b[0] > bars[k][0] and b[4] > sh), None)
        if x:
            proofs.append(f"structure shift: M1 {hm(x[0])} closed beyond the swing {fmt(g.px(sh), d)}")
    if any(a[4] > level and b[4] > level for a, b in zip(late, late[1:])):
        proofs.append(f"two M1 closes back beyond {fmt(g.px(level), d)}")
    if len(proofs) < 3:
        if now >= h["until"]:
            return out("FAIL", "dead: reclaim without proof", dead=True, **base, proofs=proofs,
                       deadReason=f"price closed back beyond {what} but without enough proof ({len(proofs)} of 3) "
                                  "within the window")
        return out("CAUTION", f"reclaim seen, {len(proofs)} of 3 proofs", **base, proofs=proofs)
    sl = low - 0.1 * g.risk
    run = [j for n, j in enumerate(reversed(beyond)) if j == beyond[-1] - n]  # the last unbroken run of closes beyond
    base["sweepStart"] = m5[run[-1]][0] if beyond else bars[k][0]  # the new setup's visit starts with the last sweep
    new = {"zoneLow": round(min(g.px(low), g.px(level)), d), "zoneHigh": round(max(g.px(low), g.px(level)), d),
           "entry": round(g.px(level), d), "stopLoss": round(g.px(sl), d)}
    return out("PASS", f"stop hunt proven ({len(proofs)} proofs): a new setup for the agents", trapDetected=True,
               manipulation="IN_FAVOUR", reclaimAt=rc[0], proofs=proofs, newSetup=new, **base)
