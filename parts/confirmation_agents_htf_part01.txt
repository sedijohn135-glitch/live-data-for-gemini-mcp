"""Agent 16 · HTF Context: where the zone sits on the higher timeframes and why price should react there (H1 / H4
FVGs and order blocks, the previous day's high / low, H4 swing liquidity, premium / discount, the HTF trend), and
which HTF levels stand in the way to TP1."""
from core import atr, blocks, fvgs, structure, swings

from ..contract import NEVER, Spec, fmt, not_applicable, report, since

SPEC = Spec(
    name="HTFContextAgent", key="htf",
    role="Explains from H4 / H1 / D1 why price should (or should not) react at the zone, and what stands between the "
         "zone and TP1.",
    prompt="""You are the HTF Context Agent. Your responsibility is the higher-timeframe reason for the trade: where
the zone sits in the H1 dealing range (discount or premium for the setup's side), which H1 / H4 fair value gaps and
order blocks it overlaps, whether it takes the previous day's high / low or an H4 swing (HTF liquidity), which way the
H4 structure points, and which opposite HTF levels stand between the zone and TP1. You explain why price should react
there, with the levels; with no HTF reason you say so. You never decide the entry and you never judge the M1 / M5
reaction.""",
    inputs=("setup", "geo", "touch", "m1", "h1", "h4", "d1"),
    forbidden=NEVER + ("judge the candle reaction or the RR", "invalidate a setup", "invent a level the candles do not "
                                                                                  "show"),
    scoring="BUY terms. Band = the zone +- max(25% of its width, 0.1 ATR H1). Confluences: an open (unfilled / "
            "partial) H1 / H4 FVG or an unbroken order / propulsion block of the setup's side overlapping the band; "
            "the previous day's low (high for SELL) at the band or swept by the visit; an H4 swing low (high) at the "
            "band or swept. Obstacles: opposite open FVGs / blocks, the previous day's high (low) and H4 swing highs "
            "(lows) between the near edge and TP1. Bias = the H4 structure (H1 with fewer than 12 H4 candles). "
            "Location = the zone's position in the last 60 H1 candles' range. Score 50 + 12 per confluence (3 at "
            "most) + 10 bias with / - 15 against + 8 favourable location / - 8 unfavourable - 10 when the nearest "
            "obstacle is < 1R from the entry. PASS >= 70 (SUPPORT_ENTRY), FAIL < 40 (AVOID), else CAUTION. Fewer "
            "than 48 H1 candles: needs data; no H1: NOT_APPLICABLE.",
    output={"htfBias": "WITH_SETUP | AGAINST_SETUP | UNCLEAR", "location": "DISCOUNT | PREMIUM | EQUILIBRIUM | UNKNOWN",
            "rangePositionPct": "int (BUY terms: low = favourable)", "confluences": "[str]", "obstacles": "[str]",
            "nearestObstacleR": "float", "reason": "str"},
)


def arrays(bars, tf):
    """Open FVGs and unbroken order / propulsion blocks: (side, lo, hi, kind, tf), BUY terms (+1 = the setup's
    side)."""
    out = [(f["side"], *(f["part"] or (f["lo"], f["hi"])), "FVG", tf) for f in fvgs(bars, len(bars))
           if f["status"] in ("unfilled", "partial")]
    return out + [(b["side"], b["lo"], b["hi"], "order block" if b["kind"] == "OB" else "propulsion block", tf)
                  for b in blocks(bars, len(bars)) if b["status"] != "broken"]


def run(ctx):
    t, g, st, m1, h1, h4, d1 = (ctx[k] for k in ("touch", "geo", "setup", "m1", "h1", "h4", "d1"))
    base = dict(htfBias="UNCLEAR", location="UNKNOWN", rangePositionPct=None, confluences=[], obstacles=[],
                nearestObstacleR=None, reason="")
    if not h1:
        return not_applicable(SPEC, "no H1 candles: HTF context unavailable", facts={}, **base)
    d = st["digits"]
    lvl = lambda x: fmt(g.px(x), d)  # noqa: E731
    span = lambda lo, hi: f"{fmt(min(g.px(lo), g.px(hi)), d)}-{fmt(max(g.px(lo), g.px(hi)), d)}"  # noqa: E731
    word = lambda side: "bullish" if side * g.s > 0 else "bearish"  # noqa: E731
    low_w, high_w = ("low", "high") if g.s > 0 else ("high", "low")
    tol = max(0.25 * g.width, 0.1 * atr(h1))
    lo_b, hi_b = g.far - tol, g.near + tol
    tp1 = g.tps[0] if g.tps else None
    visit = m1[since(m1, t["visitStart"]):] if t["touched"] else []
    low = min((b[3] for b in visit), default=None)
    conf, obst, levels, zones = [], [], [], []
    for side, lo, hi, kind, tf in arrays(h1[-120:], "H1") + (arrays(h4[-60:], "H4") if len(h4) >= 5 else []):
        if side > 0 and lo <= hi_b and hi >= lo_b:
            conf.append(f"the zone sits in the {tf} {word(side)} {kind} {span(lo, hi)}")
            zones.append({"lo": min(g.px(lo), g.px(hi)), "hi": max(g.px(lo), g.px(hi)), "tf": tf, "kind": kind})
        elif side < 0 and tp1 is not None and g.near < lo < tp1:
            obst.append((lo, f"{tf} {word(side)} {kind} {span(lo, hi)}"))
    if d1:
        pdl, pdh = d1[-1][3], d1[-1][2]
        if low is not None and low < pdl <= hi_b:
            conf.append(f"the visit swept the previous day {low_w} {lvl(pdl)} (HTF liquidity)")
            levels.append({"price": g.px(pdl), "label": f"previous day {low_w}", "swept": True})
        elif lo_b <= pdl <= hi_b:
            conf.append(f"the previous day {low_w} {lvl(pdl)} is at the zone")
            levels.append({"price": g.px(pdl), "label": f"previous day {low_w}", "swept": False})
        if tp1 is not None and g.near < pdh < tp1:
            obst.append((pdh, f"the previous day {high_w} {lvl(pdh)}"))
    if len(h4) >= 5:
        highs, lows = swings(h4)
        x = next((h4[i][3] for i in reversed(lows[-3:]) if lo_b <= h4[i][3] <= hi_b
                  or (low is not None and low < h4[i][3] <= hi_b)), None)
        if x is not None:
            swept_h4 = bool(low is not None and low < x)
            conf.append(f"H4 swing {low_w} {lvl(x)} " + ("swept by the visit" if swept_h4 else "at the zone"))
            levels.append({"price": g.px(x), "label": f"H4 swing {low_w}", "swept": swept_h4})
        obst += [(h4[i][2], f"H4 swing {high_w} {lvl(h4[i][2])}") for i in highs[-3:]
                 if tp1 is not None and g.near < h4[i][2] < tp1]
    src = h4 if len(h4) >= 12 else h1 if len(h1) >= 24 else None
    bias = {"bull": "WITH_SETUP", "bear": "AGAINST_SETUP"}.get(structure(src)["trend"] if src else "", "UNCLEAR")
    w = h1[-60:]
    lo_r, hi_r = min(b[3] for b in w), max(b[2] for b in w)
    pos = ((g.far + g.near) / 2 - lo_r) / (hi_r - lo_r) if hi_r > lo_r else None
    good, bad = pos is not None and pos <= 0.45, pos is not None and pos >= 0.55
    names = ("DISCOUNT", "PREMIUM") if g.s > 0 else ("PREMIUM", "DISCOUNT")
    location = "UNKNOWN" if pos is None else names[0] if good else names[1] if bad else "EQUILIBRIUM"
    obst.sort()
    near_r = (obst[0][0] - g.entry) / g.risk if obst else None
    score = 50 + 12 * min(len(conf), 3) + {"WITH_SETUP": 10, "AGAINST_SETUP": -15}.get(bias, 0) + 8 * good - 8 * bad \
        - 10 * (near_r is not None and near_r < 1)
    pro, con, flags = list(conf), [], []
    if bias == "WITH_SETUP":
        pro.append("H4 structure points with the setup")
    elif bias == "AGAINST_SETUP":
        con.append("H4 structure points against the setup")
        flags.append("HTF_AGAINST")
    if pos is not None:
        (pro if good else con if bad else pro).append(f"zone at {pos:.0%} of the H1 range: {location.lower()} for a "
                                                      f"{st['direction']}")
    if obst:
        con.append(f"in the way to TP1: {obst[0][1]} ({near_r:.1f}R from the entry)"
                   + (f" and {len(obst) - 1} more" if len(obst) > 1 else ""))
        if near_r < 1:
            flags.append("HTF_OBSTACLE_BEFORE_TP1")
    if not conf:
        flags.append("NO_HTF_CONFLUENCE")
        con.append("no HTF reason found at the zone (no H1 / H4 FVG, block, previous-day or H4 swing level)")
    few = len(h1) < 48
    if few or not h4 or not d1:
        flags.append("HTF_DATA_LIMITED")
    status = "PASS" if score >= 70 else "FAIL" if score < 40 else "CAUTION"
    reason = ("Why here: " + "; ".join(conf)) if conf else "No HTF reason at the zone."
    return report(SPEC, status, score, 45 if few else 75 if len(h1) >= 100 else 60, evidence_for=pro,
                  evidence_against=con, flags=flags, needs_more_data=few,
                  summary=f"{len(conf)} HTF confluence(s), bias {bias.lower().replace('_', ' ')}, {location.lower()}"
                          + (f", obstacle {near_r:.1f}R before TP1" if obst else ""),
                  recommendation={"PASS": "SUPPORT_ENTRY", "CAUTION": "WAIT", "FAIL": "AVOID"}[status],
                  htfBias=bias, location=location, rangePositionPct=None if pos is None else round(100 * pos),
                  confluences=conf, obstacles=[x for _, x in obst], nearestObstacleR=near_r and round(near_r, 2),
                  reason=reason,
                  facts={"htfBias": bias, "location": location, "levels": levels,
                         "sweptLevels": [x["price"] for x in levels if x["swept"]], "zones": zones,
                         "obstacles": [{"price": g.px(lv), "label": txt} for lv, txt in obst]})
