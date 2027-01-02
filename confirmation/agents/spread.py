"""Agent 9c · Spread: one process, the live spread against its own recent baseline."""
from ..contract import NEVER, Spec, report

SPEC = Spec(
    name="SpreadAgent", key="spread",
    role="One process: the live spread against this process's own baseline (median of the last hours).",
    prompt="""You are the Spread Agent. Your one process is the cost of entering right now: the live spread (Ask -
Bid) against its own recent baseline. An abnormally wide spread means thin liquidity or a broker event, and a manual
entry would pay it on both risk and reward. Without a quote or before the baseline exists you say it was not judged,
you never guess. You do not read news, the session or the candles; you never decide the entry.""",
    inputs=("spread", "spreadBaseline", "bid", "geo"),
    forbidden=NEVER + ("invent a spread or a baseline", "judge the session, the news or the candles"),
    scoring="ratio = spread / baseline. >= 4x -> BLOCK ABNORMAL_SPREAD (a temporary block: WAIT); >= 2.5x -> "
            "WIDE_SPREAD, penalty 20 (CAUTION, WAIT); else PASS. No quote or no baseline yet -> SPREAD_NOT_JUDGED, "
            "no penalty. A wide ratio whose spread is at most 10% of the live distance to the SL (spread "
            "included) costs little: PASS. Confidence 85 when judged, else 80.",
    output={"spreadRatio": "float or null", "penalty": "int: points this part takes off the old single "
            "Session/News/Spread voice"},
    recommendations=("WAIT", "NO_OPINION"),
)

MAX_RISK_SHARE = 0.10  # the same limit as the Risk Agent's SPREAD_EATS_RISK


def run(ctx):
    spread, base = ctx["spread"], ctx["spreadBaseline"]
    if spread is None or not base:
        why = "spread: " + ("no quote" if spread is None else "baseline not ready yet, not judged")
        return report(SPEC, "PASS", 100, 80, evidence_against=[why], flags=["SPREAD_NOT_JUDGED"],
                      summary="spread not judged", spreadRatio=None, penalty=0)
    ratio = spread / base
    bid, g = ctx.get("bid"), ctx.get("geo")
    risk = g.px(bid) - g.sl + spread if bid is not None and g is not None else 0.0
    if ratio >= 2.5 and risk > 0 and spread <= MAX_RISK_SHARE * risk:
        note = f"spread {ratio:.1f}x its baseline but only {spread / risk:.0%} of the risk"
        return report(SPEC, "PASS", 100, 85, evidence_for=[note], summary=note, spreadRatio=round(ratio, 2),
                      penalty=0)
    if ratio >= 4:
        return report(SPEC, "BLOCK", 30, 85, evidence_against=[f"spread {ratio:.1f}x its baseline: abnormal"],
                      flags=["ABNORMAL_SPREAD"], hard_block=True, summary=f"spread x{ratio:.1f}: abnormal",
                      recommendation="WAIT", spreadRatio=round(ratio, 2), penalty=0)
    if ratio >= 2.5:
        return report(SPEC, "CAUTION", 80, 85, evidence_against=[f"spread {ratio:.1f}x its baseline: wide"],
                      flags=["WIDE_SPREAD"], summary=f"spread x{ratio:.1f}: wide", recommendation="WAIT",
                      spreadRatio=round(ratio, 2), penalty=20)
    return report(SPEC, "PASS", 100, 85, evidence_for=[f"spread normal ({ratio:.1f}x baseline)"],
                  summary=f"spread x{ratio:.1f}: normal", spreadRatio=round(ratio, 2), penalty=0)
