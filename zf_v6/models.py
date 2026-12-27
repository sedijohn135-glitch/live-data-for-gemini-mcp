"""Canonical Module 07.B Entry Model Registry (22 models from skill/master-v6/SKILL.md:906-932).

Strict rules:
- Canonical model numbering matches `skill/master-v6/SKILL.md` Module 07.B EXACTLY.
- Exactly ONE primary_entry_model per setup (no blending).
- Models 15 & 16 are general context/avoidance FILTERS, never standalone entry triggers.
- Prioritized executable models with complete dedicated trigger + execution logic:
    1  ICT 2022
    4  Turtle Soup
    5  Turtle Soup Deferred + Rejection
    6  London Silver Bullet (03:00-04:00 NY)
    7  AM Silver Bullet (10:00-11:00 NY)
    8  PM Silver Bullet (14:00-15:00 NY)
    9  OTE (0.618-0.790; preferred deep 0.705-0.790)
    19 CISD (wired to structure.detect_cisd())
    20 Breaker Block
    22 PO3 (Accumulation -> Manipulation -> Distribution)
- Unimplemented / under-specified models (2, 3, 10, 11, 12, 13, 14, 17, 18, 21) fail closed with explicit reason.
- NEVER falls back to generic `authorized_execution_boundaries` to prove an unimplemented or missing trigger!
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from .decimal_utils import fmt_price, midpoint, to_decimal
from .market_feed import Bar, SessionState
from .structure import confirmed_swings, detect_cisd

_NY_TZ = ZoneInfo("America/New_York")
BODY_REQUIRED_MODEL_IDS = (1, 6, 7, 8)  # User Decision 2: master-skill BODY FVG boundaries!
_FX_SYMBOLS = {"EURUSD", "GBPUSD", "AUDUSD", "NZDUSD", "USDCAD", "USDCHF", "USDJPY", "EURGBP", "EURJPY", "GBPJPY"}


def _ny_hm(ms: int) -> tuple[int, int]:
    dt = datetime.fromtimestamp(ms / 1000, timezone.utc).astimezone(_NY_TZ)
    return dt.hour, dt.minute


@dataclass(frozen=True)
class ModelSpec:
    model_id: int
    name: str
    support_status: str              # "IMPLEMENTED" | "NEEDS_CLARIFICATION" | "FILTER_ONLY"
    default_method: str
    execution_timing: str            # "IMMEDIATE_ON_CONFIRMED_CLOSE" | "RETRACEMENT" | "FILTER"
    required_context: tuple[str, ...]
    chronological_events: tuple[str, ...]
    confirmation_trigger: str
    execution_anchor: str
    price_calculation: str
    invalidation_rule: str
    expiration_rule: str
    notes: str


# Exact canonical 22-model inventory from skill/master-v6/SKILL.md §07.B (lines 906-932)
ENTRY_MODEL_REGISTRY: dict[int, ModelSpec] = {
    1: ModelSpec(
        1, "ICT 2022", "IMPLEMENTED", "FVG_ENTRY", "RETRACEMENT",
        ("active_kill_zone", "valid_pda", "htf_context"),
        ("LIQUIDITY_SWEEP", "DISPLACEMENT_AND_BOS_OR_MSS", "POST_SWEEP_FVG_CREATED", "RETRACEMENT_INTO_FVG"),
        "Closed-body BOS/MSS post-sweep creating a displacement FVG (boundary_mode explicit; SKILL #1 specifies BODY).",
        "Post-sweep displacement FVG (edge or 50% CE per execution_method).",
        "Target zone = FVG [lower, upper] (or CE ± ce_tolerance) intersected with authorized_execution_boundaries.",
        "Explicit contract invalidation_level closed-body breach (M5/M15 per C04) or FVG invalidated/consumed.",
        "Contract valid_until or kill-zone close / TP1 reached before fill.",
        "NY KZ 07:00-09:00 or allowed contract KZ. SSL/BSL taken -> BOS/MSS -> FVG -> retracement entry inside FVG.",
    ),
    2: ModelSpec(
        2, "Market Anchor Buy/Sell ATH", "NEEDS_CLARIFICATION", "MODEL_SPECIFIC_ENTRY", "RETRACEMENT",
        ("ath_regime_verified", "ssl_swept", "inversion_fvg"),
        ("ATH_CHECK", "SSL_SWEEP", "INVERSION_FVG_FORMED"),
        "ATH-only model: SSL swept + Inv.FVG formed + body stays inside.",
        "Inversion FVG edge/CE (ATH definition unquantified in SKILL.md).",
        "Not executable until exact ATH lookback & body rule are approved.",
        "Body close beyond Inversion FVG far edge or contract invalidation_level.",
        "Contract valid_until.",
        "Fail-closed: exact ATH lookback window and SELL-side symmetry not fully quantified in SKILL.md.",
    ),
    3: ModelSpec(
        3, "ICT Price Action Model 2 Amplified", "NEEDS_CLARIFICATION", "OB_OPEN_ENTRY", "RETRACEMENT",
        ("monthly_weekly_bullish", "untouched_discount_pda", "tue_wed_0600_et"),
        ("HTF_BULLISH", "WEEKLY_REVERSAL_WINDOW", "DISCOUNT_PDA_TEST"),
        "Monthly/Weekly bullish + untouched discount PDA, Tue-Wed 06:00 ET.",
        "Untouched discount PDA (not quantified in SKILL.md).",
        "Not executable until exact 06:00 ET trigger tolerance and SHORT symmetry are specified.",
        "Contract invalidation_level.",
        "Contract valid_until.",
        "Fail-closed: Weekly/Monthly bias window and exact entry trigger candle rule unquantified.",
    ),
    4: ModelSpec(
        4, "Turtle Soup", "IMPLEMENTED", "MARKET_ON_CONFIRMED_CLOSE", "IMMEDIATE_ON_CONFIRMED_CLOSE",
        ("old_high_or_low_pool", "active_kill_zone"),
        ("OLD_HL_BREACH", "CLOSE_BACK_INSIDE", "RAPID_DEPARTURE_DISPLACEMENT_AND_SHIFT"),
        "Confirmed sweep breach beyond old H/L + close back inside + rapid departure (displacement + post-sweep shift).",
        "Post-confirmation executable quote (BUY ASK / SELL BID) inside authorized_execution_boundaries.",
        "Immediate execution on first eligible quote >= confirmation_ts_ms within authorized_execution_boundaries.",
        "Contract invalidation_level breach or sweep extreme broken before dispatch.",
        "Contract valid_until, max_chase_price, or TP1 reached before execution.",
        "Immediate-entry model: MUST NOT wait for an arbitrary retracement after full confirmation.",
    ),
    5: ModelSpec(
        5, "Turtle Soup Deferred + Rejection", "IMPLEMENTED", "FIRST_VALID_RETRACEMENT", "RETRACEMENT",
        ("stop_hunt_completed", "valid_pda"),
        ("STOP_HUNT_BREACH", "RETEST_INTO_PDA", "WICK_INSIDE_BODY_OUTSIDE_REJECTION"),
        "Post-stop-hunt retest bar with wick penetrating PDA and closed body remaining outside PDA + shift.",
        "PDA edge/retest zone after rejection close.",
        "Target zone = [pda_low, pda_high] intersected with authorized_execution_boundaries; waits for post-rejection tick.",
        "Body closes beyond far side of PDA/invalidation_level.",
        "Contract valid_until or TP1 reached before retest.",
        "Iron Rule #19: MUST wait for retest + wick-inside/body-outside rejection; never enter immediately on stop hunt.",
    ),
    6: ModelSpec(
        6, "London Silver Bullet", "IMPLEMENTED", "FVG_ENTRY", "RETRACEMENT",
        ("window_0300_0400_ny", "prior_bms_or_mss"),
        ("PRIOR_BMS", "LONDON_SB_WINDOW_ACTIVE", "SB_FVG_CREATED_IN_WINDOW", "RETRACEMENT_INTO_FVG"),
        "Active 03:00-04:00 NY Silver Bullet + prior BMS/MSS + FVG formed inside the 03:00-04:00 NY window.",
        "Silver Bullet FVG formed inside 03:00-04:00 NY.",
        "Target zone = window FVG [lower, upper] (or CE) intersected with authorized_execution_boundaries.",
        "Contract invalidation_level or FVG closed-body failure.",
        "Window ends at 04:00 NY or contract valid_until.",
        "Iron Rule #9: Strictly 03:00-04:00 NY (DST automatic). Never 03:00-04:00 PM.",
    ),
    7: ModelSpec(
        7, "AM Silver Bullet", "IMPLEMENTED", "FVG_ENTRY", "RETRACEMENT",
        ("window_1000_1100_ny", "prior_bms_or_mss"),
        ("PRIOR_BMS", "AM_SB_WINDOW_ACTIVE", "SB_FVG_CREATED_IN_WINDOW", "RETRACEMENT_INTO_FVG"),
        "Active 10:00-11:00 NY Silver Bullet + prior BMS/MSS + FVG formed inside the 10:00-11:00 NY window.",
        "Silver Bullet FVG formed inside 10:00-11:00 NY.",
        "Target zone = window FVG [lower, upper] (or CE) intersected with authorized_execution_boundaries.",
        "Contract invalidation_level or FVG closed-body failure.",
        "Window ends at 11:00 NY or contract valid_until.",
        "Iron Rule #9: Strictly 10:00-11:00 NY (DST automatic).",
    ),
    8: ModelSpec(
        8, "PM Silver Bullet", "IMPLEMENTED", "FVG_ENTRY", "RETRACEMENT",
        ("window_1400_1500_ny", "prior_bms_or_mss"),
        ("PRIOR_BMS", "PM_SB_WINDOW_ACTIVE", "SB_FVG_CREATED_IN_WINDOW", "RETRACEMENT_INTO_FVG"),
        "Active 14:00-15:00 NY Silver Bullet + prior BMS/MSS + FVG formed inside the 14:00-15:00 NY window.",
        "Silver Bullet FVG formed inside 14:00-15:00 NY.",
        "Target zone = window FVG [lower, upper] (or CE) intersected with authorized_execution_boundaries.",
        "Contract invalidation_level or FVG closed-body failure.",
        "Window ends at 15:00 NY or contract valid_until.",
        "Iron Rule #9: Strictly 14:00-15:00 NY (DST automatic). 15:00-16:00 NY is NOT Silver Bullet.",
    ),
    9: ModelSpec(
        9, "OTE", "IMPLEMENTED", "OTE_ENTRY", "RETRACEMENT",
        ("post_bos_or_mss_impulse_leg", "validated_anchor_leg"),
        ("SWEEP", "BOS_OR_MSS_IMPULSE_LEG", "RETRACEMENT_INTO_0618_0790"),
        "Validated impulse leg post-BOS/MSS + live executable retracement into Fibo 0.618-0.790 (deep preferred 0.705-0.790).",
        "Validated Fibo anchor leg (leg_low < leg_high; explicit or authorized post-sweep displacement leg).",
        "LONG: [high - 0.790*span, high - 0.618*span]; SHORT: [low + 0.618*span, low + 0.790*span] (deep: 0.705-0.790).",
        "Anchor leg broken beyond origin/invalidation_level.",
        "Contract valid_until or TP1 reached before retracement.",
        "Corrected from 0.786 to canonical SKILL.md §07.B #9 range 0.618-0.790 (preferred deep 0.705-0.790).",
    ),
    10: ModelSpec(
        10, "IOFED", "NEEDS_CLARIFICATION", "FVG_ENTRY", "RETRACEMENT",
        ("fresh_fvg", "partial_entry_nested_fvg"),
        ("INITIAL_FVG", "PARTIAL_PENETRATION", "NESTED_FVG_FORMED"),
        "Price enters partially into FVG -> reverses -> creates nested FVG inside original.",
        "Nested FVG inside original FVG.",
        "Not executable until exact partial-penetration percentage is defined.",
        "Body close beyond original FVG far boundary.",
        "Contract valid_until.",
        "Fail-closed: exact partial-fill threshold and nested FVG TF not quantified in SKILL.md.",
    ),
    11: ModelSpec(
        11, "Smart Money Three-Stage Staging ATH", "NEEDS_CLARIFICATION", "MODEL_SPECIFIC_ENTRY", "RETRACEMENT",
        ("ath_regime", "three_stage_distribution"),
        ("STAGE_1_CLOSE", "STAGE_2_CLOSE", "STAGE_3_CLOSE", "NO_BODY_ABOVE_CE"),
        "3 progressive closing distribution stages at ATH + no body close above CE.",
        "Stage 3 CE.",
        "Not executable until exact stage separation & CE formula are specified.",
        "Body close above CE.",
        "Contract valid_until.",
        "Fail-closed: ATH-only 3-stage quantitative thresholds not specified in SKILL.md.",
    ),
    12: ModelSpec(
        12, "Opening Range First Presented FVG AM", "NEEDS_CLARIFICATION", "FVG_ENTRY", "RETRACEMENT",
        ("am_opening_range_30m", "opposing_liquidity", "displacement", "tethered"),
        ("OR_COMPLETE", "FIRST_PRESENTED_FVG", "RETRACEMENT"),
        "First presented FVG after London 01:30 / NY 07:00 / Equities 09:30 30m Opening Range.",
        "First presented AM OR FVG.",
        "Not executable until 'tethered' quantitative rule and OR choice are defined.",
        "Contract invalidation_level.",
        "Session close / contract valid_until.",
        "Fail-closed: exact 'tethered' rule not quantified in SKILL.md.",
    ),
    13: ModelSpec(
        13, "Opening Range First Presented FVG PM", "NEEDS_CLARIFICATION", "FVG_ENTRY", "RETRACEMENT",
        ("pm_opening_range_1330_1400_ny", "opposing_liquidity", "displacement"),
        ("PM_OR_COMPLETE", "FIRST_PRESENTED_FVG", "RETRACEMENT"),
        "First presented FVG after PM OR (13:30-14:00 NY).",
        "First presented PM OR FVG.",
        "Not executable until 'tethered' rule & 90% interaction threshold are quantified.",
        "Contract invalidation_level.",
        "PM close / contract valid_until.",
        "Fail-closed: exact PM OR tethered rule unquantified in SKILL.md.",
    ),
    14: ModelSpec(
        14, "NY Lunch Macro to PM Continuation", "NEEDS_CLARIFICATION", "FVG_ENTRY", "RETRACEMENT",
        ("lunch_macro_target_1000_ny", "after_1300_ny", "pm_fvg"),
        ("POST_1000_FIRST_SWING_MARKED", "LUNCH_1200_1300_COMPLETE", "AFTER_1300_PM_FVG"),
        "After 13:00 NY ONLY (never during 12:00-13:00 NY Lunch): PM FVG continuation toward 10:00 AM first swing.",
        "Post-13:00 NY PM FVG.",
        "Not executable until post-lunch sweep/displacement pairing is formally specified.",
        "Contract invalidation_level.",
        "PM close / contract valid_until.",
        "Fail-closed: Lunch Macro absolute block enforced in session gate; PM trigger awaits formal spec.",
    ),
    15: ModelSpec(
        15, "Low Resistance Liquidity Run", "FILTER_ONLY", "MODEL_SPECIFIC_ENTRY", "FILTER",
        ("opposing_liquidity_run",),
        ("OPPOSING_BSL_OR_SSL_SWEPT",),
        "NOT a standalone entry trigger — general filter verifying opposing liquidity taken prior to entry.",
        "N/A (filter only).",
        "N/A (filter only).",
        "N/A (filter only).",
        "N/A (filter only).",
        "Iron Rule #20: Bearish entry requires BSL taken; Bullish entry requires SSL taken.",
    ),
    16: ModelSpec(
        16, "High Resistance Conditions", "FILTER_ONLY", "MODEL_SPECIFIC_ENTRY", "FILTER",
        ("chop_or_unrespected_fvg",),
        ("HIGH_RESISTANCE_CHECK",),
        "NOT a standalone entry trigger — avoidance/risk-reduction filter when FVGs fail or chop persists.",
        "N/A (filter only).",
        "N/A (filter only).",
        "N/A (filter only).",
        "N/A (filter only).",
        "Iron Rule #21: First FVG without respect or persistent chop -> do NOT force trade.",
    ),
    17: ModelSpec(
        17, "Venom", "NEEDS_CLARIFICATION", "FVG_ENTRY", "RETRACEMENT",
        ("ssl_sweep", "bullish_htf", "sibi_fang_1", "bisi_fang_2"),
        ("SSL_SWEEP", "SIBI_FANG_1", "BISI_FANG_2", "ENTRY_LE_BISI_CLOSE"),
        "SIBI (fang 1) -> BISI (fang 2) -> entry <= BISI close.",
        "BISI fang close / gap.",
        "Not executable until exact fang spacing and SHORT inverse rules are specified.",
        "Contract invalidation_level.",
        "Contract valid_until.",
        "Fail-closed: fang spacing and bearish symmetry not quantified in SKILL.md.",
    ),
    18: ModelSpec(
        18, "Judas Swing Entry", "NEEDS_CLARIFICATION", "MARKET_ON_CONFIRMED_CLOSE", "IMMEDIATE_ON_CONFIRMED_CLOSE",
        ("asian_range_m5", "ny_midnight_open", "london_or_ny_open"),
        ("ASIAN_RANGE_SWEPT", "MIDNIGHT_OPEN_RETURN"),
        "Sweep one side of M5 Asian Range + Midnight Open -> return from opposite side.",
        "Opposite-side reclaim / OB.",
        "Not executable until exact Asian Range hours & Midnight Open deviation tolerance are confirmed.",
        "Contract invalidation_level.",
        "Session close / contract valid_until.",
        "Fail-closed: exact Asian Range hours (NY vs UTC) not specified in SKILL.md.",
    ),
    19: ModelSpec(
        19, "CISD", "IMPLEMENTED", "CISD_ENTRY", "IMMEDIATE_ON_CONFIRMED_CLOSE",
        ("valid_pda", "post_sweep_context"),
        ("SWEEP", "OPPOSING_CANDLE_DELIVERY_RUN", "BODY_CLOSE_THROUGH_OPPOSING_RUN_OPEN"),
        "Wired directly to structure.detect_cisd(): closed body breaks the open of the opposing candle run post-sweep.",
        "CISD reference open price (open of first candle in opposing delivery run).",
        "Immediate on confirmed CISD close inside authorized_execution_boundaries (or retest if retracement_required=true).",
        "Contract invalidation_level or body close back beyond opposing run extreme.",
        "Contract valid_until or TP1 reached before execution.",
        "Primary CISD model: uses detect_cisd() — zero fallback to generic authorized boundaries.",
    ),
    20: ModelSpec(
        20, "Breaker Block", "IMPLEMENTED", "BREAKER_RETEST", "RETRACEMENT",
        ("failed_ob_sequence", "cisd_open_anchor"),
        ("OB_HIGH_LOW_HH_OR_LOW_HIGH_LL", "OB_FAILURE_DISPLACEMENT", "RETEST_INTO_BREAKER_ZONE"),
        "Confirmed Failed OB (bearish: H->L->HH break lower; bullish: L->H->LL break higher) + live retest into Breaker zone.",
        "Breaker Block zone / CISD Open anchor.",
        "Target zone = explicit/detected Breaker [lower, upper] intersected with authorized_execution_boundaries.",
        "Closed body beyond breaker far boundary / contract invalidation_level.",
        "Contract valid_until or TP1 reached before retest.",
        "Iron Rule #15 Breaker Precedence: validates actual Failed OB + CISD/retest evidence.",
    ),
    21: ModelSpec(
        21, "Suspension Block Inversion", "NEEDS_CLARIFICATION", "MODEL_SPECIFIC_ENTRY", "RETRACEMENT",
        ("suspension_block", "displacement_trigger", "ce_boundary"),
        ("WICK_PENETRATION_BODY_OUTSIDE", "DISPLACEMENT_INVERSION", "CE_HELD"),
        "Wick penetrates Suspension Block, body outside, CE hard boundary, displacement trigger required.",
        "Suspension Block CE.",
        "Not executable until exact Suspension Block identification rule is approved.",
        "Post-inversion body close beyond CE (Iron Rule #17).",
        "Contract valid_until.",
        "Fail-closed: exact Suspension Block 3-bar identification rule awaits operator sign-off.",
    ),
    22: ModelSpec(
        22, "PO3", "IMPLEMENTED", "MARKET_ON_CONFIRMED_CLOSE", "IMMEDIATE_ON_CONFIRMED_CLOSE",
        ("accumulation_range", "manipulation_sweep", "distribution_leg"),
        ("ACCUMULATION_RANGE_DEFINED", "MANIPULATION_SWEEP_BEYOND_RANGE", "DISTRIBUTION_DISPLACEMENT_AND_MSS"),
        "Accumulation range + Manipulation sweep outside range + Distribution leg displacement/MSS back inside/beyond.",
        "First eligible quote after Distribution displacement/MSS close inside authorized_execution_boundaries.",
        "Immediate execution on confirmed Distribution close within authorized_execution_boundaries.",
        "Contract invalidation_level or manipulation extreme re-breached against distribution.",
        "Contract valid_until or TP1 reached before execution.",
        "Canonical AMD / Power of 3 model (now correctly ID #22 per SKILL.md §07.B).",
    ),
}

IMPLEMENTED_MODELS = tuple(k for k, v in ENTRY_MODEL_REGISTRY.items() if v.support_status == "IMPLEMENTED")
FILTER_ONLY_MODELS = tuple(k for k, v in ENTRY_MODEL_REGISTRY.items() if v.support_status == "FILTER_ONLY")
NEEDS_CLARIFICATION_MODELS = tuple(k for k, v in ENTRY_MODEL_REGISTRY.items() if v.support_status == "NEEDS_CLARIFICATION")

SILVER_BULLET_WINDOWS = {
    6: ("LONDON_OPEN_SB", "LONDON_SB"),
    7: ("AM_SB",),
    8: ("PM_SB",),
}


def evaluate_model_filters(
    *,
    side: str,
    collection_result: dict,
    ifvg_result: dict,
    bars_m5: list[Bar],
) -> dict:
    """Evaluate canonical general filter models #15 (LRLR) and #16 (High Resistance Conditions).

    Neither #15 nor #16 can trigger an entry standalone.
    """
    # Model #15: Low Resistance Liquidity Run — bearish requires BSL swept; bullish requires SSL swept.
    sweep_ok = bool(collection_result.get("sweep", {}).get("confirmed", False))
    want_pool = "BSL" if side.upper() == "SHORT" else "SSL"
    lrlr = {
        "model_id": 15,
        "name": ENTRY_MODEL_REGISTRY[15].name,
        "role": "FILTER_ONLY",
        "status": "PASS" if sweep_ok else "PENDING",
        "opposing_pool": want_pool,
        "detail": (
            f"LRLR filter satisfied: opposing {want_pool} swept"
            if sweep_ok else f"LRLR filter waiting: opposing {want_pool} not yet swept (Iron Rule #20)"
        ),
    }

    # Model #16: High Resistance Conditions — check failed opposing FVG inversion or excessive M5 chop.
    opp_fvgs = ifvg_result.get("opposing_fvgs") or []
    failed_invs = [f for f in opp_fvgs if f.get("status") in ("FAILED_INVERSION", "RECLAIMED")]
    recent_m5 = bars_m5[-6:]
    flips = 0
    if len(recent_m5) >= 3:
        dirs = [1 if b.is_bullish else (-1 if b.is_bearish else 0) for b in recent_m5]
        dirs = [d for d in dirs if d != 0]
        flips = sum(1 for a, b in zip(dirs, dirs[1:]) if a != b)
    high_res = bool(failed_invs) or (len(recent_m5) >= 6 and flips >= 5)
    hrc = {
        "model_id": 16,
        "name": ENTRY_MODEL_REGISTRY[16].name,
        "role": "FILTER_ONLY",
        "status": "FAIL" if high_res else "PASS",
        "threshold_status": "PAPER_ONLY_HEURISTIC_UNAPPROVED",
        "high_resistance_detected": high_res,
        "failed_inversions": len(failed_invs),
        "recent_m5_direction_flips": flips,
        "detail": (
            f"High resistance detected (failed_inversions={len(failed_invs)}, m5_flips={flips}): do not force trade"
            if high_res else f"Path conditions acceptable (failed_inversions={len(failed_invs)}, m5_flips={flips})"
        ),
    }
    return {"model_15_lrlr": lrlr, "model_16_high_resistance": hrc}


def _intersect_zones(a_lo: Decimal, a_hi: Decimal, b_lo: Decimal, b_hi: Decimal) -> tuple[Decimal, Decimal] | None:
    lo = max(a_lo, b_lo)
    hi = min(a_hi, b_hi)
    return (lo, hi) if lo <= hi else None


def _detect_failed_ob_breaker(bars: list[Bar], side: str, after_ms: int, pivot_k: int = 1) -> dict | None:
    """Detect canonical Breaker Block Failed-OB pattern strictly using confirmed non-repainting pivots:
    - SHORT (Bearish BB): Pivot High (H) -> Pivot Low (L) -> Higher Pivot High (HH), then closed break below L.
    - LONG  (Bullish BB): Pivot Low (L) -> Pivot High (H) -> Lower Pivot Low (LL), then closed break above H.
    Returns breaker zone & anchor, or None.
    """
    relevant = [b for b in bars if b.close_ms >= after_ms]
    pivots = confirmed_swings(relevant, k=pivot_k)
    if len(pivots) < 3:
        return None
    want_bull = side.upper() == "LONG"
    for idx in range(2, len(pivots)):
        p1, p2, p3 = pivots[idx - 2], pivots[idx - 1], pivots[idx]
        if not want_bull:
            if p1.kind == "HIGH" and p2.kind == "LOW" and p3.kind == "HIGH" and p3.level > p1.level:
                ob_bar = relevant[p2.candle_index]
                # Break strictly AFTER p3 pivot confirmation (zero look-ahead!)
                for brk in relevant[p3.confirmed_at_index + 1:]:
                    if brk.close < p2.level:
                        lo = min(ob_bar.open, ob_bar.close)
                        hi = max(ob_bar.open, ob_bar.close)
                        if hi == lo:
                            lo, hi = ob_bar.low, ob_bar.high
                        return {
                            "side": "BEARISH_BREAKER",
                            "lower": lo, "upper": hi,
                            "cisd_open": ob_bar.open,
                            "break_candle_id": brk.bar_id,
                            "confirmation_ts_ms": brk.close_ms,
                            "failed_ob_candle_id": ob_bar.bar_id,
                            "pivots": [p1.swing_id, p2.swing_id, p3.swing_id],
                            "pivot_confirmed_at_ms": p3.confirmed_at_ms,
                        }
        else:
            if p1.kind == "LOW" and p2.kind == "HIGH" and p3.kind == "LOW" and p3.level < p1.level:
                ob_bar = relevant[p2.candle_index]
                for brk in relevant[p3.confirmed_at_index + 1:]:
                    if brk.close > p2.level:
                        lo = min(ob_bar.open, ob_bar.close)
                        hi = max(ob_bar.open, ob_bar.close)
                        if hi == lo:
                            lo, hi = ob_bar.low, ob_bar.high
                        return {
                            "side": "BULLISH_BREAKER",
                            "lower": lo, "upper": hi,
                            "cisd_open": ob_bar.open,
                            "break_candle_id": brk.bar_id,
                            "confirmation_ts_ms": brk.close_ms,
                            "failed_ob_candle_id": ob_bar.bar_id,
                            "pivots": [p1.swing_id, p2.swing_id, p3.swing_id],
                            "pivot_confirmed_at_ms": p3.confirmed_at_ms,
                        }
    return None


def compute_model_execution_zone(
    contract: dict,
    *,
    executable_price: Decimal,
    collection_result: dict,
    ifvg_result: dict,
    bars_by_tf: dict[str, list[Bar]],
    session: SessionState | None = None,
    quote_ts_ms: int | None = None,
    confirmation_ts_ms: int | None = None,
) -> dict:
    """Evaluate the SINGLE canonical primary entry model with dedicated per-model logic.

    Enforces:
    - Model support gate (NEEDS_CLARIFICATION and FILTER_ONLY fail closed).
    - ZERO generic fallback to `authorized_execution_boundaries` for missing model evidence!
    - Retracement vs immediate-entry semantics respected strictly.
    - OTE corrected to 0.618-0.790 (preferred deep 0.705-0.790).
    - Model #19 wired directly to structure.detect_cisd().
    - Models #6, #7, #8 strictly require their exact NY Silver Bullet window + FVG formed inside window.
    - No retroactive tick accepted before `confirmation_ts_ms`!
    """
    em = contract["execution_model"]
    ident = contract["identity"]
    lv = contract["original_levels"]
    digits = int(contract.get("symbol_spec", {}).get("digits", 2))
    side = ident["side"]
    model_id = em["primary_entry_model"]
    spec = ENTRY_MODEL_REGISTRY[model_id]
    method = em["execution_method"]
    params = em["model_parameters"]
    missed_cfg = em["missed_entry_condition"]

    base = {
        "model_id": model_id,
        "model_name": spec.name,
        "support_status": spec.support_status,
        "execution_method": method,
        "execution_timing": spec.execution_timing,
        "execution_anchor": None,
        "model_trigger_verified": False,
        "model_trigger_ts_ms": None,
        "target_zone": None,
        "valid_entry_range": None,
        "deep_ote_zone": None,
        "cisd_break": None,
        "breaker_info": None,
        "missed_entry": False,
        "execution_price_valid": False,
    }

    if spec.support_status == "FILTER_ONLY":
        return {
            **base,
            "status": "UNSUPPORTED",
            "reason": f"Model #{model_id} ({spec.name}) is FILTER_ONLY, never a standalone entry trigger: {spec.notes}",
        }
    if spec.support_status != "IMPLEMENTED":
        return {
            **base,
            "status": "UNSUPPORTED",
            "reason": f"Model #{model_id} ({spec.name}) is {spec.support_status} (fail-closed): {spec.notes}",
        }

    auth_lo = to_decimal(em["authorized_execution_boundaries"]["low"])
    auth_hi = to_decimal(em["authorized_execution_boundaries"]["high"])
    tp1 = to_decimal(lv["tp1"])
    missed_beyond = to_decimal(missed_cfg["max_chase_price"]) if missed_cfg.get("max_chase_price") is not None else None

    # Check missed-entry / anti-chase guards FIRST
    ran_past_tp1 = (executable_price >= tp1) if side == "LONG" else (executable_price <= tp1)
    ran_past_chase = (
        (executable_price > missed_beyond) if side == "LONG" else (executable_price < missed_beyond)
    ) if missed_beyond is not None else False
    if ran_past_tp1 or ran_past_chase:
        return {
            **base,
            "status": "FAIL",
            "missed_entry": True,
            "reason": (
                f"MISSED_ENTRY: price {fmt_price(executable_price, digits)} ran beyond "
                f"{'TP1' if ran_past_tp1 else 'max_chase_price'} (never chase)"
            ),
        }

    # --- Per-model dedicated trigger & execution anchor calculation ---
    sweep_info = collection_result.get("sweep") or {}
    disp_info = collection_result.get("displacement") or {}
    shift_info = collection_result.get("structure_shift") or {}
    sweep_ts = sweep_info.get("sweep_ts_ms")
    shift_ok = bool(shift_info.get("confirmed", False))
    disp_ok = bool(disp_info.get("confirmed", False))
    sweep_ok = bool(sweep_info.get("confirmed", False))
    fvg_created = disp_info.get("fvg_created")
    model_tf = str(params.get("timeframe") or contract["collection_requirements"]["displacement_timeframe"])
    tf_bars = bars_by_tf.get(model_tf) or bars_by_tf.get("M5") or bars_by_tf.get("M1") or []

    target_lo: Decimal | None = None
    target_hi: Decimal | None = None
    trigger_verified = False
    trigger_ts_ms: int | None = None
    anchor_desc = spec.execution_anchor
    is_retracement_model = spec.execution_timing == "RETRACEMENT" or bool(em["retracement_required"])

    if model_id == 1:  # ICT 2022: NY KZ 07:00-09:00 + Sweep -> Displacement + BOS/MSS -> BODY FVG -> retracement
        if not (sweep_ok and disp_ok and shift_ok and fvg_created):
            missing = [n for n, ok in (("sweep", sweep_ok), ("displacement", disp_ok), ("BOS/MSS", shift_ok), ("post-sweep FVG", bool(fvg_created))) if not ok]
            return {**base, "status": "PENDING", "reason": f"Model #1 ICT 2022 awaiting {', '.join(missing)}"}
        # User Decision 2: Master-skill BODY FVG enforcement (contract WICK must NOT silently override!)
        fvg_mode_used = fvg_created.get("boundary_mode") or disp_info.get("effective_fvg_boundary_mode")
        if fvg_mode_used != "BODY":
            return {
                **base, "status": "FAIL",
                "reason": f"Model #1 ICT 2022 mandates BODY FVG boundaries (got {fvg_mode_used!r}; contract WICK cannot override)",
            }
        # Strict NY 07:00-09:00 window (SKILL §07.B #1)! Note: 09:12/09:14 NY is OUTSIDE 07:00-09:00!
        trig_ts_cand = max(t for t in (shift_info.get("timestamp_ms"), disp_info.get("displacement_ts_ms")) if t is not None)
        allow_ext = bool(params.get("paper_allow_extended_ny_am", False))
        if not allow_ext:
            from .mode_store import lir_active
            allow_ext = lir_active()  # /lir: the clock is removed
        if not allow_ext:
            ch, cm = _ny_hm(int(trig_ts_cand))
            in_win = (7 <= ch < 9) or (ch == 9 and cm == 0)
            if not in_win:
                return {
                    **base, "status": "FAIL",
                    "reason": f"Model #1 ICT 2022 requires NY 07:00-09:00 window (confirmation at {ch:02d}:{cm:02d} NY is outside window)",
                }
            if quote_ts_ms is not None:
                qh, qm = _ny_hm(int(quote_ts_ms))
                if not ((7 <= qh < 9) or (qh == 9 and qm == 0)):
                    return {
                        **base, "status": "FAIL",
                        "reason": f"Model #1 ICT 2022 execution quote at {qh:02d}:{qm:02d} NY is outside NY 07:00-09:00 window",
                    }
        fg_lo, fg_hi = to_decimal(fvg_created["lower"]), to_decimal(fvg_created["upper"])
        if method == "FVG_CE_ENTRY" or params.get("entry_level") == "CE":
            ce = midpoint(fg_lo, fg_hi)
            tol = to_decimal(params.get("ce_tolerance", "0"))
            target_lo, target_hi = ce - tol, ce + tol
            anchor_desc = f"FVG BODY CE {fmt_price(ce, digits)}"
        else:
            target_lo, target_hi = fg_lo, fg_hi
            anchor_desc = f"FVG BODY [{fmt_price(fg_lo, digits)}, {fmt_price(fg_hi, digits)}]"
        trigger_verified = True
        trigger_ts_ms = trig_ts_cand

    elif model_id == 4:  # Turtle Soup: old H/L breach + close back inside + rapid departure (IMMEDIATE)
        if not (sweep_ok and disp_ok and shift_ok):
            missing = [n for n, ok in (("old H/L sweep+close-back", sweep_ok), ("rapid departure displacement", disp_ok), ("shift", shift_ok)) if not ok]
            return {**base, "status": "PENDING", "reason": f"Model #4 Turtle Soup awaiting {', '.join(missing)}"}
        target_lo, target_hi = auth_lo, auth_hi
        anchor_desc = f"Turtle Soup immediate close @ sweep={sweep_info.get('sweep_level')}"
        trigger_verified = True
        trigger_ts_ms = max(t for t in (sweep_ts, disp_info.get("displacement_ts_ms"), shift_info.get("timestamp_ms")) if t is not None)
        is_retracement_model = bool(em["retracement_required"])  # False by default -> immediate!

    elif model_id == 5:  # Turtle Soup Deferred + Rejection: breach -> departure -> retest -> wick inside, body outside
        if not sweep_ok:
            return {**base, "status": "PENDING", "reason": "Model #5 awaiting stop-hunt breach before retest"}
        pda_lo = to_decimal(contract["pda_context"]["pda_low"])
        pda_hi = to_decimal(contract["pda_context"]["pda_high"])
        departed = False
        rej_bar = None
        for b in tf_bars:
            if b.close_ms <= sweep_ts:
                continue
            if not departed:
                # Require genuine departure bar closing strictly outside/away from PDA first!
                if (side == "SHORT" and b.close < pda_lo) or (side == "LONG" and b.close > pda_hi):
                    departed = True
                continue
            if side == "SHORT":
                wick_in = b.high >= pda_lo and b.low <= pda_hi
                body_out = max(b.open, b.close) <= pda_lo
                ok_dir = b.close < b.open or b.upper_wick >= b.body
                if wick_in and b.close < pda_hi and body_out and ok_dir:
                    rej_bar = b
            else:
                wick_in = b.low <= pda_hi and b.high >= pda_lo
                body_out = min(b.open, b.close) >= pda_hi
                ok_dir = b.close > b.open or b.lower_wick >= b.body
                if wick_in and b.close > pda_lo and body_out and ok_dir:
                    rej_bar = b
        if not departed:
            return {
                **base, "status": "PENDING",
                "target_zone": {"low": fmt_price(pda_lo, digits), "high": fmt_price(pda_hi, digits)},
                "reason": "Model #5 Turtle Soup Deferred awaiting departure close away from PDA before retest",
            }
        if rej_bar is None:
            return {
                **base,
                "status": "PENDING",
                "target_zone": {"low": fmt_price(pda_lo, digits), "high": fmt_price(pda_hi, digits)},
                "reason": "Model #5 Turtle Soup Deferred awaiting post-departure retest bar (wick inside PDA, body outside)",
            }
        target_lo, target_hi = pda_lo, pda_hi
        anchor_desc = f"Deferred rejection bar {rej_bar.bar_id} @ PDA [{fmt_price(pda_lo, digits)}, {fmt_price(pda_hi, digits)}]"
        trigger_verified = True
        trigger_ts_ms = max(t for t in (rej_bar.close_ms, shift_info.get("timestamp_ms")) if t is not None)
        is_retracement_model = True

    elif model_id in (6, 7, 8):  # Silver Bullets: exact 1h NY window + prior BMS/MSS + BODY FVG formed inside window
        need_sbs = SILVER_BULLET_WINDOWS[model_id]
        from .mode_store import lir_active as _lir_clock_removed
        if _lir_clock_removed():
            active = list(session.active_silver_bullets) if session else []  # /lir: clock removed
        elif session is None or not any(w in session.active_silver_bullets for w in need_sbs):
            active = list(session.active_silver_bullets) if session else []
            return {
                **base,
                "status": "FAIL",
                "reason": f"Model #{model_id} ({spec.name}) requires active NY Silver Bullet window {list(need_sbs)} (active={active})",
            }
        if not (sweep_ok and disp_ok and shift_ok and fvg_created):
            return {
                **base,
                "status": "PENDING",
                "reason": f"Model #{model_id} ({spec.name}) awaiting prior BMS/MSS + displacement FVG inside window",
            }
        # User Decision 2: Silver Bullets #6/#7/#8 mandate BODY FVG boundaries!
        fvg_mode_used = fvg_created.get("boundary_mode") or disp_info.get("effective_fvg_boundary_mode")
        if fvg_mode_used != "BODY":
            return {
                **base, "status": "FAIL",
                "reason": f"Model #{model_id} ({spec.name}) mandates BODY FVG boundaries (got {fvg_mode_used!r}; contract WICK cannot override)",
            }
        # Verify the FVG was created inside the Silver Bullet window (strict NY clock check on created_at_ms!)
        from .market_feed import session_state as _ss
        fvg_sess = _ss(int(fvg_created["created_at_ms"]), ident["symbol"])
        from .mode_store import lir_active as _lir_clock_removed
        if not _lir_clock_removed() and not any(w in fvg_sess.active_silver_bullets for w in need_sbs):
            return {
                **base,
                "status": "PENDING",
                "reason": f"Model #{model_id} ({spec.name}): FVG {fvg_created['fvg_id']} formed outside {list(need_sbs)} window",
            }
        fg_lo, fg_hi = to_decimal(fvg_created["lower"]), to_decimal(fvg_created["upper"])
        if method == "FVG_CE_ENTRY" or params.get("entry_level") == "CE":
            ce = midpoint(fg_lo, fg_hi)
            tol = to_decimal(params.get("ce_tolerance", "0"))
            target_lo, target_hi = ce - tol, ce + tol
        else:
            target_lo, target_hi = fg_lo, fg_hi
        anchor_desc = f"{spec.name} BODY FVG {fvg_created['fvg_id']}"
        trigger_verified = True
        trigger_ts_ms = max(t for t in (int(fvg_created["created_at_ms"]), shift_info.get("timestamp_ms")) if t is not None)
        is_retracement_model = True

    elif model_id == 9:  # OTE: Fibo 0.618-0.790 (preferred deep 0.705-0.790), validated swing-to-swing anchor leg
        if not (sweep_ok and shift_ok):
            return {**base, "status": "PENDING", "reason": "Model #9 OTE awaiting sweep + BOS/MSS impulse leg"}
        leg_lo_raw = params.get("leg_low")
        leg_hi_raw = params.get("leg_high")
        if leg_lo_raw is None or leg_hi_raw is None:
            if not params.get("allow_dynamic_ote_anchor", False):
                return {
                    **base,
                    "status": "UNSUPPORTED",
                    "reason": "Model #9 OTE requires explicit leg_low & leg_high (or allow_dynamic_ote_anchor=true)",
                }
            # Require confirmed non-repainting swing pivots for dynamic anchor leg!
            pivs = confirmed_swings([b for b in tf_bars if b.close_ms >= sweep_ts], k=1)
            highs = [p for p in pivs if p.kind == "HIGH"]
            lows = [p for p in pivs if p.kind == "LOW"]
            if highs and lows:
                leg_lo = min(lows[-1].level, highs[-1].level)
                leg_hi = max(lows[-1].level, highs[-1].level)
            else:
                post_bars = [b for b in tf_bars if b.close_ms >= sweep_ts]
                if not post_bars:
                    return {**base, "status": "PENDING", "reason": "Model #9 OTE awaiting closed post-sweep impulse bars"}
                leg_lo = min(b.low for b in post_bars)
                leg_hi = max(b.high for b in post_bars)
        else:
            leg_lo, leg_hi = to_decimal(leg_lo_raw), to_decimal(leg_hi_raw)
        span = leg_hi - leg_lo
        if span <= 0:
            return {**base, "status": "FAIL", "reason": "Model #9 OTE anchor leg_high must exceed leg_low"}
        if side == "LONG":
            full_lo = leg_hi - Decimal("0.790") * span
            full_hi = leg_hi - Decimal("0.618") * span
            deep_lo = leg_hi - Decimal("0.790") * span
            deep_hi = leg_hi - Decimal("0.705") * span
        else:
            full_lo = leg_lo + Decimal("0.618") * span
            full_hi = leg_lo + Decimal("0.790") * span
            deep_lo = leg_lo + Decimal("0.705") * span
            deep_hi = leg_lo + Decimal("0.790") * span
        use_deep = bool(params.get("require_deep_ote", False))
        target_lo, target_hi = (deep_lo, deep_hi) if use_deep else (full_lo, full_hi)
        base["deep_ote_zone"] = {"low": fmt_price(deep_lo, digits), "high": fmt_price(deep_hi, digits)}
        base["fx_5pip_sl_rule_applicable"] = ident["symbol"].upper() in _FX_SYMBOLS
        if not base["fx_5pip_sl_rule_applicable"]:
            base["fx_5pip_conflict_note"] = f"SKILL #9 '5 pip beyond anchor' applies to FX only; {ident['symbol']} uses explicit structural SL."
        anchor_desc = f"OTE {'0.705-0.790' if use_deep else '0.618-0.790'} of leg [{fmt_price(leg_lo, digits)}, {fmt_price(leg_hi, digits)}]"
        trigger_verified = True
        trigger_ts_ms = shift_info.get("timestamp_ms")
        is_retracement_model = True

    elif model_id == 19:  # CISD: displacement-tied detect_cisd()!
        if not sweep_ok:
            return {**base, "status": "PENDING", "reason": "Model #19 CISD awaiting qualifying sweep before delivery shift"}
        cisd_tf = str(params.get("cisd_timeframe") or model_tf)
        cisd_bars = bars_by_tf.get(cisd_tf) or tf_bars
        disp_def = contract["collection_requirements"].get("displacement_definition")
        req_disp = bool(params.get("require_displacement_for_cisd", True) and disp_def)
        cisd_brk = detect_cisd(cisd_bars, side, after_ms=int(sweep_ts), disp_def=disp_def, require_displacement=req_disp)
        if cisd_brk is None:
            return {**base, "status": "PENDING", "reason": f"Model #19 CISD awaiting {cisd_tf} displacement-tied body close through opposing run open"}
        base["cisd_break"] = cisd_brk.to_dict(digits)
        if em["retracement_required"]:
            tol = to_decimal(params.get("cisd_tolerance", "0"))
            target_lo = cisd_brk.reference_swing_level - tol
            target_hi = cisd_brk.reference_swing_level + tol
            is_retracement_model = True
        else:
            target_lo, target_hi = auth_lo, auth_hi
            is_retracement_model = False
        anchor_desc = f"CISD open {fmt_price(cisd_brk.reference_swing_level, digits)} ({cisd_brk.reference_swing_id})"
        trigger_verified = True
        trigger_ts_ms = cisd_brk.confirmation_timestamp

    elif model_id == 20:  # Breaker Block: Failed OB + CISD Open anchor / breaker retest
        breaker_info = None
        if params.get("breaker_low") is not None and params.get("breaker_high") is not None:
            b_lo = to_decimal(params["breaker_low"])
            b_hi = to_decimal(params["breaker_high"])
            if b_lo >= b_hi:
                return {**base, "status": "FAIL", "reason": "Model #20 Breaker Block: breaker_low must be < breaker_high"}
            if not (sweep_ok and shift_ok):
                return {**base, "status": "PENDING", "reason": "Model #20 Breaker Block awaiting sweep + break confirmation"}
            breaker_info = {
                "side": "BULLISH_BREAKER" if side == "LONG" else "BEARISH_BREAKER",
                "lower": b_lo, "upper": b_hi,
                "cisd_open": to_decimal(params["cisd_open"]) if params.get("cisd_open") is not None else midpoint(b_lo, b_hi),
                "confirmation_ts_ms": shift_info.get("timestamp_ms"),
                "source": "CONTRACT_EXPLICIT",
            }
        else:
            if not sweep_ok:
                return {**base, "status": "PENDING", "reason": "Model #20 Breaker Block awaiting sweep before Failed-OB detection"}
            det = _detect_failed_ob_breaker(tf_bars, side, after_ms=ident["created_at_ms"])
            if det is None:
                return {**base, "status": "PENDING", "reason": "Model #20 Breaker Block: no confirmed Failed-OB pattern detected"}
            breaker_info = {**det, "source": "LIVE_DETECTED"}
        target_lo, target_hi = breaker_info["lower"], breaker_info["upper"]
        base["breaker_info"] = {
            "side": breaker_info["side"],
            "lower": fmt_price(target_lo, digits),
            "upper": fmt_price(target_hi, digits),
            "cisd_open": fmt_price(breaker_info["cisd_open"], digits),
            "source": breaker_info["source"],
        }
        anchor_desc = f"Breaker [{fmt_price(target_lo, digits)}, {fmt_price(target_hi, digits)}] CISD={fmt_price(breaker_info['cisd_open'], digits)}"
        trigger_verified = True
        trigger_ts_ms = breaker_info.get("confirmation_ts_ms") or shift_info.get("timestamp_ms")
        is_retracement_model = True

    elif model_id == 22:  # PO3: Real Accumulation -> Manipulation sweep -> Distribution displacement/MSS (IMMEDIATE)
        if not (sweep_ok and disp_ok and shift_ok):
            missing = [n for n, ok in (("manipulation sweep", sweep_ok), ("distribution displacement", disp_ok), ("distribution MSS", shift_ok)) if not ok]
            return {**base, "status": "PENDING", "reason": f"Model #22 PO3 awaiting {', '.join(missing)}"}
        acc = params.get("accumulation_range")
        if acc is not None:
            acc_lo, acc_hi = to_decimal(acc["low"]), to_decimal(acc["high"])
            if acc_lo >= acc_hi:
                return {**base, "status": "FAIL", "reason": "Model #22 PO3 accumulation_range low must be < high"}
            manip_ok = any(
                (b.low < acc_lo if side == "LONG" else b.high > acc_hi)
                for b in tf_bars if b.close_ms >= ident["created_at_ms"]
            )
            if not manip_ok:
                return {**base, "status": "PENDING", "reason": "Model #22 PO3 awaiting Manipulation sweep outside accumulation_range"}
        else:
            # Phase 5C: require genuine prior bounded Accumulation bars BEFORE the manipulation sweep!
            pre_bars = [b for b in tf_bars if b.close_ms < int(sweep_ts)]
            if len(pre_bars) < 3:
                return {**base, "status": "PENDING", "reason": "Model #22 PO3 requires >=3 closed accumulation bars before manipulation sweep"}
            acc_lo = min(b.low for b in pre_bars)
            acc_hi = max(b.high for b in pre_bars)
            sweep_broke_out = any(
                (b.low < acc_lo if side == "LONG" else b.high > acc_hi)
                for b in tf_bars if b.close_ms >= int(sweep_ts)
            )
            if not sweep_broke_out:
                return {**base, "status": "PENDING", "reason": "Model #22 PO3: manipulation sweep did not break outside prior accumulation range"}
            base["detected_accumulation_range"] = {"low": fmt_price(acc_lo, digits), "high": fmt_price(acc_hi, digits)}
        target_lo, target_hi = auth_lo, auth_hi
        anchor_desc = "PO3 Distribution leg immediate on confirmed displacement/MSS"
        trigger_verified = True
        trigger_ts_ms = max(t for t in (sweep_ts, disp_info.get("displacement_ts_ms"), shift_info.get("timestamp_ms")) if t is not None)
        is_retracement_model = bool(em["retracement_required"])

    # Compute exact valid entry range = target_zone ∩ authorized_execution_boundaries
    valid_pair = _intersect_zones(target_lo, target_hi, auth_lo, auth_hi)
    target_dict = {"low": fmt_price(target_lo, digits), "high": fmt_price(target_hi, digits)}
    if valid_pair is None:
        return {
            **base,
            "status": "FAIL",
            "execution_anchor": anchor_desc,
            "model_trigger_verified": trigger_verified,
            "model_trigger_ts_ms": trigger_ts_ms,
            "target_zone": target_dict,
            "reason": (
                f"Model #{model_id} target zone [{target_dict['low']}, {target_dict['high']}] does not overlap "
                f"authorized_execution_boundaries [{fmt_price(auth_lo, digits)}, {fmt_price(auth_hi, digits)}]"
            ),
        }
    v_lo, v_hi = valid_pair
    valid_dict = {"low": fmt_price(v_lo, digits), "high": fmt_price(v_hi, digits)}

    # Chronology guard: NEVER retroactively authorize using a tick older than technical confirmation!
    eff_conf_ts = max(t for t in (confirmation_ts_ms, trigger_ts_ms) if t is not None) if (confirmation_ts_ms or trigger_ts_ms) else None
    if quote_ts_ms is not None and eff_conf_ts is not None and quote_ts_ms < eff_conf_ts:
        return {
            **base,
            "status": "PENDING",
            "execution_anchor": anchor_desc,
            "model_trigger_verified": trigger_verified,
            "model_trigger_ts_ms": trigger_ts_ms,
            "target_zone": target_dict,
            "valid_entry_range": valid_dict,
            "reason": f"Quote ts {quote_ts_ms} predates technical confirmation {eff_conf_ts} (no retroactive tick fill)",
        }

    # Boundary check (authorized execution boundaries)
    if not (auth_lo <= executable_price <= auth_hi):
        ran_away = (executable_price > auth_hi) if side == "LONG" else (executable_price < auth_lo)
        return {
            **base,
            "status": "FAIL" if ran_away else "PENDING",
            "missed_entry": bool(ran_away and missed_cfg.get("boundary_exit_is_missed", False)),
            "execution_anchor": anchor_desc,
            "model_trigger_verified": trigger_verified,
            "model_trigger_ts_ms": trigger_ts_ms,
            "target_zone": target_dict,
            "valid_entry_range": valid_dict,
            "reason": (
                f"Executable price {fmt_price(executable_price, digits)} outside authorized range "
                f"[{fmt_price(auth_lo, digits)}, {fmt_price(auth_hi, digits)}]"
            ),
        }

    # Retracement vs immediate check
    if is_retracement_model and not (v_lo <= executable_price <= v_hi):
        return {
            **base,
            "status": "PENDING",
            "execution_anchor": anchor_desc,
            "model_trigger_verified": trigger_verified,
            "model_trigger_ts_ms": trigger_ts_ms,
            "target_zone": target_dict,
            "valid_entry_range": valid_dict,
            "reason": (
                f"Model #{model_id} ({spec.name}) CONFIRMED, awaiting retracement tick inside "
                f"[{valid_dict['low']}, {valid_dict['high']}] (live {fmt_price(executable_price, digits)})"
            ),
        }

    return {
        **base,
        "status": "PASS",
        "execution_price_valid": True,
        "execution_anchor": anchor_desc,
        "model_trigger_verified": True,
        "model_trigger_ts_ms": trigger_ts_ms,
        "target_zone": target_dict,
        "valid_entry_range": valid_dict,
        "reason": f"Model #{model_id} ({spec.name}) triggered & executable @ {fmt_price(executable_price, digits)}",
    }


def list_model_registry() -> list[dict]:
    return [
        {
            "model_id": m.model_id,
            "name": m.name,
            "support_status": m.support_status,
            "default_method": m.default_method,
            "execution_timing": m.execution_timing,
            "required_context": list(m.required_context),
            "chronological_events": list(m.chronological_events),
            "confirmation_trigger": m.confirmation_trigger,
            "execution_anchor": m.execution_anchor,
            "price_calculation": m.price_calculation,
            "invalidation_rule": m.invalidation_rule,
            "expiration_rule": m.expiration_rule,
            "notes": m.notes,
        }
        for m in ENTRY_MODEL_REGISTRY.values()
    ]
