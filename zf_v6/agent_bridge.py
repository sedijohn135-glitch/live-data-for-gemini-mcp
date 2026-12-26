"""Integration bridge running ALL 32 confirmation agents + Supervisor on shared facts (Phase 5B.5/5B.6).

Preserves for EVERY original agent:
  - raw_status, raw_score, raw_flags, raw_evidence
  - canonical_status, canonical_evidence
  - effective_status, policy_classification, override_reason, blocking_effect

Fixes from Phase 5A:
  - No critical raw flag disappears silently when canonical SharedMarketFacts replace an agent result!
  - Explicitly classifies: AGAINST_H4_TREND, NO_HTF_CONFLUENCE, HTF_DATA_LIMITED, SL_VERY_WIDE,
    STOP_HUNT_AGAINST, EXTREME_VOLATILITY, STRONG_OPPOSITE_PATTERN, FALSE_CONFIRMATION, LIQUIDITY_TRAP_CONFIRMED.
  - NO blanket exemption of retracement models from FALSE_CONFIRMATION! Only minor non-structural
    notes remain advisory during a valid retracement; PUSH_ERASED / OPPOSITE_ENGULFING / BACK_INTO_ZONE
    structural failures block ALL models.
  - Applicability-aware QC: inspects actual qc issues (SCHEMA, HALLUCINATION, UNSUPPORTED_BLOCK,
    AGENT_ERROR, CONTRADICTION) while separating irrelevant legacy advisory penalties!
  - Wires supervisor.stuck(), supervisor.line(), supervisor.spot_check(), and post-mortem helper.
"""
from confirmation import config as conf_cfg
from confirmation.agents import (
    AFTER,
    SPECIALISTS,
    consensus,
    intake,
    metrics,
    quality,
    supervisor,
    zone_touch,
)
from confirmation.contract import MIN, geo
from confirmation.orchestrator import call
from core import aggregate, bucket
from old import flip

from . import POLICY_VERSION
from .market_feed import Bar
from .policy import AGENT_OWNERSHIP_MATRIX

# Explicit policy disposition for all 9 forensic flags (Phase 5B.5)
FLAG_POLICY: dict[str, tuple[str, str]] = {
    "AGAINST_H4_TREND": ("MODEL_DEPENDENT", "HTF alignment audited via live_htf & C09/Conviction gate; logged explicitly, never erased."),
    "NO_HTF_CONFLUENCE": ("ADVISORY", "Multi-TF confluence warning; does not override explicit locked ILOS thesis + live_htf."),
    "HTF_DATA_LIMITED": ("TEMPORARY_WAIT", "Legacy 50-bar H4 window note; live_htf checks broker D1/H4 availability explicitly."),
    "SL_VERY_WIDE": ("ADVISORY", "Legacy >4R width warning; ADDITIONS 3 Rule 5 BTC/XAU dynamic SL checks enforce hard limits."),
    "STOP_HUNT_AGAINST": ("MODEL_DEPENDENT", "Active manipulation warning; blocks if Type 4/6 or unrecovered structural failure."),
    "EXTREME_VOLATILITY": ("ADVISORY", "Volatility expansion warning; spread & dynamic SL caps enforce hard protection."),
    "STRONG_OPPOSITE_PATTERN": ("ADVISORY", "Classic pattern warning; does not substitute for structural invalidation or MSS."),
    "FALSE_CONFIRMATION": ("HARD_BLOCK", "Structural failure (erased push / opposite engulfing / back inside zone) blocks ALL models."),
    "LIQUIDITY_TRAP_CONFIRMED": ("HARD_BLOCK", "Confirmed opposing liquidity trap blocks execution until cleared."),
}

# Structural false-confirm proofs that ALWAYS block even retracement models!
HARD_FALSE_CONFIRM_PROOFS = {"PUSH_ERASED", "OPPOSITE_ENGULFING", "BACK_INTO_ZONE"}
CRITICAL_QC_KINDS = {"SCHEMA", "HALLUCINATION", "UNSUPPORTED_BLOCK", "AGENT_ERROR", "CONTRADICTION"}
ADVISORY_KEYS = {"historian", "metrics", "consensus", "volatility", "patterns", "intermarket", "momentum", "ltf", "institution", "magnets"}

_SUPERVISOR_BOX: dict = {}


def _bars_to_tuples(bars: list[Bar]) -> list[tuple]:
    return [(b.open_ms, float(b.open), float(b.high), float(b.low), float(b.close), float(b.volume)) for b in bars]


def _contract_to_conf_setup(shared: dict) -> dict:
    c = shared["effective_contract"]
    ident = c["identity"]
    lv = c["original_levels"]
    col = c["collection_requirements"]
    pda = c["pda_context"]
    spec = shared["spec"]
    direction = "BUY" if ident["side"] == "LONG" else "SELL"
    tps = [float(lv["tp1"])]
    if lv.get("tp2") is not None:
        tps.append(float(lv["tp2"]))
    if lv.get("tp3") is not None:
        tps.append(float(lv["tp3"]))
    req_sweep = float(col["required_sweep_levels"][0]) if col.get("required_sweep_levels") else None
    req_ifvg = None
    opp_fvgs = shared["ifvg"].get("opposing_fvgs") or []
    if opp_fvgs:
        fg = opp_fvgs[-1]
        req_ifvg = float(fg["upper"] if ident["side"] == "LONG" else fg["lower"])
    return {
        "setupId": f"{ident['setup_id']}:v{ident['setup_version']}",
        "symbol": ident["symbol"],
        "direction": direction,
        "digits": spec.digits,
        "timestamp": ident["created_at_ms"],
        "source": "WATCH_V6_UNIFIED",
        "name": ident.get("display_label") or f"Model #{c['execution_model']['primary_entry_model']}",
        "zoneLow": float(lv["real_zone_low"]),
        "zoneHigh": float(lv["real_zone_high"]),
        "entry": float(lv["projected_entry"]),
        "stopLoss": float(lv["structural_sl"]),
        "takeProfits": tps,
        "invalidation": float(lv["invalidation_level"]),
        "timeframe": col["displacement_timeframe"],
        "momentumTrigger": None,
        "notBefore": None,
        "notAfter": ident.get("valid_until_ms"),
        "requireMss": True,
        "requiredSweep": req_sweep,
        "requiredIfvgLevel": req_ifvg,
        "pdaType": pda["pda_type"],
        "pdaRank": pda["pda_rank"],
        "unifiedV6": True,
    }


def run_unified_agents(
    shared: dict,
    *,
    daily_losses_today: int = 0,
    staff: dict | None = None,
    supervisor_box: dict | None = None,
    run_spot_check: bool = False,
) -> dict:
    """Execute real specialized confirmation agents + applicability-aware QC + Supervisor."""
    c = shared["effective_contract"]
    now = shared["snapshot_ts_ms"]
    tick = shared["tick"]
    bars = shared["bars_by_tf"]
    st = _contract_to_conf_setup(shared)
    g = geo(st)
    sup_box = supervisor_box if supervisor_box is not None else _SUPERVISOR_BOX

    cfg = conf_cfg.Config(
        enabled=True,
        mode="simulation",
        hold_ms=0,
        require_new_m1=False,
        live_acceptance=False,
        no_chop_entry=False,
        no_false_proof=True,
        min_live_rr=0.0,
        min_footprints=0,
        min_obstacle_r=0.0,
        min_hist_edge=-999.0,
        cool_down_after=99,
        profile="zone",
    )

    m1_t = _bars_to_tuples(bars.get("M1") or [])
    m5_t = _bars_to_tuples(bars.get("M5") or [])
    h1_t = _bars_to_tuples(bars.get("H1") or [])
    h4_t = _bars_to_tuples(bars.get("H4") or []) or [x for x in aggregate(h1_t, "H4") if x[0] != bucket(now, "H4")]
    d1_t = _bars_to_tuples(bars.get("D1") or []) or [x for x in aggregate(h1_t, "D1") if x[0] != bucket(now, "D1")]
    partners_t = {p: _bars_to_tuples(bs) for p, bs in (shared.get("partner_bars") or {}).items()}

    bid = float(tick.bid) if tick is not None else None
    ask = float(tick.ask) if tick is not None else None
    spread_f = float(tick.spread) if tick is not None else None
    data_age = (now - (m1_t[-1][0] + MIN)) if m1_t else None
    h4_up = (
        True if shared["live_htf"]["h4"]["bias"] == ("BULLISH" if g.s > 0 else "BEARISH")
        else (False if shared["live_htf"]["h4"]["bias"] in ("BULLISH", "BEARISH") else None)
    )

    data = {
        "setup": st, "geo": g, "now": now, "cfg": cfg,
        "bid": bid, "ask": ask, "spread": spread_f,
        "m1": [flip(b, g.s) for b in m1_t],
        "m5": [flip(b, g.s) for b in m5_t],
        "h1": [flip(b, g.s) for b in h1_t],
        "h4": [flip(b, g.s) for b in h4_t],
        "d1": [flip(b, g.s) for b in d1_t],
        "m5h": [flip(b, g.s) for b in m5_t],
        "partners": {p: [flip(b, g.s) for b in ts] for p, ts in partners_t.items()},
        "h4Up": h4_up,
        "news": shared.get("news_events"),
        "spreadBaseline": shared.get("spread_baseline"),
        "dataAgeMs": data_age,
        "maxAgeMin": cfg.max_age_min,
        "staff": staff or {},
        "daily": daily_losses_today,
        "facts": {},
    }

    raw_reports: dict[str, dict] = {}
    used: dict[str, list[str]] = {}
    facts = data["facts"]

    intake_rep = {
        "agent": intake.SPEC.name, "key": "intake", "status": "PASS", "score": 100, "confidence": 100,
        "riskFlags": [], "hardBlock": False, "needsMoreData": False,
        "evidenceFor": [f"v6.1 contract validated ({c['identity']['setup_id']} v{c['identity']['setup_version']})"],
        "evidenceAgainst": [], "summary": "v6.1 contract validation replacement for intake.py", "recommendation": "SUPPORT_ENTRY",
    }
    raw_reports["intake"] = intake_rep

    def _run(mod):
        rep = call(mod, data, used)
        raw_reports[mod.SPEC.key] = rep
        if isinstance(rep.get("facts"), dict):
            facts[mod.SPEC.key] = rep["facts"]
        return rep

    zt = _run(zone_touch)
    data["touch"] = {k: zt.get(k) for k in ("touched", "touchTime", "touchPrice", "visitStart", "touchCount", "touchQuality")}
    _run(metrics)
    for mod in SPECIALISTS:
        _run(mod)

    data["reports"] = {k: v for k, v in raw_reports.items() if k != "intake"}
    data["specs"] = {mod.SPEC.key: mod.SPEC for mod in (zone_touch, metrics, *SPECIALISTS)}
    data["available"] = {
        "m1": bool(data["m1"]), "m5": bool(data["m5"]), "h1": bool(data["h1"]),
        "h4": bool(data["h4"]), "d1": bool(data["d1"]),
        "h4Up": data["h4Up"] is not None, "news": data["news"] is not None,
        "spread": data["spread"] is not None, "spreadBaseline": data["spreadBaseline"] is not None,
        "bid": data["bid"] is not None, "ask": data["ask"] is not None,
        "dataAgeMs": data["dataAgeMs"] is not None,
    }
    data["used"] = used
    qc_rep = call(quality, data)
    raw_reports["qc"] = qc_rep
    data["qc"] = qc_rep

    cons_rep = call(consensus, data)
    raw_reports["consensus"] = cons_rep
    data["consensus"] = cons_rep

    # Applicability-aware QC filtering (Phase 5B.6):
    # Separate critical issues on required agents from irrelevant legacy advisory gaps!
    qc_raw_issues = list(qc_rep.get("issues") or [])
    qc_critical_required: list[str] = []
    qc_advisory_notes: list[str] = []
    for item in qc_raw_issues:
        # quality.py issues are strings like "[SCHEMA] agent: msg" or tuples depending on version
        if isinstance(item, (tuple, list)) and len(item) >= 4:
            a_key, kind, msg, is_crit = item[0], str(item[1]), str(item[2]), bool(item[3])
            if is_crit and a_key not in ADVISORY_KEYS and kind in CRITICAL_QC_KINDS:
                qc_critical_required.append(f"{a_key}:{kind}:{msg}")
            else:
                qc_advisory_notes.append(f"{a_key}:{kind}:{msg}")
        else:
            s_item = str(item)
            if any(f"[{k}]" in s_item or k in s_item for k in CRITICAL_QC_KINDS):
                qc_critical_required.append(s_item)
            else:
                qc_advisory_notes.append(s_item)
    # Test-injected QC critical issue support
    ext_qc = shared.get("external_facts", {}).get("critical_qc_issue")
    if isinstance(ext_qc, dict) and ext_qc.get("value"):
        qc_critical_required.append(str(ext_qc.get("detail", "critical QC issue")))

    # Supervisor checks: stuck(), line(), optional periodic spot_check()
    ev_like = {"reports": raw_reports, "qc": qc_rep, "consensus": cons_rep, "final": {"riskFlags": []}}
    stuck_now = supervisor.stuck(ev_like)
    injected_fault = shared.get("external_facts", {}).get("critical_agent_failure")
    if isinstance(injected_fault, dict) and injected_fault.get("value"):
        stuck_now["injected_fault"] = str(injected_fault.get("detail", "critical agent failure"))
    line_alert = supervisor.line(sup_box, stuck_now, now)
    spot_defects: dict = {}
    if run_spot_check:
        rec_like = {"setup": st, "spotAt": 0}
        spot_defects = supervisor.spot_check(
            sup_box, rec_like, ev_like, data, cfg, now, staff or {},
            [zone_touch, metrics, *SPECIALISTS], lambda m, _r, _s, _c, _n, _e, _st, _ctx=data: call(m, _ctx),
        )

    ownership_by_key = {a.key: a for a in AGENT_OWNERSHIP_MATRIX}
    reconciled: dict[str, dict] = {}
    safety_blocks: list[str] = []
    missing_required: list[str] = []
    advisory_notes: list[str] = []
    critical_flags: list[str] = []
    flagged_audit: list[dict] = []

    req_ctx_agents = set(c["execution_model"].get("model_parameters", {}).get("required_context_agents") or ())

    for key, owner in ownership_by_key.items():
        if key == "final":
            reconciled[key] = {
                "policy_status": owner.policy_status, "ownership": owner.ownership,
                "raw_status": "NOT_INVOKED", "raw_score": None, "raw_flags": [], "raw_evidence": [],
                "canonical_status": "DELEGATED", "canonical_evidence": ["zf_v6/unified_authority.py"],
                "effective_status": "DELEGATED_TO_UNIFIED", "policy_classification": "CANONICAL_SHARED_REPLACEMENT",
                "override_reason": "Single unified authority replaces confirmation/agents/final.py (kept for V13).",
                "blocking_effect": "DELEGATED", "note": "Superseded by zf_v6/unified_authority.py.",
            }
            continue
        if key in ("inspector", "reporter"):
            reconciled[key] = {
                "policy_status": owner.policy_status, "ownership": owner.ownership,
                "raw_status": "NOT_INVOKED", "raw_score": None, "raw_flags": [], "raw_evidence": [],
                "canonical_status": "UNIFIED_STAGE", "canonical_evidence": [f"unified_{key}"],
                "effective_status": "PENDING_AUTHORITY", "policy_classification": "CANONICAL_SHARED_REPLACEMENT",
                "override_reason": f"Replaced by unified_{key} after single FinalDecision.",
                "blocking_effect": "YES" if key == "inspector" else "NONE", "note": f"Executed by unified_{key}.",
            }
            continue
        if key in {m.SPEC.key for m in AFTER}:
            reconciled[key] = {
                "policy_status": owner.policy_status, "ownership": owner.ownership,
                "raw_status": "POST_SIGNAL_ADAPTER", "raw_score": None, "raw_flags": [], "raw_evidence": [],
                "canonical_status": "POST_SIGNAL_ACTIVE", "canonical_evidence": ["zf_v6/post_signal.py"],
                "effective_status": "POST_SIGNAL_READY", "policy_classification": "POST_SIGNAL_ONLY",
                "override_reason": "Runs post-signal via PostSignalMonitor invoking real confirmation.agents module.",
                "blocking_effect": "NONE", "note": "Real module adapter wired in zf_v6/post_signal.py.",
            }
            continue
        if key == "supervisor":
            eff = "FAIL" if stuck_now else "PASS"
            if stuck_now:
                safety_blocks.append(f"SUPERVISOR_CRITICAL_FAULT: {stuck_now}")
            reconciled[key] = {
                "policy_status": owner.policy_status, "ownership": owner.ownership,
                "raw_status": eff, "raw_score": 0 if stuck_now else 100,
                "raw_flags": ["SUPERVISOR_STUCK"] if stuck_now else [],
                "raw_evidence": [str(stuck_now)] if stuck_now else ["no AGENT_ERROR across line workers"],
                "canonical_status": eff, "canonical_evidence": [f"line_alert={bool(line_alert)}", f"spot_defects={spot_defects}"],
                "effective_status": eff, "policy_classification": "DIRECT_RUNTIME_EXECUTION",
                "override_reason": None, "blocking_effect": "HARD_BLOCK" if stuck_now else "NONE",
                "stuck": stuck_now, "line_alert": line_alert, "spot_defects": spot_defects,
                "note": "Supervisor executed stuck(), line() and spot_check diagnostics.",
            }
            continue

        rep = raw_reports.get(key) or {}
        raw_st = rep.get("status", "UNKNOWN")
        raw_score = rep.get("score")
        flags = list(rep.get("riskFlags") or [])
        raw_ev = list(rep.get("evidenceFor") or []) + list(rep.get("evidenceAgainst") or [])
        canon_st = raw_st
        canon_ev: list[str] = []
        eff_st = raw_st
        pol_cls = "DIRECT_RUNTIME_EXECUTION"
        override_reason: str | None = None
        blocking_effect = "NONE"
        note = rep.get("summary", "")

        # Surface EVERY forensic flag explicitly so NO critical raw risk disappears silently!
        for fl in flags:
            if fl in FLAG_POLICY:
                disp, rationale = FLAG_POLICY[fl]
                flagged_audit.append({"agent": key, "flag": fl, "disposition": disp, "rationale": rationale, "raw_status": raw_st})
                if fl == "LIQUIDITY_TRAP_CONFIRMED":
                    safety_blocks.append(f"LIQUIDITY_TRAP_CONFIRMED({key}): {rep.get('summary')}")
                    critical_flags.append(fl)
                    blocking_effect = "HARD_BLOCK"

        if key == "intake":
            pol_cls = "CANONICAL_SHARED_REPLACEMENT"
            override_reason = "Replaced by zf_v6/contract.py::parse_and_validate_contract()."
            canon_st = "PASS"
            canon_ev = ["v6.1 contract schema & cross-field checks passed"]
        elif key == "zoneTouch":
            pol_cls = "CANONICAL_SHARED_REPLACEMENT"
            canon_st = "PASS" if shared["zone_touched"] else "PENDING"
            eff_st = canon_st
            canon_ev = [f"zone_touched={shared['zone_touched']}"]
            override_reason = "SharedFacts boolean touch avoids outer-edge false invalidation."
            note = f"SharedFacts zone_touched={shared['zone_touched']}; raw={raw_st}."
        elif key == "priceAction":
            pol_cls = "CANONICAL_SHARED_REPLACEMENT"
            canon_st = shared["collection"]["displacement"]["status"]
            eff_st = canon_st
            canon_ev = [f"disp={canon_st}", f"ifvg={shared['ifvg']['status']}"]
            override_reason = "Canonical collection.py displacement + fvg.py IFVG authoritative."
            blocking_effect = "HARD_GATE_VIA_U13_U16"
        elif key == "marketStructure":
            pol_cls = "CANONICAL_SHARED_REPLACEMENT"
            canon_st = shared["collection"]["structure_shift"]["status"]
            eff_st = canon_st
            canon_ev = [f"post_sweep_mss={canon_st}"]
            override_reason = "Canonical collection.py non-repainting post-sweep MSS authoritative; raw flags retained."
            blocking_effect = "HARD_GATE_VIA_U14"
        elif key == "liquidity":
            pol_cls = "CANONICAL_SHARED_REPLACEMENT"
            canon_st = shared["collection"]["sweep"]["status"]
            eff_st = canon_st
            canon_ev = [f"sweep={canon_st}", f"shadow_delta={shared['collection']['sweep']['shadow_delta']['status']}"]
            override_reason = "Canonical collection.py sweep + Shadow Delta authoritative; raw flags retained."
            blocking_effect = "HARD_GATE_VIA_U11_U12"
        elif key == "riskReward":
            pol_cls = "CANONICAL_SHARED_REPLACEMENT"
            canon_st = shared["risk"]["status"]
            eff_st = canon_st
            canon_ev = [shared["risk"]["reason"]]
            override_reason = "Canonical exact Decimal zf_v6/risk.py authoritative; raw flags retained."
            blocking_effect = "HARD_GATE_VIA_U21"
        elif key == "invalidation":
            pol_cls = "CANONICAL_SHARED_REPLACEMENT"
            canon_st = shared["invalidation"]["status"]
            eff_st = canon_st
            canon_ev = [shared["invalidation"]["reason"]]
            override_reason = "Canonical evaluate_invalidation_v2 (invalidation_level, not zone outer edge)."
            blocking_effect = "HARD_GATE_VIA_U07"
        elif key == "session":
            pol_cls = "CANONICAL_SHARED_REPLACEMENT"
            canon_st = "PASS" if shared["kz_ok"] and not shared["session"].is_ny_lunch and not shared["session"].is_weekend_closed else "FAIL"
            eff_st = canon_st
            canon_ev = [f"NY={shared['session'].ny_time}", f"lunch={shared['session'].is_ny_lunch}"]
            override_reason = "Canonical DST-aware America/New_York session_state()."
            blocking_effect = "HARD_GATE_VIA_U08"
        elif key == "news":
            if "HIGH_IMPACT_NEWS" in flags:
                eff_st = "BLOCK"
                blocking_effect = "HARD_BLOCK"
                safety_blocks.append("HIGH_IMPACT_NEWS: high-impact USD news within ±30m")
                critical_flags.append("HIGH_IMPACT_NEWS")
            elif "NEWS_DATA_UNAVAILABLE" in flags:
                eff_st = "UNAVAILABLE"
                blocking_effect = "FAIL_IF_REQUIRED"
                missing_required.append("NEWS_CALENDAR_UNAVAILABLE")
                note = "News calendar unavailable (NOT treated as PASS)."
            elif "NEWS_SOON" in flags:
                eff_st = "CAUTION"
                advisory_notes.append("High-impact USD news in 30-90m.")
        elif key == "spread":
            if "ABNORMAL_SPREAD" in flags:
                eff_st = "BLOCK"
                blocking_effect = "HARD_BLOCK"
                safety_blocks.append(f"ABNORMAL_SPREAD: {rep.get('summary')}")
                critical_flags.append("ABNORMAL_SPREAD")
            elif "SPREAD_NOT_JUDGED" in flags:
                eff_st = "BASELINE_PENDING"
                blocking_effect = "FAIL_IF_STRICT_BASELINE"
                missing_required.append("SPREAD_BASELINE_PENDING")
                note = "Spread baseline <30 samples (NOT treated as NORMAL)."
            elif "WIDE_SPREAD" in flags:
                eff_st = "CAUTION"
                advisory_notes.append(f"Wide spread warning: {rep.get('summary')}")
        elif key == "feed":
            pol_cls = "CANONICAL_SHARED_REPLACEMENT"
            canon_st = "PASS" if shared["feed_reliable"] else "BLOCK"
            eff_st = canon_st
            canon_ev = list(shared["feed_issues"]) or ["feed healthy"]
            if not shared["feed_reliable"]:
                blocking_effect = "HARD_BLOCK"
                safety_blocks.append("FEED_UNRELIABLE: " + ", ".join(shared["feed_issues"]))
                critical_flags.append("MARKET_STALE")
            override_reason = "Canonical check_data_health + queue/reconnect/per-side quote checks."
        elif key == "htf":
            pol_cls = "CANONICAL_SHARED_REPLACEMENT"
            if not shared["live_htf"]["htf_available"]:
                eff_st = "UNAVAILABLE"
                canon_st = "UNAVAILABLE"
                missing_required.append("HTF_BARS_UNAVAILABLE")
                blocking_effect = "TEMP_WAIT_OR_CONVICTION_CAP"
                note = "Live D1/H4 HTF bars unavailable (NOT treated as ALIGNED!)."
            else:
                alignment = shared["live_htf"].get("live_htf_aligned")
                if alignment is True:
                    canon_st = "PASS"
                elif alignment is False:
                    # Genuine opposing HTF keeps the legacy CAUTION behavior.
                    canon_st = "CAUTION"
                else:
                    # Missing/neutral/unclear context is UNKNOWN, not opposition and
                    # not PASS. It remains a temporary wait/conviction cap.
                    canon_st = "UNKNOWN"
                    blocking_effect = "TEMP_WAIT_OR_CONVICTION_CAP"
                    note = "Live HTF alignment is UNKNOWN (missing or non-directional evidence; not opposing)."
                eff_st = canon_st
                canon_ev = [f"D1={shared['live_htf']['d1']['bias']} H4={shared['live_htf']['h4']['bias']} H1={shared['live_htf']['h1']['bias']}"]
                override_reason = "Live broker HTF structure authoritative; raw NO_HTF_CONFLUENCE retained in raw_flags."
        elif key == "manipulation":
            pol_cls = "CANONICAL_SHARED_REPLACEMENT"
            if shared["ifvg"]["type4_trap_detected"]:
                eff_st = "BLOCK"
                canon_st = "BLOCK"
                blocking_effect = "HARD_BLOCK"
                safety_blocks.append("TYPE_4_CHOCH_TRAP: break remained on wrong side of opposing FVG CE")
            elif "STOP_HUNT_AGAINST" in flags:
                eff_st = "CAUTION"
                canon_st = shared["trap"]["status"]
                advisory_notes.append(f"Manipulation warning: {rep.get('summary')}")
                override_reason = "Retained STOP_HUNT_AGAINST warning alongside canonical trap cycle."
            else:
                canon_st = shared["trap"]["status"]
                eff_st = canon_st
                canon_ev = [f"trap_phase={shared['trap']['phase']}"]
                override_reason = "Canonical trap.py + opposing FVG Type 4 check authoritative; raw status retained."
        elif key == "falseConfirm":
            # Phase 5B.5 + 6A precision rule:
            # - PUSH_ERASED, OPPOSITE_ENGULFING, and full FALSE_CONFIRMATION (3+ pts with major proof)
            #   ALWAYS hard-block ALL models (no blanket retracement exemption!).
            # - A SOLE BACK_INTO_ZONE (with neither PUSH_ERASED nor OPPOSITE_ENGULFING nor FALSE_CONFIRMATION)
            #   on a legitimate retracement model whose explicit invalidation_level is intact is CAUTION,
            #   NOT a hard block (so valid pullbacks into FVG/OTE/OB are never falsely choked!).
            fc_facts = rep.get("facts") or {}
            major = set(fc_facts.get("majorProofs") or [])
            retracement_ok = (
                bool(c["execution_model"].get("retracement_required"))
                and not shared["invalidation"]["invalidated"]
            )
            always_block_hits = sorted(major & {"PUSH_ERASED", "OPPOSITE_ENGULFING"})
            back_only = ("BACK_INTO_ZONE" in major and not always_block_hits and "FALSE_CONFIRMATION" not in flags)
            if always_block_hits or "FALSE_CONFIRMATION" in flags or ("BACK_INTO_ZONE" in major and not retracement_ok):
                eff_st = "BLOCK"
                blocking_effect = "HARD_BLOCK"
                block_items = always_block_hits or (["BACK_INTO_ZONE"] if "BACK_INTO_ZONE" in major else []) or flags
                safety_blocks.append(f"FALSE_CONFIRMATION_PROOF: {', '.join(block_items)}")
                critical_flags.append("FALSE_CONFIRMATION")
            elif back_only and retracement_ok:
                eff_st = "CAUTION"
                blocking_effect = "NONE"
                override_reason = "Sole BACK_INTO_ZONE on active retracement model with intact invalidation_level (Phase 6A)."
                advisory_notes.append("RETRACEMENT_INSIDE_ZONE_NON_INVALIDATED: sole BACK_INTO_ZONE on retracement model")
            elif major:
                eff_st = "CAUTION"
                advisory_notes.append(f"FalseConfirm non-structural note: {', '.join(sorted(major))}")
        elif key == "patterns":
            pol_cls = "MODEL_CONDITIONAL"
            if "STRONG_OPPOSITE_PATTERN" in flags:
                eff_st = "CAUTION"
                advisory_notes.append(f"STRONG_OPPOSITE_PATTERN: {rep.get('summary')}")
            else:
                eff_st = "ADVISORY"
        elif key == "volatility":
            pol_cls = "ADVISORY_ONLY"
            eff_st = "CAUTION" if "EXTREME_VOLATILITY" in flags else "ADVISORY"
            if "EXTREME_VOLATILITY" in flags:
                advisory_notes.append(f"EXTREME_VOLATILITY: {rep.get('summary')}")
        elif key in ("momentum", "ltf", "institution", "magnets", "intermarket"):
            pol_cls = "MODEL_CONDITIONAL"
            if key in req_ctx_agents:
                if raw_st in ("FAIL", "BLOCK") or (rep.get("needsMoreData") and not raw_ev):
                    eff_st = "FAIL"
                    blocking_effect = "MODEL_REQUIRED_BLOCK"
                    safety_blocks.append(f"MODEL_REQUIRED_AGENT({key}): {rep.get('summary')}")
                elif raw_st == "NOT_APPLICABLE":
                    eff_st = "UNAVAILABLE"
                    blocking_effect = "FAIL_REQUIRED_UNAVAILABLE"
                    missing_required.append(f"MODEL_REQUIRED_UNAVAILABLE({key})")
            else:
                eff_st = "ADVISORY"
        elif key in ("historian", "metrics", "consensus"):
            pol_cls = "ADVISORY_ONLY"
            eff_st = "ADVISORY"
        elif key == "qc":
            pol_cls = "DIRECT_RUNTIME_EXECUTION"
            canon_ev = list(qc_critical_required) or ["zero critical required-agent QC issues"]
            if "AGENT_ERROR" in flags:
                eff_st = "BLOCK"
                blocking_effect = "HARD_BLOCK"
                safety_blocks.append("QC_AGENT_ERROR")
            elif qc_critical_required:
                eff_st = "BLOCK"
                blocking_effect = "HARD_BLOCK"
                safety_blocks.append("QC_CRITICAL_ISSUES: " + "; ".join(qc_critical_required[:3]))
                critical_flags.append("QC_CRITICAL_ISSUE")
            elif not shared["feed_reliable"]:
                eff_st = "CAUTION"
                blocking_effect = "FEED_GATE"
            else:
                eff_st = "PASS"
                note = (
                    f"Applicability-aware QC PASS (raw_quality={qc_rep.get('overallDataQuality')}, "
                    f"critical_req=0, advisory_notes={len(qc_advisory_notes)})."
                )

        if "AGENT_ERROR" in flags and key not in ("historian", "metrics", "consensus", "intermarket"):
            blocking_effect = "HARD_BLOCK"
            safety_blocks.append(f"AGENT_ERROR({key}): {rep.get('summary')}")

        reconciled[key] = {
            "policy_status": owner.policy_status,
            "ownership": owner.ownership,
            "raw_status": raw_st,
            "raw_score": raw_score,
            "raw_flags": flags,
            "raw_evidence": raw_ev,
            "canonical_status": canon_st,
            "canonical_evidence": canon_ev,
            "effective_status": eff_st,
            "policy_classification": pol_cls,
            "override_reason": override_reason,
            "blocking_effect": blocking_effect,
            "flags": flags,
            "note": note,
        }

    return {
        "policy_version": POLICY_VERSION,
        "raw_reports": raw_reports,
        "reconciled": reconciled,
        "flagged_audit": flagged_audit,
        "safety_blocks": list(dict.fromkeys(safety_blocks)),
        "missing_required": list(dict.fromkeys(missing_required)),
        "critical_flags": list(dict.fromkeys(critical_flags)),
        "advisory_notes": advisory_notes,
        "qc_critical_required": qc_critical_required,
        "qc_advisory_notes": qc_advisory_notes,
        "supervisor_stuck": stuck_now,
        "supervisor_line_alert": line_alert,
        "supervisor_spot_defects": spot_defects,
        "advisory_score": cons_rep.get("consensusScore"),
        "advisory_confidence": cons_rep.get("consensusConfidence"),
        "total_modules_accounted": len(reconciled),
        "daily_losses_today": daily_losses_today,
        "used": used,
    }


def post_mortem_summary(outcome_worked: bool, agent_summary: dict) -> dict:
    """Deterministic Supervisor post-mortem diagnostic attributing right/wrong stances & root cause."""
    yes_agents, no_agents = [], []
    for k, rec in (agent_summary.get("reconciled") or {}).items():
        st = rec.get("raw_status")
        if st == "PASS":
            yes_agents.append(k)
        elif st in ("FAIL", "BLOCK"):
            no_agents.append(k)
    cause = "CIRCUMSTANCE" if agent_summary.get("critical_flags") else "MACHINE_OR_MARKET"
    return {
        "worked": outcome_worked,
        "cause_category": cause,
        "raw_pass_agents": sorted(yes_agents),
        "raw_block_or_fail_agents": sorted(no_agents),
        "flagged_audit": agent_summary.get("flagged_audit", []),
    }
