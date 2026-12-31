"""Single FinalDecision Authority, Single FinalInspector Veto, and Concise §14 Telegram Ticket.

This module is the ONLY authority allowed to emit `REAL CONFIRMATION — ENTER NOW` for
unified MULTISNIPER07 v6.0 setups.

Enforces:
- Single pipeline (ZERO dual voting, ZERO 3rd scoring engine).
- ZERO artificial delays (no 60s hold, no 2s clamp, no extra M1, no 0.5R, no 0.5 ATR,
  no 3-5 bar momentum lag, no board-vote wait).
- Advisory score 100/100 CANNOT bypass any mandatory gate.
- Irrelevant advisory agent lacking data CANNOT delay or block a valid setup.
- Missing required data (news calendar when required, spread baseline when strict, HTF when required,
  feed health, model trigger) is NEVER treated as PASS.
- C01-C14 unapproved conflicts remain fail-closed in `live` mode.
- Double production guard (`mode == 'live' and live_enter_now_enabled == True`).
- Exact concise §14 Telegram ticket showing LIVE Bid/Ask (never projected entry as live!).
"""
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from . import CONTRACT_VERSION, POLICY_VERSION, STRATEGY_VERSION
from .agent_bridge import run_unified_agents
from .agent_policy import (
    build_shared_feature_snapshot,
    consolidated_decision_or_fail_closed,
    consolidated_summary_for_persistence,
    evaluate_shadow,
    record_policy_shadow,
)
from .agent_policy_consolidated import (
    CONSOLIDATED_VERSION,
    REQUIRED_GATE_NAMES as CONSOLIDATED_REQUIRED_GATE_NAMES,
)
from .agent_policy_registry import CONSOLIDATED_VALUE, LEGACY_VALUE, SHADOW_VALUE
from .conditions import CONFLICT_UNRESOLVED, FAIL, NOT_APPLICABLE, PASS, PENDING, UNKNOWN, UNSUPPORTED, evaluate_condition
from .config import ZFConfig
from .conflicts import unresolved_conflict_entries
from .contract import is_legacy_contract, parse_and_validate_contract
from .db import ZFDatabase
from .decimal_utils import SymbolSpec, fmt_price, fmt_ratio, to_decimal
from .emission_authority import (
    authorization_row,
    build_consolidated_provenance,
    validate_consolidated_provenance,
)
from . import lifecycle_notify as ln
from .lir import lir_contract_defaults, lir_filter_agent_blocks, lir_rr_gate
from .market_feed import Bar, Tick, executable_quote
from .mode_store import lir_active
from .shared_facts import build_shared_facts

NY = ZoneInfo("America/New_York")
TIRANA = ZoneInfo("Europe/Tirane")


def _fmt_ts_tz(ms: int | None) -> str:
    if ms is None:
        return "—"
    dt = datetime.fromtimestamp(ms / 1000, timezone.utc)
    return f"{dt.astimezone(TIRANA):%Y-%m-%d %H:%M:%S %Z} ({dt.astimezone(NY):%H:%M:%S %Z})"


def format_unified_telegram_ticket(
    *,
    contract: dict,
    shared: dict,
    conviction: str,
    confirmation_ts_ms: int,
    quote_ts_ms: int,
) -> str:
    """Exact concise §14 critical entry ticket.
    Displays LIVE executable Bid/Ask (never projected entry as live!).
    """
    ident = contract["identity"]
    risk = shared["risk"]
    model = shared["model"]
    col = shared["collection"]
    trap = shared["trap"]
    digits = shared["spec"].digits
    side_word = "BUY" if ident["side"] == "LONG" else "SELL"
    quote_label = "LIVE ENTRY ASK" if side_word == "BUY" else "LIVE ENTRY BID"
    vr = model.get("valid_entry_range") or {}
    valid_range = f"{vr.get('low', '—')} – {vr.get('high', '—')}" if vr else "—"

    tp_lines = [f"TP1: {risk['tp1']} | {fmt_ratio(Decimal(risk['live_rr_tp1']))}" if risk.get("live_rr_tp1") else f"TP1: {risk['tp1']} | —"]
    if risk.get("tp2"):
        r2 = fmt_ratio(Decimal(risk["live_rr_tp2"])) if risk.get("live_rr_tp2") else "—"
        tp_lines.append(f"TP2: {risk['tp2']} | {r2}")
    if risk.get("tp3"):
        r3 = fmt_ratio(Decimal(risk["live_rr_tp3"])) if risk.get("live_rr_tp3") else "—"
        tp_lines.append(f"TP3: {risk['tp3']} | {r3}")

    prop_score = trap.get("proposed_rubric", {}).get("score")
    trap_score_str = f"{prop_score}/9 (proposed)" if prop_score is not None else (
        f"{trap['trap_score']}/9" if trap.get("trap_score") is not None else "n/a"
    )

    lines = [
        "🟢 REAL CONFIRMATION — ENTER NOW",
        "Authority: Unified v6.1",
        "",
        f"{ident['symbol']} | {side_word}",
        f"{quote_label}: {risk['executable_price']}",
        f"VALID ENTRY: {valid_range}",
        "",
        f"SL: {risk['sl']}",
        "",
        *tp_lines,
        "",
        f"MODEL: #{model['model_id']} {model['model_name']}",
        f"COLLECTION: {col['grade']} ({col['steps_met']}/3)",
        f"CONVICTION: {conviction}",
        f"TRAP: {trap['phase']} | {trap_score_str}",
        "",
        f"Spread: {risk['spread']}",
        f"Confirmed: {_fmt_ts_tz(confirmation_ts_ms)}",
        f"Quote time: {_fmt_ts_tz(quote_ts_ms)}",
        "",
        "MANUAL EXECUTION ONLY",
        "DO NOT CHASE OUTSIDE VALID ENTRY",
    ]
    return "\n".join(lines)


def unified_inspector(
    *,
    contract: dict,
    shared: dict,
    agent_res: dict,
    decision: str,
    telegram_text: str | None,
    confirmation_ts_ms: int | None,
    quote_ts_ms: int | None,
    is_duplicate: bool,
    config: ZFConfig,
) -> dict:
    """Single FinalInspector veto at the end of the unified V6 pipeline."""
    defects: list[str] = []
    checked = 0
    if decision != "ENTER NOW":
        return {"approved": True, "defects": [], "checked": 1}

    tick = shared["tick"]
    spec = shared["spec"]
    side = contract["identity"]["side"]
    lv = contract["original_levels"]
    risk = shared["risk"]
    model = shared["model"]
    lir_on = lir_active()

    def _chk(ok: bool, msg: str) -> None:
        nonlocal checked
        checked += 1
        if not ok:
            defects.append(msg)

    _chk(tick is not None and tick.bid > 0 and tick.ask > 0, "missing valid live Bid/Ask quote")
    _chk(shared["feed_reliable"], f"feed unreliable: {', '.join(shared['feed_issues'])}")
    _chk(not agent_res["safety_blocks"], f"safety blocks active: {', '.join(agent_res['safety_blocks'])}")
    _chk(not agent_res["supervisor_stuck"], f"supervisor stuck workers: {agent_res['supervisor_stuck']}")
    _chk(model.get("model_trigger_verified", False), "primary model trigger not verified")
    _chk(model.get("execution_price_valid", False), "current live executable price not valid")
    # /lir: RR minimums and SL limits are removed — the live price vs SL/TP1 checks below stay.
    _chk(risk["status"] == PASS or lir_on, f"risk/SL/RR failed: {risk['reason']}")
    _chk(confirmation_ts_ms is not None and quote_ts_ms is not None and quote_ts_ms >= confirmation_ts_ms,
         "quote timestamp predates technical confirmation (no retroactive fill)")
    _chk(not is_duplicate, "duplicate signal blocked by dedup guard")
    if config.mode == "live":
        _chk(not shared["paper_assumptions"], "PAPER_ONLY conflict assumptions cannot execute in live mode")

    if tick is not None:
        exec_p = tick.ask if side == "LONG" else tick.bid
        sl = to_decimal(lv["structural_sl"])
        tp1 = to_decimal(lv["tp1"])
        _chk((exec_p > sl) if side == "LONG" else (exec_p < sl), "live price already at/beyond SL")
        _chk((exec_p < tp1) if side == "LONG" else (exec_p > tp1), "live price already reached TP1")
        vr = model.get("valid_entry_range")
        _chk(bool(vr) and to_decimal(vr["low"]) <= exec_p <= to_decimal(vr["high"]),
             "live executable price outside model valid_entry_range")

    required_tokens = (
        "REAL CONFIRMATION — ENTER NOW",
        contract["identity"]["symbol"],
        "LIVE ENTRY ASK:" if side == "LONG" else "LIVE ENTRY BID:",
        "VALID ENTRY:",
        "SL:",
        "TP1:",
        f"MODEL: #{model['model_id']} {model['model_name']}",
        "COLLECTION:",
        "CONVICTION:",
        "TRAP:",
        "Spread:",
        "Confirmed:",
        "Quote time:",
        "MANUAL EXECUTION ONLY",
        "DO NOT CHASE OUTSIDE VALID ENTRY",
    )
    txt = telegram_text or ""
    for tok in required_tokens:
        _chk(tok in txt, f"Telegram ticket missing '{tok}'")

    # Ensure projected entry is NOT falsely shown as live entry when they differ
    proj = lv["projected_entry"]
    live_px = risk.get("executable_price")
    if proj != live_px:
        label = "LIVE ENTRY ASK:" if side == "LONG" else "LIVE ENTRY BID:"
        _chk(f"{label} {live_px}" in txt and f"{label} {proj}" not in txt,
             "ticket confused projected entry with live executable entry")

    return {"approved": not defects, "defects": defects, "checked": checked}


def _compute_live_conviction(orig: str, col_grade: str, pda_rank: int, htf_aligned: bool, confirmed: bool) -> str:
    """Module 07.E conviction evaluation (NEVER auto-upgrades on zone touch alone!)."""
    if not confirmed:
        return orig
    if col_grade == "A" and pda_rank == 1 and htf_aligned:
        return "A"
    if col_grade in ("A", "B") and pda_rank in (1, 2) and htf_aligned:
        return "B"
    return "C"


# ----------------------------------------------------------------------------------------
# Consolidated policy cutover: the ONLY legacy WAIT gates that `consolidated` mode may replace.
# ----------------------------------------------------------------------------------------
# These are legacy agent-policy advisory/context gates (momentum, institution, magnets,
# historian, consensus score) that the consolidated policy explicitly replaces: their role is
# MEASURE_ONLY / DISABLED / advisory, with NO veto (CONSENSUS_CAN_VETO=False, weighted scoring
# OFF). A legacy WAIT caused SOLELY by one of these gates may be re-authorized as ENTER NOW in
# `consolidated` mode, but only after the consolidated evaluation itself says ENTER NOW with all
# 28 required hard gates PASS and this module (the single final authority) re-runs its own
# invariant + FinalInspector + dedup/outbox checks.
#
# NEVER replaceable (deliberately absent from this set):
#   U01..U23  strategy / contract / data / feed / news / spread / trap / collection / ILOS /
#             PDA / false-confirm / QC-supervisor / risk SL-RR / contract AST / model gates;
#   U24       LTF context = contract-declared required model dependency (canonical G24);
#   U28       HTF live context = HARD_CANONICAL (canonical G25);
#   U31       daily loss cooldown (risk policy);
#   U31B      LRLR filter (model #15);
#   U31C      conviction / grade authorization (final invariant);
#   U32       outbox dedup / freshness (final invariant);
#   U33       FinalInspector (single final veto, re-run by this module only).
UPGRADEABLE_POLICY_WAIT_GATES = frozenset({
    "U25_MOMENTUM_CONTEXT",
    "U26_INSTITUTION_FOOTPRINT",
    "U27_MAGNETS_HYBRID_CONTEXT",
    "U29_ADVISORY_HISTORIAN",
    "U30_ADVISORY_CONSENSUS_SCORE",
})


def _consolidated_gates_all_pass(ce) -> bool:
    """True only for a real consolidated evaluation with all 28 required hard gates PASS."""
    if not isinstance(ce, dict) or ce.get("version") != CONSOLIDATED_VERSION:
        return False
    if len(CONSOLIDATED_REQUIRED_GATE_NAMES) != 28:
        return False
    if ce.get("decision") != "ENTER NOW" or ce.get("required_hard_gates_ok") is not True:
        return False
    gates_ce = ce.get("gates")
    if not isinstance(gates_ce, dict) or tuple(gates_ce.keys()) != CONSOLIDATED_REQUIRED_GATE_NAMES:
        return False
    if list(ce.get("failed_required") or []) or list(ce.get("unknown_required") or []):
        return False
    if ce.get("required_gates_total") != 28 or ce.get("required_gates_passed") != 28:
        return False
    return all(isinstance(g, dict) and g.get("status") == PASS and g.get("required") is True
               for g in gates_ce.values())


def _consolidated_wait_promotion_reasons(
    *,
    legacy_decision: str,
    legacy_eng_status: str,
    gates: dict,
    blocking: list,
    shadow: dict,
    setup_valid: bool,
    confirmation_complete: bool,
    execution_valid: bool,
    is_duplicate: bool,
    tick_present: bool,
    final_invariants_valid: bool,
) -> list:
    """Return the reasons a legacy WAIT may NOT become ENTER NOW (empty list == allowed).

    Fail-closed: any non-replaceable legacy failure, any missing consolidated required gate, any
    invalid final invariant, duplicate or missing final authority input refuses the promotion.
    """
    reasons: list = []
    if legacy_decision != "WAIT":
        reasons.append(f"legacy_decision={legacy_decision}")
    if legacy_eng_status != "CONFIRMED_AWAITING_ENTRY":
        # Only a setup whose confirmation is complete (legacy WAIT held in AWAITING_ENTRY by a
        # replaceable policy gate) may be promoted; a pure WATCHING/WATCH state never is.
        reasons.append(f"legacy_engine_status={legacy_eng_status}")
    if shadow.get("unexplained_differences"):
        reasons.append("unexplained_differences")
    if not _consolidated_gates_all_pass(shadow.get("consolidated_evaluation")):
        reasons.append("consolidated_required_gates_not_all_pass")
    if not setup_valid:
        reasons.append("setup_valid=False")
    if not confirmation_complete:
        reasons.append("confirmation_complete=False")
    if not execution_valid:
        reasons.append("execution_valid=False")
    if is_duplicate:
        reasons.append("duplicate")
    if not tick_present:
        reasons.append("tick_missing")
    if not final_invariants_valid:
        reasons.append("final_invariants_invalid")
    keys = [str(b).split("=", 1)[0] for b in blocking]
    if not keys:
        reasons.append("legacy_blocking_empty")
    bad = sorted({k for k in keys if k not in UPGRADEABLE_POLICY_WAIT_GATES})
    if bad:
        reasons.append("non_replaceable_legacy_blocking=" + ",".join(bad))
    for k in sorted(set(keys)):
        if k in UPGRADEABLE_POLICY_WAIT_GATES:
            g = gates.get(k)
            if not isinstance(g, dict) or g.get("status") != FAIL:
                reasons.append(f"replaceable_gate_not_fail={k}")
    nonpass = sorted(
        k for k, g in gates.items()
        if isinstance(g, dict) and g.get("hard") and g.get("status") not in (PASS, NOT_APPLICABLE)
        and k not in UPGRADEABLE_POLICY_WAIT_GATES
    )
    if nonpass:
        reasons.append("non_replaceable_hard_gate_not_pass=" + ",".join(nonpass))
    return reasons


# ----------------------------------------------------------------------------------------
# Task 23: bounded agent-report snapshot producer (measured unbounded storage cause)
# ----------------------------------------------------------------------------------------
# `zf_agent_reports` was written UNCONDITIONALLY on every persisted evaluation. Production's
# ordered event queue deliberately does NOT coalesce quotes (`_on_spot_event` enqueues EVERY
# tick), and every tick evaluates EVERY active setup with persist=True -> one ~17 KB
# `reports_json` INSERT per setup per tick, with no dedup key, no retention and no reader
# anywhere in the codebase. Measured locally with 12 setups (see docs/TASK23_STORAGE_REPORT.md):
# 350 ticks -> 4,200 rows -> 71.1 MiB = 95.6% of the whole database, growth continues across a
# process restart. That is what fills a 500 MB Railway volume with only ~12 setups.
#
# The snapshot is audit/diagnostic evidence of the 32-agent + Supervisor evaluation, so it must
# still capture every REAL transition. It must NOT be re-written once per tick when nothing
# decision-relevant changed (measured: consecutive snapshots differ only in volatile
# tick-time/price evidence strings, so a raw content hash would not deduplicate them).
#
# Policy (engineering choice, NOT a strategy-supplied trading parameter; no gate is changed):
#   * always write the FIRST snapshot for a setup (so a record always exists);
#   * write IMMEDIATELY whenever the decision signature below changes (never miss a transition);
#   * otherwise write a bounded heartbeat snapshot at most once per AGENT_REPORT_HEARTBEAT_MS.
# Nothing is ever deleted here; existing rows are preserved untouched.
AGENT_REPORT_HEARTBEAT_MS = 15 * 60 * 1000        # engineering choice: <= 4 snapshots/hour/setup
AGENT_REPORT_STATE_KEY_SIG = "agent_report_sig"
AGENT_REPORT_STATE_KEY_TS = "agent_report_ts_ms"


_VOLATILE_DIGITS_RE = re.compile(r"\d+(?:\.\d+)?")


def normalize_reason_for_signature(reason: str) -> str:
    """Strip continuously-changing NUMBERS from a human-readable blocking reason.

    Measured need: reasons such as
    ``U05_FEED_AND_DATA_HEALTH=FAIL: STALE_M1_CANDLES(1200200ms>180000ms)`` re-render their
    elapsed-millisecond counter on EVERY tick, so a raw signature never stabilised and the
    dedup was ineffective. Digit normalisation keeps WHICH gate blocks and WHY (the reason
    category text is preserved verbatim) while removing only the incrementing measurement.

    This affects the DEDUP SIGNATURE ONLY. The unmodified reason text is always what gets
    persisted in state_json and stored inside every written agent-report snapshot.
    """
    return _VOLATILE_DIGITS_RE.sub("#", str(reason))


def agent_report_decision_signature(state: dict, engine_status: str, setup_valid: bool,
                                    confirmation_complete: bool, execution_valid: bool,
                                    zero_float_status: str) -> str:
    """Deterministic signature of everything decision-relevant about an evaluation.

    Built ONLY from already-authoritative, already-computed Unified state: gate matrix
    statuses, engine status, validity flags, trap phase and the normalised blocking reasons.
    Volatile tick timestamps and free-text evidence are excluded, so an unchanged market
    picture yields an unchanged signature while any genuine gate/status/reason-category
    transition changes it.
    """
    gates = state.get("gate_matrix") or {}
    payload = {
        "engine_status": engine_status,
        "setup_valid": bool(setup_valid),
        "confirmation_complete": bool(confirmation_complete),
        "execution_valid": bool(execution_valid),
        "zero_float_status": zero_float_status,
        "trap_phase": state.get("last_trap_phase"),
        "blocking_reasons": [normalize_reason_for_signature(r)
                             for r in (state.get("blocking_reasons") or [])],
        "gates": {k: (v or {}).get("status") for k, v in sorted(gates.items())
                  if isinstance(v, dict)},
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()[:32]


def should_record_agent_report(state: dict, signature: str, now_ms: int,
                               heartbeat_ms: int = AGENT_REPORT_HEARTBEAT_MS) -> bool:
    """True when a new agent-report snapshot must be written for this evaluation."""
    if not isinstance(state.get(AGENT_REPORT_STATE_KEY_SIG), str):
        return True                                   # first snapshot for this setup
    if state.get(AGENT_REPORT_STATE_KEY_SIG) != signature:
        return True                                   # a real decision-relevant transition
    last_ts = state.get(AGENT_REPORT_STATE_KEY_TS)
    if not isinstance(last_ts, int):
        return True                                   # no timestamp recorded -> write once
    return (now_ms - last_ts) >= heartbeat_ms        # bounded heartbeat only


# Diagnostic shadow rows use the same 15-minute heartbeat, but have independent bookkeeping.
# This guard is deliberately around PERSISTENCE ONLY: consolidated evaluation, gates, final
# decision, inspector, provenance and ENTER NOW authorization all still run on every tick.
AGENT_POLICY_SHADOW_HEARTBEAT_MS = AGENT_REPORT_HEARTBEAT_MS
AGENT_POLICY_SHADOW_STATE_KEY_SIG = "agent_policy_shadow_sig"
AGENT_POLICY_SHADOW_STATE_KEY_TS = "agent_policy_shadow_ts_ms"
AGENT_POLICY_SHADOW_STATE_KEY_WRITES = "agent_policy_shadow_writes"


def agent_policy_shadow_decision_signature(
    *, decision: str, engine_status: str, zero_float_status: str,
    legacy_decision: str, legacy_engine_status: str, proposed_decision: str,
    policy_mode: str, blocking_reasons: list, policy_reasons: list,
    promotion: dict | None, consolidated_evaluation: dict | None = None,
) -> str:
    """Signature of shadow decision/status/reasons, excluding volatile numeric evidence."""
    payload = {
        "decision": decision,
        "engine_status": engine_status,
        "zero_float_status": zero_float_status,
        "legacy_decision": legacy_decision,
        "legacy_engine_status": legacy_engine_status,
        "proposed_decision": proposed_decision,
        "policy_mode": policy_mode,
        "blocking_reasons": [normalize_reason_for_signature(r) for r in blocking_reasons],
        "policy_reasons": [normalize_reason_for_signature(r) for r in policy_reasons],
        "promotion": normalize_reason_for_signature(json.dumps(
            promotion, ensure_ascii=False, sort_keys=True, default=str,
        )) if promotion else None,
        "consolidated_summary": consolidated_summary_for_persistence(
            consolidated_evaluation,
        ) if consolidated_evaluation else None,
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()[:32]


def should_record_agent_policy_shadow(
    state: dict, signature: str, now_ms: int,
    heartbeat_ms: int = AGENT_POLICY_SHADOW_HEARTBEAT_MS,
) -> bool:
    """First row, decision/status/reason transition, or at most one heartbeat per 15 min."""
    if not isinstance(state.get(AGENT_POLICY_SHADOW_STATE_KEY_SIG), str):
        return True
    if state.get(AGENT_POLICY_SHADOW_STATE_KEY_SIG) != signature:
        return True
    last_ts = state.get(AGENT_POLICY_SHADOW_STATE_KEY_TS)
    if not isinstance(last_ts, int):
        return True
    return (now_ms - last_ts) >= heartbeat_ms


def _u22_detail(m_ast, r_ast, md_ast, fb_ast, fb_st: str) -> str:
    """U22 gate detail: each contract AST sub-gate status, plus its reason when it is not PASS
    (e.g. "missing fact 'x'"). Diagnostic text only; never changes a status."""
    parts = []
    for name, res, st in (("macro", m_ast, m_ast.status), ("reeval", r_ast, r_ast.status),
                          ("mand", md_ast, md_ast.status), ("forb", fb_ast, fb_st)):
        item = f"{name}={st}"
        if st not in (PASS, NOT_APPLICABLE) and getattr(res, "detail", None):
            item += f" ({res.detail})"
        parts.append(item)
    return ", ".join(parts)


@dataclass
class UnifiedOutcome:
    setup_id: str
    setup_version: int
    symbol: str
    side: str
    final_decision: str         # ENTER NOW | WAIT | AVOID | INVALIDATED | POST_CONFIRM_INVALIDATED | NEEDS_NEW_ANALYSIS | MISSED_ENTRY | EXPIRED | CANCELLED
    engine_status: str
    setup_valid: bool
    confirmation_complete: bool
    execution_valid: bool
    zero_float_status: str      # PASS | PENDING | DENIED | CONFLICT_UNRESOLVED | UNSUPPORTED
    should_enqueue_outbox: bool
    should_emit_live: bool
    telegram_text: str | None
    outbox_item: dict | None
    gate_matrix: dict[str, dict]
    blocking_reasons: list[str]
    inspector_result: dict
    agent_summary: dict
    technical_confirmation_ts_ms: int | None
    first_eligible_event_ts_ms: int | None
    alert_dispatch_ts_ms: int | None
    paper_only_assumptions: list[str]
    evidence: dict
    trace_event: dict


class UnifiedV6Pipeline:
    """ONE unified MULTISNIPER07 v6.0 pipeline integrating all 32 agents + Supervisor + Zero Float engine."""

    def __init__(self, db: ZFDatabase, config: ZFConfig):
        self.db = db
        self.config = config
        self.db.migrate()

    def register_contract(self, execution_json: str | dict, spec: SymbolSpec, now_ms: int,
                          *, supersede_older: bool = False,
                          supersede_previous_analyses: bool = False) -> dict:
        """Strictly validate & register a v6.1 contract (rejects deprecated 6.0 IDs & conflicts).

        Structured watch_v6 opts into ``supersede_previous_analyses``. For a NEW registration,
        its row and cancellation of older pre-entry analyses of the same symbol commit as one
        transaction; the existing registration-event write remains post-commit. Scenarios
        sharing the new analysis' created_at_ms (including LONG and SHORT) are preserved.
        Validation and idempotent re-registration return/raise before any write. Direct
        pipeline/replay callers keep the old default.
        """
        contract = parse_and_validate_contract(lir_contract_defaults(execution_json), spec)
        ident = contract["identity"]
        sid, ver = ident["setup_id"], ident["setup_version"]
        canon_json = json.dumps(contract, ensure_ascii=False, sort_keys=True)
        existing = self.db.get_setup(sid, ver)
        if existing is not None:
            if existing["contract_json"] == canon_json:
                return contract
            raise ValueError(
                f"Setup {sid} v{ver} already exists with different contract contents; "
                "increment setup_version instead of overwriting history."
            )
        state = {
            "symbol": ident["symbol"],
            "permanent_invalidation": False,
            "invalidation_ts_ms": None,
            "invalidation_reason": None,
            "technical_confirmation_ts_ms": None,
            "first_eligible_event_ts_ms": None,
            "alert_dispatch_ts_ms": None,
            "alerted_dedup_key": None,
            "gate_matrix": {},
            "blocking_reasons": [],
            "last_trap_phase": contract["trap_context"]["trap_phase"],
            # Task 21: contracts registered by notification-aware code may generate Unified
            # lifecycle notifications on their first genuinely observed transitions (old
            # contracts never replay current states as historical notifications).
            "lifecycle_notify_new_contract": True,
        }
        row = {
            "setup_id": sid,
            "setup_version": ver,
            "strategy_version": STRATEGY_VERSION,
            "contract_version": CONTRACT_VERSION,
            "symbol": ident["symbol"],
            "side": ident["side"],
            "scenario_priority": ident["scenario_priority"],
            "scenario_status": ident["scenario_status"],
            "engine_status": "WATCHING",
            "setup_valid": 0,
            "confirmation_complete": 0,
            "execution_valid": 0,
            "zero_float_status": "PENDING",
            "permanent_invalidation": 0,
            "invalidation_reason": None,
            "invalidation_ts_ms": None,
            "needs_reanalysis_reason": None,
            "objective_status": contract["ilos_context"]["objective_lock_status"],
            "created_at_ms": ident["created_at_ms"],
            "valid_until_ms": ident["valid_until_ms"],
            "last_tick_ms": None,
            "last_tick_seq": None,
            "last_closed_bar_ms_json": "{}",
            "contract_json": canon_json,
            "state_json": json.dumps(state, ensure_ascii=False, sort_keys=True),
            "updated_at_ms": now_ms,
        }
        # The production connection uses autocommit (isolation_level=None). Explicitly bracket
        # the success-first supersession so a storage error cannot leave a new row without its
        # cancellation, or old zones cancelled without a durable new registration. A caller
        # that already opened a transaction retains ownership of its commit/rollback.
        owns_transaction = supersede_previous_analyses and not self.db.conn.in_transaction
        if owns_transaction:
            self.db.conn.execute("BEGIN IMMEDIATE")
        try:
            if supersede_older:
                self.db.supersede_older_versions(sid, ver, now_ms)
            self.db.upsert_setup(row)
            if supersede_previous_analyses:
                self.db.cancel_previous_analyses(
                    ident["symbol"], int(ident["created_at_ms"]), now_ms,
                    new_setup_id=sid, new_setup_version=ver,
                )
            if owns_transaction:
                self.db.conn.execute("COMMIT")
        except Exception:
            if owns_transaction and self.db.conn.in_transaction:
                self.db.conn.execute("ROLLBACK")
            raise
        # Preserve established autocommit storage semantics: once the row is committed, an event
        # write failure is reported against a persisted registration. A caller-owned transaction
        # still retains control of this event write and its eventual commit/rollback.
        self.db.record_event(
            f"{sid}:v{ver}:REGISTERED", sid, ver, "SETUP_REGISTERED", now_ms,
            {"symbol": ident["symbol"], "side": ident["side"],
             "contract_version": CONTRACT_VERSION,
             "model_id": contract["execution_model"]["primary_entry_model"]},
            now_ms,
        )
        return contract

    def evaluate(
        self,
        setup_id: str,
        setup_version: int,
        *,
        tick: Tick | None,
        raw_bars_by_tf: dict[str, list[Bar]],
        connected: bool,
        now_ms: int,
        queue_fault: str | None = None,
        reconnect_uncertain: bool = False,
        news_events: list[dict] | None = None,
        spread_baseline: float | None = None,
        partner_bars: dict[str, list[Bar]] | None = None,
        daily_losses_today: int = 0,
        external_facts: dict | None = None,
        persist: bool = True,
        for_dispatch_revalidation: bool = False,
        wall_now_ms: int | None = None,
    ) -> UnifiedOutcome:
        row = self.db.get_setup(setup_id, setup_version)
        if row is None:
            raise KeyError(f"Setup not found: {setup_id} v{setup_version}")

        contract = json.loads(row["contract_json"])
        state = json.loads(row["state_json"])
        ident = contract["identity"]
        spec = SymbolSpec.from_dict(contract["symbol_spec"])
        side, symbol = ident["side"], ident["symbol"]
        # Task 21 transition capture (before this evaluation mutates state): lifecycle
        # notifications fire only on genuinely observed transitions, never on replayed
        # current states (no backfill of old setups merely because the code was deployed).
        prev_engine_status = row["engine_status"]
        prev_zone_obs = state.get("zone_touch_last_observed")
        new_contract = bool(state.get("lifecycle_notify_new_contract"))

        if is_legacy_contract(contract):
            return self._terminal(setup_id, setup_version, symbol, side, "CANCELLED", "LEGACY_NON_EXECUTABLE",
                                  ["legacy/incompatible contract version cannot emit ENTER NOW"], state)

        if row["permanent_invalidation"] or row["engine_status"] == "INVALIDATED":
            return self._terminal(setup_id, setup_version, symbol, side, "INVALIDATED", "INVALIDATED",
                                  [row["invalidation_reason"] or "permanently invalidated"], state)
        if row["engine_status"] == "CANCELLED":
            return self._terminal(setup_id, setup_version, symbol, side, "CANCELLED", "CANCELLED",
                                  ["setup cancelled"], state)
        if row["engine_status"] == "EXECUTABLE_ALERTED" and not for_dispatch_revalidation:
            # Monitor post-confirmation invalidation cleanly without re-alerting
            from .market_feed import closed_only as _co
            from .shared_facts import _effective_resolutions, evaluate_invalidation_v2
            eff_res, _ = _effective_resolutions(contract, self.config.mode, self.config.paper_dev_profile)
            inv_post = evaluate_invalidation_v2(contract, {tf: _co(bs, now_ms) for tf, bs in raw_bars_by_tf.items()},
                                                ident["created_at_ms"], eff_res)
            if inv_post["invalidated"]:
                if persist:
                    row["engine_status"] = "POST_CONFIRM_INVALIDATED"
                    row["invalidation_reason"] = f"POST_CONFIRM: {inv_post['reason']}"
                    row["invalidation_ts_ms"] = inv_post["invalidation_ts_ms"]
                    row["updated_at_ms"] = now_ms
                    self.db.upsert_setup(row)
                    if prev_engine_status not in ("INVALIDATED", "POST_CONFIRM_INVALIDATED"):
                        try:
                            ln.maybe_enqueue_lifecycle_notification(
                                self.db, contract, ln.KIND_INVALIDATED, now_ms,
                                reason=row["invalidation_reason"], mode=self.config.mode)
                        except Exception:
                            pass  # informational notification; never breaks evaluation/gates
                return self._terminal(setup_id, setup_version, symbol, side, "POST_CONFIRM_INVALIDATED",
                                      "POST_CONFIRM_INVALIDATED", [inv_post["reason"]], state)
            return UnifiedOutcome(
                setup_id=setup_id, setup_version=setup_version, symbol=symbol, side=side,
                final_decision="WAIT", engine_status="EXECUTABLE_ALERTED",
                setup_valid=True, confirmation_complete=True, execution_valid=True,
                zero_float_status=PASS, should_enqueue_outbox=False, should_emit_live=False,
                telegram_text=None, outbox_item=None, gate_matrix=state.get("gate_matrix", {}),
                blocking_reasons=["already_alerted_deduplicated"],
                inspector_result={"approved": True, "defects": [], "checked": 0},
                agent_summary={"total_modules_accounted": 33, "deduplicated": True},
                technical_confirmation_ts_ms=state.get("technical_confirmation_ts_ms"),
                first_eligible_event_ts_ms=state.get("first_eligible_event_ts_ms"),
                alert_dispatch_ts_ms=state.get("alert_dispatch_ts_ms"),
                paper_only_assumptions=[],
                evidence={"dedup_key": state.get("alerted_dedup_key")},
                trace_event={"ts_ms": now_ms, "decision": "DEDUPLICATED_ALREADY_ALERTED"},
            )

        # 1. Build ONE authoritative SharedMarketFacts snapshot
        shared = build_shared_facts(
            contract=contract,
            spec=spec,
            tick=tick,
            raw_bars_by_tf=raw_bars_by_tf,
            connected=connected,
            now_ms=now_ms,
            mode=self.config.mode,
            paper_dev_profile=self.config.paper_dev_profile,
            last_tick_ms=row["last_tick_ms"],
            last_tick_seq=row["last_tick_seq"],
            max_tick_age_ms=self.config.max_tick_age_ms,
            max_candle_lag_ms=self.config.max_candle_lag_ms,
            max_clock_skew_ms=self.config.max_clock_skew_ms,
            queue_fault=queue_fault,
            reconnect_uncertain=reconnect_uncertain,
            wall_now_ms=wall_now_ms,
            news_events=news_events,
            spread_baseline=spread_baseline,
            partner_bars=partner_bars,
            external_facts=external_facts,
        )

        # 1b. Agent Policy Consolidation: ONE immutable shared feature snapshot per evaluation
        # (ATR, swings, sweep, displacement, FVG, MSS, spread, liquidity distances computed once).
        # Informational for the champion path; consumed by the policy shadow / cutover guard below.
        feature_snapshot = build_shared_feature_snapshot(shared)

        # 2. Run ALL 32 existing specialized agents + Supervisor on the SAME shared snapshot
        agent_res = run_unified_agents(shared, daily_losses_today=daily_losses_today)
        if lir_active():
            # /lir: the news check is removed from the reconciled agent output (spread/feed stay).
            agent_res = lir_filter_agent_blocks(agent_res)

        # 3. Assemble Unified Gate Matrix (U01..U33 — mapped cleanly from all 32 old + 30 zf_v6 + runtime!)
        gates: dict[str, dict] = {}
        blocking: list[str] = []

        def gate(key: str, status: str, detail: str, *, hard: bool = True, allow_na: bool = False) -> None:
            gates[key] = {"status": status, "detail": detail, "hard": hard}
            ok = (status in (PASS, NOT_APPLICABLE)) if allow_na else (status == PASS)
            if hard and not ok:
                blocking.append(f"{key}={status}: {detail}")

        valid_until_ms = ident.get("valid_until_ms")
        past_due = valid_until_ms is not None and now_ms > valid_until_ms
        # /lir & /mes: setups never time out. A zone dies ONLY by invalidation, SL/TP,
        # NEEDS_REANALYSIS or supersession by the user's next analysis of the same symbol.
        # /vjeter keeps the strict valid_until expiry exactly as before.
        expired = past_due and not lir_active()
        sess = shared["session"]
        inv_res = shared["invalidation"]
        ilos_res = shared["ilos"]
        trap_res = shared["trap"]
        col_res = shared["collection"]
        ifvg_res = shared["ifvg"]
        pda_res = shared["pda"]
        model_res = shared["model"]
        risk_res = shared["risk"]
        filt = shared["model_filters"]

        gate("U01_CONTRACT_AND_REGISTRY_VALID", PASS, f"{STRATEGY_VERSION} / v{CONTRACT_VERSION} / {POLICY_VERSION}")
        gate("U02_SINGLE_PRIMARY_MODEL",
             PASS if model_res.get("support_status") == "IMPLEMENTED" else UNSUPPORTED,
             f"model #{model_res['model_id']} {model_res['model_name']} ({model_res.get('support_status', 'UNKNOWN')})")
        gate("U03_SETUP_NOT_EXPIRED", FAIL if expired else PASS,
             f"expired at {ident['valid_until']}" if expired
             else ("LIR: pa skadencë — zona jeton deri në zëvendësim ose invalidim" if past_due
                   else "within valid_until"))
        gate("U04_BROKER_CONNECTED", PASS if connected else FAIL, "connected" if connected else "disconnected")
        gate("U05_FEED_AND_DATA_HEALTH", PASS if shared["feed_reliable"] else FAIL,
             "feed reliable" if shared["feed_reliable"] else ", ".join(shared["feed_issues"]))

        # News & spread safety gate (missing/stale news != PASS; missing spread baseline != NORMAL)
        # /lir: the news check is removed — only the spread and feed blocks remain hard.
        lir_on = lir_active()
        hard_safety_issues = list(agent_res["safety_blocks"])
        if lir_on:
            hard_safety_issues = [
                b for b in hard_safety_issues
                if not str(b).startswith(("HIGH_IMPACT_NEWS", "NEWS_"))
            ]
        if self.config.require_news_calendar and "NEWS_CALENDAR_UNAVAILABLE" in agent_res["missing_required"]:
            hard_safety_issues.append("NEWS_CALENDAR_UNAVAILABLE (missing calendar != proof of no news)")
        if self.config.require_spread_baseline and "SPREAD_BASELINE_PENDING" in agent_res["missing_required"]:
            hard_safety_issues.append("SPREAD_BASELINE_PENDING (missing baseline != proof spread is normal)")
        if lir_on:
            hard_safety_issues = [
                b for b in hard_safety_issues if not str(b).startswith("NEWS_CALENDAR_UNAVAILABLE")
            ]
        if tick is not None and not risk_res.get("spread_ok", False):
            hard_safety_issues.append(f"SPREAD_LIMIT_EXCEEDED({risk_res.get('spread')})")
        gate("U06_HARD_SAFETY_BLOCKS", FAIL if hard_safety_issues else PASS,
             "; ".join(hard_safety_issues) if hard_safety_issues else "news/spread/feed/safety clear")

        # Permanent invalidation & same-timestamp race
        conf_ts_ms = shared["confirmation_ts_ms"]
        same_ts_race = (
            inv_res["invalidated"]
            and conf_ts_ms is not None
            and inv_res["invalidation_ts_ms"] is not None
            and inv_res["invalidation_ts_ms"] <= conf_ts_ms
        )
        gate("U07_PERMANENT_INVALIDATION",
             FAIL if (inv_res["invalidated"] or same_ts_race) else inv_res["status"],
             inv_res["reason"] + (" [same-ts race]" if same_ts_race else ""))

        if lir_on:
            gate("U08_SESSION_KILL_ZONE", PASS, "LIR: clock/session/NY lunch/weekend removed")
        else:
            gate("U08_SESSION_KILL_ZONE",
                 PASS if (shared["kz_ok"] and not sess.is_ny_lunch and not sess.is_weekend_closed) else FAIL,
                 f"NY={sess.ny_time}, lunch={sess.is_ny_lunch}, closed={sess.is_weekend_closed}, active={list(sess.active_kill_zones)}")
        gate("U09_ILOS_THESIS_AND_OBJECTIVE", ilos_res["status"], ilos_res["reason"])
        gate("U10_TRAP_CYCLE_COMPLETE", trap_res["status"], f"{trap_res['phase']}: {trap_res['reason']}")
        gate("U11_COLLECTION_SWEEP", col_res["sweep"]["status"], col_res["sweep"]["detail"])
        sd_st = col_res["sweep"]["shadow_delta"]["status"]
        gate("U12_SHADOW_DELTA_CHECK", sd_st, col_res["sweep"]["shadow_delta"]["detail"], allow_na=True)
        gate("U13_COLLECTION_DISPLACEMENT_FVG", col_res["displacement"]["status"], col_res["displacement"]["detail"])
        gate("U14_COLLECTION_MSS", col_res["structure_shift"]["status"], col_res["structure_shift"]["detail"])

        # Model #15 (LRLR) & #16 (High Resistance) filter roles
        gate("U15_COLLECTION_GRADE", col_res["status"], f"Grade {col_res['grade']} ({col_res['steps_met']}/3): {col_res['reason']}")
        gate("U16_OPPOSING_FVG_IFVG", ifvg_res["status"], ifvg_res["reason"], allow_na=True)
        gate("U17_MANIPULATION_TRAPS",
             FAIL if (ifvg_res["type4_trap_detected"] or filt["model_16_high_resistance"]["high_resistance_detected"]) else (
                 PENDING if (trap_res["lure_bar_ids"] and not col_res["structure_shift"]["confirmed"]) else PASS
             ),
             f"type4={ifvg_res['type4_trap_detected']}, lures={trap_res['lure_bar_ids']}, "
             f"hrc={filt['model_16_high_resistance']['detail']}")
        if lir_on and pda_res["status"] == FAIL and pda_res.get("zone_consumed"):
            # /lir: the touch limit and "PDA zone consumed" are removed — the zone stays valid.
            gate("U18_PDA_AND_ZONE_VALID", PASS,
                 f"LIR: touch limit removed ({pda_res.get('touches')} touches); zone stays valid")
        else:
            gate("U18_PDA_AND_ZONE_VALID", pda_res["status"], pda_res["reason"])

        fc_eff = agent_res["reconciled"]["falseConfirm"]["effective_status"]
        gate("U19_FALSE_CONFIRM_PROOF", FAIL if fc_eff == "BLOCK" else PASS,
             agent_res["reconciled"]["falseConfirm"]["note"])
        gate("U20_QC_AND_SUPERVISOR_OK",
             FAIL if (agent_res["supervisor_stuck"] or agent_res["reconciled"]["qc"]["effective_status"] == "BLOCK") else PASS,
             f"stuck={agent_res['supervisor_stuck']}, qc={agent_res['reconciled']['qc']['effective_status']}")
        if lir_on:
            # /lir: RR minimums and SL limits are removed — only the spread stays (point 3).
            # Same function the riskReward agent uses (lir_rr_gate), so they always agree.
            st_rr, det_rr = lir_rr_gate(risk_res, tick)
            gate("U21_SL_AND_LIVE_RR", st_rr, det_rr)
        else:
            gate("U21_SL_AND_LIVE_RR", risk_res["status"], risk_res["reason"])

        # Contract AST gates
        macro_facts = {
            "active_macro_any": {"value": bool(sess.active_macros), "timestamp_ms": now_ms},
            "active_silver_bullet_any": {"value": bool(sess.active_silver_bullets), "timestamp_ms": now_ms},
            "active_kill_zone_any": {"value": bool(sess.active_kill_zones), "timestamp_ms": now_ms},
            "is_late_ny": {"value": sess.is_late_ny, "timestamp_ms": now_ms},
            "collection_grade": {"value": col_res["grade"], "timestamp_ms": col_res["collection_ts_ms"]},
            "collection_authorized": {"value": col_res["authorized"], "timestamp_ms": col_res["collection_ts_ms"]},
            "trap_complete": {"value": trap_res["phase"] == "COMPLETE", "timestamp_ms": trap_res["completion_ts_ms"]},
            "opposing_fvg_cleared": {"value": ifvg_res["status"] in (PASS, NOT_APPLICABLE), "timestamp_ms": ifvg_res["inversion_ts_ms"]},
            "zone_touched": {"value": shared["zone_touched"], "timestamp_ms": pda_res["first_touch_ms"]},
            "setup_valid_facts_ready": {"value": pda_res["status"] == PASS and ilos_res["status"] == PASS, "timestamp_ms": now_ms},
            **shared["external_facts"],
        }
        fg = shared["effective_contract"]["final_gates"]
        m_ast = evaluate_condition(fg["macro_conditions"], macro_facts)
        r_ast = evaluate_condition(fg["re_evaluation_conditions"], macro_facts)
        md_ast = evaluate_condition(fg["mandatory_gates"], macro_facts)
        fb_ast = evaluate_condition(fg["forbidden_conditions"], macro_facts)
        fb_st = FAIL if fb_ast.is_pass() else (PASS if fb_ast.status in (FAIL, NOT_APPLICABLE) else fb_ast.status)
        ast_statuses = (m_ast.status, r_ast.status, md_ast.status, fb_st)
        ast_ok = all(s in (PASS, NOT_APPLICABLE) for s in ast_statuses)
        gate("U22_CONTRACT_AST_GATES",
             CONFLICT_UNRESOLVED if CONFLICT_UNRESOLVED in ast_statuses else (PASS if ast_ok else (FAIL if FAIL in ast_statuses else PENDING)),
             _u22_detail(m_ast, r_ast, md_ast, fb_ast, fb_st))

        gate("U23_MODEL_TRIGGER_AND_PRICE", model_res["status"], model_res["reason"])

        # Advisory & model-conditional context (NEVER block unless explicitly required!)
        for gkey, akey in (
            ("U24_MODEL_LTF_CONTEXT", "ltf"),
            ("U25_MOMENTUM_CONTEXT", "momentum"),
            ("U26_INSTITUTION_FOOTPRINT", "institution"),
            ("U27_MAGNETS_HYBRID_CONTEXT", "magnets"),
            ("U28_HTF_LIVE_CONTEXT", "htf"),
            ("U29_ADVISORY_HISTORIAN", "historian"),
        ):
            if gkey == "U28_HTF_LIVE_CONTEXT" and lir_on:
                gate(gkey, PASS, "LIR: direction/trend/HTF removed (Gemini's own)", hard=False)
                continue
            rec_a = agent_res["reconciled"][akey]
            is_hard = rec_a["effective_status"] == "FAIL"
            gate(gkey, rec_a["effective_status"], rec_a["note"], hard=is_hard)
        gate("U30_ADVISORY_CONSENSUS_SCORE", "ADVISORY",
             f"diagnostic score={agent_res['advisory_score']} (cannot bypass or delay mandatory gates)", hard=False)

        # U31: Daily loss cooldown (separate server-configurable risk-policy decision!)
        cd_hit = self.config.daily_loss_cooldown_enabled and daily_losses_today >= self.config.daily_loss_cooldown_after
        gate("U31_DAILY_LOSS_COOLDOWN_POLICY", FAIL if cd_hit else PASS,
             f"daily_losses={daily_losses_today}/{self.config.daily_loss_cooldown_after} "
             f"(enabled={self.config.daily_loss_cooldown_enabled})")

        # Model #15 LRLR check as hard confirmation note (sweep already gated in U11)
        gate("U31B_LRLR_FILTER_MODEL_15", filt["model_15_lrlr"]["status"], filt["model_15_lrlr"]["detail"])

        # Separate setup_valid / confirmation_complete / execution_valid
        setup_valid = (
            not expired
            and not inv_res["invalidated"]
            and ilos_res["status"] == PASS
            and pda_res["status"] == PASS
        )
        confirm_keys = (
            "U10_TRAP_CYCLE_COMPLETE", "U11_COLLECTION_SWEEP", "U12_SHADOW_DELTA_CHECK",
            "U13_COLLECTION_DISPLACEMENT_FVG", "U14_COLLECTION_MSS", "U15_COLLECTION_GRADE",
            "U16_OPPOSING_FVG_IFVG", "U17_MANIPULATION_TRAPS", "U22_CONTRACT_AST_GATES",
        )
        pre_confirm_ok = all(gates[k]["status"] in (PASS, NOT_APPLICABLE) for k in confirm_keys)
        confirmation_complete = setup_valid and pre_confirm_ok and (conf_ts_ms is not None) and bool(model_res.get("model_trigger_verified"))

        live_conviction = _compute_live_conviction(
            ident["original_conviction"], col_res["grade"], contract["pda_context"]["pda_rank"],
            shared["live_htf"]["live_htf_aligned"], confirmation_complete,
        )
        conv_ok = live_conviction in fg["conviction_required"]
        grade_ok = col_res["grade"] in fg["collection_grade_required"]
        gate("U31C_CONVICTION_AUTHORIZED",
             PASS if (conv_ok and grade_ok) else (PENDING if not confirmation_complete else FAIL),
             f"Grade={col_res['grade']} (req {fg['collection_grade_required']}), "
             f"Conviction={live_conviction} (req {fg['conviction_required']})")

        # Record technical_confirmation_ts_ms strictly when confirmation first completes
        if confirmation_complete and state.get("technical_confirmation_ts_ms") is None:
            state["technical_confirmation_ts_ms"] = conf_ts_ms
        eff_conf_ts = state.get("technical_confirmation_ts_ms") or conf_ts_ms

        # Freshness & dedup check (re-armed aborted candidates use distinct :aN attempt suffix so they do NOT collide with genuinely delivered alerts!)
        wb = col_res["structure_shift"].get("winning_break")
        exec_event_key = wb["break_candle_id"] if wb else f"CONF:{eff_conf_ts}"
        rearm_n = len(state.get("aborted_dispatches") or [])
        base_dedup_key = f"{setup_id}:v{setup_version}:{exec_event_key}"
        dedup_key = base_dedup_key if rearm_n == 0 else f"{base_dedup_key}:a{rearm_n}"
        is_dup = (not for_dispatch_revalidation) and bool(state.get("alerted_dedup_key") in (base_dedup_key, dedup_key) and state.get("alerted_dedup_key") is not None)
        gate("U32_OUTBOX_DEDUP_FRESHNESS", FAIL if is_dup else PASS,
             "duplicate signal suppressed" if is_dup else f"fresh dedup_key={dedup_key}")

        execution_valid = (
            shared["feed_reliable"]
            and not inv_res["invalidated"]
            and not same_ts_race
            and model_res.get("execution_price_valid", False)
            and risk_res["status"] == PASS
            and conv_ok
            and grade_ok
            and not hard_safety_issues
            and not cd_hit
            and not is_dup
            and (eff_conf_ts is not None and shared["quote_ts_ms"] is not None and shared["quote_ts_ms"] >= eff_conf_ts)
        )

        # Preliminary decision before FinalInspector veto
        candidate_enter = (not blocking) and setup_valid and confirmation_complete and execution_valid
        tg_text: str | None = None
        first_eligible_ts: int | None = None
        if candidate_enter and tick is not None:
            first_eligible_ts = state.get("first_eligible_event_ts_ms") or shared["quote_ts_ms"]
            tg_text = format_unified_telegram_ticket(
                contract=contract, shared=shared, conviction=live_conviction,
                confirmation_ts_ms=eff_conf_ts, quote_ts_ms=shared["quote_ts_ms"],
            )

        # 4. Single FinalInspector veto
        inspector_res = unified_inspector(
            contract=contract, shared=shared, agent_res=agent_res,
            decision="ENTER NOW" if candidate_enter else "WAIT",
            telegram_text=tg_text,
            confirmation_ts_ms=eff_conf_ts,
            quote_ts_ms=shared["quote_ts_ms"],
            is_duplicate=is_dup,
            config=self.config,
        )
        gate("U33_FINAL_INSPECTOR", PASS if inspector_res["approved"] else FAIL,
             "approved" if inspector_res["approved"] else "; ".join(inspector_res["defects"]))

        # Final authoritative decision
        enter_now = candidate_enter and inspector_res["approved"]
        if inv_res["invalidated"]:
            decision, eng_status, zf_st = "INVALIDATED", "INVALIDATED", "DENIED"
            row["permanent_invalidation"] = 1
            row["invalidation_reason"] = inv_res["reason"]
            row["invalidation_ts_ms"] = inv_res["invalidation_ts_ms"]
        elif expired:
            decision, eng_status, zf_st = "EXPIRED", "EXPIRED", "DENIED"
        elif ilos_res["needs_reanalysis"] or pda_res["needs_reanalysis"]:
            decision, eng_status, zf_st = "NEEDS_NEW_ANALYSIS", "NEEDS_REANALYSIS", "DENIED"
            row["needs_reanalysis_reason"] = ilos_res["reason"] if ilos_res["needs_reanalysis"] else pda_res["reason"]
        elif (model_res.get("missed_entry")
              and (state.get("technical_confirmation_ts_ms") or state.get("first_eligible_event_ts_ms"))):
            # MISSED_ENTRY requires genuine state-machine evidence that the opportunity was once
            # CONFIRMED (technical_confirmation_ts_ms) or ELIGIBLE (first_eligible_event_ts_ms).
            # Price merely sitting beyond a future LONG/SHORT entry, the chase limit or TP1 while
            # collection/ILOS/trap are pending or feed/news/session block execution is the normal
            # pre-entry state: the setup must stay WATCHING for subsequent evaluations (every gate
            # stays fail-closed and no ENTER NOW is fabricated).
            decision, eng_status, zf_st = "MISSED_ENTRY", "MISSED_ENTRY", "DENIED"
        elif any(g["status"] == CONFLICT_UNRESOLVED for g in gates.values() if g["hard"]):
            decision, eng_status, zf_st = "WAIT", "WATCHING", CONFLICT_UNRESOLVED
        elif any(g["status"] == UNSUPPORTED for g in gates.values() if g["hard"]):
            decision, eng_status, zf_st = "WAIT", "WATCHING", UNSUPPORTED
        elif enter_now:
            decision, eng_status, zf_st = "ENTER NOW", "EXECUTABLE_ALERTED", PASS
        elif confirmation_complete:
            decision, eng_status, zf_st = "WAIT", "CONFIRMED_AWAITING_ENTRY", PENDING
        else:
            decision, eng_status, zf_st = "WAIT", "WATCHING", PENDING

        # These are the existing final invariants, computed once for both the normal path and
        # the consolidated WAIT->ENTER NOW promotion.  They are evidence, not a new strategy gate.
        final_invariants_valid = (
            not inv_res["invalidated"]
            and not expired
            and not ilos_res["needs_reanalysis"]
            and not pda_res["needs_reanalysis"]
            and not model_res.get("missed_entry")
            and bool(shared["feed_reliable"])
            and not hard_safety_issues
            and risk_res["status"] == PASS
            and model_res["status"] == PASS
            and not is_dup
            and not agent_res.get("supervisor_stuck")
            and bool(setup_valid)
            and bool(confirmation_complete)
            and bool(execution_valid)
            and tick is not None
            and shared.get("quote_ts_ms") is not None
        )

        # 5. Agent Policy Consolidation (separate PR, single flag ZF_V6_AGENT_POLICY):
        #    - legacy       : champion decision only (unchanged default);
        #    - shadow       : champion decides; proposed consolidated verdict is recorded in
        #                     zf_agent_policy_shadow (zero Telegram sends, zero outbox writes);
        #    - consolidated : proposed verdict applies, but only ever equal or stricter than the
        #                     champion (unexplained difference => WAIT, fail closed).
        policy_mode = getattr(self.config, "agent_policy", LEGACY_VALUE)
        policy_shadow = None
        policy_promotion = None
        if policy_mode in (SHADOW_VALUE, CONSOLIDATED_VALUE):
            legacy_decision = decision
            legacy_eng_status = eng_status
            try:
                policy_shadow = evaluate_shadow(
                    shared, agent_res, legacy_decision, legacy_engine_status=legacy_eng_status,
                    feature_snapshot=feature_snapshot,
                )
                if policy_mode == SHADOW_VALUE:
                    # shadow: consolidated only observes/records; champion decision/outbox unchanged.
                    pass
                elif policy_mode == CONSOLIDATED_VALUE:
                    # consolidated: the REAL consolidated evaluation is an input to the decision.
                    # This module stays the single final decision + emission authority.
                    guarded = consolidated_decision_or_fail_closed(legacy_decision, policy_shadow)
                    if guarded != legacy_decision:
                        decision, eng_status, zf_st = "WAIT", "WATCHING", PENDING
                        enter_now = False
                    elif legacy_decision == "WAIT":
                        # WAIT -> ENTER NOW only when the legacy WAIT is caused solely by legacy
                        # agent-policy gates that the consolidated policy explicitly replaces AND
                        # the consolidated verdict is a full 28/28 PASS. Strategy/data/risk/news/
                        # spread/feed/invalidation/contract/freshness/final-invariant failures
                        # are never replaceable (see UPGRADEABLE_POLICY_WAIT_GATES).
                        blockers = _consolidated_wait_promotion_reasons(
                            legacy_decision=legacy_decision,
                            legacy_eng_status=legacy_eng_status,
                            gates=gates,
                            blocking=blocking,
                            shadow=policy_shadow,
                            setup_valid=bool(setup_valid),
                            confirmation_complete=bool(confirmation_complete),
                            execution_valid=bool(execution_valid),
                            is_duplicate=bool(is_dup),
                            tick_present=tick is not None,
                            final_invariants_valid=bool(final_invariants_valid),
                        )
                        if not blockers:
                            # Rebuild the ticket and re-run the single FinalInspector exactly as
                            # the legacy ENTER NOW path does; only this module may authorize it.
                            candidate_tg = format_unified_telegram_ticket(
                                contract=contract, shared=shared, conviction=live_conviction,
                                confirmation_ts_ms=eff_conf_ts, quote_ts_ms=shared["quote_ts_ms"],
                            )
                            insp = unified_inspector(
                                contract=contract, shared=shared, agent_res=agent_res,
                                decision="ENTER NOW", telegram_text=candidate_tg,
                                confirmation_ts_ms=eff_conf_ts, quote_ts_ms=shared["quote_ts_ms"],
                                is_duplicate=is_dup, config=self.config,
                            )
                            inspector_res = insp
                            if insp["approved"]:
                                overridden = [
                                    b for b in blocking
                                    if str(b).split("=", 1)[0] in UPGRADEABLE_POLICY_WAIT_GATES
                                ]
                                blocking[:] = [
                                    b for b in blocking
                                    if str(b).split("=", 1)[0] not in UPGRADEABLE_POLICY_WAIT_GATES
                                ]
                                gates["U33_FINAL_INSPECTOR"] = {
                                    "status": PASS, "detail": "approved", "hard": True,
                                }
                                tg_text = candidate_tg
                                first_eligible_ts = (state.get("first_eligible_event_ts_ms")
                                                     or shared["quote_ts_ms"])
                                decision, eng_status, zf_st = "ENTER NOW", "EXECUTABLE_ALERTED", PASS
                                enter_now = True
                                ce_promo = policy_shadow["consolidated_evaluation"]
                                policy_promotion = {
                                    "from": legacy_decision, "to": "ENTER NOW",
                                    "overridden_blocking": overridden,
                                    "consolidated_decision": ce_promo.get("decision"),
                                    "required_gates_total": ce_promo.get("required_gates_total"),
                                    "required_gates_passed": ce_promo.get("required_gates_passed"),
                                    "inspector_approved": True,
                                }
                            else:
                                gates["U33_FINAL_INSPECTOR"] = {
                                    "status": FAIL, "detail": "; ".join(insp["defects"]), "hard": True,
                                }
                                blocking[:] = [
                                    b for b in blocking
                                    if str(b).split("=", 1)[0] != "U33_FINAL_INSPECTOR"
                                ]
                                blocking.append("U33_FINAL_INSPECTOR=FAIL: " + "; ".join(insp["defects"]))
                                decision, eng_status, zf_st = "WAIT", "WATCHING", PENDING
                                enter_now = False
                if persist:
                    proposed_decision = str(
                        (policy_promotion or {}).get("to")
                        or policy_shadow.get("proposed_decision") or ""
                    )
                    shadow_sig = agent_policy_shadow_decision_signature(
                        decision=decision, engine_status=eng_status, zero_float_status=zf_st,
                        legacy_decision=legacy_decision, legacy_engine_status=legacy_eng_status,
                        proposed_decision=proposed_decision, policy_mode=policy_mode,
                        blocking_reasons=list(blocking),
                        policy_reasons=list(policy_shadow.get("reasons") or []),
                        promotion=policy_promotion,
                        consolidated_evaluation=policy_shadow.get("consolidated_evaluation"),
                    )
                    if should_record_agent_policy_shadow(state, shadow_sig, now_ms):
                        record_policy_shadow(
                            self.db, contract=contract, shared=shared, agent_res=agent_res,
                            decision=legacy_decision, engine_status=legacy_eng_status, now_ms=now_ms,
                            feature_snapshot=feature_snapshot, policy_mode=policy_mode,
                            promotion=policy_promotion,
                        )
                        state[AGENT_POLICY_SHADOW_STATE_KEY_SIG] = shadow_sig
                        state[AGENT_POLICY_SHADOW_STATE_KEY_TS] = now_ms
                        state[AGENT_POLICY_SHADOW_STATE_KEY_WRITES] = int(
                            state.get(AGENT_POLICY_SHADOW_STATE_KEY_WRITES) or 0
                        ) + 1
            except Exception:
                # Diagnostics must never break evaluation. In `consolidated` mode an exception is
                # fail-closed: never emit on an incomplete consolidated authorization.
                if policy_mode == CONSOLIDATED_VALUE:
                    decision, eng_status, zf_st = "WAIT", "WATCHING", PENDING
                    enter_now = False
                    policy_promotion = None
                import logging as _logging
                _logging.getLogger("prices").exception("agent policy shadow failed")
            if policy_shadow is not None:
                policy_shadow["consolidated_promotion"] = policy_promotion

        # Consolidated emission has an explicit, independently checkable proof contract.  A
        # missing/failed proof revokes the candidate before any outbox or signal write.
        emission_provenance: dict | None = None
        if policy_mode == CONSOLIDATED_VALUE:
            if enter_now and tick is not None and tg_text is not None:
                emission_provenance = build_consolidated_provenance(
                    setup_id=setup_id, setup_version=setup_version, symbol=symbol, dedup_key=dedup_key,
                    execution_event_key=exec_event_key, rearm_attempt=rearm_n,
                    snapshot_id=shared.get("snapshot_id"), event_id=shared.get("event_id"),
                    side=side, mode=self.config.mode, telegram_text=tg_text,
                    quote_ts_ms=shared.get("quote_ts_ms"), confirmation_ts_ms=eff_conf_ts or now_ms,
                    executable_price=risk_res.get("executable_price"), bid=tick.bid, ask=tick.ask,
                    consolidated_evaluation=(policy_shadow or {}).get("consolidated_evaluation") or {},
                    inspector_result=inspector_res, final_invariants_valid=final_invariants_valid,
                    already_alerted=is_dup, now_ms=now_ms,
                )
                proof_ok, proof_reason = validate_consolidated_provenance(
                    emission_provenance, setup_id=setup_id, setup_version=setup_version, dedup_key=dedup_key,
                    symbol=symbol, side=side, mode=self.config.mode, telegram_text=tg_text,
                )
                if not proof_ok:
                    decision, eng_status, zf_st = "WAIT", "WATCHING", PENDING
                    enter_now = False
                    tg_text = None
                    blocking.append(f"CONSOLIDATED_PROVENANCE=FAIL: {proof_reason}")
            # Directly constructed configs do not pass through load_config's normalization.
            # Never turn an invalid consolidated 'live' config into a pending outbox row.
            if (self.config.mode == "live" and self.config.live_enter_now_enabled
                    and self.config.operating_mode != "UNIFIED_LIVE"):
                decision, eng_status, zf_st = "WAIT", "WATCHING", PENDING
                enter_now = False
                tg_text = None
                blocking.append("CONSOLIDATED_LIVE_CONFIG=FAIL: OPERATING_MODE must be UNIFIED_LIVE")

        outbox_item: dict | None = None
        should_enqueue = False
        should_emit_live = False
        if enter_now and tick is not None and tg_text is not None:
            vr = model_res["valid_entry_range"]
            outbox_state = "PENDING" if (self.config.mode == "live" and self.config.live_enter_now_enabled) else "SUPPRESSED_PAPER"
            # Track first-eligible audit details immutably across the lifecycle
            if state.get("first_eligible_event_id") is None:
                state["first_eligible_event_id"] = shared["event_id"]
                state["first_eligible_quote"] = risk_res["executable_price"]
                state["first_eligible_timestamp"] = first_eligible_ts or now_ms
            if state.get("technical_confirmation_event_id") is None and confirmation_complete:
                state["technical_confirmation_event_id"] = shared["event_id"]
                state["technical_confirmation_available_at_ms"] = eff_conf_ts or now_ms
            outbox_item = {
                "outbox_id": f"OBX:{dedup_key}",
                "dedup_key": dedup_key,
                "setup_id": setup_id,
                "setup_version": setup_version,
                "symbol": symbol,
                "side": side,
                "mode": self.config.mode,
                "state": outbox_state,
                "attempts": 0,
                "telegram_text": tg_text,
                "valid_entry_low": vr["low"],
                "valid_entry_high": vr["high"],
                "candidate_exec_price": risk_res["executable_price"],
                "quote_side": risk_res["quote_side"],
                "confirmation_ts_ms": eff_conf_ts or now_ms,
                "first_eligible_event_ts_ms": state.get("first_eligible_timestamp") or first_eligible_ts or now_ms,
                "dispatch_ts_ms": None,
                "last_error": None,
                "created_at_ms": now_ms,
                "updated_at_ms": now_ms,
            }
            # Keep the legacy ledger write byte-for-byte compatible; consolidated mode uses
            # the atomic three-write method below and cannot fall back to a partial emission.
            # zf_signals also uniquely constrains (setup, version, execution_event_key), so a
            # consolidated re-arm needs the same :aN attempt suffix as its outbox dedup key.
            # trigger_summary/evidence retain the original break and market event identities.
            signal_execution_event_key = (
                f"{exec_event_key}:a{rearm_n}"
                if policy_mode == CONSOLIDATED_VALUE and rearm_n else exec_event_key
            )
            signal_record = {
                "dedup_key": dedup_key, "setup_id": setup_id, "setup_version": setup_version,
                "execution_event_key": signal_execution_event_key, "symbol": symbol, "side": side,
                "mode": self.config.mode, "executable_price": risk_res["executable_price"],
                "quote_side": risk_res["quote_side"], "sl": risk_res["sl"], "tp1": risk_res["tp1"],
                "tp2": risk_res.get("tp2"), "tp3": risk_res.get("tp3"),
                "live_rr": risk_res["live_rr_target"] or risk_res["live_rr_tp1"],
                "spread": risk_res["spread"], "primary_model_id": model_res["model_id"],
                "primary_model_name": model_res["model_name"],
                "execution_method": model_res["execution_method"],
                "trigger_summary": exec_event_key, "collection_grade": col_res["grade"],
                "conviction": live_conviction, "confirmation_ts_ms": eff_conf_ts or now_ms,
                "signal_ts_ms": now_ms, "telegram_text": tg_text, "delivered_at_ms": None,
                "evidence_json": json.dumps({
                    "paper_only_assumptions": shared["paper_assumptions"],
                    "valid_entry_range": vr, "quote_ts_ms": shared["quote_ts_ms"],
                    "event_id": shared["event_id"], "snapshot_id": shared["snapshot_id"],
                    "first_eligible_event_id": state.get("first_eligible_event_id"),
                    "first_eligible_quote": state.get("first_eligible_quote"),
                    "first_eligible_timestamp": state.get("first_eligible_timestamp"),
                }, default=str),
                "shadow_legacy_comparison_json": None, "created_at_ms": now_ms,
            }
            if persist:
                if policy_mode == CONSOLIDATED_VALUE:
                    if emission_provenance is None:
                        raise RuntimeError("consolidated emission missing UnifiedAuthority provenance")
                    enq = self.db.enqueue_consolidated_emission(
                        outbox_item, signal_record, authorization_row(emission_provenance, now_ms=now_ms),
                    )
                else:
                    enq = self.db.enqueue_outbox(outbox_item)
                should_enqueue = enq
                should_emit_live = bool(enq and outbox_state == "PENDING")
                if enq:
                    state["first_eligible_event_ts_ms"] = first_eligible_ts
                    state["alerted_dedup_key"] = dedup_key
                    if policy_mode != CONSOLIDATED_VALUE:
                        # Also insert into zf_signals ledger for full backward compatibility.
                        self.db.insert_signal(signal_record)
            else:
                should_enqueue = True
                should_emit_live = (outbox_state == "PENDING")

        # Unified-owned lifecycle notifications (Task 21): at most ONE per evaluation from the
        # genuinely observed transition, with the required coalescing priority
        # (ENTER NOW > MISSED ENTRY > INVALIDATED/EXPIRED > TECHNICALLY CONFIRMED > ZONE TOUCHED).
        # ENTER NOW is never a notification here (the ticket + outbox item is that event; in
        # UNIFIED_SHADOW/paper it stays suppressed and is NOT replaced by a legacy ENTER NOW).
        # Informational only: never sets setup_valid/confirmation_complete/execution_valid and
        # never creates entry/dispatch evidence.
        zone_touched_now = bool(shared["zone_touched"])
        tech_conf_now_set = state.get("technical_confirmation_ts_ms") is not None
        notif_kind = ln.select_lifecycle_notification(
            enter_now=enter_now,
            eng_status=eng_status,
            prev_engine_status=prev_engine_status,
            confirmation_complete=confirmation_complete,
            tech_conf_now_set=tech_conf_now_set,
            zone_touched_now=zone_touched_now,
            prev_zone_obs=prev_zone_obs,
            new_contract=new_contract,
        )
        if persist:
            # Persist the zone-touch observation marker so a genuine False -> True interaction
            # is observed (and never backfilled for old setups that were already in the zone).
            state["zone_touch_last_observed"] = zone_touched_now
            if notif_kind is not None:
                try:
                    blocker = None
                    if notif_kind == ln.KIND_TECHNICALLY_CONFIRMED and blocking:
                        blocker = blocking[0][:200]
                    notif_reason = None
                    if notif_kind == ln.KIND_MISSED_ENTRY:
                        notif_reason = model_res.get("reason")
                    elif notif_kind == ln.KIND_INVALIDATED:
                        notif_reason = inv_res.get("reason") or row.get("invalidation_reason")
                    elif notif_kind == ln.KIND_NEEDS_REANALYSIS:
                        notif_reason = row.get("needs_reanalysis_reason")
                    ln.maybe_enqueue_lifecycle_notification(
                        self.db, contract, notif_kind, now_ms,
                        reason=notif_reason, blocker=blocker,
                        event_identity=(state.get("technical_confirmation_ts_ms")
                                        if notif_kind == ln.KIND_TECHNICALLY_CONFIRMED else None),
                        confirmation_ts_ms=state.get("technical_confirmation_ts_ms"),
                        mode=self.config.mode,
                    )
                except Exception:
                    pass  # informational notification; never breaks evaluation/gates

        trace_event = {
            "ts_ms": now_ms,
            "processing_ts_ms": shared["processing_ts_ms"],
            "event_id": shared["event_id"],
            "snapshot_id": shared["snapshot_id"],
            "quote_ts_ms": shared["quote_ts_ms"],
            "bid": str(tick.bid) if tick else None,
            "ask": str(tick.ask) if tick else None,
            "quote_validity": tick.quote_validity if tick else "MISSING",
            "decision": decision,
            "engine_status": eng_status,
            "setup_valid": setup_valid,
            "confirmation_complete": confirmation_complete,
            "execution_valid": execution_valid,
            "trap_phase": trap_res["phase"],
            "collection_grade": col_res["grade"],
            "collection_steps": col_res["steps_met"],
            "conviction": live_conviction,
            "technical_confirmation_event_id": state.get("technical_confirmation_event_id"),
            "technical_confirmation_available_at_ms": state.get("technical_confirmation_available_at_ms"),
            "first_eligible_event_id": state.get("first_eligible_event_id"),
            "first_eligible_quote": state.get("first_eligible_quote"),
            "first_eligible_timestamp": state.get("first_eligible_timestamp"),
            "blocking_reasons": blocking[:8],
            "paper_only_assumptions": shared["paper_assumptions"],
        }

        state["gate_matrix"] = gates
        state["blocking_reasons"] = blocking
        state["last_trap_phase"] = trap_res["phase"]

        if persist:
            row["engine_status"] = eng_status
            row["setup_valid"] = int(setup_valid)
            row["confirmation_complete"] = int(confirmation_complete)
            row["execution_valid"] = int(execution_valid)
            row["zero_float_status"] = zf_st
            row["objective_status"] = ilos_res["objective_status"]
            row["last_tick_ms"] = tick.timestamp_ms if (tick and tick.timestamp_ms is not None and shared["feed_reliable"]) else row["last_tick_ms"]
            row["last_tick_seq"] = tick.sequence if (tick and tick.sequence and shared["feed_reliable"]) else row["last_tick_seq"]
            row["last_closed_bar_ms_json"] = json.dumps({tf: bs[-1].close_ms for tf, bs in shared["bars_by_tf"].items() if bs}, sort_keys=True)
            # Task 23: bound the agent-report snapshot producer (the measured unbounded storage
            # cause). The bookkeeping below lives in the EXISTING state_json - no schema change.
            report_sig = agent_report_decision_signature(state, eng_status, setup_valid,
                                                        confirmation_complete, execution_valid, zf_st)
            if should_record_agent_report(state, report_sig, now_ms):
                self.db.record_agent_reports(setup_id, setup_version, now_ms, POLICY_VERSION,
                                             agent_res["reconciled"], now_ms)
                state["agent_report_sig"] = report_sig
                state["agent_report_ts_ms"] = now_ms
                state["agent_report_count"] = int(state.get("agent_report_count") or 0) + 1
            row["state_json"] = json.dumps(state, ensure_ascii=False, sort_keys=True)
            row["updated_at_ms"] = now_ms
            self.db.upsert_setup(row)

        evidence = {
            "policy_version": POLICY_VERSION,
            "paper_only_assumptions": shared["paper_assumptions"],
            "live_htf": shared["live_htf"],
            "ilos": ilos_res,
            "trap": trap_res,
            "collection": col_res,
            "ifvg": ifvg_res,
            "pda": pda_res,
            "model": model_res,
            "model_filters": filt,
            "risk": risk_res,
            "invalidation": inv_res,
            "inspector": inspector_res,
            "advisory_score_diagnostic": agent_res["advisory_score"],
            "agent_policy_mode": getattr(self.config, "agent_policy", LEGACY_VALUE),
            "agent_policy_shadow": policy_shadow,
            "total_modules_accounted": agent_res["total_modules_accounted"],
        }
        if policy_mode == CONSOLIDATED_VALUE:
            evidence["emission_provenance"] = emission_provenance

        return UnifiedOutcome(
            setup_id=setup_id,
            setup_version=setup_version,
            symbol=symbol,
            side=side,
            final_decision=decision,
            engine_status=eng_status,
            setup_valid=setup_valid,
            confirmation_complete=confirmation_complete,
            execution_valid=execution_valid,
            zero_float_status=zf_st,
            should_enqueue_outbox=should_enqueue,
            should_emit_live=should_emit_live,
            telegram_text=tg_text,
            outbox_item=outbox_item,
            gate_matrix=gates,
            blocking_reasons=blocking,
            inspector_result=inspector_res,
            agent_summary={
                "total_modules_accounted": agent_res["total_modules_accounted"],
                "reconciled": agent_res["reconciled"],
                "advisory_score": agent_res["advisory_score"],
                "safety_blocks": agent_res["safety_blocks"],
                "missing_required": agent_res["missing_required"],
                "advisory_notes": agent_res["advisory_notes"],
                "supervisor_stuck": agent_res["supervisor_stuck"],
            },
            technical_confirmation_ts_ms=eff_conf_ts,
            first_eligible_event_ts_ms=first_eligible_ts,
            alert_dispatch_ts_ms=state.get("alert_dispatch_ts_ms"),
            paper_only_assumptions=shared["paper_assumptions"],
            evidence=evidence,
            trace_event=trace_event,
        )

    def _terminal(self, setup_id: str, setup_version: int, symbol: str, side: str,
                  decision: str, status: str, reasons: list[str], state: dict) -> UnifiedOutcome:
        return UnifiedOutcome(
            setup_id=setup_id, setup_version=setup_version, symbol=symbol, side=side,
            final_decision=decision, engine_status=status,
            setup_valid=False, confirmation_complete=False, execution_valid=False,
            zero_float_status="DENIED", should_enqueue_outbox=False, should_emit_live=False,
            telegram_text=None, outbox_item=None, gate_matrix=state.get("gate_matrix", {}),
            blocking_reasons=reasons, inspector_result={"approved": False, "defects": reasons, "checked": 0},
            agent_summary={"total_modules_accounted": 33, "terminal": True},
            technical_confirmation_ts_ms=state.get("technical_confirmation_ts_ms"),
            first_eligible_event_ts_ms=state.get("first_eligible_event_ts_ms"),
            alert_dispatch_ts_ms=state.get("alert_dispatch_ts_ms"),
            paper_only_assumptions=[], evidence={}, trace_event={"decision": decision, "reasons": reasons},
        )

    def rearm_after_aborted_dispatch(self, setup_id: str, setup_version: int, reason: str, now_ms: int) -> dict:
        """When a tentative outbox candidate is aborted before delivery:
        - If the setup supports retracement re-arming (allow_retracement_rearm != False),
          transition back to CONFIRMED_AWAITING_ENTRY (NEVER permanently consuming the setup!).
        - If the setup is strictly immediate-entry-only, transition to explicit MISSED_ENTRY
          (NEVER silently converting an immediate-entry model into a retracement setup!).
        Always preserves original first_eligible_* audit fields.
        """
        row = self.db.get_setup(setup_id, setup_version)
        if row is None or row["permanent_invalidation"] or row["engine_status"] in ("INVALIDATED", "CANCELLED", "EXPIRED"):
            return {"action": "NOOP_TERMINAL"}
        contract = json.loads(row["contract_json"])
        state = json.loads(row["state_json"])
        em = contract.get("execution_model", {})
        allow_rearm = bool(em["allow_retracement_rearm"]) if "allow_retracement_rearm" in em else bool(em.get("retracement_required", False))
        state.setdefault("aborted_dispatches", []).append({"ts_ms": now_ms, "reason": reason})
        if allow_rearm:
            row["engine_status"] = "CONFIRMED_AWAITING_ENTRY"
            row["execution_valid"] = 0
            state["alerted_dedup_key"] = None
            action = "REARMED_CONFIRMED_AWAITING_ENTRY"
        else:
            row["engine_status"] = "MISSED_ENTRY"
            row["execution_valid"] = 0
            action = "MARKED_MISSED_ENTRY"
            # Task 21: a genuine MISSED_ENTRY transition (aborted dispatch on a strictly
            # immediate-entry model) notifies exactly once per setup+version, same as the
            # ladder's missed-entry transition. Informational only - never blocks the rearm.
            try:
                ln.maybe_enqueue_lifecycle_notification(
                    self.db, contract, ln.KIND_MISSED_ENTRY, now_ms,
                    reason=f"MISSED_ENTRY: dispatch aborted before delivery ({reason}) (never chase)",
                    mode=getattr(self.config, "mode", "paper"),
                )
            except Exception:
                pass
        row["state_json"] = json.dumps(state, ensure_ascii=False, sort_keys=True)
        row["updated_at_ms"] = now_ms
        self.db.upsert_setup(row)
        return {"action": action, "reason": reason}

    def status_summary(self, symbol: str | None = None) -> dict:
        rows = self.db.list_setups(symbol=symbol)
        items = []
        for r in rows:
            st = json.loads(r["state_json"])
            items.append({
                "setup_id": r["setup_id"],
                "setup_version": r["setup_version"],
                "symbol": r["symbol"],
                "side": r["side"],
                "engine_status": r["engine_status"],
                "setup_valid": bool(r["setup_valid"]),
                "confirmation_complete": bool(r["confirmation_complete"]),
                "execution_valid": bool(r["execution_valid"]),
                "zero_float_status": r["zero_float_status"],
                "permanent_invalidation": bool(r["permanent_invalidation"]),
                "invalidation_reason": r["invalidation_reason"],
                "needs_reanalysis_reason": r["needs_reanalysis_reason"],
                "trap_phase": st.get("last_trap_phase"),
                "technical_confirmation_ts_ms": st.get("technical_confirmation_ts_ms"),
                "first_eligible_event_ts_ms": st.get("first_eligible_event_ts_ms"),
                "alert_dispatch_ts_ms": st.get("alert_dispatch_ts_ms"),
                "blocking_reasons": st.get("blocking_reasons", [])[:10],
                # Read-only conflict diagnostic: FULL entries (gate key + detail incl.
                # the conflict ID) for every gate/blocking entry with status
                # CONFLICT_UNRESOLVED - never truncated by blocking_reasons[:10] above.
                "unresolved_conflicts": unresolved_conflict_entries(st),
            })
        return {
            "strategy_version": STRATEGY_VERSION,
            "contract_version": CONTRACT_VERSION,
            "policy_version": POLICY_VERSION,
            "mode": self.config.mode,
            "live_enter_now_enabled": self.config.live_enter_now_enabled,
            "db_schema_version": self.db.schema_version(),
            "setups": items,
        }
