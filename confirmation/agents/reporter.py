"""Agent 13 · Telegram Reporter: the Final Decision Agent's output as a clear message for a human who decides alone
whether to enter manually in MT5 Mobile."""
from ..contract import NEVER, Spec, fmt, follow_mode, hm, report, source_tag

SPEC = Spec(
    name="TelegramReporterAgent", key="reporter",
    role="Formats the Final Decision Agent's output for Telegram, without adding certainty or decisions of its own.",
    prompt="""You are the Telegram Reporter Agent. Your responsibility is to convert the Final Decision Agent output
into a clear Telegram message for a human trader who will manually decide whether to enter in MT5 Mobile. You must
not exaggerate certainty. You must include score, reasons, risks, and manual-only reminder.""",
    inputs=("setup", "final", "reports", "bid", "ask", "memory", "now"),
    forbidden=NEVER[:3] + ("change, soften or upgrade the decision", "drop the score, the reasons, the risks or the "
                                                                       "manual-only reminder"),
    scoring="No scoring: the templates ENTER NOW (green: first the order ticket - direction, symbol, MARKET ORDER, "
            "SL with 1R, the TPs in R, the live quote, the price he may no longer enter at, the time of the "
            "confirmation - then the setup, the score, why confirmed, what to check before entering and when this "
            "confirmation dies, the agents, the measurements, the HTF reason, risks), WAIT (yellow), INVALIDATED "
            "(red), and AVOID / MISSED MOVE / EXPIRED / "
            "CANCELLED, filled only from the Final Decision Agent's output and the agents' reports, plus a line "
            "saying what the agents keep following after a decision that ends the setup.",
    output={"text": "the Telegram message"},
    recommendations=("NO_OPINION",),
)
TITLE = {"ENTER NOW": "🟢 REAL CONFIRMATION — ENTER NOW", "WAIT": "🟡 MULTI-AGENT CONFIRMATION — WAIT",
         "AVOID": "🟠 MULTI-AGENT CONFIRMATION — AVOID", "INVALIDATED": "🔴 MULTI-AGENT CONFIRMATION — INVALIDATED",
         "EXPIRED": "⚪ MULTI-AGENT CONFIRMATION — EXPIRED", "MISSED_MOVE": "⚪ MULTI-AGENT CONFIRMATION — MISSED MOVE",
         "CANCELLED": "⚪ MULTI-AGENT CONFIRMATION — CANCELLED"}
STATUS = {"ENTER NOW": "REAL CONFIRMATION — ENTER NOW · MANUAL MT5 ENTRY ONLY", "WAIT": "WAIT — NO MANUAL ENTRY YET",
          "AVOID": "AVOID — DO NOT ENTER NOW", "INVALIDATED": "CANCELLED — DO NOT ENTER",
          "EXPIRED": "EXPIRED — DO NOT ENTER", "MISSED_MOVE": "MISSED MOVE — DO NOT CHASE",
          "CANCELLED": "CANCELLED — DO NOT ENTER"}
AGENTS = (("Price Action", "priceAction"), ("Market Structure", "marketStructure"), ("Liquidity", "liquidity"),
          ("Momentum", "momentum"), ("Risk/RR", "riskReward"), ("Invalidation", "invalidation"))
BOARD = (("Manipulation", "manipulation"), ("SMT", "intermarket"), ("Patterns", "patterns"), ("HTF", "htf"),
         ("Historian", "historian"), ("LTF", "ltf"), ("False confirm", "falseConfirm"), ("Volatility", "volatility"))
FOLLOW = {"trade": "👁 Pas hyrjes agjentët ndjekin trade-in live: TP / SL / BE, shëndetin e tij dhe çdo rrezik, me "
                   "njoftim në Telegram.",
          "hunt": "👁 Agjentët nuk ndalen: 60 min ndjekin nëse ishte stop hunt. Me prova nga tregu live vjen setup i "
                  "ri; pa to vjen 'ky setup nuk ia vlen më të ndiqet'.",
          "retest": "🔁 Agjentët vazhdojnë ta ndjekin zonën për një rikthim (setup {id}-RT): ENTER NOW vjen vetëm nëse "
                    "e konfirmojnë.",
          "outcome": "📊 Agjentët ndjekin 24 orë çfarë bën çmimi pas këtij vendimi (TP1 apo SL) dhe ta thonë."}


def magnets_lines(mg, st, f, mode):
    """The magnet map on the ticket, in Albanian: what stands in the way to the target, the level a normal pull-back
    returns to, and which way the entry was taken (A: the free way, B: the pull-back consumed and resumed)."""
    if not mg or mg.get("status") in (None, "NOT_APPLICABLE") or "forward" not in mg:
        return []
    tps = st.get("takeProfits") or []
    tgt = f"TP1 {f(tps[0])}" if tps else "targetit"
    lvl = lambda x: f"{f(x['price'])} ({x['kind']} {x['tf']}, {x['r']:.1f}R)"  # noqa: E731
    if mg.get("freePath"):
        out = [f"🧲 Rruga deri {tgt}: e lirë — asnjë magnet M5+ në mes"]
    elif mg.get("forward"):
        out = [f"🧲 Magnete përpara {tgt}: " + " · ".join(lvl(x) for x in mg["forward"][:3])]
    else:
        out = []
    if mg.get("returnLevels"):
        out.append("↩️ Rikthimi normal te: " + " · ".join(lvl(x) for x in mg["returnLevels"][:3])
                   + " — një rikthim deri aty nuk është dështim")
    if mg.get("profile") == "hybrid":  # the A / B label means something only where the map decides the entry
        if len(tps) > 1:
            out.append(f"🎯 Profili hybrid: target TP2 {f(tps[1])} — në TP1 {f(tps[0])} merr një pjesë")
        if mode == "A":
            out.append("⚡ Hyrje A: rruga e lirë — në market pa pritur rikthim")
        elif mode == "B":
            depth = mg.get("retestDepthPct")
            vol = mg.get("resumptionVol")
            out.append(f"🔁 Hyrje B: rikthimi u konsumua ({depth}% e push-it, mbajti) + M1 mbyllje përtej tij"
                       + (f" me {vol:.1f}x volum" if vol else ""))
    return [""] + out


def run(ctx):
    st, fin, r, mem = ctx["setup"], ctx["final"], ctx["reports"], ctx["memory"]
    d, dec = st["digits"], fin["finalDecision"]
    f = lambda x: fmt(x, d)  # noqa: E731
    src = source_tag(st)
    title = f"{TITLE[dec]} · {src}"
    head = [title, "", f"Source: {src}", f"Pair: {st['symbol']}", f"Direction: {st['direction']}",
            f"Setup ID: {st['setupId']}", *([f"Setup: {st['name']}"] if st.get("name") else []),
            f"Current price: Bid {f(ctx['bid'])} · Ask {f(ctx['ask'])}",
            f"Zone: {f(st['zoneLow'])} – {f(st['zoneHigh'])}"]
    plan = [f"SL: {f(st['stopLoss'])}",
            "TP: " + (" · ".join(f"TP{i} {f(t)}" for i, t in enumerate(st["takeProfits"], 1)) or "none"),
            f"Final score: {fin['finalScore']}/100", f"Final confidence: {fin['finalConfidence']}/100"]
    reasons = fin["mainReasons"] or ["-"]
    if dec == "ENTER NOW":
        rows = [f"{name}: {r[k]['status']} {r[k]['score']} — {r[k]['summary']}" for name, k in AGENTS]
        board = [f"{name}: {r[k]['status']} {r[k]['score']} — {r[k]['summary'][:140]}" for name, k in BOARD
                 if k in r and r[k]["status"] != "NOT_APPLICABLE"]
        facts = ([f"📐 {r['metrics']['summary']}"] if r.get("metrics", {}).get("status") == "PASS" else []) \
            + ([f"🏛 {r['htf']['reason']}"] if r.get("htf", {}).get("confluences") else [])
        # The order ticket first: the owner opens MT5 Mobile and enters at market, so direction, symbol, SL,
        # TP in R multiples and the price he may no longer enter at are the first thing he reads.
        entry = (ctx["ask"] if st["direction"] == "BUY" else ctx["bid"]) or ctx["bid"] or ctx["ask"]
        risk = abs(entry - st["stopLoss"]) if entry is not None else 0
        at_r = lambda t: f"{(abs(t - entry) / risk):.1f}R" if risk > 0 and t is not None else "-"  # noqa: E731
        tps = " · ".join(f"TP{i} {f(t)} ({at_r(t)})" for i, t in enumerate(st["takeProfits"], 1)) or "none"
        ticket = [f"⚡ HYR TANI: {st['direction']} {st['symbol']} — MARKET ORDER",
                  f"SL: {f(st['stopLoss'])}" + (f" (1R = {risk:.{d}f})" if risk > 0 else ""), f"TP: {tps}",
                  f"Çmimi tani: Bid {f(ctx['bid'])} · Ask {f(ctx['ask'])}"]
        if ctx.get("now") is not None:
            ticket.append(f"⏱ Konfirmimi: {hm(ctx['now'])}")
        chase = (r.get("riskReward") or {}).get("chaseLimit")
        if chase is not None:
            ticket.append(f"Mos hyr {'mbi' if st['direction'] == 'BUY' else 'nën'} {f(chase)} "
                          "(0.25R larg: kjo hyrje ka ikur)")
        mag = magnets_lines(r.get("magnets") or {}, st, f, fin.get("entryMode") or "-")
        guards = [f"• MT5 Mobile: New order → {st['direction']} {st['symbol']} → Market Execution; volumin e vendos ti",
                  "• Anulo nëse spread-i është anormal ose ka lajm të fortë (shih Risks)",
                  f"• Ky konfirmim vdes: çmimi prek SL {f(st['stopLoss'])}, vjen INVALIDATED, ose brenda 30 min vjen "
                  "❌ KONFIRMIMI DOLI I RREMË — atëherë mos prit TP-në"]
        info = [f"Source: {src}", f"Pair: {st['symbol']}", f"Direction: {st['direction']}",
                f"Setup ID: {st['setupId']}", *([f"Setup: {st['name']}"] if st.get("name") else []),
                f"Zone: {f(st['zoneLow'])} – {f(st['zoneHigh'])}"]
        body = [title, ""] + ticket + mag + [""] + info + [f"Final score: {fin['finalScore']}/100 · "
                                                    f"Final confidence: {fin['finalConfidence']}/100", "",
                                     "Why confirmed:"] + [f"✅ {x}" for x in reasons] \
            + ["", "🐋 Shenjat e institucionit (pesha " + f"{(r.get('institution') or {}).get('weight', 0)}):",
               *([f"• {x}" for x in (r.get("institution") or {}).get("footprints") or []]
                 or ["• asnjë shenjë e detyrueshme (CONFIRMATION_MIN_FOOTPRINTS=0)"])] \
            + ["", "Kontroll para se të hysh:", *guards, "", "Agent summary:", *rows] \
            + (["", "Specialist board:", *board] if board else []) + ([""] + facts if facts else []) \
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
        top = (r.get("riskReward") or {}).get("maxEntry")
        if top is not None:
            word = "Ask jo mbi" if st["direction"] == "BUY" else "Bid jo nën"
            plan.append(f"Kufiri i hyrjes (min 1.2R te TP1): {word} {f(top)}")
        body = head + plan + ["", "Reason:", *reasons[:2], "", "Conflicts / Missing confirmation:"] \
            + [f"• {x}" for x in missing]
    elif dec == "INVALIDATED":
        body = head + ["", "Invalidation reason:", *reasons]
    else:
        body = head + ["", "Reason:", *reasons]
    status = STATUS[dec]
    if fin.get("entryA"):
        status = "HYRJE A (TEST) · VETËM MANUALE NË MT5"
        entry = ctx["ask"] if st["direction"] == "BUY" else ctx["bid"]
        top = r["riskReward"]["maxEntry"]
        body = ["🅰️ HYRJE A — E HERSHME (sweep + reclaim) · TEST", ""] + head[2:] + plan[:2] \
            + [f"Çmimi i hyrjes: {f(entry)}",
               f"Mos hyr {'mbi' if st['direction'] == 'BUY' else 'nën'} {f(top)}", "",
               "Nuk janë kërkuar: MSS, M15/M5, momentum, score dhe kuorumi. Rreziku është më i lartë se te hyrja B."]
    mode = follow_mode(dec, r.get("invalidation", {}).get("invalidationType"), st["setupId"],
                       bool(r.get("zoneTouch", {}).get("touched")))
    text = "\n".join(body + (["", FOLLOW[mode].format(id=st["setupId"])] if mode else [])
                     + ["", f"Final status: {status}"])
    return report(SPEC, "PASS", 100, 100, summary=f"{dec} message", recommendation="NO_OPINION", text=text)
