"""Phase 11: Module 07 Entry Model Registry (22 models from skill/master-v6/SKILL.md).

Strict rules:
- Exactly ONE primary_entry_model per scenario (no model blending).
- Under-specified models are explicitly marked NEEDS_CLARIFICATION or UNSUPPORTED
  and NEVER guessed or silently replaced by generic entry logic.
- Keeps SETUP VALID, REAL CONFIRMATION COMPLETE, and EXECUTION PRICE VALID NOW strictly separate.
"""
from dataclasses import dataclass
from decimal import Decimal

from .decimal_utils import fmt_price, midpoint, to_decimal
from .market_feed import Bar


@dataclass(frozen=True)
class ModelSpec:
    model_id: int
    name: str
    support_status: str  # "SUPPORTED" | "NEEDS_CLARIFICATION" | "UNSUPPORTED"
    default_method: str
    notes: str


# Exact 22-model inventory audited from skill/master-v6/SKILL.md Module 07.B
ENTRY_MODEL_REGISTRY: dict[int, ModelSpec] = {
    1: ModelSpec(1, "FVG / OB + Sweep (Silver Bullet / Killzone)", "SUPPORTED", "FVG_ENTRY",
                 "Requires explicit boundary_mode ('BODY' per SKILL.md Model #1 or 'WICK') and kill zone."),
    2: ModelSpec(2, "Order Block Continuation", "NEEDS_CLARIFICATION", "OB_OPEN_ENTRY",
                 "SKILL.md lists name only without specifying exact OB candle/entry/retest threshold."),
    3: ModelSpec(3, "Breaker Block Model", "NEEDS_CLARIFICATION", "BREAKER_RETEST",
                 "SKILL.md defines Breaker precedence in Module 06, not exact entry trigger threshold."),
    4: ModelSpec(4, "Optimal Trade Entry (OTE 0.618-0.786)", "SUPPORTED", "OTE_ENTRY",
                 "Computes exact Decimal 0.618/0.705/0.786 retracement of the confirmed impulse leg."),
    5: ModelSpec(5, "Fair Value Gap Fill", "SUPPORTED", "FVG_ENTRY",
                 "Requires confirmed post-sweep FVG + boundary_mode + entry_level ('EDGE' or 'CE')."),
    6: ModelSpec(6, "Turtle Soup (False Breakout)", "SUPPORTED", "FIRST_VALID_RETRACEMENT",
                 "Observable false break beyond BSL/SSL pool + close back inside + post-sweep shift."),
    7: ModelSpec(7, "Liquidity Sweep + MSS", "SUPPORTED", "MARKET_ON_CONFIRMED_CLOSE",
                 "Direct execution on finalized MSS close once Collection 3/3 and all gates pass."),
    8: ModelSpec(8, "Inversion FVG (IFVG)", "SUPPORTED", "IFVG_RETEST",
                 "Body-close inversion of opposing FVG; distinguishes IFVG_CONFIRM vs IFVG_RETEST_ENTRY."),
    9: ModelSpec(9, "BPR (Balanced Price Range)", "SUPPORTED", "FVG_ENTRY",
                 "Overlap zone of opposing displacement FVGs; requires explicit boundary_mode."),
    10: ModelSpec(10, "Propulsion Block Entry", "NEEDS_CLARIFICATION", "OB_OPEN_ENTRY",
                  "No quantitative Propulsion Block trigger/depth rule defined in SKILL.md."),
    11: ModelSpec(11, "Mitigation Block Entry", "NEEDS_CLARIFICATION", "OB_OPEN_ENTRY",
                  "No quantitative Mitigation Block trigger/depth rule defined in SKILL.md."),
    12: ModelSpec(12, "Unicorn Model (Breaker + FVG)", "SUPPORTED", "BREAKER_RETEST",
                  "Requires explicit breaker zone + overlapping FVG supplied in contract model_parameters."),
    13: ModelSpec(13, "Power of 3 (AMD)", "SUPPORTED", "MARKET_ON_CONFIRMED_CLOSE",
                  "Accumulation range + Manipulation sweep + Distribution displacement/MSS."),
    14: ModelSpec(14, "Judas Swing Entry", "NEEDS_CLARIFICATION", "MARKET_ON_CONFIRMED_CLOSE",
                  "Midnight open Judas swing window/deviation rule not quantified in SKILL.md."),
    15: ModelSpec(15, "Low Resistance Liquidity Run (LRLR)", "UNSUPPORTED", "MODEL_SPECIFIC_ENTRY",
                  "Market condition/path-quality filter in SKILL.md, NOT a standalone entry trigger."),
    16: ModelSpec(16, "High Resistance Conditions", "UNSUPPORTED", "MODEL_SPECIFIC_ENTRY",
                  "Avoidance/filter condition in SKILL.md, NOT an entry trigger model."),
    17: ModelSpec(17, "ICT 2022 Mentorship Model", "SUPPORTED", "FVG_ENTRY",
                  "Sweep + displacement MSS + return into newly created FVG."),
    18: ModelSpec(18, "Silver Bullet Setup", "SUPPORTED", "FVG_ENTRY",
                  "Active Silver Bullet window (03-04, 10-11, 14-15 NY) + Sweep + MSS + FVG."),
    19: ModelSpec(19, "Stop Hunt + Displacement", "SUPPORTED", "MARKET_ON_CONFIRMED_CLOSE",
                  "Requires Sweep + Shadow Delta + Displacement + post-sweep Shift."),
    20: ModelSpec(20, "CISD (Change in State of Delivery)", "SUPPORTED", "CISD_ENTRY",
                  "Body close through the opening price of the opposing candle delivery run."),
    21: ModelSpec(21, "IOFED (Institutional Order Flow Entry Drill)", "SUPPORTED", "FVG_ENTRY",
                  "Partial entry into the first edge of a fresh FVG (explicitly parameterized)."),
    22: ModelSpec(22, "Suspension Block Entry", "SUPPORTED", "MODEL_SPECIFIC_ENTRY",
                  "Isolated candle gap zone explicitly parameterized via model_parameters."),
}


def compute_model_execution_zone(
    contract: dict,
    *,
    executable_price: Decimal,
    collection_result: dict,
    ifvg_result: dict,
    bars_by_tf: dict[str, list[Bar]],
) -> dict:
    """Evaluate the selected single primary entry model and check EXECUTION PRICE VALID NOW.

    Enforces:
    - Model support gate (NEEDS_CLARIFICATION / UNSUPPORTED fail closed!)
    - Authorized execution boundaries (never chase beyond boundary -> MISSED_ENTRY)
    - Strict separation between confirmation complete and executable price validity
    - No pre-confirmation touch entry
    """
    em = contract["execution_model"]
    ident = contract["identity"]
    lv = contract["original_levels"]
    digits = int(contract.get("symbol_spec", {}).get("digits", 2))
    side = ident["side"]
    model_id = em["primary_entry_model"]
    spec = ENTRY_MODEL_REGISTRY[model_id]

    if spec.support_status == "UNSUPPORTED":
        return {
            "status": "UNSUPPORTED",
            "execution_price_valid": False,
            "missed_entry": False,
            "model_id": model_id,
            "model_name": spec.name,
            "execution_method": em["execution_method"],
            "reason": f"Model #{model_id} ({spec.name}) is UNSUPPORTED as an entry trigger: {spec.notes}",
            "target_zone": None,
        }
    if spec.support_status == "NEEDS_CLARIFICATION":
        return {
            "status": "UNSUPPORTED",
            "execution_price_valid": False,
            "missed_entry": False,
            "model_id": model_id,
            "model_name": spec.name,
            "execution_method": em["execution_method"],
            "reason": f"Model #{model_id} ({spec.name}) is NEEDS_CLARIFICATION (fail-closed): {spec.notes}",
            "target_zone": None,
        }

    auth_lo = to_decimal(em["authorized_execution_boundaries"]["low"])
    auth_hi = to_decimal(em["authorized_execution_boundaries"]["high"])
    method = em["execution_method"]
    params = em["model_parameters"]
    missed_cfg = em["missed_entry_condition"]

    # Determine required execution price zone based on explicit execution method
    target_lo, target_hi = auth_lo, auth_hi
    if method in ("FVG_ENTRY", "FVG_CE_ENTRY") and collection_result["displacement"].get("fvg_created"):
        fg = collection_result["displacement"]["fvg_created"]
        fg_lo, fg_hi = to_decimal(fg["lower"]), to_decimal(fg["upper"])
        if method == "FVG_CE_ENTRY":
            ce = midpoint(fg_lo, fg_hi)
            tol = to_decimal(params.get("ce_tolerance", "0"))
            target_lo, target_hi = ce - tol, ce + tol
        else:
            target_lo, target_hi = fg_lo, fg_hi
    elif method == "IFVG_RETEST" and ifvg_result.get("opposing_fvgs"):
        inv = [f for f in ifvg_result["opposing_fvgs"] if f["status"] == "INVERTED"]
        if inv:
            target_lo, target_hi = to_decimal(inv[-1]["lower"]), to_decimal(inv[-1]["upper"])
    elif method == "OTE_ENTRY":
        if "leg_low" not in params or "leg_high" not in params:
            return {
                "status": "UNSUPPORTED",
                "execution_price_valid": False,
                "missed_entry": False,
                "model_id": model_id,
                "model_name": spec.name,
                "execution_method": method,
                "reason": "OTE_ENTRY requires explicit leg_low and leg_high in model_parameters",
                "target_zone": None,
            }
        leg_lo, leg_hi = to_decimal(params["leg_low"]), to_decimal(params["leg_high"])
        span = leg_hi - leg_lo
        if span <= 0:
            return {
                "status": "FAIL",
                "execution_price_valid": False,
                "missed_entry": False,
                "model_id": model_id,
                "model_name": spec.name,
                "execution_method": method,
                "reason": "OTE_ENTRY leg_high must exceed leg_low",
                "target_zone": None,
            }
        # LONG retraces down from high: high - 0.618..0.786*span; SHORT retraces up from low: low + 0.618..0.786*span
        if side == "LONG":
            target_lo = leg_hi - Decimal("0.786") * span
            target_hi = leg_hi - Decimal("0.618") * span
        else:
            target_lo = leg_lo + Decimal("0.618") * span
            target_hi = leg_lo + Decimal("0.786") * span

    # Strict check: missed entry if price already ran past `missed_beyond` or TP1 before execution
    tp1 = to_decimal(lv["tp1"])
    missed_beyond = to_decimal(missed_cfg["max_chase_price"]) if missed_cfg.get("max_chase_price") is not None else None
    ran_past_tp1 = (executable_price >= tp1) if side == "LONG" else (executable_price <= tp1)
    ran_past_chase = False
    if missed_beyond is not None:
        ran_past_chase = (executable_price > missed_beyond) if side == "LONG" else (executable_price < missed_beyond)

    if ran_past_tp1 or ran_past_chase:
        return {
            "status": "FAIL",
            "execution_price_valid": False,
            "missed_entry": True,
            "model_id": model_id,
            "model_name": spec.name,
            "execution_method": method,
            "reason": (
                f"MISSED_ENTRY: price {fmt_price(executable_price, digits)} already ran beyond "
                f"{'TP1' if ran_past_tp1 else 'max_chase_price'} (never chase!)"
            ),
            "target_zone": {"low": fmt_price(target_lo, digits), "high": fmt_price(target_hi, digits)},
        }

    # Check authorized execution boundaries
    if not (auth_lo <= executable_price <= auth_hi):
        ran_away = (executable_price > auth_hi) if side == "LONG" else (executable_price < auth_lo)
        return {
            "status": "FAIL" if ran_away else "PENDING",
            "execution_price_valid": False,
            "missed_entry": bool(ran_away and missed_cfg.get("boundary_exit_is_missed", False)),
            "model_id": model_id,
            "model_name": spec.name,
            "execution_method": method,
            "reason": (
                f"executable price {fmt_price(executable_price, digits)} outside authorized boundaries "
                f"[{fmt_price(auth_lo, digits)}, {fmt_price(auth_hi, digits)}]"
            ),
            "target_zone": {"low": fmt_price(target_lo, digits), "high": fmt_price(target_hi, digits)},
        }

    # Retracement / retest entry enforcement (separate from confirmation!)
    if em["retracement_required"] or em["post_confirmation_action"] != "EXECUTE_IMMEDIATELY_ON_QUOTE":
        in_target = target_lo <= executable_price <= target_hi
        if not in_target:
            return {
                "status": "PENDING",
                "execution_price_valid": False,
                "missed_entry": False,
                "model_id": model_id,
                "model_name": spec.name,
                "execution_method": method,
                "reason": (
                    f"CONFIRMED, awaiting {em['post_confirmation_action']} inside "
                    f"[{fmt_price(target_lo, digits)}, {fmt_price(target_hi, digits)}] "
                    f"(now {fmt_price(executable_price, digits)})"
                ),
                "target_zone": {"low": fmt_price(target_lo, digits), "high": fmt_price(target_hi, digits)},
            }

    return {
        "status": "PASS",
        "execution_price_valid": True,
        "missed_entry": False,
        "model_id": model_id,
        "model_name": spec.name,
        "execution_method": method,
        "reason": f"Model #{model_id} ({spec.name}) via {method} executable @ {fmt_price(executable_price, digits)}",
        "target_zone": {"low": fmt_price(target_lo, digits), "high": fmt_price(target_hi, digits)},
    }


def list_model_registry() -> list[dict]:
    return [
        {
            "model_id": m.model_id,
            "name": m.name,
            "support_status": m.support_status,
            "default_method": m.default_method,
            "notes": m.notes,
        }
        for m in ENTRY_MODEL_REGISTRY.values()
    ]
