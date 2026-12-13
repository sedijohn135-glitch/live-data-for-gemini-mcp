"""Agent 17 · LTF Alignment: are M15, M5 and M1 moving with the setup right now (structure and latest closes)?"""
from core import structure

from ..contract import MIN, NEVER, Spec, group, not_applicable, report

SPEC = Spec(
    name="LTFAlignmentAgent", key="ltf",
    role="Checks that the lower timeframes M15, M5 and M1 point with the setup at the same moment (timing).",
    prompt="""You are the LTF Alignment Agent. Your responsibility is timing across the lower timeframes: for M15, M5
and M1 you read the structure (the direction of the last break of a swing) and the net of the latest closes, and you
say for each one whether it moves with the setup, against it, or is mixed. An entry is best timed when the lower
timeframes line up with the setup; all three against it means the market is still moving the other way. You never
decide the entry and you never judge the HTF context.""",
    inputs=("setup", "geo", "touch", "m1", "m5h", "now"),
    forbidden=NEVER + ("judge the HTF context, the liquidity or the RR", "invalidate a setup"),
    scoring="BUY terms, closed candles; M15 built from M5. Per timeframe: WITH = structure trend up and the net of "
            "the last n closes up (n: M15 2, M5 3, M1 5); AGAINST = trend down and net down; else MIXED; fewer than 8 "
            "candles: UNKNOWN. Score 50 + 15 per WITH - 15 per AGAINST. PASS >= 75 (SUPPORT_ENTRY), FAIL <= 35 "
            "(AVOID), else CAUTION. All three AGAINST: LTF_ALL_AGAINST (a major risk for the Final Decision Agent).",
    output={"alignment": "ALIGNED | MOSTLY_WITH | MIXED | MOSTLY_AGAINST | ALL_AGAINST",
            "timeframes": "{M15, M5, M1: WITH | AGAINST | MIXED | UNKNOWN}"},
)


def bias(bars, n):
    if len(bars) < max(n + 1, 8):
        return "UNKNOWN"
    trend, net = structure(bars)["trend"], bars[-1][4] - bars[-1 - n][4]
    return "WITH" if trend == "bull" and net > 0 else "AGAINST" if trend == "bear" and net < 0 else "MIXED"


def run(ctx):
    t, m1, m5, now = ctx["touch"], ctx["m1"], ctx["m5h"], ctx["now"]
    if not t["touched"]:
        return not_applicable(SPEC, "zone not touched yet", alignment="MIXED", timeframes={})
    m15 = [b for b in group(m5, 15) if b[0] + 15 * MIN <= now]
    got = {tf: bias(bars, n) for tf, bars, n in (("M15", m15[-40:], 2), ("M5", m5[-60:], 3), ("M1", m1[-60:], 5))}
    w, a = [k for k, v in got.items() if v == "WITH"], [k for k, v in got.items() if v == "AGAINST"]
    score = 50 + 15 * len(w) - 15 * len(a)
    align = "ALIGNED" if len(w) == 3 else "ALL_AGAINST" if len(a) == 3 else "MOSTLY_WITH" if len(w) > len(a) \
        else "MOSTLY_AGAINST" if len(a) > len(w) else "MIXED"
    status = "PASS" if score >= 75 else "FAIL" if score <= 35 else "CAUTION"
    unknown = [k for k, v in got.items() if v == "UNKNOWN"]
    line = ", ".join(f"{k} {v.lower()}" for k, v in got.items())
    return report(SPEC, status, score, 50 if unknown else 70,
                  evidence_for=[f"{', '.join(w)} moving with the setup"] if w else [],
                  evidence_against=([f"{', '.join(a)} still moving against the setup"] if a else [])
                  + ([f"not enough candles on {', '.join(unknown)}"] if unknown else []),
                  flags=["LTF_ALL_AGAINST"] if len(a) == 3 else [], needs_more_data=bool(unknown),
                  summary=f"{align.lower().replace('_', ' ')}: {line}",
                  recommendation={"PASS": "SUPPORT_ENTRY", "CAUTION": "WAIT", "FAIL": "AVOID"}[status],
                  alignment=align, timeframes=got)
