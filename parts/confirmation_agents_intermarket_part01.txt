"""Agent · Intermarket (SMT): during the zone visit, did the setup symbol make a new extreme that a twin market did not
(the SMT divergence)?"""
from ..contract import MIN, NEVER, Spec, not_applicable, report

REF = 60 * MIN  # the reference window: the hour before the zone visit

SPEC = Spec(
    name="IntermarketAgent", key="intermarket",
    role="Compares the setup symbol with its twin markets (gold: silver and EURUSD; BTC: ETH) for an SMT divergence.",
    prompt="""You are the Intermarket Agent. Your responsibility is the SMT divergence: during the zone visit the setup
symbol takes out the extreme of the hour before (the low for a BUY, the high for a SELL) and a twin market does not.
Then the run into the zone grabbed liquidity on one market only: a proof in favour of the setup. When every twin made
the same new extreme there is no divergence and no opinion. Without the twins' candles you say you need data. You
never decide the entry, never block a setup and never judge the zone, the structure or the RR.""",
    inputs=("touch", "m1", "partners"),
    forbidden=NEVER + ("block or invalidate a setup", "judge the zone, the structure or the RR"),
    scoring="BUY terms, closed M1; the twins' candles are mirrored like the setup's. Reference: the lowest low of the "
            "hour before the visit; visit: from its start to the last closed candle. The symbol's visit low below its "
            "reference and a twin's visit low at or above its own: SMT with that twin, PASS 80 (SUPPORT_ENTRY). No new "
            "extreme, or every twin made it too: CAUTION 50 (NO_OPINION). No twin candles in both windows: "
            "NOT_APPLICABLE with needsMoreData. Never against the setup: no divergence is the normal case.",
    output={"smt": "IN_FAVOUR | NONE | NO_DATA", "divergences": "[the twins that did not make the new extreme]"},
    recommendations=("SUPPORT_ENTRY", "NO_OPINION"),
)


def low(bars, start, end):
    got = [b[3] for b in bars if start <= b[0] < end]
    return min(got) if got else None


def run(ctx):
    t, m1, partners = ctx["touch"], ctx["m1"], ctx["partners"] or {}
    if not t["touched"]:
        return not_applicable(SPEC, "zone not touched yet", smt="NONE", divergences=[],
                              facts={"smt": "NONE", "divergences": []})
    start = t.get("visitStart") or t["touchTime"]
    end = m1[-1][0] + MIN if m1 else start
    ref, new = low(m1, start - REF, start), low(m1, start, end)
    twins = {p: (low(b, start - REF, start), low(b, start, end)) for p, b in partners.items()}
    twins = {p: x for p, x in twins.items() if None not in x}
    if ref is None or new is None or not twins:
        return report(SPEC, "NOT_APPLICABLE", 0, 0, needs_more_data=True, smt="NO_DATA", divergences=[],
                      summary="no twin-market candles for the SMT check", facts={"smt": "NO_DATA", "divergences": []})
    if new >= ref:
        return report(SPEC, "CAUTION", 50, 60, smt="NONE", divergences=[],
                      summary="the visit made no new extreme beyond the hour before: no SMT to read",
                      facts={"smt": "NONE", "divergences": []})
    div = sorted(p for p, (r, n) in twins.items() if n >= r)
    if not div:
        return report(SPEC, "CAUTION", 50, 65, smt="NONE", divergences=[],
                      summary=f"{', '.join(sorted(twins))} made the new extreme too: no SMT divergence",
                      facts={"smt": "NONE", "divergences": []})
    why = f"SMT divergence: the visit's new extreme was not confirmed by {', '.join(div)}"
    return report(SPEC, "PASS", 80, 70, evidence_for=[why], summary=why, recommendation="SUPPORT_ENTRY",
                  smt="IN_FAVOUR", divergences=div, facts={"smt": "IN_FAVOUR", "divergences": list(div)})
