"""Agent Policy Consolidation — shared immutable feature snapshot, shadow evaluator and cutover guard.

No decision in this module ever sends Telegram and no function here can loosen a gate:

  * `build_shared_feature_snapshot(shared)` computes ATR, swings, sweep, displacement, FVG, MSS,
    spread and liquidity distances ONCE from the already-built SharedMarketFacts and returns a
    deeply immutable snapshot (MappingProxyType / tuples / strings). Every consumer of the
    consolidated policy receives the exact same object.
  * `classify_legacy_block(block)` maps every legacy hard block string (zf_v6/agent_bridge.py
    safety_blocks / missing_required) to the canonical gate that owns it. Unmapped blocks are
    UNEXPLAINED and force a fail-closed proposed verdict.
  * `evaluate_shadow(shared, agent_res, legacy_decision, ...)` computes the PROPOSED (consolidated)
    decision from canonical data only and records:
        legacy decision, proposed decision, gate differences, reason for every difference,
        hard blocks that would be lost (must always be []).
    Advisory/measure-only voters can never veto; their failure never changes the decision.
  * `record_policy_shadow(...)` writes a diagnostic row into zf_agent_policy_shadow
    (migration 006) when called. The production pipeline calls it for the first row, a
    decision/status/reason transition, or a 15-minute heartbeat; evaluation itself is unchanged.
"""
from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation
from types import MappingProxyType
from typing import Any, Mapping

from .agent_policy_registry import (
    DISABLED,
    HARD_CANONICAL,
    MEASURE_ONLY,
    MERGED,
    REGISTRY_VERSION,
    SHADOW_VALUE,
    SOFT_WATCH,
    WEIGHTED_SCORING_ENABLED,
    ROLLBACK_FLAG,
    AgentPolicy,
    export_policy_registry,
    get_agent_policy,
    validate_registry,
)
from .agent_policy_consolidated import evaluate_consolidated
from .conditions import (
    CONFLICT_UNRESOLVED as _COND_CONFLICT,
    FAIL as _COND_FAIL,
    NOT_APPLICABLE as _COND_NA,
    PASS as _COND_PASS,
    PENDING as _COND_PENDING,
    evaluate_condition,
)
from .decimal_utils import to_decimal
from .structure import compute_atr, confirmed_swings

POLICY_VERSION = "agent_policy_consolidation.v1"
SHADOW_TABLE = "zf_agent_policy_shadow"

# ---------------------------------------------------------------------------
# 1. Shared immutable feature snapshot (computed once per evaluation)
# ---------------------------------------------------------------------------

_FEATURE_SNAPSHOT_KEYS = (
    "snapshot_id", "computed_at_ms",
    "atr", "swings", "sweep", "displacement", "fvg", "mss", "spread", "liquidity_distances",
    "canonical",
)


def _freeze(obj: Any) -> Any:
    if isinstance(obj, MappingProxyType):
        return obj
    if isinstance(obj, dict):
        return MappingProxyType({str(k): _freeze(v) for k, v in obj.items()})
    if isinstance(obj, (list, tuple)):
        return tuple(_freeze(v) for v in obj)
    if isinstance(obj, Decimal):
        return str(obj)
    return obj


def _thaw(obj: Any) -> Any:
    """Inverse of `_freeze` for JSON persistence (MappingProxyType / tuples only)."""
    if isinstance(obj, MappingProxyType):
        return {k: _thaw(v) for k, v in obj.items()}
    if isinstance(obj, dict):
        return {k: _thaw(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_thaw(v) for v in obj]
    return obj


def _dec_str(value: Any) -> str | None:
    if value is None:
        return None
    try:
        return str(to_decimal(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _distance(price: Any, level: Any) -> str | None:
    try:
        return str(abs(to_decimal(price) - to_decimal(level)))
    except (InvalidOperation, ValueError, TypeError):
        return None


def build_shared_feature_snapshot(shared: dict) -> MappingProxyType:
    """Compute the canonical shared features ONCE and return a deeply immutable snapshot."""
    bars = shared.get("bars_by_tf") or {}
    m1 = list(bars.get("M1") or [])
    m5 = list(bars.get("M5") or [])
    m15 = list(bars.get("M15") or [])

    atr_m1 = compute_atr(m1, len(m1) - 1, 14) if m1 else None
    atr_m5 = compute_atr(m5, len(m5) - 1, 14) if m5 else None
    swings_m1 = tuple(confirmed_swings(m1, 2)) if m1 else ()
    swings_m5 = tuple(confirmed_swings(m5, 2)) if m5 else ()
    swings_m15 = tuple(confirmed_swings(m15, 2)) if m15 else ()

    def _last_swing(swings: tuple) -> dict | None:
        if not swings:
            return None
        p = swings[-1]
        return {"swing_id": p.swing_id, "tf": p.tf, "kind": p.kind, "level": str(p.level),
                "confirmed_at_ms": p.confirmed_at_ms}

    col = shared.get("collection") or {}
    ifvg = shared.get("ifvg") or {}
    risk = shared.get("risk") or {}
    trap = shared.get("trap") or {}
    contract = shared.get("effective_contract") or shared.get("contract") or {}
    lv = (contract.get("original_levels") or {}) if isinstance(contract, dict) else {}
    col_req = (contract.get("collection_requirements") or {}) if isinstance(contract, dict) else {}

    sweep = col.get("sweep") or {}
    disp = col.get("displacement") or {}
    shift = col.get("structure_shift") or {}
    exec_price = risk.get("executable_price")

    distances: dict[str, str | None] = {}
    if exec_price is not None:
        for idx, lvl in enumerate(col_req.get("required_sweep_levels") or []):
            distances[f"sweep_level_{idx}"] = _distance(exec_price, lvl)
        for key in ("tp1", "tp2", "tp3", "structural_sl", "invalidation_level"):
            if lv.get(key) is not None:
                distances[key] = _distance(exec_price, lv[key])
        obj = (contract.get("ilos_context") or {}).get("original_primary_objective") if isinstance(contract, dict) else None
        if isinstance(obj, dict) and obj.get("level") is not None:
            distances["original_primary_objective"] = _distance(exec_price, obj["level"])

    # --- Canonical primitives for the consolidated evaluator (frozen like everything else) ---
    sess = shared.get("session")

    def _sa(name: str, default: Any = None) -> Any:
        return getattr(sess, name, default) if sess is not None else default

    inv = shared.get("invalidation") or {}
    ilos = shared.get("ilos") or {}
    pda = shared.get("pda") or {}
    model = shared.get("model") or {}
    filt = shared.get("model_filters") or {}
    htf = shared.get("live_htf") or {}
    fg_c = contract.get("final_gates") if isinstance(contract, dict) else None
    ident_c = contract.get("identity") if isinstance(contract, dict) else None
    pda_ctx = contract.get("pda_context") if isinstance(contract, dict) else None
    em = contract.get("execution_model") if isinstance(contract, dict) else None
    mp = (em.get("model_parameters") or {}) if isinstance(em, dict) else {}
    now_c = shared.get("snapshot_ts_ms")
    conf_ts_c = shared.get("confirmation_ts_ms")

    # Contract AST statuses computed ONCE from the same shared facts (same rules as U22).
    ast: dict[str, Any] = {"status": None, "macro": None, "reeval": None, "mandatory": None, "forbidden": None}
    if isinstance(fg_c, dict) and now_c is not None:
        try:
            macro_facts = {
                "active_macro_any": {"value": bool(_sa("active_macros", ())), "timestamp_ms": now_c},
                "active_silver_bullet_any": {"value": bool(_sa("active_silver_bullets", ())), "timestamp_ms": now_c},
                "active_kill_zone_any": {"value": bool(_sa("active_kill_zones", ())), "timestamp_ms": now_c},
                "is_late_ny": {"value": bool(_sa("is_late_ny", False)), "timestamp_ms": now_c},
                "collection_grade": {"value": col.get("grade"), "timestamp_ms": col.get("collection_ts_ms")},
                "collection_authorized": {"value": bool(col.get("authorized")), "timestamp_ms": col.get("collection_ts_ms")},
                "trap_complete": {"value": trap.get("phase") == "COMPLETE", "timestamp_ms": trap.get("completion_ts_ms")},
                "opposing_fvg_cleared": {"value": ifvg.get("status") in (_COND_PASS, _COND_NA),
                                          "timestamp_ms": ifvg.get("inversion_ts_ms")},
                "zone_touched": {"value": bool(shared.get("zone_touched")), "timestamp_ms": pda.get("first_touch_ms")},
                "setup_valid_facts_ready": {"value": pda.get("status") == _COND_PASS and ilos.get("status") == _COND_PASS,
                                            "timestamp_ms": now_c},
                **(shared.get("external_facts") or {}),
            }
            m_ast = evaluate_condition(fg_c["macro_conditions"], macro_facts)
            r_ast = evaluate_condition(fg_c["re_evaluation_conditions"], macro_facts)
            md_ast = evaluate_condition(fg_c["mandatory_gates"], macro_facts)
            fb_ast = evaluate_condition(fg_c["forbidden_conditions"], macro_facts)
            fb_st = _COND_FAIL if fb_ast.is_pass() else (
                _COND_PASS if fb_ast.status in (_COND_FAIL, _COND_NA) else fb_ast.status)
            ast_sts = (m_ast.status, r_ast.status, md_ast.status, fb_st)
            if _COND_CONFLICT in ast_sts:
                ast_st = _COND_CONFLICT
            elif all(s in (_COND_PASS, _COND_NA) for s in ast_sts):
                ast_st = _COND_PASS
            elif _COND_FAIL in ast_sts:
                ast_st = _COND_FAIL
            else:
                ast_st = _COND_PENDING
            ast = {"status": ast_st, "macro": m_ast.status, "reeval": r_ast.status,
                   "mandatory": md_ast.status, "forbidden": fb_st}
        except Exception as exc:  # AST cannot be evaluated -> UNKNOWN (fail closed)
            ast = {"status": "UNKNOWN", "macro": None, "reeval": None, "mandatory": None,
                   "forbidden": None, "error": f"{type(exc).__name__}: {exc}"}

    sweep_c = col.get("sweep") or {}
    sd_c = sweep_c.get("shadow_delta") or {}
    disp_c = col.get("displacement") or {}
    shift_c = col.get("structure_shift") or {}

    def _tri(v):
        # Tri-state safety primitives: MISSING (None) stays UNKNOWN for the consolidated gates.
        # Coercing missing -> False would turn "no data" into an explicit FAIL or a vacuous PASS.
        return None if v is None else bool(v)

    canonical = {
        "now_ms": now_c,
        "confirmation_ts_ms": conf_ts_c,
        "quote_ts_ms": shared.get("quote_ts_ms"),
        "feed_reliable": _tri(shared.get("feed_reliable")),
        "feed_issues": list(shared.get("feed_issues") or []),
        "connected": _tri(shared.get("connected")),
        "zone_touched": bool(shared.get("zone_touched")),
        "session": {
            "ny_time": str(_sa("ny_time", "")),
            "kz_ok": _tri(shared.get("kz_ok")),
            "lunch": None if sess is None else _tri(getattr(sess, "is_ny_lunch", None)),
            "weekend": None if sess is None else _tri(getattr(sess, "is_weekend_closed", None)),
            "late_ny": None if sess is None else _tri(getattr(sess, "is_late_ny", None)),
        },
        "invalidation": {"status": inv.get("status"), "invalidated": bool(inv.get("invalidated")),
                         "invalidation_ts_ms": inv.get("invalidation_ts_ms")},
        "ilos": {"status": ilos.get("status")},
        "trap": {"status": trap.get("status"), "phase": trap.get("phase"),
                 "lure_count": None if trap.get("lure_bar_ids") is None else len(trap.get("lure_bar_ids") or ()),
                 "completion_ts_ms": trap.get("completion_ts_ms")},
        "collection": {
            "status": col.get("status"), "grade": col.get("grade"),
            "collection_ts_ms": col.get("collection_ts_ms"),
            "sweep_status": sweep_c.get("status"), "sweep_confirmed": _tri(sweep_c.get("confirmed")),
            "shadow_delta_status": sd_c.get("status"),
            "displacement_status": disp_c.get("status"), "displacement_confirmed": _tri(disp_c.get("confirmed")),
            "shift_status": shift_c.get("status"), "shift_confirmed": _tri(shift_c.get("confirmed")),
        },
        "ifvg": {"status": ifvg.get("status"), "type4_trap_detected": _tri(ifvg.get("type4_trap_detected")),
                 "inversion_ts_ms": ifvg.get("inversion_ts_ms")},
        "pda": {"status": pda.get("status"), "needs_reanalysis": bool(pda.get("needs_reanalysis"))},
        "model": {"model_id": model.get("model_id"), "support_status": model.get("support_status"),
                  "status": model.get("status"),
                  "model_trigger_verified": bool(model.get("model_trigger_verified")),
                  "execution_price_valid": bool(model.get("execution_price_valid")),
                  "missed_entry": bool(model.get("missed_entry"))},
        "risk": {"status": risk.get("status"), "spread_ok": _tri(risk.get("spread_ok"))},
        "model_filters": {
            "lrlr_status": (filt.get("model_15_lrlr") or {}).get("status"),
            "high_resistance_detected": _tri((filt.get("model_16_high_resistance") or {}).get("high_resistance_detected")),
        },
        "contract": {
            "has_identity": isinstance(ident_c, dict) and bool(ident_c),
            "has_final_gates": isinstance(fg_c, dict) and bool(fg_c),
            "has_execution_model": isinstance(em, dict) and bool(em),
            "has_valid_until": isinstance(ident_c, dict) and ("valid_until_ms" in ident_c),
            "valid_until_ms": ident_c.get("valid_until_ms") if isinstance(ident_c, dict) else None,
            "original_conviction": ident_c.get("original_conviction") if isinstance(ident_c, dict) else None,
            "pda_rank": pda_ctx.get("pda_rank") if isinstance(pda_ctx, dict) else None,
            "collection_grade_required": list(fg_c.get("collection_grade_required") or ()) if isinstance(fg_c, dict) else [],
            "conviction_required": list(fg_c.get("conviction_required") or ()) if isinstance(fg_c, dict) else [],
            "required_context_agents": list(mp.get("required_context_agents") or ()),
        },
        "live_htf": {"htf_available": bool(htf.get("htf_available")),
                     "live_htf_aligned": bool(htf.get("live_htf_aligned"))},
        "ast": ast,
    }

    snapshot = {
        "canonical": canonical,
        "snapshot_id": shared.get("snapshot_id"),
        "computed_at_ms": shared.get("snapshot_ts_ms"),
        "atr": {"M1": _dec_str(atr_m1), "M5": _dec_str(atr_m5), "period": 14},
        "swings": {
            "M1": {"count": len(swings_m1), "last": _last_swing(swings_m1)},
            "M5": {"count": len(swings_m5), "last": _last_swing(swings_m5)},
            "M15": {"count": len(swings_m15), "last": _last_swing(swings_m15)},
        },
        "sweep": {"status": sweep.get("status"), "confirmed": bool(sweep.get("confirmed")),
                  "sweep_ts_ms": sweep.get("sweep_ts_ms")},
        "displacement": {"status": disp.get("status"), "confirmed": bool(disp.get("confirmed"))},
        "fvg": {"collection_status": disp.get("status"), "ifvg_status": ifvg.get("status"),
                "type4_trap_detected": bool(ifvg.get("type4_trap_detected"))},
        "mss": {"status": shift.get("status"), "confirmed": bool(shift.get("confirmed"))},
        "spread": {"value": _dec_str(risk.get("spread")), "spread_ok": bool(risk.get("spread_ok"))},
        "trap_phase": trap.get("phase"),
        "liquidity_distances": distances,
        "feature_keys": _FEATURE_SNAPSHOT_KEYS,
    }
    return _freeze(snapshot)


# ---------------------------------------------------------------------------
# 2. Legacy hard block -> canonical gate mapping (zero safety gate may be lost)
# ---------------------------------------------------------------------------

# disposition:
#   RETAINED_HARD           -> canonical deterministic gate keeps the veto (HARD_CANONICAL)
#   RETAINED_MODEL_REQUIRED -> canonical model-required dependency keeps the veto (missing dep = BLOCK)
#   DROPPED_ADVISORY        -> advisory/measure-only opinion; documented difference, no safety loss
#   UNEXPLAINED             -> never silently dropped; forces fail-closed verdict
_BLOCK_RULES: tuple[tuple[str, str, str, str, str], ...] = (
    ("FEED_UNRELIABLE", "U05_FEED_AND_DATA_HEALTH", "feed", "RETAINED_HARD",
     "canonical market_feed.check_data_health owns feed reliability"),
    ("HIGH_IMPACT_NEWS", "U06_HARD_SAFETY_BLOCKS", "news", "RETAINED_HARD",
     "canonical news window owns the hard veto"),
    ("ABNORMAL_SPREAD", "U06_HARD_SAFETY_BLOCKS", "spread", "RETAINED_HARD",
     "canonical risk.spread check owns the hard veto"),
    ("TYPE_4_CHOCH_TRAP", "U17_MANIPULATION_TRAPS", "manipulation", "RETAINED_HARD",
     "canonical deterministic opposing trap (ifvg.type4_trap_detected)"),
    ("LIQUIDITY_TRAP_CONFIRMED", "U17_MANIPULATION_TRAPS", "manipulation", "RETAINED_HARD",
     "canonical deterministic confirmed opposing trap (trap cycle)"),
    ("FALSE_CONFIRMATION_PROOF", "U19_FALSE_CONFIRM_PROOF", "false_confirm", "RETAINED_HARD",
     "deterministic direction/TF/levels/sequence contradiction (canonical price action)"),
    ("QC_AGENT_ERROR", "U20_QC_AND_SUPERVISOR_OK", "quality", "RETAINED_HARD",
     "schema/arithmetic/agent-error safety is HARD_CANONICAL via U20"),
    ("QC_CRITICAL_ISSUES", "U20_QC_AND_SUPERVISOR_OK", "quality", "RETAINED_HARD",
     "schema/hallucination/unsupported-block/contradiction is HARD_CANONICAL via U20"),
    ("SUPERVISOR_CRITICAL_FAULT", "U20_QC_AND_SUPERVISOR_OK", "supervisor", "RETAINED_HARD",
     "supervisor errors are HARD fail-closed"),
    ("AGENT_ERROR(", "U20_QC_AND_SUPERVISOR_OK", "supervisor", "RETAINED_HARD",
     "watchdog fail-closed: a crashing required worker is never treated as support"),
    ("MODEL_REQUIRED_AGENT(", "MODEL_REQUIRED_DEPENDENCY", "ltf/magnets/momentum", "RETAINED_MODEL_REQUIRED",
     "missing required dependency = BLOCK"),
    ("MODEL_REQUIRED_UNAVAILABLE(", "MODEL_REQUIRED_DEPENDENCY", "ltf/magnets/momentum", "RETAINED_MODEL_REQUIRED",
     "missing required dependency = BLOCK"),
    ("NEWS_CALENDAR_UNAVAILABLE", "U06_HARD_SAFETY_BLOCKS", "news", "RETAINED_HARD",
     "missing/stale news calendar is never PASS"),
    ("SPREAD_BASELINE_PENDING", "U06_HARD_SAFETY_BLOCKS", "spread", "RETAINED_HARD",
     "missing spread baseline is never NORMAL"),
    ("HTF_BARS_UNAVAILABLE", "U28_HTF_LIVE_CONTEXT", "htf", "RETAINED_HARD",
     "missing live HTF is UNAVAILABLE, never ALIGNED"),
    # --- DROPPED_ADVISORY: legacy advisory / weighted-voting veto strings that the proposed
    # policy would NOT apply. They are NEVER safety blocks; recorded for the counterfactual
    # (hypothetical) decision only. Emission stays DISABLED and the champion is unchanged.
    ("ADVISORY_VETO(", None, "advisory", "DROPPED_ADVISORY",
     "advisory veto removed: advisory/measure-only voters have no veto under the consolidated policy"),
    ("ADVISORY_BLOCK(", None, "advisory", "DROPPED_ADVISORY",
     "advisory veto removed: advisory/measure-only voters have no veto under the consolidated policy"),
    ("CONSENSUS_VETO(", None, "consensus", "DROPPED_ADVISORY",
     "consensus veto disabled forever (CONSENSUS_CAN_VETO=False, weighted scoring OFF)"),
    ("INSTITUTION_VETO(", None, "institution", "DROPPED_ADVISORY",
     "institution runtime voter disabled (narrative/measurement only)"),
    ("MANIPULATION_NARRATIVE", None, "manipulation", "DROPPED_ADVISORY",
     "manipulation narrative has no veto; only the deterministic confirmed opposing trap (U17) blocks"),
    ("FALSE_CONFIRM_NARRATIVE", None, "false_confirm", "DROPPED_ADVISORY",
     "false_confirm narrative has no veto; only deterministic direction/TF/levels/sequence contradictions block"),
    ("QC_RANK_ONLY(", None, "quality", "DROPPED_ADVISORY",
     "quality WATCH ranking has no veto and can never promote B -> A"),
)

# Dispositions that can NEVER be relaxed by the proposed policy.
NON_RELAXABLE_CLASSES = ("RETAINED_HARD", "RETAINED_MODEL_REQUIRED", "UNEXPLAINED")

_HARD_FALSE_PROOF_TOKENS = ("PUSH_ERASED", "OPPOSITE_ENGULFING", "BACK_INTO_ZONE")


def classify_legacy_block(block: str) -> dict:
    """Map one legacy hard block string to its canonical owner. Unknown blocks are UNEXPLAINED."""
    text = str(block)
    for prefix, gate, owner, disposition, reason in _BLOCK_RULES:
        if text.startswith(prefix) or prefix in text:
            return {"block": text, "classification": disposition, "canonical_gate": gate,
                    "owner": owner, "reason": reason}
    return {"block": text, "classification": "UNEXPLAINED", "canonical_gate": None,
            "owner": None, "reason": "unmapped legacy block: fail closed until mapped to a canonical gate"}


# ---------------------------------------------------------------------------
# 3. Shadow evaluation (proposed policy decision vs champion decision)
# ---------------------------------------------------------------------------

def evaluate_shadow(
    shared: dict,
    agent_res: dict,
    legacy_decision: str,
    *,
    legacy_engine_status: str | None = None,
    cycle_id: str | None = None,
    feature_snapshot: MappingProxyType | None = None,
) -> dict:
    """Return the shadow comparison between the champion decision and the consolidated policy.

    The proposed decision can NEVER be more permissive than the legacy decision:
      * every legacy hard block is either retained by a canonical gate or flagged UNEXPLAINED
        (which forces a fail-closed WAIT);
      * advisory / measure-only / disabled voters never block, and their failure is recorded
        as a documented advisory-veto removal only if the bridge actually raised a block for them.

    Counterfactual diagnostics (HYPOTHETICAL ONLY — never emitted, never persisted to state):
      * `would_remove_vetoes` lists every legacy advisory veto the proposed policy would drop;
      * `counterfactual_decision` shows what the proposed policy WOULD decide if those vetoes were
        removed (it may be MORE PERMISSIVE than the champion decision);
      * hard safety blocks, model-required deps and unknown blocks are never relaxable;
      * `emission_allowed` is always False and `telegram_sends` is always 0.
    """
    features = feature_snapshot if feature_snapshot is not None else build_shared_feature_snapshot(shared)
    legacy_blocks: list[str] = list(agent_res.get("safety_blocks") or []) + list(agent_res.get("missing_required") or [])
    classified = [classify_legacy_block(b) for b in legacy_blocks]

    retained_hard: list[str] = []
    retained_model_required: list[str] = []
    dropped_advisory: list[str] = []
    unexplained: list[str] = []
    for c in classified:
        cls = c["classification"]
        if cls == "RETAINED_HARD":
            retained_hard.append(c["block"])
        elif cls == "RETAINED_MODEL_REQUIRED":
            retained_model_required.append(c["block"])
        elif cls == "DROPPED_ADVISORY":
            dropped_advisory.append(c["block"])
        else:
            unexplained.append(c["block"])

    # Advisory/measure-only/disabled voters that were wrongly recorded as BLOCK/FAIL with a
    # blocking_effect: documented separately as advisory-veto removals (never a safety loss).
    reconciled = agent_res.get("reconciled") or {}
    advisory_veto_removals: list[dict] = []
    for key, rec in reconciled.items():
        if not isinstance(rec, dict):
            continue
        policy = next((p for p in export_policy_registry()["agents"] if p["bridge_key"] == key), None)
        if policy is None:
            continue
        if policy["classification"] in (SOFT_WATCH, MEASURE_ONLY, DISABLED) and policy["can_veto"] is False:
            eff = str(rec.get("effective_status") or "")
            be = str(rec.get("blocking_effect") or "")
            # NOTE: MODEL_REQUIRED_BLOCK is a contract-declared required dependency (missing required
            # dependency = BLOCK) and is retained through the canonical model gate; it is never
            # dropped as an "advisory veto".
            if eff in ("BLOCK", "FAIL") and be in ("HARD_BLOCK", "BLOCK"):
                advisory_veto_removals.append({
                    "agent": key, "classification": policy["classification"],
                    "legacy_effective_status": eff, "legacy_blocking_effect": be,
                    "reason": "advisory/measure-only voter has no veto under the consolidated policy",
                })

    # Zero hard block may be lost: an UNEXPLAINED block is never dropped (fail closed).
    # Retained blocks stay hard; dropped advisory blocks only appear if a non-canonical voter
    # produced a hard block, which is documented as an advisory-veto removal.
    unexplained_differences = list(unexplained)
    for item in advisory_veto_removals:
        if not any(item["agent"] in b for b in legacy_blocks):
            unexplained_differences.append(
                f"ADVISORY_VETO_WITHOUT_MAPPED_BLOCK:{item['agent']}"
            )

    # Real consolidated evaluation: feature providers + required hard gates (G01..G28) + 33 role
    # outcomes, all computed from the SAME immutable snapshot and the real reconciled agent output.
    # This is a genuine alternate path (not a copy of the legacy decision): a required gate that
    # is FAIL or UNKNOWN makes the consolidated verdict WAIT.
    consolidated_evaluation = evaluate_consolidated(
        features, agent_res, unexplained=unexplained_differences,
    )

    proposed_hard_blocks = retained_hard + retained_model_required
    # Proposed decision (production authorization view): identical to legacy unless deterministic
    # checks say strictly WAIT. It can NEVER be more permissive than the champion.
    if unexplained_differences:
        proposed_decision = "WAIT"
    elif legacy_decision == "ENTER NOW" and proposed_hard_blocks:
        proposed_decision = "WAIT"
    else:
        proposed_decision = legacy_decision

    # --- Counterfactual evaluation (HYPOTHETICAL DIAGNOSTIC ONLY, emission permanently DISABLED) ---
    # Every legacy veto the proposed policy would NOT apply: DROPPED_ADVISORY block strings plus
    # advisory/disabled voter vetoes reported by the bridge. Unknown, model-required and safety
    # hard blocks are NEVER relaxable.
    would_remove_vetoes: list[dict] = [
        {"block": c["block"], "owner": c["owner"], "classification": "DROPPED_ADVISORY",
         "canonical_gate": None, "reason": c["reason"]}
        for c in classified if c["classification"] == "DROPPED_ADVISORY"
    ] + [
        {"block": f"{item['agent']}={item['legacy_effective_status']}", "owner": item["agent"],
         "classification": item["classification"], "canonical_gate": None, "reason": item["reason"]}
        for item in advisory_veto_removals
    ]
    # The counterfactual decision may be MORE PERMISSIVE than the champion: it answers "what
    # would the proposed policy have decided if its advisory-veto removals were applied".
    # It is recorded for shadow analysis only and is NEVER emitted or persisted to state.
    counterfactual_decision = legacy_decision
    if (would_remove_vetoes and not retained_hard and not retained_model_required
            and not unexplained_differences and legacy_decision != "ENTER NOW"):
        counterfactual_decision = "ENTER NOW"
    counterfactual_would_relax = counterfactual_decision != legacy_decision

    gate_differences: list[dict] = []
    for c in classified:
        if c["classification"] != "RETAINED_HARD" and c["classification"] != "RETAINED_MODEL_REQUIRED":
            gate_differences.append({
                "legacy_block": c["block"], "legacy_status": "BLOCK",
                "proposed_status": "DROPPED" if c["classification"] == "DROPPED_ADVISORY" else "UNEXPLAINED",
                "canonical_gate": c["canonical_gate"], "owner": c["owner"], "reason": c["reason"],
            })
    for item in advisory_veto_removals:
        gate_differences.append({
            "legacy_block": f"{item['agent']}={item['legacy_effective_status']}",
            "legacy_status": item["legacy_effective_status"],
            "proposed_status": "MEASURE_ONLY", "canonical_gate": None,
            "owner": item["agent"], "reason": item["reason"],
        })
    if proposed_decision != legacy_decision:
        gate_differences.append({
            "legacy_block": None, "legacy_status": legacy_decision,
            "proposed_status": proposed_decision, "canonical_gate": "FAIL_CLOSED_GUARD",
            "owner": "agent_policy", "reason": "proposed policy is stricter; never more permissive",
        })

    return {
        "policy_version": POLICY_VERSION,
        "registry_version": REGISTRY_VERSION,
        "weighted_scoring_enabled": WEIGHTED_SCORING_ENABLED,
        "rollback_flag": ROLLBACK_FLAG,
        "feature_snapshot_id": features.get("snapshot_id") if hasattr(features, "get") else None,
        "cycle_id": cycle_id or f"{legacy_engine_status or 'NA'}:{features.get('snapshot_id') if hasattr(features, 'get') else shared.get('snapshot_id')}",
        "legacy_decision": legacy_decision,
        "legacy_engine_status": legacy_engine_status,
        "proposed_decision": proposed_decision,
        "decision_changed": proposed_decision != legacy_decision,
        "legacy_blocks": legacy_blocks,
        "block_classifications": classified,
        "proposed_hard_blocks": proposed_hard_blocks,
        "hard_blocks_that_would_be_lost": [],  # by construction: retained or fail-closed
        "dropped_advisory_blocks": dropped_advisory,
        "advisory_veto_removals": advisory_veto_removals,
        "unexplained_differences": unexplained_differences,
        "gate_differences": gate_differences,
        "reasons": [c["reason"] for c in classified],
        # Counterfactual (hypothetical only): emission is structurally DISABLED.
        "counterfactual_decision": counterfactual_decision,
        "counterfactual_would_be_more_permissive": counterfactual_would_relax,
        "counterfactual_emission": "DISABLED",
        "emission_allowed": False,
        "would_remove_vetoes": would_remove_vetoes,
        "non_relaxable_classes": list(NON_RELAXABLE_CLASSES),
        "consolidated_evaluation": consolidated_evaluation,
        "consolidated_decision": consolidated_evaluation["decision"],
        "consolidated_required_hard_gates_ok": consolidated_evaluation["required_hard_gates_ok"],
        "telegram_sends": 0,
    }


def consolidated_decision_or_fail_closed(legacy_decision: str, shadow: dict) -> str:
    """Cutover guard: in `consolidated` mode the consolidated verdict applies, but the policy can
    only ever be equal or stricter than the champion. Any unexplained difference => WAIT.

    When a real consolidated evaluation is present (`consolidated_evaluation.version`), an
    ENTER NOW champion decision is re-authorized ONLY when the consolidated verdict is ENTER NOW
    and every required hard gate (G01..G28) is PASS. Lifecycle states (INVALIDATED, EXPIRED,
    NEEDS_NEW_ANALYSIS, MISSED_ENTRY) and WAIT are never promoted: unified_authority stays the
    single final decision authority."""
    if shadow.get("unexplained_differences"):
        return "WAIT"
    ce = shadow.get("consolidated_evaluation")
    if isinstance(ce, dict) and ce.get("version"):
        if legacy_decision != "ENTER NOW":
            return legacy_decision
        if ce.get("decision") == "ENTER NOW" and ce.get("required_hard_gates_ok") is True:
            return "ENTER NOW"
        return "WAIT"
    proposed = shadow.get("proposed_decision")
    if legacy_decision == "ENTER NOW" and proposed != "ENTER NOW":
        return "WAIT"
    return legacy_decision


# ---------------------------------------------------------------------------
# 4. Persistence helper (shadow table is completely isolated from outbox/signals)
# ---------------------------------------------------------------------------

def consolidated_summary_for_persistence(consolidated: Mapping[str, Any]) -> dict:
    """The exact compact CONSOLIDATED reason summary shared by persistence and dedup."""
    return {
        "version": consolidated.get("version"),
        "decision": consolidated.get("decision"),
        "required_hard_gates_ok": consolidated.get("required_hard_gates_ok"),
        "required_gates_total": consolidated.get("required_gates_total"),
        "required_gates_passed": consolidated.get("required_gates_passed"),
        "failed_required": list(consolidated.get("failed_required") or []),
        "unknown_required": list(consolidated.get("unknown_required") or []),
        "roles_total": consolidated.get("roles_total"),
    }


def record_policy_shadow(
    db,
    *,
    contract: dict,
    shared: dict,
    agent_res: dict,
    decision: str,
    engine_status: str,
    now_ms: int,
    feature_snapshot: MappingProxyType | None = None,
    policy_mode: str = SHADOW_VALUE,
    promotion: dict | None = None,
) -> dict:
    """Persist one shadow row. Pure diagnostics: never enqueues outbox, never sends Telegram.

    `promotion` records a consolidated-mode WAIT -> ENTER NOW authorization performed by
    `unified_authority` (the single final authority) after the legacy WAIT was caused solely by
    legacy agent-policy gates the consolidated policy explicitly replaces. It only annotates the
    diagnostics row; it never emits anything.
    """
    ident = contract.get("identity") or {}
    setup_id = str(ident.get("setup_id") or "UNKNOWN")
    setup_version = int(ident.get("setup_version") or 1)
    shadow = evaluate_shadow(
        shared, agent_res, decision, legacy_engine_status=engine_status,
        feature_snapshot=feature_snapshot,
    )
    ce = shadow.get("consolidated_evaluation") or {}
    reasons_persisted = list(shadow["reasons"])
    if ce:
        reasons_persisted.append("CONSOLIDATED:" + json.dumps(
            consolidated_summary_for_persistence(ce), ensure_ascii=False, sort_keys=True,
        ))
    proposed_decision = shadow["proposed_decision"]
    if promotion is not None:
        proposed_decision = str(promotion.get("to") or proposed_decision)
        reasons_persisted.append("PROMOTED:" + json.dumps(promotion, ensure_ascii=False, sort_keys=True))
    row = {
        "shadow_id": f"AGENTPOL:{setup_id}:v{setup_version}:{shared.get('snapshot_id') or now_ms}",
        "setup_id": setup_id,
        "setup_version": setup_version,
        "symbol": str(ident.get("symbol") or ""),
        "side": str(ident.get("side") or ""),
        "snapshot_id": str(shared.get("snapshot_id") or ""),
        "cycle_id": str(shadow["cycle_id"]),
        "policy_mode": policy_mode,
        "policy_version": POLICY_VERSION,
        "registry_version": REGISTRY_VERSION,
        "rollback_flag": ROLLBACK_FLAG,
        "legacy_decision": shadow["legacy_decision"],
        "legacy_engine_status": shadow["legacy_engine_status"],
        "proposed_decision": proposed_decision,
        "decision_changed": int(proposed_decision != shadow["legacy_decision"]),
        "gate_differences_json": json.dumps(shadow["gate_differences"], ensure_ascii=False, sort_keys=True, default=str),
        "reasons_json": json.dumps(reasons_persisted, ensure_ascii=False, default=str),
        "blocks_classified_json": json.dumps(shadow["block_classifications"], ensure_ascii=False, sort_keys=True, default=str),
        "hard_blocks_lost_json": json.dumps(shadow["hard_blocks_that_would_be_lost"], ensure_ascii=False),
        "unexplained_json": json.dumps(shadow["unexplained_differences"], ensure_ascii=False),
        "advisory_veto_removals_json": json.dumps(shadow["advisory_veto_removals"], ensure_ascii=False, sort_keys=True, default=str),
        "counterfactual_decision": shadow["counterfactual_decision"],
        "counterfactual_would_relax": int(bool(shadow["counterfactual_would_be_more_permissive"])),
        "would_remove_vetoes_json": json.dumps(shadow["would_remove_vetoes"], ensure_ascii=False, sort_keys=True, default=str),
        "emission_allowed": 0,
        "feature_snapshot_json": json.dumps(_thaw(feature_snapshot if feature_snapshot is not None else build_shared_feature_snapshot(shared)),
                                            ensure_ascii=False, sort_keys=True, default=str),
        "telegram_sends": 0,
        "created_at_ms": now_ms,
    }
    db.record_agent_policy_shadow(row)
    return shadow
