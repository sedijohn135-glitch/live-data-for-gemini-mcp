"""Agent 12 · Final Decision: the chief quality controller and the only agent that sets finalDecision."""
from core import atr

from ..contract import CORE, MIN, NEVER, SEVERE, Spec, clamp, fmt, report
from .consensus import WEIGHTS

SPEC = Spec(
    name="FinalDecisionAgent", key="final",
    role="Chief quality controller: turns every report into ENTER NOW, WAIT, AVOID, INVALIDATED, CANCELLED, EXPIRED "
         "or MISSED_MOVE, with score, confidence, reasons and risk notes.",
    prompt="""You are the Final Decision Agent and the chief quality controller. You receive the outputs of all
specialist agents, the Quality Controller and the Consensus Agent. Your job is not to be optimistic. Your job is not
to be overly strict. Your job is to decide whether the setup has enough high-quality evidence for a manual entry.
Never allow ENTER NOW if: the Invalidation Agent confirmed hard invalidation; the Quality Controller reports poor data
quality; the conflict level is HIGH; Risk/RR says the entry is no longer valid; price is too far from the zone; the
evidence is weak or based on assumptions; the confirmation rests on only one agent.
You may allow ENTER NOW only when: the zone was touched properly; price action supports the entry; structure
supports or at least does not oppose; liquidity supports or is neutral; momentum is acceptable; RR is valid; there
is no hard invalidation; the score is above the threshold; confidence is acceptable; risk notes are included.
If uncertain return WAIT; weak, AVOID; clearly invalid, INVALIDATED; price moved too far, MISSED_MOVE.""",
    inputs=("setup", "geo", "reports", "qc", "consensus", "memory", "cfg", "now", "inspection", "staff", "bid", "ask", "m1", "m5"),
    forbidden=NEVER[:2] + NEVER[3:] + ("ignore a hard invalidation", "confirm from a single agent",
                                       "give ENTER NOW twice for one setup"),
    scoring="In order: invalidated (confidence >= 80) -> INVALIDATED / EXPIRED; TP1 traded after the touch -> "
            "MISSED_MOVE; not touched -> WAIT; price >= 2R beyond the zone live and > 1R on the last close -> "
            "MISSED_MOVE; zone consumed -> AVOID. ENTER NOW needs every gate: data quality OK; no hard block; a proper "
            "touch; price action PASS; structure not against; liquidity PASS / CAUTION; momentum acceptable, not "
            "against; Risk/RR PASS; CONFIRMATION_MIN_CORE_SUPPORTERS (default 2) of the 5 core agents supporting; conflict within "
            "CONFIRMATION_MAX_CONFLICT_LEVEL and never HIGH; confidence >= CONFIRMATION_MIN_CONFIDENCE; no major "
            "risk; against the H4 trend only with a confirmed liquidity reclaim, manipulation in favour or confirmed "
            "CHoCH backed by structure / momentum / LTF; a hard HTF veto applies when HTF is FAIL, H4 bias is "
            "against and the zone is in adverse premium (BUY) / discount (SELL); no weak evidence; score >= "
            "CONFIRMATION_ENTER_SCORE, or >= "
            "ENTER - 10 when price action and risk/RR support together with structure (or confirmed CHoCH + "
            "momentum / liquidity), invalidation is clean and conflict LOW (not from AVOID); the specialist board "
            "(patterns, HTF, LTF, volatility, manipulation, false confirmation, historian) not against: fewer than 3 "
            "of them opposing with data, or no more opposing than supporting; the gates must hold on 2+ "
            "evaluations, live acceptance and a new closed M1 when enabled, with a configurable hold (default 60 s); "
            "the Final Inspector approves the product (else WAIT with its defects); once per setup. "
            "The board's best proofs join the reasons and its warnings the risk notes. Otherwise: a temporary block "
            "(news, "
            "spread, stale data, volatility) or poor data -> WAIT; another block -> AVOID; core agents still "
            "needing data, with fewer than 2 opposing -> WAIT; score < 40 -> AVOID; "
            "< CONFIRMATION_WAIT_SCORE -> AVOID with 2+ core agents opposing, else WAIT; else WAIT. Final confidence "
            "= 70% of the core agents' weighted confidence + 30% data quality - conflict (MEDIUM 5, HIGH 15).",
    output={"finalDecision": "ENTER NOW | WAIT | AVOID | INVALIDATED | CANCELLED | EXPIRED | MISSED_MOVE",
            "finalScore": "0-100", "finalConfidence": "0-100", "mainReasons": "[str]", "riskNotes": "[str]",
            "agentSummary": "{agent: text}", "manualActionText": "str", "telegramPriority": "HIGH | MEDIUM | LOW",
            "shouldNotifyTelegram": "bool (set by the dedup rules)", "gatesPassed": "bool", "failedGates": "[str]",
            "failedKeys": "[str]: the failed gates' keys (GATE_KEYS)",
            "board": "{agent: SUPPORT | AGAINST | NEUTRAL}: every agent's stance, for the ledger"},
    recommendations=("SUPPORT_ENTRY", "WAIT", "AVOID", "INVALIDATE"),
)
BOARD = ("manipulation", "intermarket", "patterns", "htf", "historian", "ltf", "falseConfirm",  # by weight of proof
         "volatility")
CRITICAL = ("priceAction", "marketStructure", "riskReward")  # "all critical agents agree" in the 75-84 band
MISSED_R = 2.0  # beyond 1R: no ENTER (too far), a pullback may still come; at 2R (or TP1 traded) the move is gone
CHECK = {"NEWS_DATA_UNAVAILABLE": "News calendar unavailable: check high-impact USD news yourself before entering.",
         "SPREAD_NOT_JUDGED": "Spread not judged yet (no baseline): check the spread in MT5 before entering."}
HOLD_MS = 2000  # the gates must hold this long (2+ evaluations) before ENTER NOW: one odd tick confirms nothing
TEMPORARY = {"HIGH_IMPACT_NEWS", "ABNORMAL_SPREAD", "MARKET_STALE", "EXTREME_VOLATILITY", "AGENT_ERROR"}
OK_TOUCH = ("EDGE_TOUCH", "CLEAN_TOUCH", "DEEP_TOUCH")
LOOK = {"ENTER NOW": ("PASS", "SUPPORT_ENTRY", "HIGH"), "WAIT": ("CAUTION", "WAIT", "LOW"),
        "AVOID": ("FAIL", "AVOID", "MEDIUM"), "INVALIDATED": ("BLOCK", "INVALIDATE", "MEDIUM"),
        "EXPIRED": ("BLOCK", "INVALIDATE", "MEDIUM"), "MISSED_MOVE": ("BLOCK", "AVOID", "MEDIUM"),
        "CANCELLED": ("BLOCK", "AVOID", "LOW")}


def stance(x):
    if x["status"] == "NOT_APPLICABLE":
        return "NEUTRAL"
    if x["recommendation"] in ("AVOID", "INVALIDATE") or x["status"] in ("FAIL", "BLOCK"):
        return "AGAINST"
    return "SUPPORT" if x["recommendation"] == "SUPPORT_ENTRY" else "NEUTRAL"


def confidence(r, qc, cons):
    live = [k for k in CORE if r[k]["status"] != "NOT_APPLICABLE"]
    base = sum(WEIGHTS[k] * r[k]["confidence"] for k in live) / sum(WEIGHTS[k] for k in live) if live else 0
    return clamp(0.7 * base + 0.3 * qc["overallDataQuality"]
                 - {"LOW": 0, "MEDIUM": 5, "HIGH": 15}[cons["conflictLevel"]])


GATE_KEYS = ("quality", "hardBlock", "zoneTouch", "entryWindow", "requiredSweep", "requiredMss", "requiredIfvg",
             "priceAction", "ltf", "structure", "liquidity", "momentum", "riskReward", "coreSupporters", "conflict", "confidence",
             "majorRisks", "adverseHTF",
             "h4Trend", "score", "weakEvidence", "board", "alreadySent")


def gates(r, qc, cons, mem, cfg, conf, score, staff=None, setup=None, now=None):
    """The ENTER NOW gates that fail, as (key, text) (empty = all pass)."""
    zt, pa, ms, lq, mo, rk = (r[k] for k in ("zoneTouch", "priceAction", "marketStructure", "liquidity", "momentum",
                                             "riskReward"))
    st_f = ms.get("facts") or {}
    core_s = [k for k in CORE if r[k]["recommendation"] == "SUPPORT_ENTRY"]
    blocks = [k for k, x in r.items() if x["hardBlock"] and k != "invalidation"]
    allowed = ("LOW",) if cfg.max_conflict == "LOW" else ("LOW", "MEDIUM")
    crit_ok = (all(r[k]["recommendation"] == "SUPPORT_ENTRY" for k in CRITICAL)
               or (pa["recommendation"] == "SUPPORT_ENTRY" and rk["recommendation"] == "SUPPORT_ENTRY"
                   and st_f.get("chochConfirmed") and ms["status"] == "CAUTION"
                   and (mo["recommendation"] == "SUPPORT_ENTRY" or lq["recommendation"] == "SUPPORT_ENTRY")))
    near = (score >= cfg.enter_score - 10 and crit_ok
            and r["invalidation"]["status"] == "PASS" and cons["conflictLevel"] == "LOW" and mem["state"] != "AVOID")
    h4_ok = (ms["h4Trend"] != "UNKNOWN" and (
             ms["h4Trend"] != "AGAINST" or lq["reclaimConfirmed"]
             or r.get("manipulation", {}).get("manipulation") == "IN_FAVOUR"
             or (st_f.get("chochConfirmed") and (
                 ms["recommendation"] == "SUPPORT_ENTRY" or mo["recommendation"] == "SUPPORT_ENTRY"
                 or r.get("ltf", {}).get("recommendation") == "SUPPORT_ENTRY"))))
    htf = r.get("htf", {})
    direction = (setup or {}).get("direction")
    adverse_location = ((direction == "BUY" and htf.get("location") == "PREMIUM")
                        or (direction == "SELL" and htf.get("location") == "DISCOUNT"))
    adverse_htf = (htf.get("status") == "FAIL" and htf.get("htfBias") == "AGAINST_SETUP"
                   and adverse_location)
    weak = [i for i in qc["issues"] if "weak_evidence" in i and i.split(":")[0] in core_s]
    b_o = [k for k in BOARD if k in r and stance(r[k]) == "AGAINST" and not r[k]["needsMoreData"]]
    b_s = [k for k in BOARD if k in r and stance(r[k]) == "SUPPORT"]
    vote = lambda k: (staff or {}).get(k, {}).get("vote", 1)  # noqa: E731  the sheet: probation 0.5, benched 0
    core_v, bo, bs = (sum(vote(k) for k in x) for x in (core_s, b_o, b_s))
    st = setup or {}
    window_ok = ((st.get("notBefore") is None or (now is not None and now >= st["notBefore"]))
                 and (st.get("notAfter") is None or (now is not None and now <= st["notAfter"])))
    sweep_ok = (st.get("requiredSweep") is None
                or bool((lq.get("facts") or {}).get("requiredSweepConfirmed")))
    mss_ok = (not st.get("requireMss") or (
        bool(st_f.get("chochConfirmed")) and "displacement" in (r["priceAction"].get("signals") or [])))
    ifvg_ok = (st.get("requiredIfvgLevel") is None
               or bool((pa.get("facts") or {}).get("requiredFvgInversionConfirmed")))
    checks = (
        (qc["qualityOk"], f"data quality not OK ({qc['overallDataQuality']}/100"
                          + (f"; {qc['issues'][0]}" if qc["issues"] else "") + ")"),
        (not blocks, "blocked by " + ", ".join(f"{k} ({', '.join(r[k]['riskFlags']) or r[k]['summary']})"
                                              for k in blocks)),
        (zt["touchQuality"] in OK_TOUCH and zt["status"] != "FAIL", f"zone interaction: {zt['summary']}"),
        (window_ok, "outside the setup's explicit entry time window"),
        (sweep_ok, "setup's required liquidity level has not been swept and reclaimed after the zone touch"),
        (mss_ok, "setup requires closed M1/M5 MSS plus a displacement candle; both are not confirmed"),
        (ifvg_ok, "setup's opposing FVG has not been body-closed beyond its required IFVG boundary"),
        (pa["status"] == "PASS", f"price action not confirmed ({pa['status']} {pa['score']}: {pa['summary']})"),
        (r.get("ltf", {}).get("status") != "FAIL",
         f"LTF alignment failed ({r.get('ltf', {}).get('summary', 'not available')})"),
        (ms["structureBias"] != "AGAINST_SETUP" and ms["status"] not in ("FAIL", "BLOCK"),
         f"market structure against the setup ({ms['summary']})"),
        (lq["status"] in ("PASS", "CAUTION"), f"liquidity against the setup ({lq['summary']})"),
        (mo["status"] in ("PASS", "CAUTION") and mo["momentumBias"] != "AGAINST_SETUP",
         f"momentum not acceptable ({mo['summary']})"),
        (rk["status"] == "PASS", f"risk/RR not acceptable ({rk['summary']})"),
        (core_v >= cfg.min_core_supporters,
         f"only {core_v:g} of {len(CORE)} weighted core votes support; need {cfg.min_core_supporters} "
         f"({', '.join(core_s) or 'none'})"),
        (cons["conflictLevel"] in allowed, f"conflict {cons['conflictLevel']} between the agents"),
        (conf >= cfg.min_confidence, f"confidence {conf} below {cfg.min_confidence}"),
        (not cons["majorRisks"], "major risks: " + ", ".join(cons["majorRisks"])),
        (not adverse_htf, "HTF veto: higher-timeframe report FAILS, H4 bias is against and the zone is in adverse "
         + ("premium for BUY" if (setup or {}).get("direction") == "BUY" else "discount for SELL")),
        (h4_ok, "H4 trend is unknown or against the setup without a liquidity reclaim or confirmed CHoCH"),
        (score >= cfg.enter_score or near, f"score {score} below {cfg.enter_score}"
         + (f" (from {cfg.enter_score - 10} only when price action, risk/RR and structure or CHoCH+momentum support, "
            "invalidation is clean and conflict LOW)"
            if score >= cfg.enter_score - 10 else "")),
        (not weak, "weak evidence behind: " + ", ".join(i.split(":")[0] for i in weak)),
        (bo < 3 or bo <= bs, "the specialist board is against: "
         + "; ".join(f"{k} ({r[k]['summary']})" for k in b_o)),
        (not mem["enterSent"], "ENTER NOW was already sent for this setup"))
    return [(key, text) for key, (ok, text) in zip(GATE_KEYS, checks, strict=True) if not ok]


def live_acceptance(setup, g, bid, ask, m5):
    """Watch-monitor acceptance, mirrored into BUY geometry. Missing inputs fail closed."""
    if bid is None or ask is None or bid <= 0 or ask < bid or len(m5) < 2:
        return False
    a = atr(m5)
    risk = abs(g.entry - g.inv)
    if a <= 0 or risk <= 0:
        return False
    mid = (bid + ask) / 2
    tolerance = {"XAUUSD": 0.1, "XAGUSD": 0.02}.get(setup["symbol"], max(mid * 0.0001, 0.00001))
    buffer = min(max(tolerance, 0.5 * a), 0.35 * risk)
    margin = max(tolerance, min(0.25 * a, 0.2 * risk))
    protective = bid if g.s > 0 else ask
    return g.s * mid - g.entry >= buffer and g.s * protective - g.inv >= margin


def run(ctx):
    r, qc, cons, mem, cfg, now = (ctx[k] for k in ("reports", "qc", "consensus", "memory", "cfg", "now"))
    zt, inv, rk = r["zoneTouch"], r["invalidation"], r["riskReward"]
    score, conf = cons["confidenceAdjustedScore"], confidence(r, qc, cons)
    setup = ctx["setup"]
    if setup.get("notAfter") is not None and now > setup["notAfter"]:
        return decide(ctx, "EXPIRED", 0, conf, ["the setup's explicit entry time window ended"])
    if inv["invalidated"] and inv["confidence"] >= 80:
        return decide(ctx, "EXPIRED" if inv["invalidationType"] == "EXPIRED" else "INVALIDATED", 0, conf,
                      [inv["reason"]])
    if zt["touchQuality"] == "MISSED_MOVE":
        return decide(ctx, "MISSED_MOVE", score, conf, zt["evidenceAgainst"][:1])
    if not zt["touched"]:
        return decide(ctx, "WAIT", 0, conf, ["the zone has not been touched yet"])
    if rk["distanceR"] is not None and rk["distanceR"] >= MISSED_R and rk["lateOnClose"] == "EXTREME":
        return decide(ctx, "MISSED_MOVE", score, conf,
                      [f"price ran {rk['distanceR']:.2f}R beyond the zone without a confirmed entry"])
    if inv["invalidated"]:
        return decide(ctx, "WAIT", score, conf, [f"possible invalidation, not confirmed: {inv['reason']}"])
    if zt["touchQuality"] == "ZONE_CONSUMED":
        return decide(ctx, "AVOID", score, conf, zt["evidenceAgainst"][:1])
    found = gates(r, qc, cons, mem, cfg, conf, score, ctx.get("staff"), ctx["setup"], now)
    if cfg.live_acceptance and not live_acceptance(setup, ctx["geo"], ctx["bid"], ctx["ask"], ctx["m5"]):
        found.append(("liveAcceptance", "waiting for live acceptance beyond entry and a safe risk margin"))
    failed, keys = [t for _, t in found], [k for k, _ in found]
    if not failed:
        closed = [b[0] for b in ctx["m1"] if b[0] + MIN <= now]
        latest = closed[-1] if closed else None
        bar_ok = (not cfg.require_new_m1 or (latest is not None and mem.get("gateBar") is not None
                                             and latest > mem["gateBar"]))
        held = mem["gateSince"] is not None and now - mem["gateSince"] >= cfg.hold_ms and bar_ok
        insp = ctx.get("inspection")
        if held and insp and not insp["approved"]:  # the controller found a defect: repaired as WAIT
            return decide(ctx, "WAIT", score, conf, [f"the Final Inspector sent ENTER NOW back: {x}"
                                                     for x in insp["defects"][:2]],
                          failed=[f"Final Inspector: {x}" for x in insp["defects"]], keys=["inspector"])
        if held:
            supporters = sorted((k for k in CORE if r[k]["recommendation"] == "SUPPORT_ENTRY"),
                                key=lambda k: -WEIGHTS[k])
            board = [r[k]["evidenceFor"][0] for k in BOARD if k in r and stance(r[k]) == "SUPPORT"
                     and r[k]["evidenceFor"]][:2]
            return decide(ctx, "ENTER NOW", score, conf, [r[k]["evidenceFor"][0] for k in supporters
                                                          if r[k]["evidenceFor"]][:4] + board, passed=True)
        return decide(ctx, "WAIT", score, conf, ["confirmations must hold " + str(cfg.hold_ms // 1000) + " s"
                                               + (" and a new closed M1 candle" if cfg.require_new_m1 else "")
                                               + " before ENTER NOW"],
                      passed=True)
    blocks = [k for k, x in r.items() if x["hardBlock"] and k != "invalidation"]
    core_o = [k for k in CORE if r[k]["recommendation"] == "AVOID" or r[k]["status"] in ("FAIL", "BLOCK")]
    young = [k for k in CORE if r[k]["needsMoreData"]]
    if not qc["qualityOk"]:
        decision = "WAIT"
    elif blocks:
        decision = "WAIT" if all(set(r[k]["riskFlags"]) <= TEMPORARY for k in blocks) else "AVOID"
    elif young and len(core_o) < 2:  # insufficient data is a reason to wait, not a verdict on the setup
        decision = "WAIT"
    elif score < 40 or (score < cfg.wait_score and len(core_o) >= 2):
        decision = "AVOID"
    else:
        decision = "WAIT"
    return decide(ctx, decision, score, conf, failed[:3], failed=failed, keys=keys)


def decide(ctx, decision, score, conf, reasons, passed=False, failed=(), keys=()):
    r, st, g, cons = ctx["reports"], ctx["setup"], ctx["geo"], ctx["consensus"]
    d, rk = st["digits"], r["riskReward"]
    status, rec, priority = LOOK[decision]
    notes = []
    if decision == "ENTER NOW":
        word = "Ask" if g.s > 0 else "Bid"
        notes.append(f"Do not chase: skip it if the {word} is {'above' if g.s > 0 else 'below'} "
                     f"{fmt(rk['chaseLimit'], d)} (0.25R past this price)")
        notes += [x for k in CORE for x in r[k]["evidenceAgainst"][:1]][:2]
        notes += [x for k in BOARD if k in r for x in r[k]["evidenceAgainst"][:1]][:2]
        seen_flags = [f for k in ("news", "spread", "session") for f in r.get(k, {}).get("riskFlags", ())]
        notes += [CHECK[f] for f in dict.fromkeys(seen_flags) if f in CHECK]
    else:
        notes += [SEVERE[f] for f in cons["majorRisks"] if f in SEVERE][:2]
    notes.append("Rule-based multi-agent check, not a guarantee: the decision and the order are yours.")
    tps = " · ".join(f"TP{i} {fmt(t, d)}" for i, t in enumerate(st["takeProfits"], 1))
    action = {
        "ENTER NOW": f"Manual MT5 entry only: {st['direction']} {st['symbol']} at market while the "
                     f"{'Ask' if g.s > 0 else 'Bid'} is {'at or below' if g.s > 0 else 'at or above'} "
                     f"{fmt(rk.get('chaseLimit'), d)}; SL {fmt(st['stopLoss'], d)}; {tps}. The bot places no order.",
        "WAIT": "No manual entry yet: wait for the next message.",
        "AVOID": "Do not enter this setup now.",
        "MISSED_MOVE": "Do not chase: the move left without a confirmed entry.",
    }.get(decision, "Do not enter: the setup is over.")
    return report(SPEC, status, 0 if decision in ("INVALIDATED", "EXPIRED") else score, conf,
                  evidence_for=reasons if decision == "ENTER NOW" else [],
                  evidence_against=[] if decision == "ENTER NOW" else list(reasons), flags=cons["majorRisks"],
                  hard_block=status == "BLOCK", summary=f"{decision}: " + ("; ".join(reasons[:2]) or "-"),
                  recommendation=rec, finalDecision=decision, finalScore=0 if decision in ("INVALIDATED", "EXPIRED")
                  else score, finalConfidence=conf, mainReasons=list(reasons), riskNotes=notes,
                  agentSummary={k: f"{x['status']} {x['score']} — {x['summary']}" for k, x in r.items()},
                  manualActionText=action, telegramPriority=priority, shouldNotifyTelegram=False, gatesPassed=passed,
                  failedGates=list(failed), failedKeys=list(keys), board={k: stance(x) for k, x in r.items()})


def cancelled(setup, reason):
    """The Final Decision Agent's answer for a setup the operator cancelled (clear_v6, a new analysis): no market data
    is needed to cancel."""
    return report(SPEC, "BLOCK", 0, 100, evidence_against=[reason], hard_block=True, summary=f"CANCELLED: {reason}",
                  recommendation="AVOID", finalDecision="CANCELLED", finalScore=0, finalConfidence=100,
                  mainReasons=[reason], riskNotes=["Do not enter this setup."], agentSummary={},
                  manualActionText="Do not enter: the setup was cancelled.", telegramPriority="LOW",
                  shouldNotifyTelegram=False, gatesPassed=False, failedGates=[], failedKeys=[], board={})
