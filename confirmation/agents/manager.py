"""Agent 22 · Trade Health Manager: after ENTER NOW, the health of the trade on every closed candle: healthy
progress toward the target, or the signs that a winning trade is turning (structure break, displacement against,
profit given back, rejection before the TP, momentum stalled, back into the zone). It advises; the human decides."""
from core import displacement, swings

from ..contract import MIN, NEVER, Spec, body, fmt, hm, report, rng, up, upper
from .magnets import ahead

SPEC = Spec(
    name="TradeHealthManagerAgent", key="manager",
    role="Follows the trade after ENTER NOW and judges its health with proof: HEALTHY, CAUTION or DANGER, with the "
         "advice for the human (hold, protect the profit, consider closing). Never touches a position.",
    prompt="""You are the Trade Health Manager Agent. After an ENTER NOW your responsibility is the trade's health on
live data, candle by candle: is price travelling healthily toward the next target (new highs, higher lows held,
closes with the trade), or are there proofs that it is turning: an M5 close beyond the last higher low (structure
break), an M5 displacement candle against, a profit that was +1R or more given back, a rejection wick right before the
TP, no new extreme for 45 minutes, an M5 close back into the zone or through it. You say HEALTHY, CAUTION or DANGER
with the proofs and a plain advice. You never close, modify or open a position: the human decides in MT5.""",
    inputs=("setup", "geo", "trade", "m1", "m5", "bid", "ask", "now"),
    forbidden=NEVER + ("judge a new entry", "tell the human the trade is safe"),
    scoring="BUY terms, closed candles after the entry; R from the entry price; the best price since the entry. "
            "DANGER: STRUCTURE_BREAK (an M5 close below the last M5 swing low formed after the entry), "
            "DISPLACEMENT_AGAINST (one of the last 3 M5: opposite, body >= 60%, range >= 2 ATR10), PROFIT_FADING (best "
            ">= +1R, now <= 25% of it), ZONE_LOST (an M5 close through the zone's far edge). CAUTION: PROFIT_GIVEBACK "
            "(best >= +0.8R, now <= 50% of it), AT_MAGNET (best >= +0.4R and the price at an M5 gap / block / swing "
            "within 0.35R: where the turn starts), REJECTED_BEFORE_TP (the best high within 0.25R of the next TP, its "
            "M5 wick against >= 50%, 2 lower M5 closes since), MOMENTUM_STALLED (9+ M5 without a new best), "
            "BACK_IN_ZONE (best >= +0.5R, an M5 close back inside the zone). Health = DANGER (a DANGER signal "
            "before TP1: the trade can still turn negative) / CAUTION (any other signal; after TP1 the SL is at "
            "break-even) / HEALTHY (PASS 85, CAUTION 55, FAIL 25).",
    output={"health": "HEALTHY | CAUTION | DANGER", "rNow": "float", "bestR": "float", "progressPct": "int",
            "nextTarget": "str", "signals": "[[flag, proof]]", "healthy": "[str]", "advice": "str"},
    recommendations=("NO_OPINION",),
)
DANGER = ("STRUCTURE_BREAK", "DISPLACEMENT_AGAINST", "PROFIT_FADING", "ZONE_LOST")


def run(ctx):
    g, tr, raw_m5, st = ctx["geo"], ctx["trade"], ctx["m5"], ctx["setup"]
    d, s = st["digits"], g.s
    # Mirror OHLC into BUY terms once; structure, candle direction and zone checks then share one consistent scale.
    m5 = [(b[0], b[1] * s, (b[2] if s > 0 else b[3]) * s, (b[3] if s > 0 else b[2]) * s,
           b[4] * s, *b[5:]) for b in raw_m5]
    px = lambda x: fmt(g.px(x), d)  # noqa: E731
    e, stop, hit = tr["entry"]["px"] * s, tr["stop"] * s, tr["hit"]
    risk = abs(tr["entry"]["px"] - tr["entry"]["sl"])
    exit_px = g.px(ctx["bid"] if s > 0 or not ctx["ask"] else ctx["ask"]) if ctx["bid"] is not None else None
    best = tr["best"] * s
    post = [b for b in m5 if b[0] + 5 * MIN > tr["entry"]["t"]]
    now_px = exit_px if exit_px is not None else (post[-1][4] if post else e)
    r_now, best_r = (now_px - e) / risk, (best - e) / risk
    tps = [x * s for x in tr["tps"]]
    nxt = tps[hit] if hit < len(tps) else None
    leg0 = e if hit == 0 else tps[hit - 1]
    progress = round(100 * (best - leg0) / (nxt - leg0)) if nxt is not None and nxt > leg0 else 100
    sig, ok = [], []
    if len(post) >= 5:
        _, lows = swings(post)
        swing_name, break_word = ("higher low", "below") if s > 0 else ("lower high", "above")
        if lows:
            pivot = post[lows[-1]]
            level = pivot[3]
            broken = next((b for b in post[lows[-1] + 3:] if b[4] < level), None)
            if broken:
                sig.append(("STRUCTURE_BREAK", f"M5 {hm(broken[0])} closed {break_word} {px(level)} "
                                               f"(the last {swing_name}; structure turned against the trade)"))
            else:
                ok.append(f"{swing_name} {px(level)} holds")
    j0 = len(m5) - len(post)
    for j in range(max(j0, len(m5) - 3, 10), len(m5)):
        b = m5[j]
        if not up(b) and body(b) >= 0.6 * rng(b) and displacement(m5, j) >= 2:
            sig.append(("DISPLACEMENT_AGAINST", f"M5 {hm(b[0])} displacement against the trade "
                                                f"({displacement(m5, j):.1f}x ATR, close {px(b[4])})"))
            break
    if best_r >= 1 and r_now <= 0.25 * best_r:
        sig.append(("PROFIT_FADING", f"the trade was +{best_r:.1f}R and is now {r_now:+.1f}R: the profit is fading"))
    elif best_r >= 0.8 and r_now <= 0.5 * best_r:
        sig.append(("PROFIT_GIVEBACK", f"+{best_r:.1f}R at best, {r_now:+.1f}R now: half of the profit given back"))
    if any(b[4] < g.far for b in post):
        b = next(b for b in post if b[4] < g.far)
        sig.append(("ZONE_LOST", f"M5 {hm(b[0])} closed {px(b[4])} through the zone ({px(g.far)}): the setup is "
                                 "failing"))
    elif best_r >= 0.5 and post and post[-1][4] <= g.near:
        sig.append(("BACK_IN_ZONE", f"M5 {hm(post[-1][0])} closed {px(post[-1][4])} back inside the zone"))
    if post and nxt is not None:
        k = max(range(len(post)), key=lambda i: post[i][2])
        top = post[k]
        if nxt - top[2] <= 0.25 * risk and rng(top) and upper(top) >= 0.5 * rng(top) \
                and sum(b[4] < top[4] for b in post[k + 1:]) >= 2:
            sig.append(("REJECTED_BEFORE_TP", f"M5 {hm(top[0])} reached {px(top[2])}, {(nxt - top[2]) / risk:.2f}R "
                                              f"from TP{hit + 1}, and was rejected (wick {upper(top) / rng(top):.0%})"))
        if len(post) - k - 1 >= 9:
            sig.append(("MOMENTUM_STALLED", f"no new {'high' if s > 0 else 'low'} for {len(post) - k - 1} M5 candles "
                                            f"since {px(top[2])}"))
        elif len(post) - k - 1 <= 2:
            ok.append(f"new {'high' if s > 0 else 'low'} {px(top[2])} in the last 3 M5")
    # The magnet: the M5 level that stopped the last move. A profit taken here is not given back by the turn under it.
    if best_r >= 0.4:
        m = ahead(g, m5, now_px, risk, 0.05)
        if m and m[2] <= 0.35:
            sig.append(("AT_MAGNET", f"the price is at the M5 {m[1]} {px(m[0])} ({m[2]:.2f}R ahead): the level that "
                                     "stopped the last move - the turn starts here"))
    if len(post) >= 4 and sum(b[4] > b[1] for b in post[-4:]) >= 3:
        ok.append("3 of the last 4 M5 closed with the trade")
    # DANGER only while the trade can still lose: after TP1 the SL is at break-even, a warning is a CAUTION
    health = "DANGER" if hit == 0 and any(f in DANGER for f, _ in sig) else "CAUTION" if sig else "HEALTHY"
    tp_txt = f"TP{hit + 1} {px(nxt)}" if nxt is not None else "the last TP"
    if health == "DANGER":
        advice = (f"consider closing with the profit or moving the SL to break-even ({px(e)})" if hit == 0 and
                  r_now > 0.3 else f"the setup is weakening; the SL stays {px(stop)}: hold to the SL or exit early, "
                  "your call" if hit == 0 else f"consider protecting the rest (SL {px(stop)} or close a part)")
    elif health == "CAUTION" and "AT_MAGNET" in [f for f, _ in sig]:
        advice = (f"take a part here and move the SL to break-even ({px(e)}): the profit at this level is what the "
                  f"market gives back before the target (SL {px(stop)}, {tp_txt})")
    elif health == "CAUTION":
        advice = f"watch closely, do not add to the position; the plan stays SL {px(stop)}, {tp_txt}"
    else:
        advice = f"the trade is healthy; the plan stays SL {px(stop)}, {tp_txt}"
    return report(SPEC, {"HEALTHY": "PASS", "CAUTION": "CAUTION", "DANGER": "FAIL"}[health],
                  {"HEALTHY": 85, "CAUTION": 55, "DANGER": 25}[health], 75 if len(post) >= 3 else 50,
                  evidence_for=ok, evidence_against=[x for _, x in sig], flags=[f for f, _ in sig],
                  needs_more_data=len(post) < 3,
                  summary=f"{health}: {r_now:+.2f}R now, best +{max(best_r, 0):.2f}R, {progress}% to {tp_txt}",
                  recommendation="NO_OPINION", health=health, rNow=round(r_now, 2), bestR=round(best_r, 2),
                  progressPct=progress, nextTarget=tp_txt, signals=[list(x) for x in sig], healthy=ok, advice=advice)
