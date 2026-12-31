"""Phase 3: Versioned structured execution contract for watch_v6.

Every field required by Phase 3 is strictly validated:
- IDENTITY
- ORIGINAL LEVELS (all tick-aligned Decimal strings/numbers)
- ILOS CONTEXT
- TRAP CONTEXT
- COLLECTION REQUIREMENTS
- PDA CONTEXT
- EXECUTION MODEL (strictly ONE primary_entry_model 1..22; NO blending)
- FINAL GATES
- Structured logical conditions (ALL_OF, ANY_OF, SEQUENCE, IF_THEN, NOT)
- Optional explicit `conflict_resolutions` (empty by default -> conflicting paths stay fail-closed)

Human-readable scenario names and free text are NEVER parsed as execution logic.
Legacy payloads without a validated execution contract are explicitly tagged `legacy_v0`
and can NEVER generate REAL CONFIRMATION — ENTER NOW.
"""
import json
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from . import CONTRACT_VERSION, DEPRECATED_CONTRACT_VERSIONS, LEGACY_CONTRACT_VERSION, STRATEGY_VERSION
from .conditions import validate_condition
from .fact_registry import FACT_CATALOG, SLOT_KEYS
from .conflicts import STRATEGY_CONFLICTS
from .decimal_utils import SymbolSpec, fmt_price, validate_tick_price
from .models import ENTRY_MODEL_REGISTRY
from .standard_profile import (
    BODY_BOUNDARY_MODEL_IDS,
    STANDARD_ATR_PERIOD,
    STANDARD_DISPLACEMENT_PROFILE_ID,
    STANDARD_MIN_ATR_MULTIPLE,
    STANDARD_MIN_BODY_RATIO,
    STANDARD_MIN_FVG_SIZE_RULE,
    VERIFIED_MIN_TICK_BY_SYMBOL,
    standard_displacement_profile_report,
)

REQUIRED_SECTIONS = (
    "identity",
    "original_levels",
    "ilos_context",
    "trap_context",
    "collection_requirements",
    "pda_context",
    "execution_model",
    "final_gates",
)

EXECUTION_METHODS = (
    "MARKET_ON_CONFIRMED_CLOSE",
    "FIRST_VALID_RETRACEMENT",
    "FVG_ENTRY",
    "FVG_CE_ENTRY",
    "IFVG_RETEST",
    "OB_OPEN_ENTRY",
    "OB_MEAN_THRESHOLD_ENTRY",
    "CISD_ENTRY",
    "BREAKER_RETEST",
    "OTE_ENTRY",
    "MODEL_SPECIFIC_ENTRY",
)

TRAP_TYPES = (
    "TYPE_1_EQH_BREAKOUT_TRAP",
    "TYPE_2_EQL_BREAKDOWN_TRAP",
    "TYPE_3_FALSE_BOS_TRAP",
    "TYPE_4_CHOCH_CONFIRMATION_TRAP",
    "TYPE_5_RANGE_HL_EARLY_SELLERS_TRAP",
    "TYPE_6_DISPLACEMENT_AS_LURE_TRAP",
    "TYPE_0_UNCLASSIFIED",
)

TRAP_PHASES = ("ENGINEERING", "ACTIVE", "COMPLETE")
OBJECTIVE_LOCK_STATUSES = ("LOCKED", "UNLOCKED")
BIAS_VALUES = ("BULLISH", "BEARISH", "NEUTRAL", "UNCLEAR", "UNKNOWN")
INVAL_OPS = ("ANY_OF", "ALL_OF", "M5_ONLY", "M15_ONLY", "UNRESOLVED")
MSS_OPS = ("ANY_OF", "ALL_OF", "UNRESOLVED")
VALID_TFS = ("M1", "M5", "M15", "M30", "H1", "H4", "D1", "W1")
PDA_TYPES = (
    "BREAKER_BLOCK", "MITIGATION_BLOCK", "LIQUIDITY_VOID", "FVG", "ORDER_BLOCK",
    "REJECTION_BLOCK", "IFVG", "IOFED", "PROPULSION_BLOCK", "OLD_HIGH", "OLD_LOW",
    "BPR", "SUSPENSION_BLOCK", "RECLAIMED_FVG", "INVERSION_BREAKER_BLOCK", "KILL_CANDLE",
)
POST_CONFIRM_ACTIONS = (
    "EXECUTE_IMMEDIATELY_ON_QUOTE",
    "WAIT_FOR_RETRACEMENT_TOUCH",
    "WAIT_FOR_FVG_TOUCH",
    "WAIT_FOR_IFVG_RETEST",
    "WAIT_FOR_PDA_TOUCH",
)
KILL_ZONE_ENUM = (
    "LONDON_OPEN_KZ", "NY_PRE_MARKET_KZ", "NY_PRE_OPEN_KZ", "NY_RTH_OPEN_KZ",
    "NY_AM_KZ", "PM_SESSION_KZ", "LONDON_SB", "AM_SB", "PM_SB", "ANY_NON_LUNCH",
)


def parse_iso_tz_ms(value: Any, field_name: str) -> int:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name}: must be an ISO-8601 timestamp string with UTC offset")
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError as exc:
        raise ValueError(f"{field_name}: invalid ISO-8601 timestamp {value!r}") from exc
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{field_name}: must include explicit UTC offset (e.g. -05:00 or Z)")
    return int(dt.timestamp() * 1000)


def _req(obj: dict, key: str, path: str):
    if key not in obj:
        raise ValueError(f"{path}.{key}: missing required field")
    return obj[key]


def _req_dict(obj: dict, key: str, path: str) -> dict:
    val = _req(obj, key, path)
    if not isinstance(val, dict):
        raise ValueError(f"{path}.{key}: must be an object")
    return val


def _req_list(obj: dict, key: str, path: str, allow_empty: bool = True) -> list:
    val = _req(obj, key, path)
    if not isinstance(val, list):
        raise ValueError(f"{path}.{key}: must be a list")
    if not allow_empty and not val:
        raise ValueError(f"{path}.{key}: must not be empty")
    return val


def _req_bool(obj: dict, key: str, path: str) -> bool:
    val = _req(obj, key, path)
    if not isinstance(val, bool):
        raise ValueError(f"{path}.{key}: must be a boolean")
    return val


def _req_enum(obj: dict, key: str, allowed: tuple, path: str) -> str:
    val = _req(obj, key, path)
    if not isinstance(val, str) or val not in allowed:
        raise ValueError(f"{path}.{key}: {val!r} not in {allowed}")
    return val


def _opt_condition(obj: dict, key: str, path: str) -> dict | None:
    val = obj.get(key)
    if val is None:
        return None
    validate_condition(val, f"{path}.{key}", slot=key)
    return val


def _req_condition(obj: dict, key: str, path: str) -> dict:
    val = _req(obj, key, path)
    validate_condition(val, f"{path}.{key}", slot=key)
    return val


def _opt_price(obj: dict, key: str, spec: SymbolSpec, path: str) -> str | None:
    val = obj.get(key)
    if val is None or val == "" or val == 0 or val == "0":
        return None
    d = validate_tick_price(val, spec, f"{path}.{key}", require_positive=True)
    return fmt_price(d, spec.digits)


def _req_price(obj: dict, key: str, spec: SymbolSpec, path: str) -> tuple[Decimal, str]:
    d = validate_tick_price(_req(obj, key, path), spec, f"{path}.{key}", require_positive=True)
    return d, fmt_price(d, spec.digits)


def parse_and_validate_contract(execution_json: str | dict, spec: SymbolSpec) -> dict:
    """Strictly parse and validate a versioned MULTISNIPER07 v6.0 execution contract.

    Returns a normalized JSON-serializable dict with all prices validated & formatted to
    broker tick precision. Raises ValueError on ANY missing, invalid, ambiguous, or unsafe field.
    """
    if isinstance(execution_json, str):
        try:
            raw = json.loads(execution_json)
        except json.JSONDecodeError as exc:
            raise ValueError(f"execution_json is not valid JSON: {exc}") from exc
    elif isinstance(execution_json, dict):
        raw = execution_json
    else:
        raise ValueError("execution_json must be a JSON string or dict")

    if not isinstance(raw, dict):
        raise ValueError("execution_json root must be a JSON object")

    for section in REQUIRED_SECTIONS:
        if section not in raw or not isinstance(raw[section], dict):
            raise ValueError(f"Missing or invalid required section: {section}")

    # --- 1. IDENTITY ---
    ident = raw["identity"]
    setup_id = str(_req(ident, "setup_id", "identity")).strip()
    if not setup_id or len(setup_id) > 120:
        raise ValueError("identity.setup_id: must be non-empty string <= 120 chars")
    setup_version = _req(ident, "setup_version", "identity")
    if isinstance(setup_version, bool) or not isinstance(setup_version, int) or setup_version < 1:
        raise ValueError("identity.setup_version: must be integer >= 1")
    strategy_version = _req(ident, "strategy_version", "identity")
    if strategy_version != STRATEGY_VERSION:
        raise ValueError(f"identity.strategy_version must be {STRATEGY_VERSION!r}, got {strategy_version!r}")
    contract_version = str(ident.get("contract_version", ""))
    if contract_version in DEPRECATED_CONTRACT_VERSIONS:
        raise ValueError(
            f"identity.contract_version {contract_version!r} is DEPRECATED and incompatible: "
            "v6.0 used misnumbered model IDs. Remap to canonical SKILL.md §07.B IDs and submit contract_version='6.1'."
        )
    if not contract_version:
        raise ValueError(
            f"identity.contract_version is required (must be {CONTRACT_VERSION!r} with canonical SKILL.md §07.B model IDs)."
        )
    if contract_version != CONTRACT_VERSION:
        raise ValueError(f"identity.contract_version must be {CONTRACT_VERSION!r}, got {contract_version!r}")
    symbol = str(_req(ident, "symbol", "identity")).strip().upper().replace("/", "")
    if symbol != spec.symbol:
        raise ValueError(f"identity.symbol {symbol!r} does not match broker symbol {spec.symbol!r}")
    side = _req_enum(ident, "side", ("LONG", "SHORT"), "identity")
    prio = _req(ident, "scenario_priority", "identity")
    if isinstance(prio, bool) or not isinstance(prio, int) or prio < 1:
        raise ValueError("identity.scenario_priority: must be integer >= 1")
    created_ms = parse_iso_tz_ms(_req(ident, "created_at", "identity"), "identity.created_at")
    valid_until_raw = _req(ident, "valid_until", "identity")
    valid_until_ms = None if valid_until_raw is None else parse_iso_tz_ms(valid_until_raw, "identity.valid_until")
    if valid_until_ms is not None and valid_until_ms <= created_ms:
        raise ValueError("identity.valid_until must be strictly after identity.created_at")
    scenario_status = ident.get("scenario_status", "WATCH")
    if scenario_status not in ("WATCH", "NO_TRADE_CONDITIONAL", "ZERO_FLOAT"):
        raise ValueError(f"identity.scenario_status invalid: {scenario_status!r}")
    orig_conviction = ident.get("original_conviction", "C")
    if orig_conviction not in ("A", "B", "C"):
        raise ValueError(f"identity.original_conviction invalid: {orig_conviction!r}")
    failed_orig = ident.get("failed_original_gates", [])
    if not isinstance(failed_orig, list) or not all(isinstance(x, str) for x in failed_orig):
        raise ValueError("identity.failed_original_gates must be a list of gate key strings")

    # --- 2. ORIGINAL LEVELS ---
    lv = raw["original_levels"]
    s = 1 if side == "LONG" else -1
    zl, zl_s = _req_price(lv, "real_zone_low", spec, "original_levels")
    zh, zh_s = _req_price(lv, "real_zone_high", spec, "original_levels")
    if zl >= zh:
        raise ValueError("original_levels: real_zone_low must be strictly < real_zone_high")
    pe, pe_s = _req_price(lv, "projected_entry", spec, "original_levels")
    sl, sl_s = _req_price(lv, "structural_sl", spec, "original_levels")
    tp1, tp1_s = _req_price(lv, "tp1", spec, "original_levels")
    tp2_s = _opt_price(lv, "tp2", spec, "original_levels")
    tp3_s = _opt_price(lv, "tp3", spec, "original_levels")
    inv, inv_s = _req_price(lv, "invalidation_level", spec, "original_levels")
    inv_tfs = _req_list(lv, "invalidation_timeframes", "original_levels", allow_empty=False)
    for tf in inv_tfs:
        if tf not in VALID_TFS:
            raise ValueError(f"original_levels.invalidation_timeframes: invalid TF {tf!r}")
    inv_op = _req_enum(lv, "invalidation_operator", INVAL_OPS, "original_levels")

    chain = [sl, pe, tp1]
    if tp2_s is not None:
        chain.append(Decimal(tp2_s))
    if tp3_s is not None:
        chain.append(Decimal(tp3_s))
    if any((b - a) * s <= 0 for a, b in zip(chain, chain[1:])):
        raise ValueError(
            f"original_levels: {side} requires "
            + ("SL < projected_entry < TP1 < TP2 < TP3" if s > 0 else "SL > projected_entry > TP1 > TP2 > TP3")
        )
    if not (sl < zl if s > 0 else sl > zh):
        raise ValueError("original_levels: structural_sl must be beyond the real zone")
    if (pe - inv) * s <= 0:
        raise ValueError("original_levels: invalidation_level must be on the SL side of projected_entry")

    # --- 3. ILOS CONTEXT ---
    ilos = raw["ilos_context"]
    prim_obj = _req_dict(ilos, "primary_liquidity_objective", "ilos_context")
    prim_level = validate_tick_price(_req(prim_obj, "level", "ilos_context.primary_liquidity_objective"),
                                     spec, "ilos_context.primary_liquidity_objective.level")
    _req_enum(prim_obj, "side", ("BSL", "SSL"), "ilos_context.primary_liquidity_objective")
    sec_obj = ilos.get("secondary_liquidity_objective")
    sec_norm = None
    if sec_obj is not None:
        if not isinstance(sec_obj, dict):
            raise ValueError("ilos_context.secondary_liquidity_objective must be object or null")
        sec_lvl = validate_tick_price(_req(sec_obj, "level", "ilos_context.secondary_liquidity_objective"),
                                      spec, "ilos_context.secondary_liquidity_objective.level")
        _req_enum(sec_obj, "side", ("BSL", "SSL"), "ilos_context.secondary_liquidity_objective")
        sec_norm = {**sec_obj, "level": fmt_price(sec_lvl, spec.digits)}
    dol_obj = _req_dict(ilos, "current_dol", "ilos_context")
    dol_lvl = validate_tick_price(_req(dol_obj, "level", "ilos_context.current_dol"),
                                  spec, "ilos_context.current_dol.level")
    _req_enum(dol_obj, "side", ("BSL", "SSL"), "ilos_context.current_dol")
    lock_status = _req_enum(ilos, "objective_lock_status", OBJECTIVE_LOCK_STATUSES, "ilos_context")
    thesis_dir = _req_enum(ilos, "thesis_direction", ("LONG", "SHORT"), "ilos_context")
    d1_bias = _req_enum(ilos, "d1_bias", BIAS_VALUES, "ilos_context")
    h4_bias = _req_enum(ilos, "h4_bias", BIAS_VALUES, "ilos_context")
    h1_bias = _req_enum(ilos, "h1_bias", BIAS_VALUES, "ilos_context")
    rel_htf = _req_condition(ilos, "relevant_htf_conditions", "ilos_context")
    thesis_inv = _req_condition(ilos, "thesis_invalidation_conditions", "ilos_context")
    # Optional explicit Scenario B / transition support (original locked objective vs scenario objective)
    orig_prim_obj = ilos.get("original_primary_objective")
    orig_prim_norm = None
    if orig_prim_obj is not None:
        if not isinstance(orig_prim_obj, dict):
            raise ValueError("ilos_context.original_primary_objective must be object or null")
        op_lvl = validate_tick_price(_req(orig_prim_obj, "level", "ilos_context.original_primary_objective"),
                                     spec, "ilos_context.original_primary_objective.level")
        _req_enum(orig_prim_obj, "side", ("BSL", "SSL"), "ilos_context.original_primary_objective")
        orig_prim_norm = {**orig_prim_obj, "level": fmt_price(op_lvl, spec.digits)}
    scen_obj = ilos.get("scenario_objective")
    scen_norm = None
    if scen_obj is not None:
        if not isinstance(scen_obj, dict):
            raise ValueError("ilos_context.scenario_objective must be object or null")
        so_lvl = validate_tick_price(_req(scen_obj, "level", "ilos_context.scenario_objective"),
                                     spec, "ilos_context.scenario_objective.level")
        _req_enum(scen_obj, "side", ("BSL", "SSL"), "ilos_context.scenario_objective")
        scen_norm = {**scen_obj, "level": fmt_price(so_lvl, spec.digits)}
    obj_col_req = ilos.get("objective_collection_required")
    obj_col_norm = None
    if obj_col_req is not None:
        if not isinstance(obj_col_req, dict):
            raise ValueError("ilos_context.objective_collection_required must be object or null")
        oc_lvl = validate_tick_price(_req(obj_col_req, "level", "ilos_context.objective_collection_required"),
                                     spec, "ilos_context.objective_collection_required.level")
        _req_enum(obj_col_req, "side", ("BSL", "SSL"), "ilos_context.objective_collection_required")
        obj_col_norm = {**obj_col_req, "level": fmt_price(oc_lvl, spec.digits)}
    obj_transition_cond = _opt_condition(ilos, "objective_transition_conditions", "ilos_context")

    # --- 4. TRAP CONTEXT ---
    trap = raw["trap_context"]
    trap_type = _req_enum(trap, "trap_type", TRAP_TYPES, "trap_context")
    trap_sec = trap.get("trap_secondary_type")
    if trap_sec is not None and trap_sec not in TRAP_TYPES:
        raise ValueError(f"trap_context.trap_secondary_type invalid: {trap_sec!r}")
    trap_loc = _req_dict(trap, "trap_location", "trap_context")
    t_lo = validate_tick_price(_req(trap_loc, "low", "trap_context.trap_location"), spec, "trap_context.trap_location.low")
    t_hi = validate_tick_price(_req(trap_loc, "high", "trap_context.trap_location"), spec, "trap_context.trap_location.high")
    if t_lo > t_hi:
        raise ValueError("trap_context.trap_location: low must be <= high")
    trap_phase = _req_enum(trap, "trap_phase", TRAP_PHASES, "trap_context")
    trap_score = trap.get("trap_score")
    if trap_score is not None and (isinstance(trap_score, bool) or not isinstance(trap_score, int) or not 0 <= trap_score <= 9):
        raise ValueError("trap_context.trap_score must be integer 0..9 or null")
    req_trap_comp = _req_condition(trap, "required_trap_completion", "trap_context")
    req_liq_events = _req_list(trap, "required_liquidity_events", "trap_context", allow_empty=False)
    for idx, ev in enumerate(req_liq_events):
        if not isinstance(ev, dict):
            raise ValueError(f"trap_context.required_liquidity_events[{idx}] must be an object")
        _req_enum(ev, "side", ("BSL", "SSL"), f"trap_context.required_liquidity_events[{idx}]")
        lvl_d = validate_tick_price(_req(ev, "level", f"trap_context.required_liquidity_events[{idx}]"),
                                    spec, f"trap_context.required_liquidity_events[{idx}].level")
        ev = {**ev, "level": fmt_price(lvl_d, spec.digits)}
        req_liq_events[idx] = ev

    # --- 5. COLLECTION REQUIREMENTS ---
    col = raw["collection_requirements"]
    sweep_levels_raw = _req_list(col, "required_sweep_levels", "collection_requirements", allow_empty=False)
    sweep_levels = [fmt_price(validate_tick_price(x, spec, f"collection_requirements.required_sweep_levels[{i}]"),
                              spec.digits) for i, x in enumerate(sweep_levels_raw)]
    sweep_side = _req_enum(col, "sweep_side", ("BSL", "SSL"), "collection_requirements")
    expected_sweep_side = "BSL" if side == "SHORT" else "SSL"
    if sweep_side != expected_sweep_side:
        raise ValueError(f"collection_requirements.sweep_side for {side} must be {expected_sweep_side}, got {sweep_side}")
    sweep_seq = _req_list(col, "sweep_sequence", "collection_requirements", allow_empty=False)
    if not all(isinstance(x, str) and x for x in sweep_seq):
        raise ValueError("collection_requirements.sweep_sequence must be non-empty list of event identifiers")
    sweep_tf = _req_enum(col, "sweep_timeframe", VALID_TFS, "collection_requirements")
    rej_def = _req_dict(col, "rejection_definition", "collection_requirements")
    sd_req = _req_dict(col, "shadow_delta_requirement", "collection_requirements")
    disp_def = _req_dict(col, "displacement_definition", "collection_requirements")
    disp_tf = _req_enum(col, "displacement_timeframe", VALID_TFS, "collection_requirements")
    disp_win = _req_list(col, "displacement_candle_window", "collection_requirements", allow_empty=False)
    if len(disp_win) != 2 or not all(isinstance(x, int) and not isinstance(x, bool) for x in disp_win) \
            or disp_win[0] < 1 or disp_win[1] > 3 or disp_win[0] > disp_win[1]:
        raise ValueError("collection_requirements.displacement_candle_window must be [min, max] within [1, 3]")
    shift_def = _req_dict(col, "structure_shift_definition", "collection_requirements")
    mss_ref_rule = _req_dict(col, "mss_reference_rule", "collection_requirements")
    mss_tfs = _req_list(col, "mss_timeframes", "collection_requirements", allow_empty=False)
    for tf in mss_tfs:
        if tf not in VALID_TFS:
            raise ValueError(f"collection_requirements.mss_timeframes invalid TF: {tf!r}")
    mss_op = _req_enum(col, "mss_timeframe_operator", MSS_OPS, "collection_requirements")

    # --- 6. PDA CONTEXT ---
    pda = raw["pda_context"]
    pda_type = _req_enum(pda, "pda_type", PDA_TYPES, "pda_context")
    pda_lo, pda_lo_s = _req_price(pda, "pda_low", spec, "pda_context")
    pda_hi, pda_hi_s = _req_price(pda, "pda_high", spec, "pda_context")
    if pda_lo >= pda_hi:
        raise ValueError("pda_context: pda_low must be strictly < pda_high")
    # Cross-check real_zone_low/high vs pda_low/high (prevents silent disagreement!)
    nested_authorized = bool(pda.get("nested_subzone_authorized", False))
    nested_reason = str(pda.get("nested_subzone_reason", "")).strip()
    if pda_lo != zl or pda_hi != zh:
        is_nested = (zl <= pda_lo and pda_hi <= zh)
        if not is_nested:
            raise ValueError(
                f"pda_context [{pda_lo_s}, {pda_hi_s}] disagrees with original_levels real_zone "
                f"[{zl_s}, {zh_s}] (outside real zone bounds)"
            )
        if not nested_authorized or not nested_reason:
            raise ValueError(
                f"pda_context [{pda_lo_s}, {pda_hi_s}] differs from real_zone [{zl_s}, {zh_s}]: "
                "nested PDA subzones require nested_subzone_authorized=true and non-empty nested_subzone_reason"
            )
    pda_rank = _req(pda, "pda_rank", "pda_context")
    if isinstance(pda_rank, bool) or pda_rank not in (1, 2, 3, 4):
        raise ValueError("pda_context.pda_rank must be 1, 2, 3, or 4")
    pda_anchor = _req_dict(pda, "pda_anchor", "pda_context")
    if "level" in pda_anchor and pda_anchor["level"] is not None:
        a_lvl = validate_tick_price(pda_anchor["level"], spec, "pda_context.pda_anchor.level")
        pda_anchor = {**pda_anchor, "level": fmt_price(a_lvl, spec.digits)}
    pda_validity = _req_condition(pda, "pda_validity_conditions", "pda_context")
    breaker_rules = _req_dict(pda, "breaker_precedence_conditions", "pda_context")
    opp_fvg_rules = _req_dict(pda, "opposing_fvg_rules", "pda_context")
    existing_fvgs = _req_list(pda, "existing_opposing_fvgs", "pda_context", allow_empty=True)
    norm_existing_fvgs = []
    for idx, fg in enumerate(existing_fvgs):
        if not isinstance(fg, dict):
            raise ValueError(f"pda_context.existing_opposing_fvgs[{idx}] must be an object")
        flo = validate_tick_price(_req(fg, "lower", f"pda_context.existing_opposing_fvgs[{idx}]"),
                                  spec, f"pda_context.existing_opposing_fvgs[{idx}].lower")
        fhi = validate_tick_price(_req(fg, "upper", f"pda_context.existing_opposing_fvgs[{idx}]"),
                                  spec, f"pda_context.existing_opposing_fvgs[{idx}].upper")
        if flo >= fhi:
            raise ValueError(f"pda_context.existing_opposing_fvgs[{idx}]: lower must be < upper")
        norm_existing_fvgs.append({**fg, "lower": fmt_price(flo, spec.digits), "upper": fmt_price(fhi, spec.digits)})
    dyn_opp_fvg = _req_bool(pda, "dynamic_opposing_fvg_detection", "pda_context")
    ifvg_rules = _req_dict(pda, "ifvg_confirmation_rules", "pda_context")

    # --- 7. EXECUTION MODEL ---
    em = raw["execution_model"]
    prim_model = _req(em, "primary_entry_model", "execution_model")
    if isinstance(prim_model, (list, tuple, dict)) or isinstance(prim_model, bool) \
            or not isinstance(prim_model, int) or not 1 <= prim_model <= 22:
        raise ValueError(
            "execution_model.primary_entry_model: must be EXACTLY ONE integer model ID 1..22 (no blending)"
        )
    model_params = _req_dict(em, "model_parameters", "execution_model")
    exec_method = _req_enum(em, "execution_method", EXECUTION_METHODS, "execution_model")
    entry_anchor_rule = _req_dict(em, "entry_anchor_rule", "execution_model")
    entry_price_formula = _req_dict(em, "entry_price_formula", "execution_model")
    post_action = _req_enum(em, "post_confirmation_action", POST_CONFIRM_ACTIONS, "execution_model")
    ret_req = _req_bool(em, "retracement_required", "execution_model")
    ret_def = em.get("retracement_definition")
    if ret_req and not isinstance(ret_def, dict):
        raise ValueError("execution_model.retracement_definition must be an object when retracement_required=true")
    dyn_refine = _req_bool(em, "dynamic_entry_refinement_allowed", "execution_model")
    auth_bounds = _req_dict(em, "authorized_execution_boundaries", "execution_model")
    b_lo = validate_tick_price(_req(auth_bounds, "low", "execution_model.authorized_execution_boundaries"),
                               spec, "execution_model.authorized_execution_boundaries.low")
    b_hi = validate_tick_price(_req(auth_bounds, "high", "execution_model.authorized_execution_boundaries"),
                               spec, "execution_model.authorized_execution_boundaries.high")
    if b_lo > b_hi:
        raise ValueError("execution_model.authorized_execution_boundaries: low must be <= high")
    missed_cond = _req_dict(em, "missed_entry_condition", "execution_model")

    # --- 8. FINAL GATES ---
    fg = raw["final_gates"]
    allowed_kzs = _req_list(fg, "allowed_kill_zones", "final_gates", allow_empty=False)
    for kz in allowed_kzs:
        if kz not in KILL_ZONE_ENUM:
            raise ValueError(f"final_gates.allowed_kill_zones invalid: {kz!r}")
    macro_cond = _req_condition(fg, "macro_conditions", "final_gates")
    col_grade_req = _req_list(fg, "collection_grade_required", "final_gates", allow_empty=False)
    if not all(g in ("A", "B") for g in col_grade_req):
        raise ValueError("final_gates.collection_grade_required must contain only 'A' and/or 'B'")
    conv_req = _req_list(fg, "conviction_required", "final_gates", allow_empty=False)
    if not all(c in ("A", "B") for c in conv_req):
        raise ValueError("final_gates.conviction_required must contain only 'A' and/or 'B'")
    min_rr_raw = _req(fg, "minimum_rr", "final_gates")
    if min_rr_raw is None:
        min_rr = None
    else:
        # Never crash with decimal.InvalidOperation on a non-numeric string ("2:1", "2.0R", ...):
        # every rejected field must report its exact dotted path as a ValueError (actionable!).
        try:
            min_rr = Decimal(str(min_rr_raw).strip())
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(
                f"final_gates.minimum_rr: must be a plain positive decimal number or null "
                f"(e.g. \"2.0\"), got {min_rr_raw!r} — ratio notation like \"2:1\" or \"2.0R\" is rejected"
            ) from exc
        if not min_rr.is_finite():
            raise ValueError(f"final_gates.minimum_rr: must be a finite number, got {min_rr_raw!r}")
    if min_rr is not None and min_rr <= 0:
        raise ValueError("final_gates.minimum_rr must be > 0 or null")
    min_rr_target = _req_enum(fg, "minimum_rr_target", ("TP1", "TP2", "TP3", "DOL", "UNRESOLVED"), "final_gates")
    max_spread_val = validate_tick_price(_req(fg, "maximum_spread", "final_gates"),
                                         spec, "final_gates.maximum_spread", require_positive=True)
    reeval_cond = _req_condition(fg, "re_evaluation_conditions", "final_gates")
    mandatory_gates = _req_condition(fg, "mandatory_gates", "final_gates")
    forbidden_cond = _req_condition(fg, "forbidden_conditions", "final_gates")

    # Store optional initial collection snapshot metadata (never used as live confirmation!)
    init_col_grade = col.get("initial_collection_grade")
    init_col_steps = col.get("initial_collection_steps")
    # Optional C01 dual-target config (paper testing: TP1 >= 2.0 AND DOL >= 3.0)
    dual_target_cfg = fg.get("dual_target_rr")
    norm_dual = None
    if dual_target_cfg is not None:
        if not isinstance(dual_target_cfg, dict):
            raise ValueError("final_gates.dual_target_rr must be an object or null")
        try:
            tp1_rr = Decimal(str(dual_target_cfg.get("tp1_min_rr", "2.0")).strip())
            dol_rr = Decimal(str(dual_target_cfg.get("dol_min_rr", "3.0")).strip())
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(
                "final_gates.dual_target_rr: tp1_min_rr and dol_min_rr must be plain decimal "
                f"numbers (e.g. \"2.0\" / \"3.0\"), got {dual_target_cfg!r}"
            ) from exc
        if not tp1_rr.is_finite() or not dol_rr.is_finite() or tp1_rr <= 0 or dol_rr <= 0:
            raise ValueError(
                f"final_gates.dual_target_rr: tp1_min_rr and dol_min_rr must be finite and > 0, got {dual_target_cfg!r}"
            )
        norm_dual = {
            "tp1_min_rr": str(tp1_rr),
            "dol_min_rr": str(dol_rr),
        }
    # Optional list of secondary context/confluence models (display/audit only; NEVER executed as primary!)
    confluence_models = em.get("confluence_models", [])
    if not isinstance(confluence_models, list) or not all(
        isinstance(x, int) and not isinstance(x, bool) and 1 <= x <= 22 for x in confluence_models
    ):
        raise ValueError("execution_model.confluence_models must be a list of integers 1..22")
    if prim_model in confluence_models:
        confluence_models = [m for m in confluence_models if m != prim_model]
    # Validate model_id exists in canonical registry
    if prim_model not in ENTRY_MODEL_REGISTRY:
        raise ValueError(f"execution_model.primary_entry_model {prim_model} not in canonical registry 1..22")
    resolutions = raw.get("conflict_resolutions") or {}
    if not isinstance(resolutions, dict):
        raise ValueError("conflict_resolutions must be an object")
    for cid, choice in resolutions.items():
        if cid not in STRATEGY_CONFLICTS:
            raise ValueError(f"conflict_resolutions: unknown conflict id {cid!r}")
        if choice not in STRATEGY_CONFLICTS[cid].allowed_resolutions:
            raise ValueError(
                f"conflict_resolutions.{cid}: {choice!r} not in {STRATEGY_CONFLICTS[cid].allowed_resolutions}"
            )

    # Human-readable label is stored strictly as display metadata only, NEVER parsed
    display_label = str(ident.get("display_label", ""))[:120]

    return {
        "symbol_spec": spec.to_dict(),
        "identity": {
            "setup_id": setup_id,
            "setup_version": setup_version,
            "strategy_version": strategy_version,
            "contract_version": contract_version,
            "symbol": symbol,
            "side": side,
            "scenario_priority": prio,
            "created_at": ident["created_at"],
            "created_at_ms": created_ms,
            "valid_until": valid_until_raw,
            "valid_until_ms": valid_until_ms,
            "scenario_status": scenario_status,
            "original_conviction": orig_conviction,
            "failed_original_gates": failed_orig,
            "display_label": display_label,
        },
        "original_levels": {
            "real_zone_low": zl_s,
            "real_zone_high": zh_s,
            "projected_entry": pe_s,
            "structural_sl": sl_s,
            "tp1": tp1_s,
            "tp2": tp2_s,
            "tp3": tp3_s,
            "invalidation_level": inv_s,
            "invalidation_timeframes": inv_tfs,
            "invalidation_operator": inv_op,
            "sl_recalc_rule": lv.get("sl_recalc_rule"),
            "sl_override_reason": lv.get("sl_override_reason"),
        },
        "ilos_context": {
            "primary_liquidity_objective": {**prim_obj, "level": fmt_price(prim_level, spec.digits)},
            "original_primary_objective": orig_prim_norm or {**prim_obj, "level": fmt_price(prim_level, spec.digits)},
            "scenario_objective": scen_norm or {**dol_obj, "level": fmt_price(dol_lvl, spec.digits)},
            "objective_collection_required": obj_col_norm,
            "objective_transition_conditions": obj_transition_cond,
            "secondary_liquidity_objective": sec_norm,
            "current_dol": {**dol_obj, "level": fmt_price(dol_lvl, spec.digits)},
            "objective_lock_status": lock_status,
            "thesis_direction": thesis_dir,
            "d1_bias": d1_bias,
            "h4_bias": h4_bias,
            "h1_bias": h1_bias,
            "relevant_htf_conditions": rel_htf,
            "thesis_invalidation_conditions": thesis_inv,
        },
        "trap_context": {
            "trap_type": trap_type,
            "trap_secondary_type": trap_sec,
            "trap_location": {**trap_loc, "low": fmt_price(t_lo, spec.digits), "high": fmt_price(t_hi, spec.digits)},
            "trap_phase": trap_phase,
            "trap_score": trap_score,
            "required_trap_completion": req_trap_comp,
            "required_liquidity_events": req_liq_events,
        },
        "collection_requirements": {
            "required_sweep_levels": sweep_levels,
            "sweep_side": sweep_side,
            "sweep_sequence": sweep_seq,
            "sweep_timeframe": sweep_tf,
            "rejection_definition": rej_def,
            "shadow_delta_requirement": sd_req,
            "displacement_definition": disp_def,
            "displacement_timeframe": disp_tf,
            "displacement_candle_window": disp_win,
            "structure_shift_definition": shift_def,
            "mss_reference_rule": mss_ref_rule,
            "mss_timeframes": mss_tfs,
            "mss_timeframe_operator": mss_op,
            "initial_collection_grade": init_col_grade,
            "initial_collection_steps": init_col_steps,
        },
        "pda_context": {
            "pda_type": pda_type,
            "pda_low": pda_lo_s,
            "pda_high": pda_hi_s,
            "nested_subzone_authorized": nested_authorized,
            "nested_subzone_reason": nested_reason,
            "pda_rank": pda_rank,
            "pda_anchor": pda_anchor,
            "pda_validity_conditions": pda_validity,
            "breaker_precedence_conditions": breaker_rules,
            "opposing_fvg_rules": opp_fvg_rules,
            "existing_opposing_fvgs": norm_existing_fvgs,
            "dynamic_opposing_fvg_detection": dyn_opp_fvg,
            "ifvg_confirmation_rules": ifvg_rules,
        },
        "execution_model": {
            "primary_entry_model": prim_model,
            "primary_entry_model_name": ENTRY_MODEL_REGISTRY[prim_model].name,
            "confluence_models": confluence_models,
            "model_parameters": model_params,
            "execution_method": exec_method,
            "entry_anchor_rule": entry_anchor_rule,
            "entry_price_formula": entry_price_formula,
            "post_confirmation_action": post_action,
            "retracement_required": ret_req,
            "retracement_definition": ret_def,
            "dynamic_entry_refinement_allowed": dyn_refine,
            "authorized_execution_boundaries": {
                **auth_bounds,
                "low": fmt_price(b_lo, spec.digits),
                "high": fmt_price(b_hi, spec.digits),
            },
            "missed_entry_condition": missed_cond,
        },
        "final_gates": {
            "allowed_kill_zones": allowed_kzs,
            "macro_conditions": macro_cond,
            "collection_grade_required": col_grade_req,
            "conviction_required": conv_req,
            "minimum_rr": str(min_rr) if min_rr is not None else None,
            "minimum_rr_target": min_rr_target,
            "dual_target_rr": norm_dual,
            "maximum_spread": fmt_price(max_spread_val, spec.digits),
            "re_evaluation_conditions": reeval_cond,
            "mandatory_gates": mandatory_gates,
            "forbidden_conditions": forbidden_cond,
        },
        "conflict_resolutions": dict(resolutions),
    }


def is_legacy_contract(contract: dict | None) -> bool:
    """True when a watch lacks a validated v6.0 execution contract."""
    if not isinstance(contract, dict):
        return True
    ident = contract.get("identity")
    if not isinstance(ident, dict):
        return True
    return ident.get("contract_version") != CONTRACT_VERSION or ident.get("strategy_version") != STRATEGY_VERSION


def legacy_marker(symbol: str, slot: str, side: str) -> dict:
    return {
        "contract_version": LEGACY_CONTRACT_VERSION,
        "symbol": symbol.upper(),
        "slot": slot,
        "side": side.upper(),
        "executable": False,
        "reason": "Legacy watch scenario lacks structured v6.0 execution contract; cannot emit REAL CONFIRMATION — ENTER NOW.",
    }


def export_json_schema() -> dict:
    """Canonical JSON Schema for `watch_v6(execution_json=...)`."""
    price_schema = {"type": ["string", "number"], "description": "Broker tick-aligned price (string preferred for exact Decimal precision)"}
    cond_ref = {"$ref": "#/$defs/condition"}
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://live-data-for-gemini-mcp/schemas/watch_v6_execution_contract.schema.json",
        "title": "MULTISNIPER07 v6.0 Zero Float Execution Contract",
        "type": "object",
        "additionalProperties": False,
        "required": list(REQUIRED_SECTIONS),
        "properties": {
            "identity": {
                "type": "object",
                "required": ["setup_id", "setup_version", "strategy_version", "symbol", "side",
                             "scenario_priority", "created_at", "valid_until"],
                "properties": {
                    "setup_id": {"type": "string", "minLength": 1, "maxLength": 120},
                    "setup_version": {"type": "integer", "minimum": 1},
                    "strategy_version": {"const": STRATEGY_VERSION},
                    "contract_version": {"const": CONTRACT_VERSION},
                    "symbol": {"type": "string"},
                    "side": {"enum": ["LONG", "SHORT"]},
                    "scenario_priority": {"type": "integer", "minimum": 1},
                    "created_at": {"type": "string", "format": "date-time"},
                    "valid_until": {"type": ["string", "null"], "format": "date-time"},
                    "scenario_status": {"enum": ["WATCH", "NO_TRADE_CONDITIONAL", "ZERO_FLOAT"]},
                    "original_conviction": {"enum": ["A", "B", "C"]},
                    "failed_original_gates": {"type": "array", "items": {"type": "string"}},
                    "display_label": {"type": "string", "description": "Display only; NEVER parsed as logic."},
                },
            },
            "original_levels": {
                "type": "object",
                "required": ["real_zone_low", "real_zone_high", "projected_entry", "structural_sl", "tp1",
                             "invalidation_level", "invalidation_timeframes", "invalidation_operator"],
                "properties": {
                    "real_zone_low": price_schema,
                    "real_zone_high": price_schema,
                    "projected_entry": price_schema,
                    "structural_sl": price_schema,
                    "tp1": price_schema,
                    "tp2": {"oneOf": [price_schema, {"type": "null"}]},
                    "tp3": {"oneOf": [price_schema, {"type": "null"}]},
                    "invalidation_level": price_schema,
                    "invalidation_timeframes": {"type": "array", "minItems": 1, "items": {"enum": list(VALID_TFS)}},
                    "invalidation_operator": {"enum": list(INVAL_OPS)},
                    "sl_recalc_rule": {"type": ["object", "null"]},
                    "sl_override_reason": {"type": ["string", "null"]},
                },
            },
            "ilos_context": {
                "type": "object",
                "required": ["primary_liquidity_objective", "current_dol", "objective_lock_status",
                             "thesis_direction", "d1_bias", "h4_bias", "h1_bias",
                             "relevant_htf_conditions", "thesis_invalidation_conditions"],
                "properties": {
                    "primary_liquidity_objective": {"type": "object", "required": ["level", "side"]},
                    "original_primary_objective": {"type": ["object", "null"]},
                    "scenario_objective": {"type": ["object", "null"]},
                    "objective_collection_required": {"type": ["object", "null"]},
                    "objective_transition_conditions": {"oneOf": [cond_ref, {"type": "null"}]},
                    "secondary_liquidity_objective": {"type": ["object", "null"]},
                    "current_dol": {"type": "object", "required": ["level", "side"]},
                    "objective_lock_status": {"enum": list(OBJECTIVE_LOCK_STATUSES)},
                    "thesis_direction": {"enum": ["LONG", "SHORT"]},
                    "d1_bias": {"enum": list(BIAS_VALUES)},
                    "h4_bias": {"enum": list(BIAS_VALUES)},
                    "h1_bias": {"enum": list(BIAS_VALUES)},
                    "relevant_htf_conditions": cond_ref,
                    "thesis_invalidation_conditions": cond_ref,
                },
            },
            "trap_context": {
                "type": "object",
                "required": ["trap_type", "trap_location", "trap_phase",
                             "required_trap_completion", "required_liquidity_events"],
                "properties": {
                    "trap_type": {"enum": list(TRAP_TYPES)},
                    "trap_secondary_type": {"type": ["string", "null"], "enum": [*TRAP_TYPES, None]},
                    "trap_location": {"type": "object", "required": ["low", "high"]},
                    "trap_phase": {"enum": list(TRAP_PHASES)},
                    "trap_score": {"type": ["integer", "null"], "minimum": 0, "maximum": 9},
                    "required_trap_completion": cond_ref,
                    "required_liquidity_events": {
                        "type": "array", "minItems": 1,
                        "description": (
                            "Required liquidity events. EVERY item must be an object with REQUIRED "
                            "fields 'side' ('BSL' or 'SSL') and 'level' (broker tick-aligned price); "
                            "'timeframe'/'event' are optional extra keys."
                        ),
                        "items": {
                            "type": "object",
                            "required": ["side", "level"],
                            "properties": {
                                "side": {"enum": ["BSL", "SSL"]},
                                "level": price_schema,
                                "timeframe": {"enum": list(VALID_TFS)},
                                "event": {"type": "string"},
                            },
                        },
                    },
                },
            },
            "collection_requirements": {
                "type": "object",
                "required": ["required_sweep_levels", "sweep_side", "sweep_sequence", "sweep_timeframe",
                             "rejection_definition", "shadow_delta_requirement", "displacement_definition",
                             "displacement_timeframe", "displacement_candle_window", "structure_shift_definition",
                             "mss_reference_rule", "mss_timeframes", "mss_timeframe_operator"],
                "properties": {
                    "required_sweep_levels": {"type": "array", "minItems": 1, "items": price_schema},
                    "sweep_side": {"enum": ["BSL", "SSL"]},
                    "sweep_sequence": {"type": "array", "minItems": 1, "items": {"type": "string"}},
                    "sweep_timeframe": {"enum": list(VALID_TFS)},
                    "rejection_definition": {"type": "object"},
                    "shadow_delta_requirement": {
                        "type": "object",
                        "description": (
                            "C08 explicit Shadow Delta definition (timeframe must equal "
                            "collection_requirements.sweep_timeframe). Optional doji_policy='REJECT' "
                            "(operator policy): zero-body/doji candles (exact zero real body) NEVER "
                            "satisfy Shadow Delta even with an enormous wick, and the numeric doji "
                            "thresholds (doji_body_epsilon, doji_min_wick_size, doji_min_wick_range_share) "
                            "are not required and not used; normal nonzero-body candles still require "
                            "the directional rejection wick >= min_wick_to_body_ratio * body. Without "
                            "doji_policy the explicit numeric doji fields remain required (legacy form)."
                        ),
                        "properties": {
                            "doji_policy": {"enum": ["REJECT"]},
                        },
                    },
                    "displacement_definition": {
                        "type": "object",
                        "description": (
                            "C05 explicit displacement definition. The object itself is REQUIRED at "
                            "registration ('collection_requirements.displacement_definition: missing "
                            "required field'), and EVERY key below is required with an explicit "
                            "value: a contract that omits one FAILS CLOSED at collection evaluation "
                            "with 'C05_DISPLACEMENT_DEFINITION: explicit parameters required: ...'. "
                            "The server NEVER auto-fills or defaults them (no hidden fallback). The "
                            "standard executor values are defined once by "
                            + STANDARD_DISPLACEMENT_PROFILE_ID
                            + " (see the top-level standard_displacement_profile section of this "
                              "schema) - COPY THOSE VALUES UNCHANGED and do NOT call market-data "
                              "tools to compute or optimize ATR thresholds per setup. When require_fvg "
                              "is true, fvg_boundary_mode must be explicitly 'WICK' or 'BODY' (C07). "
                              "Models #1/#6/#7/#8 (incl. ICT 2022, model #1) MANDATE 'BODY' - a "
                              "'WICK' value is blocked and forced to 'BODY' at evaluation, so model "
                              "#1 contracts declare fvg_boundary_mode: 'BODY' here. Force measurement "
                              "is closed-candle RANGE >= min_atr_multiple x ATR(atr_period) plus "
                              "real-body/range >= min_body_ratio (range-based, not body-only)."
                        ),
                        "properties": {
                            "atr_period": {
                                "type": "integer", "minimum": 1,
                                "description": (
                                    "Standard profile value: "
                                    + str(STANDARD_ATR_PERIOD)
                                    + " (mean True Range over the closed bars strictly before the "
                                      "candidate candle; no look-ahead)."
                                ),
                            },
                            "min_atr_multiple": {
                                "type": ["string", "number"],
                                "description": (
                                    "Standard profile value: \"" + STANDARD_MIN_ATR_MULTIPLE
                                    + "\" - closed candle RANGE must reach this multiple of ATR"
                                      "(atr_period). Not a body-only requirement."
                                ),
                            },
                            "min_body_ratio": {
                                "type": ["string", "number"],
                                "description": (
                                    "Standard profile value: \"" + STANDARD_MIN_BODY_RATIO
                                    + "\" - real body / candle range must reach this ratio."
                                ),
                            },
                            "require_fvg": {
                                "type": "boolean",
                                "description": (
                                    "Standard profile value: true (a directional FVG must be left by "
                                    "the displacement candle)."
                                ),
                            },
                            "min_fvg_size": {
                                "type": ["string", "number"],
                                "description": (
                                    "Standard profile value: " + STANDARD_MIN_FVG_SIZE_RULE
                                    + " for the contract symbol - \""
                                    + VERIFIED_MIN_TICK_BY_SYMBOL["XAUUSD"]
                                    + "\" verified for the supported XAUUSD/BTCUSD feed. Never "
                                      "hardcode that constant blindly for another symbol."
                                ),
                            },
                            "fvg_boundary_mode": {
                                "enum": ["WICK", "BODY"],
                                "description": (
                                    "Model-specific (C07): \"BODY\" is mandated for models "
                                    + "/".join(f"#{m}" for m in BODY_BOUNDARY_MODEL_IDS)
                                    + " (incl. model #1, ICT 2022); every other model must state "
                                      "'WICK' or 'BODY' explicitly."
                                ),
                            },
                        },
                    },
                    "displacement_timeframe": {"enum": list(VALID_TFS)},
                    "displacement_candle_window": {
                        "type": "array", "minItems": 2, "maxItems": 2,
                        "items": {"type": "integer", "minimum": 1, "maximum": 3},
                    },
                    "structure_shift_definition": {"type": "object"},
                    "mss_reference_rule": {"type": "object"},
                    "mss_timeframes": {"type": "array", "minItems": 1, "items": {"enum": list(VALID_TFS)}},
                    "mss_timeframe_operator": {"enum": list(MSS_OPS)},
                },
            },
            "pda_context": {
                "type": "object",
                "required": ["pda_type", "pda_low", "pda_high", "pda_rank", "pda_anchor",
                             "pda_validity_conditions", "breaker_precedence_conditions",
                             "opposing_fvg_rules", "existing_opposing_fvgs",
                             "dynamic_opposing_fvg_detection", "ifvg_confirmation_rules"],
                "properties": {
                    "pda_type": {"enum": list(PDA_TYPES)},
                    "pda_low": price_schema,
                    "pda_high": price_schema,
                    "nested_subzone_authorized": {"type": "boolean"},
                    "nested_subzone_reason": {"type": "string"},
                    "pda_rank": {"enum": [1, 2, 3, 4]},
                    "pda_anchor": {"type": "object"},
                    "pda_validity_conditions": cond_ref,
                    "breaker_precedence_conditions": {"type": "object"},
                    "opposing_fvg_rules": {
                        "type": "object",
                        "description": (
                            "Opposing FVG/IFVG rules. boundary_mode ('WICK' or 'BODY') is the C07 "
                            "companion field; models #1/#6/#7/#8 require 'BODY'."
                        ),
                    },
                    "existing_opposing_fvgs": {
                        "type": "array",
                        "description": (
                            "Existing opposing FVGs (may be empty). EVERY item must be an object with "
                            "REQUIRED fields 'lower' and 'upper' (broker tick-aligned prices, "
                            "lower < upper). Use 'lower'/'upper' - NEVER 'low'/'high'."
                        ),
                        "items": {
                            "type": "object",
                            "required": ["lower", "upper"],
                            "properties": {
                                "lower": price_schema,
                                "upper": price_schema,
                            },
                        },
                    },
                    "dynamic_opposing_fvg_detection": {"type": "boolean"},
                    "ifvg_confirmation_rules": {"type": "object"},
                },
            },
            "execution_model": {
                "type": "object",
                "required": ["primary_entry_model", "model_parameters", "execution_method",
                             "entry_anchor_rule", "entry_price_formula", "post_confirmation_action",
                             "retracement_required", "dynamic_entry_refinement_allowed",
                             "authorized_execution_boundaries", "missed_entry_condition"],
                "properties": {
                    "primary_entry_model": {"type": "integer", "minimum": 1, "maximum": 22},
                    "confluence_models": {"type": "array", "items": {"type": "integer", "minimum": 1, "maximum": 22}},
                    "model_parameters": {"type": "object"},
                    "execution_method": {"enum": list(EXECUTION_METHODS)},
                    "entry_anchor_rule": {"type": "object"},
                    "entry_price_formula": {"type": "object"},
                    "post_confirmation_action": {"enum": list(POST_CONFIRM_ACTIONS)},
                    "retracement_required": {"type": "boolean"},
                    "retracement_definition": {"type": ["object", "null"]},
                    "dynamic_entry_refinement_allowed": {"type": "boolean"},
                    "authorized_execution_boundaries": {"type": "object", "required": ["low", "high"]},
                    "missed_entry_condition": {"type": "object"},
                },
            },
            "final_gates": {
                "type": "object",
                "required": ["allowed_kill_zones", "macro_conditions", "collection_grade_required",
                             "conviction_required", "minimum_rr", "minimum_rr_target", "maximum_spread",
                             "re_evaluation_conditions", "mandatory_gates", "forbidden_conditions"],
                "properties": {
                    "allowed_kill_zones": {"type": "array", "minItems": 1, "items": {"enum": list(KILL_ZONE_ENUM)}},
                    "macro_conditions": cond_ref,
                    "collection_grade_required": {"type": "array", "minItems": 1, "items": {"enum": ["A", "B"]}},
                    "conviction_required": {"type": "array", "minItems": 1, "items": {"enum": ["A", "B"]}},
                    "minimum_rr": {
                        "type": ["string", "number", "null"],
                        "description": (
                            "Minimum RR as a plain positive decimal number (e.g. \"2.0\" or 2.0), or null. "
                            "Any other string (ratio notation like '2:1' or '2.0R') is REJECTED with "
                            "an exact field error."
                        ),
                    },
                    "minimum_rr_target": {"enum": ["TP1", "TP2", "TP3", "DOL", "UNRESOLVED"]},
                    "dual_target_rr": {
                        "type": ["object", "null"],
                        "description": (
                            "Optional C01 dual-target config. Both sub-fields must be plain positive "
                            "decimal numbers (e.g. {\"tp1_min_rr\": \"2.0\", \"dol_min_rr\": \"3.0\"})."
                        ),
                        "properties": {
                            "tp1_min_rr": {"type": ["string", "number"]},
                            "dol_min_rr": {"type": ["string", "number"]},
                        },
                    },
                    "maximum_spread": price_schema,
                    "re_evaluation_conditions": cond_ref,
                    "mandatory_gates": cond_ref,
                    "forbidden_conditions": cond_ref,
                },
            },
            "conflict_resolutions": {
                "type": "object",
                "additionalProperties": {"type": "string"},
                "description": "Explicit operator-approved resolutions for STRATEGY_CONFLICTS (C01..C14). Omit to fail closed.",
            },
        },
        "$defs": {
            "condition": {
                "type": "object",
                "required": ["op"],
                "properties": {
                    "op": {"enum": ["FACT", "ALL_OF", "ANY_OF", "SEQUENCE", "IF_THEN", "NOT"]},
                    "key": {
                        "type": "string",
                        "enum": sorted(FACT_CATALOG),
                        "description": (
                            "Canonical fact key only (closed enum; no aliases; a key is valid only in the slot "
                            "listed in x-slot_fact_keys). Boolean facts: equals:true means true_means, "
                            "equals:false means false_means (see x-fact_catalog). UNKNOWN never satisfies "
                            "either polarity."
                        ),
                        "x-fact_catalog": FACT_CATALOG,
                        "x-slot_fact_keys": {slot: list(keys) for slot, keys in SLOT_KEYS.items()},
                    },
                    "equals": {},
                    "in": {"type": "array"},
                    "min": {"type": "number"},
                    "max": {"type": "number"},
                    "max_window_ms": {"type": "integer", "minimum": 1},
                    "conditions": {"type": "array", "items": {"$ref": "#/$defs/condition"}},
                    "if": {"$ref": "#/$defs/condition"},
                    "then": {"$ref": "#/$defs/condition"},
                    "condition": {"$ref": "#/$defs/condition"},
                },
            }
        },
        # Task 22C: the single source of truth for the standard executor displacement
        # measurement parameters. Expository only - it never relaxes validation and is never
        # injected into a submitted contract (no hidden fallback).
        "standard_displacement_profile": standard_displacement_profile_report(),
    }
