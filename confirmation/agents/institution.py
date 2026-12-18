"""Agent · Institutional Footprints: one process, the footprint reader. Does the candle action at the level show the
institution (absorption, displacement, imbalance, a stop run and reclaim, a defended level, a held vacuum test,
compression, a failed auction), or only retail drift? Closed candles only, in the setup's own direction."""
from core import atr

from ..contract import NEVER, Spec, body, fmt, hm, lower, not_applicable, report, rng, since, up, upper

SPEC = Spec(
    name="InstitutionFootprintAgent", key="institution",
    role="One process: reads the institution's footprints at the level from closed candles and weighs them for and "
         "against the setup. A reaction without one footprint is retail noise, not a confirmation.",
    prompt="""You are the Institutional Footprint Agent. Your one process is to answer one question with closed
candles: is the institution here, at this level, in this direction? An institution leaves footprints, and they are
geometric: absorption (effort without result - a wide range on both sides at the level, wicks eaten, closes back),
displacement (an expansion candle with a full body that closes beyond the last swing), an imbalance (a 3-candle gap
left unfilled by the displacement), a stop run and reclaim (the stops below the pool taken and the candle closed back
above it), a defended level (3+ candles piercing the edge and closing back), a held vacuum test (a shallow retest after
the displacement), compression (a coil at the level, then the expansion), a failed auction (a pierce of the far edge
that closes back inside). Absorption or displacement with the *opposite* wick is distribution, and an expansion candle
closing beyond the last swing against the setup is an opposite displacement; both weigh against the entry. You count
and name footprints, you never judge the RR or the HTF context, and you never decide the entry.""",
    inputs=("setup", "geo", "touch", "m1", "m5"),
    forbidden=NEVER + ("invent a footprint the candles do not show", "judge the RR or the HTF context"),
    scoring="BUY terms, closed M1 since the touch (and their M5 for the ATR). ATR = ATR14 of M1. MAJOR (2 points each): "
            "ABSORPTION (3+ M1 at the level whose ranges together cover 3+ ATR inside a band of 15% of the plan R to "
            "60% of that effort, net travel <= 35% of the band, the lower (against) "
            "wicks >= 60% of the range and 1.5x the upper ones, the last close not below the first open); DISPLACEMENT "
            "(an M1 with range >= 1.5 ATR and body >= 75% of it closing beyond the last 6 candles' high); IMBALANCE (a "
            "3-candle M1 gap >= 0.25 ATR unfilled since, in the direction of the setup); STOP_RUN_RECLAIM (a 20-candle "
            "low broken by >= 0.05 ATR and closed back above it); DEFENDED_LEVEL (3+ M1 piercing the near edge by >= "
            "0.2 ATR and closing back beyond it). MINOR (1 point): VACUUM_TEST (after the displacement a retracement "
            "<= 35% of the leg held 3+ candles), COMPRESSION (5+ M1 with range <= 0.6 ATR, then an expansion >= 1.2 "
            "ATR), FAILED_AUCTION (a pierce of the far edge closing back inside the zone). AGAINST (-2 each): "
            "DISTRIBUTION (the same absorption with the upper wicks, closes flat or down), OPPOSITE_DISPLACEMENT (an "
            "expansion closing beyond the last 6 candles' low). weight = the sum. PASS >= 2 (SUPPORT_ENTRY), CAUTION "
            "1 (WAIT), FAIL below (NO_OPINION): the entry needs CONFIRMATION_MIN_FOOTPRINTS, this agent only weighs.",
    output={"footprints": "[str]", "major": "int", "minor": "int", "against": "int", "weight": "int",
            "volumeAvailable": "bool"},
    recommendations=("SUPPORT_ENTRY", "WAIT", "NO_OPINION"),
)


def _vratio(bars, vavg):
    """How much tick volume the candles carried against the average M1 (None when the feed gives no volume)."""
    if not vavg:
        return None
    got = [b[5] for b in bars if len(b) > 5 and isinstance(b[5], (int, float)) and b[5] >= 0]
    return sum(got) / (vavg * len(bars)) if len(got) == len(bars) and bars else None


def _volume_average(m1):
    """The average tick volume of the last 20 closed M1, or None when the feed carries no volume at all."""
    got = [b[5] for b in m1[-20:] if len(b) > 5 and isinstance(b[5], (int, float))]
    if len(got) < 10 or sum(got) <= 0:
        return None
    return sum(got) / len(got)


def _absorption(win, a, risk, px, eaten="selling", eater="buying", vol=None):
    """A wide fight in a narrow band (effort without result): who was absorbed (the wicks) and who absorbed (the closes).
    Effort = the candles' ranges together and, when the feed has it, their tick volume; result = the band they covered
    and the net travel. A band that traded on quiet volume is nobody's fight: no absorption without the volume."""
    if len(win) < 3 or a <= 0:
        return None
    tot = max(b[2] for b in win) - min(b[3] for b in win)
    effort = sum(rng(b) for b in win)
    net = win[-1][4] - win[0][1]
    if effort < 3 * a or tot > 0.6 * effort or tot < max(0.15 * risk, 0.5 * a) or abs(net) > 0.35 * tot:
        return None  # no effort, a quiet line, or a band too wide to be a fight at one level
    if vol is not None and vol < 0.7:
        return None  # the volume says nobody was there to absorb anything
    down = sum(lower(b) for b in win)  # the selling that was eaten
    up_w = sum(upper(b) for b in win)  # the buying that was eaten
    if down >= 0.6 * tot and down >= 1.5 * up_w and net > -0.1 * tot:
        return (2, "ABSORPTION", f"{len(win)} M1 at the level covered {px(max(b[2] for b in win))}-"
                                 f"{px(min(b[3] for b in win))} and closed back (net {abs(net) / tot:.0%} of the band)"
                                 + (f" on {vol:.1f}x the average tick volume" if vol is not None else "")
                                 + f": the {eaten} was absorbed by the {eater}")
    if up_w >= 0.6 * tot and up_w >= 1.5 * down and net < 0.1 * tot:
        return (-2, "DISTRIBUTION", f"{len(win)} M1 at the level kept the wicks against the setup "
                                    f"({up_w / tot:.0%} of the band) and the closes went nowhere"
                                    + (f" on {vol:.1f}x the average tick volume" if vol is not None else "")
                                    + f": the {eater} was absorbed by the {eaten}")
    return None


def run(ctx):
    t, g, m1, m5, st = ctx["touch"], ctx["geo"], ctx["m1"], ctx["m5"], ctx["setup"]
    base = dict(footprints=[], major=0, minor=0, against=0, weight=0, volumeAvailable=False,
                facts={"weight": 0, "major": 0, "minor": 0, "against": 0, "footprints": [], "volumeAvailable": False})
    if not t["touched"]:
        return not_applicable(SPEC, "zone not touched yet", **base)
    d = st["digits"]
    k0 = since(m1, t["visitStart"])
    w = m1[k0:]
    if len(w) < 3:
        return report(SPEC, "CAUTION", 55, 40, needs_more_data=True, recommendation="NO_OPINION",
                      evidence_against=["fewer than 3 closed M1 in the visit: no footprint can be read yet"],
                      summary="measuring the visit", **base)
    a = atr(m1, 14, len(m1)) or atr(m5) or 0.0
    p = lambda x: fmt(g.px(x), d)  # noqa: E731
    found = []

    def add(points, name, proof):
        found.append((points, name, proof))

    # 1) the fight at the level: absorption (for) or distribution (against)
    vavg = _volume_average(m1)
    got = _absorption(w[-10:], a, g.risk, p, "selling" if g.s > 0 else "buying",
                      "buying" if g.s > 0 else "selling", _vratio(w[-10:], vavg))
    if got:
        add(*got)

    # 2) displacement (for) or an expansion against the setup (against), with the imbalance it left behind
    last_disp, disp_idx = None, None
    for j in range(max(3, len(w) - 24), len(w)):
        b, prior = w[j], w[max(0, j - 6):j]
        if a <= 0 or rng(b) < 1.5 * a or body(b) < 0.75 * rng(b):
            continue
        hi, lo = max(x[2] for x in prior), min(x[3] for x in prior)
        if b[4] > hi:
            add(2, "DISPLACEMENT", f"M1 {hm(b[0])} expanded {rng(b) / a:.1f}x ATR with a {body(b) / rng(b):.0%} body "
                                   f"and closed {p(b[4])} beyond the last extreme {p(hi)}")
            last_disp, disp_idx = j, j
        elif b[4] < lo:
            add(-2, "OPPOSITE_DISPLACEMENT", f"M1 {hm(b[0])} expanded {rng(b) / a:.1f}x ATR against the setup and "
                                             f"closed {p(b[4])} beyond the last extreme on the other side {p(lo)}")
    if a > 0:
        for j in range(2, len(w)):
            gap = w[j][3] - w[j - 2][2]  # BUY: the low of the third candle above the high of the first
            if gap >= 0.25 * a and not any(x[3] <= w[j - 2][2] for x in w[j + 1:]):
                lo_p, hi_p = sorted((p(w[j - 2][2]), p(w[j][3])))
                add(2, "IMBALANCE", f"M1 {hm(w[j][0])} left an unfilled imbalance {lo_p}-{hi_p} ({gap / a:.1f} ATR "
                                    "wide) nobody traded back into")
                break

    # 3) the stops taken and the close back above them
    if a > 0:
        for j in range(8, len(w)):
            pool = min(x[3] for x in w[max(0, j - 20):j])
            b = w[j]
            if b[3] < pool - 0.05 * a and b[4] > pool:
                add(2, "STOP_RUN_RECLAIM", f"M1 {hm(b[0])} swept the stops beyond {p(pool)} (to {p(b[3])}) and "
                                          f"closed back at {p(b[4])}: the sweep was refused")
                break

    # 4) a level being defended: pierced, but never closed through
    if a > 0:
        pierce = [b for b in w if b[3] < g.near and b[4] > g.near and (g.near - b[3]) >= 0.2 * a]
        if len(pierce) >= 3:
            add(2, "DEFENDED_LEVEL", f"{len(pierce)} M1 pierced {p(g.near)} and closed back on the other side of it: "
                                     "the level is defended")

    # 5) the retest after the displacement: shallow and held (for)
    if last_disp is not None:
        after = w[last_disp + 1:]
        origin = min(x[3] for x in w[max(0, last_disp - 6):last_disp]) if last_disp >= 1 else w[last_disp][3]
        leg = w[last_disp][4] - origin
        if len(after) >= 3 and leg > 0 and (w[last_disp][4] - min(x[3] for x in after)) <= 0.35 * leg:
            add(1, "VACUUM_TEST", f"the retest after M1 {hm(w[last_disp][0])} held: only "
                                  f"{(w[last_disp][4] - min(x[3] for x in after)) / leg:.0%} of the leg given back in "
                                  f"{len(after)} candles")

    # 6) a coil at the level, then the expansion out of it
    if a > 0 and len(w) >= 7:
        tail = w[-7:-1]
        if all(rng(b) <= 0.6 * a for b in tail) and rng(w[-1]) >= 1.2 * a:
            add(1, "COMPRESSION", f"{len(tail)} M1 coiled at the level (<= 0.6 ATR each) and M1 {hm(w[-1][0])} "
                                  f"expanded {rng(w[-1]) / a:.1f}x ATR out of it")

    # 7) the failed auction: the far edge pierced and recovered
    for b in w:
        if b[3] < g.far and b[4] > g.far:
            add(1, "FAILED_AUCTION", f"M1 {hm(b[0])} pierced the far edge of the zone to {p(b[3])} and closed back "
                                     f"inside at {p(b[4])}: the auction failed")
            break

    # 8) the tick volume: real participation, a push without it, a climax that was refused
    if vavg:
        for j in range(max(0, len(w) - 24), len(w)):
            b = w[j]
            if j == disp_idx or len(b) < 6 or not up(b) or rng(b) <= 0:
                continue
            if b[5] >= 2.0 * vavg and rng(b) >= a and body(b) >= 0.6 * rng(b):
                add(2, "VOLUME_DISPLACEMENT", f"M1 {hm(b[0])} moved {rng(b) / a:.1f}x ATR on {b[5] / vavg:.1f}x the "
                                              "average tick volume: real participation, not retail")
        pushes = [b for b in w if len(b) > 5 and up(b) and rng(b) >= a and body(b) >= 0.6 * rng(b)]
        if pushes and pushes[-1][5] <= 0.7 * vavg:
            add(-2, "WEAK_VOLUME_PUSH", f"the push M1 {hm(pushes[-1][0])} carried only "
                                        f"{pushes[-1][5] / vavg:.1f}x the average tick volume: no participation "
                                        "behind the move")
        for b in w[-5:]:
            if len(b) > 5 and rng(b) > 0 and b[5] >= 2.5 * vavg and upper(b) >= 0.55 * rng(b):
                add(-2, "VOLUME_CLIMAX", f"M1 {hm(b[0])} traded {b[5] / vavg:.1f}x the average tick volume and left a "
                                         f"{upper(b) / rng(b):.0%} wick against the setup: a climax that was refused")

    weight = sum(x for x, _, _ in found)
    major, minor = sum(1 for x, _, _ in found if x >= 2), sum(1 for x, _, _ in found if x == 1)
    against = sum(1 for x, _, _ in found if x < 0)
    rows = [f"{n}: {proof}" for _, n, proof in found]
    names = [n for _, n, _ in found]
    flag_sets = {"ABSORPTION": "INST_ABSORPTION", "DISPLACEMENT": "INST_DISPLACEMENT", "IMBALANCE": "INST_IMBALANCE",
                 "STOP_RUN_RECLAIM": "INST_STOP_RUN", "DEFENDED_LEVEL": "INST_DEFENDED", "VACUUM_TEST": "INST_VACUUM",
                 "COMPRESSION": "INST_COMPRESSION", "FAILED_AUCTION": "INST_FAILED_AUCTION",
                 "DISTRIBUTION": "INST_DISTRIBUTION", "OPPOSITE_DISPLACEMENT": "INST_AGAINST",
                 "VOLUME_DISPLACEMENT": "INST_VOLUME_DISPLACEMENT", "WEAK_VOLUME_PUSH": "INST_WEAK_VOLUME",
                 "VOLUME_CLIMAX": "INST_VOLUME_CLIMAX"}
    status, rec = ("PASS", "SUPPORT_ENTRY") if weight >= 2 else ("CAUTION", "WAIT") if weight == 1 else \
        ("FAIL" if found else "CAUTION", "NO_OPINION")
    if not found:
        summary = "no institutional footprint at the level: absorption, displacement, imbalance, a stop run and " \
                  "reclaim or a defended level is missing"
    else:
        summary = f"institutional weight {weight} ({major} major, {minor} minor" \
                  + (f", {against} against" if against else "") + "): " + ", ".join(dict.fromkeys(names))
    return report(SPEC, status, 50 + 15 * max(0, weight), 70,
                  evidence_for=rows if weight > 0 else [],
                  evidence_against=[] if weight >= 2 else ([f"{n}: {proof}" for pts, n, proof in found if pts <= 0]
                                                           or ["nothing shows the institution is here"]),
                  flags=[flag_sets[n] for n in dict.fromkeys(names) if n in flag_sets], needs_more_data=len(w) < 6,
                  summary=summary, recommendation=rec, footprints=rows, major=major, minor=minor, against=against,
                  weight=weight, volumeAvailable=vavg is not None,
                  facts={"weight": weight, "major": major, "minor": minor, "against": against, "footprints": rows,
                         "volumeAvailable": vavg is not None, "volumeAverage": vavg})
