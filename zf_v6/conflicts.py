"""Phase 17: Explicit registry of ambiguities and conflicts inside skill/master-v6/SKILL.md.

The engine MUST NEVER silently resolve these conflicts. Unless the operator explicitly supplies
an approved resolution in the execution contract's `conflict_resolutions` field, every affected
gate remains fail-closed (status = CONFLICT_UNRESOLVED).
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class StrategyConflict:
    conflict_id: str
    title: str
    source_locations: tuple[str, ...]
    description: str
    allowed_resolutions: tuple[str, ...]
    proposed_resolution: str
    severity: str  # "HARD_GATE" | "PARAMETER" | "DEFINITION"


STRATEGY_CONFLICTS: dict[str, StrategyConflict] = {
    "C01_MIN_RR": StrategyConflict(
        conflict_id="C01_MIN_RR",
        title="Minimum RR: 1:3 (Module 07.A) vs 1:2 (Module 07.D & ADDITIONS 3 Rule 5)",
        source_locations=("Module 07.A #5", "Module 07.D", "ADDITIONS 3 Rule 5"),
        description=(
            "Module 07.A requires DOL giving minimum 3:1 RR at the lowest valid target, whereas "
            "Module 07.D and ADDITIONS 3 Rule 5 specify minimum RR 1:2 (and do not consistently "
            "specify whether TP1, TP2, or final DOL is the target)."
        ),
        allowed_resolutions=("MIN_3_TO_1_LOWEST_TARGET", "MIN_2_TO_1_TP2_OR_DOL", "MIN_2_TO_1_TP1", "MIN_3_TO_1_DOL", "DUAL_TP1_2_DOL_3"),
        proposed_resolution=(
            "Require explicit `minimum_rr` and `minimum_rr_target` per contract; default recommendation "
            "is 1:2 minimum on TP2/DOL for ADDITIONS 3 Rule 5 parity, or 1:3 if enforcing pure 07.A."
        ),
        severity="HARD_GATE",
    ),
    "C02_SINGLE_VS_MULTI_MODEL": StrategyConflict(
        conflict_id="C02_SINGLE_VS_MULTI_MODEL",
        title="Single primary execution model (07.B) vs multi-model references in examples",
        source_locations=("Module 07.B", "ADDITIONS 2 Format B"),
        description=(
            "Module 07.B forbids blending models ('Zgjidh modelin bazuar te setup-i. Mos i përziej.'), "
            "while scenario descriptions sometimes mention multiple concepts together (e.g., Sweep + OTE + FVG)."
        ),
        allowed_resolutions=("STRICT_SINGLE_PRIMARY_MODEL",),
        proposed_resolution="STRICT_SINGLE_PRIMARY_MODEL: exactly one primary_entry_model (1-22); store confluence separately.",
        severity="HARD_GATE",
    ),
    "C03_MSS_TIMEFRAME_OP": StrategyConflict(
        conflict_id="C03_MSS_TIMEFRAME_OP",
        title="MSS timeframe logic: M1 AND M5 vs M1 OR M5",
        source_locations=("ADDITIONS 2 Format B", "ADDITIONS 3 Rule 3", "Module 03.A", "Module 07.A"),
        description=(
            "ADDITIONS writes 'M1/M5 MSS me displacement' without stating whether BOTH M1 and M5 must "
            "confirm (AND) or EITHER M1 or M5 suffices (OR). Module 03.A and 07.A omit the exact timeframe."
        ),
        allowed_resolutions=("M1_OR_M5", "M1_AND_M5", "M1_ONLY", "M5_ONLY", "M5_OR_M15"),
        proposed_resolution="Require explicit `mss_timeframes` + `mss_timeframe_operator` in contract; recommended M5 (or M1 AND M5 for lower noise).",
        severity="HARD_GATE",
    ),
    "C04_INVALIDATION_TIMEFRAME_OP": StrategyConflict(
        conflict_id="C04_INVALIDATION_TIMEFRAME_OP",
        title="Permanent invalidation: M5 AND M15 vs M5 OR M15 body close",
        source_locations=("ADDITIONS 3 Rule 4", "ADDITIONS 4 (legacy)"),
        description=(
            "ADDITIONS 3 Rule 4 says 'mbyll qiri M5/M15 përtej kufirit Invalid' without explicitly stating "
            "whether M5 OR M15 kills the zone immediately, or M15 only, or both."
        ),
        allowed_resolutions=("ANY_OF_LISTED_TFS", "ALL_OF_LISTED_TFS", "M5_ONLY", "M15_ONLY"),
        proposed_resolution="ANY_OF_LISTED_TFS (first finalized close on M5 or M15 beyond invalidation kills the zone — safest fail-closed rule).",
        severity="HARD_GATE",
    ),
    "C05_DISPLACEMENT_DEFINITION": StrategyConflict(
        conflict_id="C05_DISPLACEMENT_DEFINITION",
        title="Exact quantitative displacement classification is undefined",
        source_locations=("Module 03.A", "Module 06.A (Kill Candle)", "ADDITIONS 3 Rule 2"),
        description=(
            "SKILL.md requires 'displacement-class candle' (1-3 candles after sweep leaving an FVG), "
            "but gives no numeric ATR multiple, minimum body/range ratio, or FVG minimum size."
        ),
        allowed_resolutions=("CONTRACT_EXPLICIT_PARAMS",),
        proposed_resolution=(
            "Require explicit `displacement_definition` in contract (min_atr_multiple, min_body_ratio, "
            "atr_period, require_fvg, min_fvg_size_ticks); do NOT inject an unapproved default."
        ),
        severity="DEFINITION",
    ),
    "C06_MSS_SWING_DEFINITION": StrategyConflict(
        conflict_id="C06_MSS_SWING_DEFINITION",
        title="Exact MSS swing pivot lookback and internal vs external rule undefined",
        source_locations=("Module 03.A #3", "Module 05.B"),
        description=(
            "SKILL.md states MSS must be 'i qartë, jo i brendshëm, jo kompleks' but does not specify "
            "fractal width k (e.g., 2 bars each side vs 3 bars) or exact criteria distinguishing internal CHoCH from MSS."
        ),
        allowed_resolutions=("CONTRACT_EXPLICIT_SWING_RULE",),
        proposed_resolution=(
            "Require explicit `mss_reference_rule` (pivot_k, swing_mode: APPROACH_EXTREME_SWING / EXPLICIT_LEVEL / "
            "PROTECTED_SWING) in the contract."
        ),
        severity="DEFINITION",
    ),
    "C07_FVG_BOUNDARY_BODY_VS_WICK": StrategyConflict(
        conflict_id="C07_FVG_BOUNDARY_BODY_VS_WICK",
        title="FVG boundary: candle bodies (Module 06.A) vs candle wicks (standard ICT / core.py)",
        source_locations=("Module 06.A #4", "Module 07.B #1", "core/__init__.py:fvg_at", "main.py:tf_levels"),
        description=(
            "Module 06.A #4 defines Bearish FVG as 'Gap midis trupave (formim 3-qirirësh)' and Model #1 says "
            "'Bodies maten, jo wicks', whereas `core.fvg_at` and `main.tf_levels` measure wick gaps (c1.high to c3.low)."
        ),
        allowed_resolutions=("WICK_BOUNDARY", "BODY_BOUNDARY"),
        proposed_resolution="Require explicit `boundary_mode` ('WICK' or 'BODY') in `opposing_fvg_rules` and `model_parameters`.",
        severity="DEFINITION",
    ),
    "C08_SHADOW_DELTA_TIMEFRAME": StrategyConflict(
        conflict_id="C08_SHADOW_DELTA_TIMEFRAME",
        title="Shadow Delta (>= 3x body) timeframe and doji rule unspecified",
        source_locations=("Module 03.A", "Iron Rule #16", "Section 6.4", "ADDITIONS 3 Rule 3"),
        description=(
            "SKILL.md mandates wick >= 3x body for stop-hunt validation, without specifying which timeframe "
            "(sweep candle TF vs M1 vs M5 vs M15), whether opposing wick counts, or how zero-body doji candles evaluate."
        ),
        allowed_resolutions=("CONTRACT_EXPLICIT_SHADOW_DELTA",),
        proposed_resolution="Require explicit timeframe, directional-wick-only rule, and doji min-wick threshold in `shadow_delta_requirement`.",
        severity="DEFINITION",
    ),
    "C09_CONVICTION_B_HTF_ALIGNMENT": StrategyConflict(
        conflict_id="C09_CONVICTION_B_HTF_ALIGNMENT",
        title="Conviction B HTF alignment conflict (Module 03.B vs Module 07.E)",
        source_locations=("Module 03.B", "Module 07.E"),
        description=(
            "Module 03.B allows Collection Grade B = '3/3, no HTF alignment' as AUTHORIZED with reduced conviction. "
            "Module 07.E defines Conviction B as 'Collection A ose B + 2nd Rank PDA + valid trigger + HTF alignment' — "
            "requiring HTF alignment even when Collection is B."
        ),
        allowed_resolutions=("REQUIRE_HTF_ALIGNMENT_FOR_B", "ALLOW_CONFLICTED_HTF_WITH_GRADE_B"),
        proposed_resolution="REQUIRE_HTF_ALIGNMENT_FOR_B (stricter, matches Module 07.E directly).",
        severity="HARD_GATE",
    ),
    "C10_TRAP_SCORE_FORMULA": StrategyConflict(
        conflict_id="C10_TRAP_SCORE_FORMULA",
        title="Trap Score X/9 (threshold 7-9/9) rubric is undefined",
        source_locations=("Section 7.1", "Section 7.3", "ADDITIONS 2"),
        description=(
            "Format A requires 'Trap Score: [7-9/9]' and Fallback Hierarchy uses 5-6/9 vs 7-9/9, "
            "but SKILL.md never defines the 9 scoring criteria."
        ),
        allowed_resolutions=("USE_GEMINI_PROVIDED_SCORE_WITH_EVIDENCE", "DEACTIVATE_NUMERIC_TRAP_SCORE_GATE", "PROPOSED_9_COMPONENT_PAPER_ONLY"),
        proposed_resolution=(
            "Do NOT invent a 9-point formula. Either accept Gemini's reported score with structured observable "
            "completion checks, or deactivate numeric 7/9 gating in favor of required_trap_completion."
        ),
        severity="HARD_GATE",
    ),
    "C11_SL_BEYOND_PDA_VS_SWEEP": StrategyConflict(
        conflict_id="C11_SL_BEYOND_PDA_VS_SWEEP",
        title="SL placement: beyond PDA (07.A) vs beyond trap/sweep extreme (07.C/D, ADDITIONS 3 Rule 5)",
        source_locations=("Module 07.A #4", "Module 07.C", "Module 07.D", "ADDITIONS 3 Rule 5", "Iron Rule #11"),
        description=(
            "Module 07.A #4 writes 'SL beyond PDA (jo beyond sweep-it)', directly contradicting Module 07.C/D, "
            "Iron Rule #11, and ADDITIONS 3 Rule 5 which mandate SL beyond the trap/sweep extreme + spread."
        ),
        allowed_resolutions=("BEYOND_TRAP_SWEEP_EXTREME_PLUS_SPREAD", "BEYOND_PDA_ONLY"),
        proposed_resolution="BEYOND_TRAP_SWEEP_EXTREME_PLUS_SPREAD (matches ADDITIONS 3 Rule 5 and Iron Rule #11 supreme authority).",
        severity="HARD_GATE",
    ),
    "C12_KILL_ZONE_WINDOWS": StrategyConflict(
        conflict_id="C12_KILL_ZONE_WINDOWS",
        title="NY Kill Zone / Pre-Open boundaries differ across sections",
        source_locations=("Module 00 Section 3.4", "Module 00 Section 3.10", "Module 01.A", "Module 07.B #1", "main.py:SESSIONS"),
        description=(
            "Section 3.4 lists NY Pre-Open 08:00-09:30, RTH 09:30, AM SB 10:00-11:00, PM 13:30-16:00 (and notes "
            "07:00 NY Pre-Market). Section 3.10 & Model #1 cite NY KZ 07:00-09:00 or 07:00-07:30 OR, while Module 00 "
            "3.11 marks 11:00-12:00 neutral (-10%) and 15:30-16:00 Late NY (-15%). Also Macro 'Last Hour' lists "
            "4 discrete minutes (3:15/3:40/3:50/4:00 PM) with overlapping ±10 min windows."
        ),
        allowed_resolutions=("EXPLICIT_CONTRACT_ALLOWED_KILL_ZONES",),
        proposed_resolution="Require explicit `allowed_kill_zones` enum list per setup contract and enforce DST-aware NY time.",
        severity="PARAMETER",
    ),
    "C13_XAUUSD_PIP_SIZE": StrategyConflict(
        conflict_id="C13_XAUUSD_PIP_SIZE",
        title="XAUUSD pip definition ambiguity ($0.10 vs $0.01 vs $1.00)",
        source_locations=("ADDITIONS 3 Rule 5", "Module 07.D", "ctrader.py:pipPosition"),
        description=(
            "ADDITIONS 3 Rule 5 gives XAUUSD SL '10-20 pip (zgjerim deri 25-30 pip)'. Depending on broker/trader "
            "convention, 1 gold pip is $0.10 (10-20 pip = $1.00-$2.00) or $1.00 (10-20 pip = $10-$20). "
            "Must read IC Markets cTrader `pipPosition` directly and confirm with operator."
        ),
        allowed_resolutions=("BROKER_PIP_POSITION", "XAU_PIP_0_10", "XAU_PIP_1_00"),
        proposed_resolution="BROKER_PIP_POSITION from IC Markets SYMBOL_BY_ID metadata (verified explicitly before live cutover).",
        severity="PARAMETER",
    ),
    "C14_MODULE_03_VS_05_ORDER": StrategyConflict(
        conflict_id="C14_MODULE_03_VS_05_ORDER",
        title="Module 03 Collection Gate (#3 Structure Shift) vs Module 05 (post-collection Structure)",
        source_locations=("Module 03.A #3", "Module 05.B"),
        description=(
            "Module 03 requires Structure Shift (CHoCH/MSS) to confirm Collection, while Module 05 states "
            "valid Structure forms 'PAS collection të konfirmuar (Module 03)' — creating a literal circularity."
        ),
        allowed_resolutions=("NON_CIRCULAR_SHIFT_COMPLETES_COLLECTION_THEN_VALIDATES_DELIVERY",),
        proposed_resolution=(
            "Break circularity exactly as requested in Phase 7: (1) Sweep -> (2) Displacement (1-3 bars + FVG) -> "
            "(3) Post-sweep MSS completes Collection (Module 03), then Module 05 validates delivery structure "
            "and subsequent BOS/alignment."
        ),
        severity="DEFINITION",
    ),
}


# Canonical, single-source-of-truth PAPER-ONLY development profile for C01-C14.
# EVERY `resolution` string is strictly validated against STRATEGY_CONFLICTS[id].allowed_resolutions!
# NEVER active in production (`live`) mode — unapproved conflicts stay FAIL-CLOSED in live!
PAPER_ONLY_DEV_PROFILE: dict[str, dict] = {
    "C01_MIN_RR": {
        "resolution": "DUAL_TP1_2_DOL_3",
        "paper_only": True,
        "tp1_min_rr": "2.0",
        "dol_min_rr": "3.0",
        "note": "Provisional dual-target PAPER comparison vs pure 07.A (3:1 lowest) and 07.D (2:1). Not prod-approved.",
    },
    "C02_SINGLE_VS_MULTI_MODEL": {"resolution": "STRICT_SINGLE_PRIMARY_MODEL", "paper_only": True},
    "C03_MSS_TIMEFRAME_OP": {"resolution": "M1_OR_M5", "paper_only": True},
    "C04_INVALIDATION_TIMEFRAME_OP": {"resolution": "ANY_OF_LISTED_TFS", "paper_only": True},
    "C05_DISPLACEMENT_DEFINITION": {"resolution": "CONTRACT_EXPLICIT_PARAMS", "paper_only": True},
    "C06_MSS_SWING_DEFINITION": {"resolution": "CONTRACT_EXPLICIT_SWING_RULE", "paper_only": True},
    "C07_FVG_BOUNDARY_BODY_VS_WICK": {
        "resolution": "WICK_BOUNDARY",
        "paper_only": True,
        "note": "Models #1/#6/#7/#8 independently mandate BODY_BOUNDARY regardless of global C07 default.",
    },
    "C08_SHADOW_DELTA_TIMEFRAME": {"resolution": "CONTRACT_EXPLICIT_SHADOW_DELTA", "paper_only": True},
    "C09_CONVICTION_B_HTF_ALIGNMENT": {"resolution": "REQUIRE_HTF_ALIGNMENT_FOR_B", "paper_only": True},
    "C10_TRAP_SCORE_FORMULA": {"resolution": "PROPOSED_9_COMPONENT_PAPER_ONLY", "paper_only": True},
    "C11_SL_BEYOND_PDA_VS_SWEEP": {"resolution": "BEYOND_TRAP_SWEEP_EXTREME_PLUS_SPREAD", "paper_only": True},
    "C12_KILL_ZONE_WINDOWS": {"resolution": "EXPLICIT_CONTRACT_ALLOWED_KILL_ZONES", "paper_only": True},
    "C13_XAUUSD_PIP_SIZE": {"resolution": "BROKER_PIP_POSITION", "paper_only": True},
    "C14_MODULE_03_VS_05_ORDER": {"resolution": "NON_CIRCULAR_SHIFT_COMPLETES_COLLECTION_THEN_VALIDATES_DELIVERY", "paper_only": True},
}

# Server-controlled approved LIVE production resolutions.
# EMPTY until explicitly signed off by the operator — Gemini contracts CANNOT approve themselves!
# Operator-approved Unified LIVE resolutions. Contract parameters are still
# validated independently; these values never waive missing evidence.
APPROVED_LIVE_POLICIES: dict[str, tuple[str, ...]] = {
    "C01_MIN_RR": ("DUAL_TP1_2_DOL_3",),
    "C02_SINGLE_VS_MULTI_MODEL": ("STRICT_SINGLE_PRIMARY_MODEL",),
    "C03_MSS_TIMEFRAME_OP": ("M1_OR_M5",),
    "C04_INVALIDATION_TIMEFRAME_OP": ("ANY_OF_LISTED_TFS",),
    "C05_DISPLACEMENT_DEFINITION": ("CONTRACT_EXPLICIT_PARAMS",),
    "C06_MSS_SWING_DEFINITION": ("CONTRACT_EXPLICIT_SWING_RULE",),
    "C07_FVG_BOUNDARY_BODY_VS_WICK": ("BODY_BOUNDARY", "WICK_BOUNDARY"),
    "C08_SHADOW_DELTA_TIMEFRAME": ("CONTRACT_EXPLICIT_SHADOW_DELTA",),
    "C09_CONVICTION_B_HTF_ALIGNMENT": ("REQUIRE_HTF_ALIGNMENT_FOR_B",),
    "C10_TRAP_SCORE_FORMULA": ("DEACTIVATE_NUMERIC_TRAP_SCORE_GATE",),
    "C11_SL_BEYOND_PDA_VS_SWEEP": ("BEYOND_TRAP_SWEEP_EXTREME_PLUS_SPREAD",),
    "C12_KILL_ZONE_WINDOWS": ("EXPLICIT_CONTRACT_ALLOWED_KILL_ZONES",),
    "C13_XAUUSD_PIP_SIZE": ("BROKER_PIP_POSITION",),
    "C14_MODULE_03_VS_05_ORDER": (
        "NON_CIRCULAR_SHIFT_COMPLETES_COLLECTION_THEN_VALIDATES_DELIVERY",
    ),
}

# Fail-fast import-time verification: zero enum drift allowed between registry and PAPER profile!
for _cid, _entry in PAPER_ONLY_DEV_PROFILE.items():
    assert _cid in STRATEGY_CONFLICTS, f"Unknown conflict ID in PAPER_ONLY_DEV_PROFILE: {_cid}"
    assert _entry["resolution"] in STRATEGY_CONFLICTS[_cid].allowed_resolutions, (
        f"Enum drift on {_cid}: {_entry['resolution']!r} not in {STRATEGY_CONFLICTS[_cid].allowed_resolutions}"
    )


def canonical_paper_resolutions() -> dict[str, str]:
    """Return the single canonical PAPER-only conflict resolution map (never used in live!)."""
    return {cid: entry["resolution"] for cid, entry in PAPER_ONLY_DEV_PROFILE.items()}


def is_approved_for_live(conflict_id: str, value: str) -> bool:
    """Return True ONLY if operator explicitly approved (conflict_id, value) in APPROVED_LIVE_POLICIES."""
    allowed = APPROVED_LIVE_POLICIES.get(conflict_id, ())
    return isinstance(value, str) and value in allowed


def resolve_conflict(contract_resolutions: dict | None, conflict_id: str) -> str | None:
    """Return the explicitly valid resolution string for `conflict_id`, or None (fail-closed)."""
    if not isinstance(contract_resolutions, dict):
        return None
    spec = STRATEGY_CONFLICTS.get(conflict_id)
    if spec is None:
        return None
    val = contract_resolutions.get(conflict_id)
    if isinstance(val, str) and val in spec.allowed_resolutions:
        return val
    return None


def conflict_report() -> list[dict]:
    """Serializable list of all strategy conflicts for API/docs/diagnostics."""
    return [
        {
            "conflict_id": c.conflict_id,
            "title": c.title,
            "source_locations": list(c.source_locations),
            "description": c.description,
            "allowed_resolutions": list(c.allowed_resolutions),
            "proposed_resolution": c.proposed_resolution,
            "severity": c.severity,
            "status": "UNRESOLVED",
            "paper_dev_assumption": PAPER_ONLY_DEV_PROFILE.get(c.conflict_id),
        }
        for c in STRATEGY_CONFLICTS.values()
    ]


def unresolved_conflict_entries(state: dict) -> list[str]:
    """Read-only diagnostic: the FULL, untruncated list of gate/blocking entries whose
    status is CONFLICT_UNRESOLVED. Each entry keeps its gate key, status and complete
    detail - including the conflict ID (e.g. ``U21_SL_AND_LIVE_RR=CONFLICT_UNRESOLVED:
    C01_MIN_RR unresolved: ...``) - so a conflict can never be hidden by the
    ``blocking_reasons[:10]`` display truncation in status_summary surfaces.

    Exposes gate keys and gate details only (the same strings already stored in
    ``state_json.blocking_reasons`` / ``state_json.gate_matrix``) - never contract
    contents, credentials or other secrets. Never mutates ``state``.
    """
    out: list[str] = []
    seen: set[str] = set()
    gm = state.get("gate_matrix") or {}
    if isinstance(gm, dict):
        for key, g in gm.items():
            if isinstance(g, dict) and g.get("status") == "CONFLICT_UNRESOLVED":
                entry = f"{key}={g.get('status')}: {g.get('detail', '')}"
                if entry not in seen:
                    seen.add(entry)
                    out.append(entry)
    # Fallback/supplement: rows without a gate_matrix (legacy) - scan the FULL stored
    # blocking list, not the [:10] view.
    for e in state.get("blocking_reasons") or []:
        if isinstance(e, str) and "=CONFLICT_UNRESOLVED" in e and e not in seen:
            seen.add(e)
            out.append(e)
    return out
