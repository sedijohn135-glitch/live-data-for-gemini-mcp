"""Agent 10 · Agent Quality Controller: how far can the other agents' reports be trusted right now?"""
from ..contract import CORE, NEVER, Spec, clamp, report, validate

SPEC = Spec(
    name="AgentQualityController", key="qc",
    role="Inspects every agent report for schema / role violations, unsupported claims, weak evidence, low confidence, "
         "contradictions and missing data; scores reliability. Makes no trading decision.",
    prompt="""You are the Agent Quality Controller. Your responsibility is to inspect all agent outputs for missing
data, contradictions, low confidence, hallucinated claims, weak evidence, and schema violations. You do not make the
trading decision. You judge the reliability of the agent reports.
Report qualityOk, issues, agentReliability per agent, overallDataQuality and a summary. Very low data quality makes
the Final Decision Agent answer WAIT.""",
    inputs=("reports", "specs", "available", "used"),
    forbidden=NEVER + ("change another agent's report", "recommend an entry"),
    scoring="Reliability per agent from 100: -25 per schema / role violation, -20 an opinion (PASS / FAIL / BLOCK, "
            "confidence >= 60) built on empty data it did not flag, or a news flag without a calendar "
            "(hallucination), -20 a block "
            "without evidence, -10 an opinion without evidence (weak), -(50 - confidence) under 50, -10 needs more "
            "data, -50 an agent error. Data quality from 100: no M1 -40, no M5 -15, no H4 trend -10, no news "
            "calendar -5, stale market -30, -5 per core agent needing data, -15 per critical issue. qualityOk = data "
            "quality >= 60 and no critical issue (schema, role, hallucination, unsupported block, agent error).",
    output={"qualityOk": "bool", "issues": "[str]", "contradictions": "[str]",
            "agentReliability": "{priceAction, marketStructure, liquidity, momentum, riskReward, invalidation, ...}",
            "overallDataQuality": "0-100"},
    recommendations=("WAIT", "NO_OPINION"),
)
OPINION = ("PASS", "FAIL", "BLOCK")
ACK = {"news": ("NEWS_DATA_UNAVAILABLE",), "h4Up": ("H4_TREND_UNKNOWN",), "spreadBaseline": ("SPREAD_NOT_JUDGED",),
       "spread": ("SPREAD_NOT_JUDGED",), "dataAgeMs": ("MARKET_STALE",),
       "h1": ("HTF_DATA_LIMITED", "ADR_UNKNOWN", "HOURS_UNKNOWN"), "h4": ("HTF_DATA_LIMITED",),
       "d1": ("HTF_DATA_LIMITED", "ADR_UNKNOWN"),
       "bid": ("ADR_UNKNOWN",)}  # an agent that flags the gap says so openly: not a hallucination


def run(ctx):
    reports, specs, avail, used = ctx["reports"], ctx["specs"], ctx["available"], ctx["used"]
    issues, reliability = [], {}  # issues: (agent, kind, text, critical)
    for key, r in reports.items():
        rel = 100
        for x in validate(r, specs[key]):
            issues.append((key, "SCHEMA", x, True))
            rel -= 25
        if r.get("status") == "NOT_APPLICABLE":
            reliability[key] = clamp(rel)
            continue
        empty = [k for k in used.get(key, ()) if not avail.get(k, True)
                 and not set(ACK.get(k, ())) & set(r.get("riskFlags", []))]
        if empty and r.get("status") in OPINION and r.get("confidence", 0) >= 60 and not r.get("needsMoreData"):
            issues.append((key, "HALLUCINATION", f"{r['status']} at confidence {r['confidence']} without data: "
                           + ", ".join(empty), True))
            rel -= 20
        if "HIGH_IMPACT_NEWS" in r.get("riskFlags", []) and not avail.get("news", True):
            issues.append((key, "HALLUCINATION", "a news flag without a news calendar", True))
            rel -= 20
        if r.get("hardBlock") and not r.get("evidenceAgainst"):
            issues.append((key, "UNSUPPORTED_BLOCK", "a block without evidence", True))
            rel -= 20
        elif r.get("status") in OPINION and not (r.get("evidenceFor") or r.get("evidenceAgainst")):
            issues.append((key, "WEAK_EVIDENCE", "an opinion without evidence", False))
            rel -= 10
        if r.get("confidence", 0) < 50:
            rel -= 50 - r.get("confidence", 0)
        if r.get("needsMoreData"):
            rel -= 10
        if "AGENT_ERROR" in r.get("riskFlags", []):
            issues.append((key, "AGENT_ERROR", r.get("summary", ""), True))
            rel -= 50
        reliability[key] = clamp(rel)
    g = {k: reports.get(k, {}) for k in ("priceAction", "marketStructure", "liquidity", "momentum", "riskReward",
                                         "zoneTouch")}
    contradictions = [text for hit, text in (
        (g["priceAction"].get("recommendation") == "SUPPORT_ENTRY"
         and g["marketStructure"].get("structureBias") == "AGAINST_SETUP",
         "price action supports, structure is against"),
        (g["priceAction"].get("recommendation") == "SUPPORT_ENTRY"
         and g["momentum"].get("momentumBias") == "AGAINST_SETUP", "price action supports, momentum is against"),
        (g["liquidity"].get("reclaimConfirmed") and g["zoneTouch"].get("touchQuality") == "FULL_BREAK",
         "liquidity reclaimed, but the zone broke on M5"),
        (g["riskReward"].get("recommendation") == "SUPPORT_ENTRY"
         and g["zoneTouch"].get("touchQuality") == "MISSED_MOVE", "RR looks fine, but TP1 already traded")) if hit]
    stale = "MARKET_STALE" in reports.get("feed", reports.get("session", {})).get("riskFlags", [])
    dq = 100 - 40 * (not avail.get("m1")) - 15 * (not avail.get("m5")) - 10 * (not avail.get("h4Up")) \
        - 5 * (not avail.get("news")) - 30 * stale
    dq -= 5 * sum(bool(reports.get(k, {}).get("needsMoreData")) for k in CORE
                  if reports.get(k, {}).get("status") != "NOT_APPLICABLE")
    critical = [i for i in issues if i[3]]
    dq = clamp(dq - 15 * len(critical))
    ok = dq >= 60 and not critical
    texts = [f"{a}: {kind.lower()}: {text}" for a, kind, text, _ in issues]
    return report(SPEC, "PASS" if ok else "FAIL", dq, 90, evidence_for=[] if issues else ["all reports valid"],
                  evidence_against=texts + contradictions, flags=sorted({kind for _, kind, _, _ in issues}),
                  summary=f"data quality {dq}/100, {len(issues)} issue(s), {len(contradictions)} contradiction(s)",
                  recommendation="NO_OPINION" if ok else "WAIT", qualityOk=ok, issues=texts,
                  contradictions=contradictions, agentReliability=reliability, overallDataQuality=dq)
