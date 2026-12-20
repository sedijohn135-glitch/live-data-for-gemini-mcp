"""UNIFIED_SHADOW diagnostic comparison engine (strictly read-only relative to live delivery & accounting).

Guarantees:
- NEVER fabricates missing v6.1 strategy definitions when translating legacy flat watch_v6 calls.
  Missing fields are surfaced explicitly as `SHADOW_CONTRACT_INCOMPLETE`.
- NEVER authorizes or sends live Telegram alerts.
- Stores diagnostic rows exclusively in `zf_shadow_comparisons` (isolated from zf_post_signal / accountant).
"""
import json
from typing import Any

from .db import ZFDatabase

REQUIRED_V61_SECTIONS_MISSING_IN_LEGACY = (
    "identity.strategy_version/contract_version='6.1'",
    "ilos_context (original_primary_objective, current_dol, objective_lock_status, d1/h4/h1_bias)",
    "trap_context (trap_type, trap_location, trap_phase, required_trap_completion AST)",
    "collection_requirements (sweep_sequence, rejection_definition, shadow_delta_requirement, displacement_definition, mss_reference_rule, mss_timeframe_operator)",
    "pda_context (single pda_type/rank/anchor, opposing_fvg_rules boundary_mode, ifvg_confirmation_rules)",
    "execution_model (primary_entry_model 1..22, execution_method, retracement_required, authorized_execution_boundaries)",
    "final_gates (allowed_kill_zones, collection_grade_required, conviction_required, minimum_rr, minimum_rr_target, maximum_spread)",
    "conflict_resolutions (C01-C14 policy selections)",
)


def audit_legacy_watch_for_shadow(
    symbol: str,
    slot: str,
    legacy_sc: dict[str, Any],
    legacy_watch_id: str | None = None,
) -> dict[str, Any]:
    """Inspect a flat legacy watch_v6 scenario WITHOUT inventing missing unified v6.1 fields."""
    missing = list(REQUIRED_V61_SECTIONS_MISSING_IN_LEGACY)
    if not legacy_sc.get("not_before") and not legacy_sc.get("not_after"):
        missing.append("identity.valid_until (no explicit time window provided)")
    if not legacy_sc.get("require_mss"):
        missing.append("collection_requirements.require_mss (legacy flag False/unspecified)")
    if not legacy_sc.get("required_sweep"):
        missing.append("collection_requirements.required_sweep_levels (not provided)")
    if not legacy_sc.get("required_ifvg_level"):
        missing.append("pda_context.existing_opposing_fvgs (not provided)")
    return {
        "shadow_id": f"SHADOW:{legacy_watch_id or symbol}:{slot}",
        "symbol": symbol.upper(),
        "setup_id": None,
        "setup_version": None,
        "legacy_watch_id": f"{legacy_watch_id}:{slot}" if legacy_watch_id else f"{symbol.upper()}:{slot}",
        "contract_completeness": "SHADOW_CONTRACT_INCOMPLETE",
        "missing_fields": missing,
        "timing_relation": "INCOMPLETE",
        "notes": (
            f"Legacy flat watch_v6 {slot} ({legacy_sc.get('side', '?')}) cannot be translated to a valid "
            "v6.1 execution contract without fabricating strategy rules; recorded as SHADOW_CONTRACT_INCOMPLETE."
        ),
    }


def record_incomplete_legacy_shadow(
    db: ZFDatabase,
    symbol: str,
    slot: str,
    legacy_sc: dict[str, Any],
    legacy_watch_id: str | None,
    now_ms: int,
    legacy_decision: str | None = None,
) -> dict[str, Any]:
    audit = audit_legacy_watch_for_shadow(symbol, slot, legacy_sc, legacy_watch_id)
    row = {
        "shadow_id": audit["shadow_id"],
        "symbol": audit["symbol"],
        "setup_id": None,
        "setup_version": None,
        "legacy_watch_id": audit["legacy_watch_id"],
        "contract_completeness": "SHADOW_CONTRACT_INCOMPLETE",
        "missing_fields_json": json.dumps(audit["missing_fields"], ensure_ascii=False),
        "legacy_decision": legacy_decision,
        "legacy_ts_ms": now_ms if legacy_decision else None,
        "unified_decision": "SHADOW_CONTRACT_INCOMPLETE",
        "unified_ts_ms": now_ms,
        "first_conf_ts_ms": None,
        "first_eligible_price": None,
        "current_exec_price": None,
        "current_rr": None,
        "failed_gates_json": json.dumps(["SHADOW_CONTRACT_INCOMPLETE"], ensure_ascii=False),
        "model_id": None,
        "timing_relation": "INCOMPLETE",
        "timing_delta_ms": None,
        "gate_diffs_json": json.dumps([], ensure_ascii=False),
        "notes": audit["notes"],
        "created_at_ms": now_ms,
        "updated_at_ms": now_ms,
    }
    db.upsert_shadow_comparison(row)
    return row


def compute_timing_relation(
    legacy_decision: str | None,
    legacy_ts_ms: int | None,
    unified_decision: str | None,
    unified_ts_ms: int | None,
    contract_completeness: str = "COMPLETE_V61",
) -> tuple[str, int | None]:
    if contract_completeness != "COMPLETE_V61":
        return "INCOMPLETE", None
    u_enter = unified_decision == "ENTER NOW"
    l_enter = legacy_decision == "ENTER NOW"
    if u_enter and l_enter:
        if unified_ts_ms is not None and legacy_ts_ms is not None:
            delta = int(unified_ts_ms) - int(legacy_ts_ms)
            if delta < 0:
                return "EARLIER", delta
            if delta > 0:
                return "LATER", delta
            return "AGREE", 0
        return "AGREE", None
    if u_enter and not l_enter:
        return "EARLIER", None
    if l_enter and not u_enter:
        return "REJECTED", None
    return "PENDING", None


def legacy_raw_from_v61_contract(contract: dict[str, Any], digits: int) -> dict[str, Any]:
    """Derive a 1:1 correlated legacy confirmation setup dict from a validated v6.1 contract.

    Copies ONLY the contract's own unmodified identity, original levels, timestamps, and explicit
    sweep requirement — ZERO fabricated institutional or model conditions.
    """
    ident = contract["identity"]
    lv = contract["original_levels"]
    col = contract["collection_requirements"]
    corr_id = f"{ident['setup_id']}:v{ident['setup_version']}"
    tps = [float(lv["tp1"])]
    if lv.get("tp2") is not None:
        tps.append(float(lv["tp2"]))
    if lv.get("tp3") is not None:
        tps.append(float(lv["tp3"]))
    req_sweeps = col.get("required_sweep_levels") or []
    return {
        "setupId": corr_id,
        "shadowCorrelationId": corr_id,
        "source": "MASTER_V6",
        "pair": ident["symbol"],
        "direction": ident["side"],
        "zoneLow": float(lv["real_zone_low"]),
        "zoneHigh": float(lv["real_zone_high"]),
        "entry": float(lv["projected_entry"]),
        "stopLoss": float(lv["structural_sl"]),
        "takeProfits": tps,
        "invalidation": float(lv["invalidation_level"]),
        "momentumTrigger": None,
        "legacyContract": False,
        "notBefore": None,
        "notAfter": ident.get("valid_until_ms"),
        "requireMss": True,
        "requiredSweep": float(req_sweeps[0]) if req_sweeps else None,
        "requiredIfvgLevel": None,
        "timestamp": ident["created_at_ms"],
        "timeframe": "H1",
        "digits": digits,
        "name": ident.get("display_label", ""),
    }


def record_unified_shadow_comparison(
    db: ZFDatabase,
    *,
    setup_id: str,
    setup_version: int,
    symbol: str,
    eval_out: Any,
    legacy_record: dict[str, Any] | None,
    now_ms: int,
) -> dict[str, Any]:
    """Compare a complete unified v6.1 paper evaluation against an active legacy confirmation record."""
    legacy_id = (legacy_record or {}).get("id")
    legacy_dec = (legacy_record or {}).get("decision")
    legacy_ts = (legacy_record or {}).get("decidedAt") or (legacy_record or {}).get("updatedAt")
    state_risk = (eval_out.evidence or {}).get("risk") or {}
    model_info = (eval_out.evidence or {}).get("model") or {}
    trace = eval_out.trace_event or {}
    unified_dec = eval_out.final_decision
    unified_ts = trace.get("first_eligible_timestamp") or (now_ms if unified_dec == "ENTER NOW" else None)

    relation, delta_ms = compute_timing_relation(legacy_dec, legacy_ts, unified_dec, unified_ts, "COMPLETE_V61")
    gate_diffs: list[str] = []
    if legacy_dec and legacy_dec != unified_dec:
        gate_diffs.append(f"decision: legacy={legacy_dec} vs unified={unified_dec}")
    legacy_failed = ((legacy_record or {}).get("last") or {}).get("failedKeys") or []
    for k in legacy_failed:
        gate_diffs.append(f"legacy_failed:{k}")
    for b in (eval_out.blocking_reasons or [])[:6]:
        gate_diffs.append(f"unified_block:{b}")

    current_rr = state_risk.get("live_rr_target") or state_risk.get("live_rr_tp1")
    row = {
        "shadow_id": f"SHADOW:{setup_id}:v{setup_version}",
        "symbol": symbol.upper(),
        "setup_id": setup_id,
        "setup_version": setup_version,
        "legacy_watch_id": legacy_id,
        "contract_completeness": "COMPLETE_V61",
        "missing_fields_json": json.dumps([], ensure_ascii=False),
        "legacy_decision": legacy_dec,
        "legacy_ts_ms": legacy_ts,
        "unified_decision": unified_dec,
        "unified_ts_ms": unified_ts,
        "first_conf_ts_ms": trace.get("technical_confirmation_available_at_ms"),
        "first_eligible_price": trace.get("first_eligible_quote"),
        "current_exec_price": state_risk.get("executable_price"),
        "current_rr": str(current_rr) if current_rr is not None else None,
        "failed_gates_json": json.dumps(list(eval_out.blocking_reasons or [])[:10], ensure_ascii=False),
        "model_id": model_info.get("model_id"),
        "timing_relation": relation,
        "timing_delta_ms": delta_ms,
        "gate_diffs_json": json.dumps(gate_diffs, ensure_ascii=False),
        "notes": "Shadow paper-only diagnostic comparison (cannot authorize live delivery).",
        "created_at_ms": now_ms,
        "updated_at_ms": now_ms,
    }
    db.upsert_shadow_comparison(row)
    return row


def format_shadow_report(
    symbol: str,
    db: ZFDatabase,
    legacy_root: dict[str, Any],
    operating_mode: str,
) -> str:
    """Format owner-only `/v6shadow <SYMBOL>` diagnostic report using REAL runtime DB/state only."""
    sym = symbol.upper()
    rows = db.list_shadow_comparisons(symbol=sym)
    records = ((legacy_root.get("confirm") or {}).get("records") or {})
    legacy_for_sym = [
        r for r in records.values()
        if str((r.get("setup") or {}).get("symbol", "")).upper() == sym
    ]
    lines = [f"SHADOW DIAGNOSTIC · {sym} (mode={operating_mode})"]
    if not rows and not legacy_for_sym:
        lines.append("No shadow comparison rows or legacy confirmation records found for this symbol.")
        return "\n".join(lines)
    if legacy_for_sym and not rows:
        lr = legacy_for_sym[-1]
        lines.append(
            f"Legacy confirmation: {lr.get('id')} | state={lr.get('state')} | decision={lr.get('decision') or 'PENDING'}"
        )
        lines.append("Unified shadow: none registered (validity: INCOMPLETE — no shadow comparison row yet).")
        return "\n".join(lines)
    for row in rows[:5]:
        missing = json.loads(row.get("missing_fields_json") or "[]")
        failed = json.loads(row.get("failed_gates_json") or "[]")
        valid_tag = "VALID" if row["contract_completeness"] == "COMPLETE_V61" else "INCOMPLETE (SHADOW_CONTRACT_INCOMPLETE)"
        lines.extend([
            "",
            f"ID: {row['shadow_id']} · Validity: {valid_tag}",
            f"Legacy decision: {row.get('legacy_decision') or 'NONE'} (watch={row.get('legacy_watch_id') or 'none'})",
            f"Unified decision: {row.get('unified_decision') or 'NONE'} | Relation: {row.get('timing_relation')}"
            + (f" (delta={row['timing_delta_ms']}ms)" if row.get("timing_delta_ms") is not None else ""),
            f"Model: #{row['model_id']}" if row.get("model_id") is not None else "Model: none (incomplete legacy contract)",
            f"First conf TS: {row.get('first_conf_ts_ms') if row.get('first_conf_ts_ms') is not None else 'n/a'}",
            f"First eligible px: {row.get('first_eligible_price') or 'n/a'} | Current exec px: {row.get('current_exec_price') or 'n/a'}",
            f"Current RR: {row.get('current_rr') or 'n/a'}",
            f"Missing/failed gates: {', '.join(failed[:6]) if failed else 'none'}",
        ])
        if missing:
            lines.append(f"Missing contract fields ({len(missing)}): {', '.join(missing[:4])}" + (" ..." if len(missing) > 4 else ""))
    lines.append("")
    lines.append("Read-only diagnostic only. Shadow engine cannot authorize or send live Telegram ENTER NOW.")
    return "\n".join(lines)
