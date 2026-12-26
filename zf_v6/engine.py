"""Phases 5, 11, 12, 14, 15: MULTISNIPER07 v6.0 Zero Float Live Execution Engine.

Strictly read-only market observation + manual MT5 alert generation.
Contains ZERO order/broker execution logic.
"""
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from . import CONTRACT_VERSION, STRATEGY_VERSION
from .collection import evaluate_collection
from .conditions import (
    CONFLICT_UNRESOLVED,
    FAIL,
    NOT_APPLICABLE,
    PASS,
    PENDING,
    UNKNOWN,
    UNSUPPORTED,
    evaluate_condition,
)
from .config import ZFConfig
from .conflicts import resolve_conflict, unresolved_conflict_entries
from .contract import is_legacy_contract, parse_and_validate_contract
from .db import ZFDatabase
from .decimal_utils import SymbolSpec, fmt_price, to_decimal
from .emission_authority import is_consolidated_config
from .fvg import evaluate_opposing_fvg_gate
from .htf_facts import aggregate_alignment, bias_alignment, legacy_bias_alignment
from .market_feed import (
    Bar,
    Tick,
    check_data_health,
    closed_only,
    executable_quote,
    format_ny_compact,
    session_state,
)
from .models import compute_model_execution_zone
from .pda import evaluate_pda
from .risk import evaluate_risk_and_rr
from .trap import evaluate_trap_cycle


@dataclass
class EvaluationOutcome:
    setup_id: str
    setup_version: int
    symbol: str
    side: str
    engine_status: str          # WATCHING | CONFIRMED_AWAITING_ENTRY | EXECUTABLE_ALERTED | INVALIDATED | POST_CONFIRM_INVALIDATED | NEEDS_REANALYSIS | MISSED_ENTRY | EXPIRED | CANCELLED
    setup_valid: bool
    confirmation_complete: bool
    execution_valid: bool
    zero_float_status: str      # PASS | PENDING | DENIED | CONFLICT_UNRESOLVED | UNSUPPORTED
    should_emit_signal: bool
    telegram_text: str | None
    signal_record: dict | None
    gate_matrix: dict[str, dict]
    blocking_reasons: list[str]
    evidence: dict


def _evaluate_invalidation(contract: dict, bars_by_tf: dict[str, list[Bar]], created_ms: int) -> dict:
    """Phase 14: ADDITIONS 3 Rule 4 permanent invalidation via qualifying closed M5/M15 breach."""
    lv = contract["original_levels"]
    side = contract["identity"]["side"]
    inv_level = to_decimal(lv["invalidation_level"])
    inv_tfs = list(lv["invalidation_timeframes"])
    inv_op = lv["invalidation_operator"]
    resolutions = contract.get("conflict_resolutions")
    c04 = resolve_conflict(resolutions, "C04_INVALIDATION_TIMEFRAME_OP")

    if inv_op == "UNRESOLVED" and c04 is None:
        return {
            "status": CONFLICT_UNRESOLVED,
            "invalidated": False,
            "invalidation_ts_ms": None,
            "reason": "C04_INVALIDATION_TIMEFRAME_OP unresolved: specify ANY_OF vs ALL_OF for M5/M15 invalidation",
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
    for tf in check_tfs:
        bars = bars_by_tf.get(tf) or []
        for b in bars:
            if b.close_ms < created_ms:
                continue
            breached = (b.close < inv_level) if side == "LONG" else (b.close > inv_level)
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
            "invalidation_ts_ms": ts,
            "reason": f"ADDITIONS 3 Rule 4 breach beyond {inv_level}: {detail}",
            "by_tf": breaches,
        }
    return {
        "status": PASS,
        "invalidated": False,
        "invalidation_ts_ms": None,
        "reason": f"no qualifying closed breach beyond {inv_level} ({eff_op} on {check_tfs})",
        "by_tf": breaches,
    }


def _evaluate_ilos(contract: dict, bars_by_tf: dict[str, list[Bar]], extra_facts: dict | None = None) -> dict:
    """Phase 5: ILOS Thesis, Locked Objective & HTF Alignment state."""
    ilos = contract["ilos_context"]
    ident = contract["identity"]
    side = ident["side"]
    prim = ilos["primary_liquidity_objective"]
    prim_lvl = to_decimal(prim["level"])
    prim_side = prim["side"]

    # Check whether the locked primary liquidity objective has already been hit after setup creation
    m1_or_m5 = bars_by_tf.get("M5") or bars_by_tf.get("M1") or []
    obj_hit_ts: int | None = None
    for b in m1_or_m5:
        if b.close_ms < ident["created_at_ms"]:
            continue
        hit = (b.high >= prim_lvl) if prim_side == "BSL" else (b.low <= prim_lvl)
        if hit:
            obj_hit_ts = b.close_ms
            break

    # HTF directional alignment (does NOT authorize trade alone — only a context input!).
    # Non-directional/missing evidence is UNKNOWN per TF, never affirmative opposition.
    # The aggregate deliberately retains the legacy boolean entry rule.
    d1_ok = bias_alignment(ilos["d1_bias"], side)
    h4_ok = bias_alignment(ilos["h4_bias"], side)
    h1_ok = bias_alignment(ilos["h1_bias"], side)
    htf_aligned = aggregate_alignment(d1_ok, h4_ok, h1_ok) and (ilos["thesis_direction"] == side)

    # Note: strictly reject H4-only logic — D1/thesis direction/HTF conditions must also hold
    htf_facts = {
        "d1_aligned": {"value": d1_ok, "timestamp_ms": ident["created_at_ms"]},
        "h4_aligned": {"value": h4_ok, "timestamp_ms": ident["created_at_ms"]},
        "h1_aligned": {"value": h1_ok, "timestamp_ms": ident["created_at_ms"]},
        "thesis_matches_side": {"value": ilos["thesis_direction"] == side, "timestamp_ms": ident["created_at_ms"]},
        "objective_hit": {"value": obj_hit_ts is not None, "timestamp_ms": obj_hit_ts},
        "objective_locked": {"value": ilos["objective_lock_status"] == "LOCKED", "timestamp_ms": ident["created_at_ms"]},
    }
    if extra_facts:
        htf_facts.update(extra_facts)

    rel_res = evaluate_condition(ilos["relevant_htf_conditions"], htf_facts)
    thesis_inv_res = evaluate_condition(ilos["thesis_invalidation_conditions"], htf_facts)
    legacy_thesis_inv_res = None
    if not thesis_inv_res.is_pass():
        legacy_facts = dict(htf_facts)
        for key, bias in (("d1_aligned", ilos["d1_bias"]), ("h4_aligned", ilos["h4_bias"]),
                          ("h1_aligned", ilos["h1_bias"])):
            if not extra_facts or key not in extra_facts:
                legacy_facts[key] = {
                    **htf_facts[key],
                    "value": legacy_bias_alignment(bias, side, declared=True),
                }
        legacy_thesis_inv_res = evaluate_condition(ilos["thesis_invalidation_conditions"], legacy_facts)

    if obj_hit_ts is not None:
        return {
            "status": FAIL,
            "objective_status": "HIT_NEEDS_REANALYSIS",
            "htf_aligned": htf_aligned,
            "needs_reanalysis": True,
            "reason": f"Locked primary liquidity objective {prim_side} @ {prim['level']} already hit; NEEDS_REANALYSIS",
            "htf_ast": rel_res.to_dict(),
            "thesis_inv_ast": thesis_inv_res.to_dict(),
        }

    # Thesis invalidation AST firing -> NEEDS_REANALYSIS (never silently rewrite thesis!)
    if thesis_inv_res.is_pass():
        return {
            "status": FAIL,
            "objective_status": "THESIS_CHANGED",
            "htf_aligned": htf_aligned,
            "needs_reanalysis": True,
            "reason": f"ILOS thesis invalidation condition met: {thesis_inv_res.detail}",
            "htf_ast": rel_res.to_dict(),
            "thesis_inv_ast": thesis_inv_res.to_dict(),
        }

    if ilos["thesis_direction"] != side:
        return {
            "status": FAIL,
            "objective_status": "THESIS_CONFLICT",
            "htf_aligned": False,
            "needs_reanalysis": True,
            "reason": f"ILOS thesis_direction={ilos['thesis_direction']} conflicts with setup side={side}",
            "htf_ast": rel_res.to_dict(),
            "thesis_inv_ast": thesis_inv_res.to_dict(),
        }

    # A legacy invalidation that disappears solely because NEUTRAL/missing is
    # UNKNOWN must wait, not turn into a new ENTER NOW. Genuine opposition and
    # independent relevant-condition FAILs keep their original terminal path.
    if (legacy_thesis_inv_res is not None and legacy_thesis_inv_res.is_pass()
            and not thesis_inv_res.is_pass() and rel_res.status != FAIL
            and not any(value is False for value in (d1_ok, h4_ok, h1_ok))):
        return {
            "status": UNKNOWN,
            "objective_status": ilos["objective_lock_status"],
            "htf_aligned": htf_aligned,
            "needs_reanalysis": False,
            "reason": f"ILOS thesis invalidation condition {thesis_inv_res.status}: {thesis_inv_res.detail}",
            "htf_ast": rel_res.to_dict(),
            "thesis_inv_ast": thesis_inv_res.to_dict(),
        }

    if not rel_res.is_pass():
        return {
            "status": rel_res.status,
            "objective_status": ilos["objective_lock_status"],
            "htf_aligned": False,
            "needs_reanalysis": (rel_res.status == FAIL),
            "reason": f"ILOS relevant HTF condition {rel_res.status}: {rel_res.detail}",
            "htf_ast": rel_res.to_dict(),
            "thesis_inv_ast": thesis_inv_res.to_dict(),
        }

    return {
        "status": PASS,
        "objective_status": ilos["objective_lock_status"],
        "htf_aligned": htf_aligned,
        "needs_reanalysis": False,
        "reason": f"ILOS objective locked ({prim_side} @ {prim['level']}); thesis {ilos['thesis_direction']} intact",
        "htf_ast": rel_res.to_dict(),
        "thesis_inv_ast": thesis_inv_res.to_dict(),
    }


def _compute_live_conviction(
    orig_conviction: str,
    collection_grade: str,
    pda_rank: int,
    htf_aligned: bool,
    all_confirm_passed: bool,
) -> str:
    """Module 07.E conviction evaluation.

    Phase 5 rule: Conviction C setups CANNOT auto-upgrade merely because price touched the real zone.
    Upgrade requires complete 3/3 Collection (A/B) + valid rank 1-2 PDA + full confirmation + HTF alignment.
    """
    if not all_confirm_passed:
        return orig_conviction
    if collection_grade == "A" and pda_rank == 1 and htf_aligned:
        return "A"
    if collection_grade in ("A", "B") and pda_rank in (1, 2) and htf_aligned:
        return "B"
    return "C"


def format_telegram_signal(
    *,
    contract: dict,
    spec: SymbolSpec,
    exec_price: str,
    quote_side: str,
    risk_res: dict,
    model_res: dict,
    col_res: dict,
    ifvg_res: dict,
    conviction: str,
    signal_ts_ms: int,
) -> str:
    """Phase 15: Exact concise final actionable Telegram message only (no verbose filler or claims)."""
    ident = contract["identity"]
    lv = contract["original_levels"]
    tp_parts = [f"TP1 {risk_res['tp1']}"]
    if risk_res.get("tp2"):
        tp_parts.append(f"TP2 {risk_res['tp2']}")
    if risk_res.get("tp3"):
        tp_parts.append(f"TP3 {risk_res['tp3']}")

    wb = col_res["structure_shift"].get("winning_break")
    if wb:
        trigger_line = f"{wb['break_type']} {wb['reference_timeframe']} close {wb['break_candle_close']} (ref {wb['reference_swing_level']})"
    else:
        trigger_line = model_res["execution_method"]
    if ifvg_res["status"] == PASS:
        trigger_line += " + IFVG body-close"

    lines = [
        "MULTISNIPER07 v6.0",
        "REAL CONFIRMATION — ENTER NOW",
        f"{ident['side']} {ident['symbol']} | {exec_price} ({quote_side})",
        f"SL: {risk_res['sl']} | " + " | ".join(tp_parts),
        f"Live RR ({risk_res['live_rr_target_label']}): {risk_res['live_rr_formatted']} | Spread: {risk_res['spread']}",
        f"Model: #{model_res['model_id']} {model_res['model_name']} ({model_res['execution_method']})",
        f"Trigger: {trigger_line}",
        f"Collection Grade: {col_res['grade']} | Conviction: {conviction}",
        f"Setup: {ident['setup_id']} v{ident['setup_version']} | {format_ny_compact(signal_ts_ms)}",
    ]
    return "\n".join(lines)


class ZeroFloatEngine:
    """Stateful, SQLite-backed, deterministic Zero Float Live Execution Engine."""

    def __init__(self, db: ZFDatabase, config: ZFConfig):
        self.db = db
        self.config = config
        self.db.migrate()

    def register_contract(self, execution_json: str | dict, spec: SymbolSpec, now_ms: int) -> dict:
        """Validate & persist a versioned v6.0 execution contract."""
        contract = parse_and_validate_contract(execution_json, spec)
        ident = contract["identity"]
        setup_id = ident["setup_id"]
        setup_ver = ident["setup_version"]

        existing = self.db.get_setup(setup_id, setup_ver)
        if existing is not None:
            # Idempotent re-registration check: do NOT wipe permanent invalidation!
            if existing["contract_json"] == json.dumps(contract, ensure_ascii=False, sort_keys=True):
                return contract
            raise ValueError(
                f"Setup {setup_id} v{setup_ver} already exists with different contract contents; "
                "increment setup_version instead of overwriting history."
            )

        state = {
            "symbol": ident["symbol"],
            "permanent_invalidation": False,
            "invalidation_ts_ms": None,
            "invalidation_reason": None,
            "confirmed_at_ms": None,
            "alerted_dedup_key": None,
            "gate_matrix": {},
            "blocking_reasons": [],
            "last_trap_phase": contract["trap_context"]["trap_phase"],
            # Task 21: contracts registered by notification-aware code may generate Unified
            # lifecycle notifications on their first genuinely observed transitions (old
            # contracts never replay current states as historical notifications).
            "lifecycle_notify_new_contract": True,
        }
        self.db.upsert_setup({
            "setup_id": setup_id,
            "setup_version": setup_ver,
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
            "contract_json": json.dumps(contract, ensure_ascii=False, sort_keys=True),
            "state_json": json.dumps(state, ensure_ascii=False, sort_keys=True),
            "updated_at_ms": now_ms,
        })
        self.db.record_event(
            f"{setup_id}:v{setup_ver}:REGISTERED",
            setup_id, setup_ver, "SETUP_REGISTERED", now_ms,
            {"symbol": ident["symbol"], "side": ident["side"], "model_id": contract["execution_model"]["primary_entry_model"]},
            now_ms,
        )
        return contract

    def evaluate_setup(
        self,
        setup_id: str,
        setup_version: int,
        *,
        tick: Tick | None,
        raw_bars_by_tf: dict[str, list[Bar]],
        connected: bool,
        now_ms: int,
        external_facts: dict | None = None,
        persist: bool = True,
    ) -> EvaluationOutcome:
        """Atomically evaluate ALL Zero Float gates against a single synchronized market snapshot."""
        row = self.db.get_setup(setup_id, setup_version)
        if row is None:
            raise KeyError(f"Setup not found: {setup_id} v{setup_version}")

        contract = json.loads(row["contract_json"])
        state = json.loads(row["state_json"])
        ident = contract["identity"]
        spec = SymbolSpec.from_dict(contract["symbol_spec"])
        side = ident["side"]
        symbol = ident["symbol"]

        # Reject legacy contract unconditionally
        if is_legacy_contract(contract):
            return self._deny(setup_id, setup_version, symbol, side, "LEGACY_NON_EXECUTABLE",
                              {"legacy": {"status": UNSUPPORTED, "detail": "legacy_v0 cannot emit ENTER NOW"}},
                              ["legacy_v0 contract cannot emit REAL CONFIRMATION — ENTER NOW"])

        # Terminal permanent states: NEVER revive!
        if row["permanent_invalidation"] or row["engine_status"] == "INVALIDATED":
            return self._deny(
                setup_id, setup_version, symbol, side, "INVALIDATED",
                state.get("gate_matrix", {}),
                [row["invalidation_reason"] or "permanently invalidated"],
            )
        if row["engine_status"] == "CANCELLED":
            return self._deny(setup_id, setup_version, symbol, side, "CANCELLED",
                              state.get("gate_matrix", {}), ["setup cancelled"])
        if row["engine_status"] == "EXECUTABLE_ALERTED":
            # Check post-confirmation invalidation separately (Phase 14)
            closed_bars = {tf: closed_only(bs, now_ms) for tf, bs in raw_bars_by_tf.items()}
            inv_post = _evaluate_invalidation(contract, closed_bars, ident["created_at_ms"])
            if inv_post["invalidated"]:
                new_status = "POST_CONFIRM_INVALIDATED"
                if persist:
                    row["engine_status"] = new_status
                    row["invalidation_reason"] = f"POST_CONFIRM: {inv_post['reason']}"
                    row["invalidation_ts_ms"] = inv_post["invalidation_ts_ms"]
                    row["updated_at_ms"] = now_ms
                    self.db.upsert_setup(row)
                    self.db.record_event(
                        f"{setup_id}:v{setup_version}:POST_CONFIRM_INVALIDATED:{inv_post['invalidation_ts_ms']}",
                        setup_id, setup_version, "POST_CONFIRM_INVALIDATED",
                        inv_post["invalidation_ts_ms"] or now_ms, inv_post, now_ms,
                    )
                return self._deny(setup_id, setup_version, symbol, side, new_status,
                                  state.get("gate_matrix", {}), [inv_post["reason"]])
            return self._already_alerted(setup_id, setup_version, symbol, side, state)

        # Strictly strip forming bars BEFORE any structural/trap/collection/FVG/invalidation check
        bars_by_tf = {tf: closed_only(bs, now_ms) for tf, bs in raw_bars_by_tf.items()}

        # Scenario expiry check (follows contract `valid_until`, NOT an arbitrary silent 3h override!)
        valid_until_ms = ident.get("valid_until_ms")
        expired = valid_until_ms is not None and now_ms > valid_until_ms

        # Build complete 30-gate atomic dictionary
        gates: dict[str, dict] = {}
        blocking: list[str] = []

        def gate(name: str, status: str, detail: str, *, hard: bool = True, allow_na: bool = False) -> None:
            gates[name] = {"status": status, "detail": detail, "hard": hard}
            ok = (status in (PASS, NOT_APPLICABLE)) if allow_na else (status == PASS)
            if hard and not ok:
                blocking.append(f"{name}={status}: {detail}")

        # 1. Strategy contract integrity & single model
        gate("01_contract_version_valid", PASS, f"{STRATEGY_VERSION} / contract {CONTRACT_VERSION}")
        gate("02_single_primary_model", PASS, f"model #{contract['execution_model']['primary_entry_model']}")
        gate("03_setup_not_expired", FAIL if expired else PASS,
             f"expired at {ident['valid_until']}" if expired else "within contract lifecycle")

        # 2. Data feed health (Phase 4)
        req_tfs = tuple(dict.fromkeys([
            "M1", "M5",
            contract["collection_requirements"]["sweep_timeframe"],
            contract["collection_requirements"]["displacement_timeframe"],
            *contract["original_levels"]["invalidation_timeframes"],
        ]))
        health = check_data_health(
            symbol, connected, tick, raw_bars_by_tf, now_ms,
            last_tick_ms=row["last_tick_ms"],
            last_tick_seq=row["last_tick_seq"],
            max_tick_age_ms=self.config.max_tick_age_ms,
            max_candle_lag_ms=self.config.max_candle_lag_ms,
            max_clock_skew_ms=self.config.max_clock_skew_ms,
            required_tfs=req_tfs,
            spec=spec,
        )
        gate("04_broker_connected", PASS if connected else FAIL, "connected" if connected else "disconnected")
        gate("05_feed_data_reliable", PASS if health.reliable else FAIL,
             "data reliable" if health.reliable else ", ".join(health.issues))
        if tick is not None and tick.timestamp_ms is not None and health.reliable:
            row["last_tick_ms"] = tick.timestamp_ms
            row["last_tick_seq"] = tick.sequence

        # 3. Permanent Invalidation BEFORE trigger (Phase 14)
        inv_res = _evaluate_invalidation(contract, bars_by_tf, ident["created_at_ms"])
        gate("06_not_invalidated", inv_res["status"], inv_res["reason"])

        # 4. Session / Kill Zone / Macro (DST-aware NY ET, conflict C12 explicit enum list)
        sess = session_state(now_ms, symbol)
        allowed_kzs = contract["final_gates"]["allowed_kill_zones"]
        if "ANY_NON_LUNCH" in allowed_kzs:
            kz_ok = not sess.is_ny_lunch and not sess.is_weekend_closed
        else:
            kz_ok = (not sess.is_weekend_closed) and any(k in sess.active_kill_zones for k in allowed_kzs)
        gate("07_session_kill_zone", PASS if kz_ok else FAIL,
             f"NY={sess.ny_time}, active={list(sess.active_kill_zones)}, allowed={allowed_kzs}")
        gate("08_not_ny_lunch_deadzone", FAIL if sess.is_ny_lunch else PASS,
             "inside NY Lunch 12:00-13:00 ET" if sess.is_ny_lunch else "outside NY Lunch")
        gate("09_market_open", FAIL if sess.is_weekend_closed else PASS,
             "weekend closure" if sess.is_weekend_closed else "market open")

        # 5. ILOS Thesis & Locked Objective (Phase 5)
        ilos_res = _evaluate_ilos(contract, bars_by_tf, external_facts)
        gate("10_ilos_objective_locked_unhit", ilos_res["status"], ilos_res["reason"])
        gate("11_ilos_htf_context_valid", PASS if ilos_res["htf_aligned"] else PENDING,
             f"htf_aligned={ilos_res['htf_aligned']} (note: HTF alone never authorizes entry)", hard=False)

        # 6. Opposing FVG / IFVG preliminary scan (Phase 9)
        approach_start = ident["created_at_ms"]
        ifvg_pre = evaluate_opposing_fvg_gate(
            setup_side=side, bars_by_tf=bars_by_tf, contract=contract,
            approach_start_ms=approach_start, approach_end_ms=None,
        )

        # 7. Trap Cycle preliminary scan to identify Type 6 lure bars (Phase 6)
        z_lo = to_decimal(contract["original_levels"]["real_zone_low"])
        z_hi = to_decimal(contract["original_levels"]["real_zone_high"])
        m5_or_m1 = bars_by_tf.get("M5") or bars_by_tf.get("M1") or []
        zone_touched = any(b.high >= z_lo and b.low <= z_hi for b in m5_or_m1 if b.close_ms >= ident["created_at_ms"])

        trap_pre = evaluate_trap_cycle(
            contract, bars_by_tf,
            zone_touched=zone_touched,
            type4_opposing_fvg_trap=ifvg_pre["type4_trap_detected"],
            extra_facts=external_facts,
        )
        lure_bar_ids = set(trap_pre["lure_bar_ids"])

        # 8. Collection Gate 3/3 ordered sequence (Phase 7)
        col_res = evaluate_collection(
            contract, bars_by_tf,
            htf_aligned=ilos_res["htf_aligned"],
            lure_bar_ids=lure_bar_ids,
            type4_trap_active=ifvg_pre["type4_trap_detected"],
        )

        # Re-run opposing FVG / IFVG with candidate MSS close for Type 4 CHoCH Trap check
        wb = col_res["structure_shift"].get("winning_break")
        cand_mss_close = Decimal(wb["break_candle_close"]) if wb else None
        ifvg_res = evaluate_opposing_fvg_gate(
            setup_side=side, bars_by_tf=bars_by_tf, contract=contract,
            approach_start_ms=approach_start,
            approach_end_ms=col_res["sweep"].get("sweep_ts_ms"),
            candidate_mss_close=cand_mss_close,
        )

        # Final Trap Cycle check with real collection evidence
        trap_res = evaluate_trap_cycle(
            contract, bars_by_tf,
            zone_touched=zone_touched,
            type4_opposing_fvg_trap=ifvg_res["type4_trap_detected"],
            collection_sweep_confirmed=col_res["sweep"]["confirmed"],
            collection_rejection_confirmed=col_res["sweep"]["confirmed"],
            collection_displacement_confirmed=col_res["displacement"]["confirmed"],
            collection_shift_confirmed=col_res["structure_shift"]["confirmed"],
            extra_facts=external_facts,
        )

        gate("12_trap_phase_complete", trap_res["status"], f"{trap_res['phase']}: {trap_res['reason']}")
        gate("13_collection_sweep", col_res["sweep"]["status"], col_res["sweep"]["detail"])
        sd_status = col_res["sweep"]["shadow_delta"]["status"]
        gate("14_shadow_delta_non_standalone", sd_status, col_res["sweep"]["shadow_delta"]["detail"], allow_na=True)
        gate("15_collection_displacement_fvg", col_res["displacement"]["status"], col_res["displacement"]["detail"])
        gate("16_collection_post_sweep_mss", col_res["structure_shift"]["status"], col_res["structure_shift"]["detail"])
        gate("17_collection_grade_authorized",
             col_res["status"], f"Grade {col_res['grade']} ({col_res['steps_met']}/3): {col_res['reason']}")
        gate("18_opposing_fvg_ifvg", ifvg_res["status"], ifvg_res["reason"], allow_na=True)
        gate("19_no_type4_choch_trap", FAIL if ifvg_res["type4_trap_detected"] else PASS,
             "Type 4 trap active" if ifvg_res["type4_trap_detected"] else "clear")
        gate("20_no_type6_lure_as_disp",
             PENDING if (trap_res["lure_bar_ids"] and not col_res["structure_shift"]["confirmed"]) else PASS,
             f"lures={trap_res['lure_bar_ids']}")

        # 9. Single Real Institutional Zone (PDA) (Phase 10)
        pda_res = evaluate_pda(
            contract, bars_by_tf,
            ilos_status=ilos_res["status"],
            opposing_fvg_status=ifvg_res["status"],
            extra_facts=external_facts,
        )
        gate("21_pda_valid", pda_res["status"], pda_res["reason"])

        # 10. Macro, Mandatory & Forbidden AST gates + Re-evaluation of failed_original_gates
        macro_facts = {
            "active_macro_any": {"value": bool(sess.active_macros), "timestamp_ms": now_ms},
            "active_silver_bullet_any": {"value": bool(sess.active_silver_bullets), "timestamp_ms": now_ms},
            "active_kill_zone_any": {"value": bool(sess.active_kill_zones), "timestamp_ms": now_ms},
            "active_macros": {"value": list(sess.active_macros), "timestamp_ms": now_ms},
            "is_late_ny": {"value": sess.is_late_ny, "timestamp_ms": now_ms},
            "setup_valid_facts_ready": {"value": pda_res["status"] == PASS and ilos_res["status"] == PASS, "timestamp_ms": now_ms},
            "collection_grade": {"value": col_res["grade"], "timestamp_ms": col_res["collection_ts_ms"]},
            "collection_authorized": {"value": col_res["authorized"], "timestamp_ms": col_res["collection_ts_ms"]},
            "trap_complete": {"value": trap_res["phase"] == "COMPLETE", "timestamp_ms": trap_res["completion_ts_ms"]},
            "opposing_fvg_cleared": {"value": ifvg_res["status"] in (PASS, NOT_APPLICABLE), "timestamp_ms": ifvg_res["inversion_ts_ms"]},
            "zone_touched": {"value": zone_touched, "timestamp_ms": pda_res["first_touch_ms"]},
        }
        if external_facts:
            macro_facts.update(external_facts)

        macro_res = evaluate_condition(contract["final_gates"]["macro_conditions"], macro_facts)
        gate("22_macro_conditions", macro_res.status, macro_res.detail, allow_na=True)

        reeval_res = evaluate_condition(contract["final_gates"]["re_evaluation_conditions"], macro_facts)
        gate("23_failed_original_gates_reeval", reeval_res.status, reeval_res.detail, allow_na=True)

        mand_res = evaluate_condition(contract["final_gates"]["mandatory_gates"], macro_facts)
        gate("24_mandatory_gates_ast", mand_res.status, mand_res.detail, allow_na=True)

        forb_res = evaluate_condition(contract["final_gates"]["forbidden_conditions"], macro_facts)
        # Forbidden condition passing = FORBIDDEN active -> FAIL!
        forb_status = FAIL if forb_res.is_pass() else (PASS if forb_res.status in (FAIL, NOT_APPLICABLE) else forb_res.status)
        gate("25_no_forbidden_condition", forb_status,
             f"FORBIDDEN condition triggered: {forb_res.detail}" if forb_res.is_pass() else f"clear ({forb_res.detail})")

        # 11. Quote-dependent gates: Risk/SL/Spread/RR (Phase 13) + Execution Model (Phase 11)
        sweep_ext = to_decimal(col_res["sweep_extreme"]) if col_res.get("sweep_extreme") is not None else None
        if tick is not None and tick.bid > 0 and tick.ask > 0:
            exec_price_d, quote_side = executable_quote(side, tick)
            risk_res = evaluate_risk_and_rr(contract, tick, spec, sweep_extreme=sweep_ext)
            model_res = compute_model_execution_zone(
                contract,
                executable_price=exec_price_d,
                collection_result=col_res,
                ifvg_result=ifvg_res,
                bars_by_tf=bars_by_tf,
            )
            gate("26_spread_within_limit", PASS if risk_res["spread_ok"] else FAIL,
                 f"spread={risk_res['spread']} (max {contract['final_gates']['maximum_spread']})")
            gate("27_sl_and_live_rr", risk_res["status"], risk_res["reason"])
            gate("28_execution_model_and_price", model_res["status"], model_res["reason"])
        else:
            exec_price_d, quote_side = None, ("ASK" if side == "LONG" else "BID")
            risk_res = {"status": UNKNOWN, "reason": "no valid live tick", "spread_ok": False, "live_rr_formatted": "—"}
            model_res = {"status": UNKNOWN, "execution_price_valid": False, "missed_entry": False,
                         "model_id": contract["execution_model"]["primary_entry_model"],
                         "model_name": "UNKNOWN", "execution_method": contract["execution_model"]["execution_method"],
                         "reason": "no valid live tick"}
            gate("26_spread_within_limit", UNKNOWN, "no valid live tick")
            gate("27_sl_and_live_rr", UNKNOWN, "no valid live tick")
            gate("28_execution_model_and_price", UNKNOWN, "no valid live tick")

        # 12. Confirmation timestamp & same-timestamp invalidation race guard (Phase 14)
        conf_ts_candidates = [
            col_res.get("collection_ts_ms"),
            trap_res.get("completion_ts_ms"),
            ifvg_res.get("inversion_ts_ms") if ifvg_res["status"] == PASS else None,
        ]
        conf_ts_ms = max((t for t in conf_ts_candidates if t is not None), default=None)
        same_ts_race = (
            inv_res["invalidated"]
            and conf_ts_ms is not None
            and inv_res["invalidation_ts_ms"] is not None
            and inv_res["invalidation_ts_ms"] <= conf_ts_ms
        )
        gate("29_no_same_ts_invalidation_race", FAIL if same_ts_race else PASS,
             f"invalidation ({inv_res['invalidation_ts_ms']}) <= confirmation ({conf_ts_ms})"
             if same_ts_race else "clear")

        # 13. Three-part atomic separation (Phase 11 & Phase 12)
        setup_valid = (
            not expired
            and not inv_res["invalidated"]
            and ilos_res["status"] == PASS
            and pda_res["status"] == PASS
        )
        pre_confirm_ok = all(
            gates[k]["status"] in (PASS, NOT_APPLICABLE)
            for k in (
                "12_trap_phase_complete", "13_collection_sweep", "14_shadow_delta_non_standalone",
                "15_collection_displacement_fvg", "16_collection_post_sweep_mss",
                "17_collection_grade_authorized", "18_opposing_fvg_ifvg",
                "19_no_type4_choch_trap", "20_no_type6_lure_as_disp",
                "22_macro_conditions", "23_failed_original_gates_reeval",
                "24_mandatory_gates_ast", "25_no_forbidden_condition",
            )
        )
        confirmation_complete = setup_valid and pre_confirm_ok and (conf_ts_ms is not None)

        # Record the technical confirmation strictly when it first completes (mirrors the unified
        # state machine's technical_confirmation_ts_ms): the intended evidence that this setup was
        # ever CONFIRMED and may later become a genuine MISSED_ENTRY.
        if confirmation_complete and state.get("technical_confirmation_ts_ms") is None:
            state["technical_confirmation_ts_ms"] = conf_ts_ms

        live_conviction = _compute_live_conviction(
            ident["original_conviction"],
            col_res["grade"],
            contract["pda_context"]["pda_rank"],
            ilos_res["htf_aligned"],
            confirmation_complete,
        )
        conv_ok = live_conviction in contract["final_gates"]["conviction_required"]
        grade_ok = col_res["grade"] in contract["final_gates"]["collection_grade_required"]
        gate("30_grade_and_conviction_authorized",
             PASS if (conv_ok and grade_ok) else (PENDING if not confirmation_complete else FAIL),
             f"Grade={col_res['grade']} (req {contract['final_gates']['collection_grade_required']}), "
             f"Conviction={live_conviction} (req {contract['final_gates']['conviction_required']})")

        execution_valid = (
            health.reliable
            and not inv_res["invalidated"]
            and not same_ts_race
            and model_res.get("execution_price_valid", False)
            and risk_res["status"] == PASS
            and conv_ok
            and grade_ok
            and kz_ok
            and not sess.is_ny_lunch
            and not sess.is_weekend_closed
        )

        # Atomic ZERO FLOAT decision: ALL hard gates must pass — ZERO extra delay / ZERO 0.5R!
        all_gates_pass = (not blocking) and setup_valid and confirmation_complete and execution_valid

        # Determine lifecycle engine status
        if inv_res["invalidated"]:
            engine_status = "INVALIDATED"
            zf_status = "DENIED"
            row["permanent_invalidation"] = 1
            row["invalidation_reason"] = inv_res["reason"]
            row["invalidation_ts_ms"] = inv_res["invalidation_ts_ms"]
        elif expired:
            engine_status = "EXPIRED"
            zf_status = "DENIED"
        elif ilos_res["needs_reanalysis"] or pda_res["needs_reanalysis"]:
            engine_status = "NEEDS_REANALYSIS"
            zf_status = "DENIED"
            row["needs_reanalysis_reason"] = ilos_res["reason"] if ilos_res["needs_reanalysis"] else pda_res["reason"]
        elif model_res.get("missed_entry") and (
                state.get("technical_confirmation_ts_ms") or state.get("confirmed_at_ms")
                or state.get("alerted_dedup_key")):
            # Same evidence contract as the unified ladder: only a genuinely CONFIRMED
            # (technical_confirmation_ts_ms) or ELIGIBLE (confirmed_at_ms / alerted_dedup_key)
            # opportunity can become MISSED_ENTRY. A fresh unconfirmed setup whose price merely
            # sits beyond a future entry, chase limit or TP1 stays WATCHING for later evaluations.
            engine_status = "MISSED_ENTRY"
            zf_status = "DENIED"
        elif any(g["status"] == CONFLICT_UNRESOLVED for g in gates.values() if g["hard"]):
            engine_status = "WATCHING"
            zf_status = CONFLICT_UNRESOLVED
        elif any(g["status"] == UNSUPPORTED for g in gates.values() if g["hard"]):
            engine_status = "WATCHING"
            zf_status = UNSUPPORTED
        elif all_gates_pass:
            engine_status = "EXECUTABLE_ALERTED"
            zf_status = PASS
        elif confirmation_complete:
            engine_status = "CONFIRMED_AWAITING_ENTRY"
            zf_status = PENDING
        else:
            engine_status = "WATCHING"
            zf_status = PENDING

        # ZeroFloatEngine is a legacy/independent API, not UnifiedAuthority.  It may still
        # analyze in consolidated mode, but it may not create a signal ledger row or an
        # emission outcome without the consolidated proof owned by unified_authority.
        independent_consolidated = is_consolidated_config(self.config)
        if independent_consolidated and engine_status == "EXECUTABLE_ALERTED":
            engine_status = "WATCHING"
            zf_status = PENDING
            blocking.append(
                "CONSOLIDATED_AUTHORITY_REQUIRED: ZeroFloatEngine cannot independently store or emit V6 ENTER NOW"
            )

        # Assemble evidence snapshot
        evidence = {
            "setup_id": setup_id,
            "setup_version": setup_version,
            "mode": self.config.mode,
            "live_enter_now_enabled": self.config.live_enter_now_enabled,
            "snapshot_ts_ms": now_ms,
            "tick": (
                {
                    "bid": fmt_price(tick.bid, spec.digits),
                    "ask": fmt_price(tick.ask, spec.digits),
                    "spread": fmt_price(tick.spread, spec.digits),
                    "timestamp_ms": tick.timestamp_ms,
                    "received_ms": tick.received_ms,
                    "sequence": tick.sequence,
                } if tick else None
            ),
            "confirmation_ts_ms": conf_ts_ms,
            "session": {"ny": sess.ny_time, "tirana": sess.tirana_time, "kill_zones": list(sess.active_kill_zones)},
            "ilos": ilos_res,
            "trap": trap_res,
            "collection": col_res,
            "ifvg": ifvg_res,
            "pda": pda_res,
            "model": model_res,
            "risk": risk_res,
            "invalidation": inv_res,
        }

        tg_text: str | None = None
        sig_record: dict | None = None
        should_emit = False
        if all_gates_pass and tick is not None and exec_price_d is not None and not independent_consolidated:
            exec_event_key = wb["break_candle_id"] if wb else f"CONF:{conf_ts_ms}"
            dedup_key = f"{setup_id}:v{setup_version}:{exec_event_key}"
            tg_text = format_telegram_signal(
                contract=contract,
                spec=spec,
                exec_price=risk_res["executable_price"],
                quote_side=quote_side,
                risk_res=risk_res,
                model_res=model_res,
                col_res=col_res,
                ifvg_res=ifvg_res,
                conviction=live_conviction,
                signal_ts_ms=now_ms,
            )
            sig_record = {
                "dedup_key": dedup_key,
                "setup_id": setup_id,
                "setup_version": setup_version,
                "execution_event_key": exec_event_key,
                "symbol": symbol,
                "side": side,
                "mode": self.config.mode,
                "executable_price": risk_res["executable_price"],
                "quote_side": quote_side,
                "sl": risk_res["sl"],
                "tp1": risk_res["tp1"],
                "tp2": risk_res.get("tp2"),
                "tp3": risk_res.get("tp3"),
                "live_rr": risk_res["live_rr_target"] or risk_res["live_rr_tp1"],
                "spread": risk_res["spread"],
                "primary_model_id": model_res["model_id"],
                "primary_model_name": model_res["model_name"],
                "execution_method": model_res["execution_method"],
                "trigger_summary": wb["break_candle_id"] if wb else model_res["execution_method"],
                "collection_grade": col_res["grade"],
                "conviction": live_conviction,
                "confirmation_ts_ms": conf_ts_ms or now_ms,
                "signal_ts_ms": now_ms,
                "telegram_text": tg_text,
                "delivered_at_ms": None,
                "evidence_json": json.dumps(evidence, ensure_ascii=False, sort_keys=True, default=str),
                "shadow_legacy_comparison_json": None,
                "created_at_ms": now_ms,
            }
            if persist:
                inserted = self.db.insert_signal(sig_record)
                # Double production guard: mode=="live" AND live_enter_now_enabled==True AND newly inserted
                should_emit = bool(inserted and self.config.mode == "live" and self.config.live_enter_now_enabled)
                if inserted:
                    state["confirmed_at_ms"] = conf_ts_ms or now_ms
                    state["alerted_dedup_key"] = dedup_key
            else:
                should_emit = bool(self.config.mode == "live" and self.config.live_enter_now_enabled)

        state["gate_matrix"] = gates
        state["blocking_reasons"] = blocking
        state["last_trap_phase"] = trap_res["phase"]

        if persist:
            last_closed = {tf: bs[-1].close_ms for tf, bs in bars_by_tf.items() if bs}
            row["engine_status"] = engine_status
            row["setup_valid"] = int(setup_valid)
            row["confirmation_complete"] = int(confirmation_complete)
            row["execution_valid"] = int(execution_valid)
            row["zero_float_status"] = zf_status
            row["objective_status"] = ilos_res["objective_status"]
            row["last_closed_bar_ms_json"] = json.dumps(last_closed, sort_keys=True)
            row["state_json"] = json.dumps(state, ensure_ascii=False, sort_keys=True)
            row["updated_at_ms"] = now_ms
            self.db.upsert_setup(row)
            if engine_status in ("INVALIDATED", "NEEDS_REANALYSIS", "MISSED_ENTRY", "EXPIRED", "EXECUTABLE_ALERTED"):
                self.db.record_event(
                    f"{setup_id}:v{setup_version}:STATE:{engine_status}:{conf_ts_ms or inv_res['invalidation_ts_ms'] or now_ms}",
                    setup_id, setup_version, engine_status, now_ms,
                    {"blocking_reasons": blocking[:5], "zf_status": zf_status}, now_ms,
                )

        return EvaluationOutcome(
            setup_id=setup_id,
            setup_version=setup_version,
            symbol=symbol,
            side=side,
            engine_status=engine_status,
            setup_valid=setup_valid,
            confirmation_complete=confirmation_complete,
            execution_valid=execution_valid,
            zero_float_status=zf_status,
            should_emit_signal=should_emit,
            telegram_text=tg_text,
            signal_record=sig_record,
            gate_matrix=gates,
            blocking_reasons=blocking,
            evidence=evidence,
        )

    def _deny(self, setup_id: str, setup_version: int, symbol: str, side: str,
              status: str, gates: dict, reasons: list[str]) -> EvaluationOutcome:
        return EvaluationOutcome(
            setup_id=setup_id, setup_version=setup_version, symbol=symbol, side=side,
            engine_status=status, setup_valid=False, confirmation_complete=False,
            execution_valid=False, zero_float_status="DENIED", should_emit_signal=False,
            telegram_text=None, signal_record=None, gate_matrix=gates,
            blocking_reasons=reasons, evidence={},
        )

    def _already_alerted(self, setup_id: str, setup_version: int, symbol: str,
                         side: str, state: dict) -> EvaluationOutcome:
        return EvaluationOutcome(
            setup_id=setup_id, setup_version=setup_version, symbol=symbol, side=side,
            engine_status="EXECUTABLE_ALERTED", setup_valid=True, confirmation_complete=True,
            execution_valid=True, zero_float_status=PASS, should_emit_signal=False,
            telegram_text=None, signal_record=None, gate_matrix=state.get("gate_matrix", {}),
            blocking_reasons=[], evidence={"dedup_key": state.get("alerted_dedup_key")},
        )

    def status_summary(self, symbol: str | None = None) -> dict[str, Any]:
        rows = self.db.list_setups(symbol=symbol)
        out = []
        for r in rows:
            st = json.loads(r["state_json"])
            out.append({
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
                "blocking_reasons": st.get("blocking_reasons", [])[:10],
                # Read-only conflict diagnostic: FULL entries incl. conflict IDs, never
                # hidden by the [:10] truncation above (see conflicts.unresolved_conflict_entries).
                "unresolved_conflicts": unresolved_conflict_entries(st),
                "alerted_dedup_key": st.get("alerted_dedup_key"),
            })
        return {
            "strategy_version": STRATEGY_VERSION,
            "contract_version": CONTRACT_VERSION,
            "mode": self.config.mode,
            "live_enter_now_enabled": self.config.live_enter_now_enabled,
            "db_schema_version": self.db.schema_version(),
            "setups": out,
        }
