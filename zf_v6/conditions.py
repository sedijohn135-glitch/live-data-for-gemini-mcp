"""Structured logical condition AST validator & Kleene tri-state evaluator (Phase 3).

Supported composite operators:
- ALL_OF: list of child nodes
- ANY_OF: list of child nodes
- SEQUENCE: ordered list of child nodes with strict chronological timestamps (optional `max_window_ms`)
- IF_THEN: {"if": node, "then": node} (if antecedent PASS -> consequent; if FAIL -> NOT_APPLICABLE/PASS; else UNKNOWN/PENDING)
- NOT: single child node (NOT(PASS)=FAIL, NOT(FAIL)=PASS, NOT(PENDING/UNKNOWN/...)=UNKNOWN)

Atomic predicate node:
- {"op": "FACT", "key": "sweep_confirmed"} (or optional "equals", "min", "max", "in")
- No free-text triggers are accepted.

Strict fail-closed rule: ONLY PASS counts as satisfied in hard gates.
PENDING, UNKNOWN, UNSUPPORTED, CONFLICT_UNRESOLVED are NEVER PASS.
"""
from dataclasses import dataclass

from .fact_registry import check_fact_key

PASS = "PASS"
FAIL = "FAIL"
PENDING = "PENDING"
UNKNOWN = "UNKNOWN"
NOT_APPLICABLE = "NOT_APPLICABLE"
UNSUPPORTED = "UNSUPPORTED"
CONFLICT_UNRESOLVED = "CONFLICT_UNRESOLVED"

ALL_STATES = (PASS, FAIL, PENDING, UNKNOWN, NOT_APPLICABLE, UNSUPPORTED, CONFLICT_UNRESOLVED)
COMPOSITE_OPS = ("ALL_OF", "ANY_OF", "SEQUENCE", "IF_THEN", "NOT")
ATOMIC_OPS = ("FACT",)
MAX_AST_DEPTH = 12
MAX_AST_NODES = 128


@dataclass(frozen=True)
class EvalResult:
    status: str
    timestamp_ms: int | None
    detail: str

    def is_pass(self) -> bool:
        return self.status == PASS

    def is_pass_or_na(self) -> bool:
        return self.status in (PASS, NOT_APPLICABLE)

    def to_dict(self) -> dict:
        return {"status": self.status, "timestamp_ms": self.timestamp_ms, "detail": self.detail}


def validate_condition(node, path: str = "root", depth: int = 0, _counter: list[int] | None = None,
                       *, slot: str | None = None) -> None:
    """Strictly validate a structured logical condition AST. Rejects strings/free-text.

    `slot` (contract field name, e.g. "pda_validity_conditions"): when given, every FACT.key must
    be a canonical fact valid in that slot (zf_v6/fact_registry.py). No aliases, no fallbacks.
    """
    if _counter is None:
        _counter = [0]
    _counter[0] += 1
    if _counter[0] > MAX_AST_NODES:
        raise ValueError(f"{path}: condition AST exceeds max node count ({MAX_AST_NODES})")
    if depth > MAX_AST_DEPTH:
        raise ValueError(f"{path}: condition AST exceeds max depth ({MAX_AST_DEPTH})")
    if not isinstance(node, dict):
        raise ValueError(f"{path}: condition must be a structured object, not {type(node).__name__} (no free-text)")
    op = node.get("op")
    if op == "FACT":
        key = node.get("key")
        if not isinstance(key, str) or not key or " " in key or len(key) > 80:
            raise ValueError(f"{path}.key: must be a machine-readable identifier (no free-text), got {key!r}")
        for k in node:
            if k not in ("op", "key", "equals", "in", "min", "max", "description"):
                raise ValueError(f"{path}: unsupported FACT key {k!r}")
        if slot is not None:
            try:
                check_fact_key(key, slot)
            except ValueError as exc:
                raise ValueError(f"{path}.key: {exc}") from exc
        if "in" in node and (not isinstance(node["in"], list) or not node["in"]):
            raise ValueError(f"{path}.in: must be a non-empty list")
        return
    if op in ("ALL_OF", "ANY_OF", "SEQUENCE"):
        children = node.get("conditions")
        if not isinstance(children, list) or not children:
            raise ValueError(f"{path}.conditions: {op} requires a non-empty list")
        if op == "SEQUENCE" and "max_window_ms" in node and node["max_window_ms"] is not None:
            w = node["max_window_ms"]
            if isinstance(w, bool) or not isinstance(w, int) or w <= 0:
                raise ValueError(f"{path}.max_window_ms: must be a positive integer")
        for idx, child in enumerate(children):
            validate_condition(child, f"{path}.conditions[{idx}]", depth + 1, _counter, slot=slot)
        return
    if op == "IF_THEN":
        if "if" not in node or "then" not in node:
            raise ValueError(f"{path}: IF_THEN requires both 'if' and 'then'")
        validate_condition(node["if"], f"{path}.if", depth + 1, _counter, slot=slot)
        validate_condition(node["then"], f"{path}.then", depth + 1, _counter, slot=slot)
        return
    if op == "NOT":
        if "condition" not in node:
            raise ValueError(f"{path}: NOT requires 'condition'")
        validate_condition(node["condition"], f"{path}.condition", depth + 1, _counter, slot=slot)
        return
    raise ValueError(f"{path}.op: unsupported operator {op!r}; allowed: {COMPOSITE_OPS + ATOMIC_OPS}")


def _eval_fact(node: dict, facts: dict) -> EvalResult:
    key = node["key"]
    if key not in facts:
        return EvalResult(UNKNOWN, None, f"missing fact '{key}'")
    entry = facts[key]
    ts = None
    if isinstance(entry, EvalResult):
        return entry
    if isinstance(entry, dict) and "status" in entry and entry["status"] in ALL_STATES:
        return EvalResult(entry["status"], entry.get("timestamp_ms"), str(entry.get("detail") or key))
    if isinstance(entry, dict) and "value" in entry:
        val, ts = entry["value"], entry.get("timestamp_ms")
    else:
        val = entry

    if val is None:
        return EvalResult(UNKNOWN, ts, f"fact '{key}' is null/unknown")
    if isinstance(val, str) and val in ALL_STATES:
        return EvalResult(val, ts, f"{key}={val}")

    has_cmp = any(k in node for k in ("equals", "in", "min", "max"))
    if not has_cmp:
        if isinstance(val, bool):
            return EvalResult(PASS if val else FAIL, ts, f"{key}={val}")
        return EvalResult(UNKNOWN, ts, f"fact '{key}' has non-boolean value {val!r} without comparator")

    try:
        if "equals" in node and val != node["equals"]:
            return EvalResult(FAIL, ts, f"{key}={val!r} != {node['equals']!r}")
        if "in" in node and val not in node["in"]:
            return EvalResult(FAIL, ts, f"{key}={val!r} not in {node['in']!r}")
        if "min" in node and val < node["min"]:
            return EvalResult(FAIL, ts, f"{key}={val!r} < {node['min']!r}")
        if "max" in node and val > node["max"]:
            return EvalResult(FAIL, ts, f"{key}={val!r} > {node['max']!r}")
    except TypeError:
        return EvalResult(UNKNOWN, ts, f"fact '{key}' incomparable value {val!r}")
    return EvalResult(PASS, ts, f"{key}={val!r} satisfied")


def evaluate_condition(node: dict, facts: dict) -> EvalResult:
    """Evaluate a validated condition AST against `facts` using strict fail-closed tri-state logic."""
    op = node["op"]
    if op == "FACT":
        return _eval_fact(node, facts)

    if op == "NOT":
        res = evaluate_condition(node["condition"], facts)
        if res.status == PASS:
            return EvalResult(FAIL, res.timestamp_ms, f"NOT({res.detail}) -> FAIL")
        if res.status == FAIL:
            return EvalResult(PASS, res.timestamp_ms, f"NOT({res.detail}) -> PASS")
        return EvalResult(UNKNOWN, None, f"NOT({res.status}) -> UNKNOWN")

    if op == "IF_THEN":
        cond = evaluate_condition(node["if"], facts)
        if cond.status == FAIL or cond.status == NOT_APPLICABLE:
            return EvalResult(NOT_APPLICABLE, cond.timestamp_ms, f"IF antecedent {cond.status}: {cond.detail}")
        if cond.status == PASS:
            cons = evaluate_condition(node["then"], facts)
            return EvalResult(cons.status, cons.timestamp_ms, f"IF passed -> THEN {cons.detail}")
        return EvalResult(cond.status, None, f"IF antecedent unresolved ({cond.status}): {cond.detail}")

    results = [evaluate_condition(c, facts) for c in node["conditions"]]

    if op == "ALL_OF":
        for r in results:
            if r.status == CONFLICT_UNRESOLVED:
                return EvalResult(CONFLICT_UNRESOLVED, None, f"ALL_OF blocked by conflict: {r.detail}")
        for r in results:
            if r.status == UNSUPPORTED:
                return EvalResult(UNSUPPORTED, None, f"ALL_OF unsupported: {r.detail}")
        for r in results:
            if r.status == FAIL:
                return EvalResult(FAIL, r.timestamp_ms, f"ALL_OF failed: {r.detail}")
        for r in results:
            if r.status in (PENDING, UNKNOWN):
                return EvalResult(r.status, None, f"ALL_OF unresolved ({r.status}): {r.detail}")
        pass_ts = [r.timestamp_ms for r in results if r.timestamp_ms is not None]
        return EvalResult(PASS, max(pass_ts) if pass_ts else None, "ALL_OF passed")

    if op == "ANY_OF":
        for r in results:
            if r.status == PASS:
                return EvalResult(PASS, r.timestamp_ms, f"ANY_OF passed: {r.detail}")
        if any(r.status == CONFLICT_UNRESOLVED for r in results):
            return EvalResult(CONFLICT_UNRESOLVED, None, "ANY_OF has unresolved conflict")
        if any(r.status == PENDING for r in results):
            return EvalResult(PENDING, None, "ANY_OF still pending")
        if any(r.status == UNKNOWN for r in results):
            return EvalResult(UNKNOWN, None, "ANY_OF unknown")
        if any(r.status == UNSUPPORTED for r in results):
            return EvalResult(UNSUPPORTED, None, "ANY_OF unsupported")
        return EvalResult(FAIL, None, "ANY_OF all branches failed")

    if op == "SEQUENCE":
        prev_ts: int | None = None
        first_ts: int | None = None
        max_window = node.get("max_window_ms")
        for idx, r in enumerate(results):
            if r.status != PASS:
                return EvalResult(r.status, None, f"SEQUENCE step {idx + 1} is {r.status}: {r.detail}")
            if r.timestamp_ms is None:
                return EvalResult(UNKNOWN, None, f"SEQUENCE step {idx + 1} missing timestamp: {r.detail}")
            if prev_ts is not None and r.timestamp_ms < prev_ts:
                return EvalResult(
                    FAIL, r.timestamp_ms,
                    f"SEQUENCE out of order: step {idx + 1} ({r.timestamp_ms}) < previous ({prev_ts})"
                )
            if first_ts is None:
                first_ts = r.timestamp_ms
            if max_window is not None and r.timestamp_ms - first_ts > max_window:
                return EvalResult(
                    FAIL, r.timestamp_ms,
                    f"SEQUENCE window exceeded: {r.timestamp_ms - first_ts}ms > {max_window}ms"
                )
            prev_ts = r.timestamp_ms
        return EvalResult(PASS, prev_ts, f"SEQUENCE completed ({len(results)} steps)")

    return EvalResult(UNKNOWN, None, f"unknown op {op!r}")
