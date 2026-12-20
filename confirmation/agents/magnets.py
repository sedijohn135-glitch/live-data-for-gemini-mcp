"""Agent · Magnets: the map of the levels around the price. Two questions, one process: which levels stand in the way
to the target (the ones a move stalls under), and which levels behind the price a normal pull-back returns to (the
unfilled gap, the swing, the demand block, the zone's edge). With the map the desk can tell a free way in from a way
in that must first eat its own pull-back - the pull-back that used to take the profit back after ENTER NOW."""
from core import atr, blocks, fvgs, swings

from ..contract import NEVER, Spec, fmt, not_applicable, report, since, up

SPEC = Spec(
    name="MagnetsAgent", key="magnets",
    role="One process: maps the magnets around the price and says whether the way to the target is free or the "
         "pull-back must be consumed, held and resumed before an entry is real.",
    prompt="""You are the Magnets Agent. Your one process is the map of the levels around the price, read from closed
candles, in the setup's own direction. A magnet is a place price comes back to or stalls at: an unfilled or partial
fair value gap (its first-touch edge), an unbroken order or propulsion block (its edge), an M1 / M5 swing high or low,
an edge of the zone. Two sides: FORWARD magnets stand between the price and the target - the move must eat them and
they are where it turns; RETURN magnets stand behind the price - they are the levels a normal pull-back goes to, and
they are why an entry at a fresh extreme is often followed by a return to the origin. You answer with the map, the
free-path flag, and the state of the last push and its pull-back: how deep the pull-back came (share of the push),
whether it held (no M5 close through the far edge of the zone, no low beyond the plan's SL) and whether the second leg
has closed beyond it on volume. You never judge the RR, the HTF bias or the entry itself.""",
    inputs=("setup", "geo", "touch", "m1", "m5", "h1", "cfg"),
    forbidden=NEVER + ("invent a level the candles do not show", "judge the RR or the HTF bias",
                       "decide the entry"),
    scoring="BUY terms, closed candles only. TF strength: M1 1, M5 2, H1 3. A level is kept when it is 0.2R-3R from "
            "the price and no other kept level is within 20% of the M5 ATR. FORWARD = above the price (BUY) toward the "
            "target; RETURN = below it. freePath = no forward magnet of strength >= 2 between the price and TP1. The "
            "last push since the visit: peak high - the lowest low before it (a push under 0.5 ATR M1 or 0.1R is no "
            "push: nothing to come back to). The pull-back: the deepest low after the peak; depth = pull-back / push. "
            "consumed = depth >= CONFIRMATION_MIN_RETEST_PCT; held = the low stays beyond the plan's SL and no M5 closed "
            "through the far edge of the zone; resumed = the last closed M1 is up and closes beyond the high of the "
            "pull-back's last two candles on >= CONFIRMATION_MIN_RESUMPTION_VOL x the average M1 volume (when the feed "
            "carries volume). PASS: the way is free, or the pull-back was consumed, held and resumed (SUPPORT_ENTRY). "
            "CAUTION: the map is there and neither holds (WAIT). NOT_APPLICABLE before the zone is touched.",
    output={"magnets": "[{price, kind, tf, strength, r, side}]", "forward": "[magnet]", "returnLevels": "[magnet]",
            "freePath": "bool", "nearestForwardR": "float", "targetR": "float", "consumed": "bool", "held": "bool",
            "resumed": "bool", "retestDepthPct": "int", "resumptionVol": "float", "pullback": "str",
            "profile": "the running CONFIRMATION_PROFILE"},
    recommendations=("SUPPORT_ENTRY", "WAIT", "NO_OPINION"),
)
MIN_R = 0.2         # a level closer than this to the price is the price itself
KEEP_R = 3.0        # further than this it is not around the price any more
FREE_STRENGTH = 2   # only M5 and higher answer the free-path question (M1 noise would never be free)
LOOK = {"M1": 90, "M5": 60, "H1": 40}


def _gap_levels(bars, tf, strength, out):
    """The first-touch edge of every unfilled / partial gap, with its polarity (+1 support / -1 resistance): a bullish
    gap is met from above at its top, a bearish one from below at its bottom."""
    for f in fvgs(bars, len(bars)):
        if f["status"] not in ("unfilled", "partial"):
            continue
        lo, hi = f["part"] or (f["lo"], f["hi"])
        out.append((hi if f["side"] > 0 else lo, "FVG bullish" if f["side"] > 0 else "FVG bearish", tf, strength,
                    1 if f["side"] > 0 else -1))


def _block_levels(bars, tf, strength, out):
    """The edge of every unbroken order / propulsion block with its polarity (demand from its top, supply from its
    bottom)."""
    for b in blocks(bars, len(bars)):
        if b["status"] == "broken":
            continue
        kind = ("demand" if b["side"] > 0 else "supply") + (" OB" if b["kind"] == "OB" else " PB")
        out.append((b["hi"] if b["side"] > 0 else b["lo"], kind, tf, strength, 1 if b["side"] > 0 else -1))


def _swing_levels(bars, tf, strength, out):
    """The last three swing highs (resistance) and lows (support) of the frame."""
    highs, lows = swings(bars)
    out += [(bars[i][2], "swing high", tf, strength, -1) for i in highs[-3:]]
    out += [(bars[i][3], "swing low", tf, strength, 1) for i in lows[-3:]]


def ahead(g, bars, px, risk, floor_r=0.1):
    """The nearest resistance above `px` (BUY terms) from M5 gaps, blocks and swing highs: (level, kind, r) or None.
    The trade health manager reads it: a profit taken at the magnet is not given back by the turn under it."""
    if not bars or risk <= 0 or px is None:
        return None
    out = []
    _gap_levels(bars, "M5", 2, out)
    _block_levels(bars, "M5", 2, out)
    _swing_levels(bars, "M5", 2, out)
    near = [(level, kind) for level, kind, _, _, pol in out
            if pol < 0 and level > px and (level - px) / risk >= floor_r]
    if not near:
        return None
    level, kind = min(near)
    return level, kind, round((level - px) / risk, 2)


def _leg(g, bars, cfg):
    """The last push since the visit and the pull-back after it, BUY terms. -> dict or None (no push yet)."""
    if len(bars) < 6:
        return None
    w, last = bars[:-1], bars[-1]
    peak_i = max(range(len(w)), key=lambda i: w[i][2])
    peak = w[peak_i][2]
    origin = min(b[3] for b in w[:peak_i + 1])
    push = peak - origin
    if push < max(0.5 * atr(bars, 14), 0.1 * g.risk):
        return None  # no push: nothing was left behind, so nothing can come back to it
    seg = w[peak_i + 1:]
    low = min((b[3] for b in seg), default=peak)
    depth = max(0.0, (peak - low) / push)
    held = low > g.sl and not any(b[4] < g.far for b in seg)
    resumed = bool(seg) and up(last) and last[4] > max(b[2] for b in seg[-2:])
    got = [b[5] for b in bars[-20:] if len(b) > 5 and isinstance(b[5], (int, float))]
    vavg = sum(got) / len(got) if len(got) >= 10 and sum(got) > 0 else None
    vol = (last[5] / vavg) if vavg and len(last) > 5 and isinstance(last[5], (int, float)) else None
    return {"depth": depth, "consumed": depth >= cfg.min_retest_pct, "held": held, "resumed": resumed,
            "vol": None if vol is None else round(vol, 2), "peak": peak, "low": low, "push": push,
            "fresh": not seg, "closed": last[4]}


def run(ctx):
    st, g, t, m1, m5, h1, cfg = (ctx["setup"], ctx["geo"], ctx["touch"], ctx["m1"], ctx["m5"], ctx["h1"], ctx["cfg"])
    d = st["digits"]
    px = m1[-1][4] if m1 else g.entry
    target = g.tps[0] if g.tps else None
    risk = g.risk if g.risk > 0 else 0.0
    target_r = round((target - px) / risk, 2) if target is not None and risk > 0 else None
    base = dict(magnets=[], forward=[], returnLevels=[], freePath=False, nearestForwardR=None, targetR=target_r,
                consumed=False, held=False, resumed=False, retestDepthPct=None, resumptionVol=None, pullback="",
                profile=getattr(cfg, "profile", "zone"),
                facts={"freePath": False, "forward": 0, "return": 0, "resumed": False, "consumed": False,
                       "profile": getattr(cfg, "profile", "zone")})
    if not t["touched"]:
        return not_applicable(SPEC, "zone not touched yet", **base)
    if len(m1) < 6 or risk <= 0:
        return report(SPEC, "CAUTION", 55, 40, needs_more_data=True, recommendation="WAIT",
                      evidence_against=["fewer than 6 closed M1 or no plan R: no magnet map can be read yet"],
                      summary="measuring the magnets", **base)
    found = []
    _gap_levels(m1[-LOOK["M1"]:], "M1", 1, found)
    _swing_levels(m1[-LOOK["M1"]:], "M1", 1, found)
    _gap_levels(m5[-LOOK["M5"]:], "M5", 2, found)
    _block_levels(m5[-LOOK["M5"]:], "M5", 2, found)
    _swing_levels(m5[-LOOK["M5"]:], "M5", 2, found)
    _gap_levels(h1[-LOOK["H1"]:], "H1", 3, found)
    _block_levels(h1[-LOOK["H1"]:], "H1", 3, found)
    found += [(g.near, "zona", "M5", 2, 1), (g.far, "zona", "M5", 2, 1)]
    a5 = atr(m5) if len(m5) >= 10 else 0.0
    same = max(0.2 * a5, 0.02 * risk)
    fwd, ret, kept = [], [], []
    for level, kind, tf, strength, pol in found:
        if level is None or any(abs(level - x) < same for x in kept):
            continue
        r = (level - px) / risk
        if abs(r) < MIN_R or abs(r) > KEEP_R:
            continue
        if (pol > 0) == (r > 0):
            continue  # a support above the price (or a resistance below it) is not a magnet any more
        kept.append(level)
        item = {"price": g.px(level), "kind": kind, "tf": tf, "strength": strength, "r": round(abs(r), 2),
                "side": "forward" if r > 0 else "return"}
        (fwd if r > 0 else ret).append(item)
    fwd.sort(key=lambda x: x["r"])
    ret.sort(key=lambda x: x["r"])
    obst = [x for x in fwd if target_r is None or target_r <= 0 or x["r"] <= target_r]
    free = not any(x["strength"] >= FREE_STRENGTH for x in obst)
    near_f = min((x["r"] for x in obst), default=None)
    start = since(m1, t["visitStart"])
    w = m1[start:] if len(m1[start:]) >= 8 else m1[-60:]
    leg = _leg(g, w, cfg)
    consumed = bool(leg and leg["consumed"])
    held = bool(leg and leg["held"])
    vol_ok = bool(leg and (leg["vol"] is None or leg["vol"] >= cfg.min_resumption_vol))
    resumed = bool(leg and leg["resumed"] and vol_ok)
    depth_pct = None if not leg else round(100 * leg["depth"])
    if leg is None:
        pull = "price is still at the extreme of the last push: no pull-back to consume yet"
    elif not leg["consumed"]:
        pull = (f"the pull-back gave back only {depth_pct}% of the push: the pull-back is not consumed yet "
                f"(need {cfg.min_retest_pct:.0%})")
    elif not leg["held"]:
        pull = f"the pull-back gave back {depth_pct}% of the push and lost the zone: the setup is over"
    elif not resumed:
        pull = (f"the pull-back gave back {depth_pct}% of the push and held: waiting for the second leg (an M1 close "
                f"beyond the high of the pull-back's last two candles"
                + (f" on >= {cfg.min_resumption_vol:.1f}x volume" if not vol_ok else " on volume") + ")")
    else:
        pull = (f"the pull-back gave back {depth_pct}% of the push and held, then the M1 closed beyond it"
                + (f" on {leg['vol']:.1f}x the average volume" if leg["vol"] is not None else ""))
    out = dict(base, magnets=(fwd + ret)[:8], forward=fwd[:4], returnLevels=ret[:4], freePath=free,
               nearestForwardR=near_f, consumed=consumed, held=held, resumed=resumed, retestDepthPct=depth_pct,
               resumptionVol=None if not leg else leg["vol"], pullback=pull,
               facts={"freePath": free, "forward": len(fwd), "return": len(ret), "resumed": resumed,
                      "consumed": consumed, "held": held, "depthPct": depth_pct,
                      "resumptionVol": None if not leg else leg["vol"],
                      "nearestForwardR": near_f, "targetR": target_r,
                      "levels": [{"kind": x["kind"], "tf": x["tf"], "r": x["r"], "side": x["side"]}
                                 for x in (fwd + ret)[:8]]})
    pro, con = [], []
    lvl = lambda x: f"{fmt(x['price'], d)} ({x['kind']} {x['tf']}, {x['r']:.2f}R)"  # noqa: E731
    if free:
        pro.append("the way to TP1 is free: no M5+ magnet in it")
    elif obst:
        con.append(f"{len(obst)} magnet(s) before TP1: " + "; ".join(lvl(x) for x in obst[:3]))
    if ret:
        pro.append("a normal pull-back returns to " + "; ".join(lvl(x) for x in ret[:2]))
    if consumed:
        pro.append(f"the pull-back took {depth_pct}% of the push")
    if not held and leg is not None:
        con.append("the pull-back went beyond the plan's SL or an M5 closed through the zone")
    if resumed:
        pro.append("the second leg closed beyond the pull-back"
                   + (f" on {leg['vol']:.1f}x the average volume" if leg["vol"] is not None else ""))
    ok = free or (consumed and held and resumed)
    status = "PASS" if ok else "CAUTION"
    summary = ("the way to the target is free" if free else
               f"{len(obst)} magnet(s) before the target, nearest {near_f:.2f}R") + f"; {pull}"
    return report(SPEC, status, 75 if free else 70 if ok else 55, 75 if m5 else 50,
                  evidence_for=pro, evidence_against=con, needs_more_data=not m5,
                  flags=[] if (free or ok) else ["MAGNETS_IN_THE_WAY"], summary=summary,
                  recommendation="SUPPORT_ENTRY" if ok else "WAIT", **out)
