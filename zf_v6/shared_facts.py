"""Authoritative Shared Market Facts for the Unified MULTISNIPER07 v6.0 Pipeline.

Computed ONCE per synchronized snapshot/event and consumed by:
- The 32 existing confirmation agents + Supervisor (via agent_bridge.py)
- The single FinalDecision authority & FinalInspector (via unified_authority.py)

Guarantees:
- ZERO forming bars in any structural/HTF/FVG/sweep/invalidation calculation.
- Live broker D1/H4/H1/M15/M5/M1 context (never relies solely on Gemini's static text).
- Missing HTF / news / spread baseline is explicitly UNAVAILABLE / BASELINE_PENDING (never PASS!).
- Supports Scenario B objective lock + pre-authorized thesis transition without silent flipping.
- Evaluates permanent invalidation strictly from contract `invalidation_level` (never zone outer edge).
"""
from decimal import Decimal

from .collection import evaluate_collection
from .conditions import (
    CONFLICT_UNRESOLVED,
    FAIL,
    NOT_APPLICABLE,
    PASS,
    PENDING,
    UNKNOWN,
    evaluate_condition,
)
from .conflicts import canonical_paper_resolutions, is_approved_for_live, resolve_conflict
from .decimal_utils import SymbolSpec, fmt_price, to_decimal
from .fvg import evaluate_opposing_fvg_gate
from .htf_facts import aggregate_alignment, bias_alignment, legacy_bias_alignment
from .lir import apply_lir_htf, apply_lir_session, lir_relaxed_contract
from .mode_store import lir_active
from .market_feed import Bar, DataHealthReport, SessionState, Tick, check_data_health, closed_only, session_state
from .models import compute_model_execution_zone, evaluate_model_filters
from .pda import evaluate_pda
from .risk import evaluate_risk_and_rr
from .structure import confirmed_swings, detect_structure_events
from .trap import evaluate_trap_cycle
from .trap_rubric import compute_proposed_trap_score


def _effective_resolutions(contract: dict, mode: str, paper_dev_profile: str) -> tuple[dict, list[str]]:
    """Return effective conflict resolutions + explicit list of any PAPER-ONLY assumptions applied.

    - Uses the SINGLE canonical `PAPER_ONLY_DEV_PROFILE` from `zf_v6/conflicts.py` (no duplicate dicts!).
    - In `live` mode, `paper_dev_profile` is ALWAYS IGNORED, and any contract-supplied conflict
      resolution NOT listed in server-controlled `APPROVED_LIVE_POLICIES` is stripped (fail-closed!).
    """
    raw_explicit = dict(contract.get("conflict_resolutions") or {})
    paper_assumptions: list[str] = []
    if mode == "live":
        # Server-controlled policy guard: Gemini contracts CANNOT self-approve live policies!
        approved_only = {k: v for k, v in raw_explicit.items() if is_approved_for_live(k, v)}
        return approved_only, []
    explicit = dict(raw_explicit)
    if mode == "paper" and paper_dev_profile == "paper_c01_c14":
        for cid, val in canonical_paper_resolutions().items():
            if cid not in explicit:
                explicit[cid] = val
                paper_assumptions.append(f"PAPER_ONLY:{cid}={val}")
    return explicit, paper_assumptions


def _tf_bias(bars: list[Bar], k: int = 2) -> dict:
    """Derive live non-repainting structure bias from closed Bid bars.
    Returns UNAVAILABLE when insufficient bars exist (never fabricates alignment!).
    """
    if len(bars) < 3:
        return {"bias": "UNAVAILABLE", "available": False, "last_close": None, "swing_high": None, "swing_low": None}
    pivots = confirmed_swings(bars, k=k)
    highs = [p for p in pivots if p.kind == "HIGH"]
    lows = [p for p in pivots if p.kind == "LOW"]
    last_close = bars[-1].close
    if len(highs) >= 2 and len(lows) >= 2:
        if highs[-1].level > highs[-2].level and lows[-1].level >= lows[-2].level:
            bias = "BULLISH"
        elif lows[-1].level < lows[-2].level and highs[-1].level <= highs[-2].level:
            bias = "BEARISH"
        else:
            bias = "NEUTRAL"
    else:
        # Compare latest close against earlier bar range midpoint strictly from available closed bars
        anchor = bars[0].close
        if last_close > anchor:
            bias = "BULLISH"
        elif last_close < anchor:
            bias = "BEARISH"
        else:
            bias = "NEUTRAL"
    return {
        "bias": bias,
        "available": True,
        "last_close": str(last_close),
        "swing_high": str(highs[-1].level) if highs else None,
        "swing_low": str(lows[-1].level) if lows else None,
        "bar_count": len(bars),
    }


def compute_live_htf_context(bars_by_tf: dict[str, list[Bar]], setup_side: str, digits: int = 2) -> dict:
    """Live broker D1/H4/H1/M15 structure, PDH/PDL, liquidity pools & opposing breaker check."""
    d1 = _tf_bias(bars_by_tf.get("D1") or [], k=1)
    h4 = _tf_bias(bars_by_tf.get("H4") or [], k=2)
    h1 = _tf_bias(bars_by_tf.get("H1") or [], k=2)
    m15 = _tf_bias(bars_by_tf.get("M15") or [], k=2)

    d1_bars = bars_by_tf.get("D1") or []
    pdh = str(d1_bars[-1].high) if d1_bars else None
    pdl = str(d1_bars[-1].low) if d1_bars else None

    # Newly formed liquidity pools (EQH/EQL proxy from confirmed H1/M15 pivots)
    pools: list[dict] = []
    for tf in ("H1", "M15", "M5"):
        bs = bars_by_tf.get(tf) or []
        pivs = confirmed_swings(bs, k=2)[-4:]
        for p in pivs:
            pools.append({
                "tf": tf,
                "side": "BSL" if p.kind == "HIGH" else "SSL",
                "level": fmt_price(p.level, digits),
                "swing_id": p.swing_id,
                "confirmed_at_ms": p.confirmed_at_ms,
            })

    # HTF availability: missing H4 AND missing D1 is explicitly UNAVAILABLE (never ALIGNED!)
    htf_available = d1["available"] or h4["available"]
    # Only the per-TF evidence changes: NEUTRAL/missing is None/UNKNOWN, not opposition.
    # Aggregate and status retain the legacy boolean behavior for entry compatibility.
    d1_aligned = bias_alignment(d1["bias"], setup_side, available=d1["available"])
    h4_aligned = bias_alignment(h4["bias"], setup_side, available=h4["available"])
    h1_aligned = bias_alignment(h1["bias"], setup_side, available=h1["available"])
    live_aligned = aggregate_alignment(d1_aligned, h4_aligned, h1_aligned)

    if not htf_available:
        live_aligned = False
        alignment_status = "UNAVAILABLE"
    elif live_aligned:
        live_aligned = True
        alignment_status = "ALIGNED"
    else:
        live_aligned = False
        alignment_status = "COUNTER_OR_NEUTRAL"

    return {
        "htf_available": htf_available,
        "alignment_status": alignment_status,
        "live_htf_aligned": live_aligned,
        "d1": d1,
        "h4": h4,
        "h1": h1,
        "m15": m15,
        "d1_aligned": d1_aligned,
        "h4_aligned": h4_aligned,
        "h1_aligned": h1_aligned,
        "pdh": pdh,
        "pdl": pdl,
        "recent_pools": pools[-12:],
    }


def evaluate_invalidation_v2(
    contract: dict,
    bars_by_tf: dict[str, list[Bar]],
    created_ms: int,
    eff_resolutions: dict,
) -> dict:
    """Authoritative permanent invalidation strictly from `original_levels.invalidation_level`.

    Distinguishes:
    - Outer real_zone boundary exited (zone degradation / temporary WAIT, NOT permanent invalidation!)
    - Explicit invalidation_level breached on finalized closed body (permanent INVALIDATED)
    """
    lv = contract["original_levels"]
    side = contract["identity"]["side"]
    inv_level = to_decimal(lv["invalidation_level"])
    z_lo = to_decimal(lv["real_zone_low"])
    z_hi = to_decimal(lv["real_zone_high"])
    inv_tfs = list(lv["invalidation_timeframes"])
    inv_op = lv["invalidation_operator"]
    c04 = resolve_conflict(eff_resolutions, "C04_INVALIDATION_TIMEFRAME_OP")

    if inv_op == "UNRESOLVED" and c04 is None:
        return {
            "status": CONFLICT_UNRESOLVED,
            "invalidated": False,
            "zone_degraded": False,
            "invalidation_ts_ms": None,
            "reason": "C04_INVALIDATION_TIMEFRAME_OP unresolved: specify ANY_OF vs ALL_OF for invalidation",
            "by_tf": {},
        }

    eff_op = inv_op
    if eff_op == "UNRESOLVED":
        eff_op = "ANY_OF" if c04 == "ANY_OF_LISTED_TFS" else (
            "ALL_OF" if c04 == "ALL_OF_LISTED_TFS" else c04
        )
    check_tfs = inv_tfs
    if eff_op == "M5_ONLY":
        check_tfs = ["M5"]
        eff_op = "ANY_OF"
    elif eff_op == "M15_ONLY":
        check_tfs = ["M15"]
        eff_op = "ANY_OF"

    breaches: dict[str, dict] = {}
    zone_degraded = False
    degraded_detail = ""
    for tf in check_tfs:
        bars = bars_by_tf.get(tf) or []
        for b in bars:
            if b.close_ms < created_ms:
                continue
            outside_zone = (b.close < z_lo) if side == "LONG" else (b.close > z_hi)
            breached = (b.close < inv_level) if side == "LONG" else (b.close > inv_level)
            if outside_zone and not breached:
                zone_degraded = True
                degraded_detail = f"{tf} closed {b.close} outside real_zone but inside invalidation_level {inv_level}"
            if breached:
                breaches[tf] = {"bar_id": b.bar_id, "close": str(b.close), "close_ms": b.close_ms}
                break

    if eff_op == "ANY_OF":
        hit = bool(breaches)
        ts = min(v["close_ms"] for v in breaches.values()) if breaches else None
    else:
        hit = len(breaches) == len(check_tfs) and len(check_tfs) > 0
        ts = max(v["close_ms"] for v in breaches.values()) if hit else None

    if hit:
        detail = ", ".join(f"{tf} closed {v['close']} ({v['bar_id']})" for tf, v in sorted(breaches.items()))
        return {
            "status": FAIL,
            "invalidated": True,
            "zone_degraded": True,
            "invalidation_ts_ms": ts,
            "reason": f"Permanent invalidation breach beyond {inv_level}: {detail}",
            "by_tf": breaches,
        }
    return {
        "status": PASS,
        "invalidated": False,
        "zone_degraded": zone_degraded,
        "invalidation_ts_ms": None,
        "reason": (
            f"ZONE_DEGRADATION (NOT invalidated): {degraded_detail}"
            if zone_degraded else f"no qualifying closed breach beyond {inv_level} ({eff_op} on {check_tfs})"
        ),
        "by_tf": breaches,
    }


def evaluate_ilos_v2(
    contract: dict,
    bars_by_tf: dict[str, list[Bar]],
    live_htf: dict,
    extra_facts: dict | None = None,
) -> dict:
    """ILOS Objective Lock & Scenario B Transition Evaluator.

    - Supports `original_primary_objective` (locked) AND `scenario_objective` separately.
    - Scenario B is NEVER rejected merely because the original objective favors A!
    - Never silently flips the objective: requires explicit `objective_transition_conditions` AST.
    - Returns NEEDS_NEW_ANALYSIS if transition cannot be verified or scenario objective already hit.
    """
    ilos = contract["ilos_context"]
    ident = contract["identity"]
    side = ident["side"]
    orig_obj = ilos.get("original_primary_objective") or ilos["primary_liquidity_objective"]
    scen_obj = ilos.get("scenario_objective") or ilos["current_dol"]
    obj_col_req = ilos.get("objective_collection_required")
    transition_ast = ilos.get("objective_transition_conditions")

    # Check both closed M1 and M5 bars so objective collection is recognized immediately on finalized M1
    # without waiting for an enclosing M5 candle to close!
    m_bars = sorted(
        list(bars_by_tf.get("M1") or []) + list(bars_by_tf.get("M5") or []),
        key=lambda x: x.close_ms,
    )

    def _check_level_swept(obj: dict | None) -> int | None:
        if not obj:
            return None
        lvl = to_decimal(obj["level"])
        oside = obj["side"]
        for b in m_bars:
            if b.close_ms < ident["created_at_ms"]:
                continue
            if (b.high >= lvl) if oside == "BSL" else (b.low <= lvl):
                return b.close_ms
        return None

    scen_obj_hit_ts = _check_level_swept(scen_obj)
    orig_obj_hit_ts = _check_level_swept(orig_obj)
    req_col_hit_ts = _check_level_swept(obj_col_req) if obj_col_req else None

    # Use LIVE broker HTF bias when available. Per-timeframe alignment is tri-state
    # (True = aligned, False = opposed, None = non-directional/unavailable): pass the
    # producer's values through unchanged. An unavailable timeframe is UNKNOWN — it must never
    # be forced to False, or missing data would satisfy equals:false thesis-invalidation
    # conditions as if it were genuine opposing evidence.
    d1_ok = live_htf.get("d1_aligned")
    h4_ok = live_htf.get("h4_aligned")
    h1_ok = live_htf.get("h1_aligned")
    if live_htf["htf_available"]:
        htf_aligned = live_htf["live_htf_aligned"]
    else:
        htf_aligned = False

    opposite_thesis = ilos["thesis_direction"] != side
    htf_facts = {
        "d1_aligned": {"value": d1_ok, "timestamp_ms": ident["created_at_ms"]},
        "h4_aligned": {"value": h4_ok, "timestamp_ms": ident["created_at_ms"]},
        "h1_aligned": {"value": h1_ok, "timestamp_ms": ident["created_at_ms"]},
        # Contract-facing availability is TRI-STATE: True when HTF data is available,
        # None (UNKNOWN) when unavailable. Unavailable must never satisfy equals:true OR
        # equals:false as affirmative evidence (conditions._eval_fact maps None -> UNKNOWN
        # before any comparator). The RAW boolean live_htf["htf_available"] stays intact
        # for the agent_bridge hard safety block (HTF_BARS_UNAVAILABLE) which must keep
        # fail-closing confirmation/execution/ENTER NOW while data is missing.
        "htf_available": {"value": True if live_htf["htf_available"] else None,
                          "timestamp_ms": ident["created_at_ms"]},
        "thesis_matches_side": {"value": not opposite_thesis, "timestamp_ms": ident["created_at_ms"]},
        "original_objective_hit": {"value": orig_obj_hit_ts is not None, "timestamp_ms": orig_obj_hit_ts},
        "objective_hit": {"value": scen_obj_hit_ts is not None, "timestamp_ms": scen_obj_hit_ts},
        "objective_collected": {"value": (req_col_hit_ts is not None) if obj_col_req else (orig_obj_hit_ts is not None),
                                "timestamp_ms": req_col_hit_ts or orig_obj_hit_ts},
        "objective_locked": {"value": ilos["objective_lock_status"] == "LOCKED", "timestamp_ms": ident["created_at_ms"]},
    }
    if extra_facts:
        htf_facts.update(extra_facts)

    rel_res = evaluate_condition(ilos["relevant_htf_conditions"], htf_facts)
    thesis_inv_res = evaluate_condition(ilos["thesis_invalidation_conditions"], htf_facts)
    legacy_thesis_inv_res = None
    if not thesis_inv_res.is_pass():
        legacy_facts = dict(htf_facts)
        for key, tf in (("d1_aligned", "d1"), ("h4_aligned", "h4"), ("h1_aligned", "h1")):
            if extra_facts and key in extra_facts:
                continue
            raw_tf = live_htf.get(tf) or {}
            if isinstance(raw_tf, dict) and "bias" in raw_tf:
                legacy_value = legacy_bias_alignment(
                    raw_tf["bias"], side, available=bool(raw_tf.get("available")),
                )
            else:
                # Aggregate-only/legacy callers cannot prove that None was NEUTRAL.
                legacy_value = htf_facts[key]["value"]
            legacy_facts[key] = {**htf_facts[key], "value": legacy_value}
        legacy_thesis_inv_res = evaluate_condition(ilos["thesis_invalidation_conditions"], legacy_facts)

    # Check if Scenario B opposite-to-original-objective has an authorized transition
    transition_audit = {
        "opposite_to_original_thesis": opposite_thesis,
        "original_primary_objective": orig_obj,
        "scenario_objective": scen_obj,
        "objective_collection_required": obj_col_req,
        "objective_collected": bool(htf_facts["objective_collected"]["value"]),
        "objective_collected_ts_ms": req_col_hit_ts or orig_obj_hit_ts,
        "transition_authorized": not opposite_thesis,
        "transition_status": "NOT_NEEDED" if not opposite_thesis else "UNVERIFIED",
        "transition_detail": "",
    }

    if scen_obj_hit_ts is not None:
        return {
            "status": FAIL,
            "objective_status": "HIT_NEEDS_NEW_ANALYSIS",
            "htf_aligned": htf_aligned,
            "needs_reanalysis": True,
            "reason": f"Scenario objective {scen_obj['side']} @ {scen_obj['level']} already hit; NEEDS_NEW_ANALYSIS",
            "transition_audit": transition_audit,
            "htf_ast": rel_res.to_dict(),
            "thesis_inv_ast": thesis_inv_res.to_dict(),
        }

    # Same-direction scenario: if original locked objective already hit, require reanalysis
    if not opposite_thesis and orig_obj_hit_ts is not None:
        return {
            "status": FAIL,
            "objective_status": "HIT_NEEDS_NEW_ANALYSIS",
            "htf_aligned": htf_aligned,
            "needs_reanalysis": True,
            "reason": f"Locked primary liquidity objective {orig_obj['side']} @ {orig_obj['level']} already hit; NEEDS_NEW_ANALYSIS",
            "transition_audit": transition_audit,
            "htf_ast": rel_res.to_dict(),
            "thesis_inv_ast": thesis_inv_res.to_dict(),
        }

    if thesis_inv_res.is_pass():
        return {
            "status": FAIL,
            "objective_status": "THESIS_INVALIDATED",
            "htf_aligned": htf_aligned,
            "needs_reanalysis": True,
            "reason": f"ILOS thesis invalidation condition met: {thesis_inv_res.detail}",
            "transition_audit": transition_audit,
            "htf_ast": rel_res.to_dict(),
            "thesis_inv_ast": thesis_inv_res.to_dict(),
        }

    if opposite_thesis:
        # Must have BOTH explicit collection requirement (if set) AND pre-authorized transition AST
        if transition_ast is None:
            transition_audit["transition_status"] = "DENIED_SILENT_FLIP_FORBIDDEN"
            transition_audit["transition_detail"] = "No pre-authorized objective_transition_conditions defined"
            return {
                "status": FAIL,
                "objective_status": "NEEDS_NEW_ANALYSIS",
                "htf_aligned": False,
                "needs_reanalysis": True,
                "reason": (
                    f"ILOS thesis_direction={ilos['thesis_direction']} opposes {side} and no "
                    "pre-authorized objective_transition_conditions exist (cannot silently flip objective)"
                ),
                "transition_audit": transition_audit,
                "htf_ast": rel_res.to_dict(),
                "thesis_inv_ast": thesis_inv_res.to_dict(),
            }
        if obj_col_req is not None and req_col_hit_ts is None:
            transition_audit["transition_status"] = "WAITING_OBJECTIVE_COLLECTION"
            transition_audit["transition_detail"] = (
                f"Awaiting {obj_col_req['side']} @ {obj_col_req['level']} collection before transition"
            )
            return {
                "status": PENDING,
                "objective_status": "LOCKED_AWAITING_COLLECTION",
                "htf_aligned": False,
                "needs_reanalysis": False,
                "reason": transition_audit["transition_detail"],
                "transition_audit": transition_audit,
                "htf_ast": rel_res.to_dict(),
                "thesis_inv_ast": thesis_inv_res.to_dict(),
            }
        tr_res = evaluate_condition(transition_ast, htf_facts)
        if not tr_res.is_pass():
            transition_audit["transition_status"] = f"TRANSITION_{tr_res.status}"
            transition_audit["transition_detail"] = tr_res.detail
            return {
                "status": PENDING if tr_res.status == PENDING else FAIL,
                "objective_status": "TRANSITION_PENDING" if tr_res.status == PENDING else "NEEDS_NEW_ANALYSIS",
                "htf_aligned": htf_aligned,
                "needs_reanalysis": tr_res.status == FAIL,
                "reason": f"Objective transition {tr_res.status}: {tr_res.detail}",
                "transition_audit": transition_audit,
                "htf_ast": rel_res.to_dict(),
                "thesis_inv_ast": thesis_inv_res.to_dict(),
            }
        transition_audit["transition_authorized"] = True
        transition_audit["transition_status"] = "TRANSITION_VERIFIED"
        transition_audit["transition_detail"] = tr_res.detail

    # Do not turn a neutral-only legacy invalidation into a new ENTER NOW.
    # Missing-only UNKNOWN and genuine opposing False retain their old outcomes.
    if (legacy_thesis_inv_res is not None and legacy_thesis_inv_res.is_pass()
            and not thesis_inv_res.is_pass() and rel_res.status != FAIL
            and not any(value is False for value in (d1_ok, h4_ok, h1_ok))):
        return {
            "status": UNKNOWN,
            "objective_status": ilos["objective_lock_status"],
            "htf_aligned": htf_aligned,
            "needs_reanalysis": False,
            "reason": f"ILOS thesis invalidation condition {thesis_inv_res.status}: {thesis_inv_res.detail}",
            "transition_audit": transition_audit,
            "htf_ast": rel_res.to_dict(),
            "thesis_inv_ast": thesis_inv_res.to_dict(),
        }

    if not rel_res.is_pass():
        return {
            "status": rel_res.status,
            "objective_status": "LOCKED",
            "htf_aligned": htf_aligned,
            "needs_reanalysis": rel_res.status == FAIL,
            "reason": f"ILOS relevant HTF condition {rel_res.status}: {rel_res.detail}",
            "transition_audit": transition_audit,
            "htf_ast": rel_res.to_dict(),
            "thesis_inv_ast": thesis_inv_res.to_dict(),
        }

    return {
        "status": PASS,
        "objective_status": "TRANSITIONED_VERIFIED" if opposite_thesis else ilos["objective_lock_status"],
        "htf_aligned": htf_aligned,
        "needs_reanalysis": False,
        "reason": (
            f"Scenario B transition VERIFIED (original {orig_obj['side']} @ {orig_obj['level']} -> "
            f"scenario {scen_obj['side']} @ {scen_obj['level']})"
            if opposite_thesis else
            f"ILOS objective locked ({orig_obj['side']} @ {orig_obj['level']}); thesis {ilos['thesis_direction']} intact"
        ),
        "transition_audit": transition_audit,
        "htf_ast": rel_res.to_dict(),
        "thesis_inv_ast": thesis_inv_res.to_dict(),
    }


def build_shared_facts(
    *,
    contract: dict,
    spec: SymbolSpec,
    tick: Tick | None,
    raw_bars_by_tf: dict[str, list[Bar]],
    connected: bool,
    now_ms: int,
    mode: str,
    paper_dev_profile: str = "",
    last_tick_ms: int | None = None,
    last_tick_seq: int | None = None,
    max_tick_age_ms: int = 30_000,
    max_candle_lag_ms: int = 180_000,
    max_clock_skew_ms: int = 5_000,
    queue_fault: str | None = None,
    reconnect_uncertain: bool = False,
    news_events: list[dict] | None = None,
    spread_baseline: float | None = None,
    partner_bars: dict[str, list[Bar]] | None = None,
    external_facts: dict | None = None,
    wall_now_ms: int | None = None,
) -> dict:
    """Build ONE authoritative SharedMarketFacts dictionary for the entire pipeline."""
    ident = contract["identity"]
    side = ident["side"]
    symbol = ident["symbol"]
    eff_resolutions, paper_assumptions = _effective_resolutions(contract, mode, paper_dev_profile)
    eff_contract = {**contract, "conflict_resolutions": eff_resolutions}
    lir_on = lir_active()
    if lir_on:
        # /lir: shadow-delta (3x tail + doji) requirement off + RR/SL-limit minimums neutralized
        # in the consumed contract copy; the persisted rows are never modified.
        eff_contract = lir_relaxed_contract(eff_contract)

    # Strictly strip forming bars BEFORE any structural/trap/collection/FVG/invalidation check
    bars_by_tf = {tf: closed_only(bs, now_ms) for tf, bs in raw_bars_by_tf.items()}

    # Feed integrity + chronology/overflow/reconnect checks
    req_tfs = tuple(dict.fromkeys([
        "M1", "M5",
        contract["collection_requirements"]["sweep_timeframe"],
        contract["collection_requirements"]["displacement_timeframe"],
        *contract["original_levels"]["invalidation_timeframes"],
    ]))
    health: DataHealthReport = check_data_health(
        symbol, connected, tick, raw_bars_by_tf, now_ms,
        last_tick_ms=last_tick_ms,
        last_tick_seq=last_tick_seq,
        max_tick_age_ms=max_tick_age_ms,
        max_candle_lag_ms=max_candle_lag_ms,
        max_clock_skew_ms=max_clock_skew_ms,
        required_tfs=req_tfs,
        spec=spec,
        wall_now_ms=wall_now_ms,
    )
    extra_health_issues: list[str] = []
    if queue_fault:
        extra_health_issues.append(f"QUEUE_FAULT({queue_fault})")
    if reconnect_uncertain:
        extra_health_issues.append("RECONNECT_UNCERTAIN")
    all_health_issues = tuple(dict.fromkeys((*health.issues, *extra_health_issues)))
    feed_reliable = health.reliable and not extra_health_issues

    # Session (DST-aware NY ET)
    sess: SessionState = session_state(now_ms, symbol)
    if lir_on:
        # /lir: the clock, the session, the NY lunch and the weekend are removed.
        apply_lir_session(sess)

    # Permanent invalidation vs zone degradation
    inv_res = evaluate_invalidation_v2(eff_contract, bars_by_tf, ident["created_at_ms"], eff_resolutions)

    # Live HTF context (D1/H4/H1/M15 from broker cache — missing HTF != ALIGNED!)
    live_htf = compute_live_htf_context(bars_by_tf, side, spec.digits)
    if lir_on:
        # /lir: direction/trend/HTF (d1/h4/h1_aligned, C09) removed — Gemini's own direction.
        apply_lir_htf(live_htf, side)

    # Opposing FVG preliminary scan
    approach_start = ident["created_at_ms"]
    ifvg_pre = evaluate_opposing_fvg_gate(
        setup_side=side, bars_by_tf=bars_by_tf, contract=eff_contract,
        approach_start_ms=approach_start, approach_end_ms=None,
    )

    # Zone touch check (finalized bars >= created_at_ms)
    z_lo = to_decimal(contract["original_levels"]["real_zone_low"])
    z_hi = to_decimal(contract["original_levels"]["real_zone_high"])
    m5_or_m1 = bars_by_tf.get("M5") or bars_by_tf.get("M1") or []
    zone_touched = any(b.high >= z_lo and b.low <= z_hi for b in m5_or_m1 if b.close_ms >= ident["created_at_ms"])

    # Trap preliminary scan (identifies Type 6 lures)
    trap_pre = evaluate_trap_cycle(
        eff_contract, bars_by_tf,
        zone_touched=zone_touched,
        type4_opposing_fvg_trap=ifvg_pre["type4_trap_detected"],
        extra_facts=external_facts,
    )
    lure_bar_ids = set(trap_pre["lure_bar_ids"])

    # Collection Gate (3/3 ordered sequence)
    col_res = evaluate_collection(
        eff_contract, bars_by_tf,
        htf_aligned=live_htf["live_htf_aligned"],
        lure_bar_ids=lure_bar_ids,
        type4_trap_active=ifvg_pre["type4_trap_detected"],
    )

    # Opposing FVG / IFVG final check with winning MSS close
    wb = col_res["structure_shift"].get("winning_break")
    cand_mss_close = Decimal(wb["break_candle_close"]) if wb else None
    ifvg_res = evaluate_opposing_fvg_gate(
        setup_side=side, bars_by_tf=bars_by_tf, contract=eff_contract,
        approach_start_ms=approach_start,
        approach_end_ms=col_res["sweep"].get("sweep_ts_ms"),
        candidate_mss_close=cand_mss_close,
    )

    # Final Trap Cycle
    trap_res = evaluate_trap_cycle(
        eff_contract, bars_by_tf,
        zone_touched=zone_touched,
        type4_opposing_fvg_trap=ifvg_res["type4_trap_detected"],
        collection_sweep_confirmed=col_res["sweep"]["confirmed"],
        collection_rejection_confirmed=col_res["sweep"]["confirmed"],
        collection_displacement_confirmed=col_res["displacement"]["confirmed"],
        collection_shift_confirmed=col_res["structure_shift"]["confirmed"],
        extra_facts=external_facts,
    )

    # Proposed 9-component dynamic Trap Score (PROPOSED_UNAPPROVED_FOR_PROD — audited side by side)
    sd_status = col_res["sweep"]["shadow_delta"]["status"]
    kz_allowed = contract["final_gates"]["allowed_kill_zones"]
    kz_ok = (not sess.is_ny_lunch and not sess.is_weekend_closed) if "ANY_NON_LUNCH" in kz_allowed else (
        not sess.is_weekend_closed and any(k in sess.active_kill_zones for k in kz_allowed)
    )
    # Decoupled C10 Trap Score evidence (Phase 5B.10): wick penetration != close-back rejection != shadow delta!
    # Missing closed bars means data_sufficient=False -> no_active_trap_disqualifier is NEVER scored 1!
    sweep_info = col_res["sweep"]
    data_sufficient = bool((bars_by_tf.get("M1") or []) and (bars_by_tf.get("M5") or []) and feed_reliable)
    no_disq: bool | None = None if not data_sufficient else (
        (not ifvg_res["type4_trap_detected"]) and (not trap_res["lure_bar_ids"] or col_res["structure_shift"]["confirmed"])
    )
    comp_ev = {
        "liquidity_pool_defined": f"pools={contract['collection_requirements']['required_sweep_levels']}",
        "trap_location_engaged": f"zone_touched={zone_touched}, phase={trap_res['phase']}",
        "sweep_executed": f"wick_bar={sweep_info.get('wick_penetration_bar_id')}",
        "rejection_close_back": f"rejection_bar={sweep_info.get('rejection_bar_id')}",
        "shadow_delta_3x": str(sweep_info["shadow_delta"].get("detail")),
        "displacement_post_sweep": str(col_res["displacement"].get("detail")),
        "structure_shift_post_sweep": str(col_res["structure_shift"].get("detail")),
        "no_active_trap_disqualifier": f"data_ok={data_sufficient}, type4={ifvg_res['type4_trap_detected']}, lures={trap_res['lure_bar_ids']}",
        "kill_zone_timing_valid": f"kz_ok={kz_ok}, active={list(sess.active_kill_zones)}, lunch={sess.is_ny_lunch}",
    }
    comp_rst = {
        "no_active_trap_disqualifier": "INVALIDATED_ON_TYPE4_OR_UNSHIFTED_LURE" if (data_sufficient and not no_disq) else "NONE",
        "kill_zone_timing_valid": "OUTSIDE_WINDOW_OR_LUNCH" if not kz_ok else "NONE",
    }
    proposed_trap = compute_proposed_trap_score(
        pool_defined=bool(contract["collection_requirements"]["required_sweep_levels"]),
        location_engaged=zone_touched or trap_res["phase"] in ("ACTIVE", "COMPLETE"),
        sweep_executed=bool(sweep_info.get("wick_penetration_confirmed", False)),
        rejection_close_back=bool(sweep_info.get("rejection_close_back_confirmed", False)),
        shadow_delta_ok=sd_status in ("PASS", "NOT_APPLICABLE"),
        displacement_ok=col_res["displacement"]["confirmed"],
        shift_ok=col_res["structure_shift"]["confirmed"],
        no_disqualifier=no_disq,
        kill_zone_ok=kz_ok,
        data_sufficient=data_sufficient,
        initial_reported_score=contract["trap_context"].get("trap_score"),
        original_gemini_trap_phase=contract["trap_context"].get("trap_phase"),
        live_trap_phase=trap_res["phase"],
        component_evidence=comp_ev,
        component_reset_evidence=comp_rst,
    )
    trap_res["proposed_rubric"] = proposed_trap

    # ILOS v2 (uses live HTF + Scenario B objective lock + transition verification)
    ilos_extra = dict(external_facts or {})
    ilos_extra["sweep_confirmed"] = {"value": col_res["sweep"]["confirmed"], "timestamp_ms": col_res["sweep"].get("sweep_ts_ms")}
    ilos_extra["shift_confirmed"] = {"value": col_res["structure_shift"]["confirmed"], "timestamp_ms": col_res["structure_shift"].get("timestamp_ms")}
    ilos_res = evaluate_ilos_v2(eff_contract, bars_by_tf, live_htf, extra_facts=ilos_extra)

    # PDA check
    pda_res = evaluate_pda(
        eff_contract, bars_by_tf,
        ilos_status=ilos_res["status"],
        opposing_fvg_status=ifvg_res["status"],
        extra_facts=external_facts,
    )

    # Canonical Filter Models #15 (LRLR) and #16 (High Resistance Conditions)
    model_filters = evaluate_model_filters(
        side=side, collection_result=col_res, ifvg_result=ifvg_res, bars_m5=bars_by_tf.get("M5") or [],
    )

    # Confirmation timestamp (strictly before executable tick check!)
    conf_ts_candidates = [
        col_res.get("collection_ts_ms"),
        trap_res.get("completion_ts_ms"),
        ifvg_res.get("inversion_ts_ms") if ifvg_res["status"] == PASS else None,
    ]
    conf_ts_ms = max((t for t in conf_ts_candidates if t is not None), default=None)

    # Quote-dependent Risk/SL/Spread/RR + Canonical Model Evaluation
    sweep_ext = to_decimal(col_res["sweep_extreme"]) if col_res.get("sweep_extreme") is not None else None
    quote_ts_ms = tick.effective_ts_ms if tick is not None else None
    if tick is not None and tick.bid > 0 and tick.ask > 0:
        exec_price_d = tick.ask if side == "LONG" else tick.bid
        risk_res = evaluate_risk_and_rr(eff_contract, tick, spec, sweep_extreme=sweep_ext)
        model_res = compute_model_execution_zone(
            eff_contract,
            executable_price=exec_price_d,
            collection_result=col_res,
            ifvg_result=ifvg_res,
            bars_by_tf=bars_by_tf,
            session=sess,
            quote_ts_ms=quote_ts_ms,
            confirmation_ts_ms=conf_ts_ms,
        )
    else:
        risk_res = {
            "status": "UNKNOWN", "executable_price": None, "quote_side": "ASK" if side == "LONG" else "BID",
            "spread": None, "spread_ok": False, "sl": contract["original_levels"]["structural_sl"],
            "sl_ok": False, "live_rr_tp1": None, "live_rr_dol": None, "live_rr_target": None,
            "live_rr_formatted": "—", "reason": "no valid live tick",
        }
        model_res = {
            "status": "UNKNOWN", "execution_price_valid": False, "missed_entry": False,
            "model_id": contract["execution_model"]["primary_entry_model"],
            "model_name": contract["execution_model"].get("primary_entry_model_name", "UNKNOWN"),
            "execution_method": contract["execution_model"]["execution_method"],
            "model_trigger_verified": False, "valid_entry_range": None,
            "reason": "no valid live tick",
        }

    # Include model_trigger_ts_ms in confirmation_ts_ms if confirmed
    if model_res.get("model_trigger_ts_ms") is not None and model_res.get("model_trigger_verified"):
        conf_ts_ms = max(conf_ts_ms, model_res["model_trigger_ts_ms"]) if conf_ts_ms is not None else model_res["model_trigger_ts_ms"]

    # Immutable snapshot & event provenance (Phase 5B.1 / 5B.8)
    ev_id = tick.event_id if (tick is not None and tick.event_id) else f"EV:{symbol}:{now_ms}"
    snap_id = f"SNAP:{ident['setup_id']}:v{ident['setup_version']}:{now_ms}:{ev_id}"

    return {
        "event_id": ev_id,
        "snapshot_id": snap_id,
        "processing_ts_ms": now_ms,
        "snapshot_ts_ms": now_ms,
        "quote_ts_ms": quote_ts_ms,
        "confirmation_ts_ms": conf_ts_ms,
        "effective_contract": eff_contract,
        "paper_assumptions": paper_assumptions,
        "spec": spec,
        "tick": tick,
        "bars_by_tf": bars_by_tf,
        "raw_bars_by_tf": raw_bars_by_tf,
        "connected": connected,
        "feed_reliable": feed_reliable,
        "feed_issues": list(all_health_issues),
        "health": health,
        "session": sess,
        "kz_ok": kz_ok,
        "zone_touched": zone_touched,
        "invalidation": inv_res,
        "live_htf": live_htf,
        "ilos": ilos_res,
        "trap": trap_res,
        "collection": col_res,
        "ifvg": ifvg_res,
        "pda": pda_res,
        "model_filters": model_filters,
        "model": model_res,
        "risk": risk_res,
        "news_events": news_events,
        "spread_baseline": spread_baseline,
        "partner_bars": partner_bars or {},
        "external_facts": external_facts or {},
    }
