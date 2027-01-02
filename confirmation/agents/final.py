"""Agent 12 · Final Decision: the chief quality controller and the only agent that sets finalDecision."""
from core import atr

from ..contract import CORE, MIN, NEVER, SEVERE, Spec, clamp, fmt, report, up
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
evidence is weak or based on assumptions; the confirmation rests on only one agent. A confirmation must be real: a
chop or a drift after the zone is not an entry, a major false-confirmation proof (the push erased, an opposite
engulfing, a close back into the zone) vetoes it, an HTF obstacle right before TP1 blocks it, a history that has no
edge over a random walk blocks it, and after a losing day the next entry must be much stronger.
You may allow ENTER NOW only when: the zone was touched properly; price action supports the entry; structure
supports or at least does not oppose; liquidity supports or is neutral; momentum is acceptable; RR is valid; there
is no hard invalidation; the score is above the threshold; confidence is acceptable; risk notes are included.
If uncertain return WAIT; weak, AVOID; clearly invalid, INVALIDATED; price moved too far, MISSED_MOVE.""",
    inputs=("setup", "geo", "reports", "qc", "consensus", "memory", "cfg", "now", "inspection", "staff", "bid", "ask", "m1", "m5",
            "daily"),
    forbidden=NEVER[:2] + NEVER[3:] + ("ignore a hard invalidation", "confirm from a single agent",
                                       "give ENTER NOW twice for one setup"),
    scoring="In order: invalidated (confidence >= 80) -> INVALIDATED / EXPIRED; TP1 traded after the touch -> "
            "MISSED_MOVE; not touched -> WAIT; price >= 2R beyond the zone live and > 1R on the last close -> "
            "MISSED_MOVE; zone consumed -> AVOID. ENTER NOW needs every gate: data quality OK; no hard block; a proper "
            "touch; price action PASS; structure not against; liquidity PASS / CAUTION; momentum acceptable, not "
            "against; a real reaction: WITH_SETUP, never CHOP (a chop is no confirmation), NEUTRAL away from the "
            "zone only on a controlled pullback off the extreme (CONFIRMATION_NO_CHOP_ENTRY); no major "
            "false-confirmation proof (2 points: the push erased at the extreme, an opposite engulfing, a close back "
            "into the zone; CONFIRMATION_NO_FALSE_PROOF); no HTF obstacle closer than CONFIRMATION_MIN_OBSTACLE_R "
            "before TP1; a history with an edge over the random walk on CONFIRMATION_MIN_ANALOGS+ decided turns "
            "(CONFIRMATION_MIN_HIST_EDGE); after CONFIRMATION_COOL_DOWN_AFTER lost ENTER NOWs today, the score >= "
            "ENTER + CONFIRMATION_COOL_DOWN_SCORE and conflict LOW; Risk/RR PASS; the entry at the live price still "
            "gives CONFIRMATION_MIN_LIVE_RR to the last TP (the move may have run: a market entry is measured from "
            "this price); "
            "CONFIRMATION_MIN_CORE_SUPPORTERS (default 2) of the 5 core agents supporting; conflict within "
            "CONFIRMATION_MAX_CONFLICT_LEVEL and never HIGH; confidence >= CONFIRMATION_MIN_CONFIDENCE; no major "
            "risk; against the H4 trend only with a confirmed liquidity reclaim, manipulation in favour or confirmed "
            "CHoCH backed by structure / momentum / LTF; the institution left a footprint at the level: an "
            "institutional weight >= CONFIRMATION_MIN_FOOTPRINTS (a major footprint - absorption, displacement, an "
            "imbalance, a stop run and reclaim, a defended level - counts 2, a minor one 1); a hard HTF veto applies "
            "when HTF is FAIL, H4 bias is "
            "against and the zone is in adverse premium (BUY) / discount (SELL); no weak evidence; score >= "
            "CONFIRMATION_ENTER_SCORE, or >= "
            "ENTER - 10 when price action and risk/RR support together with structure (or confirmed CHoCH + "
            "momentum / liquidity), invalidation is clean and conflict LOW (not from AVOID); the specialist board "
            "(patterns, HTF, LTF, volatility, manipulation, false confirmation, historian) not against: fewer than 3 "
            "of them opposing with data, or no more opposing than supporting; the gates must hold on 2+ "
            "evaluations, live acceptance and a new closed M1 when enabled, with a configurable hold (default 60 s); "
            "the Final Inspector approves the product (else WAIT with its defects); once per setup. In the hybrid "
            "profile (CONFIRMATION_PROFILE=hybrid) the magnet map decides the way in: a free way to the target (no M5+ "
            "level in it) enters at once (entry A); with magnets in the way the pull-back must be consumed (a share of "
            "the push given back, CONFIRMATION_MIN_RETEST_PCT) and held (no M5 close through the zone), and the second "
            "leg must close beyond the pull-back on >= CONFIRMATION_MIN_RESUMPTION_VOL of the average M1 volume (entry "
            "B) - the return to the origin is eaten by the wait, not by the position. "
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
            "entryA": "bool: the early sweep entry holds now (its own message, not ENTER NOW)",
            "entryMode": "A (a free way in) | B (the pull-back consumed and resumed) | -",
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
AT_ZONE_R = 0.25  # up to this far beyond the near edge the level itself is the reason; farther, the reaction must prove it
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
             "priceAction", "ltf", "structure", "liquidity", "momentum", "reaction", "institution", "magnets",
             "resumption", "riskReward", "liveRR",
             "falseProof", "htfObstacle", "histEdge", "coreSupporters", "conflict", "confidence", "majorRisks",
             "adverseHTF", "h4Trend", "score", "weakEvidence", "board", "coolDown", "alreadySent")


def controlled_pullback(g, m1, m5):
    """BUY terms: the last closed M1 closed with a pullback (not pressing a new extreme), price is off the reaction's
    extreme toward the zone and still holds outside it. Away from the zone a late entry is only real on such a pullback:
    an entry at a fresh extreme is chasing, and the next candle can be the turn (18 Dec BTCUSD SELL, 12:00 NY)."""
    if g is None or len(m1) < 3:
        return False
    last = m1[-1]
    peak = max(b[2] for b in m1[-6:])
    a5 = atr(m5) if len(m5) >= 10 else 0.0
    return (not up(last)) and last[4] > g.near and peak - last[4] >= max(0.25 * a5, 0.1 * g.risk)


def sweep_reversal(r, setup):
    """A sweep setup whose own proofs are all in (sweep + reclaim, MSS, displacement, M1 with it). At such a turn M15
    and M5 still point the old way, so the LTF alignment veto would only pass once the entry is gone."""
    return bool((setup or {}).get("requiredSweep") is not None
                and (r.get("liquidity", {}).get("facts") or {}).get("requiredSweepConfirmed")
                and (r.get("marketStructure", {}).get("facts") or {}).get("chochConfirmed")
                and "displacement" in (r.get("priceAction", {}).get("signals") or [])
                and (r.get("ltf", {}).get("timeframes") or {}).get("M1") == "WITH")


# Entry A has its own short list: only these ENTER NOW gates can stop it. No quorum, score, MSS, M15/M5 or momentum.
EARLY_GATES = {"quality", "hardBlock", "zoneTouch", "entryWindow", "requiredSweep", "requiredIfvg", "falseProof",
               "adverseHTF", "coolDown", "alreadySent"}


def early_entry(r, setup, keys, ask, bid):
    """Entry A: a sweep setup just after its reclaim, while the price still gives the minimum RR to TP1."""
    top = (r.get("riskReward") or {}).get("maxEntry")
    buy = (setup or {}).get("direction") == "BUY"
    price = ask if buy else bid
    signals = set((r.get("priceAction") or {}).get("signals") or ())
    return bool(setup.get("requiredSweep") is not None and top is not None and price is not None
                and not EARLY_GATES & set(keys)
                and (price <= top if buy else price >= top)
                and (r.get("invalidation") or {}).get("status") == "PASS"
                and "reclaim" in signals and signals & {"rejection", "displacement"}
                and (r.get("ltf", {}).get("timeframes") or {}).get("M1") in ("WITH", "MIXED"))


# The ENTER NOW gates each setup type (sent by the analysis) must pass; every other gate only advises. A setup
# without a type keeps all of them. A gate missing here cannot stop that type.
_COMMON = {"quality", "hardBlock", "zoneTouch", "entryWindow", "requiredSweep", "requiredMss", "requiredIfvg",
           "priceAction", "riskReward", "liveRR", "falseProof", "majorRisks", "coolDown", "alreadySent",
           "liveAcceptance"}
PROFILES = {"sweep": _COMMON | {"liquidity", "adverseHTF"},                   # reversal after a liquidity grab
            "retest": _COMMON | {"structure", "momentum", "h4Trend", "htfObstacle"}}  # continuation with the trend


def by_type(found, setup, cons):
    """(the gates that block, the ones that only advise) for this setup's type."""
    need = PROFILES.get((setup or {}).get("setupType") or "")
    if need is None:
        return found, []
    if set(cons.get("majorRisks") or ()) <= {"LTF_ALL_AGAINST"}:  # timing alignment only: advice for a typed setup
        need = need - {"majorRisks"}
    return [x for x in found if x[0] in need], [x for x in found if x[0] not in need]


def gates(r, qc, cons, mem, cfg, conf, score, staff=None, setup=None, now=None, geo=None, m1=(), m5=(), daily=0):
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
    # --- real confirmation: the reaction, the devil's advocate, the wall before TP1, the base rate, a losing day ---
    mo_f = mo.get("facts") or {}
    fc_f = (r.get("falseConfirm") or {}).get("facts") or {}
    major = [x for x in fc_f.get("majorProofs") or () if cfg.no_false_proof]
    hist = r.get("historian") or {}
    rate, base, analogs = hist.get("hitRateTP1"), hist.get("randomBaseline"), hist.get("analogs") or 0
    near_r, lost_today = htf.get("nearestObstacleR"), int(daily or 0)
    away = rk.get("distanceR") is not None and rk["distanceR"] > AT_ZONE_R
    pullback = bool(mo_f.get("pullback")) or controlled_pullback(geo, m1, m5)
    if not cfg.no_chop_entry or mo["momentumBias"] == "WITH_SETUP":
        reaction_ok = True
    elif mo["momentumBias"] == "AGAINST_SETUP":
        reaction_ok = False
    elif mo["momentumBias"] == "CHOP":  # never: a chop is not a confirmation, at the zone or away from it
        reaction_ok = pullback
    else:  # NEUTRAL: a drift is acceptable at the zone; away from it only on a controlled pullback off the extreme
        reaction_ok = not away or pullback
    inst = r.get("institution") or {}
    inst_w = inst.get("weight") if isinstance(inst.get("weight"), (int, float)) else 0
    # The magnet map (CONFIRMATION_PROFILE=hybrid): a free way in enters at once; a way with magnets must first eat its
    # own pull-back - the return to the origin that used to take the profit back after ENTER NOW.
    hybrid = getattr(cfg, "profile", "zone") == "hybrid"
    mg = r.get("magnets") or {}
    mg_f = mg.get("facts") or {}
    mg_count = int(mg_f.get("forward") or 0)
    free_way = bool(mg.get("freePath"))
    way_ok = (not hybrid) or free_way or (bool(mg.get("consumed")) and bool(mg.get("held")))
    vol_ok = mg.get("resumptionVol") is None or mg.get("resumptionVol") >= cfg.min_resumption_vol
    resume_ok = (not hybrid) or free_way or (bool(mg.get("resumed")) and vol_ok)
    inst_ok = cfg.min_footprints <= 0 or inst_w >= cfg.min_footprints  # the institution leaves footprints or it is not here
    live_last = (rk.get("rrEstimate") or {}).get("last")
    live_rr = cfg.min_live_rr <= 0 or live_last is None or live_last >= cfg.min_live_rr  # market entry, not the plan
    obstacle_ok = (cfg.min_obstacle_r <= 0 or near_r is None or near_r >= cfg.min_obstacle_r)
    hist_ok = (cfg.min_hist_edge <= 0 or rate is None or base is None or analogs < cfg.min_analogs
               or rate >= base + cfg.min_hist_edge)
    cool_ok = (cfg.cool_down_after <= 0 or lost_today < cfg.cool_down_after
               or (score >= cfg.enter_score + cfg.cool_down_score and cons["conflictLevel"] == "LOW"))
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
        (r.get("ltf", {}).get("status") != "FAIL" or sweep_reversal(r, setup),
         f"LTF alignment failed ({r.get('ltf', {}).get('summary', 'not available')})"),
        (ms["structureBias"] != "AGAINST_SETUP" and ms["status"] not in ("FAIL", "BLOCK"),
         f"market structure against the setup ({ms['summary']})"),
        (lq["status"] in ("PASS", "CAUTION"), f"liquidity against the setup ({lq['summary']})"),
        (mo["status"] in ("PASS", "CAUTION") and mo["momentumBias"] != "AGAINST_SETUP",
         f"momentum not acceptable ({mo['summary']})"),
        (reaction_ok, f"no real reaction to confirm ({mo['summary']}): "
         + ("a chop is not an entry; wait for an impulse with the setup, or for a pullback off the extreme that "
            "holds" if mo["momentumBias"] != "AGAINST_SETUP" else "the momentum is still against the setup")),
        (inst_ok, f"no institutional footprint at the level (weight {inst_w:g} of {cfg.min_footprints}): "
                  + "; ".join(inst.get("footprints") or ())
                  + ("" if inst.get("footprints") else "nothing shows the institution is here - this is retail noise, "
                                                       "not a confirmation")),
        (way_ok, f"{mg_count} magnet(s) stand between this price and the target (nearest "
                 f"{fmt(mg.get('nearestForwardR'), 2)}R) and the pull-back is not consumed yet: "
                 + (mg.get("pullback") or "wait for the pull-back to be eaten before the entry")),
        (resume_ok, "the pull-back is consumed and holds, but the second leg has not closed yet: "
                    + (mg.get("pullback") or "wait for the M1 close beyond the pull-back on volume")),
        (rk["status"] == "PASS", f"risk/RR not acceptable ({rk['summary']})"),
        (live_rr, f"an entry at this price gives only {fmt((rk.get('rrEstimate') or {}).get('last'), 2)}R to "
                  f"TP{len(st.get('takeProfits') or ())} (need {cfg.min_live_rr:g}R): the move already ran - do not "
                  "enter at market, wait for a pullback"),
        (not major, "the devil's advocate proved the confirmation fake: " + ", ".join(major)
         + " (the push was undone: do not enter it)"),
        (obstacle_ok, "a HTF obstacle stands only " + fmt(near_r, 2) + "R before TP1; need "
         + f"{cfg.min_obstacle_r:g}R of room"),
        (hist_ok, "history gives no edge: TP1 came before the SL in " + f"{(rate or 0):.0%} of {analogs} past turns, "
         + f"a random walk gives {(base or 0):.0%} (need +{cfg.min_hist_edge:.0%})"),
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
        (cool_ok, f"{lost_today} ENTER NOW lost today: the next one needs score >= "
                  f"{cfg.enter_score + cfg.cool_down_score} and LOW conflict"),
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
    found = gates(r, qc, cons, mem, cfg, conf, score, ctx.get("staff"), ctx["setup"], now, ctx["geo"], ctx["m1"],
                  ctx["m5"], ctx.get("daily") or 0)
    if cfg.live_acceptance and not live_acceptance(setup, ctx["geo"], ctx["bid"], ctx["ask"], ctx["m5"]):
        found.append(("liveAcceptance", "waiting for live acceptance beyond entry and a safe risk margin"))
    found, advice = by_type(found, setup, cons)
    ctx_advice = [t for _, t in advice]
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
                                                          if r[k]["evidenceFor"]][:4] + board, passed=True, advice=ctx_advice)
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
    early = (cfg.entry_a and decision == "WAIT"
             and early_entry(r, setup, keys, ctx["ask"], ctx["bid"]))
    return decide(ctx, decision, score, conf, failed[:3], failed=failed, keys=keys, early=early)


def decide(ctx, decision, score, conf, reasons, passed=False, failed=(), keys=(), early=False, advice=()):
    r, st, g, cons = ctx["reports"], ctx["setup"], ctx["geo"], ctx["consensus"]
    d, rk = st["digits"], r["riskReward"]
    status, rec, priority = LOOK[decision]
    mg = r.get("magnets") or {}
    mode = "A" if mg.get("freePath") else "B" if mg.get("resumed") else "-"
    notes = []
    if decision == "ENTER NOW":
        word = "Ask" if g.s > 0 else "Bid"
        notes.append(f"Do not chase: skip it if the {word} is {'above' if g.s > 0 else 'below'} "
                     f"{fmt(rk['chaseLimit'], d)} (0.25R past this price)")
        notes += [x for k in CORE for x in r[k]["evidenceAgainst"][:1]][:2]
        notes += [x for k in BOARD if k in r for x in r[k]["evidenceAgainst"][:1]][:2]
        seen_flags = [f for k in ("news", "spread", "session") for f in r.get(k, {}).get("riskFlags", ())]
        notes += [CHECK[f] for f in dict.fromkeys(seen_flags) if f in CHECK]
        notes += [f"Kundër (vetëm këshillë për këtë lloj setup-i): {x}" for x in advice[:5]]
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
                  failedGates=list(failed), failedKeys=list(keys), board={k: stance(x) for k, x in r.items()},
                  entryMode=mode if decision == "ENTER NOW" else "-", entryA=bool(early))


def cancelled(setup, reason):
    """The Final Decision Agent's answer for a setup the operator cancelled (clear_v6, a new analysis): no market data
    is needed to cancel."""
    return report(SPEC, "BLOCK", 0, 100, evidence_against=[reason], hard_block=True, summary=f"CANCELLED: {reason}",
                  recommendation="AVOID", finalDecision="CANCELLED", finalScore=0, finalConfidence=100,
                  mainReasons=[reason], riskNotes=["Do not enter this setup."], agentSummary={},
                  manualActionText="Do not enter: the setup was cancelled.", telegramPriority="LOW",
                  shouldNotifyTelegram=False, gatesPassed=False, failedGates=[], failedKeys=[], board={}, entryMode="-", entryA=False)
