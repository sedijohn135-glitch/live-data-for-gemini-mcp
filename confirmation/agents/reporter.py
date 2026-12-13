"""Agent 13 · Telegram Reporter: the Final Decision Agent's output as a clear message for a human who decides alone
whether to enter manually in MT5 Mobile."""
from ..contract import NEVER, Spec, fmt, hm, report

SPEC = Spec(
    name="TelegramReporterAgent", key="reporter",
    role="Formats the Final Decision Agent's output for Telegram, without adding certainty or decisions of its own.",
    prompt="""You are the Telegram Reporter Agent. Your responsibility is to convert the Final Decision Agent output
into a clear Telegram message for a human trader who will manually decide whether to enter in MT5 Mobile. You must
not exaggerate certainty. You must include score, reasons, risks, and manual-only reminder.""",
    inputs=("setup", "final", "reports", "bid", "ask", "memory"),
    forbidden=NEVER[:3] + ("change, soften or upgrade the decision", "drop the score, the reasons, the risks or the "
                                                                       "manual-only reminder"),
    scoring="No scoring: the templates ENTER NOW (green), WAIT (yellow), INVALIDATED (red), and AVOID / MISSED MOVE / "
            "EXPIRED / CANCELLED, filled only from the Final Decision Agent's output.",
    output={"text": "the Telegram message"},
    recommendations=("NO_OPINION",),
)
TITLE = {"ENTER NOW": "🟢 MULTI-AGENT CONFIRMATION — ENTER NOW", "WAIT": "🟡 MULTI-AGENT CONFIRMATION — WAIT",
         "AVOID": "🟠 MULTI-AGENT CONFIRMATION — AVOID", "INVALIDATED": "🔴 MULTI-AGENT CONFIRMATION — INVALIDATED",
         "EXPIRED": "⚪ MULTI-AGENT CONFIRMATION — EXPIRED", "MISSED_MOVE": "⚪ MULTI-AGENT CONFIRMATION — MISSED MOVE",
         "CANCELLED": "⚪ MULTI-AGENT CONFIRMATION — CANCELLED"}
STATUS = {"ENTER NOW": "ENTER NOW — MANUAL MT5 ENTRY ONLY", "WAIT": "WAIT — NO MANUAL ENTRY YET",
          "AVOID": "AVOID — DO NOT ENTER NOW", "INVALIDATED": "CANCELLED — DO NOT ENTER",
          "EXPIRED": "EXPIRED — DO NOT ENTER", "MISSED_MOVE": "MISSED MOVE — DO NOT CHASE",
          "CANCELLED": "CANCELLED — DO NOT ENTER"}
AGENTS = (("Price Action", "priceAction"), ("Market Structure", "marketStructure"), ("Liquidity", "liquidity"),
          ("Momentum", "momentum"), ("Risk/RR", "riskReward"), ("Invalidation", "invalidation"))


def run(ctx):
    st, fin, r, mem = ctx["setup"], ctx["final"], ctx["reports"], ctx["memory"]
    d, dec = st["digits"], fin["finalDecision"]
    f = lambda x: fmt(x, d)  # noqa: E731
    head = [TITLE[dec], "", f"Pair: {st['symbol']}", f"Direction: {st['direction']}", f"Setup ID: {st['setupId']}",
            f"Current price: Bid {f(ctx['bid'])} · Ask {f(ctx['ask'])}",
            f"Zone: {f(st['zoneLow'])} – {f(st['zoneHigh'])}"]
    plan = [f"SL: {f(st['stopLoss'])}",
            "TP: " + (" · ".join(f"TP{i} {f(t)}" for i, t in enumerate(st["takeProfits"], 1)) or "none"),
            f"Final score: {fin['finalScore']}/100", f"Final confidence: {fin['finalConfidence']}/100"]
    reasons = fin["mainReasons"] or ["-"]
    if dec == "ENTER NOW":
        rows = [f"{name}: {r[k]['status']} {r[k]['score']} — {r[k]['summary']}" for name, k in AGENTS]
        body = head + plan + ["", "Agent summary:", *rows, "", "Why confirmed:"] + [f"✅ {x}" for x in reasons] \
            + ["", "Risks:"] + [f"⚠️ {x}" for x in fin["riskNotes"]]
    elif dec in ("WAIT", "AVOID"):
        zt = r.get("zoneTouch", {})
        pro = [name for name, k in AGENTS[:5] if r[k]["recommendation"] == "SUPPORT_ENTRY"]
        con = [name for name, k in AGENTS[:5]
               if r[k]["recommendation"] == "AVOID" or r[k]["status"] in ("FAIL", "BLOCK")]
        if dec == "WAIT" and zt.get("touched") and not mem.get("touchedBefore"):
            reasons = [f"Zone touched at {f(zt['touchPrice'])} ({hm(zt['touchTime'])}): the agents are analysing the "
                       f"reaction. Nothing is confirmed yet."]
        elif fin["failedGates"]:
            reasons = [f"{len(pro)} of 5 core agents support" + (f" ({', '.join(pro)})" if pro else "")
                       + (f"; against: {', '.join(con)}" if con else "") + f"; {len(fin['failedGates'])} ENTER NOW "
                       "check(s) not met."]
        missing = fin["failedGates"][:4] or fin["mainReasons"][:2] or ["confirmation still building"]
        body = head + plan + ["", "Reason:", *reasons[:2], "", "Conflicts / Missing confirmation:"] \
            + [f"• {x}" for x in missing]
    elif dec == "INVALIDATED":
        body = head + ["", "Invalidation reason:", *reasons]
    else:
        body = head + ["", "Reason:", *reasons]
    text = "\n".join(body + ["", f"Final status: {STATUS[dec]}"])
    return report(SPEC, "PASS", 100, 100, summary=f"{dec} message", recommendation="NO_OPINION", text=text)
