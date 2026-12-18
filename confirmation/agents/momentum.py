"""Agent 6 · Momentum & Volatility: real impulse vs chop, drift, a dangerous spike or unstable volatility after the
touch."""
from core import atr

from ..contract import NEVER, Spec, body, fmt, hm, not_applicable, report, rng, since, up

SPEC = Spec(
    name="MomentumVolatilityAgent", key="momentum",
    role="One process: evaluates movement after the touch (real impulse vs chop, drift or an extreme spike).",
    prompt="""You are the Momentum and Volatility Agent. Your responsibility is to evaluate movement quality after zone
touch. You distinguish real impulse from noisy chop, weak drift, dangerous spike, and unstable volatility. You do not
confirm final entry alone.
Report momentumBias and volatilityRisk. Extreme spike or volatility means CAUTION, or BLOCK when it runs against the
setup.""",
    inputs=("setup", "geo", "touch", "m1"),
    forbidden=NEVER + ("judge structure, liquidity or RR", "invalidate a setup"),
    scoring="BUY terms, closed M1. Baseline = ATR30 before the visit. Last 5 candles: net move and efficiency "
            "(|net| / sum of ranges) of the reaction, after the touch candle. Base 60; WITH (net >= 0.5 ATR, "
            "efficiency >= 0.3) +20, AGAINST -25 (unless price broke out >= 1.5 ATR from the visit extreme and holds "
            "outside the zone with >= 50% of that move on low/normal volatility without expanding opposite bodies -> "
            "NEUTRAL pullback), CHOP (efficiency < 0.2) -15; bodies of the last 3 >= 1.5x the 10 before: +10 with / "
            "-10 against; efficiency >= 0.5 with +5; the v6 +0.5R momentum trigger closed after the touch +10; "
            "arrival by an impulsive full-body candle into the zone (momentum piercing) -15 while price is still in "
            "the zone. Volatility = ATR5 / baseline: LOW < 0.5 -10, HIGH >= 2 -10, EXTREME >= 3 or a candle >= 6x "
            "baseline: BLOCK against the setup, else CAUTION -20 (do not chase). PASS >= 75 (SUPPORT_ENTRY), CAUTION "
            ">= 55, FAIL below (AVOID); under 3 candles since the touch: measuring; under 5: never FAIL (the arrival "
            "is not the reaction). The scale is the Final Decision Agent's: 75+ supports, 85+ strongly.",
    output={"momentumBias": "WITH_SETUP | AGAINST_SETUP | CHOP | NEUTRAL",
            "volatilityRisk": "LOW | NORMAL | HIGH | EXTREME", "volRatio": "float", "efficiency": "float"},
)


def run(ctx):
    t, g, m1 = ctx["touch"], ctx["geo"], ctx["m1"]
    if not t["touched"]:
        return not_applicable(SPEC, "zone not touched yet", momentumBias="NEUTRAL", volatilityRisk="NORMAL",
                              volRatio=None, efficiency=None)
    d = ctx["setup"]["digits"]
    k0 = since(m1, t["visitStart"])
    post = m1[k0:]
    base = atr(m1, 30, k0) if k0 >= 10 else atr(m1)
    react = post[1:]  # after the touch candle: the arrival is not the reaction
    if len(react) < 2 or not base:
        return report(SPEC, "CAUTION", 60, 40, needs_more_data=True, recommendation="WAIT",
                      evidence_against=["too few closed candles since the touch to measure momentum"],
                      summary="measuring", momentumBias="NEUTRAL", volatilityRisk="NORMAL", volRatio=None,
                      efficiency=None)
    last = react[-5:]
    net = last[-1][4] - last[0][1]
    eff = abs(net) / (sum(rng(b) for b in last) or 1)
    prior = m1[max(0, len(m1) - 13):len(m1) - 3]
    expanding = bool(len(post) >= 3 and prior
                     and sum(body(b) for b in m1[-3:]) / 3 >= 1.5 * sum(body(b) for b in prior) / len(prior))
    with_ = sum(b[4] - b[1] for b in m1[-3:]) > 0 if expanding else False
    ratio = atr(m1, 5) / base
    spike = rng(m1[-1]) / base
    vol = "EXTREME" if ratio >= 3 or spike >= 6 else "HIGH" if ratio >= 2 else "LOW" if ratio < 0.5 else "NORMAL"
    k_low = min(range(len(post)), key=lambda i: post[i][3])
    low, peak = post[k_low][3], max(b[2] for b in post[k_low:])
    pullback = (net <= -0.5 * base and eff >= 0.3 and m1[-1][4] > g.near and peak - low >= 1.5 * base
                and m1[-1][4] - low >= 0.5 * (peak - low) and not (expanding and not with_)
                and vol in ("LOW", "NORMAL"))
    bias = ("WITH_SETUP" if net >= 0.5 * base and eff >= 0.3 else "NEUTRAL" if pullback
            else "AGAINST_SETUP" if net <= -0.5 * base and eff >= 0.3 else "CHOP" if eff < 0.2 else "NEUTRAL")
    score, ev_for, ev_against, flags = 60, [], [], []
    move = f"{net / base:+.1f} ATR over the last {len(last)} M1, efficiency {eff:.2f}"
    if bias == "WITH_SETUP":
        score += 20 + 5 * (eff >= 0.5)
        ev_for.append(f"impulse with the setup: {move}")
    elif pullback:
        ev_for.append(f"controlled pullback holding above the zone: {move}")
    elif bias == "AGAINST_SETUP":
        score -= 25
        ev_against.append(f"momentum against the setup: {move}")
        flags.append("MOMENTUM_AGAINST")
    elif bias == "CHOP":
        score -= 15
        ev_against.append(f"chop: {move}")
        flags.append("CHOP")
    if expanding:
        score += 10 if with_ else -10
        (ev_for if with_ else ev_against).append(
            f"candle bodies expanding {'with' if with_ else 'against'} the setup")
    if g.trigger is not None:
        hit = next((b for b in post if b[4] >= g.trigger), None)
        if hit:
            score += 10
            ev_for.append(f"v6 momentum trigger {fmt(g.px(g.trigger), d)} closed {hm(hit[0])} (+0.5R beyond the zone)")
    arrival = m1[k0]
    if not up(arrival) and body(arrival) >= 0.7 * rng(arrival) and rng(arrival) >= 2 * base and arrival[4] <= g.near \
            and m1[-1][4] <= g.near:  # answered once price closes back out of the zone
        score -= 15
        ev_against.append(f"price pierced into the zone with an impulsive full-body candle {hm(arrival[0])}")
        flags.append("ARRIVAL_PIERCING")
    block = False
    if vol == "EXTREME":
        flags.append("EXTREME_VOLATILITY")
        if not up(m1[-1]) or bias == "AGAINST_SETUP":
            block = True
            ev_against.append(f"extreme volatility against the setup (ATR x{ratio:.1f}, last candle {spike:.1f}x)")
        else:
            score -= 20
            ev_against.append(f"spike with the setup (ATR x{ratio:.1f}): do not chase")
    elif vol in ("HIGH", "LOW"):
        score -= 10
        ev_against.append(f"volatility {vol.lower()} (ATR x{ratio:.2f} of the baseline)")
        flags.append(f"VOLATILITY_{vol}")
    few = len(post) < 5  # the first candles are the arrival itself: no FAIL on them, only after 5
    status = "BLOCK" if block else "PASS" if score >= 75 else "CAUTION" if score >= 55 or few else "FAIL"
    return report(SPEC, status, score, 40 if few else 70, evidence_for=ev_for, evidence_against=ev_against,
                  flags=flags, hard_block=block, needs_more_data=few,
                  summary=f"{bias.lower().replace('_', ' ')}, volatility {vol.lower()}",
                  recommendation={"PASS": "SUPPORT_ENTRY", "CAUTION": "WAIT"}.get(status, "AVOID"),
                  momentumBias=bias, volatilityRisk=vol, volRatio=round(ratio, 2), efficiency=round(eff, 2),
                  facts={"momentumBias": bias, "regime": vol, "volatilityRisk": vol, "volRatio": round(ratio, 2),
                         "spikeRatio": round(spike, 2), "spike": vol == "EXTREME" or spike >= 3.0,
                         "pullback": bool(pullback), "efficiency": round(eff, 2)})
