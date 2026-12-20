"""Stop Hunt Hunter: follows a post-invalidation move (or an already-entered trade's recorded SL) for 60 minutes.
A proven reclaim creates a fresh advisory setup (-SH) for the whole line to judge from zero, or the move is declared dead."""
from core import displacement, swings

from ..contract import MIN, NEVER, Spec, body, fmt, hm, lower, report, rng, since, up

SPEC = Spec(
    name="StopHuntAgent", key="hunter",
    role="One process, after an SL / broken zone: hunts a proven reclaim (a new -SH setup) or calls the setup dead.",
    prompt="""You are the Stop Hunt Agent. For an unentered setup, follow-up begins only after its explicit scenario invalidation
closed. For an entered setup, it begins after the recorded trade SL closes. For 60 minutes you watch live candles to see
whether the break was a stop hunt or a real move against the setup. An M5
close back beyond the swept level after the deepest point and after the last close beyond it, together with at least
two more proofs (the sweep candle rejected, M5 displacement back, an M1 structure shift, two M1 closes back), spawns a
new setup that every worker judges from zero. A break deeper than 1R, 6 M5 closes beyond without a reclaim, or the
window ending without enough proof declares the setup dead. You never decide an entry.""",
    inputs=("setup", "geo", "m1", "m5", "hunt", "now"),
    forbidden=NEVER + ("judge pre-entry zone touches", "call a stop hunt without the candles that prove it"),
    scoring="BUY terms. extreme = the deepest point since the hunt began; level = the SL if taken, else the far edge. "
            "Dead: extreme > 1R beyond the level (a real break), 6 M5 closes beyond the level without a reclaim "
            "(accepted), or no reclaim within the window. Trap: an M5 close back beyond the level after the extreme "
            "and after the last M5 close beyond it + 2 of: sweep candle wick >= 50% (or its M5 closed back), M5 "
            "displacement back (>= 1.5 ATR10, body >= 60%), an M1 close beyond the last swing before the extreme, "
            "two M1 closes back. New setup: zone extreme-level, entry the level, SL 0.1R beyond the extreme, same TPs.",
    output={"manipulation": "IN_FAVOUR | NONE", "trapDetected": "bool", "dead": "bool", "deadReason": "str",
            "level": "float", "extreme": "float", "sweepStart": "ms", "reclaimAt": "ms", "proofs": "[str]",
            "newSetup": "{zoneLow, zoneHigh, entry, stopLoss} or None"},
    recommendations=("NO_OPINION",),
)
NONE = dict(manipulation="NONE", trapDetected=False, dead=False, deadReason="", level=None, extreme=None,
            sweepStart=None, reclaimAt=None, proofs=[], newSetup=None)


def run(ctx):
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
    run_beyond = [j for n, j in enumerate(reversed(beyond)) if j == beyond[-1] - n]  # last unbroken run of closes
    base["sweepStart"] = m5[run_beyond[-1]][0] if beyond else bars[k][0]
    new = {"zoneLow": round(min(g.px(low), g.px(level)), d), "zoneHigh": round(max(g.px(low), g.px(level)), d),
           "entry": round(g.px(level), d), "stopLoss": round(g.px(sl), d)}
    return out("PASS", f"stop hunt proven ({len(proofs)} proofs): a new setup for the agents", trapDetected=True,
               manipulation="IN_FAVOUR", reclaimAt=rc[0], proofs=proofs, newSetup=new, **base)
