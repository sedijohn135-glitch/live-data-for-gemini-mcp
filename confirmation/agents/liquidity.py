"""Agent 5 · Liquidity: stop hunts, sweeps of the pools resting at the zone, equal lows / highs, sweep and reclaim,
fake reclaims (traps)."""
from core import atr, swings

from ..contract import MIN, NEVER, Spec, fmt, hm, not_applicable, report, since

SPEC = Spec(
    name="LiquidityAgent", key="liquidity",
    role="Detects liquidity behavior around the zone: which pool was swept, whether price reclaimed it, traps.",
    prompt="""You are the Liquidity Agent. Your responsibility is to detect liquidity behavior around the setup zone.
You specialize in stop hunts, liquidity sweeps, equal highs/lows, sweep and reclaim, fake breakout, and liquidity
traps. You do not confirm final entry alone.
Report liquidityEventDetected, sweepQuality, reclaimConfirmed, score, confidence, evidence and risks. Pools are swing
lows (SELL: highs) resting between the stop loss and just beyond the zone; no pool means no opinion, not a guess.""",
    inputs=("setup", "geo", "touch", "m1", "m5"),
    forbidden=NEVER + ("judge candle patterns, momentum or RR", "invalidate a setup"),
    scoring="BUY terms. Pools: M5 swing lows (48 back) and M1 swing lows (60 back) before the visit, untaken until 15 "
            "min before it, between the SL and max(zone width, ATR M5) beyond the near edge; lows within "
            "max(0.1 ATR M5, 0.05 zone) merge into equal lows. Base 60; reclaims count from the visit start: sweep "
            "quality HIGH +25 (reclaim within 10 M1, close back beyond the zone, M5 or equal-lows pool), MEDIUM +15 "
            "(closed back beyond the pool), LOW 0 (swept, reclaim pending or being retested); + equal lows swept 5; "
            "- fake reclaim (reclaimed after the touch, lost, then a new low beyond the sweep) 25; - no reclaim after "
            "5 M1 of a pool at/beyond the zone (or after breaking the far edge) 20; - an untaken pool still between "
            "the low and the SL 10. PASS >= 75 (SUPPORT_ENTRY); FAIL (AVOID) below 55 only on a trap or a missing "
            "reclaim; otherwise CAUTION: absence of a sweep is not evidence against (neutral 60). The scale is the "
            "Final Decision Agent's: 75+ supports, 85+ strongly.",
    output={"liquidityEventDetected": "bool", "sweepQuality": "HIGH | MEDIUM | LOW | NONE",
            "reclaimConfirmed": "bool", "sweptLevel": "price or null", "pools": "int"},
)


def pools(m1, m5, g, cut):
    """Swing lows left before `cut` and still untaken then, near the zone: [(level, tf, members)], lowest first."""
    reach = g.near + max(g.width, atr(m5) if m5 else 0)
    found = []
    for tf, bars, span, back in (("M5", m5, 5 * MIN, 48), ("M1", m1, MIN, 60)):
        j = since(bars, cut)
        w = bars[max(0, j - back):j]
        for i in swings(w)[1]:
            level = w[i][3]
            if g.sl < level <= reach and not any(
                    b[3] < level for b in m1[since(m1, w[i][0] + 3 * span):since(m1, cut)]):
                found.append((level, tf))
    tol = max(0.1 * atr(m5) if m5 else 0, 0.05 * g.width)
    out = []
    for level, tf in sorted(found):
        if out and level - out[-1][0] <= tol:
            lv, tfs, n = out[-1]
            out[-1] = (lv, "M5" if "M5" in (tfs, tf) else tfs, n + 1)
        else:
            out.append((level, tf, 1))
    return out


def required_sweep_confirmed(m1, start, target, direction):
    """A closed candle wicks through the exact level after the touch; a later close reclaims it."""
    swept = next((j for j in range(start, len(m1))
                  if (m1[j][3] < target if direction == "BUY" else m1[j][2] > target)), None)
    if swept is None:
        return False
    return any((b[4] > target if direction == "BUY" else b[4] < target) for b in m1[swept + 1:])


def run(ctx):
    t, g, m1, m5, setup = ctx["touch"], ctx["geo"], ctx["m1"], ctx["m5"], ctx["setup"]
    if not t["touched"]:
        return not_applicable(SPEC, "zone not touched yet", liquidityEventDetected=False, sweepQuality="NONE",
                              reclaimConfirmed=False, sweptLevel=None, pools=0,
                              facts={"requiredSweepConfirmed": False})
    d, cut = setup["digits"], t["visitStart"] - 15 * MIN
    required = setup.get("requiredSweep")
    required_ok = False
    if required is not None:
        # Exact price means a wick through the named level, then a later closed M1 candle reclaiming it.
        # Mirror the conditions for SELL; never infer a short-side sweep from lows below a negative transformed price.
        target = float(required)
        start = since(m1, t["visitStart"])
        required_ok = required_sweep_confirmed(m1, start, target, "BUY" if g.s > 0 else "SELL")
    found = pools(m1, m5, g, cut)
    pool_facts = [{"price": g.px(lv), "tf": tf, "members": n} for lv, tf, n in found]
    i0, k0 = since(m1, cut), since(m1, t["visitStart"])
    if not found:
        return report(SPEC, "CAUTION", 60, 50, summary="no clear liquidity pool near the zone",
                      evidence_against=["no swing pool between the SL and the zone to judge"],
                      recommendation="NO_OPINION", liquidityEventDetected=False, sweepQuality="NONE",
                      reclaimConfirmed=False, sweptLevel=None, pools=0,
                      facts={"pools": [], "swept": False, "sweptLevel": None, "sweepTime": None, "sweepExtreme": None,
                             "reclaimed": False, "reclaimTime": None, "sweepQuality": "NONE",
                             "requiredSweepConfirmed": required_ok})
    low = min((b[3] for b in m1[i0:]), default=None)
    swept = [p for p in found if low is not None and low < p[0]]
    rest = [p for p in found if low is None or low >= p[0]]
    score, ev_for, ev_against, flags, quality, reclaimed, level = 60, [], [], [], "NONE", False, None
    sweep_t = reclaim_t = sweep_ext = None
    side = "low" if g.s > 0 else "high"
    if swept:
        quality = "LOW"
        level, tf, n = max(swept, key=lambda p: (p[1] == "M5" or p[2] > 1, -p[0]))
        j = next(j for j in range(i0, len(m1)) if m1[j][3] < level)
        start_r = max(j, k0)
        back = next((r for r in range(start_r, len(m1)) if m1[r][4] > level), None)
        sweep_t, reclaim_t = m1[j][0], (m1[back][0] if back is not None else None)
        sweep_ext = g.px(min(b[3] for b in m1[j:]))
        reclaimed = back is not None and m1[-1][4] > level
        name = f"{'equal ' + side + 's' if n > 1 else tf + ' swing ' + side} {fmt(g.px(level), d)}"
        ev_for.append(f"swept the {name} at {hm(m1[j][0])}")
        if reclaimed and m1[-1][4] > g.near and back - start_r <= 10 and (tf == "M5" or n > 1):
            quality, score = "HIGH", score + 25
        elif reclaimed:
            quality, score = "MEDIUM", score + 15
        elif back is not None and min((b[3] for b in m1[back + 1:]), default=level) \
                < min(b[3] for b in m1[j:back + 1]):
            score -= 25
            ev_against.append(f"fake reclaim: closed back beyond {fmt(g.px(level), d)}, lost it and made a new "
                              f"{side} beyond the sweep")
            flags.append("LIQUIDITY_TRAP")
        elif back is not None:
            ev_against.append(f"reclaim of {fmt(g.px(level), d)} lost again (retest, no new {side} yet)")
        elif len(m1) - start_r > 5 and (level <= g.near or m1[-1][4] < g.far):
            score -= 20
            ev_against.append(f"no reclaim of {fmt(g.px(level), d)} after {len(m1) - start_r - 1} M1 candles")
            flags.append("SWEEP_NO_RECLAIM")
        if reclaimed:
            ev_for.append(f"reclaimed: M1 {hm(m1[back][0])} closed back beyond {fmt(g.px(level), d)}")
        if n > 1:
            score += 5
    else:
        ev_against.append("no pool swept: no stop hunt behind this reaction")
    below = [p for p in rest if p[0] < g.near]
    if below:
        score -= 10
        ev_against.append(f"untaken {side}s at {fmt(g.px(below[-1][0]), d)} still rest between price and the SL")
        flags.append("UNSWEPT_LIQUIDITY_BEFORE_SL")
    status = "PASS" if score >= 75 else "FAIL" if score < 55 and {"LIQUIDITY_TRAP", "SWEEP_NO_RECLAIM"} & set(flags) \
        else "CAUTION"
    few = len(m1) - since(m1, t["visitStart"]) < 3
    return report(SPEC, status, score, 40 if few else 75, evidence_for=ev_for, evidence_against=ev_against,
                  flags=flags, needs_more_data=few,
                  summary=f"sweep {quality.lower()}" + (", reclaimed" if reclaimed else "") + f", {len(found)} pool(s)",
                  recommendation={"PASS": "SUPPORT_ENTRY", "FAIL": "AVOID"}.get(
                      status, "NO_OPINION" if not flags else "WAIT"),
                  liquidityEventDetected=bool(swept), sweepQuality=quality, reclaimConfirmed=reclaimed,
                  sweptLevel=g.px(level), pools=len(found),
                  facts={"pools": pool_facts, "swept": bool(swept), "sweptLevel": g.px(level), "sweepTime": sweep_t,
                         "sweepExtreme": sweep_ext, "reclaimed": reclaimed, "reclaimTime": reclaim_t,
                         "sweepQuality": quality, "requiredSweepConfirmed": required_ok})
