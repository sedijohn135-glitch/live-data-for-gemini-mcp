"""Phase 10: Module 06 Single Real Institutional Zone (PDA) validation engine.

Validates strictly ONE real institutional zone per scenario:
- DOL alignment
- Origin / rank (1..4)
- Untouched / unconsumed status (tracks finalized bar touches; touch alone NEVER authorizes entry)
- Breaker precedence check (when breaker_precedence_conditions specify an active opposing breaker)
- Delivery path & contract `pda_validity_conditions` AST
Requests NEEDS_REANALYSIS if the PDA becomes invalid/consumed before trigger.
"""
from .conditions import FAIL, PASS, PENDING, UNKNOWN, evaluate_condition
from .decimal_utils import to_decimal
from .market_feed import Bar


def evaluate_pda(contract: dict, bars_by_tf: dict[str, list[Bar]], *, ilos_status: str,
                 opposing_fvg_status: str, extra_facts: dict | None = None) -> dict:
    """Validate the single primary PDA zone strictly against contract & observable bars."""
    pda = contract["pda_context"]
    ident = contract["identity"]
    lo = to_decimal(pda["pda_low"])
    hi = to_decimal(pda["pda_high"])
    tf = str(pda["pda_anchor"].get("timeframe", "M15"))
    bars = bars_by_tf.get(tf) or bars_by_tf.get("M15") or bars_by_tf.get("M5") or []

    # Track touches strictly after setup creation
    touches = 0
    first_touch_ms: int | None = None
    last_touch_ms: int | None = None
    for b in bars:
        if b.close_ms < ident["created_at_ms"]:
            continue
        if b.high >= lo and b.low <= hi:
            touches += 1
            if first_touch_ms is None:
                first_touch_ms = b.close_ms
            last_touch_ms = b.close_ms

    max_touches = int(pda.get("pda_anchor", {}).get("max_valid_touches", 2))
    zone_consumed = touches > max_touches

    # Breaker precedence check
    bp = pda["breaker_precedence_conditions"]
    breaker_blocked = False
    breaker_detail = "no conflicting higher-precedence breaker"
    if bp.get("required_clear", False):
        opp_breaker = bp.get("opposing_breaker_active")
        if opp_breaker is True:
            breaker_blocked = True
            breaker_detail = "blocked by higher-precedence opposing breaker block"
        elif opp_breaker is None:
            breaker_blocked = True
            breaker_detail = "breaker precedence status unknown (fail-closed)"

    facts = {
        "pda_dol_aligned": {"value": ilos_status == PASS, "timestamp_ms": last_touch_ms},
        "pda_touched": {"value": touches > 0, "timestamp_ms": first_touch_ms},
        "pda_untouched_prior": {"value": touches <= 1, "timestamp_ms": first_touch_ms},
        "pda_not_consumed": {"value": not zone_consumed, "timestamp_ms": last_touch_ms},
        "pda_rank": {"value": pda["pda_rank"], "timestamp_ms": last_touch_ms},
        "opposing_fvg_clear": {"value": opposing_fvg_status in ("PASS", "NOT_APPLICABLE"), "timestamp_ms": last_touch_ms},
        "breaker_precedence_ok": {"value": not breaker_blocked, "timestamp_ms": last_touch_ms},
    }
    if extra_facts:
        facts.update(extra_facts)

    ast_res = evaluate_condition(pda["pda_validity_conditions"], facts)

    if zone_consumed:
        status = FAIL
        needs_reanalysis = True
        reason = f"PDA zone consumed ({touches} touches > max {max_touches}); request Gemini reanalysis"
    elif breaker_blocked:
        status = FAIL
        needs_reanalysis = True
        reason = breaker_detail
    elif ilos_status in (PENDING, UNKNOWN):
        # Transient ILOS state (awaiting objective collection / HTF facts, or facts still
        # missing/unresolved): stay pending. Never escalate to NEEDS_REANALYSIS and never
        # count as confirmed DOL alignment.
        status = PENDING
        needs_reanalysis = False
        reason = "PDA/DOL alignment awaiting ILOS objective resolution"
    elif ilos_status != PASS:
        status = FAIL
        needs_reanalysis = True
        reason = "PDA misaligned with locked ILOS DOL objective"
    elif not ast_res.is_pass():
        status = ast_res.status
        needs_reanalysis = (ast_res.status == FAIL)
        reason = f"PDA validity condition {ast_res.status}: {ast_res.detail}"
    else:
        status = PASS
        needs_reanalysis = False
        reason = f"{pda['pda_type']} (Rank {pda['pda_rank']}) valid"

    return {
        "status": status,
        "pda_type": pda["pda_type"],
        "pda_rank": pda["pda_rank"],
        "zone_low": pda["pda_low"],
        "zone_high": pda["pda_high"],
        "touches": touches,
        "zone_touched": touches > 0,
        "zone_consumed": zone_consumed,
        "first_touch_ms": first_touch_ms,
        "needs_reanalysis": needs_reanalysis,
        "reason": reason,
        "ast_result": ast_res.to_dict(),
    }
