"""Agent 11 · Consensus: one analytical score and a conflict profile from the specialists' reports."""
from statistics import pstdev

from ..contract import CORE, NEVER, SEVERE, Spec, clamp, report

SPEC = Spec(
    name="ConsensusAgent", key="consensus",
    role="Combines agent scores with weights, confidence and reliability; measures conflict; never ignores "
         "invalidation.",
    prompt="""You are the Consensus Agent. Your responsibility is to combine agent scores using weights, confidence,
reliability, and conflict detection. You do not format Telegram messages. You do not ignore invalidation. You produce
a final analytical score and conflict profile.
Weights: Price Action 22, Market Structure 20, Liquidity 20, Momentum 13, Risk/RR 15, Session/News/Spread 5, Zone Touch
5. High conflict means no ENTER NOW; low data quality lowers the score; a hard invalidation makes the setup
INVALIDATED; a high score with a weak RR is never an automatic ENTER NOW.""",
    inputs=("reports", "qc"),
    forbidden=NEVER + ("format messages", "ignore or soften an invalidation"),
    scoring="weightedScore = weighted mean of the applicable agents' scores. confidenceAdjustedScore = the mean with "
            "each weight x confidence x reliability, minus conflict (MEDIUM 3, HIGH 10), minus half the data "
            "quality below 70, minus 5 per core agent needing data; 0 when invalidated. Conflict HIGH: 2+ core "
            "agents support and 2+ oppose, 2+ contradictions, or a hard block while 3+ support. MEDIUM: one core "
            "agent opposes while 2+ support, one contradiction, or core scores spread (stdev) > 25.",
    output={"weightedScore": "0-100", "confidenceAdjustedScore": "0-100", "conflictLevel": "LOW | MEDIUM | HIGH",
            "supportingAgents": "[key]", "opposingAgents": "[key]", "majorRisks": "[flag]",
            "hardInvalidation": "bool (the Invalidation Agent's verdict, echoed)", "rrWeak": "bool"},
    recommendations=("NO_OPINION",),
)
WEIGHTS = {"priceAction": 22, "marketStructure": 20, "liquidity": 20, "momentum": 13, "riskReward": 15, "session": 5,
           "zoneTouch": 5}


def run(ctx):
    reports, qc = ctx["reports"], ctx["qc"]
    live = {k: reports[k] for k in WEIGHTS if reports[k]["status"] != "NOT_APPLICABLE"}
    support = [k for k, r in live.items() if r["recommendation"] == "SUPPORT_ENTRY"]
    oppose = [k for k, r in live.items()
              if r["recommendation"] in ("AVOID", "INVALIDATE") or r["status"] in ("FAIL", "BLOCK")]
    inv = reports["invalidation"]
    invalidated = bool(inv.get("invalidated") and inv["hardBlock"])
    if not live:
        return report(SPEC, "NOT_APPLICABLE", 0, 0, summary="nothing to weigh yet (zone not touched)",
                      weightedScore=0, confidenceAdjustedScore=0, conflictLevel="LOW", supportingAgents=[],
                      opposingAgents=[], majorRisks=[], hardInvalidation=invalidated, rrWeak=False)
    weighted = sum(WEIGHTS[k] * r["score"] for k, r in live.items()) / sum(WEIGHTS[k] for k in live)
    rel = qc["agentReliability"]
    eff = {k: WEIGHTS[k] * max(r["confidence"], 1) * max(rel.get(k, 100), 1) for k, r in live.items()}
    adjusted = sum(eff[k] * live[k]["score"] for k in live) / sum(eff.values())
    core_s, core_o = [k for k in support if k in CORE], [k for k in oppose if k in CORE]
    contra = qc["contradictions"]
    spread = pstdev([live[k]["score"] for k in CORE if k in live]) if sum(k in live for k in CORE) >= 2 else 0
    blocked = [k for k, r in reports.items() if r["hardBlock"] and k != "intake"]
    if (len(core_s) >= 2 and len(core_o) >= 2) or len(contra) >= 2 or (blocked and len(core_s) >= 3):
        conflict = "HIGH"
    elif (core_o and len(core_s) >= 2) or contra or spread > 25:
        conflict = "MEDIUM"
    else:
        conflict = "LOW"
    adjusted -= {"LOW": 0, "MEDIUM": 3, "HIGH": 10}[conflict]
    adjusted -= 0.5 * max(0, 70 - qc["overallDataQuality"])
    adjusted -= 5 * sum(live[k]["needsMoreData"] for k in CORE if k in live)
    major = sorted({f for r in reports.values() if r["status"] != "NOT_APPLICABLE" for f in r["riskFlags"]
                    if f in SEVERE} | {f for k in oppose for f in live[k]["riskFlags"]})
    rr = reports["riskReward"]
    rr_weak = rr["status"] not in ("PASS", "NOT_APPLICABLE")
    score = 0 if invalidated else clamp(adjusted)
    conf = sum(WEIGHTS[k] * r["confidence"] for k, r in live.items()) / sum(WEIGHTS[k] for k in live)
    return report(SPEC, "BLOCK" if invalidated else "PASS" if conflict == "LOW" else "CAUTION", score, conf,
                  evidence_for=[f"supporting: {', '.join(support) or 'none'}"],
                  evidence_against=[f"opposing: {', '.join(oppose) or 'none'}"] + contra, flags=major,
                  hard_block=invalidated,
                  summary=("INVALIDATED; " if invalidated else "") + f"score {score} (plain {weighted:.0f}), conflict "
                          f"{conflict.lower()}, {len(core_s)}/{len(CORE)} core agents support",
                  recommendation="NO_OPINION", weightedScore=clamp(weighted), confidenceAdjustedScore=score,
                  conflictLevel=conflict, supportingAgents=support, opposingAgents=oppose, majorRisks=major,
                  hardInvalidation=invalidated, rrWeak=rr_weak)
