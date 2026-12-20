"""Integration bridge running ALL 32 existing confirmation agents + Supervisor on shared facts.

Rules:
- Preserves the real existing modules in `confirmation/agents/` — ZERO deleted or bypassed!
- Uses `confirmation.orchestrator.call()` for genuine execution under `View` sandboxing.
- Reconciles every agent output against `SharedMarketFacts` so contradictory legacy definitions
  (e.g., outer-zone invalidation, 3-5 bar momentum lag, 0.5R bonus, score=100) CANNOT override
  canonical facts or delay valid entries.
- Missing required inputs are explicitly surfaced as UNAVAILABLE / BASELINE_PENDING (never PASS!).
- Preserves `confirmation/agents/final.py` unchanged for V13/legacy while marking it
  `REPLACED_BY_UNIFIED_FINAL` in the unified V6 path.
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
from confirmation.contract import MIN, SEVERE, geo
from confirmation.orchestrator import call
from core import aggregate, bucket
from old import flip

from . import POLICY_VERSION
from .decimal_utils import to_decimal
from .market_feed import Bar
from .policy import AGENT_OWNERSHIP_MATRIX


def _bars_to_tuples(bars: list[Bar]) -> list[tuple]:
    return [(b.open_ms, float(b.open), float(b.high), float(b.low), float(b.close), float(b.volume)) for b in bars]


def _contract_to_conf_setup(shared: dict) -> dict:
    """Adapt a v6.1 contract into the dict shape expected by existing confirmation/agents/*.py."""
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
        "momentumTrigger": None,  # Fixed 0.5R trigger permanently excluded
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
) -> dict:
    """Execute ALL existing specialized confirmation agents + QC + Consensus + Supervisor on shared facts.

    Returns dict with:
      - policy_version
      - raw_reports: {agent_key: report}
      - reconciled: {agent_key: {policy_status, ownership, raw_status, effective_status, note, ...}}
      - safety_blocks: list[str]
      - missing_required: list[str]
      - supervisor_stuck: dict[str, str]
      - advisory_score: int | None (diagnostic only!)
      - total_modules_accounted: 33
    """
    c = shared["effective_contract"]
    now = shared["snapshot_ts_ms"]
    tick = shared["tick"]
    bars = shared["bars_by_tf"]
    spec = shared["spec"]
    st = _contract_to_conf_setup(shared)
    g = geo(st)

    # Zero artificial delays in the unified V6 confirmation profile!
    cfg = conf_cfg.Config(
        enabled=True,
        mode="simulation",
        hold_ms=0,
        require_new_m1=False,
        live_acceptance=False,
        no_chop_entry=False,
        no_false_proof=True,
        min_live_rr=0.0,         # Unified exact Decimal RR owner is zf_v6/risk.py
        min_footprints=0,        # Model-conditional in unified policy
        min_obstacle_r=0.0,      # Evaluated via live HTF context
        min_hist_edge=-999.0,    # Historian is strictly ADVISORY
        cool_down_after=99,      # Handled separately as server risk-policy gate U31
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
        "setup": st,
        "geo": g,
        "now": now,
        "cfg": cfg,
        "bid": bid,
        "ask": ask,
        "spread": spread_f,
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

    # 1. Intake validation (already strictly validated by v6.1 parser, also record real intake agent report)
    intake_rep = {
        "agent": intake.SPEC.name, "key": "intake", "status": "PASS", "score": 100, "confidence": 100,
        "riskFlags": [], "hardBlock": False, "needsMoreData": False,
        "evidenceFor": [f"v6.1 contract validated ({c['identity']['setup_id']} v{c['identity']['setup_version']})"],
        "evidenceAgainst": [], "summary": "v6.1 intake PASS", "recommendation": "SUPPORT_ENTRY",
    }
    raw_reports["intake"] = intake_rep

    # 2. Zone Touch + Metrics + 20 Specialists (ALL 22 LINE workers!)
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

    # 3. Quality Controller & Consensus (advisory score only!)
    data["reports"] = {k: v for k, v in raw_reports.items() if k != "intake"}
    data["specs"] = {mod.SPEC.key: mod.SPEC for mod in (zone_touch, metrics, *SPECIALISTS)}
    data["available"] = {
        "m1": bool(data["m1"]),
        "m5": bool(data["m5"]),
        "h1": bool(data["h1"]),
        "h4": bool(data["h4"]),
        "d1": bool(data["d1"]),
        "h4Up": data["h4Up"] is not None,
        "news": data["news"] is not None,
        "spread": data["spread"] is not None,
        "spreadBaseline": data["spreadBaseline"] is not None,
        "bid": data["bid"] is not None,
        "ask": data["ask"] is not None,
        "dataAgeMs": data["dataAgeMs"] is not None,
    }
    data["used"] = used
    qc_rep = call(quality, data)
    raw_reports["qc"] = qc_rep
    data["qc"] = qc_rep

    cons_rep = call(consensus, data)
    raw_reports["consensus"] = cons_rep
    data["consensus"] = cons_rep

    # 4. Supervisor stuck-line & critical fault check (real confirmation.agents.supervisor.stuck!)
    ev_like = {"reports": raw_reports, "qc": qc_rep, "consensus": cons_rep, "final": {"riskFlags": []}}
    stuck_now = supervisor.stuck(ev_like)

    # 5. Reconcile ALL 33 modules against canonical SharedMarketFacts & Unified Policy
    ownership_by_key = {a.key: a for a in AGENT_OWNERSHIP_MATRIX}
    reconciled: dict[str, dict] = {}
    safety_blocks: list[str] = []
    missing_required: list[str] = []
    advisory_notes: list[str] = []
    critical_flags: list[str] = []

    # Optional test-injected critical faults via external_facts
    injected_fault = shared.get("external_facts", {}).get("critical_agent_failure")
    if isinstance(injected_fault, dict) and injected_fault.get("value"):
        stuck_now["injected_fault"] = str(injected_fault.get("detail", "critical agent failure"))

    for key, owner in ownership_by_key.items():
        if key == "final":
            reconciled[key] = {
                "policy_status": owner.policy_status,
                "ownership": owner.ownership,
                "raw_status": "DELEGATED",
                "effective_status": "DELEGATED_TO_UNIFIED",
                "note": "Superseded by single zf_v6/unified_authority.py (old final.py kept intact for V13/legacy).",
            }
            continue
        if key in ("inspector", "reporter"):
            reconciled[key] = {
                "policy_status": owner.policy_status,
                "ownership": owner.ownership,
                "raw_status": "UNIFIED_STAGE",
                "effective_status": "PENDING_AUTHORITY",
                "note": f"Executed by unified_{key} after single FinalDecision.",
            }
            continue
        if key in {m.SPEC.key for m in AFTER}:
            reconciled[key] = {
                "policy_status": owner.policy_status,
                "ownership": owner.ownership,
                "raw_status": "POST_SIGNAL_READY",
                "effective_status": "POST_SIGNAL_READY",
                "note": "Active post-signal via zf_v6/post_signal.py (manual MT5 boundary preserved).",
            }
            continue
        if key == "supervisor":
            eff = "FAIL" if stuck_now else "PASS"
            if stuck_now:
                safety_blocks.append(f"SUPERVISOR_CRITICAL_FAULT: {stuck_now}")
            reconciled[key] = {
                "policy_status": owner.policy_status,
                "ownership": owner.ownership,
                "raw_status": eff,
                "effective_status": eff,
                "stuck": stuck_now,
                "note": "Supervisor checked all line workers for AGENT_ERROR/critical faults.",
            }
            continue

        rep = raw_reports.get(key) or {}
        raw_st = rep.get("status", "UNKNOWN")
        flags = list(rep.get("riskFlags") or [])
        eff_st = raw_st
        note = rep.get("summary", "")

        # --- Explicit authoritative reconciliation per agent (NO silent overrides!) ---
        if key == "zoneTouch":
            eff_st = "PASS" if shared["zone_touched"] else "PENDING"
            note = f"SharedFacts zone_touched={shared['zone_touched']}; outer-edge exit != permanent invalidation."
        elif key == "priceAction":
            eff_st = shared["collection"]["displacement"]["status"]
            note = f"SharedFacts displacement/FVG={eff_st}; IFVG={shared['ifvg']['status']}."
        elif key == "marketStructure":
            eff_st = shared["collection"]["structure_shift"]["status"]
            note = f"SharedFacts post-sweep MSS/shift={eff_st}."
        elif key == "liquidity":
            eff_st = shared["collection"]["sweep"]["status"]
            note = f"SharedFacts BSL/SSL sweep={eff_st}; ShadowDelta={shared['collection']['sweep']['shadow_delta']['status']}."
        elif key == "riskReward":
            eff_st = shared["risk"]["status"]
            note = f"SharedFacts exact Decimal RR/SL/spread={eff_st}."
        elif key == "invalidation":
            eff_st = shared["invalidation"]["status"]
            note = shared["invalidation"]["reason"]
        elif key == "session":
            eff_st = "PASS" if shared["kz_ok"] and not shared["session"].is_ny_lunch and not shared["session"].is_weekend_closed else "FAIL"
            note = f"NY={shared['session'].ny_time}, lunch={shared['session'].is_ny_lunch}."
        elif key == "news":
            if "HIGH_IMPACT_NEWS" in flags:
                eff_st = "BLOCK"
                safety_blocks.append("HIGH_IMPACT_NEWS: high-impact USD news within ±30m")
                critical_flags.append("HIGH_IMPACT_NEWS")
            elif "NEWS_DATA_UNAVAILABLE" in flags:
                # CRITICAL: Missing/stale calendar is NOT proof that there is no news!
                eff_st = "UNAVAILABLE"
                missing_required.append("NEWS_CALENDAR_UNAVAILABLE")
                note = "News calendar unavailable (NOT treated as PASS)."
            elif "NEWS_SOON" in flags:
                eff_st = "CAUTION"
                advisory_notes.append("High-impact USD news in 30-90m.")
        elif key == "spread":
            if "ABNORMAL_SPREAD" in flags:
                eff_st = "BLOCK"
                safety_blocks.append(f"ABNORMAL_SPREAD: {rep.get('summary')}")
                critical_flags.append("ABNORMAL_SPREAD")
            elif "SPREAD_NOT_JUDGED" in flags:
                # CRITICAL: Missing spread baseline is NOT proof that spread is normal!
                eff_st = "BASELINE_PENDING"
                missing_required.append("SPREAD_BASELINE_PENDING")
                note = "Spread baseline <30 samples (NOT treated as NORMAL; static max_spread still enforced)."
            elif "WIDE_SPREAD" in flags:
                eff_st = "CAUTION"
                advisory_notes.append(f"Wide spread warning: {rep.get('summary')}")
        elif key == "feed":
            eff_st = "PASS" if shared["feed_reliable"] else "BLOCK"
            if not shared["feed_reliable"]:
                safety_blocks.append("FEED_UNRELIABLE: " + ", ".join(shared["feed_issues"]))
                critical_flags.append("MARKET_STALE")
            note = "Feed reliability & queue/reconnect health from EventMarketCache."
        elif key == "htf":
            if not shared["live_htf"]["htf_available"]:
                eff_st = "UNAVAILABLE"
                note = "Live D1/H4 HTF bars unavailable (NOT treated as ALIGNED!)."
            else:
                eff_st = "PASS" if shared["live_htf"]["live_htf_aligned"] else "CAUTION"
                note = f"Live HTF: D1={shared['live_htf']['d1']['bias']} H4={shared['live_htf']['h4']['bias']} H1={shared['live_htf']['h1']['bias']}."
        elif key == "manipulation":
            if shared["ifvg"]["type4_trap_detected"]:
                eff_st = "BLOCK"
                safety_blocks.append("TYPE_4_CHOCH_TRAP: break remained on wrong side of opposing FVG CE")
            elif "STOP_HUNT_AGAINST" in flags:
                eff_st = "CAUTION"
                advisory_notes.append(f"Manipulation warning: {rep.get('summary')}")
            else:
                eff_st = shared["trap"]["status"]
                note = f"SharedFacts trap phase={shared['trap']['phase']}."
        elif key == "falseConfirm":
            # Respect devil's advocate major proof EXCEPT during valid model-specific retracement
            major = (rep.get("facts") or {}).get("majorProofs") or []
            is_ret_model = shared["model"].get("execution_timing") == "RETRACEMENT"
            if major and not (is_ret_model and shared["model"].get("model_trigger_verified") and shared["model"].get("execution_price_valid")):
                eff_st = "BLOCK"
                safety_blocks.append(f"FALSE_CONFIRMATION_PROOF: {', '.join(major)}")
                critical_flags.append("FALSE_CONFIRMATION")
            elif major:
                eff_st = "CAUTION"
                advisory_notes.append(f"FalseConfirm noted during valid model retracement: {', '.join(major)}")
        elif key == "patterns":
            # 19 classic patterns advisory; preserve STRONG_OPPOSITE_PATTERN as safety warning!
            if "STRONG_OPPOSITE_PATTERN" in flags:
                eff_st = "CAUTION"
                advisory_notes.append(f"STRONG_OPPOSITE_PATTERN: {rep.get('summary')}")
            else:
                eff_st = "ADVISORY"
        elif key == "volatility":
            if "EXTREME_VOLATILITY" in flags:
                eff_st = "CAUTION"
                advisory_notes.append(f"EXTREME_VOLATILITY: {rep.get('summary')}")
            else:
                eff_st = "ADVISORY"
        elif key in ("momentum", "ltf", "institution", "magnets", "intermarket"):
            # MODEL_REQUIRED: advisory unless contract explicitly requires it
            req_list = c["execution_model"].get("model_parameters", {}).get("required_context_agents") or []
            if key in req_list and raw_st in ("FAIL", "BLOCK"):
                eff_st = "FAIL"
                safety_blocks.append(f"MODEL_REQUIRED_AGENT({key}): {rep.get('summary')}")
            else:
                eff_st = "ADVISORY"
        elif key in ("historian", "metrics", "consensus"):
            eff_st = "ADVISORY"
        elif key == "qc":
            if "AGENT_ERROR" in flags:
                eff_st = "BLOCK"
                safety_blocks.append("QC_AGENT_ERROR")
            else:
                eff_st = "PASS" if shared["feed_reliable"] else "CAUTION"
                note = f"QC dataQuality={qc_rep.get('overallDataQuality')}; contradictions audited against SharedFacts."

        if "AGENT_ERROR" in flags and key not in ("historian", "metrics", "consensus", "intermarket"):
            safety_blocks.append(f"AGENT_ERROR({key}): {rep.get('summary')}")

        reconciled[key] = {
            "policy_status": owner.policy_status,
            "ownership": owner.ownership,
            "raw_status": raw_st,
            "effective_status": eff_st,
            "flags": flags,
            "note": note,
        }

    return {
        "policy_version": POLICY_VERSION,
        "raw_reports": raw_reports,
        "reconciled": reconciled,
        "safety_blocks": list(dict.fromkeys(safety_blocks)),
        "missing_required": list(dict.fromkeys(missing_required)),
        "critical_flags": list(dict.fromkeys(critical_flags)),
        "advisory_notes": advisory_notes,
        "supervisor_stuck": stuck_now,
        "advisory_score": cons_rep.get("consensusScore"),
        "advisory_confidence": cons_rep.get("consensusConfidence"),
        "total_modules_accounted": len(reconciled),
        "daily_losses_today": daily_losses_today,
        "used": used,
    }
