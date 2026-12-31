"""Comprehensive deterministic test suite for MULTISNIPER07 v6.0 Zero Float Live Execution Engine.

Covers all 19 Phase 16 edge scenarios plus contract validation, DST-aware sessions, SQLite restart
persistence, exact Decimal precision,SELL-side flip bug fixes in confirmation/, legacy_v0 blocking,
and a strict static no-broker-execution check across zf_v6/.
"""
import asyncio
import json
import tempfile
from datetime import datetime, timezone
from unittest import mock
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import confirmation
import v6
from confirmation.agents import liquidity as cf_liq, price_action as cf_pa
from confirmation.config import Config as CFCfg
from confirmation.contract import geo
from confirmation.orchestrator import View
from old import flip
from zf_v6.conditions import FAIL, PENDING, UNKNOWN, evaluate_condition, validate_condition
from zf_v6.config import ZFConfig
from zf_v6.conflicts import STRATEGY_CONFLICTS
from zf_v6.collection import evaluate_collection
from zf_v6.contract import export_json_schema, parse_and_validate_contract
from zf_v6.structure import StructureBreak
from zf_v6.db import ZFDatabase
from zf_v6.decimal_utils import SymbolSpec, to_decimal
from zf_v6.engine import ZeroFloatEngine
from zf_v6.fvg import detect_fvg_at, update_fvg_lifecycle
from zf_v6.market_feed import Bar, MIN_MS, NY, Tick, session_state
from zf_v6.models import ENTRY_MODEL_REGISTRY
from zf_v6.replay import replay_ohlc, replay_ticks, synthesize_bars_from_m1

# Anchor timestamp inside NY AM Kill Zone (2026-12-16 09:00 EST -> 14:00 UTC, non-lunch, Wednesday)
BASE_DT = datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc)
T0 = int(BASE_DT.timestamp() * 1000)
XAU_SPEC = SymbolSpec.from_digits("XAUUSD", 2, pip_position=1, tick_size="0.01")
BTC_SPEC = SymbolSpec.from_digits("BTCUSD", 2, pip_position=0, tick_size="0.01")


def mk_bar(tf: str, offset_min: int, o, h, lo, c, v=100, closed=True) -> Bar:
    span = {"M1": 1, "M5": 5, "M15": 15, "H1": 60, "H4": 240}[tf] * MIN_MS
    op = T0 + offset_min * MIN_MS
    return Bar(
        tf=tf, open_ms=op, close_ms=op + span,
        open=to_decimal(o), high=to_decimal(h), low=to_decimal(lo), close=to_decimal(c),
        volume=to_decimal(v), closed=closed,
    )


def base_short_contract(
    *,
    setup_id: str = "XAU-TEST-1",
    setup_version: int = 1,
    primary_model: int = 4,  # Canonical SKILL.md §07.B #4 = Turtle Soup (immediate on confirmed close)
    exec_method: str = "MARKET_ON_CONFIRMED_CLOSE",
    post_action: str = "EXECUTE_IMMEDIATELY_ON_QUOTE",
    retracement_required: bool = False,
    trap_type: str = "TYPE_1_EQH_BREAKOUT_TRAP",
    trap_score=None,
    orig_conviction: str = "A",
    d1_bias: str = "BEARISH",
    h4_bias: str = "BEARISH",
    h1_bias: str = "BEARISH",
    invalidation_op: str = "ANY_OF",
    mss_op: str = "ANY_OF",
    mss_tfs=None,
    existing_opp_fvgs=None,
    boundary_mode: str = "WICK",
    dynamic_opp_fvg: bool = False,
    min_rr: str = "2.0",
    min_rr_target: str = "TP1",
    # Executable BID 1999.45 -> SL risk $3.05; TP1 reward $6.10 -> exact 2.00R.
    sl: str = "2002.50",
    inv: str = "2001.00",
    tp1: str = "1993.35",
    valid_until: str = "2026-12-16T12:00:00-05:00",
    conflict_resolutions: dict | None = None,
    allowed_kzs=None,
    req_grade=None,
    req_conv=None,
    max_chase=None,
    model_params=None,
) -> dict:
    resolutions = {
        "C01_MIN_RR": "MIN_2_TO_1_TP1",
        "C02_SINGLE_VS_MULTI_MODEL": "STRICT_SINGLE_PRIMARY_MODEL",
        "C03_MSS_TIMEFRAME_OP": "M1_OR_M5",
        "C04_INVALIDATION_TIMEFRAME_OP": "ANY_OF_LISTED_TFS",
        "C05_DISPLACEMENT_DEFINITION": "CONTRACT_EXPLICIT_PARAMS",
        "C06_MSS_SWING_DEFINITION": "CONTRACT_EXPLICIT_SWING_RULE",
        "C07_FVG_BOUNDARY_BODY_VS_WICK": "WICK_BOUNDARY",
        "C08_SHADOW_DELTA_TIMEFRAME": "CONTRACT_EXPLICIT_SHADOW_DELTA",
        "C09_CONVICTION_B_HTF_ALIGNMENT": "REQUIRE_HTF_ALIGNMENT_FOR_B",
        "C11_SL_BEYOND_PDA_VS_SWEEP": "BEYOND_TRAP_SWEEP_EXTREME_PLUS_SPREAD",
        "C12_KILL_ZONE_WINDOWS": "EXPLICIT_CONTRACT_ALLOWED_KILL_ZONES",
        "C13_XAUUSD_PIP_SIZE": "XAU_PIP_0_10",
        "C14_MODULE_03_VS_05_ORDER": "NON_CIRCULAR_SHIFT_COMPLETES_COLLECTION_THEN_VALIDATES_DELIVERY",
    }
    if conflict_resolutions is not None:
        resolutions = conflict_resolutions
    return {
        "identity": {
            "setup_id": setup_id,
            "setup_version": setup_version,
            "strategy_version": "MULTISNIPER07_v6.0",
            "contract_version": "6.1",
            "symbol": "XAUUSD",
            "side": "SHORT",
            "scenario_priority": 1,
            "created_at": "2026-12-16T09:00:00-05:00",
            "valid_until": valid_until,
            "scenario_status": "WATCH",
            "original_conviction": orig_conviction,
            "failed_original_gates": [],
            "display_label": "Human label — NEVER parsed as logic (buy/sell/0.5R ignored!)",
        },
        "original_levels": {
            "real_zone_low": "1999.00",
            "real_zone_high": "2000.50",
            "projected_entry": "2000.00",
            "structural_sl": sl,
            "tp1": tp1,
            "tp2": "1990.00",
            "tp3": "1985.00",
            "invalidation_level": inv,
            "invalidation_timeframes": ["M5", "M15"],
            "invalidation_operator": invalidation_op,
        },
        "ilos_context": {
            "primary_liquidity_objective": {"level": "1980.00", "side": "SSL"},
            "secondary_liquidity_objective": None,
            "current_dol": {"level": "1985.00", "side": "SSL"},
            "objective_lock_status": "LOCKED",
            "thesis_direction": "SHORT",
            "d1_bias": d1_bias,
            "h4_bias": h4_bias,
            "h1_bias": h1_bias,
            "relevant_htf_conditions": {"op": "FACT", "key": "thesis_matches_side"},
            "thesis_invalidation_conditions": {"op": "FACT", "key": "objective_hit"},
        },
        "trap_context": {
            "trap_type": trap_type,
            "trap_secondary_type": None,
            "trap_location": {"low": "1999.50", "high": "2001.50"},
            "trap_phase": "ENGINEERING",
            "trap_score": trap_score,
            "required_trap_completion": {
                "op": "ALL_OF",
                "conditions": [
                    {"op": "FACT", "key": "required_liquidity_events_swept"},
                    {"op": "FACT", "key": "sweep_confirmed"},
                    {"op": "FACT", "key": "displacement_confirmed"},
                    {"op": "FACT", "key": "structure_shift_confirmed"},
                ],
            },
            "required_liquidity_events": [
                {"side": "BSL", "level": "2000.50", "timeframe": "M1", "require_close_back": True},
            ],
        },
        "collection_requirements": {
            "required_sweep_levels": ["2000.50"],
            "sweep_side": "BSL",
            "sweep_sequence": ["SWEEP", "DISPLACEMENT", "SHIFT"],
            "sweep_timeframe": "M1",
            "rejection_definition": {"require_close_back": True},
            "shadow_delta_requirement": {
                "required": True,
                "timeframe": "M1",
                "min_wick_to_body_ratio": "3.0",
                "doji_body_epsilon": "0.02",
                "doji_min_wick_size": "0.50",
                "doji_min_wick_range_share": "0.60",
            },
            "displacement_definition": {
                "atr_period": 5,
                "min_atr_multiple": "1.5",
                "min_body_ratio": "0.6",
                "require_fvg": True,
                "fvg_boundary_mode": boundary_mode,
                "min_fvg_size": "0.10",
            },
            "displacement_timeframe": "M1",
            "displacement_candle_window": [1, 3],
            "structure_shift_definition": {"require_displacement": True},
            "mss_reference_rule": {"swing_mode": "EXPLICIT_LEVEL", "explicit_level": "1999.80", "explicit_swing_id": "SWING_LOW_1999_80"},
            "mss_timeframes": mss_tfs or ["M1", "M5"],
            "mss_timeframe_operator": mss_op,
        },
        "pda_context": {
            "pda_type": "ORDER_BLOCK",
            "pda_low": "1999.00",
            "pda_high": "2000.50",
            "pda_rank": 1,
            "pda_anchor": {"timeframe": "M5", "max_valid_touches": 3},
            "pda_validity_conditions": {
                "op": "ALL_OF",
                "conditions": [
                    {"op": "FACT", "key": "pda_dol_aligned"},
                    {"op": "FACT", "key": "pda_not_consumed"},
                ],
            },
            "breaker_precedence_conditions": {"required_clear": False},
            "opposing_fvg_rules": {"timeframes": ["M5", "M15"], "boundary_mode": boundary_mode, "min_gap_size": "0.10"},
            "existing_opposing_fvgs": existing_opp_fvgs or [],
            "dynamic_opposing_fvg_detection": dynamic_opp_fvg,
            "ifvg_confirmation_rules": {"inversion_timeframes": ["M1", "M5", "M15"]},
        },
        "execution_model": {
            "primary_entry_model": primary_model,
            "model_parameters": model_params or {},
            "execution_method": exec_method,
            "entry_anchor_rule": {"anchor": "MSS_CLOSE"},
            "entry_price_formula": {"quote": "BID"},
            "post_confirmation_action": post_action,
            "retracement_required": retracement_required,
            "retracement_definition": {"zone": "FVG"} if retracement_required else None,
            "dynamic_entry_refinement_allowed": False,
            "authorized_execution_boundaries": {"low": "1997.50", "high": "2001.00"},
            "missed_entry_condition": {"max_chase_price": "1997.00", "boundary_exit_is_missed": True},
        },
        "final_gates": {
            "allowed_kill_zones": allowed_kzs or ["NY_PRE_OPEN_KZ", "NY_AM_KZ"],
            "macro_conditions": {"op": "FACT", "key": "setup_valid_facts_ready"},
            "collection_grade_required": req_grade or ["A"],
            "conviction_required": req_conv or ["A"],
            "minimum_rr": min_rr,
            "minimum_rr_target": min_rr_target,
            "maximum_spread": "0.35",
            "re_evaluation_conditions": {"op": "FACT", "key": "setup_valid_facts_ready"},
            "mandatory_gates": {"op": "FACT", "key": "trap_complete"},
            "forbidden_conditions": {"op": "FACT", "key": "is_late_ny"},
        },
        "conflict_resolutions": resolutions,
    }


def make_clean_short_bars(include_invalidation: bool = False, forming_inv: bool = False,
                          disp_wick_only: bool = False, no_disp: bool = False,
                          doji_sweep: bool = False, opp_fvg_uninverted: bool = False):
    """Build deterministic Bid bars for a textbook SHORT setup:
    - bars 0..9: calm approach (range ~0.50 -> ATR5 ~ 0.50)
    - bar 10 (close T0+11m): BSL sweep above 2000.50 to 2001.20 w/ strong upper wick >= 3x body, close 2000.10
    - bar 11 (close T0+12m): Displacement bearish candle closing at 1998.80 (below MSS 1999.20!), leaving FVG
    - bar 12 (close T0+13m): Follow-through bearish candle creating the 3-bar FVG (bar10.low > bar12.high)
    """
    m1 = [
        mk_bar("M1", i, "2000.00", "2000.20", "1999.90", "2000.05")
        for i in range(10)
    ]
    if doji_sweep:
        # True zero-body doji sweep: O=2000.30, C=2000.30, H=2000.90 (upper wick 0.60), L=2000.25
        m1.append(mk_bar("M1", 10, "2000.30", "2000.90", "2000.25", "2000.30"))
    else:
        # Upper wick = 2000.90 - 2000.30 = 0.60; body = 0.10 -> ratio = 6.0x >= 3.0x
        m1.append(mk_bar("M1", 10, "2000.20", "2000.90", "2000.15", "2000.30"))

    if disp_wick_only:
        # Wicks below 1999.80, but BODY closes at 1999.85 (must NOT break MSS!)
        m1.append(mk_bar("M1", 11, "2000.30", "2000.35", "1999.40", "1999.85"))
        m1.append(mk_bar("M1", 12, "1999.85", "1999.95", "1999.55", "1999.82"))
    elif no_disp:
        # Small weak candle breaks 1999.80 (NOT displacement)
        m1.append(mk_bar("M1", 11, "1999.95", "2000.00", "1999.65", "1999.70"))
        m1.append(mk_bar("M1", 12, "1999.70", "1999.80", "1999.55", "1999.65"))
    else:
        # Strong displacement bar: body=0.80, range=0.85 (ratio 0.94 >= 0.6; 0.85/0.35=2.4x ATR >= 1.5)
        # Closes at 1999.50 < MSS 1999.80!
        m1.append(mk_bar("M1", 11, "2000.30", "2000.35", "1999.50", "1999.50"))
        # bar 12 high = 1999.80 < bar 10 low = 2000.15 -> bearish FVG [1999.80, 2000.15] (size 0.35 >= 0.10)
        m1.append(mk_bar("M1", 12, "1999.50", "1999.80", "1999.35", "1999.45"))

    m5 = [
        mk_bar("M5", 0, "2000.00", "2000.25", "1999.90", "2000.10"),
        mk_bar("M5", 5, "2000.10", "2000.40", "1999.90", "2000.20"),
    ]
    if include_invalidation:
        # Closed M5 bar ABOVE invalidation_level 2001.00 (permanent invalidation!)
        m5.append(mk_bar("M5", 10, "2000.10", "2001.50", "2000.00", "2001.20", closed=True))
    elif forming_inv:
        # FORMING M5 bar temporarily above invalidation (must NOT finalize/invalidate!)
        m5.append(mk_bar("M5", 10, "2000.10", "2001.50", "2000.00", "2001.20", closed=False))
    else:
        m5.append(mk_bar("M5", 10, "2000.20", "2000.90", "1999.35", "1999.45", closed=True))

    return {"M1": m1, "M5": m5, "M15": [mk_bar("M15", 0, "2000.00", "2000.90", "1999.35", "1999.45", closed=True)]}


def run_eval(contract: dict, bars_by_tf: dict, bid="1999.45", ask="1999.65",
             now_offset_min: int = 15, connected: bool = True, live_mode: bool = False,
             live_flag: bool = False, tick_ts_ms: int | None = None, seq: int = 1,
             external_facts: dict | None = None):
    now_ms = T0 + now_offset_min * MIN_MS
    db = ZFDatabase(":memory:")
    cfg = ZFConfig(mode="live" if live_mode else "paper", live_enter_now_enabled=live_flag)
    engine = ZeroFloatEngine(db, cfg)
    c = engine.register_contract(contract, XAU_SPEC, T0)
    tick = Tick.from_raw("XAUUSD", bid, ask, now_ms if tick_ts_ms is None else tick_ts_ms, now_ms, seq)
    out = engine.evaluate_setup(
        c["identity"]["setup_id"], c["identity"]["setup_version"],
        tick=tick, raw_bars_by_tf=bars_by_tf, connected=connected, now_ms=now_ms,
        external_facts=external_facts,
    )
    return out, engine, db


def run_eval_legacy(contract: dict, bars_by_tf: dict, **kw):
    """Models a setup stored BEFORE the canonical fact-key rule (live-diagnostics audit #4).

    Registration skips ONLY the fact-slot key check; evaluation stays fully active. The
    fail-closed behaviour under test is unchanged: an UNKNOWN fact never passes a gate."""
    with mock.patch("zf_v6.conditions.check_fact_key", lambda *a, **k: None):
        return run_eval(contract, bars_by_tf, **kw)



def test_no_execution_code_in_zf_v6():
    forbidden = ("ProtoOA", "NewOrder", "order_send", "MetaTrader5", "ClosePosition", "AmendPosition", "PlaceOrder")
    for p in Path("zf_v6").rglob("*.py"):
        src = p.read_text(encoding="utf-8")
        for tok in forbidden:
            assert tok not in src, f"Forbidden broker execution token {tok!r} in {p}"
    print("OK: zero order/broker execution code in zf_v6/")


def test_contract_validation_and_schema():
    schema = export_json_schema()
    assert schema["title"].startswith("MULTISNIPER07 v6.0")
    assert len(ENTRY_MODEL_REGISTRY) == 22
    assert len(STRATEGY_CONFLICTS) == 14

    # Deprecated v6.0 contract (misnumbered model IDs) MUST be rejected explicitly
    old_ver = base_short_contract()
    old_ver["identity"]["contract_version"] = "6.0"
    try:
        parse_and_validate_contract(old_ver, XAU_SPEC)
        raise AssertionError("deprecated v6.0 contract must be rejected")
    except ValueError as e:
        assert "DEPRECATED" in str(e)

    # Free-text trigger rejected
    bad = base_short_contract()
    bad["trap_context"]["required_trap_completion"] = "wait for sweep then enter"
    try:
        parse_and_validate_contract(bad, XAU_SPEC)
        raise AssertionError("free-text condition must be rejected")
    except ValueError as e:
        assert "no free-text" in str(e)

    # Non-tick-aligned price rejected
    bad2 = base_short_contract()
    bad2["original_levels"]["projected_entry"] = "2000.005"
    try:
        parse_and_validate_contract(bad2, XAU_SPEC)
        raise AssertionError("non-tick-aligned price must be rejected")
    except ValueError as e:
        assert "tick_size" in str(e)

    # Multi-model blending rejected
    bad3 = base_short_contract()
    bad3["execution_model"]["primary_entry_model"] = [1, 7]
    try:
        parse_and_validate_contract(bad3, XAU_SPEC)
        raise AssertionError("model list blending must be rejected")
    except ValueError as e:
        assert "EXACTLY ONE" in str(e)

    # Valid contract passes & Kleene tri-state AST enforces UNKNOWN != PASS
    validate_condition({"op": "SEQUENCE", "conditions": [
        {"op": "FACT", "key": "a"}, {"op": "FACT", "key": "b"}
    ]})
    res = evaluate_condition({"op": "ALL_OF", "conditions": [
        {"op": "FACT", "key": "a"}, {"op": "FACT", "key": "missing"}
    ]}, {"a": {"value": True, "timestamp_ms": 1}})
    assert res.status == UNKNOWN
    seq_bad = evaluate_condition({"op": "SEQUENCE", "conditions": [
        {"op": "FACT", "key": "a"}, {"op": "FACT", "key": "b"}
    ]}, {"a": {"value": True, "timestamp_ms": 200}, "b": {"value": True, "timestamp_ms": 100}})
    assert seq_bad.status == FAIL
    print("OK: contract schema, tick alignment, AST validation & Kleene tri-state")


def test_dst_aware_sessions():
    # Winter EST (UTC-5): 14:00 UTC = 09:00 NY (NY_PRE_OPEN_KZ & NY_AM_KZ)
    s_winter = session_state(int(datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc).timestamp() * 1000))
    assert "NY_PRE_OPEN_KZ" in s_winter.active_kill_zones
    assert not s_winter.is_ny_lunch
    # Summer EDT (UTC-4): 16:00 UTC = 12:00 NY (NY Lunch binary deadzone!)
    s_summer_lunch = session_state(int(datetime(2026, 7, 15, 16, 0, tzinfo=timezone.utc).timestamp() * 1000))
    assert s_summer_lunch.is_ny_lunch
    print("OK: DST-aware NY sessions & Tirane display")


def test_19_edge_scenarios():
    # 1. Clean valid SHORT setup -> confirms & builds concise signal (paper mode -> should_emit_signal=False!)
    bars = make_clean_short_bars()
    out, _, db = run_eval(base_short_contract(), bars, live_mode=False, live_flag=False)
    assert out.engine_status == "EXECUTABLE_ALERTED", out.blocking_reasons
    assert out.setup_valid and out.confirmation_complete and out.execution_valid
    assert not out.should_emit_signal, "paper mode MUST NOT emit live Telegram!"
    assert "MULTISNIPER07 v6.0" in out.telegram_text
    assert "REAL CONFIRMATION — ENTER NOW" in out.telegram_text
    assert "1999.45 (BID)" in out.telegram_text
    assert "0.5R" not in out.telegram_text
    db.close()

    # 2. Live double guard: mode=live AND live_enter_now=True -> emits ONCE, then deduplicates!
    db_live = ZFDatabase(":memory:")
    eng_live = ZeroFloatEngine(db_live, ZFConfig(mode="live", live_enter_now_enabled=True))
    eng_live.register_contract(base_short_contract(setup_id="LIVE-DEDUP"), XAU_SPEC, T0)
    tick = Tick.from_raw("XAUUSD", "1999.45", "1999.65", T0 + 15 * MIN_MS, T0 + 15 * MIN_MS, 1)
    o1 = eng_live.evaluate_setup("LIVE-DEDUP", 1, tick=tick, raw_bars_by_tf=bars, connected=True, now_ms=T0 + 15 * MIN_MS)
    o2 = eng_live.evaluate_setup("LIVE-DEDUP", 1, tick=tick, raw_bars_by_tf=bars, connected=True, now_ms=T0 + 15 * MIN_MS)
    assert o1.should_emit_signal is True and o2.should_emit_signal is False
    assert len(db_live.list_signals(setup_id="LIVE-DEDUP")) == 1
    db_live.close()

    # 3. Zone touch alone (no sweep/disp/MSS) -> NOT confirmed, NOT complete
    touch_only = {"M1": [mk_bar("M1", i, "1999.50", "2000.20", "1999.40", "1999.80") for i in range(12)],
                  "M5": [mk_bar("M5", 0, "1999.50", "2000.20", "1999.40", "1999.80")]}
    out, _, _ = run_eval(base_short_contract(), touch_only, bid="1999.80", ask="2000.00")
    assert not out.confirmation_complete and out.engine_status == "WATCHING"

    # 4. Forming M5 candle beyond invalidation must NOT finalize invalidation!
    out, _, _ = run_eval(base_short_contract(), make_clean_short_bars(forming_inv=True), now_offset_min=13)
    assert out.engine_status != "INVALIDATED"

    # 5. Closed M5 breach BEFORE trigger -> PERMANENTLY INVALIDATED (never revives even on clean bars!)
    inv_bars = make_clean_short_bars(include_invalidation=True)
    db_inv = ZFDatabase(":memory:")
    eng_inv = ZeroFloatEngine(db_inv, ZFConfig(mode="live", live_enter_now_enabled=True))
    eng_inv.register_contract(base_short_contract(setup_id="PERM-INV"), XAU_SPEC, T0)
    tick_inv = Tick.from_raw("XAUUSD", "1999.45", "1999.65", T0 + 16 * MIN_MS, T0 + 16 * MIN_MS, 1)
    oi1 = eng_inv.evaluate_setup("PERM-INV", 1, tick=tick_inv, raw_bars_by_tf=inv_bars, connected=True, now_ms=T0 + 16 * MIN_MS)
    assert oi1.engine_status == "INVALIDATED"
    oi2 = eng_inv.evaluate_setup("PERM-INV", 1, tick=tick_inv, raw_bars_by_tf=bars, connected=True, now_ms=T0 + 17 * MIN_MS)
    assert oi2.engine_status == "INVALIDATED" and not oi2.should_emit_signal
    db_inv.close()

    # 6. Wick-only MSS break must NOT pass
    out, _, _ = run_eval(base_short_contract(), make_clean_short_bars(disp_wick_only=True))
    assert not out.confirmation_complete and out.engine_status == "WATCHING"

    # 7. Weak break without displacement must NOT pass
    out, _, _ = run_eval(base_short_contract(), make_clean_short_bars(no_disp=True))
    assert not out.confirmation_complete

    # 8. Zero-body doji sweep handled safely without ZeroDivisionError
    out, _, _ = run_eval(base_short_contract(), make_clean_short_bars(doji_sweep=True))
    assert out.engine_status == "EXECUTABLE_ALERTED", out.blocking_reasons
    assert out.evidence["collection"]["sweep"]["shadow_delta"]["is_doji"] is True

    # 9. Un-inverted opposing FVG blocks entry + Type 4 trap check (bar12 closes 1999.45 > lower 1999.00)
    opp_fvg = [{"fvg_id": "M5:OPP:1", "tf": "M5", "side": "BULL", "lower": "1999.00", "upper": "1999.70", "created_at_ms": T0 + 60_000}]
    out, _, _ = run_eval(base_short_contract(existing_opp_fvgs=opp_fvg), bars)
    assert not out.confirmation_complete
    assert out.gate_matrix["18_opposing_fvg_ifvg"]["status"] in (PENDING, FAIL)

    # 10. Opposing FVG body-close inversion passes! (bar12 closes at 1999.45 < lower 1999.55)
    opp_fvg_inv = [{"fvg_id": "M5:OPP:2", "tf": "M5", "side": "BULL", "lower": "1999.55", "upper": "2000.00", "created_at_ms": T0 + 60_000}]
    out, _, _ = run_eval(base_short_contract(existing_opp_fvgs=opp_fvg_inv), bars)
    assert out.engine_status == "EXECUTABLE_ALERTED", out.blocking_reasons

    # 11. Type 6 displacement-as-lure candle excluded from displacement evidence
    out, _, _ = run_eval(base_short_contract(trap_type="TYPE_6_DISPLACEMENT_AS_LURE_TRAP"), bars)
    assert out.evidence["trap"]["trap_type"] == "TYPE_6_DISPLACEMENT_AS_LURE_TRAP"

    # 12. NEEDS_CLARIFICATION model (#2) and UNSUPPORTED filter model (#15) fail closed
    for mid in (2, 15):
        out, _, _ = run_eval(base_short_contract(primary_model=mid), bars)
        assert not out.execution_valid
        assert out.gate_matrix["28_execution_model_and_price"]["status"] == "UNSUPPORTED"

    # 13. Missed entry (price already ran beyond max_chase_price 1997.00) -> MISSED_ENTRY
    out, _, _ = run_eval(base_short_contract(), bars, bid="1996.50", ask="1996.70")
    assert out.engine_status == "MISSED_ENTRY" and not out.execution_valid

    # 14. Live spread too wide blocks execution
    out, _, _ = run_eval(base_short_contract(), bars, bid="1998.60", ask="1999.50")
    assert not out.execution_valid and out.gate_matrix["26_spread_within_limit"]["status"] == FAIL

    # 15. Unresolved strategy conflicts (empty conflict_resolutions) stay strictly fail-closed
    out, _, _ = run_eval(base_short_contract(conflict_resolutions={}, invalidation_op="UNRESOLVED", mss_op="UNRESOLVED"), bars)
    assert out.zero_float_status == "CONFLICT_UNRESOLVED" and not out.execution_valid

    # 16. Trap score set without C10 resolution fails closed
    out, _, _ = run_eval(base_short_contract(trap_score=8), bars)
    assert out.gate_matrix["12_trap_phase_complete"]["status"] == "CONFLICT_UNRESOLVED"

    # 17. ILOS locked primary objective already hit -> NEEDS_REANALYSIS
    hit_bars = make_clean_short_bars()
    hit_bars["M5"].append(mk_bar("M5", 10, "1999.00", "1999.00", "1979.50", "1985.00"))
    out, _, _ = run_eval(base_short_contract(), hit_bars)
    assert out.engine_status == "NEEDS_REANALYSIS"

    # 18. Data feed disconnected / stale tick blocks execution
    out, _, _ = run_eval(base_short_contract(), bars, connected=False)
    assert not out.execution_valid and out.gate_matrix["04_broker_connected"]["status"] == FAIL
    out, _, _ = run_eval(base_short_contract(), bars, tick_ts_ms=T0 - 60_000)
    assert not out.execution_valid and out.gate_matrix["05_feed_data_reliable"]["status"] == FAIL

    # 19. Conviction C cannot auto-upgrade on touch alone; Grade B without HTF alignment blocked under C09
    out, _, _ = run_eval(base_short_contract(orig_conviction="C", req_conv=["A", "B"]), touch_only, bid="1999.80", ask="2000.00")
    assert out.evidence["collection"]["grade"] == "D"
    assert not out.confirmation_complete

    # Also test post-confirmation invalidation transition
    db_pc = ZFDatabase(":memory:")
    eng_pc = ZeroFloatEngine(db_pc, ZFConfig(mode="live", live_enter_now_enabled=True))
    eng_pc.register_contract(base_short_contract(setup_id="POST-CONF"), XAU_SPEC, T0)
    t_now = Tick.from_raw("XAUUSD", "1999.45", "1999.65", T0 + 15 * MIN_MS, T0 + 15 * MIN_MS, 1)
    assert eng_pc.evaluate_setup("POST-CONF", 1, tick=t_now, raw_bars_by_tf=bars, connected=True, now_ms=T0 + 15 * MIN_MS).engine_status == "EXECUTABLE_ALERTED"
    bars_after = make_clean_short_bars()
    bars_after["M5"].append(mk_bar("M5", 15, "2000.00", "2002.00", "1999.90", "2001.90", closed=True))
    pc_out = eng_pc.evaluate_setup("POST-CONF", 1, tick=t_now, raw_bars_by_tf=bars_after, connected=True, now_ms=T0 + 21 * MIN_MS)
    assert pc_out.engine_status == "POST_CONFIRM_INVALIDATED"
    db_pc.close()

    # Also test SQLite file restart persistence
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "zf_test.db"
        db1 = ZFDatabase(p)
        e1 = ZeroFloatEngine(db1, ZFConfig(mode="paper", live_enter_now_enabled=False))
        e1.register_contract(base_short_contract(setup_id="RESTART-1"), XAU_SPEC, T0)
        db1.close()
        db2 = ZFDatabase(p)
        e2 = ZeroFloatEngine(db2, ZFConfig(mode="paper", live_enter_now_enabled=False))
        assert e2.db.schema_version() == 12
        res_out = e2.evaluate_setup("RESTART-1", 1, tick=t_now, raw_bars_by_tf=bars, connected=True, now_ms=T0 + 15 * MIN_MS)
        assert res_out.engine_status == "EXECUTABLE_ALERTED"
        db2.close()

    # Also test replay honesty: OHLC -> intrabar_ordering_verified=False; tick -> True
    ohlc_m = replay_ohlc(base_short_contract(setup_id="REP-OHLC"), XAU_SPEC, bars, spread=Decimal("0.20"))
    assert ohlc_m["intrabar_ordering_verified"] is False
    tick_m = replay_ticks(base_short_contract(setup_id="REP-TICK"), XAU_SPEC, [t_now], bars)
    assert tick_m["intrabar_ordering_verified"] is True

    print("OK: all 19+ edge scenarios, post-confirm invalidation, SQLite restart & replay honesty passed")


def test_collection_conflicts_and_ordering():
    bars = make_clean_short_bars()

    # C03 resolution must resolve an UNRESOLVED operator and agree with its declared timeframe set.
    c03 = parse_and_validate_contract(
        base_short_contract(mss_op="UNRESOLVED", mss_tfs=["M1", "M5"]), XAU_SPEC
    )
    resolved = evaluate_collection(c03, bars, htf_aligned=True)
    assert resolved["structure_shift"]["status"] == "PASS", resolved["structure_shift"]
    assert resolved["authorized"] and resolved["status"] == "PASS", resolved

    mismatch = parse_and_validate_contract(
        base_short_contract(mss_op="ALL_OF", mss_tfs=["M1", "M5"]), XAU_SPEC
    )
    rejected = evaluate_collection(mismatch, bars, htf_aligned=True)
    assert rejected["status"] == "CONFLICT_UNRESOLVED" and not rejected["authorized"]
    assert "conflicts with mss_timeframe_operator" in rejected["structure_shift"]["detail"]

    no_c03_res = base_short_contract()["conflict_resolutions"].copy()
    no_c03_res.pop("C03_MSS_TIMEFRAME_OP")
    duplicate_tf = parse_and_validate_contract(
        base_short_contract(mss_op="ALL_OF", mss_tfs=["M1", "M1"], conflict_resolutions=no_c03_res), XAU_SPEC
    )
    duplicate = evaluate_collection(duplicate_tf, bars, htf_aligned=True)
    assert duplicate["status"] == "CONFLICT_UNRESOLVED" and not duplicate["authorized"]
    assert "unique list" in duplicate["structure_shift"]["detail"]

    # The only allowed C14 resolution is mandatory and the chronology is Sweep -> Displacement -> Shift.
    no_c14_res = base_short_contract()["conflict_resolutions"].copy()
    no_c14_res.pop("C14_MODULE_03_VS_05_ORDER")
    missing_c14 = parse_and_validate_contract(base_short_contract(conflict_resolutions=no_c14_res), XAU_SPEC)
    blocked = evaluate_collection(missing_c14, bars, htf_aligned=True)
    assert blocked["status"] == "CONFLICT_UNRESOLVED" and not blocked["authorized"]
    assert "C14_MODULE_03_VS_05_ORDER" in blocked["reason"]

    out_of_order_bars = make_clean_short_bars()
    # A valid post-sweep MSS/displacement candle comes first, but it does not leave the required FVG;
    # the later displacement/FVG satisfies Step 2. The former code incorrectly authorized this ordering.
    out_of_order_bars["M1"][12] = mk_bar("M1", 12, "1999.50", "2000.20", "1999.35", "1999.45")
    out_of_order_bars["M1"].append(mk_bar("M1", 13, "1999.40", "1999.40", "1998.45", "1998.50"))
    out_of_order = evaluate_collection(parse_and_validate_contract(base_short_contract(), XAU_SPEC),
                                       out_of_order_bars, htf_aligned=True)
    assert out_of_order["steps_met"] == 3, out_of_order
    assert out_of_order["structure_shift"]["timestamp_ms"] < out_of_order["displacement"]["displacement_ts_ms"]
    assert not out_of_order["order_ok"] and not out_of_order["authorized"]
    assert out_of_order["status"] == "FAIL" and out_of_order["order_policy"]["status"] == "FAIL"

    # For M1 AND M5, a late M5 shift cannot hide an earlier M1 shift that preceded displacement.
    all_of_raw = base_short_contract(mss_op="UNRESOLVED", mss_tfs=["M1", "M5"])
    all_of_raw["conflict_resolutions"]["C03_MSS_TIMEFRAME_OP"] = "M1_AND_M5"
    all_of = parse_and_validate_contract(all_of_raw, XAU_SPEC)
    clean = evaluate_collection(parse_and_validate_contract(base_short_contract(), XAU_SPEC), bars, htf_aligned=True)
    disp_ts = clean["displacement"]["displacement_ts_ms"]
    assert disp_ts is not None, clean["displacement"]

    def mixed_timeframe_shifts(tf_bars, **_kwargs):
        tf = tf_bars[0].tf
        event = StructureBreak(
            break_type="MSS", direction="BEARISH", reference_swing_id=f"TEST-{tf}",
            reference_swing_level=Decimal("1999.80"), reference_timeframe=tf,
            break_candle_id=f"TEST-{tf}-BREAK", break_candle_close=Decimal("1999.00"),
            displacement_evidence={"test": True},
            confirmation_timestamp=disp_ts - 1 if tf == "M1" else disp_ts + 1,
            post_collection=True, validity="VALID",
        )
        return {"valid_mss": [event]}

    with mock.patch("zf_v6.collection.detect_structure_events", side_effect=mixed_timeframe_shifts):
        mixed_order = evaluate_collection(all_of, bars, htf_aligned=True)
    assert mixed_order["steps_met"] == 3 and not mixed_order["order_ok"], mixed_order
    assert mixed_order["order_policy"]["status"] == "FAIL" and not mixed_order["authorized"], mixed_order

    # C05 numeric/FVG thresholds are explicit; missing fields no longer fall through to permissive defaults.
    for key in ("require_fvg", "min_fvg_size"):
        raw = base_short_contract()
        raw["collection_requirements"]["displacement_definition"].pop(key)
        result = evaluate_collection(parse_and_validate_contract(raw, XAU_SPEC), bars, htf_aligned=True)
        assert result["status"] == "CONFLICT_UNRESOLVED" and not result["authorized"]
        assert key in result["displacement"]["detail"]

    # A C06 generic resolution cannot silently replace the missing approach pivot width with k=2.
    no_pivot = base_short_contract()
    no_pivot["collection_requirements"]["mss_reference_rule"] = {"swing_mode": "APPROACH_EXTREME_SWING"}
    approach_bars = make_clean_short_bars()
    approach_bars["M1"][6] = mk_bar("M1", 6, "2000.00", "2000.20", "1999.70", "2000.05")
    result = evaluate_collection(parse_and_validate_contract(no_pivot, XAU_SPEC), approach_bars, htf_aligned=True)
    assert result["status"] == "CONFLICT_UNRESOLVED" and not result["authorized"]
    assert "requires explicit pivot_k" in result["structure_shift"]["detail"]

    # C08 timeframe and doji thresholds must match the sweep bars and be explicit.
    wrong_tf = base_short_contract()
    wrong_tf["collection_requirements"]["shadow_delta_requirement"]["timeframe"] = "M5"
    result = evaluate_collection(parse_and_validate_contract(wrong_tf, XAU_SPEC), bars, htf_aligned=True)
    assert result["status"] == "CONFLICT_UNRESOLVED" and not result["authorized"]
    assert "must match sweep_timeframe" in result["sweep"]["detail"]

    no_doji_threshold = base_short_contract()
    no_doji_threshold["collection_requirements"]["shadow_delta_requirement"].pop("doji_min_wick_size")
    result = evaluate_collection(parse_and_validate_contract(no_doji_threshold, XAU_SPEC), bars, htf_aligned=True)
    assert result["status"] == "CONFLICT_UNRESOLVED" and not result["authorized"]
    assert "doji_min_wick_size" in result["sweep"]["detail"]
    print("OK: C03/C14 policy application, chronology, and explicit C05/C06/C08 fail-closed checks")


def test_btcusd_dynamic_sl_and_legacy_blocking():
    # BTCUSD dynamic SL check ($50 min, $150 standard, up to 1.2% w/ sl_override_reason)
    btc = base_short_contract(setup_id="BTC-SL")
    btc["identity"]["symbol"] = "BTCUSD"
    btc["original_levels"] = {
        "real_zone_low": "90000.00", "real_zone_high": "90080.00",
        "projected_entry": "90050.00", "structural_sl": "90120.00",  # $70 risk -> valid calm
        "tp1": "89800.00", "tp2": "89600.00", "tp3": None,
        "invalidation_level": "90100.00", "invalidation_timeframes": ["M5"], "invalidation_operator": "ANY_OF",
    }
    btc["ilos_context"]["primary_liquidity_objective"] = {"level": "89000.00", "side": "SSL"}
    btc["ilos_context"]["current_dol"] = {"level": "89500.00", "side": "SSL"}
    btc["trap_context"]["trap_location"] = {"low": "90000.00", "high": "90100.00"}
    btc["trap_context"]["required_liquidity_events"] = [{"side": "BSL", "level": "90080.00"}]
    btc["collection_requirements"]["required_sweep_levels"] = ["90080.00"]
    btc["collection_requirements"]["mss_reference_rule"] = {"swing_mode": "EXPLICIT_LEVEL", "explicit_level": "90000.00"}
    btc["pda_context"]["pda_low"] = "90000.00"
    btc["pda_context"]["pda_high"] = "90080.00"
    btc["execution_model"]["authorized_execution_boundaries"] = {"low": "89900.00", "high": "90100.00"}
    btc["final_gates"]["maximum_spread"] = "25.00"
    parsed = parse_and_validate_contract(btc, BTC_SPEC)
    assert parsed["identity"]["symbol"] == "BTCUSD"

    # Legacy v6.py NEVER produces HYR TANI or trigger!
    root = {}
    v6.register(root, "XAUUSD", 2, 2000.0, [("A", {
        "side": "LONG", "zone_low": 1998.0, "zone_high": 2000.0, "entry": 1999.0,
        "sl": 1996.0, "tps": [2005.0], "invalidation": 1996.0, "name": "legacy",
    })], T0)
    sc = root["v6"]["watches"]["XAUUSD"]["scenarios"][0]
    assert sc["contract_version"] == "legacy_v0" and sc["trigger"] is None and sc["non_executable"] is True
    # Even a huge bullish M1 candle closing way past old +0.5R NEVER returns 'entered'
    ev = v6.advance(sc, [(T0 + MIN_MS, 1999.0, 2004.0, 1998.5, 2003.5, 100)], [], 2003.5, T0 + 2 * MIN_MS, T0, T0 + 86_400_000)
    assert ev != "entered"

    # confirmation.on_register blocks legacy_v0 in UNIFIED_PAPER/UNIFIED_LIVE, and preserves PR #35 in LEGACY_COMPATIBILITY
    import os
    os.environ["CONFIRMATION_SYSTEM_ENABLED"] = "true"
    os.environ["CONFIRMATION_MODE"] = "simulation"
    os.environ.pop("CONFIRMATION_ALLOW_LEGACY_V6", None)
    os.environ["OPERATING_MODE"] = "UNIFIED_PAPER"
    confirmation.config.settings.cache_clear()
    try:
        txt = confirmation.on_register(root, "XAUUSD", root["v6"]["watches"]["XAUUSD"], T0)
        assert "LEGACY_V0 NON-EXECUTABLE" in txt
        os.environ["OPERATING_MODE"] = "LEGACY_COMPATIBILITY"
        confirmation.config.settings.cache_clear()
        txt_compat = confirmation.on_register(root, "XAUUSD", root["v6"]["watches"]["XAUUSD"], T0)
        assert "WAITING_FOR_ZONE_TOUCH" in txt_compat
    finally:
        for k in ("OPERATING_MODE", "CONFIRMATION_SYSTEM_ENABLED", "CONFIRMATION_MODE"):
            os.environ.pop(k, None)
        confirmation.config.settings.cache_clear()
    print("OK: BTCUSD dynamic SL contract & legacy_v0 hard block verified")


def test_confirmation_sell_side_flip_bug_fixes():
    # Verify SELL-side requiredSweep (liquidity.py) and requiredIfvgLevel (price_action.py) now work in flipped space!
    setup = {
        "setupId": "SELL-FIX", "source": "MASTER_V6", "pair": "XAUUSD", "symbol": "XAUUSD",
        "direction": "SELL", "zoneLow": 2000.0, "zoneHigh": 2002.0, "entry": 2001.0,
        "stopLoss": 2004.0, "takeProfits": [1994.0], "invalidation": 2003.5,
        "momentumTrigger": None, "requiredSweep": 2002.5, "requiredIfvgLevel": 1999.5,
        "timestamp": T0, "timeframe": "M5", "name": "sell-fix", "digits": 2,
    }
    g = geo(setup)
    raw_m1 = [
        (T0 + 0 * MIN_MS, 2001.0, 2001.5, 2000.5, 2001.0, 10),
        (T0 + 1 * MIN_MS, 2001.0, 2003.0, 2000.8, 2001.8, 15),  # wicks ABOVE 2002.5
        (T0 + 2 * MIN_MS, 2001.8, 2001.9, 1999.0, 1999.2, 20),  # closes BELOW 2002.5 AND BELOW IFVG 1999.5!
    ]
    flipped_m1 = [flip(b, g.s) for b in raw_m1]
    flipped_m5 = [flip((T0, 2001.0, 2003.0, 1999.0, 1999.2, 45), g.s)]
    touch = {"touched": True, "visitStart": T0 + 0 * MIN_MS}

    liq_rep = cf_liq.run(View({"setup": setup, "geo": g, "touch": touch, "m1": flipped_m1, "m5": flipped_m5}, cf_liq.SPEC.inputs))
    assert liq_rep["facts"]["requiredSweepConfirmed"] is True, f"SELL sweep flip bug still broken: {liq_rep}"

    pa_rep = cf_pa.run(View({"setup": setup, "geo": g, "touch": touch, "m1": flipped_m1, "m5": flipped_m5}, cf_pa.SPEC.inputs))
    assert pa_rep["facts"]["requiredFvgInversionConfirmed"] is True, f"SELL IFVG flip bug still broken: {pa_rep}"
    print("OK: SELL-side flip bugs in confirmation/agents/liquidity.py & price_action.py verified fixed")


PENDING_COLLECTION_FACTS = {"pending_obj_collection": {"status": PENDING, "detail": "awaiting objective collection"}}


def _transient_pending_contract(setup_id: str) -> dict:
    """Engine-transient card: relevant HTF conditions include a still-pending fact ->
    _evaluate_ilos returns PENDING with needs_reanalysis=False (the transient-ILOS state
    that was being escalated to NEEDS_REANALYSIS and permanently parked)."""
    c = base_short_contract(setup_id=setup_id)
    c["ilos_context"]["relevant_htf_conditions"] = {
        "op": "ALL_OF",
        "conditions": [
            {"op": "FACT", "key": "thesis_matches_side"},
            {"op": "FACT", "key": "pending_obj_collection"},
        ],
    }
    return c


def _awaiting_collection_contract(setup_id: str) -> dict:
    """Shared-facts transient: opposite thesis awaiting required objective collection ->
    evaluate_ilos_v2 PENDING / LOCKED_AWAITING_COLLECTION (confirmed production vocabulary)."""
    c = base_short_contract(setup_id=setup_id)
    c["ilos_context"]["thesis_direction"] = "LONG"  # opposite to card side SHORT
    c["ilos_context"]["objective_transition_conditions"] = {"op": "FACT", "key": "objective_locked"}
    c["ilos_context"]["objective_collection_required"] = {"level": "1975.00", "side": "SSL"}  # never swept
    return c


def test_regression_A_transient_ilos_pending_stays_watching_and_active():
    out, engine, db = run_eval_legacy(_transient_pending_contract("XAU-PENDING-A"), make_clean_short_bars(),
                              external_facts=PENDING_COLLECTION_FACTS)
    assert out.evidence["ilos"]["status"] == PENDING
    assert out.evidence["ilos"]["needs_reanalysis"] is False
    assert out.evidence["pda"]["status"] == PENDING
    assert out.evidence["pda"]["needs_reanalysis"] is False
    assert "PDA misaligned with locked ILOS DOL objective" not in json.dumps(out.evidence)
    assert out.engine_status == "WATCHING"
    assert out.setup_valid is False
    row = db.get_setup("XAU-PENDING-A", 1)
    assert row["engine_status"] == "WATCHING"
    assert not row["needs_reanalysis_reason"]
    assert [r["setup_id"] for r in db.list_setups("XAUUSD", active_only=True)] == ["XAU-PENDING-A"]
    # The confirmed shared-facts transient (LOCKED_AWAITING_COLLECTION) must also stay pending.
    from zf_v6.shared_facts import evaluate_ilos_v2
    r = evaluate_ilos_v2(parse_and_validate_contract(_awaiting_collection_contract("XAU-PENDING-A2"), XAU_SPEC),
                         make_clean_short_bars(),
                         {"htf_available": False, "d1_aligned": False, "h4_aligned": False,
                          "h1_aligned": False, "live_htf_aligned": False})
    assert r["objective_status"] == "LOCKED_AWAITING_COLLECTION"
    assert r["status"] == PENDING and r["needs_reanalysis"] is False


def test_regression_B_transient_setup_stays_reevaluable_after_first_no_trade():
    bars = make_clean_short_bars()
    out1, engine, db = run_eval_legacy(_transient_pending_contract("XAU-PENDING-B"), bars,
                                external_facts=PENDING_COLLECTION_FACTS)
    assert out1.engine_status == "WATCHING" and not out1.setup_valid
    assert out1.blocking_reasons  # first evaluation is a NO TRADE
    # A second evaluation on the same engine/db must process the SAME setup again —
    # it must not have been permanently parked by the first transient NO TRADE.
    tick = Tick.from_raw("XAUUSD", "1999.45", "1999.65", T0 + 16 * MIN_MS, T0 + 16 * MIN_MS, 2)
    out2 = engine.evaluate_setup("XAU-PENDING-B", 1, tick=tick, raw_bars_by_tf=bars,
                                 connected=True, now_ms=T0 + 16 * MIN_MS,
                                 external_facts=PENDING_COLLECTION_FACTS)
    assert out2.evidence["snapshot_ts_ms"] == T0 + 16 * MIN_MS  # genuinely re-evaluated
    assert out2.engine_status == "WATCHING"
    assert out2.evidence["ilos"]["status"] == PENDING
    assert "XAU-PENDING-B" in [r["setup_id"] for r in db.list_setups("XAUUSD", active_only=True)]


def test_regression_C_ilos_pending_is_not_pass_and_creates_no_enter_now():
    # Even with live_enter_now armed, PENDING must not become PASS/alignment or emit.
    out, engine, db = run_eval_legacy(_transient_pending_contract("XAU-PENDING-C"), make_clean_short_bars(),
                              live_mode=True, live_flag=True, external_facts=PENDING_COLLECTION_FACTS)
    assert out.evidence["ilos"]["status"] == PENDING
    assert out.evidence["pda"]["status"] == PENDING  # NOT PASS / NOT confirmed alignment
    assert out.setup_valid is False
    assert out.confirmation_complete is False
    assert out.execution_valid is False
    assert out.should_emit_signal is False
    assert out.telegram_text is None
    assert out.zero_float_status == PENDING


def test_regression_D_genuine_ilos_fail_keeps_reanalysis_with_original_reason():
    c = base_short_contract(setup_id="XAU-ILOS-FAIL")
    bars = make_clean_short_bars()
    # New closed M5 candle sweeps the locked primary objective (SSL @ 1980.00) -> genuine ILOS FAIL
    bars["M5"].append(mk_bar("M5", 20, "1981.50", "1981.90", "1978.90", "1979.20"))
    out, engine, db = run_eval(c, bars, now_offset_min=26)
    assert out.evidence["ilos"]["objective_status"] == "HIT_NEEDS_REANALYSIS"
    assert out.evidence["ilos"]["needs_reanalysis"] is True
    assert out.engine_status == "NEEDS_REANALYSIS"
    row = db.get_setup("XAU-ILOS-FAIL", 1)
    assert row["engine_status"] == "NEEDS_REANALYSIS"
    assert "already hit" in row["needs_reanalysis_reason"] and "NEEDS_REANALYSIS" in row["needs_reanalysis_reason"]
    assert "PDA misaligned" not in row["needs_reanalysis_reason"]  # original ILOS reason preserved
    assert db.list_setups("XAUUSD", active_only=True) == []        # still excluded


def test_regression_E_ilos_objective_hit_and_flip_semantics_unchanged():
    from zf_v6.shared_facts import evaluate_ilos_v2
    live_htf = {"htf_available": False, "d1_aligned": False, "h4_aligned": False,
                "h1_aligned": False, "live_htf_aligned": False}
    # objective already hit -> HIT_NEEDS_NEW_ANALYSIS (shared-facts path, unchanged)
    bars = make_clean_short_bars()
    bars["M1"].append(mk_bar("M1", 20, "1986.00", "1986.50", "1983.90", "1984.20"))
    r_hit = evaluate_ilos_v2(parse_and_validate_contract(base_short_contract(setup_id="XAU-E1"), XAU_SPEC), bars, live_htf)
    assert r_hit["objective_status"] == "HIT_NEEDS_NEW_ANALYSIS" and r_hit["needs_reanalysis"] is True
    assert "already hit" in r_hit["reason"]
    # unauthorized objective flip (opposite thesis, no transition AST) -> unchanged
    c_flip = base_short_contract(setup_id="XAU-E2")
    c_flip["ilos_context"]["thesis_direction"] = "LONG"
    r_flip = evaluate_ilos_v2(parse_and_validate_contract(c_flip, XAU_SPEC), make_clean_short_bars(), live_htf)
    assert r_flip["objective_status"] == "NEEDS_NEW_ANALYSIS" and r_flip["needs_reanalysis"] is True
    assert "cannot silently flip objective" in r_flip["reason"]
    # engine-side thesis flip/conflict stays fail-closed with its own reason (unchanged)
    c_conf = base_short_contract(setup_id="XAU-E3")
    c_conf["ilos_context"]["thesis_direction"] = "LONG"
    out3, _, _ = run_eval(c_conf, make_clean_short_bars())
    assert out3.evidence["ilos"]["objective_status"] == "THESIS_CONFLICT"
    assert out3.engine_status == "NEEDS_REANALYSIS"


def _unknown_fact_contract(setup_id: str) -> dict:
    """Card whose relevant_htf_conditions references a fact no evaluator produces
    ('d1_bias' instead of 'd1_aligned') -> ILOS status UNKNOWN (missing fact): the
    transient case seen in production after PR #43, which was being escalated."""
    c = base_short_contract(setup_id=setup_id)
    c["ilos_context"]["relevant_htf_conditions"] = {
        "op": "ALL_OF",
        "conditions": [
            {"op": "FACT", "key": "d1_bias"},
            {"op": "FACT", "key": "thesis_matches_side"},
        ],
    }
    return c


def test_regression_F1_ilos_unknown_missing_fact_stays_watching_and_active():
    out, engine, db = run_eval_legacy(_unknown_fact_contract("XAU-UNKNOWN-F1"), make_clean_short_bars())
    assert out.evidence["ilos"]["status"] == UNKNOWN
    assert out.evidence["ilos"]["needs_reanalysis"] is False
    assert "missing fact 'd1_bias'" in out.evidence["ilos"]["reason"]
    assert out.evidence["pda"]["status"] == PENDING
    assert out.evidence["pda"]["needs_reanalysis"] is False
    assert "PDA misaligned with locked ILOS DOL objective" not in json.dumps(out.evidence)
    assert out.engine_status == "WATCHING"
    assert out.setup_valid is False
    row = db.get_setup("XAU-UNKNOWN-F1", 1)
    assert row["engine_status"] == "WATCHING"
    assert not row["needs_reanalysis_reason"]
    assert [r["setup_id"] for r in db.list_setups("XAUUSD", active_only=True)] == ["XAU-UNKNOWN-F1"]


def test_regression_F2_ilos_unknown_setup_stays_reevaluable():
    bars = make_clean_short_bars()
    out1, engine, db = run_eval_legacy(_unknown_fact_contract("XAU-UNKNOWN-F2"), bars)
    assert out1.engine_status == "WATCHING" and not out1.setup_valid
    assert out1.blocking_reasons  # first evaluation is a NO TRADE
    # Second evaluation on the same engine/db must still process the SAME setup.
    tick = Tick.from_raw("XAUUSD", "1999.45", "1999.65", T0 + 16 * MIN_MS, T0 + 16 * MIN_MS, 2)
    out2 = engine.evaluate_setup("XAU-UNKNOWN-F2", 1, tick=tick, raw_bars_by_tf=bars,
                                 connected=True, now_ms=T0 + 16 * MIN_MS)
    assert out2.evidence["snapshot_ts_ms"] == T0 + 16 * MIN_MS  # genuinely re-evaluated
    assert out2.engine_status == "WATCHING"
    assert "XAU-UNKNOWN-F2" in [r["setup_id"] for r in db.list_setups("XAUUSD", active_only=True)]


def test_regression_F3_ilos_unknown_is_not_pass_and_no_enter_now():
    # Even with live_enter_now armed, UNKNOWN must never count as PASS/alignment or emit.
    out, engine, db = run_eval_legacy(_unknown_fact_contract("XAU-UNKNOWN-F3"), make_clean_short_bars(),
                              live_mode=True, live_flag=True)
    assert out.evidence["ilos"]["status"] == UNKNOWN
    assert out.evidence["pda"]["status"] == PENDING  # NOT PASS / NOT confirmed alignment
    assert out.setup_valid is False
    assert out.confirmation_complete is False
    assert out.execution_valid is False
    assert out.should_emit_signal is False
    assert out.telegram_text is None


def test_regression_F4_genuine_ilos_fail_still_parks_with_original_reason():
    # Case-B shape: explicit False fact in relevant_htf_conditions -> genuine ILOS FAIL.
    c = base_short_contract(setup_id="XAU-FAIL-F4")
    c["ilos_context"]["relevant_htf_conditions"] = {
        "op": "ALL_OF",
        "conditions": [
            {"op": "FACT", "key": "sweep_confirmed", "equals": True},
            {"op": "FACT", "key": "thesis_matches_side"},
        ],
    }
    out, engine, db = run_eval(c, make_clean_short_bars(),
                              external_facts={"sweep_confirmed": {"value": False}})
    assert out.evidence["ilos"]["status"] == FAIL
    assert out.evidence["ilos"]["needs_reanalysis"] is True
    assert "ALL_OF failed: sweep_confirmed=False != True" in out.evidence["ilos"]["reason"]
    assert out.engine_status == "NEEDS_REANALYSIS"
    row = db.get_setup("XAU-FAIL-F4", 1)
    assert row["engine_status"] == "NEEDS_REANALYSIS"
    assert "ILOS relevant HTF condition FAIL" in row["needs_reanalysis_reason"]  # original ILOS reason
    assert "PDA misaligned" not in row["needs_reanalysis_reason"]
    assert db.list_setups("XAUUSD", active_only=True) == []  # still excluded


if __name__ == "__main__":
    test_no_execution_code_in_zf_v6()
    test_contract_validation_and_schema()
    test_dst_aware_sessions()
    test_19_edge_scenarios()
    test_collection_conflicts_and_ordering()
    test_btcusd_dynamic_sl_and_legacy_blocking()
    test_confirmation_sell_side_flip_bug_fixes()
    test_regression_A_transient_ilos_pending_stays_watching_and_active()
    test_regression_B_transient_setup_stays_reevaluable_after_first_no_trade()
    test_regression_C_ilos_pending_is_not_pass_and_creates_no_enter_now()
    test_regression_D_genuine_ilos_fail_keeps_reanalysis_with_original_reason()
    test_regression_E_ilos_objective_hit_and_flip_semantics_unchanged()
    test_regression_F1_ilos_unknown_missing_fact_stays_watching_and_active()
    test_regression_F2_ilos_unknown_setup_stays_reevaluable()
    test_regression_F3_ilos_unknown_is_not_pass_and_no_enter_now()
    test_regression_F4_genuine_ilos_fail_still_parks_with_original_reason()
    print("ALL ZF_V6 TESTS PASSED!")
