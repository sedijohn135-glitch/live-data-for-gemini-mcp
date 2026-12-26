"""Fail-closed provenance for consolidated V6 ENTER NOW emission.

This module has no market-data, Telegram, or broker side effects.  The only producer of a
valid consolidated authorization is ``unified_authority``; the dispatcher independently
checks the persisted authorization and the fresh dispatch revalidation before transport.
"""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal, InvalidOperation
from typing import Any

from .agent_policy import POLICY_VERSION
from .agent_policy_consolidated import CONSOLIDATED_VERSION, REQUIRED_GATE_NAMES
from .agent_policy_registry import CONSOLIDATED_VALUE, LEGACY_VALUE

UNIFIED_AUTHORITY = "unified_authority"
REQUIRED_CONSOLIDATED_GATES = 28


def is_consolidated_config(config: Any) -> bool:
    """Return whether the supplied runtime config selected consolidated policy.

    Unknown/missing values are deliberately not consolidated; environment parsing is done by
    ``load_config``/``resolve_policy_mode`` before a config reaches the runtime.
    """
    return getattr(config, "agent_policy", LEGACY_VALUE) == CONSOLIDATED_VALUE


def _telegram_hash(text: Any) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def build_consolidated_provenance(
    *,
    setup_id: str,
    setup_version: int,
    symbol: str,
    dedup_key: str,
    execution_event_key: str,
    rearm_attempt: int,
    snapshot_id: str,
    event_id: str,
    side: str,
    mode: str,
    telegram_text: str,
    quote_ts_ms: int,
    confirmation_ts_ms: int,
    executable_price: Any,
    bid: Any,
    ask: Any,
    consolidated_evaluation: dict,
    inspector_result: dict,
    final_invariants_valid: bool,
    already_alerted: bool,
    now_ms: int,
) -> dict:
    """Build the explicit evidence contract consumed by the outbox dispatcher.

    Only a compact, deterministic subset is persisted; the complete gate/agent evidence stays
    in the existing policy-shadow and setup records.  No gate result is inferred here.
    """
    ce = consolidated_evaluation or {}
    gates = ce.get("gates") or {}
    return {
        "authority": UNIFIED_AUTHORITY,
        "policy_mode": CONSOLIDATED_VALUE,
        "policy_version": POLICY_VERSION,
        "setup_id": str(setup_id),
        "setup_version": int(setup_version),
        "symbol": str(symbol).upper(),
        "dedup_key": str(dedup_key),
        "execution": {
            "event_key": str(execution_event_key or ""),
            "attempt": int(rearm_attempt),
            "signal_event_key": (str(execution_event_key or "") + (f":a{int(rearm_attempt)}" if int(rearm_attempt) else "")),
        },
        "snapshot_id": str(snapshot_id or ""),
        "event_id": str(event_id or ""),
        "side": side,
        "mode": mode,
        "telegram_sha256": _telegram_hash(telegram_text),
        "created_at_ms": int(now_ms),
        "consolidated_evaluation": {
            "version": ce.get("version"),
            "decision": ce.get("decision"),
            "required_hard_gates_ok": ce.get("required_hard_gates_ok"),
            "required_gates_total": ce.get("required_gates_total"),
            "required_gates_passed": ce.get("required_gates_passed"),
            "failed_required": list(ce.get("failed_required") or []),
            "unknown_required": list(ce.get("unknown_required") or []),
            "gates": {
                str(key): {"status": (value or {}).get("status")}
                for key, value in gates.items()
            },
        },
        "final_invariants_valid": bool(final_invariants_valid),
        "inspector": {
            "approved": inspector_result.get("approved") is True,
            "defects": list(inspector_result.get("defects") or []),
        },
        "quote": {
            "ts_ms": quote_ts_ms,
            "confirmation_ts_ms": confirmation_ts_ms,
            "executable_price": str(executable_price),
            "bid": str(bid),
            "ask": str(ask),
        },
        "dedup": {
            "key": str(dedup_key),
            "already_alerted": bool(already_alerted),
        },
    }


def authorization_row(provenance: dict, *, now_ms: int) -> dict:
    """Create the small relational envelope for the persistent authorization table."""
    return {
        "dedup_key": provenance["dedup_key"],
        "setup_id": provenance["setup_id"],
        "setup_version": provenance["setup_version"],
        "authority": provenance["authority"],
        "policy_mode": provenance["policy_mode"],
        "snapshot_id": provenance["snapshot_id"],
        "provenance_json": json.dumps(provenance, ensure_ascii=False, sort_keys=True, default=str),
        "created_at_ms": int(now_ms),
    }


def _object_without_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _load_json(value: Any) -> Any:
    return json.loads(value, object_pairs_hook=_object_without_duplicate_keys)


def _payload(value: Any) -> tuple[dict | None, str]:
    """Accept either a provenance payload or its relational authorization row."""
    if not isinstance(value, dict):
        return None, "missing provenance"
    if "provenance_json" not in value:
        return value, ""
    try:
        payload = _load_json(value.get("provenance_json") or "")
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        return None, f"malformed provenance JSON: {type(exc).__name__}: {exc}"
    if not isinstance(payload, dict):
        return None, "provenance JSON is not an object"
    for key in ("dedup_key", "setup_id", "setup_version", "authority", "policy_mode",
                "snapshot_id", "created_at_ms"):
        if value.get(key) != payload.get(key):
            return None, f"provenance envelope mismatch: {key}"
    return payload, ""


def _exact_keys(value: Any, expected: set[str], label: str) -> dict:
    if not isinstance(value, dict) or set(value) != expected:
        raise ValueError(f"missing/unknown {label} evidence fields")
    return value


def _positive_int(value: Any, field: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"missing/invalid {field}")
    return value


def _nonnegative_int(value: Any, field: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"missing/invalid {field}")
    return value


def _positive_decimal(value: Any, field: str) -> Decimal:
    if value is None or isinstance(value, bool):
        raise ValueError(f"missing/invalid {field}")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"missing/invalid {field}") from exc
    if not result.is_finite() or result <= 0:
        raise ValueError(f"missing/invalid {field}")
    return result


def validate_consolidated_provenance(
    value: Any,
    *,
    setup_id: str,
    setup_version: int,
    dedup_key: str,
    symbol: str,
    side: str | None = None,
    mode: str | None = None,
    telegram_text: str | None = None,
) -> tuple[bool, str]:
    """Validate every emission prerequisite; any exception/unknown is a refusal."""
    try:
        p, error = _payload(value)
        if p is None:
            return False, error
        _exact_keys(p, {
            "authority", "policy_mode", "policy_version", "setup_id", "setup_version", "symbol", "dedup_key",
            "execution", "snapshot_id", "event_id", "side", "mode", "telegram_sha256", "created_at_ms",
            "consolidated_evaluation", "final_invariants_valid", "inspector", "quote", "dedup",
        }, "provenance")
        if p.get("authority") != UNIFIED_AUTHORITY:
            return False, "authority is not unified_authority"
        if p.get("policy_mode") != CONSOLIDATED_VALUE:
            return False, "policy mode is not consolidated"
        if p.get("policy_version") != POLICY_VERSION:
            return False, "unexpected consolidated policy version"
        if p.get("setup_id") != str(setup_id) or p.get("setup_version") != int(setup_version):
            return False, "setup identity mismatch"
        _positive_int(p.get("setup_version"), "setup_version")
        proof_symbol = p.get("symbol")
        if (not isinstance(proof_symbol, str) or not proof_symbol
                or proof_symbol != proof_symbol.upper()
                or not isinstance(symbol, str) or not symbol
                or proof_symbol != symbol.upper()):
            return False, "missing/mismatched market symbol"
        execution = _exact_keys(p.get("execution"), {"event_key", "attempt", "signal_event_key"}, "execution")
        if not isinstance(execution.get("event_key"), str) or not execution.get("event_key"):
            return False, "missing execution event identity"
        attempt = _nonnegative_int(execution.get("attempt"), "re-arm attempt")
        expected_signal_event_key = execution["event_key"] + (f":a{attempt}" if attempt else "")
        if execution.get("signal_event_key") != expected_signal_event_key:
            return False, "signal execution/attempt identity mismatch"
        expected_dedup_key = f"{setup_id}:v{int(setup_version)}:{execution['event_key']}" \
            + (f":a{attempt}" if attempt else "")
        if dedup_key != expected_dedup_key or p.get("dedup_key") != dedup_key \
                or (p.get("dedup") or {}).get("key") != dedup_key:
            return False, "dedup/execution/attempt identity mismatch"
        if not isinstance(p.get("snapshot_id"), str) or not p.get("snapshot_id") \
                or not isinstance(p.get("event_id"), str) or not p.get("event_id"):
            return False, "missing snapshot/event identity"
        proof_side = p.get("side")
        if proof_side not in ("LONG", "SHORT") or (side is not None and proof_side != side):
            return False, "missing/mismatched quote side"
        proof_mode = p.get("mode")
        if proof_mode not in ("live", "paper") or (mode is not None and proof_mode != mode):
            return False, "missing/mismatched emission mode"
        created_at_ms = _positive_int(p.get("created_at_ms"), "created_at_ms")
        expected_snapshot = f"SNAP:{setup_id}:v{int(setup_version)}:{created_at_ms}:{p['event_id']}"
        if p.get("snapshot_id") != expected_snapshot:
            return False, "snapshot/event/evaluation identity mismatch"

        ce = _exact_keys(p.get("consolidated_evaluation"), {
            "version", "decision", "required_hard_gates_ok", "required_gates_total", "required_gates_passed",
            "failed_required", "unknown_required", "gates",
        }, "consolidated evaluation")
        if ce.get("version") != CONSOLIDATED_VERSION:
            return False, "missing/unsupported consolidated evaluation"
        if ce.get("decision") != "ENTER NOW" or ce.get("required_hard_gates_ok") is not True:
            return False, "consolidated decision is not ENTER NOW with hard gates OK"
        required_total = _positive_int(ce.get("required_gates_total"), "required_gates_total")
        required_passed = _positive_int(ce.get("required_gates_passed"), "required_gates_passed")
        if (required_total != REQUIRED_CONSOLIDATED_GATES
                or required_passed != REQUIRED_CONSOLIDATED_GATES
                or len(REQUIRED_GATE_NAMES) != REQUIRED_CONSOLIDATED_GATES):
            return False, "consolidated gates are not 28/28"
        gates = ce.get("gates")
        if not isinstance(gates, dict) or len(gates) != REQUIRED_CONSOLIDATED_GATES \
                or set(gates) != set(REQUIRED_GATE_NAMES):
            return False, "consolidated gate census/unknown gate mismatch"
        for gate in gates.values():
            _exact_keys(gate, {"status"}, "gate")
        if any(gate.get("status") != "PASS" for gate in gates.values()):
            return False, "one or more consolidated gates are not PASS"
        if ce.get("failed_required") != [] or ce.get("unknown_required") != []:
            return False, "FAIL/UNKNOWN consolidated gate present"
        if p.get("final_invariants_valid") is not True:
            return False, "final invariants are not VALID"
        inspector = _exact_keys(p.get("inspector"), {"approved", "defects"}, "inspector")
        if inspector.get("approved") is not True or inspector.get("defects") != []:
            return False, "FinalInspector is not PASS with zero defects"
        dedup = _exact_keys(p.get("dedup"), {"key", "already_alerted"}, "dedup")
        if dedup.get("already_alerted") is not False:
            return False, "duplicate/already-alerted provenance"

        quote = _exact_keys(p.get("quote"), {
            "ts_ms", "confirmation_ts_ms", "executable_price", "bid", "ask",
        }, "quote")
        quote_ts_ms = _positive_int(quote.get("ts_ms"), "fresh quote timestamp")
        confirmation_ts_ms = _positive_int(quote.get("confirmation_ts_ms"), "confirmation timestamp")
        if not confirmation_ts_ms <= quote_ts_ms <= created_at_ms:
            return False, "invalid confirmation/quote/evaluation chronology"
        bid = _positive_decimal(quote.get("bid"), "Bid")
        ask = _positive_decimal(quote.get("ask"), "Ask")
        executable = _positive_decimal(quote.get("executable_price"), "executable quote")
        if bid >= ask:
            return False, "crossed/invalid Bid/Ask quote"
        expected_executable = ask if proof_side == "LONG" else bid
        if executable != expected_executable:
            return False, "executable quote is on the wrong side"
        ticket_hash = p.get("telegram_sha256")
        if not isinstance(ticket_hash, str) or len(ticket_hash) != 64 \
                or any(c not in "0123456789abcdef" for c in ticket_hash) \
                or ticket_hash == _telegram_hash(""):
            return False, "missing/invalid Telegram ticket identity"
        if telegram_text is not None and ticket_hash != _telegram_hash(telegram_text):
            return False, "Telegram ticket identity mismatch"
        return True, "VALID"
    except Exception as exc:  # malformed evidence must never escape as an emission approval
        return False, f"provenance validation exception: {type(exc).__name__}: {exc}"


def validate_persisted_emission_identity(
    authorization: Any, item: Any, signal: Any,
) -> tuple[bool, str]:
    """Bind the atomic outbox + signal + authorization bundle to the same original event."""
    try:
        if not isinstance(item, dict) or not isinstance(signal, dict):
            return False, "missing outbox/signal artifact"
        setup_id = item.get("setup_id")
        setup_version = item.get("setup_version")
        dedup_key = item.get("dedup_key")
        ok, reason = validate_consolidated_provenance(
            authorization, setup_id=setup_id, setup_version=setup_version, dedup_key=dedup_key,
            symbol=item.get("symbol"), side=item.get("side"), mode=item.get("mode"),
            telegram_text=item.get("telegram_text"),
        )
        if not ok:
            return False, reason
        p, _ = _payload(authorization)
        if item.get("outbox_id") != f"OBX:{dedup_key}":
            return False, "outbox/dedup identity mismatch"
        for field in ("dedup_key", "setup_id", "setup_version", "symbol", "side", "mode", "telegram_text"):
            if signal.get(field) != item.get(field):
                return False, f"outbox/signal mismatch: {field}"
        execution = p.get("execution") or {}
        if signal.get("execution_event_key") != execution.get("signal_event_key") \
                or signal.get("trigger_summary") != execution.get("event_key"):
            return False, "signal/proof execution/attempt identity mismatch"
        expected_quote_side = "ASK" if item.get("side") == "LONG" else "BID"
        if item.get("quote_side") != expected_quote_side or signal.get("quote_side") != expected_quote_side:
            return False, "outbox/signal/proof quote-side mismatch"
        if _positive_decimal(signal.get("executable_price"), "signal executable price") \
                != _positive_decimal((p.get("quote") or {}).get("executable_price"), "proof executable price") \
                or _positive_decimal(item.get("candidate_exec_price"), "outbox executable price") \
                != _positive_decimal((p.get("quote") or {}).get("executable_price"), "proof executable price"):
            return False, "outbox/signal/proof executable quote mismatch"
        confirmation_ts_ms = (p.get("quote") or {}).get("confirmation_ts_ms")
        if item.get("confirmation_ts_ms") != confirmation_ts_ms \
                or signal.get("confirmation_ts_ms") != confirmation_ts_ms:
            return False, "outbox/signal/proof confirmation identity mismatch"
        if item.get("created_at_ms") != p.get("created_at_ms") \
                or signal.get("signal_ts_ms") != p.get("created_at_ms"):
            return False, "outbox/signal/proof evaluation identity mismatch"
        evidence = _load_json(signal.get("evidence_json") or "")
        _exact_keys(evidence, {
            "paper_only_assumptions", "valid_entry_range", "quote_ts_ms", "event_id", "snapshot_id",
            "first_eligible_event_id", "first_eligible_quote", "first_eligible_timestamp",
        }, "signal")
        expected_evidence = {
            "snapshot_id": p.get("snapshot_id"),
            "event_id": p.get("event_id"),
            "quote_ts_ms": (p.get("quote") or {}).get("ts_ms"),
        }
        for field, expected in expected_evidence.items():
            if evidence.get(field) != expected:
                return False, f"signal/proof evidence mismatch: {field}"
        valid_range = _exact_keys(evidence.get("valid_entry_range"), {"low", "high"}, "valid entry range")
        range_low = _positive_decimal(valid_range.get("low"), "valid entry low")
        range_high = _positive_decimal(valid_range.get("high"), "valid entry high")
        if (range_low != _positive_decimal(item.get("valid_entry_low"), "outbox valid entry low")
                or range_high != _positive_decimal(item.get("valid_entry_high"), "outbox valid entry high")
                or range_low > range_high
                or not range_low <= _positive_decimal(item.get("candidate_exec_price"), "candidate price") <= range_high):
            return False, "outbox/signal valid-entry range mismatch"
        return True, "VALID"
    except Exception as exc:
        return False, f"persisted emission identity exception: {type(exc).__name__}: {exc}"


def validate_fresh_dispatch_audit(
    audit: Any,
    *,
    setup_id: str,
    setup_version: int,
    dedup_key: str,
    symbol: str,
    quote_symbol: str,
    side: str,
    mode: str,
    telegram_text: str,
    now_ms: int,
    quote_ts_ms: int,
    confirmation_ts_ms: int,
    event_id: str,
    bid: Any,
    ask: Any,
) -> tuple[bool, str]:
    """Require fresh UnifiedAuthority evidence bound to this exact dispatch quote and ticket."""
    try:
        if not isinstance(audit, dict):
            return False, "missing dispatch audit"
        required_audit_keys = {
            "authority", "dispatch_validation_result", "final_decision", "inspector_approved",
            "dispatch_timestamp", "emission_provenance", "dispatch_quote_ts_ms",
            "dispatch_snapshot_id", "dispatch_quote",
        }
        allowed_audit_keys = required_audit_keys | {"dispatch_spread", "ages_min", "blocking_reasons"}
        if not required_audit_keys <= set(audit) or not set(audit) <= allowed_audit_keys:
            return False, "missing/unknown dispatch audit evidence fields"
        if audit.get("authority") != UNIFIED_AUTHORITY:
            return False, "dispatch audit is not from unified_authority"
        if audit.get("dispatch_validation_result") != "APPROVED":
            return False, "dispatch revalidation is not APPROVED"
        if audit.get("final_decision") != "ENTER NOW" or audit.get("inspector_approved") is not True:
            return False, "fresh decision/FinalInspector is not PASS"
        dispatch_ts_ms = _positive_int(audit.get("dispatch_timestamp"), "dispatch_timestamp")
        if dispatch_ts_ms != now_ms:
            return False, "dispatch audit timestamp mismatch"
        if not isinstance(telegram_text, str) or not telegram_text:
            return False, "missing fresh Telegram ticket"
        if (not isinstance(symbol, str) or not symbol or not isinstance(quote_symbol, str)
                or not quote_symbol or symbol.upper() != quote_symbol.upper()):
            return False, "outbox/latest-tick market symbol mismatch"
        ok, reason = validate_consolidated_provenance(
            audit.get("emission_provenance"), setup_id=setup_id,
            setup_version=setup_version, dedup_key=dedup_key, symbol=symbol,
            side=side, mode=mode, telegram_text=telegram_text,
        )
        if not ok:
            return False, f"fresh {reason}"
        p, _ = _payload(audit.get("emission_provenance"))
        quote = p.get("quote") or {}
        expected_confirmation_ms = _positive_int(confirmation_ts_ms, "persisted confirmation timestamp")
        if quote.get("confirmation_ts_ms") != expected_confirmation_ms:
            return False, "fresh/persisted confirmation identity mismatch"
        if p.get("created_at_ms") != now_ms or dispatch_ts_ms != p.get("created_at_ms"):
            return False, "stale/replayed dispatch provenance"
        audit_quote_ts_ms = _positive_int(audit.get("dispatch_quote_ts_ms"), "dispatch_quote_ts_ms")
        if quote.get("ts_ms") != quote_ts_ms or audit_quote_ts_ms != quote_ts_ms:
            return False, "fresh quote timestamp mismatch"
        if p.get("event_id") != event_id:
            return False, "fresh quote event identity mismatch"
        if audit.get("dispatch_snapshot_id") != p.get("snapshot_id"):
            return False, "fresh snapshot identity mismatch"
        if _positive_decimal(quote.get("bid"), "fresh Bid") != _positive_decimal(bid, "latest Bid") \
                or _positive_decimal(quote.get("ask"), "fresh Ask") != _positive_decimal(ask, "latest Ask"):
            return False, "fresh Bid/Ask do not match the latest dispatch quote"
        expected_executable = _positive_decimal(ask if side == "LONG" else bid, "latest executable quote")
        if _positive_decimal(quote.get("executable_price"), "fresh executable quote") != expected_executable \
                or _positive_decimal(audit.get("dispatch_quote"), "audit executable quote") != expected_executable:
            return False, "fresh executable quote mismatch"
        return True, "VALID"
    except Exception as exc:
        return False, f"fresh dispatch validation exception: {type(exc).__name__}: {exc}"
