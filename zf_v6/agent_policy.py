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
  * `record_policy_shadow(...)` persists one row per candidate evaluation into
    zf_agent_policy_shadow (migration 006). The champion keeps making the existing decision.
"""
from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation
from types import MappingProxyType
from typing import Any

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

    snapshot = {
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
        "telegram_sends": 0,
    }


def consolidated_decision_or_fail_closed(legacy_decision: str, shadow: dict) -> str:
    """Cutover guard: in `consolidated` mode the proposed verdict applies, but the policy can
    only ever be equal or stricter than the champion. Any unexplained difference => WAIT."""
    if shadow.get("unexplained_differences"):
        return "WAIT"
    proposed = shadow.get("proposed_decision")
    if legacy_decision == "ENTER NOW" and proposed != "ENTER NOW":
        return "WAIT"
    return legacy_decision


# ---------------------------------------------------------------------------
# 4. Persistence helper (shadow table is completely isolated from outbox/signals)
# ---------------------------------------------------------------------------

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
) -> dict:
    """Persist one shadow row. Pure diagnostics: never enqueues outbox, never sends Telegram."""
    ident = contract.get("identity") or {}
    setup_id = str(ident.get("setup_id") or "UNKNOWN")
    setup_version = int(ident.get("setup_version") or 1)
    shadow = evaluate_shadow(
        shared, agent_res, decision, legacy_engine_status=engine_status,
        feature_snapshot=feature_snapshot,
    )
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
        "proposed_decision": shadow["proposed_decision"],
        "decision_changed": int(bool(shadow["decision_changed"])),
        "gate_differences_json": json.dumps(shadow["gate_differences"], ensure_ascii=False, sort_keys=True, default=str),
        "reasons_json": json.dumps(shadow["reasons"], ensure_ascii=False, default=str),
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
