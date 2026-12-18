"""Agent 4 · Market Structure: does local structure support the setup's direction (CHoCH, BOS, higher low, failed
break, the H4 trend)?"""
from core import swings
from old import last_swing

from ..contract import MIN, NEVER, Spec, fmt, hm, not_applicable, report, since

SPEC = Spec(
    name="MarketStructureAgent", key="marketStructure",
    role="Evaluates whether local market structure supports the registered setup direction.",
    prompt="""You are the Market Structure Agent. Your responsibility is to evaluate whether local market structure
supports the registered setup direction. You specialize in BOS, CHoCH, HH/HL, LH/LL, failed break, and structural
shift. You do not analyze Telegram formatting. You do not calculate RR. You do not execute trades.
Report structureBias SUPPORTS_SETUP, AGAINST_SETUP, MIXED or UNCLEAR. If structure is clearly against the setup,
return FAIL or BLOCK; the Final Decision Agent makes the final call.""",
    inputs=("setup", "geo", "touch", "m1", "m5", "h4Up"),
    forbidden=NEVER + ("calculate RR", "format messages", "invalidate a setup"),
    scoring="BUY terms, closed candles since the visit. CHoCH = a close beyond the last swing high (2 candles each "
            "side, 30 back) before the extreme of the reaction; a new extreme moves the level and fails an earlier "
            "CHoCH. Base 50; + M1 CHoCH 20, M5 CHoCH 30 (+5 both); + higher low after the extreme (confirmed swing "
            "low) 15; + broken level retested and held 10; + H4 trend with the setup 10, against -10; - failed CHoCH "
            "M1 15 / M5 20; - still making new extremes (last 5 M1) 10; - M5 close through the zone 35. SUPPORTS "
            "(PASS) >= 75 with a CHoCH or higher low; AGAINST (FAIL; BLOCK if the zone broke on M5) below 45 with "
            "local failure (zone broken, failed CHoCH or still making new extremes); MIXED with a CHoCH against the "
            "H4 trend or after a failure; else UNCLEAR (CAUTION). The scale is the Final Decision Agent's: 75+ "
            "supports, 85+ strongly.",
    output={"structureBias": "SUPPORTS_SETUP | AGAINST_SETUP | MIXED | UNCLEAR", "chochLevel": "price or null",
            "h4Trend": "WITH | AGAINST | UNKNOWN"},
)


def choch(bars, start):
    """CHoCH after the extreme of the reaction, BUY terms: k = the extreme, level = the last swing high before it,
    at = the first close beyond it after k (None = not yet), failed = earlier CHoCHs undone by a new extreme."""
    k = level = at = None
    failed = 0
    for n in range(start, len(bars)):
        if k is None or bars[n][3] < bars[k][3]:
            failed += at is not None
            k, level, at = n, last_swing(bars, n + 1), None
        elif at is None and level is not None and bars[n][4] > level:
            at = n
    return {"k": k, "level": level, "at": at, "failed": failed}


def run(ctx):
    t, g, m1, m5 = ctx["touch"], ctx["geo"], ctx["m1"], ctx["m5"]
    if not t["touched"]:
        return not_applicable(SPEC, "zone not touched yet", structureBias="UNCLEAR", chochLevel=None,
                              h4Trend="UNKNOWN", facts={})
    d = ctx["setup"]["digits"]
    s1 = choch(m1, since(m1, t["visitStart"]))
    s5 = choch(m5, since(m5, t["visitStart"] // (5 * MIN) * (5 * MIN)))
    h4 = ctx["h4Up"]
    trend = "UNKNOWN" if h4 is None else "WITH" if h4 == (g.s > 0) else "AGAINST"
    score, ev_for, ev_against, flags = 50, [], [], []
    word = "high" if g.s > 0 else "low"
    for tf, c, pts, fail in (("M1", s1, 20, 15), ("M5", s5, 30, 20)):
        if c["at"] is not None:
            score += pts
            ev_for.append(f"{tf} CHoCH: close {fmt(g.px(m1[c['at']][4] if tf == 'M1' else m5[c['at']][4]), d)} "
                          f"beyond the last swing {word} {fmt(g.px(c['level']), d)}")
        if c["failed"]:
            score -= fail
            ev_against.append(f"{tf} CHoCH failed: a new extreme undid it")
            flags.append("FAILED_CHOCH")
    if s1["at"] is not None and s5["at"] is not None:
        score += 5
    k, hl = s1["k"], None
    if k is not None and len(m1) - k > 4:
        hl = next((k + i for i in swings(m1[k:])[1] if i > 0), None)
        if hl is not None:
            score += 15
            ev_for.append(f"higher {'low' if g.s > 0 else 'high'} {fmt(g.px(m1[hl][3]), d)} {hm(m1[hl][0])} after the "
                          f"extreme {fmt(g.px(m1[k][3]), d)}")
    if s1["at"] is not None and any(b[3] <= s1["level"] for b in m1[s1["at"] + 1:]):
        score += 10
        ev_for.append(f"retest of the broken level {fmt(g.px(s1['level']), d)} held")
    if trend == "WITH":
        score += 10
        ev_for.append("H4 trend with the setup")
    elif trend == "AGAINST":
        score -= 10
        ev_against.append("H4 trend against the setup")
        flags.append("AGAINST_H4_TREND")
    else:
        flags.append("H4_TREND_UNKNOWN")
    making_extremes = k is not None and len(m1) - k <= 5 and s1["at"] is None
    if making_extremes:
        score -= 10
        ev_against.append(f"still making new {'lows' if g.s > 0 else 'highs'} (last {fmt(g.px(m1[k][3]), d)})")
    broke = any(b[4] < g.far for b in m5[since(m5, t["visitStart"] // (5 * MIN) * (5 * MIN)):])
    if broke:
        score -= 35
        ev_against.append("M5 closed through the zone: structure broke against the setup")
        flags.append("ZONE_BROKEN")
    choch_ok = s1["at"] is not None or s5["at"] is not None
    shift = choch_ok or hl is not None
    local_against = s1["failed"] or s5["failed"] or making_extremes
    if broke or (score < 45 and local_against):
        bias = "AGAINST_SETUP"
    elif shift and score >= 75:
        bias = "SUPPORTS_SETUP"
    elif shift and (trend == "AGAINST" or s1["failed"] or s5["failed"]):
        bias = "MIXED"
    else:
        bias = "UNCLEAR"
    status = {"SUPPORTS_SETUP": "PASS", "AGAINST_SETUP": "BLOCK" if broke else "FAIL"}.get(bias, "CAUTION")
    few = len(m1) - since(m1, t["visitStart"]) < 5
    conf = 70 + 10 * (len(m5) > since(m5, t["visitStart"])) + 5 * (trend != "UNKNOWN") - 20 * few
    ch_px = (g.px(s1["level"]) if s1["at"] is not None else g.px(s5["level"]) if s5["at"] is not None
             else None if s1["level"] is None else g.px(s1["level"]))
    ch_t = m1[s1["at"]][0] if s1["at"] is not None else (m5[s5["at"]][0] if s5["at"] is not None else None)
    hl_px, hl_t = (None, None) if hl is None else (g.px(m1[hl][3]), m1[hl][0])
    return report(SPEC, status, score, conf, evidence_for=ev_for, evidence_against=ev_against, flags=flags,
                  hard_block=status == "BLOCK", needs_more_data=few,
                  summary=f"{bias.lower().replace('_', ' ')}; H4 {trend.lower()}",
                  recommendation={"PASS": "SUPPORT_ENTRY", "CAUTION": "WAIT"}.get(status, "AVOID"),
                  structureBias=bias, chochLevel=None if s1["level"] is None else g.px(s1["level"]), h4Trend=trend,
                  facts={"structureBias": bias, "shifted": shift, "shiftTime": ch_t if ch_t is not None else hl_t,
                         "chochConfirmed": choch_ok, "chochLevel": ch_px, "chochTime": ch_t, "higherLow": hl_px,
                         "h4Trend": trend,
                         # the shift per timeframe: real confirmation wants the M5, not an M1 scratch alone
                         "chochM1": s1["at"] is not None, "chochM5": s5["at"] is not None,
                         "chochM1Time": m1[s1["at"]][0] if s1["at"] is not None else None,
                         "chochM5Time": m5[s5["at"]][0] if s5["at"] is not None else None})
