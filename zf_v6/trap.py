"""Phase 6: Module 02 Trap Cycle Engine using strictly observable market proxies.

Never claims hidden institutional orders, ownership, or trader positions as directly observable facts.
Tracks all 6 canonical trap types:
  TYPE_1_EQH_BREAKOUT_TRAP
  TYPE_2_EQL_BREAKDOWN_TRAP
  TYPE_3_FALSE_BOS_TRAP
  TYPE_4_CHOCH_CONFIRMATION_TRAP
  TYPE_5_RANGE_HL_EARLY_SELLERS_TRAP
  TYPE_6_DISPLACEMENT_AS_LURE_TRAP

Phase lifecycle: ENGINEERING -> ACTIVE -> COMPLETE.
- A trap is NEVER complete merely because price touched the real zone.
- TYPE_6 displacement lures are tagged and excluded from valid displacement evidence.
- TYPE_4 false CHoCH breaks are rejected as valid MSS.
- Conflict C10 (undefined 9-point Trap Score rubric) stays fail-closed unless explicitly resolved.
"""
from decimal import Decimal

from .conditions import CONFLICT_UNRESOLVED, FAIL, PASS, PENDING, evaluate_condition
from .conflicts import resolve_conflict
from .decimal_utils import to_decimal
from .market_feed import Bar


def _detect_liquidity_event(ev: dict, bars: list[Bar], min_ts_ms: int = 0) -> tuple[bool, int | None, str]:
    """Observable sweep/penetration check for a required BSL/SSL event on finalized Bid bars."""
    side = ev["side"]
    level = to_decimal(ev["level"])
    require_close_back = bool(ev.get("require_close_back", True))
    for b in bars:
        if b.close_ms < min_ts_ms:
            continue
        if side == "BSL":
            swept = b.high > level
            closed_ok = (b.close < level) if require_close_back else True
        else:
            swept = b.low < level
            closed_ok = (b.close > level) if require_close_back else True
        if swept and closed_ok:
            return True, b.close_ms, b.bar_id
    return False, None, ""


def _identify_lure_bar_ids(
    bars: list[Bar],
    trap_type: str,
    zone_low: Decimal,
    zone_high: Decimal,
    side: str,
) -> set[str]:
    """Detect observable Type 6 lure candles: aggressive directional candle into the real zone
    with no post-sweep reversal yet (cannot be treated as valid setup displacement).
    """
    if trap_type != "TYPE_6_DISPLACEMENT_AS_LURE_TRAP":
        return set()
    lures: set[str] = set()
    for b in bars:
        # Candle driving AGAINST setup direction into the real zone is the lure candle
        driving_against = b.is_bullish if side == "SHORT" else b.is_bearish
        touches_zone = b.high >= zone_low and b.low <= zone_high
        if driving_against and touches_zone and b.range > 0 and (b.body / b.range) >= Decimal("0.60"):
            lures.add(b.bar_id)
    return lures


def evaluate_trap_cycle(
    contract: dict,
    bars_by_tf: dict[str, list[Bar]],
    *,
    zone_touched: bool,
    type4_opposing_fvg_trap: bool = False,
    collection_sweep_confirmed: bool = False,
    collection_rejection_confirmed: bool = False,
    collection_displacement_confirmed: bool = False,
    collection_shift_confirmed: bool = False,
    extra_facts: dict | None = None,
) -> dict:
    """Evaluate Module 02 trap phase strictly from observable market data & contract AST."""
    tc = contract["trap_context"]
    ident = contract["identity"]
    lv = contract["original_levels"]
    resolutions = contract.get("conflict_resolutions")

    trap_type = tc["trap_type"]
    trap_tf = str(tc.get("trap_timeframe") or contract["collection_requirements"]["sweep_timeframe"])
    bars = bars_by_tf.get(trap_tf) or bars_by_tf.get("M5") or bars_by_tf.get("M1") or []
    z_lo = to_decimal(lv["real_zone_low"])
    z_hi = to_decimal(lv["real_zone_high"])
    t_lo = to_decimal(tc["trap_location"]["low"])
    t_hi = to_decimal(tc["trap_location"]["high"])

    # Observable trap-location interaction (never marks trap COMPLETE by itself!)
    entered_trap_location = any(b.high >= t_lo and b.low <= t_hi for b in bars if b.close_ms >= ident["created_at_ms"])

    # Evaluate required liquidity events
    liq_results = []
    all_liq_met = True
    latest_liq_ts: int | None = None
    for ev in tc["required_liquidity_events"]:
        ev_bars = bars_by_tf.get(str(ev.get("timeframe", trap_tf))) or bars
        met, ts, bid = _detect_liquidity_event(ev, ev_bars, ident["created_at_ms"])
        liq_results.append({"side": ev["side"], "level": ev["level"], "met": met, "ts_ms": ts, "bar_id": bid})
        if not met:
            all_liq_met = False
        elif ts is not None:
            latest_liq_ts = max(latest_liq_ts, ts) if latest_liq_ts is not None else ts

    lure_bar_ids = _identify_lure_bar_ids(bars, trap_type, z_lo, z_hi, ident["side"])

    # Type-specific observable checks (strictly proxy-based)
    type_proxy_status = PASS
    type_proxy_detail = f"{trap_type} proxy satisfied"
    if trap_type == "TYPE_4_CHOCH_CONFIRMATION_TRAP" and type4_opposing_fvg_trap:
        type_proxy_status = FAIL
        type_proxy_detail = "Type 4 CHoCH Confirmation Trap active: break trapped on wrong side of opposing FVG CE"
    elif trap_type == "TYPE_6_DISPLACEMENT_AS_LURE_TRAP" and lure_bar_ids and not collection_shift_confirmed:
        type_proxy_status = PENDING
        type_proxy_detail = f"Type 6 lure candle(s) detected ({len(lure_bar_ids)}); excluded from displacement evidence"
    elif trap_type == "TYPE_0_UNCLASSIFIED":
        type_proxy_status = PENDING
        type_proxy_detail = "Trap type unclassified; awaiting explicit trap liquidity completion"

    # C10 conflict check: Trap Score 7-9/9 rubric is undefined in SKILL.md
    c10_res = resolve_conflict(resolutions, "C10_TRAP_SCORE_FORMULA")
    trap_score = tc.get("trap_score")
    score_status = PASS
    score_detail = "trap_score gate inactive"
    if trap_score is not None:
        if c10_res is None:
            score_status = CONFLICT_UNRESOLVED
            score_detail = "C10_TRAP_SCORE_FORMULA unresolved: 9-point Trap Score rubric undefined in SKILL.md"
        elif c10_res == "USE_GEMINI_PROVIDED_SCORE_WITH_EVIDENCE":
            if trap_score >= 7:
                score_status = PASS
                score_detail = f"Gemini-reported trap_score={trap_score}/9 >= 7"
            else:
                score_status = FAIL
                score_detail = f"Gemini-reported trap_score={trap_score}/9 < 7"
        else:
            score_status = PASS
            score_detail = "numeric Trap Score gate explicitly deactivated by conflict_resolutions"

    # Build facts dictionary for the structured required_trap_completion AST
    facts = {
        "zone_touched": {"value": zone_touched, "timestamp_ms": latest_liq_ts},
        "trap_location_entered": {"value": entered_trap_location, "timestamp_ms": latest_liq_ts},
        "required_liquidity_events_swept": {"value": all_liq_met, "timestamp_ms": latest_liq_ts},
        "sweep_confirmed": {"value": collection_sweep_confirmed, "timestamp_ms": latest_liq_ts},
        "rejection_confirmed": {"value": collection_rejection_confirmed, "timestamp_ms": latest_liq_ts},
        "displacement_confirmed": {"value": collection_displacement_confirmed, "timestamp_ms": latest_liq_ts},
        "structure_shift_confirmed": {"value": collection_shift_confirmed, "timestamp_ms": latest_liq_ts},
        "type4_trap_active": {"value": type4_opposing_fvg_trap, "timestamp_ms": latest_liq_ts},
        "type6_lure_present": {"value": bool(lure_bar_ids), "timestamp_ms": latest_liq_ts},
        "trap_score": {"value": trap_score, "timestamp_ms": latest_liq_ts},
    }
    if extra_facts:
        facts.update(extra_facts)

    ast_res = evaluate_condition(tc["required_trap_completion"], facts)

    # Phase determination: NEVER COMPLETE merely on zone touch!
    if score_status == CONFLICT_UNRESOLVED:
        phase = "ACTIVE" if (entered_trap_location or all_liq_met) else "ENGINEERING"
        gate_status = CONFLICT_UNRESOLVED
        reason = score_detail
    elif score_status == FAIL:
        phase = "ACTIVE" if entered_trap_location else "ENGINEERING"
        gate_status = FAIL
        reason = score_detail
    elif type_proxy_status == FAIL:
        phase = "ACTIVE"
        gate_status = FAIL
        reason = type_proxy_detail
    elif all_liq_met and ast_res.is_pass() and type_proxy_status == PASS:
        # Extra safeguard: trap cannot become COMPLETE if ONLY zone_touched happened without liquidity sweep
        phase = "COMPLETE"
        gate_status = PASS
        reason = f"{trap_type} COMPLETE (observable liquidity events swept & completion condition passed)"
    elif entered_trap_location or any(r["met"] for r in liq_results):
        phase = "ACTIVE"
        gate_status = PENDING if ast_res.status in (PASS, PENDING) else ast_res.status
        reason = f"{trap_type} ACTIVE: awaiting full observable completion ({ast_res.detail})"
    else:
        phase = "ENGINEERING"
        gate_status = PENDING
        reason = f"{trap_type} ENGINEERING: waiting for trap liquidity interaction"

    return {
        "status": gate_status,
        "phase": phase,
        "trap_type": trap_type,
        "reason": reason,
        "trap_score": trap_score,
        "trap_score_status": score_status,
        "liquidity_events": liq_results,
        "lure_bar_ids": sorted(lure_bar_ids),
        "ast_result": ast_res.to_dict(),
        "completion_ts_ms": latest_liq_ts if phase == "COMPLETE" else None,
        "proxy_note": "Derived strictly from observable price/wick/close proxies; no hidden order claims.",
    }
