"""MASTER_V6_STANDARD_DISPLACEMENT_V1 — the single source of truth for the standard
executor displacement measurement parameters (Task 22C).

Architecture (operator decision):
  * Gemini supplies the real zones, SL/TP, model and setup-specific rules.
  * Standard executor MEASUREMENT parameters are defined ONCE here, in a versioned profile.
  * `get_v6_contract_schema` exposes this profile; Gemini copies the values UNCHANGED into
    every applicable executable contract.
  * Gemini must NOT call market-data tools to invent or optimize ATR thresholds per setup.
  * The persisted contract remains complete and explicit — nothing is auto-filled.
  * Unified performs all future closed-candle measurements from real LTF candles.
  * Sweep, displacement, FVG and MSS remain PENDING at registration.
  * No gate is removed or weakened.

What this profile IS and IS NOT:
  * It is an EXPLICIT INITIAL OPERATIONAL PROFILE. It is NOT a claim that these exact numbers
    were present in the original MASTER V6 skill, and NOT a claim that they are statistically
    optimal. It exists so every executable contract carries the same declared measurement
    parameters instead of per-analysis invented ones.

Measurement semantics (preserved existing evaluator — NOT reinterpreted):
  The Unified evaluator (`zf_v6.structure.check_displacement_candle`, consumed by
  `zf_v6.collection._check_displacement`) measures displacement-candle FORCE as

      closed candle RANGE >= min_atr_multiple x ATR(atr_period)      (range-based, NOT body-only)
      AND real-body / candle range >= min_body_ratio
      AND the required directional FVG is left (when require_fvg is true)

  `range` is `high - low` of the closed candle and `atr_period` is a mean True Range over the
  `atr_period` closed bars strictly BEFORE the candle (no look-ahead). 1.0 ATR therefore means
  the candle RANGE reaches 1.0 x ATR(14) — it is deliberately NOT reinterpreted as requiring
  the real body alone to exceed ATR. This module documents that existing, equivalent evaluator
  instead of replacing it; the evaluator code path is unchanged by Task 22C.

`min_fvg_size`:
  defined as ONE VERIFIED BROKER MINIMUM TICK for the contract symbol. For the currently
  supported XAUUSD/BTCUSD feed the verified minimum tick is "0.01" (broker digits = 2). It is
  NEVER hardcoded blindly for other symbols: `verified_min_fvg_size()` only returns a value for
  a symbol whose broker tick is verified here or supplied via a real `SymbolSpec`, and otherwise
  fails closed with an explicit error instead of guessing "0.01".

No hidden fallback:
  Nothing in this module is ever applied automatically during validation, registration or
  evaluation. `zf_v6.collection._displacement_config_error` still REQUIRES every displacement
  parameter to be explicitly present in the submitted contract, so a contract that omits them
  is still rejected exactly as before.
"""

from __future__ import annotations

from decimal import Decimal

from .decimal_utils import SymbolSpec, default_symbol_spec, to_decimal
from .models import BODY_REQUIRED_MODEL_IDS

# --- Profile identity (versioned; referenced by schema export, docs and contracts) ---------
STANDARD_DISPLACEMENT_PROFILE_ID = "MASTER_V6_STANDARD_DISPLACEMENT_V1"
STANDARD_DISPLACEMENT_PROFILE_VERSION = "1"
STANDARD_DISPLACEMENT_PROFILE_STATUS = "EXPLICIT_INITIAL_OPERATIONAL_PROFILE"

# --- The standard executor measurement parameters -----------------------------------------
STANDARD_ATR_PERIOD = 14
STANDARD_MIN_ATR_MULTIPLE = "1.0"
STANDARD_MIN_BODY_RATIO = "0.60"
STANDARD_MIN_FVG_SIZE_RULE = "ONE_VERIFIED_BROKER_MINIMUM_TICK"

# Verified minimum broker tick for the currently supported feed (XAUUSD/BTCUSD, broker
# digits = 2 -> tick_size = 10^-2 = "0.01"). Verified against this repository's own symbol-spec
# code path (`default_symbol_spec` / `SymbolSpec.from_digits`, ctrader symbol-spec population)
# by `verify_supported_feed_ticks()`; asserted in test_standard_displacement_profile.py.
VERIFIED_MIN_TICK_BY_SYMBOL: dict[str, str] = {
    "XAUUSD": "0.01",
    "BTCUSD": "0.01",
}

# Models whose FVG boundary is model-mandated BODY (existing User Decision 2 constant — reused
# here, never redefined): Model #1 (ICT 2022) is one of them.
BODY_BOUNDARY_MODEL_IDS = BODY_REQUIRED_MODEL_IDS

# The exact force measurement this profile declares (documentation of the real evaluator).
FORCE_MEASUREMENT_RULE = (
    "closed displacement-candle RANGE >= min_atr_multiple x ATR(atr_period), "
    "with real-body / candle range >= min_body_ratio, plus the required directional FVG"
)

OPERATOR_INSTRUCTIONS = (
    "Copy this standard profile's values UNCHANGED into collection_requirements."
    "displacement_definition of every applicable executable contract. Do NOT call market-data "
    "tools to compute, tune or optimize ATR thresholds per setup. Supply only the real zones, "
    "SL/TP, model and setup-specific rules yourself. The server never auto-fills these values: "
    "a contract that omits them is rejected with the exact missing field path."
)


def _norm(symbol: str) -> str:
    return str(symbol).strip().upper().replace("/", "")


def verified_min_fvg_size(symbol: str, spec: SymbolSpec | None = None) -> str:
    """ONE verified broker minimum tick for `symbol`, as an exact decimal string.

    - Symbols verified here (currently the supported XAUUSD/BTCUSD feed) return their verified
      minimum tick ("0.01"), cross-checked against `spec.tick_size` when a real spec is given.
    - Any other symbol is NEVER assigned the XAUUSD/BTCUSD constant: it is derived from the
      supplied broker `SymbolSpec` (its own tick_size), and without such a spec this fails
      closed with an explicit error instead of guessing.
    """
    sym = _norm(symbol)
    if spec is not None:
        spec_tick = to_decimal(spec.tick_size)
        if spec_tick <= 0:
            raise ValueError(f"{sym}: supplied broker SymbolSpec has non-positive tick_size")
        if sym in VERIFIED_MIN_TICK_BY_SYMBOL:
            verified = Decimal(VERIFIED_MIN_TICK_BY_SYMBOL[sym])
            if spec_tick != verified:
                raise ValueError(
                    f"{sym}: broker tick_size {spec_tick} does not match the verified minimum tick "
                    f"{verified} of {STANDARD_DISPLACEMENT_PROFILE_ID}; verify the feed before use"
                )
        return str(spec_tick.normalize() if spec_tick == spec_tick.normalize() else spec_tick)
    if sym in VERIFIED_MIN_TICK_BY_SYMBOL:
        return VERIFIED_MIN_TICK_BY_SYMBOL[sym]
    raise ValueError(
        f"{sym}: no verified minimum broker tick in {STANDARD_DISPLACEMENT_PROFILE_ID}; pass the "
        "symbol's verified broker SymbolSpec so min_fvg_size is derived from its real tick_size "
        "(the XAUUSD/BTCUSD value \"0.01\" is never applied blindly to other symbols)"
    )


def standard_fvg_boundary_mode(primary_entry_model: int, fvg_boundary_mode: str | None = None) -> str:
    """Model-specific C07 FVG boundary mode for the standard profile.

    Models #1/#6/#7/#8 (incl. ICT 2022 = model #1) mandate BODY; a "WICK" request for them is
    refused (the evaluator blocks it anyway). Every other model must state "WICK" or "BODY"
    explicitly — this profile never guesses one.
    """
    if not isinstance(primary_entry_model, int) or isinstance(primary_entry_model, bool):
        raise ValueError("primary_entry_model must be an integer model id")
    requested = str(fvg_boundary_mode).strip().upper() if fvg_boundary_mode is not None else None
    if requested is not None and requested not in ("WICK", "BODY"):
        raise ValueError("fvg_boundary_mode must be 'WICK' or 'BODY'")
    if primary_entry_model in BODY_BOUNDARY_MODEL_IDS:
        if requested == "WICK":
            raise ValueError(
                f"model #{primary_entry_model} mandates BODY FVG boundaries; "
                "a 'WICK' standard profile value is not allowed"
            )
        return "BODY"
    if requested is None:
        raise ValueError(
            f"model #{primary_entry_model} is not BODY-mandated: the contract must state "
            "fvg_boundary_mode explicitly ('WICK' or 'BODY', conflict C07)"
        )
    return requested


def standard_displacement_definition(
    symbol: str,
    *,
    primary_entry_model: int,
    fvg_boundary_mode: str | None = None,
    spec: SymbolSpec | None = None,
) -> dict:
    """The complete `collection_requirements.displacement_definition` object to copy unchanged.

    Returns a plain dict of explicit values (no hidden defaults, no server-side injection).
    """
    return {
        "atr_period": STANDARD_ATR_PERIOD,
        "min_atr_multiple": STANDARD_MIN_ATR_MULTIPLE,
        "min_body_ratio": STANDARD_MIN_BODY_RATIO,
        "require_fvg": True,
        "min_fvg_size": verified_min_fvg_size(symbol, spec),
        "fvg_boundary_mode": standard_fvg_boundary_mode(primary_entry_model, fvg_boundary_mode),
    }


def verify_supported_feed_ticks() -> dict:
    """Evidence that "0.01" is the correct verified minimum tick for the supported feed.

    Recomputes each supported symbol's minimum tick through this repository's OWN symbol-spec
    code path (no network, no hardcoded assertion of the answer) and reports the comparison.
    """
    evidence: dict[str, dict] = {}
    for sym, declared in VERIFIED_MIN_TICK_BY_SYMBOL.items():
        spec = default_symbol_spec(sym, 2)  # supported feed: broker digits = 2
        digits_derived = Decimal("1").scaleb(-spec.digits)
        from_digits = SymbolSpec.from_digits(sym, spec.digits, tick_size=None).tick_size
        derived = to_decimal(spec.tick_size)
        evidence[sym] = {
            "declared_verified_min_tick": declared,
            "broker_digits": spec.digits,
            "default_symbol_spec_tick_size": str(derived),
            "tick_from_broker_digits": str(digits_derived),
            "tick_from_from_digits": str(to_decimal(from_digits)),
            "matches": bool(derived == Decimal(declared)
                            and digits_derived == Decimal(declared)
                            and to_decimal(from_digits) == Decimal(declared)),
        }
    return {
        "profile_id": STANDARD_DISPLACEMENT_PROFILE_ID,
        "supported_feed": "XAUUSD/BTCUSD, broker digits=2",
        "all_verified": all(v["matches"] for v in evidence.values()),
        "by_symbol": evidence,
    }


def standard_displacement_profile_report() -> dict:
    """Machine-readable exposure of the profile for `get_v6_contract_schema`.

    Purely informational/expository: it never mutates validation, registration or evaluation.
    """
    return {
        "profile_id": STANDARD_DISPLACEMENT_PROFILE_ID,
        "profile_version": STANDARD_DISPLACEMENT_PROFILE_VERSION,
        "status": STANDARD_DISPLACEMENT_PROFILE_STATUS,
        "provenance": (
            "Explicit initial operational profile for the Unified v6.1 executor. It is NOT a "
            "claim that these exact values existed in the original MASTER V6 skill, and NOT a "
            "claim of statistical optimality."
        ),
        "displacement_definition": {
            "atr_period": STANDARD_ATR_PERIOD,
            "min_atr_multiple": STANDARD_MIN_ATR_MULTIPLE,
            "min_body_ratio": STANDARD_MIN_BODY_RATIO,
            "require_fvg": True,
            "min_fvg_size_rule": STANDARD_MIN_FVG_SIZE_RULE,
            "min_fvg_size_verified_by_symbol": dict(VERIFIED_MIN_TICK_BY_SYMBOL),
            "fvg_boundary_mode": "MODEL_SPECIFIC",
        },
        "fvg_boundary_mode_by_model": {
            "body_required_model_ids": list(BODY_BOUNDARY_MODEL_IDS),
            "body_required_note": (
                "Models #1/#6/#7/#8 (Model #1 = ICT 2022) mandate BODY; every other model must "
                "state 'WICK' or 'BODY' explicitly (C07)."
            ),
        },
        "force_measurement": {
            "rule": FORCE_MEASUREMENT_RULE,
            "range_based_not_body_only": True,
            "atr_definition": (
                "Mean True Range over the atr_period closed bars strictly BEFORE the candidate "
                "candle (no look-ahead)."
            ),
            "evaluator": (
                "zf_v6.structure.check_displacement_candle used by zf_v6.collection._check_displacement "
                "(existing evaluator, preserved unchanged by this profile)."
            ),
        },
        "registration_semantics": {
            "sweep": "PENDING at registration",
            "displacement": "PENDING at registration",
            "fvg": "PENDING at registration",
            "mss": "PENDING at registration",
            "note": (
                "Registration never claims these occurred, never sets setup_valid / "
                "confirmation_complete / execution_valid, and never fabricates an ENTER NOW. "
                "Unified performs every later measurement from real closed LTF candles."
            ),
        },
        "contract_completeness": {
            "auto_fill": False,
            "registration_requirement": (
                "collection_requirements.displacement_definition must be present "
                "(error: 'collection_requirements.displacement_definition: missing required field')"
            ),
            "evaluation_requirement": (
                "Every quantitative key must carry an explicit value; a contract that omits one "
                "fails CLOSED at collection evaluation with "
                "'C05_DISPLACEMENT_DEFINITION: explicit parameters required: ...' "
                "(no hidden fallback, never silently defaulted)."
            ),
            "note": (
                "The server never injects this profile into a submitted contract: the persisted "
                "contract stays complete and explicit. Existing explicitly-supplied values remain "
                "accepted unchanged - the profile is the standard to copy, not a new gate."
            ),
        },
        "market_data_calls_required": False,
        "instructions": OPERATOR_INSTRUCTIONS,
    }
