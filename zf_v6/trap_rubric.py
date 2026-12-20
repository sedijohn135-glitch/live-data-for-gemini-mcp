"""Proposed 9-Component Dynamic Trap Score Rubric (C10).

STATUS: PROPOSED_UNAPPROVED_FOR_PRODUCTION
skill/master-v6/SKILL.md cites Trap Score 7-9/9 (and 5-6/9 fallback / ENGINEERING),
but does NOT define the exact 9 scoring criteria.

Per user requirement (C10):
- Never invent an approved production formula silently.
- Provide a precise, auditable, non-double-counted 9-component proposal for PAPER testing.
- Production (`live`) authorization remains BLOCKED on C10 until explicitly approved by the operator.
"""
from dataclasses import dataclass

RUBRIC_STATUS = "PROPOSED_UNAPPROVED_FOR_PROD"
RUBRIC_VERSION = "trap_9_proposed_v0.1"


@dataclass(frozen=True)
class TrapComponent:
    index: int
    key: str
    title: str
    evidence_definition: str
    timing: str
    reset_rule: str
    directional_rule: str
    anti_double_count_note: str


TRAP_COMPONENTS: tuple[TrapComponent, ...] = (
    TrapComponent(
        1, "liquidity_pool_defined", "Target Liquidity Pool Defined",
        "Explicit BSL (SHORT) or SSL (LONG) pool level(s) defined in contract and uninvalidated.",
        "At registration (immutable snapshot) & live validity check.",
        "Resets to 0 if objective hits or invalidation breaches.",
        "BSL above price for SHORT; SSL below price for LONG.",
        "Does NOT score the sweep itself (that is Component 3).",
    ),
    TrapComponent(
        2, "trap_location_engaged", "Trap Location Engaged",
        "At least one finalized bar interacts with contract trap_location [low, high].",
        "Post-registration finalized bar.",
        "Resets to 0 on setup invalidation or expiration.",
        "Price enters trap zone from setup-appropriate approach side.",
        "Engagement only — never counts as sweep or rejection.",
    ),
    TrapComponent(
        3, "sweep_executed", "Liquidity Sweep Executed",
        "Finalized bar wick breaches required BSL/SSL level (high > BSL for SHORT, low < SSL for LONG).",
        "Post-registration finalized bar >= trap engagement.",
        "Resets if invalidated or opposing objective hit.",
        "BSL breach for SHORT; SSL breach for LONG.",
        "Strictly penetration only; close-back rejection is Component 4.",
    ),
    TrapComponent(
        4, "rejection_close_back", "Rejection Close Back Inside",
        "Sweep bar closes back inside swept level (SHORT: close < BSL; LONG: close > SSL).",
        "On sweep bar close.",
        "Invalidated if subsequent bar closes beyond structural invalidation_level.",
        "Close back into prior range rejecting breakout.",
        "Distinct from Shadow Delta wick/body ratio (Component 5).",
    ),
    TrapComponent(
        5, "shadow_delta_3x", "Directional Shadow Delta >= 3x Body",
        "Directional rejection wick >= 3x candle body (doji handled explicitly via epsilon + wick share).",
        "On sweep/rejection bar close (explicit TF).",
        "Resets if no valid rejection bar exists for the active sweep.",
        "Upper wick for SHORT; lower wick for LONG.",
        "Measures wick dominance only; never authorizes trade alone (Iron Rule #16).",
    ),
    TrapComponent(
        6, "displacement_post_sweep", "Post-Sweep Displacement + FVG",
        "1-3 finalized bars after sweep meeting explicit ATR multiple, body ratio, and leaving same-direction FVG.",
        "Strictly after sweep bar close.",
        "Resets if displaced bar is tagged as Type 6 lure candle.",
        "Bearish displacement/FVG for SHORT; bullish for LONG.",
        "Excludes lure bars (Component 8) and does not count MSS break (Component 7).",
    ),
    TrapComponent(
        7, "structure_shift_post_sweep", "Post-Sweep Structure Shift (MSS/CHoCH)",
        "Body-close break beyond confirmed non-repainting approach swing on explicit MSS TF operator.",
        "Strictly after sweep bar close.",
        "Invalidated if tagged MANIPULATION_ARTIFACT or Type 4 CHoCH Trap.",
        "Bearish break for SHORT; bullish break for LONG.",
        "Counted once even if both M1 and M5 break (no multi-TF double counting).",
    ),
    TrapComponent(
        8, "no_active_trap_disqualifier", "No Active Type 4 / Type 6 Trap Disqualifier",
        "Zero active Type 4 CHoCH trap (break wrong side of opposing FVG CE) and no unshifted Type 6 lure.",
        "Live on each finalized bar close.",
        "Clears automatically only once opposing FVG inverts / shift confirms.",
        "Directional against setup opposing FVG CE / lure candle.",
        "Pure integrity check; adds 1 only when neither disqualifier is active.",
    ),
    TrapComponent(
        9, "kill_zone_timing_valid", "Kill Zone & Non-Lunch Timing",
        "Active DST-aware NY Kill Zone allowed by contract and outside 12:00-13:00 NY Lunch deadzone.",
        "At current evaluation event timestamp.",
        "Dynamically drops to 0 outside Kill Zone or during NY Lunch.",
        "Symmetric across LONG and SHORT.",
        "Timing gate only; never substitutes for sweep/displacement/MSS.",
    ),
)


def compute_proposed_trap_score(
    *,
    pool_defined: bool,
    location_engaged: bool,
    sweep_executed: bool,
    rejection_close_back: bool,
    shadow_delta_ok: bool,
    displacement_ok: bool,
    shift_ok: bool,
    no_disqualifier: bool | None,
    kill_zone_ok: bool,
    data_sufficient: bool = True,
    initial_reported_score: int | None = None,
    original_gemini_trap_phase: str | None = None,
    live_trap_phase: str | None = None,
    component_evidence: dict[str, str] | None = None,
    component_reset_evidence: dict[str, str] | None = None,
) -> dict:
    """Compute the proposed 9-component Trap Score (0..9) without double counting.

    Always tags `rubric_status = PROPOSED_UNAPPROVED_FOR_PROD`.
    Missing evidence (`no_disqualifier=None` or `data_sufficient=False`) NEVER scores 1!
    Separates Gemini's original snapshot score/phase from live computed score/phase.
    """
    no_disq_pass = bool(data_sufficient and no_disqualifier is True)
    flags = {
        "liquidity_pool_defined": bool(pool_defined),
        "trap_location_engaged": bool(location_engaged),
        "sweep_executed": bool(sweep_executed),
        "rejection_close_back": bool(rejection_close_back),
        "shadow_delta_3x": bool(shadow_delta_ok),
        "displacement_post_sweep": bool(displacement_ok),
        "structure_shift_post_sweep": bool(shift_ok),
        "no_active_trap_disqualifier": no_disq_pass,
        "kill_zone_timing_valid": bool(kill_zone_ok),
    }
    score = sum(1 for v in flags.values() if v)
    ev = component_evidence or {}
    rst = component_reset_evidence or {}
    return {
        "rubric_version": RUBRIC_VERSION,
        "rubric_status": RUBRIC_STATUS,
        "score": score,
        "score_excluding_kz": sum(1 for k, v in flags.items() if k != "kill_zone_timing_valid" and v),
        "max_score": 9,
        "meets_7_of_9": score >= 7,
        "data_sufficient": bool(data_sufficient),
        "original_gemini_trap_score": initial_reported_score,
        "original_gemini_trap_phase": original_gemini_trap_phase,
        "live_trap_score": score,
        "live_trap_phase": live_trap_phase,
        "live_trap_rubric_version": RUBRIC_VERSION,
        "initial_reported_score": initial_reported_score,
        "equivalence_to_gemini_original_established": False,
        "components": flags,
        "component_evidence": ev,
        "component_reset_evidence": rst,
        "definitions": [
            {
                "index": c.index,
                "key": c.key,
                "title": c.title,
                "passed": flags[c.key],
                "evidence": ev.get(c.key),
                "reset_evidence": rst.get(c.key),
                "timing": c.timing,
                "reset_rule": c.reset_rule,
                "directional_rule": c.directional_rule,
                "anti_double_count_note": c.anti_double_count_note,
            }
            for c in TRAP_COMPONENTS
        ],
    }
