"""Canonical fact keys for structured condition ASTs (`{"op": "FACT", "key": ...}`).

Why this exists (live-diagnostics audit #4): a FACT key that no producer ever emits is
evaluated as UNKNOWN forever. The setup then never passes that gate, and the diagnostics only
show a generic "missing fact". Real examples: `permanent_invalidation` is a SQLite lifecycle
column, not a condition fact; `thesis_matches_side` is produced only by the ILOS/HTF layer,
so it is meaningless inside `pda_validity_conditions`.

Rules:
- CLOSED set. Only keys in FACT_CATALOG are accepted by `watch_v6` (registration time).
- Each condition slot accepts only the keys its evaluator actually supplies (SLOT_KEYS).
- No aliases. A wrong or unknown key is rejected, never silently mapped.
- Validation only ever REJECTS. It never makes a fact true, so fail-closed behaviour is
  unchanged: UNKNOWN still never satisfies equals:true or equals:false.

Producers (keep in sync; `test_live_diagnostics_audit.py` checks the PDA slot against code):
- pda_validity_conditions        -> zf_v6/pda.py `evaluate_pda`
- relevant_htf_conditions,
  thesis_invalidation_conditions,
  objective_transition_conditions -> zf_v6/engine.py `_evaluate_ilos`, zf_v6/shared_facts.py
- required_trap_completion        -> zf_v6/trap.py
- macro_conditions, re_evaluation_conditions, mandatory_gates, forbidden_conditions
                                  -> zf_v6/unified_authority.py (U22), zf_v6/engine.py, agent_policy.py
"""

_BOOL = "boolean"
_NUM = "number"
_STR = "string"
_LIST = "list"


def _b(description: str, true_means: str, false_means: str) -> dict:
    return {"type": _BOOL, "description": description, "true_means": true_means, "false_means": false_means}


FACT_CATALOG: dict[str, dict] = {
    # --- pda_validity_conditions (zf_v6/pda.py) -------------------------------------------
    "pda_dol_aligned": _b("ILOS draw-on-liquidity status PASS for this setup side.",
                          "aligned with the draw on liquidity", "not aligned"),
    "pda_touched": _b("The primary PDA zone has been touched at least once.",
                      "zone touched", "zone never touched"),
    "pda_untouched_prior": _b("Zone touch count is 0 or 1 (still fresh).",
                              "zone fresh (<= 1 touch)", "zone touched 2 or more times"),
    "pda_not_consumed": _b("The primary PDA zone is not consumed.",
                           "zone not consumed", "zone consumed"),
    "pda_rank": {"type": _NUM, "description": "PDA rank score of the primary zone (use min/max)."},
    "opposing_fvg_clear": _b("No opposing FVG blocks the zone (PDA slot; PASS or NOT_APPLICABLE). "
                             "Not the same key as opposing_fvg_cleared (final-gate slot).",
                             "no opposing FVG blocking", "opposing FVG blocking"),
    "breaker_precedence_ok": _b("No breaker block takes precedence over the zone.",
                                "breaker precedence OK", "blocked by breaker precedence"),

    # --- relevant_htf_conditions / thesis_invalidation_conditions / objective_transition_conditions
    "d1_aligned": _b("D1 bias aligned with the setup side. UNKNOWN when D1 data is unavailable.",
                     "D1 aligned", "D1 opposite"),
    "h4_aligned": _b("H4 bias aligned with the setup side. UNKNOWN when H4 data is unavailable.",
                     "H4 aligned", "H4 opposite"),
    "h1_aligned": _b("H1 bias aligned with the setup side. UNKNOWN when H1 data is unavailable.",
                     "H1 aligned", "H1 opposite"),
    "htf_available": _b("HTF bars are available. Unavailable is UNKNOWN, never false.",
                        "HTF data available", "UNKNOWN when unavailable (never false)"),
    "thesis_matches_side": _b("ILOS thesis direction equals this setup's side. "
                              "Belongs in relevant_htf_conditions, not in pda_validity_conditions.",
                              "thesis matches side", "thesis is the opposite side"),
    "objective_hit": _b("The scenario objective has been reached.", "objective hit", "objective not hit"),
    "original_objective_hit": _b("The original objective has been reached.",
                                 "original objective hit", "original objective not hit"),
    "objective_collected": _b("The required objective liquidity has been collected.",
                              "objective collected", "objective not collected"),
    "objective_locked": _b("ILOS objective lock status is LOCKED.", "objective locked", "objective not locked"),
    "sweep_confirmed": _b("A sweep is confirmed in the collection (ILOS layer, supplied by shared_facts).",
                          "sweep confirmed", "no sweep confirmed"),
    "shift_confirmed": _b("A structure shift is confirmed in the collection (ILOS layer, supplied by shared_facts).",
                          "structure shift confirmed", "no structure shift confirmed"),

    # --- required_trap_completion (zf_v6/trap.py) ------------------------------------------
    "trap_location_entered": _b("Price has entered the trap location.", "trap location entered",
                                "trap location not entered"),
    "required_liquidity_events_swept": _b("All required liquidity events have been swept.",
                                          "required liquidity swept", "required liquidity not swept"),
    "sweep_confirmed": _b("A confirmed sweep occurred in the collection.", "sweep confirmed", "no sweep confirmed"),
    "rejection_confirmed": _b("A confirmed rejection occurred in the collection.",
                              "rejection confirmed", "no rejection confirmed"),
    "displacement_confirmed": _b("A confirmed displacement occurred in the collection.",
                                 "displacement confirmed", "no displacement confirmed"),
    "structure_shift_confirmed": _b("A confirmed structure shift occurred in the collection.",
                                    "structure shift confirmed", "no structure shift confirmed"),
    "type4_trap_active": _b("A Type 4 opposing-FVG trap is active.", "Type 4 trap active", "no Type 4 trap"),
    "type6_lure_present": _b("A Type 6 lure bar is present.", "Type 6 lure present", "no Type 6 lure"),
    "trap_score": {"type": _NUM, "description": "Trap score (use min/max)."},
    "zone_touched": _b("The setup zone has been touched (trap and final-gate slots).",
                       "zone touched", "zone not touched"),

    # --- final gates: macro / re_evaluation / mandatory / forbidden (zf_v6/unified_authority.py U22)
    "active_macro_any": _b("At least one macro window is active now.", "a macro is active", "no macro active"),
    "active_silver_bullet_any": _b("At least one Silver Bullet window is active now.",
                                   "a Silver Bullet window is active", "no Silver Bullet window active"),
    "active_kill_zone_any": _b("At least one kill zone is active now.", "a kill zone is active",
                               "no kill zone active"),
    "is_late_ny": _b("The session is in late New York.", "late NY", "not late NY"),
    "setup_valid_facts_ready": _b("PDA and ILOS both PASS for this setup.", "PDA and ILOS PASS",
                                  "PDA or ILOS not PASS"),
    "collection_grade": {"type": _STR, "description": "Grade string of the collection evaluation (use in or equals)."},
    "collection_authorized": _b("The collection is authorized.", "collection authorized", "collection not authorized"),
    "trap_complete": _b("Trap phase is COMPLETE.", "trap complete", "trap not complete"),
    # Deliberate sentinel: no producer ever supplies it, so it is always UNKNOWN and never invalidates.
    # zf_v6/lir.py `_THESIS_NOT_INVALIDATED` and the repo's scenario contracts rely on it.
    "never_triggered": {"type": _BOOL,
                        "description": "Deliberate never-supplied sentinel: always UNKNOWN, so it never "
                                       "invalidates. Valid ONLY in thesis_invalidation_conditions "
                                       "(\"this thesis is never invalidated\").",
                        "true_means": None, "false_means": None},
    "opposing_fvg_cleared": _b("Opposing inverse FVG is cleared (PASS or NOT_APPLICABLE). "
                               "Final-gate slot; the PDA slot uses opposing_fvg_clear.",
                               "opposing FVG cleared", "opposing FVG not cleared"),
}

# Which keys each condition slot may reference. The slot name is the contract field name.
SLOT_KEYS: dict[str, tuple[str, ...]] = {
    "pda_validity_conditions": (
        "pda_dol_aligned", "pda_touched", "pda_untouched_prior", "pda_not_consumed", "pda_rank",
        "opposing_fvg_clear", "breaker_precedence_ok",
    ),
    "relevant_htf_conditions": (
        "d1_aligned", "h4_aligned", "h1_aligned", "htf_available", "thesis_matches_side",
        "objective_hit", "original_objective_hit", "objective_collected", "objective_locked",
        "sweep_confirmed", "shift_confirmed",
    ),
    "thesis_invalidation_conditions": (
        "d1_aligned", "h4_aligned", "h1_aligned", "htf_available", "thesis_matches_side",
        "objective_hit", "original_objective_hit", "objective_collected", "objective_locked",
        "sweep_confirmed", "shift_confirmed",
        "never_triggered",
    ),
    "objective_transition_conditions": (
        "d1_aligned", "h4_aligned", "h1_aligned", "htf_available", "thesis_matches_side",
        "objective_hit", "original_objective_hit", "objective_collected", "objective_locked",
        "sweep_confirmed", "shift_confirmed",
    ),
    "required_trap_completion": (
        "zone_touched", "trap_location_entered", "required_liquidity_events_swept", "sweep_confirmed",
        "rejection_confirmed", "displacement_confirmed", "structure_shift_confirmed", "type4_trap_active",
        "type6_lure_present", "trap_score",
    ),
    "macro_conditions": (
        "active_macro_any", "active_silver_bullet_any", "active_kill_zone_any", "is_late_ny",
        "setup_valid_facts_ready", "collection_grade", "collection_authorized", "trap_complete",
        "opposing_fvg_cleared", "zone_touched",
    ),
    "re_evaluation_conditions": (
        "active_macro_any", "active_silver_bullet_any", "active_kill_zone_any", "is_late_ny",
        "setup_valid_facts_ready", "collection_grade", "collection_authorized", "trap_complete",
        "opposing_fvg_cleared", "zone_touched",
    ),
    "mandatory_gates": (
        "active_macro_any", "active_silver_bullet_any", "active_kill_zone_any", "is_late_ny",
        "setup_valid_facts_ready", "collection_grade", "collection_authorized", "trap_complete",
        "opposing_fvg_cleared", "zone_touched",
    ),
    "forbidden_conditions": (
        "active_macro_any", "active_silver_bullet_any", "active_kill_zone_any", "is_late_ny",
        "setup_valid_facts_ready", "collection_grade", "collection_authorized", "trap_complete",
        "opposing_fvg_cleared", "zone_touched",
    ),
}

# Keys that look like facts but are NOT condition facts. Named explicitly so the rejection says why.
NOT_CONDITION_FACTS: dict[str, str] = {
    "permanent_invalidation": "a setup lifecycle flag stored by the engine, not a condition fact; remove it",
    "engine_status": "a setup lifecycle state stored by the engine, not a condition fact; remove it",
    # The live U22 gate (unified_authority.py) never supplies this list; only the legacy engine path did.
    "active_macros": "not supplied to the live final-gate evaluation; use active_macro_any (true when any macro is active)",
}


def slots_for_key(key: str) -> list[str]:
    """Slots in which a canonical key is valid (for error messages)."""
    return [slot for slot, keys in SLOT_KEYS.items() if key in keys]


def check_fact_key(key: str, slot: str) -> None:
    """Raise ValueError unless `key` is a canonical fact valid in `slot`. No aliases, no fallbacks."""
    if key in NOT_CONDITION_FACTS:
        raise ValueError(f"{key!r}: {NOT_CONDITION_FACTS[key]}")
    if key not in FACT_CATALOG:
        raise ValueError(
            f"unknown fact key {key!r} (not a canonical fact; no aliases are accepted). "
            "Canonical keys are listed by get_v6_contract_schema under $defs.condition.properties.key"
        )
    allowed = SLOT_KEYS.get(slot, ())
    if key not in allowed:
        where = ", ".join(slots_for_key(key)) or "no slot"
        raise ValueError(
            f"fact {key!r} is not available in {slot}; it belongs in: {where}"
        )
