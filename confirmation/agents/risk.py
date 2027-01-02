"""Agent 7 · Risk & RR: is an entry from the current price still a good trade (location, SL distance, remaining RR,
late entry, invalidation proximity, spread)?"""
from core import atr
from old import CHASE_R

from ..contract import NEVER, Spec, fmt, not_applicable, report

SPEC = Spec(
    name="RiskRewardAgent", key="riskReward",
    role="Evaluates trade quality from the current price: entry location, SL distance, remaining RR, late-entry "
         "risk.",
    prompt="""You are the Risk and Reward Agent. Your responsibility is to evaluate trade quality from entry location,
SL distance, TP distance, remaining RR, late entry risk, and invalidation proximity. You do not judge candle patterns.
You do not decide final entry alone.
Report rrEstimate, entryQuality, lateEntryRisk, score, confidence, flags and a recommendation. If the RR no longer
makes sense, recommend AVOID or WAIT. Levels are Bid prices: a BUY enters at the Ask, a SELL's SL / TP trigger on the
Ask, so the spread is counted on both risk and reward.""",
    inputs=("setup", "geo", "touch", "bid", "ask", "m1", "m5"),
    forbidden=NEVER + ("judge candle patterns or structure", "invalidate a setup"),
    scoring="From the live price: risk = |Bid - SL| + spread, reward = |TP - Bid| - spread. 100 minus: late entry "
            "(distance beyond the near edge in plan R) MEDIUM > 0.25R 15, HIGH > 0.6R 35, EXTREME > 1R -> at most "
            "15; RR to the last TP < 2 15, < 1.5 35, < 1 -> at most 20; no TP 20; TP1 < 0.5R 5; SL < 1 ATR M5 15, "
            "> 8 ATR M5 5; spread > 10% of the risk 15; within 0.25R of the invalidation 10; price at / beyond the "
            "SL -> 0. PASS >= 70 (SUPPORT_ENTRY), CAUTION >= 50 (WAIT), FAIL below (AVOID).",
    output={"rrEstimate": "{tp1, last}", "entryQuality": "GOOD | FAIR | POOR", "lateEntryRisk": "LOW | MEDIUM | "
            "HIGH | EXTREME", "lateOnClose": "the same from the last closed M1", "distanceR": "float",
            "riskPoints": "float", "entryPrice": "Ask (BUY) / Bid (SELL)",
            "chaseLimit": "price beyond which not to enter",
            "maxEntry": "worst price that still gives MIN_TP1_R to TP1 (BUY: highest Ask; SELL: lowest Bid)"},
)

MIN_TP1_R = 1.2  # shown in the messages only, it is not a gate


def late(r):
    return "LOW" if r <= 0.25 else "MEDIUM" if r <= 0.6 else "HIGH" if r <= 1.0 else "EXTREME"


def run(ctx):
    t, g, bid, ask = ctx["touch"], ctx["geo"], ctx["bid"], ctx["ask"]
    if not t["touched"]:
        return not_applicable(SPEC, "zone not touched yet", rrEstimate=None, entryQuality=None, lateEntryRisk=None,
                              lateOnClose=None, distanceR=None, riskPoints=None, entryPrice=None, chaseLimit=None, maxEntry=None)
    d, m1, m5 = ctx["setup"]["digits"], ctx["m1"], ctx["m5"]
    if bid is None:
        return report(SPEC, "CAUTION", 50, 30, needs_more_data=True, recommendation="WAIT", summary="no live quote",
                      evidence_against=["no live Bid: RR cannot be measured"], rrEstimate=None, entryQuality=None,
                      lateEntryRisk=None, lateOnClose=None, distanceR=None, riskPoints=None, entryPrice=None,
                      chaseLimit=None, maxEntry=None)
    spread = ask - bid if ask else 0.0
    p = g.px(bid)
    risk = p - g.sl + spread
    entry = p + spread if g.s > 0 else p  # BUY terms: a BUY pays the Ask
    if risk <= 0 or p <= g.sl:
        return report(SPEC, "FAIL", 0, 95, flags=["PRICE_AT_OR_BEYOND_SL"], recommendation="AVOID",
                      evidence_against=[f"price {fmt(bid, d)} is at or beyond the SL {fmt(g.px(g.sl), d)}"],
                      summary="no trade: price at the SL", rrEstimate=None, entryQuality="POOR", lateEntryRisk=None,
                      lateOnClose=None, distanceR=None, riskPoints=round(risk, d), entryPrice=g.px(entry),
                      chaseLimit=None, maxEntry=None)
    rr = [(tp - p - spread) / risk for tp in g.tps]
    top = (g.tps[0] + MIN_TP1_R * g.sl) / (1 + MIN_TP1_R) if g.tps else None  # BUY terms, the price paid
    max_entry = None if top is None else round(g.px(top) + (0.0 if g.s > 0 else spread), d)
    dist = max(0.0, p - g.near) / g.risk
    dist_close = max(0.0, m1[-1][4] - g.near) / g.risk if m1 else dist
    score, ev_for, ev_against, flags = 100, [], [], []
    lv = late(dist)
    if lv == "EXTREME":
        score = min(score, 15)
        ev_against.append(f"price is {dist:.2f}R beyond the zone: the move left")
        flags.append("PRICE_TOO_FAR_FROM_ZONE")
    elif lv != "LOW":
        score -= 15 if lv == "MEDIUM" else 35
        ev_against.append(f"late entry: {dist:.2f}R beyond the zone ({lv.lower()})")
        flags.append(f"LATE_ENTRY_{lv}")
    else:
        ev_for.append("entry at the zone" if dist == 0 else f"entry close to the zone ({dist:.2f}R)")
    if not rr:
        score -= 20
        ev_against.append("no take profit: RR unknown")
        flags.append("RR_UNKNOWN")
    else:
        text = f"RR to TP{len(rr)} 1:{rr[-1]:.2f}, TP1 1:{rr[0]:.2f}"
        if rr[-1] < 1:
            score = min(score, 20)
            flags.append("RR_BELOW_1")
        elif rr[-1] < 1.5:
            score -= 35
            flags.append("RR_LOW")
        elif rr[-1] < 2:
            score -= 15
            flags.append("RR_BELOW_2")
        (ev_for if rr[-1] >= 2 else ev_against).append(text)
        if rr[0] < 0.5:
            score -= 5
            flags.append("TP1_CLOSE")
    a5 = atr(m5) if m5 else 0
    if a5 and risk < a5:
        score -= 15
        ev_against.append(f"SL {fmt(risk, d)} away is inside one M5 ATR ({fmt(a5, d)}): noise can stop it")
        flags.append("SL_INSIDE_NOISE")
    elif a5 and risk > 8 * a5:
        score -= 5
        flags.append("SL_VERY_WIDE")
    if spread > 0.1 * risk:
        score -= 15
        ev_against.append(f"spread {fmt(spread, d)} is over 10% of the risk")
        flags.append("SPREAD_EATS_RISK")
    if (p - g.inv) / g.risk < 0.25:
        score -= 10
        ev_against.append(f"price within 0.25R of the invalidation {fmt(g.px(g.inv), d)}")
        flags.append("NEAR_INVALIDATION")
    status = "PASS" if score >= 70 else "CAUTION" if score >= 50 else "FAIL"
    quality = ("GOOD" if lv == "LOW" and rr and rr[-1] >= 2
               else "FAIR" if lv in ("LOW", "MEDIUM") and rr and rr[-1] >= 1.5 else "POOR")
    return report(SPEC, status, score, 95 if ask else 80, evidence_for=ev_for, evidence_against=ev_against,
                  flags=flags, needs_more_data=not ask,
                  summary=f"{quality.lower()} entry, {lv.lower()} late risk" + (f", RR to TP{len(rr)} 1:{rr[-1]:.1f}, TP1 1:{rr[0]:.2f}" if rr else ""),
                  recommendation={"PASS": "SUPPORT_ENTRY", "CAUTION": "WAIT"}[status] if status != "FAIL" else "AVOID",
                  rrEstimate={"tp1": round(rr[0], 2), "last": round(rr[-1], 2)} if rr else None, entryQuality=quality,
                  lateEntryRisk=lv, lateOnClose=late(dist_close), distanceR=round(dist, 2), riskPoints=round(risk, d),
                  entryPrice=g.px(entry), chaseLimit=round(g.px(entry + CHASE_R * risk), d), maxEntry=max_entry)
