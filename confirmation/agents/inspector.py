"""Agent 23 · Final Inspector: the controller at the end of the line. It checks the finished product (the decision
and its Telegram message) against the raw live quote and the agents' own reports before it is boxed and sent; a
defect sends it back to the Final Decision Agent for repair (WAIT with the reasons)."""
from ..contract import CORE, MIN, NEVER, SEVERE, Spec, fmt, geo, report
from .final import PROFILES, sweep_reversal

SPEC = Spec(
    name="FinalInspectorAgent", key="inspector",
    role="Inspects the finished decision and message before sending: complete, consistent with every report, still "
         "true on the live quote. Sends a defective ENTER NOW back for repair; approves the rest.",
    prompt="""You are the Final Inspector Agent, the controller after production. The Final Decision Agent decided and
the Telegram Reporter wrote the message; before it leaves you check the product again, from the raw data and not from
anyone's summary: the message has the score, the reasons, the risks, the plan and the manual-only reminder; the
decision agrees with every agent's report (no hard block, no severe risk flag, enough core support, a real score);
the live quote still allows the entry right now (the SL not touched, TP1 not reached, price not run away from the
zone, the data fresh). A defect sends the product back for repair with the reason; when nothing needs repair you
approve it and it is sent. You never decide the entry and you never write the message yourself.""",
    inputs=("setup", "final", "message", "reports", "bid", "ask", "dataAgeMs", "cfg", "now"),
    forbidden=NEVER + ("write or change the message", "approve a product with a defect"),
    scoring="ENTER NOW is approved only when all hold: the message opens with the order ticket ('⚡ ', ' — MARKET "
            "ORDER', 'SL: ', 'TP: ') and carries 'Kontroll para se të hysh', 'Final score', 'Why confirmed', a ✅ "
            "reason, 'Risks', a ⚠️ note and 'MANUAL MT5 ENTRY ONLY'; final score > 0 with reasons and risk "
            "notes; no report with a hard block (but intake) or a severe flag; at least CONFIRMATION_MIN_CORE_SUPPORTERS "
            "core agents support; the reaction is not chop (an impulse or a pullback); no major "
            "false-confirmation proof; no HTF obstacle closer than CONFIRMATION_MIN_OBSTACLE_R before TP1; the entry at the "
            "the magnet map is shown when the hybrid profile runs (the way to the target, the level a pull-back "
            "returns to, the entry mode); an entry at the live price still gives CONFIRMATION_MIN_LIVE_RR to the last "
            "TP; the institution's footprints weigh "
            "CONFIRMATION_MIN_FOOTPRINTS; the live "
            "price "
            "beyond the SL, before TP1 and within 1R of the zone's near edge; closed M1 data under 3 min old. Any "
            "other decision: its message must name the setup and end with 'Final status:'. A defect: FAIL (WAIT), the "
            "Final Decision Agent repairs it; none: PASS (approved).",
    output={"approved": "bool", "defects": "[str]", "checked": "int"},
    recommendations=("NO_OPINION", "WAIT"),
)
LINES = ("⚡ ", " — MARKET ORDER", "🐋 ", "Kontroll para se të hysh:", "Final score: ", "Why confirmed:", "✅ ",
         "Risks:", "⚠️ ", "SL: ", "TP: ", "MANUAL MT5 ENTRY ONLY")


def run(ctx):
    st, fin, msg, r = ctx["setup"], ctx["final"], ctx["message"], ctx["reports"]
    cfg = ctx["cfg"]
    dec, d, defects = fin["finalDecision"], st["digits"], []
    checks = [("Setup ID: " + st["setupId"]) in msg, "Final status: " in msg]
    defects += [x for ok, x in zip(checks, ("the message does not name the setup", "the message has no final status"))
                if not ok]
    if dec == "ENTER NOW":
        g, bid, ask, age = geo(st), ctx["bid"], ctx["ask"], ctx["dataAgeMs"]
        # The hybrid profile (the magnet map) must also show the map and the way the entry was taken.
        hybrid = getattr(cfg, "profile", "zone") == "hybrid"
        lines = LINES + (("🧲 ", "↩️ Rikthimi normal te:") if hybrid else ())
        defects += [f"the message lacks '{x.strip()}'" for x in lines if x not in msg]
        if hybrid and (fin.get("entryMode") not in ("A", "B") or f"Hyrje {fin['entryMode']}" not in msg):
            defects.append("the hybrid entry mode is not on the message (A: a free way in, B: the pull-back "
                           "consumed and the second leg closed)")
        if not (fin["finalScore"] > 0 and fin["mainReasons"] and fin["riskNotes"]):
            defects.append("ENTER NOW without a score, reasons and risk notes")
        need = PROFILES.get(st.get("setupType") or "")  # a typed setup is checked only on its own gates
        uses = lambda key: need is None or key in need  # noqa: E731
        blocks = [k for k, x in r.items() if x["hardBlock"] and k != "intake"]
        severe = sorted({f for x in r.values() if x["status"] != "NOT_APPLICABLE" for f in x["riskFlags"]
                         if f in SEVERE and (need is None or f != "LTF_ALL_AGAINST")})
        if blocks or severe:
            defects.append("the decision disagrees with the reports: " + ", ".join(blocks + severe))
        support = [k for k in CORE if r[k]["recommendation"] == "SUPPORT_ENTRY"]
        if uses("coreSupporters") and len(support) < cfg.min_core_supporters:
            defects.append(f"only {len(support)} core agents support; need {cfg.min_core_supporters}")
        if uses("ltf") and r.get("ltf", {}).get("status") == "FAIL" and not sweep_reversal(r, st):
            defects.append("LTF alignment failed: the specialist timing veto is not satisfied")
        if st.get("notBefore") is not None and ctx["now"] < st["notBefore"]:
            defects.append("the setup's earliest entry time has not arrived")
        if st.get("notAfter") is not None and ctx["now"] > st["notAfter"]:
            defects.append("the setup's entry time window ended")
        if st.get("requiredSweep") is not None and not (r.get("liquidity", {}).get("facts") or {}).get("requiredSweepConfirmed"):
            defects.append("the setup's required liquidity sweep and reclaim are not confirmed")
        if st.get("requireMss") and not ((r.get("marketStructure", {}).get("facts") or {}).get("chochConfirmed")
                and "displacement" in (r.get("priceAction", {}).get("signals") or [])):
            defects.append("the setup requires closed M1/M5 MSS plus displacement")
        if st.get("requiredIfvgLevel") is not None and not (r.get("priceAction", {}).get("facts") or {}).get(
                "requiredFvgInversionConfirmed"):
            defects.append("the setup's opposing FVG has not been body-closed beyond the required IFVG boundary")
        mo = r.get("momentum") or {}
        dist = (r.get("riskReward") or {}).get("distanceR")
        if (uses("reaction") and cfg.no_chop_entry and mo.get("momentumBias") == "CHOP"
                and not (mo.get("facts") or {}).get("pullback")):
            defects.append("the reaction is chop, not an impulse or a pullback")
        major = ((r.get("falseConfirm") or {}).get("facts") or {}).get("majorProofs") or []
        if cfg.no_false_proof and major:
            defects.append("the devil's advocate proved the confirmation fake: " + ", ".join(major))
        live_last = ((r.get("riskReward") or {}).get("rrEstimate") or {}).get("last")
        if cfg.min_live_rr > 0 and live_last is not None and live_last < cfg.min_live_rr:
            defects.append(f"an entry at this price gives only {live_last:.2f}R to the last TP "
                           f"(need {cfg.min_live_rr:g}R)")
        inst_w = (r.get("institution") or {}).get("weight")
        if uses("institution") and cfg.min_footprints > 0 and (inst_w is None or inst_w < cfg.min_footprints):
            defects.append(f"no institutional footprint at the level (weight {inst_w} of {cfg.min_footprints})")
        near_ob = (r.get("htf") or {}).get("nearestObstacleR")
        if uses("htfObstacle") and cfg.min_obstacle_r > 0 and near_ob is not None and near_ob < cfg.min_obstacle_r:
            defects.append(f"a HTF obstacle stands only {near_ob:.2f}R before TP1")
        if bid is None:
            defects.append("no live quote to check the entry against")
        else:
            p = g.px(ask if g.s > 0 and ask else bid)
            if g.px(bid if g.s > 0 or not ask else ask) <= g.sl:
                defects.append(f"the live price is at the SL {fmt(st['stopLoss'], d)}")
            if g.tps and p >= g.tps[0]:
                defects.append(f"the live price already reached TP1 {fmt(st['takeProfits'][0], d)}")
            elif (p - g.near) / g.risk > 1:
                defects.append(f"the live price {fmt(g.px(p), d)} ran {(p - g.near) / g.risk:.1f}R away from the zone")
        if age is None or age > 3 * MIN:
            defects.append("the market data is stale (no closed M1 in 3 min)")
    ok = not defects
    return report(SPEC, "PASS" if ok else "FAIL", 100 if ok else 20, 95,
                  evidence_for=["product approved"] if ok else [],
                  evidence_against=defects, flags=[] if ok else ["PRODUCT_DEFECT"],
                  summary=f"{dec}: approved" if ok else f"{dec}: sent back for repair: {defects[0]}",
                  recommendation="NO_OPINION" if ok else "WAIT", approved=ok, defects=defects,
                  checked=len(checks) + (len(LINES) + 6 if dec == "ENTER NOW" else 0))
