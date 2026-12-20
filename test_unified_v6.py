"""Comprehensive End-to-End Verification Suite for Unified MULTISNIPER07 v6.0 (v6.1 contract).

ALL market events in this file are DETERMINISTIC SYNTHETIC streams (clearly labeled SYNTHETIC).
Zero pre-injected future conviction, completed collection, future MSS, or future trap completion!
Zero live broker calls. Zero production Telegram delivery. Zero order execution code.

Covers all 40 required scenarios, all 10 prioritized entry models (1, 4, 5, 6, 7, 8, 9, 19, 20, 22),
mirrored BUY/SELL regression tests, chronological event traces, and replay latency benchmarks.
"""
import asyncio
import json
import os
import tempfile
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from confirmation import config as conf_cfg
from confirmation.agents import ALL as ALL_32_AGENTS, consensus, liquidity, price_action, supervisor
from confirmation.contract import geo
from confirmation.orchestrator import call
from zf_v6 import CONTRACT_VERSION, POLICY_VERSION
from zf_v6.config import ZFConfig
from zf_v6.contract import parse_and_validate_contract
from zf_v6.db import ZFDatabase
from zf_v6.decimal_utils import SymbolSpec, to_decimal
from zf_v6.event_stream import EventMarketCache, LatencyTracker, OrderedEventQueue
from zf_v6.market_feed import Bar, MIN_MS, Tick
from zf_v6.models import ENTRY_MODEL_REGISTRY, FILTER_ONLY_MODELS, IMPLEMENTED_MODELS
from zf_v6.outbox import OutboxDispatcher
from zf_v6.policy import AGENT_OWNERSHIP_MATRIX, export_policy_matrix
from zf_v6.post_signal import PostSignalMonitor
from zf_v6.unified_authority import UnifiedV6Pipeline

# Base time: Wednesday 2026-12-16 08:00 EST (13:00 UTC) -> strictly inside NY AM Model #1 KZ 07:00-09:00 NY!
BASE_DT = datetime(2026, 12, 16, 13, 0, tzinfo=timezone.utc)
T0 = int(BASE_DT.timestamp() * 1000)
# Inactive KZ time: 06:30 EST (11:30 UTC)
T_INACTIVE_KZ = int(datetime(2026, 12, 16, 11, 30, tzinfo=timezone.utc).timestamp() * 1000)
# London SB: 03:30 EST (08:30 UTC)
T_LONDON_SB = int(datetime(2026, 12, 16, 8, 30, tzinfo=timezone.utc).timestamp() * 1000)
# AM SB: 10:30 EST (15:30 UTC)
T_AM_SB = int(datetime(2026, 12, 16, 15, 30, tzinfo=timezone.utc).timestamp() * 1000)
# PM SB: 14:30 EST (19:30 UTC)
T_PM_SB = int(datetime(2026, 12, 16, 19, 30, tzinfo=timezone.utc).timestamp() * 1000)
# NY Lunch: 12:30 EST (17:30 UTC)
T_NY_LUNCH = int(datetime(2026, 12, 16, 17, 30, tzinfo=timezone.utc).timestamp() * 1000)
# Post-Lunch: 13:30 EST (18:30 UTC)
T_POST_LUNCH = int(datetime(2026, 12, 16, 18, 30, tzinfo=timezone.utc).timestamp() * 1000)

BTC_SPEC = SymbolSpec.from_digits("BTCUSD", 2, pip_position=0, tick_size="0.01")
XAU_SPEC = SymbolSpec.from_digits("XAUUSD", 2, pip_position=1, tick_size="0.01")

PAPER_CFG = ZFConfig(
    mode="paper",
    live_enter_now_enabled=False,
    paper_dev_profile="paper_c01_c14",
    require_news_calendar=True,
    require_spread_baseline=False,
)


def mk_bar(tf: str, base_ms: int, offset_min: int, o, h, lo, c, v=100, closed=True) -> Bar:
    span = {"M1": 1, "M5": 5, "M15": 15, "H1": 60, "H4": 240, "D1": 1440}[tf] * MIN_MS
    op = base_ms + offset_min * MIN_MS
    return Bar(
        tf=tf, open_ms=op, close_ms=op + span,
        open=to_decimal(o), high=to_decimal(h), low=to_decimal(lo), close=to_decimal(c),
        volume=to_decimal(v), closed=closed,
    )


def htf_bars(base_ms: int, bias: str = "BEARISH") -> dict[str, list[Bar]]:
    """SYNTHETIC live H1/H4/D1 bars establishing clear directional structure."""
    if bias == "BEARISH":
        h1 = [mk_bar("H1", base_ms, -60 * (12 - i), 47800 - i * 40, 47850 - i * 40, 47700 - i * 40, 47750 - i * 40) for i in range(10)]
        h4 = [mk_bar("H4", base_ms, -240 * (10 - i), 48500 - i * 100, 48550 - i * 100, 48300 - i * 100, 48350 - i * 100) for i in range(8)]
        d1 = [mk_bar("D1", base_ms, -1440 * (5 - i), 49500 - i * 300, 49600 - i * 300, 49000 - i * 300, 49100 - i * 300) for i in range(4)]
    else:
        h1 = [mk_bar("H1", base_ms, -60 * (12 - i), 44000 + i * 40, 44100 + i * 40, 43950 + i * 40, 44060 + i * 40) for i in range(10)]
        h4 = [mk_bar("H4", base_ms, -240 * (10 - i), 43500 + i * 100, 43700 + i * 100, 43450 + i * 100, 43650 + i * 100) for i in range(8)]
        d1 = [mk_bar("D1", base_ms, -1440 * (5 - i), 42500 + i * 300, 43000 + i * 300, 42400 + i * 300, 42900 + i * 300) for i in range(4)]
    return {"H1": h1, "H4": h4, "D1": d1}


def scenario_a_short(
    *,
    setup_id: str = "BTC-SCEN-A-SHORT",
    setup_version: int = 1,
    primary_model: int = 4,  # Canonical #4 Turtle Soup (immediate)
    exec_method: str = "MARKET_ON_CONFIRMED_CLOSE",
    post_action: str = "EXECUTE_IMMEDIATELY_ON_QUOTE",
    retracement_required: bool = False,
    model_params: dict | None = None,
    allowed_kzs: list[str] | None = None,
    auth_low: str = "46900.00",
    auth_high: str = "47250.00",
    dynamic_opp_fvg: bool = True,
    boundary_mode: str = "WICK",
    max_spread: str = "25.00",
    created_at: str = "2026-12-16T08:00:00-05:00",
    valid_until: str = "2026-12-16T17:00:00-05:00",
    conflict_resolutions: dict | None = None,
    sl: str = "47480.00",
    tp1: str = "46129.13",
    tp3: str = "45036.87",
    req_conv: list[str] | None = None,
) -> dict:
    """User-provided BTCUSD SHORT FORMAT B NO TRADE initial snapshot (zero pre-injected future facts!)."""
    res = conflict_resolutions if conflict_resolutions is not None else {
        "C01_MIN_RR": "DUAL_TP1_2_DOL_3",
        "C02_SINGLE_VS_MULTI_MODEL": "STRICT_SINGLE_PRIMARY_MODEL",
        "C03_MSS_TIMEFRAME_OP": "M1_OR_M5",
        "C04_INVALIDATION_TIMEFRAME_OP": "ANY_OF_LISTED_TFS",
        "C05_DISPLACEMENT_DEFINITION": "CONTRACT_EXPLICIT_PARAMS",
        "C06_MSS_SWING_DEFINITION": "CONTRACT_EXPLICIT_SWING_RULE",
        "C07_FVG_BOUNDARY_BODY_VS_WICK": "WICK_BOUNDARY",
        "C08_SHADOW_DELTA_TIMEFRAME": "CONTRACT_EXPLICIT_SHADOW_DELTA",
        "C09_CONVICTION_B_HTF_ALIGNMENT": "REQUIRE_HTF_ALIGNMENT_FOR_B",
        "C10_TRAP_SCORE_FORMULA": "PROPOSED_9_COMPONENT_PAPER_ONLY",
        "C11_SL_BEYOND_PDA_VS_SWEEP": "BEYOND_TRAP_SWEEP_EXTREME_PLUS_SPREAD",
        "C12_KILL_ZONE_WINDOWS": "EXPLICIT_CONTRACT_ALLOWED_KILL_ZONES",
        "C13_XAUUSD_PIP_SIZE": "BROKER_PIP_POSITION",
        "C14_MODULE_03_VS_05_ORDER": "NON_CIRCULAR_SHIFT_COMPLETES_COLLECTION_THEN_VALIDATES_DELIVERY",
    }
    return {
        "identity": {
            "setup_id": setup_id,
            "setup_version": setup_version,
            "strategy_version": "MULTISNIPER07_v6.0",
            "contract_version": "6.1",
            "symbol": "BTCUSD",
            "side": "SHORT",
            "scenario_priority": 1,
            "created_at": created_at,
            "valid_until": valid_until,
            "scenario_status": "NO_TRADE_CONDITIONAL",
            "original_conviction": "C",
            "failed_original_gates": ["collection_incomplete", "trap_engineering", "kill_zone_inactive"],
            "display_label": "BTCUSD SHORT FORMAT B NO TRADE (initial C / D / 1-3 / ENGINEERING)",
        },
        "original_levels": {
            "real_zone_low": "46947.24",
            "real_zone_high": "47174.93",
            "projected_entry": "47062.41",
            "structural_sl": sl,
            "tp1": tp1,
            "tp2": "45535.87",
            "tp3": tp3,
            "invalidation_level": "47452.93",
            "invalidation_timeframes": ["M5", "M15"],
            "invalidation_operator": "ANY_OF",
            "sl_override_reason": "BTC volatility expansion 0.89% <= 1.2% beyond trap extreme + spread",
        },
        "ilos_context": {
            "primary_liquidity_objective": {"level": "45036.87", "side": "SSL"},
            "original_primary_objective": {"level": "45036.87", "side": "SSL"},
            "scenario_objective": {"level": "45036.87", "side": "SSL"},
            "current_dol": {"level": "45036.87", "side": "SSL"},
            "objective_lock_status": "LOCKED",
            "thesis_direction": "SHORT",
            "d1_bias": "BEARISH",
            "h4_bias": "BEARISH",
            "h1_bias": "BEARISH",
            "relevant_htf_conditions": {"op": "FACT", "key": "d1_aligned"},
            "thesis_invalidation_conditions": {"op": "FACT", "key": "never_triggered"},
        },
        "trap_context": {
            "trap_type": "TYPE_1_EQH_BREAKOUT_TRAP",
            "trap_location": {"low": "46947.24", "high": "47174.93"},
            "trap_phase": "ENGINEERING",
            "trap_score": 6,
            "required_trap_completion": {
                "op": "ALL_OF",
                "conditions": [
                    {"op": "FACT", "key": "required_liquidity_events_swept"},
                    {"op": "FACT", "key": "displacement_confirmed"},
                    {"op": "FACT", "key": "structure_shift_confirmed"},
                ],
            },
            "required_liquidity_events": [{"side": "BSL", "level": "47046.20", "timeframe": "M1"}],
        },
        "collection_requirements": {
            "required_sweep_levels": ["47046.20"],
            "sweep_side": "BSL",
            "sweep_sequence": ["BSL_SWEEP_47046_20", "BEARISH_DISPLACEMENT_FVG", "POST_SWEEP_MSS"],
            "sweep_timeframe": "M1",
            "rejection_definition": {"require_close_back": True},
            "shadow_delta_requirement": {
                "required": True,
                "timeframe": "M1",
                "min_wick_to_body_ratio": "3.0",
                "doji_body_epsilon": "1.0",
                "doji_min_wick_size": "20.0",
                "doji_min_wick_range_share": "0.5",
            },
            "displacement_definition": {
                "atr_period": 5,
                "min_atr_multiple": "1.5",
                "min_body_ratio": "0.60",
                "require_fvg": True,
                "fvg_boundary_mode": boundary_mode,
                "min_fvg_size": "10.00",
            },
            "displacement_timeframe": "M1",
            "displacement_candle_window": [1, 3],
            "structure_shift_definition": {"require_displacement": True},
            "mss_reference_rule": {"swing_mode": "EXPLICIT_LEVEL", "explicit_level": "46990.00", "explicit_swing_id": "M1:APPROACH_LOW"},
            "mss_timeframes": ["M1", "M5"],
            "mss_timeframe_operator": "ANY_OF",
            "initial_collection_grade": "D",
            "initial_collection_steps": "1/3",
        },
        "pda_context": {
            "pda_type": "ORDER_BLOCK",
            "pda_low": "46947.24",
            "pda_high": "47174.93",
            "pda_rank": 1,
            "pda_anchor": {"timeframe": "M5", "max_valid_touches": 5},
            "pda_validity_conditions": {
                "op": "ALL_OF",
                "conditions": [
                    {"op": "FACT", "key": "pda_dol_aligned"},
                    {"op": "FACT", "key": "pda_not_consumed"},
                ],
            },
            "breaker_precedence_conditions": {"required_clear": False},
            "opposing_fvg_rules": {"timeframes": ["M5", "M15"], "boundary_mode": boundary_mode, "min_gap_size": "10.00"},
            "existing_opposing_fvgs": [],
            "dynamic_opposing_fvg_detection": dynamic_opp_fvg,
            "ifvg_confirmation_rules": {"inversion_timeframes": ["M1", "M5", "M15"]},
        },
        "execution_model": {
            "primary_entry_model": primary_model,
            "model_parameters": model_params or {},
            "execution_method": exec_method,
            "entry_anchor_rule": {"anchor": "POST_CONFIRMATION"},
            "entry_price_formula": {"quote": "BID"},
            "post_confirmation_action": post_action,
            "retracement_required": retracement_required,
            "retracement_definition": {"zone": "MODEL_TARGET"} if retracement_required else None,
            "dynamic_entry_refinement_allowed": False,
            "authorized_execution_boundaries": {"low": auth_low, "high": auth_high},
            "missed_entry_condition": {"max_chase_price": "46800.00", "boundary_exit_is_missed": True},
        },
        "final_gates": {
            "allowed_kill_zones": allowed_kzs or ["NY_PRE_OPEN_KZ", "NY_AM_KZ"],
            "macro_conditions": {"op": "FACT", "key": "setup_valid_facts_ready"},
            "collection_grade_required": ["A", "B"],
            "conviction_required": req_conv or ["A", "B"],
            "minimum_rr": "2.0",
            "minimum_rr_target": "TP1",
            "dual_target_rr": {"tp1_min_rr": "2.0", "dol_min_rr": "3.0"},
            "maximum_spread": max_spread,
            "re_evaluation_conditions": {"op": "FACT", "key": "setup_valid_facts_ready"},
            "mandatory_gates": {"op": "FACT", "key": "trap_complete"},
            "forbidden_conditions": {"op": "FACT", "key": "is_late_ny"},
        },
        "conflict_resolutions": res,
    }


def scenario_b_long(
    *,
    setup_id: str = "BTC-SCEN-B-LONG",
    thesis_dir: str = "SHORT",
    transition_ast: dict | None = None,
    obj_col_req: dict | None = None,
    primary_model: int = 4,
) -> dict:
    """User-provided BTCUSD LONG Scenario B (opposite to original SHORT objective)."""
    return {
        "identity": {
            "setup_id": setup_id,
            "setup_version": 1,
            "strategy_version": "MULTISNIPER07_v6.0",
            "contract_version": "6.1",
            "symbol": "BTCUSD",
            "side": "LONG",
            "scenario_priority": 2,
            "created_at": "2026-12-16T08:00:00-05:00",
            "valid_until": "2026-12-16T17:00:00-05:00",
            "scenario_status": "NO_TRADE_CONDITIONAL",
            "original_conviction": "C",
            "failed_original_gates": ["objective_opposite", "collection_incomplete"],
            "display_label": "BTCUSD LONG Scenario B",
        },
        "original_levels": {
            "real_zone_low": "44526.01",
            "real_zone_high": "44840.93",
            "projected_entry": "44668.84",
            "structural_sl": "44250.00",
            "tp1": "45600.45",
            "tp2": "46664.50",
            "tp3": "47452.93",
            "invalidation_level": "44275.91",
            "invalidation_timeframes": ["M5", "M15"],
            "invalidation_operator": "ANY_OF",
            "sl_override_reason": "BTC volatility expansion 0.94% <= 1.2% beyond SSL trap extreme + spread",
        },
        "ilos_context": {
            "primary_liquidity_objective": {"level": "44520.00", "side": "SSL"},
            "original_primary_objective": {"level": "44520.00", "side": "SSL"},
            "scenario_objective": {"level": "47452.93", "side": "BSL"},
            "objective_collection_required": obj_col_req,
            "objective_transition_conditions": transition_ast,
            "current_dol": {"level": "47452.93", "side": "BSL"},
            "objective_lock_status": "LOCKED",
            "thesis_direction": thesis_dir,
            "d1_bias": "BEARISH",
            "h4_bias": "BEARISH",
            "h1_bias": "BULLISH",
            "relevant_htf_conditions": {"op": "FACT", "key": "objective_collected"},
            "thesis_invalidation_conditions": {"op": "FACT", "key": "never_triggered"},
        },
        "trap_context": {
            "trap_type": "TYPE_2_EQL_BREAKDOWN_TRAP",
            "trap_location": {"low": "44526.01", "high": "44840.93"},
            "trap_phase": "ENGINEERING",
            "trap_score": 6,
            "required_trap_completion": {
                "op": "ALL_OF",
                "conditions": [
                    {"op": "FACT", "key": "required_liquidity_events_swept"},
                    {"op": "FACT", "key": "displacement_confirmed"},
                    {"op": "FACT", "key": "structure_shift_confirmed"},
                ],
            },
            "required_liquidity_events": [{"side": "SSL", "level": "44520.00", "timeframe": "M1"}],
        },
        "collection_requirements": {
            "required_sweep_levels": ["44520.00"],
            "sweep_side": "SSL",
            "sweep_sequence": ["SSL_SWEEP_44520", "BULLISH_DISP", "BULLISH_MSS"],
            "sweep_timeframe": "M1",
            "rejection_definition": {"require_close_back": True},
            "shadow_delta_requirement": {
                "required": True, "timeframe": "M1", "min_wick_to_body_ratio": "3.0",
                "doji_body_epsilon": "1.0", "doji_min_wick_size": "20.0", "doji_min_wick_range_share": "0.5",
            },
            "displacement_definition": {
                "atr_period": 5, "min_atr_multiple": "1.5", "min_body_ratio": "0.60",
                "require_fvg": True, "fvg_boundary_mode": "WICK", "min_fvg_size": "10.00",
            },
            "displacement_timeframe": "M1",
            "displacement_candle_window": [1, 3],
            "structure_shift_definition": {"require_displacement": True},
            "mss_reference_rule": {"swing_mode": "EXPLICIT_LEVEL", "explicit_level": "44720.00", "explicit_swing_id": "M1:APP_HIGH"},
            "mss_timeframes": ["M1", "M5"],
            "mss_timeframe_operator": "ANY_OF",
        },
        "pda_context": {
            "pda_type": "ORDER_BLOCK",
            "pda_low": "44526.01",
            "pda_high": "44840.93",
            "pda_rank": 1,
            "pda_anchor": {"timeframe": "M5", "max_valid_touches": 5},
            "pda_validity_conditions": {"op": "FACT", "key": "pda_not_consumed"},
            "breaker_precedence_conditions": {"required_clear": False},
            "opposing_fvg_rules": {"timeframes": ["M5", "M15"], "boundary_mode": "WICK", "min_gap_size": "10.00"},
            "existing_opposing_fvgs": [],
            "dynamic_opposing_fvg_detection": False,
            "ifvg_confirmation_rules": {"inversion_timeframes": ["M1", "M5", "M15"]},
        },
        "execution_model": {
            "primary_entry_model": primary_model,
            "model_parameters": {},
            "execution_method": "MARKET_ON_CONFIRMED_CLOSE",
            "entry_anchor_rule": {"anchor": "POST_CONFIRMATION"},
            "entry_price_formula": {"quote": "ASK"},
            "post_confirmation_action": "EXECUTE_IMMEDIATELY_ON_QUOTE",
            "retracement_required": False,
            "retracement_definition": None,
            "dynamic_entry_refinement_allowed": False,
            "authorized_execution_boundaries": {"low": "44500.00", "high": "44850.00"},
            "missed_entry_condition": {"max_chase_price": "45000.00", "boundary_exit_is_missed": True},
        },
        "final_gates": {
            "allowed_kill_zones": ["NY_PRE_OPEN_KZ", "NY_AM_KZ"],
            "macro_conditions": {"op": "FACT", "key": "setup_valid_facts_ready"},
            "collection_grade_required": ["A", "B"],
            "conviction_required": ["A", "B"],
            "minimum_rr": "2.0",
            "minimum_rr_target": "TP1",
            "dual_target_rr": {"tp1_min_rr": "2.0", "dol_min_rr": "3.0"},
            "maximum_spread": "25.00",
            "re_evaluation_conditions": {"op": "FACT", "key": "setup_valid_facts_ready"},
            "mandatory_gates": {"op": "FACT", "key": "trap_complete"},
            "forbidden_conditions": {"op": "FACT", "key": "is_late_ny"},
        },
        "conflict_resolutions": {
            "C01_MIN_RR": "DUAL_TP1_2_DOL_3",
            "C02_SINGLE_VS_MULTI_MODEL": "STRICT_SINGLE_PRIMARY_MODEL",
            "C03_MSS_TIMEFRAME_OP": "M1_OR_M5",
            "C04_INVALIDATION_TIMEFRAME_OP": "ANY_OF_LISTED_TFS",
            "C05_DISPLACEMENT_DEFINITION": "CONTRACT_EXPLICIT_PARAMS",
            "C06_MSS_SWING_DEFINITION": "CONTRACT_EXPLICIT_SWING_RULE",
            "C07_FVG_BOUNDARY_BODY_VS_WICK": "WICK_BOUNDARY",
            "C08_SHADOW_DELTA_TIMEFRAME": "CONTRACT_EXPLICIT_SHADOW_DELTA",
            "C09_CONVICTION_B_HTF_ALIGNMENT": "REQUIRE_HTF_ALIGNMENT_FOR_B",
            "C10_TRAP_SCORE_FORMULA": "PROPOSED_9_COMPONENT_PAPER_ONLY",
            "C11_SL_BEYOND_PDA_VS_SWEEP": "BEYOND_TRAP_SWEEP_EXTREME_PLUS_SPREAD",
            "C12_KILL_ZONE_WINDOWS": "EXPLICIT_CONTRACT_ALLOWED_KILL_ZONES",
            "C13_XAUUSD_PIP_SIZE": "BROKER_PIP_POSITION",
            "C14_MODULE_03_VS_05_ORDER": "NON_CIRCULAR_SHIFT_COMPLETES_COLLECTION_THEN_VALIDATES_DELIVERY",
        },
    }


def synth_btc_short_bars(base_ms: int = T0, *, stage: str = "FULL", with_opp_fvg: bool = False,
                         opp_fvg_inverted: bool = True, forming_disp: bool = False,
                         m5_outside_zone_inside_inv: bool = False, m5_real_inv: bool = False,
                         m5_wick_only_inv: bool = False) -> dict[str, list[Bar]]:
    """SYNTHETIC BTCUSD SHORT bars progressing strictly chronologically."""
    bars = htf_bars(base_ms, "BEARISH")
    m1 = [mk_bar("M1", base_ms, i, 47000, 47025, 46985, 47010) for i in range(10)]
    m5 = [
        mk_bar("M5", base_ms, -5, 47000, 47040, 46980, 47020),
        mk_bar("M5", base_ms, 0, 47020, 47040, 46990, 47010),
        mk_bar("M5", base_ms, 5, 47010, 47035, 46990, 47005),
    ]
    if with_opp_fvg:
        # Fresh approach bullish FVG on M5 BEFORE sweep (close_ms = base+10m <= sweep T0+11m):
        # For inverted=True: [46920, 46970] (m1[11] close 46905 < 46920 inverts it!)
        # For inverted=False: [46880, 46970] (m1[11] close 46905 stays inside; m1[13] wick 46860 close 46900 MUST NOT invert!)
        c1_hi = 46920 if opp_fvg_inverted else 46880
        m5 = [
            mk_bar("M5", base_ms, -5, c1_hi - 30, c1_hi, c1_hi - 40, c1_hi - 10),   # open -5, close 0
            mk_bar("M5", base_ms, 0, c1_hi - 10, 47040, c1_hi - 20, 47030),        # open 0, close +5
            mk_bar("M5", base_ms, 5, 47030, 47045, 46970, 47020),                  # open +5, close +10 (after T0!)
        ]

    if stage == "TOUCH_ONLY":
        m1.append(mk_bar("M1", base_ms, 10, 47000, 47030, 46990, 47015))
    elif stage == "SWEEP_ONLY":
        # Upper wick 47120 - 47035 = 85; body = 15 -> 5.67x >= 3.0x; closes back below 47046.20
        m1.append(mk_bar("M1", base_ms, 10, 47020, 47120, 47015, 47035))
    elif stage == "REJ_NO_DISP":
        m1.append(mk_bar("M1", base_ms, 10, 47020, 47120, 47015, 47035))
        m1.append(mk_bar("M1", base_ms, 11, 47035, 47040, 47015, 47020))  # tiny candle, not displacement
    elif stage == "DISP_NO_MSS":
        m1.append(mk_bar("M1", base_ms, 10, 47020, 47120, 47015, 47035))
        # Large displacement bar (range=75, ATR5=40 -> 1.87x; body=70 -> 0.93), closes at 47000 (> MSS 46990!)
        m1.append(mk_bar("M1", base_ms, 11, 47070, 47075, 47000, 47000))
        m1.append(mk_bar("M1", base_ms, 12, 47000, 47010, 46995, 46998))
    else:  # FULL
        # Sweep bar: upper wick 47150 - 47070 = 80; body = 10 -> 8.0x >= 3.0x; wait 47046.20:
        # Must close BELOW 47046.20 (say 47040), open 47045, high 47150 (wick=105, body=5 -> 21x!), low 47035!
        # Wait: let's keep FVG [46980, 47015] for ICT 2022 tests with TP1=46129.13? No: at 47040, RR=2.06 >= 2.0!
        # So sweep closes at 47040 (<= 47046.20!) with low=47038; displacement closes at 46905 (< MSS 46990).
        # FVG = [46980, 47038] -> covers BOTH 46995 (RR 1.80) AND 47032 (RR 2.01 >= 2.00)!
        m1.append(mk_bar("M1", base_ms, 10, 47045, 47150, 47038, 47040))
        # Strong bearish displacement (range=145, ATR5=40 -> 3.6x; body=135 -> 0.93), closes at 46905 < MSS 46990!
        m1.append(mk_bar("M1", base_ms, 11, 47040, 47045, 46900, 46905, closed=(not forming_disp)))
        # Follow-through creates bearish FVG: m1[10].low=47038 > m1[12].high=46980 -> [46980, 47038]
        close12 = "46900" if (not with_opp_fvg or opp_fvg_inverted) else "46940"  # 46940 inside [46920,46970], NOT inverted!
        m1.append(mk_bar("M1", base_ms, 12, 46905, 46980, 46890, close12, closed=(not forming_disp)))
        if with_opp_fvg and not opp_fvg_inverted:
            # Wick dips below 46880 to 46860 but body closes at 46900 (> 46880) -> wick-only inversion MUST FAIL!
            m1.append(mk_bar("M1", base_ms, 13, 46940, 46950, 46860, 46900))

    if m5_outside_zone_inside_inv:
        # M5 closes at 47250.00 (> real_zone_high 47174.93, < invalidation_level 47452.93)
        m5.append(mk_bar("M5", base_ms, 10, 47100, 47280, 47080, 47250))
    elif m5_real_inv:
        # M5 closes at 47460.00 > invalidation_level 47452.93 -> PERMANENT INVALIDATION
        m5.append(mk_bar("M5", base_ms, 10, 47100, 47490, 47080, 47460))
    elif m5_wick_only_inv:
        m5.append(mk_bar("M5", base_ms, 10, 47100, 47470, 47080, 47440))

    bars["M1"] = m1
    bars["M5"] = m5
    bars["M15"] = [mk_bar("M15", base_ms, -15, 47000, 47080, 46950, 47020)]
    return bars


def synth_btc_long_bars(base_ms: int = T0) -> dict[str, list[Bar]]:
    """SYNTHETIC BTCUSD LONG bars sweeping SSL 44520.00 + bullish displacement + MSS > 44720."""
    bars = htf_bars(base_ms, "BULLISH")
    m1 = [mk_bar("M1", base_ms, i, 44600, 44620, 44580, 44610) for i in range(10)]
    # Lower wick 44600 - 44490 = 110; body = 15 -> 7.3x >= 3.0x; close back above 44520
    m1.append(mk_bar("M1", base_ms, 10, 44615, 44625, 44490, 44600))
    # Bullish displacement closing 44760 > MSS 44720
    m1.append(mk_bar("M1", base_ms, 11, 44600, 44770, 44595, 44760))
    # Follow-through creates bullish FVG: m1[10].high=44625 < m1[12].low=44670 -> [44625, 44670]
    m1.append(mk_bar("M1", base_ms, 12, 44760, 44780, 44670, 44755))
    bars["M1"] = m1
    bars["M5"] = [
        mk_bar("M5", base_ms, 0, 44600, 44650, 44580, 44610),
        mk_bar("M5", base_ms, 5, 44610, 44650, 44580, 44615),
        mk_bar("M5", base_ms, 10, 44615, 44780, 44490, 44755),
    ]
    bars["M15"] = [mk_bar("M15", base_ms, -15, 44600, 44680, 44550, 44620)]
    return bars


def eval_pipe(contract: dict, bars: dict[str, list[Bar]], *, bid="46990.00", ask="47000.00",
              now_ms: int = T0 + 15 * MIN_MS, tick_ts: int | None = None, connected: bool = True,
              cfg: ZFConfig = PAPER_CFG, news_events: list[dict] | None = None,
              spread_baseline: float | None = 10.0, queue_fault: str | None = None,
              reconnect_uncertain: bool = False, external_facts: dict | None = None,
              spec: SymbolSpec = BTC_SPEC):
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, cfg)
    pipe.register_contract(contract, spec, contract_created_ms(contract))
    ts = tick_ts if tick_ts is not None else now_ms
    tick = Tick.from_raw(contract["identity"]["symbol"], bid, ask, ts, now_ms, 1)
    ev_news = [] if news_events is None else news_events
    out = pipe.evaluate(
        contract["identity"]["setup_id"], contract["identity"]["setup_version"],
        tick=tick, raw_bars_by_tf=bars, connected=connected, now_ms=now_ms,
        queue_fault=queue_fault, reconnect_uncertain=reconnect_uncertain,
        news_events=ev_news, spread_baseline=spread_baseline,
        external_facts=external_facts, persist=True,
    )
    return out, db, pipe


def contract_created_ms(c: dict) -> int:
    return int(datetime.fromisoformat(c["identity"]["created_at"]).timestamp() * 1000)


def test_all_40_scenarios():
    print("=== RUNNING 40 REQUIRED SYNTHETIC END-TO-END TESTS ===")

    # 1. Initial NO TRADE registers both Scenario A SHORT & Scenario B LONG independently
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, PAPER_CFG)
    ca = pipe.register_contract(scenario_a_short(), BTC_SPEC, T0)
    cb = pipe.register_contract(scenario_b_long(), BTC_SPEC, T0)
    assert ca["identity"]["setup_id"] != cb["identity"]["setup_id"]
    assert len(db.list_setups(symbol="BTCUSD", active_only=True)) == 2
    assert ca["identity"]["original_conviction"] == "C"
    assert ca["collection_requirements"]["initial_collection_grade"] == "D"
    assert ca["trap_context"]["trap_phase"] == "ENGINEERING"
    db.close()

    # 2. Zone touch alone NEVER authorizes entry
    out, db, _ = eval_pipe(scenario_a_short(), synth_btc_short_bars(stage="TOUCH_ONLY"), bid="47020.00", ask="47030.00")
    assert out.final_decision != "ENTER NOW" and not out.confirmation_complete
    assert out.evidence["collection"]["grade"] == "D"
    db.close()

    # 3. Sweep alone NEVER authorizes entry
    out, db, _ = eval_pipe(scenario_a_short(), synth_btc_short_bars(stage="SWEEP_ONLY"), bid="47030.00", ask="47040.00")
    assert out.final_decision != "ENTER NOW" and not out.confirmation_complete
    db.close()

    # 4. Rejection without displacement NEVER authorizes entry
    out, db, _ = eval_pipe(scenario_a_short(), synth_btc_short_bars(stage="REJ_NO_DISP"), bid="47020.00", ask="47030.00")
    assert out.final_decision != "ENTER NOW" and not out.confirmation_complete
    db.close()

    # 5. Displacement without required MSS NEVER authorizes entry
    out, db, _ = eval_pipe(scenario_a_short(), synth_btc_short_bars(stage="DISP_NO_MSS"), bid="47000.00", ask="47010.00")
    assert out.final_decision != "ENTER NOW" and not out.confirmation_complete
    db.close()

    # 6. MSS without required opposing FVG inversion remains WAIT
    out, db, _ = eval_pipe(scenario_a_short(dynamic_opp_fvg=True), synth_btc_short_bars(with_opp_fvg=True, opp_fvg_inverted=False), bid="46990.00", ask="47000.00")
    assert out.final_decision == "WAIT"
    assert out.gate_matrix["U16_OPPOSING_FVG_IFVG"]["status"] in ("PENDING", "FAIL")
    db.close()

    # 7. Wick-only inversion fails (already tested above with wick dipping to 46880 & close at 46940!)
    assert any(f["status"] != "INVERTED" for f in out.evidence["ifvg"]["opposing_fvgs"])

    # 8. Fresh approach FVG is discovered dynamically!
    out, db, _ = eval_pipe(scenario_a_short(dynamic_opp_fvg=True), synth_btc_short_bars(with_opp_fvg=True, opp_fvg_inverted=True), bid="47062.41", ask="47072.41")
    assert len(out.evidence["ifvg"]["opposing_fvgs"]) >= 1
    assert out.evidence["ifvg"]["status"] == "PASS"
    assert out.final_decision == "ENTER NOW", out.blocking_reasons
    db.close()

    # 9. Forming candle cannot authorize confirmation
    out, db, _ = eval_pipe(scenario_a_short(), synth_btc_short_bars(forming_disp=True), bid="46990.00", ask="47000.00")
    assert out.final_decision != "ENTER NOW" and not out.confirmation_complete
    db.close()

    # 10. Wrong execution model fails (e.g., Silver Bullet #7 outside 10:00-11:00 NY!)
    out, db, _ = eval_pipe(scenario_a_short(primary_model=7, exec_method="FVG_ENTRY", post_action="WAIT_FOR_FVG_TOUCH", retracement_required=True), synth_btc_short_bars(), now_ms=T0 + 15 * MIN_MS)
    assert out.final_decision != "ENTER NOW" and out.gate_matrix["U23_MODEL_TRIGGER_AND_PRICE"]["status"] == "FAIL"
    db.close()

    # 11. Correct model (#1 ICT 2022 FVG retracement [46980, 47015]) but invalid current price (46920) remains WAIT
    c_ict = scenario_a_short(primary_model=1, exec_method="FVG_ENTRY", post_action="WAIT_FOR_FVG_TOUCH", retracement_required=True)
    bars_full = synth_btc_short_bars()
    out, db, _ = eval_pipe(c_ict, bars_full, bid="46920.00", ask="46930.00")
    assert out.confirmation_complete and out.final_decision == "WAIT"
    assert out.engine_status == "CONFIRMED_AWAITING_ENTRY"
    db.close()

    # 12. Valid technical confirmation with insufficient RR fails (TP1 moved close -> RR < 2.0)
    out, db, _ = eval_pipe(scenario_a_short(tp1="46800.00"), bars_full, bid="46990.00", ask="47000.00")
    assert out.confirmation_complete and out.final_decision != "ENTER NOW"
    assert out.gate_matrix["U21_SL_AND_LIVE_RR"]["status"] == "FAIL"
    db.close()

    # 13. Valid model-specific retracement authorizes FIRST valid tick (with chronological event trace!)
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, PAPER_CFG)
    pipe.register_contract(c_ict, BTC_SPEC, T0)
    t_prev = Tick.from_raw("BTCUSD", "46920.00", "46930.00", T0 + 14 * MIN_MS, T0 + 14 * MIN_MS, 1)
    t_hit = Tick.from_raw("BTCUSD", "47034.00", "47044.00", T0 + 14 * MIN_MS + 1000, T0 + 14 * MIN_MS + 1000, 2)
    o1 = pipe.evaluate("BTC-SCEN-A-SHORT", 1, tick=t_prev, raw_bars_by_tf=bars_full, connected=True, now_ms=T0 + 14 * MIN_MS, news_events=[], spread_baseline=10.0)
    o2 = pipe.evaluate("BTC-SCEN-A-SHORT", 1, tick=t_hit, raw_bars_by_tf=bars_full, connected=True, now_ms=T0 + 14 * MIN_MS + 1000, news_events=[], spread_baseline=10.0)
    assert o1.final_decision == "WAIT" and o2.final_decision == "ENTER NOW", o2.blocking_reasons
    assert o2.first_eligible_event_ts_ms == T0 + 14 * MIN_MS + 1000
    assert o2.technical_confirmation_ts_ms <= o2.first_eligible_event_ts_ms
    print("  [TRACE #13 Model #1 ICT 2022 Retracement]:")
    print(f"    t-1 ({o1.trace_event['quote_ts_ms']}): BID={o1.trace_event['bid']} -> {o1.trace_event['decision']} | WHY: {o1.blocking_reasons[0]}")
    print(f"    t   ({o2.trace_event['quote_ts_ms']}): BID={o2.trace_event['bid']} -> {o2.trace_event['decision']} | conf_ts={o2.technical_confirmation_ts_ms} | elig_ts={o2.first_eligible_event_ts_ms} | PAPER_ONLY={o2.paper_only_assumptions[:2]}")
    db.close()

    # 14. Immediate-entry model (#4 Turtle Soup) does NOT wait for arbitrary retracement!
    out, db, _ = eval_pipe(scenario_a_short(primary_model=4), bars_full, bid="47062.41", ask="47072.41", now_ms=T0 + 13 * MIN_MS + 500)
    assert out.final_decision == "ENTER NOW", out.blocking_reasons
    print(f"  [TRACE #14 Model #4 Turtle Soup Immediate]: BID=47062.41 -> {out.final_decision} (no retracement wait!)")
    db.close()

    # 15. ZERO 60s hold or additional closed M1 after full confirmation!
    # The 3rd FVG candle m1[12] closes at T0 + 13m (1797430380000); 100ms later MUST immediately ENTER NOW!
    out, db, _ = eval_pipe(scenario_a_short(primary_model=4), bars_full, bid="47062.41", ask="47072.41", now_ms=T0 + 13 * MIN_MS + 100)
    assert out.final_decision == "ENTER NOW", out.blocking_reasons
    assert (out.first_eligible_event_ts_ms - bars_full["M1"][12].close_ms) == 100
    db.close()

    # 16. NO arbitrary 0.5R or 0.5 ATR requirement
    assert "0.5R" not in json.dumps(out.gate_matrix) and "liveAcceptance" not in json.dumps(out.gate_matrix)

    # 17. Correct BUY ASK and SELL BID behavior!
    # SHORT uses BID: BID=47034 inside FVG [46980, 47038] (RR=2.03), ASK=47064 outside FVG -> SHORT PASSES on BID!
    out_s, db, _ = eval_pipe(scenario_a_short(primary_model=1, exec_method="FVG_ENTRY", post_action="WAIT_FOR_FVG_TOUCH", retracement_required=True, max_spread="35.00"), bars_full, bid="47034.00", ask="47064.00")
    assert out_s.evidence["risk"]["quote_side"] == "BID" and out_s.evidence["risk"]["executable_price"] == "47034.00"
    assert out_s.final_decision == "ENTER NOW", out_s.blocking_reasons
    db.close()
    # LONG uses ASK: BID=44620 below FVG/auth, ASK=44640 inside -> LONG uses ASK 44640.00!
    cb_ok = scenario_b_long(thesis_dir="LONG")
    out_l, db, _ = eval_pipe(cb_ok, synth_btc_long_bars(), bid="44620.00", ask="44640.00")
    assert out_l.evidence["risk"]["quote_side"] == "ASK" and out_l.evidence["risk"]["executable_price"] == "44640.00"
    db.close()

    # 18. Mirrored BUY/SELL regression tests for confirmation/agents/liquidity.py & price_action.py
    for direction, sign in (("BUY", 1), ("SELL", -1)):
        st = {
            "setupId": f"MIR-{direction}", "symbol": "BTCUSD", "direction": direction, "digits": 2,
            "timestamp": T0, "source": "WATCH_V6", "zoneLow": 46950.0, "zoneHigh": 47050.0,
            "entry": 47000.0, "stopLoss": 47000.0 - 200.0 * sign, "takeProfits": [47000.0 + 600.0 * sign],
            "invalidation": 47000.0 - 180.0 * sign, "timeframe": "M1",
            "requiredSweep": 47000.0 - 100.0 * sign, "requiredIfvgLevel": 47000.0 + 50.0 * sign,
        }
        g = geo(st)
        raw_bars = [
            (T0 + 60_000, 47000.0, 47020.0, 46980.0, 47000.0, 100.0),
            (T0 + 120_000, 47000.0, 47010.0, 46850.0, 46960.0, 200.0) if direction == "BUY"
            else (T0 + 120_000, 47000.0, 47150.0, 46990.0, 47040.0, 200.0),
            (T0 + 180_000, 46960.0, 47120.0, 46950.0, 47100.0, 300.0) if direction == "BUY"
            else (T0 + 180_000, 47040.0, 47050.0, 46880.0, 46900.0, 300.0),
        ]
        from old import flip
        m1_f = [flip(b, g.s) for b in raw_bars]
        ctx = {"setup": st, "geo": g, "m1": m1_f, "m5": m1_f, "now": T0 + 240_000, "facts": {}, "touch": {"touched": True, "touchTime": T0 + 120_000, "visitStart": T0 + 120_000, "touchCount": 1, "touchQuality": "CLEAN_TOUCH"}}
        liq_r = call(liquidity, ctx)
        pa_r = call(price_action, ctx)
        assert liq_r["facts"]["requiredSweepConfirmed"] is True, f"{direction} sweep bug!"
        assert pa_r["facts"]["requiredFvgInversionConfirmed"] is True, f"{direction} IFVG bug!"

    # 19. M5 outside real_zone (47250 > 47174.93) but INSIDE invalidation_level (47452.93) MUST NOT permanently invalidate!
    out, db, _ = eval_pipe(scenario_a_short(), synth_btc_short_bars(m5_outside_zone_inside_inv=True), bid="46990.00", ask="47000.00")
    assert out.final_decision != "INVALIDATED" and out.engine_status != "INVALIDATED"
    assert out.evidence["invalidation"]["zone_degraded"] is True
    assert out.evidence["invalidation"]["invalidated"] is False
    db.close()

    # 20. Actual M5 closed-body invalidation (> 47452.93) permanently blocks; wick-only (close 47440) does NOT!
    out_w, db, _ = eval_pipe(scenario_a_short(), synth_btc_short_bars(m5_wick_only_inv=True), bid="46990.00", ask="47000.00")
    assert not out_w.evidence["invalidation"]["invalidated"]
    db.close()
    out_i, db, _ = eval_pipe(scenario_a_short(), synth_btc_short_bars(m5_real_inv=True), bid="46990.00", ask="47000.00")
    assert out_i.final_decision == "INVALIDATED" and out_i.engine_status == "INVALIDATED"
    db.close()

    # 21. Invalidating Scenario A does NOT automatically cancel Scenario B!
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, PAPER_CFG)
    pipe.register_contract(scenario_a_short(), BTC_SPEC, T0)
    pipe.register_contract(scenario_b_long(thesis_dir="LONG"), BTC_SPEC, T0)
    t = Tick.from_raw("BTCUSD", "46990.00", "47000.00", T0 + 15 * MIN_MS, T0 + 15 * MIN_MS, 1)
    oa = pipe.evaluate("BTC-SCEN-A-SHORT", 1, tick=t, raw_bars_by_tf=synth_btc_short_bars(m5_real_inv=True), connected=True, now_ms=T0 + 15 * MIN_MS, news_events=[], spread_baseline=10.0)
    ob = pipe.evaluate("BTC-SCEN-B-LONG", 1, tick=Tick.from_raw("BTCUSD", "44640.00", "44650.00", T0 + 15 * MIN_MS, T0 + 15 * MIN_MS, 2), raw_bars_by_tf=synth_btc_long_bars(), connected=True, now_ms=T0 + 15 * MIN_MS, news_events=[], spread_baseline=10.0)
    assert oa.engine_status == "INVALIDATED" and ob.engine_status != "INVALIDATED"
    db.close()

    # 22. Scenario B CANNOT silently reverse original locked objective (no transition AST -> NEEDS_NEW_ANALYSIS)
    out, db, _ = eval_pipe(scenario_b_long(thesis_dir="SHORT", transition_ast=None), synth_btc_long_bars(), bid="44640.00", ask="44650.00")
    assert out.final_decision == "NEEDS_NEW_ANALYSIS"
    assert out.evidence["ilos"]["transition_audit"]["transition_status"] == "DENIED_SILENT_FLIP_FORBIDDEN"
    db.close()

    # 23. Scenario B CAN progress under explicit pre-authorized objective collection + transition AST!
    cb_tr = scenario_b_long(
        thesis_dir="SHORT",
        obj_col_req={"level": "44520.00", "side": "SSL"},
        transition_ast={"op": "ALL_OF", "conditions": [
            {"op": "FACT", "key": "objective_collected"},
            {"op": "FACT", "key": "sweep_confirmed"},
            {"op": "FACT", "key": "shift_confirmed"},
        ]},
    )
    out, db, _ = eval_pipe(cb_tr, synth_btc_long_bars(), bid="44640.00", ask="44650.00")
    assert out.evidence["ilos"]["transition_audit"]["transition_authorized"] is True
    assert out.evidence["ilos"]["transition_audit"]["transition_status"] == "TRANSITION_VERIFIED"
    assert out.final_decision == "ENTER NOW", out.blocking_reasons
    print(f"  [TRACE #23 Scenario B Authorized Transition]: {out.evidence['ilos']['reason']} -> {out.final_decision}")
    db.close()

    # 24. Stale feed blocks entry
    out, db, _ = eval_pipe(scenario_a_short(), bars_full, tick_ts=T0 - 60_000)
    assert out.final_decision != "ENTER NOW" and out.gate_matrix["U05_FEED_AND_DATA_HEALTH"]["status"] == "FAIL"
    db.close()

    # 25. Missing required data (news calendar=None when required; HTF missing != ALIGNED!) blocks entry
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, PAPER_CFG)
    pipe.register_contract(scenario_a_short(), BTC_SPEC, T0)
    bars_no_htf = {"M1": bars_full["M1"], "M5": bars_full["M5"], "M15": bars_full["M15"]}
    t = Tick.from_raw("BTCUSD", "46990.00", "47000.00", T0 + 15 * MIN_MS, T0 + 15 * MIN_MS, 1)
    out = pipe.evaluate("BTC-SCEN-A-SHORT", 1, tick=t, raw_bars_by_tf=bars_no_htf, connected=True, now_ms=T0 + 15 * MIN_MS, news_events=None, spread_baseline=None)
    assert out.final_decision != "ENTER NOW"
    assert "NEWS_CALENDAR_UNAVAILABLE" in out.agent_summary["missing_required"]
    assert "SPREAD_BASELINE_PENDING" in out.agent_summary["missing_required"]
    assert out.evidence["live_htf"]["alignment_status"] == "UNAVAILABLE"
    db.close()

    # 26. Abnormal spread (>= 4x median baseline) blocks entry
    out, db, _ = eval_pipe(scenario_a_short(max_spread="100.00"), bars_full, bid="46950.00", ask="47000.00", spread_baseline=10.0)
    assert out.final_decision != "ENTER NOW"
    assert any("ABNORMAL_SPREAD" in b for b in out.agent_summary["safety_blocks"])
    db.close()

    # 27. High-impact USD news (±30m) blocks entry
    out, db, _ = eval_pipe(scenario_a_short(), bars_full, news_events=[{"ms": T0 + 20 * MIN_MS, "title": "FOMC Rate Decision"}])
    assert out.final_decision != "ENTER NOW"
    assert any("HIGH_IMPACT_NEWS" in b for b in out.agent_summary["safety_blocks"])
    db.close()

    # 28. Critical agent failure (Supervisor stuck) blocks entry
    out, db, _ = eval_pipe(scenario_a_short(), bars_full, external_facts={"critical_agent_failure": {"value": True, "detail": "feed worker crash"}})
    assert out.final_decision != "ENTER NOW"
    assert out.gate_matrix["U20_QC_AND_SUPERVISOR_OK"]["status"] == "FAIL"
    db.close()

    # 29. Irrelevant advisory agent lacking data (historian / SMT / metrics) CANNOT delay valid model!
    out, db, _ = eval_pipe(scenario_a_short(), bars_full, bid="47062.41", ask="47072.41")
    assert out.agent_summary["reconciled"]["historian"]["effective_status"] == "ADVISORY"
    assert out.final_decision == "ENTER NOW", out.blocking_reasons
    db.close()

    # 30. Advisory score 100 CANNOT bypass missing mandatory evidence (sweep missing!)
    out, db, _ = eval_pipe(scenario_a_short(), synth_btc_short_bars(stage="TOUCH_ONLY"), external_facts={"fake_score": {"value": 100}})
    assert out.final_decision != "ENTER NOW"
    db.close()

    # 31. Duplicate events do not create duplicate alerts
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, PAPER_CFG)
    pipe.register_contract(scenario_a_short(), BTC_SPEC, T0)
    t1 = Tick.from_raw("BTCUSD", "47062.41", "47072.41", T0 + 15 * MIN_MS, T0 + 15 * MIN_MS, 1)
    r1 = pipe.evaluate("BTC-SCEN-A-SHORT", 1, tick=t1, raw_bars_by_tf=bars_full, connected=True, now_ms=T0 + 15 * MIN_MS, news_events=[], spread_baseline=10.0)
    r2 = pipe.evaluate("BTC-SCEN-A-SHORT", 1, tick=t1, raw_bars_by_tf=bars_full, connected=True, now_ms=T0 + 15 * MIN_MS + 1000, news_events=[], spread_baseline=10.0)
    assert r1.should_enqueue_outbox is True and r2.should_enqueue_outbox is False
    assert len(db.list_outbox()) == 1
    db.close()

    # 32. Restart does NOT replay historical ENTER NOW
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "u.db"
        d1 = ZFDatabase(p)
        p1 = UnifiedV6Pipeline(d1, PAPER_CFG)
        p1.register_contract(scenario_a_short(), BTC_SPEC, T0)
        x1 = p1.evaluate("BTC-SCEN-A-SHORT", 1, tick=t1, raw_bars_by_tf=bars_full, connected=True, now_ms=T0 + 15 * MIN_MS, news_events=[], spread_baseline=10.0)
        assert x1.should_enqueue_outbox is True
        d1.close()
        d2 = ZFDatabase(p)
        p2 = UnifiedV6Pipeline(d2, PAPER_CFG)
        x2 = p2.evaluate("BTC-SCEN-A-SHORT", 1, tick=t1, raw_bars_by_tf=bars_full, connected=True, now_ms=T0 + 20 * MIN_MS, news_events=[], spread_baseline=10.0)
        assert x2.should_enqueue_outbox is False and len(d2.list_outbox()) == 1
        d2.close()

    # 33. Tick sequence OUTSIDE -> INSIDE -> OUTSIDE MUST NOT send a stale entry!
    async def test_out_in_out():
        import zf_v6.shared_facts as _sf
        live_test_cfg = ZFConfig(mode="live", live_enter_now_enabled=True)  # MOCK send_fn only — zero real Telegram!
        db = ZFDatabase(":memory:")
        pipe = UnifiedV6Pipeline(db, live_test_cfg)
        pipe.register_contract(c_ict, BTC_SPEC, T0)
        # First verify Phase 5B.10: unapproved live policy FAILS CLOSED!
        t_probe = Tick.from_raw("BTCUSD", "47034.00", "47044.00", T0 + 14 * MIN_MS + 100, T0 + 14 * MIN_MS + 100, 99)
        o_block = pipe.evaluate("BTC-SCEN-A-SHORT", 1, tick=t_probe, raw_bars_by_tf=bars_full, connected=True, now_ms=T0 + 14 * MIN_MS + 100, news_events=[], spread_baseline=10.0, persist=False)
        assert o_block.final_decision != "ENTER NOW"
        cache = EventMarketCache()
        sent = []

        async def mock_send(txt):
            sent.append(txt)
            return True

        orig_approved = _sf.is_approved_for_live
        _sf.is_approved_for_live = lambda cid, res: True  # test-only mock for transport ACK check
        try:
            # Tick 1: OUTSIDE (46920)
            t_out1 = Tick.from_raw("BTCUSD", "46920.00", "46930.00", T0 + 14 * MIN_MS, T0 + 14 * MIN_MS, 1)
            cache.ingest_tick(t_out1)
            o_a = pipe.evaluate("BTC-SCEN-A-SHORT", 1, tick=t_out1, raw_bars_by_tf=bars_full, connected=True, now_ms=T0 + 14 * MIN_MS, news_events=[], spread_baseline=10.0)
            assert o_a.final_decision == "WAIT"
            # Tick 2: INSIDE (47034, RR=2.03 >= 2.00) -> enqueues candidate in outbox
            t_in = Tick.from_raw("BTCUSD", "47034.00", "47044.00", T0 + 14 * MIN_MS + 100, T0 + 14 * MIN_MS + 100, 2)
            cache.ingest_tick(t_in)
            o_b = pipe.evaluate("BTC-SCEN-A-SHORT", 1, tick=t_in, raw_bars_by_tf=bars_full, connected=True, now_ms=T0 + 14 * MIN_MS + 100, news_events=[], spread_baseline=10.0)
            assert o_b.should_enqueue_outbox is True
            # Tick 3: OUTSIDE (46890 — strictly below BOTH WICK [46980,47038] and BODY [46905,47040]!) BEFORE dispatch!
            t_out2 = Tick.from_raw("BTCUSD", "46890.00", "46900.00", T0 + 14 * MIN_MS + 200, T0 + 14 * MIN_MS + 200, 3)
            cache.ingest_tick(t_out2)
            disp = OutboxDispatcher(db, live_test_cfg)
            res = await disp.dispatch_pending(
                send_fn=mock_send, latest_tick_fn=cache.latest_tick,
                safety_ok_fn=lambda s, sym, v: (True, "ok"),
                now_ms_fn=lambda: T0 + 14 * MIN_MS + 250,
            )
            assert not sent and res[0]["state"] == "FAILED_EXPIRED" and "STALE_OUT_OF_RANGE" in res[0]["reason"]
        finally:
            _sf.is_approved_for_live = orig_approved
        db.close()

    asyncio.run(test_out_in_out())

    # 34. Tick sequence OUTSIDE -> INSIDE -> STILL VALID dispatches first eligible event & preserves provenance!
    async def test_out_in_valid():
        import zf_v6.shared_facts as _sf
        live_test_cfg = ZFConfig(mode="live", live_enter_now_enabled=True)  # MOCK send_fn only!
        db = ZFDatabase(":memory:")
        pipe = UnifiedV6Pipeline(db, live_test_cfg)
        pipe.register_contract(c_ict, BTC_SPEC, T0)
        cache = EventMarketCache()
        sent = []

        async def mock_send(txt):
            sent.append(txt)
            return True

        orig_approved = _sf.is_approved_for_live
        _sf.is_approved_for_live = lambda cid, res: True  # test-only mock for transport ACK check
        try:
            t_out1 = Tick.from_raw("BTCUSD", "46920.00", "46930.00", T0 + 14 * MIN_MS, T0 + 14 * MIN_MS, 1)
            t_in = Tick.from_raw("BTCUSD", "47034.00", "47044.00", T0 + 14 * MIN_MS + 100, T0 + 14 * MIN_MS + 100, 2)
            t_still = Tick.from_raw("BTCUSD", "47036.00", "47046.00", T0 + 14 * MIN_MS + 200, T0 + 14 * MIN_MS + 200, 3)
            cache.ingest_tick(t_out1)
            pipe.evaluate("BTC-SCEN-A-SHORT", 1, tick=t_out1, raw_bars_by_tf=bars_full, connected=True, now_ms=T0 + 14 * MIN_MS, news_events=[], spread_baseline=10.0)
            cache.ingest_tick(t_in)
            ob = pipe.evaluate("BTC-SCEN-A-SHORT", 1, tick=t_in, raw_bars_by_tf=bars_full, connected=True, now_ms=T0 + 14 * MIN_MS + 100, news_events=[], spread_baseline=10.0)
            cache.ingest_tick(t_still)
            disp = OutboxDispatcher(db, live_test_cfg)
            res = await disp.dispatch_pending(
                send_fn=mock_send, latest_tick_fn=cache.latest_tick,
                safety_ok_fn=lambda s, sym, v: (True, "ok"),
                now_ms_fn=lambda: T0 + 14 * MIN_MS + 250,
            )
            assert len(sent) == 1 and res[0]["state"] == "SENT"
            assert "LIVE ENTRY BID: 47034.00" in sent[0]
            assert "MANUAL EXECUTION ONLY" in sent[0]
            assert "DO NOT CHASE OUTSIDE VALID ENTRY" in sent[0]
            assert ob.first_eligible_event_ts_ms == T0 + 14 * MIN_MS + 100
            # Also test ambiguous Telegram network error -> AMBIGUOUS_MANUAL_CHECK (no blind retry!)
            db.enqueue_outbox({**ob.outbox_item, "outbox_id": "OBX:AMB", "dedup_key": "AMB:1", "state": "PENDING"})
            async def boom(_): raise TimeoutError("network hang")
            res_amb = await disp.dispatch_pending(send_fn=boom, latest_tick_fn=cache.latest_tick, safety_ok_fn=lambda s, sym, v: (True, "ok"), now_ms_fn=lambda: T0 + 14 * MIN_MS + 300)
            assert res_amb[0]["state"] == "AMBIGUOUS_MANUAL_CHECK"
        finally:
            _sf.is_approved_for_live = orig_approved
        db.close()

    asyncio.run(test_out_in_valid())

    # 35. Queue overflow & reconnect uncertainty fail closed!
    q = OrderedEventQueue(maxsize=2)
    q.push_tick("BTCUSD", "46990", "47000", T0, T0, 1)
    q.push_tick("BTCUSD", "46991", "47001", T0 + 100, T0 + 100, 2)
    ok3, st3 = q.push_tick("BTCUSD", "46992", "47002", T0 + 200, T0 + 200, 3)
    assert not ok3 and st3 == "QUEUE_OVERFLOW" and q.fault_for("BTCUSD") == "QUEUE_OVERFLOW"
    out_ov, db, _ = eval_pipe(scenario_a_short(), bars_full, queue_fault="QUEUE_OVERFLOW")
    assert out_ov.final_decision != "ENTER NOW"
    db.close()
    out_rc, db, _ = eval_pipe(scenario_a_short(), bars_full, reconnect_uncertain=True)
    assert out_rc.final_decision != "ENTER NOW"
    db.close()

    # 36. No production Telegram delivery in paper mode (SUPPRESSED_PAPER)
    async def test_no_prod_tg():
        db = ZFDatabase(":memory:")
        pipe = UnifiedV6Pipeline(db, PAPER_CFG)
        pipe.register_contract(scenario_a_short(), BTC_SPEC, T0)
        t = Tick.from_raw("BTCUSD", "47062.41", "47072.41", T0 + 15 * MIN_MS, T0 + 15 * MIN_MS, 1)
        out = pipe.evaluate("BTC-SCEN-A-SHORT", 1, tick=t, raw_bars_by_tf=bars_full, connected=True, now_ms=T0 + 15 * MIN_MS, news_events=[], spread_baseline=10.0)
        assert out.should_emit_live is False and out.outbox_item["state"] == "SUPPRESSED_PAPER"
        sent = []
        disp = OutboxDispatcher(db, PAPER_CFG)
        await disp.dispatch_pending(send_fn=lambda m: sent.append(m) or asyncio.sleep(0), latest_tick_fn=lambda s: t, safety_ok_fn=lambda s, sym, v: (True, "ok"), now_ms_fn=lambda: T0 + 15 * MIN_MS)
        assert not sent
        db.close()

    asyncio.run(test_no_prod_tg())

    # 37. Verified separately by running all 10 existing suites (incl. test_v11, test_v13, test_confirmation, test_main)
    # Also test main._run_watch_v6 rejects mixed flat legacy + execution_json!
    import main as app_main
    try:
        asyncio.run(app_main._run_watch_v6(
            "BTCUSD", a_side="SHORT", a_zone_low=46947.24, a_zone_high=47174.93,
            a_entry=47062.41, a_sl=47480.0, a_tp1=46129.13,
            execution_json=json.dumps(scenario_a_short()),
        ))
        raise AssertionError("mixed args + execution_json must be rejected")
    except Exception as e:
        assert "mix" in str(e).lower(), f"Expected mixed-arg error, got: {e}"

    # 38. All 32 registered agents + Supervisor (33 modules) accounted for!
    pol = export_policy_matrix()
    assert pol["total_modules"] == 33
    assert {a["key"] for a in pol["agents"]} == ({m.SPEC.key for m in ALL_32_AGENTS} | {"supervisor"})
    assert out.agent_summary["total_modules_accounted"] == 33

    # 39. Post-signal hypothetical outcomes strictly distinct from real fills; -SH/-RT are ADVISORY_CANDIDATE!
    db = ZFDatabase(":memory:")
    db.migrate()
    pipe = UnifiedV6Pipeline(db, PAPER_CFG)
    pipe.register_contract(scenario_a_short(), BTC_SPEC, T0)
    ps = PostSignalMonitor(db)
    rec_pre = ps.record_signal_emitted(
        setup_id="BTC-SCEN-A-SHORT", setup_version=1, symbol="BTCUSD", side="SHORT",
        mode="live", reference_alert_price="46990.00", sl="47480.00",
        tp1="46129.13", tp2="45535.87", tp3="45036.87", now_ms=T0 + 15 * MIN_MS,
        delivery_acked=False,
    )
    assert rec_pre["status"] == "CANDIDATE_ELIGIBLE" and rec_pre["actual_entry_price"] is None
    rec = ps.record_signal_emitted(
        setup_id="BTC-SCEN-A-SHORT", setup_version=1, symbol="BTCUSD", side="SHORT",
        mode="live", reference_alert_price="46990.00", sl="47480.00",
        tp1="46129.13", tp2="45535.87", tp3="45036.87", now_ms=T0 + 15 * MIN_MS,
        delivery_acked=True,
    )
    assert rec["status"] == "DELIVERY_ACKNOWLEDGED" and rec["actual_entry_price"] is None
    hyp = ps.evaluate_hypothetical_outcome("BTC-SCEN-A-SHORT", 1, [mk_bar("M1", T0, 16, 46990, 47020, 46100, 46120)], T0 + 17 * MIN_MS)
    assert hyp["status"] == "HYPOTHETICAL_OUTCOME" and hyp["hypothetical_outcome"] == "HYPOTHETICAL_TP1"
    assert json.loads(hyp["notes_json"])["is_real_trade"] is False
    cand = ps.register_derived_candidate(parent_setup_id="BTC-SCEN-A-SHORT", suffix="-SH", symbol="BTCUSD", side="SHORT", reason="stop hunt candidate", now_ms=T0 + 20 * MIN_MS)
    assert cand["status"] == "ADVISORY_CANDIDATE" and json.loads(cand["notes_json"])["auto_authorize_allowed"] is False
    # Acknowledge real manual fill separately
    ps.record_signal_emitted(setup_id="MANUAL-1", setup_version=1, symbol="BTCUSD", side="SHORT", mode="live", reference_alert_price="46990.00", sl="47480.00", tp1="46129.13", tp2=None, tp3=None, now_ms=T0)
    real_e = ps.acknowledge_manual_entry("MANUAL-1", 1, "46985.50", T0 + 5000, T0 + 6000)
    assert real_e["status"] == "USER_CONFIRMED_ENTRY" and real_e["actual_entry_price"] == "46985.50"
    real_x = ps.acknowledge_manual_exit("MANUAL-1", 1, "46129.00", T0 + 60000, T0 + 61000)
    assert real_x["status"] == "ACTUAL_CONFIRMED_EXIT"
    db.close()

    # 40. Unimplemented/filter models CANNOT fall through to generic execution!
    for mid in (2, 3, 10, 11, 12, 13, 14, 15, 16, 17, 18, 21):
        out_u, db, _ = eval_pipe(scenario_a_short(primary_model=mid), bars_full)
        assert out_u.final_decision != "ENTER NOW"
        assert out_u.gate_matrix["U02_SINGLE_PRIMARY_MODEL"]["status"] == "UNSUPPORTED"
        assert out_u.gate_matrix["U23_MODEL_TRIGGER_AND_PRICE"]["status"] == "UNSUPPORTED"
        db.close()

    # Also test cross-check real_zone vs pda (nested authorized vs silent mismatch!)
    bad_pda = scenario_a_short()
    bad_pda["pda_context"]["pda_low"] = "46960.00"
    try:
        parse_and_validate_contract(bad_pda, BTC_SPEC)
        raise AssertionError("silent pda mismatch must be rejected")
    except ValueError as e:
        assert "nested_subzone_authorized" in str(e)
    bad_pda["pda_context"]["nested_subzone_authorized"] = True
    bad_pda["pda_context"]["nested_subzone_reason"] = "M5 refined OB nested inside M15 zone"
    assert parse_and_validate_contract(bad_pda, BTC_SPEC)["pda_context"]["nested_subzone_authorized"] is True

    # Also test NY Lunch absolute deadzone & post-lunch allowed
    out_lunch, db, _ = eval_pipe(scenario_a_short(allowed_kzs=["ANY_NON_LUNCH"]), synth_btc_short_bars(T_NY_LUNCH), now_ms=T_NY_LUNCH + 15 * MIN_MS)
    assert out_lunch.final_decision != "ENTER NOW" and out_lunch.gate_matrix["U08_SESSION_KILL_ZONE"]["status"] == "FAIL"
    db.close()
    out_pl, db, _ = eval_pipe(scenario_a_short(allowed_kzs=["ANY_NON_LUNCH"]), synth_btc_short_bars(T_POST_LUNCH), now_ms=T_POST_LUNCH + 15 * MIN_MS, created_at_override=None) if False else eval_pipe(
        scenario_a_short(allowed_kzs=["ANY_NON_LUNCH"], created_at="2026-12-16T13:30:00-05:00", valid_until="2026-12-16T17:00:00-05:00", model_params={"paper_allow_extended_ny_am": True}),
        synth_btc_short_bars(T_POST_LUNCH), now_ms=T_POST_LUNCH + 15 * MIN_MS,
    )
    assert out_pl.gate_matrix["U08_SESSION_KILL_ZONE"]["status"] == "PASS"
    db.close()

    print("OK: ALL 40 REQUIRED SYNTHETIC END-TO-END SCENARIOS PASSED!")


def test_all_10_prioritized_models():
    print("=== RUNNING POSITIVE & NEGATIVE TESTS FOR ALL 10 PRIORITIZED MODELS ===")
    assert set(IMPLEMENTED_MODELS) == {1, 4, 5, 6, 7, 8, 9, 19, 20, 22}
    assert FILTER_ONLY_MODELS == (15, 16)

    # #1 ICT 2022 (FVG retracement [46980, 47038])
    c1 = scenario_a_short(primary_model=1, exec_method="FVG_ENTRY", post_action="WAIT_FOR_FVG_TOUCH", retracement_required=True)
    o_pos, db, _ = eval_pipe(c1, synth_btc_short_bars(), bid="47034.00", ask="47044.00"); assert o_pos.final_decision == "ENTER NOW", o_pos.blocking_reasons; db.close()
    o_neg, db, _ = eval_pipe(c1, synth_btc_short_bars(), bid="46930.00", ask="46940.00"); assert o_neg.final_decision == "WAIT"; db.close()

    # #4 Turtle Soup (immediate)
    c4 = scenario_a_short(primary_model=4)
    o_pos, db, _ = eval_pipe(c4, synth_btc_short_bars(), bid="47062.41", ask="47072.41"); assert o_pos.final_decision == "ENTER NOW", o_pos.blocking_reasons; db.close()
    o_neg, db, _ = eval_pipe(c4, synth_btc_short_bars(stage="SWEEP_ONLY"), bid="47062.41", ask="47072.41"); assert o_neg.final_decision == "WAIT"; db.close()

    # #5 Turtle Soup Deferred + Rejection (post-sweep retest wick inside PDA, body outside)
    c5 = scenario_a_short(primary_model=5, exec_method="FIRST_VALID_RETRACEMENT", post_action="WAIT_FOR_RETRACEMENT_TOUCH", retracement_required=True)
    bars5 = synth_btc_short_bars()
    bars5["M1"].append(mk_bar("M1", T0, 13, 46940, 47010, 46920, 46935))  # wick inside PDA 46947.24, body outside [46935,46940]
    o_pos, db, _ = eval_pipe(c5, bars5, bid="47034.00", ask="47044.00"); assert o_pos.final_decision == "ENTER NOW", o_pos.blocking_reasons; db.close()
    bars5_neg = synth_btc_short_bars()
    bars5_neg["M1"][12] = mk_bar("M1", T0, 12, 46905, 46940, 46890, 46900)  # never wicks back into PDA 46947.24!
    o_neg, db, _ = eval_pipe(c5, bars5_neg, bid="47034.00", ask="47044.00"); assert o_neg.final_decision == "WAIT"; db.close()

    # #6 London Silver Bullet (03:00-04:00 NY), #7 AM SB (10:00-11:00 NY), #8 PM SB (14:00-15:00 NY)
    for mid, base_t, cr, vu, kz in (
        (6, T_LONDON_SB, "2026-12-16T03:30:00-05:00", "2026-12-16T05:00:00-05:00", ["LONDON_SB", "LONDON_OPEN_KZ"]),
        (7, T_AM_SB, "2026-12-16T10:30:00-05:00", "2026-12-16T12:00:00-05:00", ["AM_SB", "NY_AM_KZ"]),
        (8, T_PM_SB, "2026-12-16T14:30:00-05:00", "2026-12-16T16:00:00-05:00", ["PM_SB", "PM_SESSION_KZ"]),
    ):
        cm = scenario_a_short(primary_model=mid, exec_method="FVG_ENTRY", post_action="WAIT_FOR_FVG_TOUCH", retracement_required=True, created_at=cr, valid_until=vu, allowed_kzs=kz)
        o_pos, db, _ = eval_pipe(cm, synth_btc_short_bars(base_t), bid="47034.00", ask="47044.00", now_ms=base_t + 15 * MIN_MS)
        assert o_pos.final_decision == "ENTER NOW", f"model #{mid}: {o_pos.blocking_reasons}"
        db.close()
        # Negative: wrong window (T0 = 09:00 NY!)
        cm_bad = scenario_a_short(primary_model=mid, exec_method="FVG_ENTRY", post_action="WAIT_FOR_FVG_TOUCH", retracement_required=True)
        o_neg, db, _ = eval_pipe(cm_bad, synth_btc_short_bars(T0), bid="47034.00", ask="47044.00", now_ms=T0 + 15 * MIN_MS)
        assert o_neg.final_decision != "ENTER NOW"
        db.close()

    # #9 OTE (0.618-0.790; deep 0.705-0.790!)
    # SHORT leg [46800, 47200] span=400 -> 0.618..0.790 = [47047.20, 47116.00]; deep 0.705..0.790 = [47082.00, 47116.00]
    c9 = scenario_a_short(primary_model=9, exec_method="OTE_ENTRY", post_action="WAIT_FOR_RETRACEMENT_TOUCH", retracement_required=True,
                          model_params={"leg_low": "46800.00", "leg_high": "47200.00", "require_deep_ote": True})
    o_pos, db, _ = eval_pipe(c9, synth_btc_short_bars(), bid="47095.00", ask="47105.00")
    assert o_pos.final_decision == "ENTER NOW", o_pos.blocking_reasons
    assert o_pos.evidence["model"]["deep_ote_zone"] == {"low": "47082.00", "high": "47116.00"}
    db.close()
    o_neg, db, _ = eval_pipe(c9, synth_btc_short_bars(), bid="47060.00", ask="47070.00")  # inside 0.618-0.705, outside deep 0.705-0.790!
    assert o_neg.final_decision == "WAIT"
    db.close()

    # #19 CISD (wired to structure.detect_cisd()!)
    c19 = scenario_a_short(primary_model=19, exec_method="CISD_ENTRY", post_action="EXECUTE_IMMEDIATELY_ON_QUOTE", retracement_required=False)
    bars19 = synth_btc_short_bars()
    # Add opposing bullish candle run after sweep then bearish body close below its open
    bars19["M1"].append(mk_bar("M1", T0, 13, 46900, 46960, 46895, 46950))
    bars19["M1"].append(mk_bar("M1", T0, 14, 46950, 46955, 46880, 46890))  # closes 46890 < 46900!
    o_pos, db, _ = eval_pipe(c19, bars19, bid="47062.41", ask="47072.41", now_ms=T0 + 16 * MIN_MS)
    assert o_pos.final_decision == "ENTER NOW", o_pos.blocking_reasons
    assert o_pos.evidence["model"]["cisd_break"] is not None
    db.close()
    # Negative: all bearish candles (no opposing bullish delivery run) -> PENDING (no detect_cisd break!)
    bars19_neg = synth_btc_short_bars()
    bars19_neg["M1"][:10] = [mk_bar("M1", T0, i, 47010, 47025, 46985, 47000) for i in range(10)]
    o_neg, db, _ = eval_pipe(c19, bars19_neg, bid="47062.41", ask="47072.41")
    assert o_neg.final_decision == "WAIT"
    db.close()

    # #20 Breaker Block
    c20 = scenario_a_short(primary_model=20, exec_method="BREAKER_RETEST", post_action="WAIT_FOR_RETRACEMENT_TOUCH", retracement_required=True,
                           model_params={"breaker_low": "47030.00", "breaker_high": "47090.00", "cisd_open": "47050.00"})
    o_pos, db, _ = eval_pipe(c20, synth_btc_short_bars(), bid="47062.41", ask="47072.41")
    assert o_pos.final_decision == "ENTER NOW", o_pos.blocking_reasons
    db.close()
    o_neg, db, _ = eval_pipe(c20, synth_btc_short_bars(), bid="46920.00", ask="46930.00")
    assert o_neg.final_decision == "WAIT"
    db.close()

    # #22 PO3 (AMD: accumulation range -> manipulation sweep -> distribution leg)
    c22 = scenario_a_short(primary_model=22, exec_method="MARKET_ON_CONFIRMED_CLOSE", post_action="EXECUTE_IMMEDIATELY_ON_QUOTE", retracement_required=False,
                           model_params={"accumulation_range": {"low": "46980.00", "high": "47050.00"}})
    o_pos, db, _ = eval_pipe(c22, synth_btc_short_bars(), bid="47062.41", ask="47072.41")
    assert o_pos.final_decision == "ENTER NOW", o_pos.blocking_reasons
    db.close()
    c22_bad = scenario_a_short(primary_model=22, model_params={"accumulation_range": {"low": "46980.00", "high": "47300.00"}})
    o_neg, db, _ = eval_pipe(c22_bad, synth_btc_short_bars(), bid="47062.41", ask="47072.41")
    assert o_neg.final_decision == "WAIT"
    db.close()

    print("OK: ALL 10 PRIORITIZED MODELS PASSED POSITIVE & NEGATIVE TESTS!")


def test_replay_latency_benchmark():
    print("=== RUNNING REPLAY PROCESSING LATENCY BENCHMARK (SYNTHETIC 200 TICKS) ===")
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, PAPER_CFG)
    pipe.register_contract(scenario_a_short(primary_model=4), BTC_SPEC, T0)
    bars = synth_btc_short_bars()
    lat = LatencyTracker()
    for i in range(200):
        ts = T0 + 14 * MIN_MS + i * 50
        t = Tick.from_raw("BTCUSD", f"{46980 + (i % 20):.2f}", f"{46990 + (i % 20):.2f}", ts, ts + 5, i + 1)
        s0 = time.perf_counter() * 1000.0
        pipe.evaluate("BTC-SCEN-A-SHORT", 1, tick=t, raw_bars_by_tf=bars, connected=True, now_ms=ts + 5, news_events=[], spread_baseline=10.0, persist=True)
        s1 = time.perf_counter() * 1000.0
        lat.record(broker_ts_ms=ts, receive_ts_ms=ts + 5, process_start_ms=s0, process_done_ms=s1)
    summary = lat.summary()
    print("  LATENCY:", json.dumps(summary))
    assert summary["process_ms"]["p95"] < 50.0  # crisp local hot path!
    db.close()


if __name__ == "__main__":
    test_all_40_scenarios()
    test_all_10_prioritized_models()
    test_replay_latency_benchmark()
    print("ALL UNIFIED V6.1 TESTS PASSED!")
