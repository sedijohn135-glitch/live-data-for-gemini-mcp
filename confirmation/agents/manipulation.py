"""Agent 19 · Manipulation Detector: one process, pre-entry manipulation around the zone — stop hunts in favour,
liquidity traps (fake reclaims), stop runs on both sides and inducement, each proven on the candles and cross-checked
against the other workers' shared facts (liquidity pools, HTF levels, structure shift, SMT divergence, news)."""
from core import displacement

from ..contract import MIN, NEVER, Spec, fmt, hm, lower, not_applicable, report, rng, since, upper

SPEC = Spec(
    name="ManipulationDetectorAgent", key="manipulation",
    role="One process, pre-entry manipulation: stop hunts in favour, liquidity traps against, stop runs on both "
         "sides, and inducement, cooperating with liquidity, HTF, structure, SMT and news facts.",
    prompt="""You are the Manipulation Detector Agent. Your one process is to see the pre-entry traps around the zone
that fool simple bots, and to prove each one on the candles and shared worker facts, never to guess: a stop hunt in
favour (a liquidity pool from the Liquidity Agent's facts swept and closed back within a few candles, reinforced when
an HTF level was swept, local structure shifted after the sweep, or a twin market showed an SMT divergence), a
liquidity trap against (a reclaim lost again with a new extreme beyond the sweep), a stop run on both sides (one candle
wicking both ways on a spike) and inducement (untaken liquidity between the zone and the SL). High-impact news within
15 minutes of a sweep lowers your confidence and adds a caution note. You never decide the entry.""",
    inputs=("setup", "geo", "touch", "m1", "m5", "facts"),
    forbidden=NEVER + ("judge the RR", "call a trap without the candles that prove it"),
    scoring="BUY terms. Before entry, from 15 min before the visit (reclaims measured from the visit start): base 55; "
            "pools come from facts['liquidity']. A pool swept and reclaimed by an M1 close within 10 candles: +25 (+10 "
            "an M5 pool or equal lows; reclaim after 10+ candles +10). Extra proofs (when not a trap): HTF level swept "
            "+5 (facts['htf']); structure shift (CHoCH) after the sweep +5 (facts['marketStructure']); SMT divergence "
            "+10 (facts['intermarket']). News within +-15 min of the sweep (facts['news']): a note (NEWS_NEAR_SWEEP) "
            "and confidence -10. Reclaim after the touch lost with a new extreme beyond the sweep, still not "
            "reclaimed: LIQUIDITY_TRAP_CONFIRMED, BLOCK (AVOID). An M5 candle of the last 3 with both wicks >= 35% and "
            "range >= 2.5 ATR10: STOP_RUN_BOTH_SIDES -20. Untaken pool between the far edge and the SL: "
            "INDUCEMENT_BELOW -10. PASS >= 75 (SUPPORT_ENTRY), FAIL < 40, else CAUTION.",
    output={"manipulation": "IN_FAVOUR | TRAP | STOP_RUN | NONE", "sweptLevel": "float or null"},
)
NONE = dict(manipulation="NONE", sweptLevel=None)
RECLAIM = 10  # M1 candles: a stop hunt closes back fast


def _htf_swept(htf_f, g, m1, i0, k):
    """First HTF liquidity level swept during the visit, as (buy_level, real_price, label, sweep_ms) or None."""
    seen = []
    for item in htf_f.get("levels") or ():
        px = item["price"] if isinstance(item, dict) else item
        label = item.get("label", "HTF level") if isinstance(item, dict) else "HTF level"
        seen.append((g.px(px), px, label))
    for px in htf_f.get("sweptLevels") or ():
        if not any(x[1] == px for x in seen):
            seen.append((g.px(px), px, "HTF level"))
    for lv, px, label in seen:
        if g.sl < lv and m1[k][3] < lv:
            j = next(j for j in range(i0, len(m1)) if m1[j][3] < lv)
            return lv, px, label, m1[j][0]
    return None


def run(ctx):
    t, g, m1, m5, st = ctx["touch"], ctx["geo"], ctx["m1"], ctx["m5"], ctx["setup"]
    if not t["touched"]:
        return not_applicable(SPEC, "zone not touched yet", facts={}, **NONE)
    d, cut = st["digits"], t["visitStart"] - 15 * MIN
    i0, k0 = since(m1, cut), since(m1, t["visitStart"])
    if i0 >= len(m1):
        return report(SPEC, "CAUTION", 55, 40, needs_more_data=True, recommendation="NO_OPINION",
                      evidence_against=["no closed M1 candle in the visit yet"], summary="measuring", facts={}, **NONE)
    facts = ctx["facts"] or {}
    liq_f = facts.get("liquidity") or {}
    found = sorted((g.px(p["price"]), p["tf"], p.get("members", p.get("count", 1)))
                   for p in (liq_f.get("pools") or ()))
    k = min(range(i0, len(m1)), key=lambda j: m1[j][3])
    score, pro, con, flags, kind, swept_level, sweep_t = 55, [], [], [], "NONE", None, None
    side = "low" if g.s > 0 else "high"
    swept = [p for p in found if m1[k][3] < p[0]]
    if swept:
        level, tf, n = max(swept, key=lambda p: (p[1] == "M5" or p[2] > 1, -p[0]))
        swept_level = g.px(level)
        j = next(j for j in range(i0, len(m1)) if m1[j][3] < level)
        sweep_t = m1[j][0]
        start_r = max(j, k0)
        back = next((r for r in range(start_r, len(m1)) if m1[r][4] > level), None)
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
                fast = back - start_r <= RECLAIM
                score += (25 + 10 * (tf == "M5" or n > 1)) if fast else 10
                wick = lower(m1[j]) / rng(m1[j]) if rng(m1[j]) else 0
                pro.append(f"stop hunt in favour: swept the {name} at {hm(m1[j][0])} (wick {wick:.0%}) and closed back "
                           f"at {hm(m1[back][0])}" + ("" if fast else f", after {back - start_r} candles"))
        elif len(m1) - start_r > RECLAIM and (level <= g.near or m1[-1][4] < g.far):
            score -= 10
            con.append(f"swept the {name} at {hm(m1[j][0])}, no close back after {len(m1) - start_r - 1} candles")
    if kind != "TRAP":
        htf_hit = _htf_swept(facts.get("htf") or {}, g, m1, i0, k)
        if htf_hit and (kind == "IN_FAVOUR" or m1[-1][4] > htf_hit[0]):
            lv, px, label, ht_t = htf_hit
            score += 5
            kind = "IN_FAVOUR" if kind == "NONE" else kind
            swept_level = px if swept_level is None else swept_level
            sweep_t = ht_t if sweep_t is None else sweep_t
            pro.append(f"HTF liquidity swept: {label} {fmt(px, d)}")
        st_f = facts.get("marketStructure") or {}
        ch_t = st_f.get("chochTime") if st_f.get("chochTime") is not None else st_f.get("shiftTime")
        ch_lvl = st_f.get("chochLevel")
        ch_ok = st_f.get("chochConfirmed", bool(st_f.get("shifted") and ch_lvl is not None))
        if kind == "IN_FAVOUR" and sweep_t is not None and ch_ok and ch_t is not None and ch_t >= sweep_t:
            score += 5
            pro.append(f"structure shift after the sweep (CHoCH {fmt(ch_lvl, d)} at {hm(ch_t)})" if ch_lvl is not None
                       else f"structure shift after the sweep at {hm(ch_t)}")
        im_f = facts.get("intermarket") or {}
        divs = im_f.get("divergences") or ()
        if im_f.get("smt") == "IN_FAVOUR" or divs:
            score += 10
            kind = "IN_FAVOUR" if kind == "NONE" else kind
            sweep_t = m1[k][0] if sweep_t is None else sweep_t
            twins = ", ".join(divs) if divs else "twin market"
            pro.append(f"SMT divergence confirms the sweep ({twins} held)")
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
    few = len(m1) - since(m1, t["visitStart"]) < 3
    conf = 45 if few else 75
    near_news = None
    if sweep_t is not None:
        events = (facts.get("news") or {}).get("events") or ()
        near_news = next((e for e in events if abs(e["ms"] - sweep_t) <= 15 * MIN), None)
        if near_news is not None:
            conf -= 10
            flags.append("NEWS_NEAR_SWEEP")
            con.append(f"high-impact news within 15 min of the sweep ({near_news['title']}): wick may be news noise")
    trap = kind == "TRAP"
    status = "BLOCK" if trap else "PASS" if score >= 75 else "FAIL" if score < 40 else "CAUTION"
    return report(SPEC, status, score, conf, evidence_for=pro, evidence_against=con, flags=flags,
                  hard_block=trap, needs_more_data=few,
                  summary={"TRAP": "liquidity trap proven", "IN_FAVOUR": "stop hunt in favour, reclaimed",
                           "STOP_RUN": "stop run on both sides", "NONE": "no manipulation seen"}[kind]
                  + (f"; {len(below)} untaken pool(s) before the SL" if below else ""),
                  recommendation="AVOID" if trap or status == "FAIL" else "SUPPORT_ENTRY" if status == "PASS"
                  else "WAIT" if con else "NO_OPINION",
                  manipulation=kind, sweptLevel=swept_level,
                  facts={"manipulation": kind, "sweptLevel": swept_level, "sweepTime": sweep_t,
                         "newsNearSweep": near_news is not None})
