"""Phase 7: Module 03 Institutional Liquidity Collection Gate (3/3 ordered sequence).

Resolves Module 03 vs Module 05 circularity explicitly (C14):
  1. SWEEP        — BSL for SHORT, SSL for LONG (observable wick/penetration + rejection)
                    Shadow Delta: directional wick >= 3x body with explicit doji handling
                    (NEVER standalone confirmation!)
  2. DISPLACEMENT — 1-3 finalized candles after the sweep leaving an FVG (explicit contract params)
  3. SHIFT        — Post-sweep structure shift (MSS/CHoCH with body close + displacement provenance)
                    on explicit `mss_timeframes` with `mss_timeframe_operator` (no guessing AND vs OR).

Collection Grading (Module 03.B & C09 conflict guard):
  A: 3/3 + HTF aligned (affirmative True only)
  B: 3/3 + no affirmative HTF alignment; False follows C09, while None/UNKNOWN
     remains non-PASS and non-authorized even if conflicted HTF is allowed
  C: 2/3 (BLOCKED — insufficient)
  D: <=1/3 (BLOCKED — invalid)
"""
from decimal import Decimal

from .conditions import UNKNOWN
from .conflicts import resolve_conflict
from .decimal_utils import to_decimal
from .fvg import detect_fvg_at
from .market_feed import Bar
from .structure import check_displacement_candle, detect_structure_events, find_approach_swing, find_protected_swing


def _shadow_delta_config_error(sd_req: dict) -> str | None:
    """C08 must be specified explicitly; never invent a timeframe or doji threshold."""
    if not isinstance(sd_req, dict):
        return "C08_SHADOW_DELTA_TIMEFRAME: shadow_delta_requirement must be an object"
    doji_policy = sd_req.get("doji_policy")
    if doji_policy is not None and doji_policy != "REJECT":
        return "C08_SHADOW_DELTA_TIMEFRAME: invalid doji_policy (only \"REJECT\" is supported)"
    required = sd_req.get("required", True)
    if not isinstance(required, bool):
        return "C08_SHADOW_DELTA_TIMEFRAME: required must be a boolean"
    if not required:
        return None
    # doji_policy="REJECT" (operator C08 policy): zero-body/doji candles never satisfy Shadow
    # Delta, so the numeric doji thresholds are NOT required (no invented values). Without the
    # policy the explicit numeric doji fields remain required (legacy form, behavior unchanged).
    required_keys = ["timeframe", "min_wick_to_body_ratio"]
    if doji_policy != "REJECT":
        required_keys += ["doji_body_epsilon", "doji_min_wick_size", "doji_min_wick_range_share"]
    missing = [key for key in required_keys if sd_req.get(key) is None]
    if missing:
        return "C08_SHADOW_DELTA_TIMEFRAME: explicit parameters required: " + ", ".join(missing)
    try:
        min_ratio = to_decimal(sd_req["min_wick_to_body_ratio"])
        if doji_policy != "REJECT":
            doji_body_eps = to_decimal(sd_req["doji_body_epsilon"])
            doji_min_wick = to_decimal(sd_req["doji_min_wick_size"])
            doji_min_wick_share = to_decimal(sd_req["doji_min_wick_range_share"])
    except ValueError as exc:
        return f"C08_SHADOW_DELTA_TIMEFRAME: invalid numeric parameter: {exc}"
    if min_ratio < 0:
        return "C08_SHADOW_DELTA_TIMEFRAME: ratios/thresholds must be non-negative and doji wick share must be within 0..1"
    if doji_policy != "REJECT" and (
        doji_body_eps < 0 or doji_min_wick < 0
        or not Decimal("0") <= doji_min_wick_share <= Decimal("1")
    ):
        return "C08_SHADOW_DELTA_TIMEFRAME: ratios/thresholds must be non-negative and doji wick share must be within 0..1"
    return None


def evaluate_shadow_delta(bar: Bar, side: str, sd_req: dict) -> dict:
    """Evaluate Shadow Delta rejection wick strictly from explicit contract definition (no hidden defaults).

    For SHORT (BSL sweep): upper wick is the rejection wick.
    For LONG  (SSL sweep): lower wick is the rejection wick.
    Handles zero-body / near-zero-body doji candles safely without ZeroDivisionError.
    """
    required = sd_req.get("required", True) if isinstance(sd_req, dict) else True
    config_error = _shadow_delta_config_error(sd_req)
    if config_error:
        return {"status": "CONFLICT_UNRESOLVED", "ratio": None, "is_doji": False, "detail": config_error}
    if not required:
        return {"status": "NOT_APPLICABLE", "ratio": None, "is_doji": False, "detail": "shadow delta not required"}

    min_ratio = to_decimal(sd_req["min_wick_to_body_ratio"])
    wick = bar.upper_wick if side.upper() == "SHORT" else bar.lower_wick
    body = bar.body

    if sd_req.get("doji_policy") == "REJECT":
        # Operator C08 policy: zero-body/doji candles NEVER satisfy Shadow Delta — even with an
        # enormous wick. No invented epsilon: zero-body is exact (body == 0, open == close).
        # Normal nonzero-body candles keep the directional wick >= min_ratio * body rule.
        if body <= 0:
            return {
                "status": "FAIL",
                "ratio": "DOJI_REJECTED",
                "is_doji": True,
                "wick": str(wick),
                "body": str(body),
                "detail": "doji_policy=REJECT: zero-body candle never satisfies Shadow Delta",
            }
        ratio = wick / body
        ok = ratio >= min_ratio
        return {
            "status": "PASS" if ok else "FAIL",
            "ratio": str(ratio.quantize(Decimal("0.01"))),
            "is_doji": False,
            "wick": str(wick),
            "body": str(body),
            "detail": f"wick/body={ratio:.2f} (min {min_ratio})",
        }

    eps = to_decimal(sd_req["doji_body_epsilon"])
    min_w = to_decimal(sd_req["doji_min_wick_size"])
    min_sh = to_decimal(sd_req["doji_min_wick_range_share"])

    if body <= eps:
        wick_share = (wick / bar.range) if bar.range > 0 else Decimal("0")
        ok = wick >= min_w and wick > 0 and wick_share >= min_sh
        return {
            "status": "PASS" if ok else "FAIL",
            "ratio": "DOJI_INF" if ok else "DOJI_FAIL",
            "is_doji": True,
            "wick": str(wick),
            "body": str(body),
            "wick_range_share": str(wick_share.quantize(Decimal("0.01"))),
            "detail": f"doji rejection wick={wick} (share={wick_share:.2f})",
        }

    ratio = wick / body
    ok = ratio >= min_ratio
    return {
        "status": "PASS" if ok else "FAIL",
        "ratio": str(ratio.quantize(Decimal("0.01"))),
        "is_doji": False,
        "wick": str(wick),
        "body": str(body),
        "detail": f"wick/body={ratio:.2f} (min {min_ratio})",
    }


def _check_sweep(
    bars: list[Bar],
    side: str,
    levels: list[Decimal],
    min_ts_ms: int,
    sd_req: dict,
    rej_def: dict,
    sweep_timeframe: str,
) -> dict:
    """Step 1: Verify BSL sweep (SHORT) or SSL sweep (LONG) + rejection/Shadow Delta on finalized bars.

    Decouples observable evidence strictly (Phase 5B.10):
      - wick_penetration_confirmed (bar wicked beyond pool)
      - rejection_close_back_confirmed (sweep bar closed back inside pool)
      - shadow_delta (directional wick >= min_ratio * body)
    """
    require_close_back = bool(rej_def.get("require_close_back", True))
    sd_tf_check = sd_req.get("timeframe") if isinstance(sd_req, dict) else None
    sd_config_error = _shadow_delta_config_error(sd_req)
    if sd_config_error:
        return {
            "status": "CONFLICT_UNRESOLVED", "confirmed": False,
            "wick_penetration_confirmed": False, "wick_penetration_bar_id": None,
            "rejection_close_back_confirmed": False, "rejection_bar_id": None,
            "sweep_idx": None, "sweep_bar": None, "sweep_level": None,
            "sweep_extreme": None, "sweep_ts_ms": None,
            "shadow_delta": {"status": "CONFLICT_UNRESOLVED", "detail": sd_config_error},
            "detail": sd_config_error,
        }
    if sd_req.get("required", True) and sd_tf_check != sweep_timeframe:
        detail = (
            f"C08_SHADOW_DELTA_TIMEFRAME: declared timeframe {sd_tf_check!r} must match "
            f"sweep_timeframe {sweep_timeframe!r}; cross-timeframe shadow-delta validation is unsupported"
        )
        return {
            "status": "CONFLICT_UNRESOLVED", "confirmed": False,
            "wick_penetration_confirmed": False, "wick_penetration_bar_id": None,
            "rejection_close_back_confirmed": False, "rejection_bar_id": None,
            "sweep_idx": None, "sweep_bar": None, "sweep_level": None,
            "sweep_extreme": None, "sweep_ts_ms": None,
            "shadow_delta": {"status": "CONFLICT_UNRESOLVED", "detail": detail},
            "detail": detail,
        }
    if sd_req.get("required", True) and any(b.tf != sd_tf_check for b in bars):
        detail = f"C08_SHADOW_DELTA_TIMEFRAME: sweep bars do not match declared timeframe {sd_tf_check!r}"
        return {
            "status": "CONFLICT_UNRESOLVED", "confirmed": False,
            "wick_penetration_confirmed": False, "wick_penetration_bar_id": None,
            "rejection_close_back_confirmed": False, "rejection_bar_id": None,
            "sweep_idx": None, "sweep_bar": None, "sweep_level": None,
            "sweep_extreme": None, "sweep_ts_ms": None,
            "shadow_delta": {"status": "CONFLICT_UNRESOLVED", "detail": detail},
            "detail": detail,
        }
    saw_wick_only: tuple[Bar, Decimal] | None = None
    saw_close_back: tuple[Bar, Decimal, dict] | None = None
    for idx, b in enumerate(bars):
        if b.close_ms < min_ts_ms:
            continue
        for lvl in levels:
            if side == "SHORT":
                swept = b.high > lvl
                closed_back = (b.close < lvl) if require_close_back else True
            else:
                swept = b.low < lvl
                closed_back = (b.close > lvl) if require_close_back else True
            if not swept:
                continue
            if saw_wick_only is None:
                saw_wick_only = (b, lvl)
            if not closed_back:
                continue
            sd = evaluate_shadow_delta(b, side, sd_req)
            if saw_close_back is None:
                saw_close_back = (b, lvl, sd)
            if sd["status"] == "CONFLICT_UNRESOLVED":
                return {
                    "status": "CONFLICT_UNRESOLVED",
                    "confirmed": False,
                    "wick_penetration_confirmed": True,
                    "wick_penetration_bar_id": b.bar_id,
                    "rejection_close_back_confirmed": bool(require_close_back),
                    "rejection_bar_id": b.bar_id if require_close_back else None,
                    "sweep_idx": idx,
                    "sweep_bar": b,
                    "sweep_level": lvl,
                    "sweep_extreme": b.high if side == "SHORT" else b.low,
                    "sweep_ts_ms": b.close_ms,
                    "shadow_delta": sd,
                    "detail": sd["detail"],
                }
            if sd["status"] in ("PASS", "NOT_APPLICABLE"):
                return {
                    "status": "PASS",
                    "confirmed": True,
                    "wick_penetration_confirmed": True,
                    "wick_penetration_bar_id": b.bar_id,
                    "rejection_close_back_confirmed": bool(require_close_back),
                    "rejection_bar_id": b.bar_id if require_close_back else None,
                    "sweep_idx": idx,
                    "sweep_bar": b,
                    "sweep_level": lvl,
                    "sweep_extreme": b.high if side == "SHORT" else b.low,
                    "sweep_ts_ms": b.close_ms,
                    "shadow_delta": sd,
                    "detail": f"{'BSL' if side == 'SHORT' else 'SSL'} swept @ {lvl} ({b.bar_id}), {sd['detail']}"
                              + (f" [sd_tf={sd_tf_check}]" if sd_tf_check else ""),
                }
    if saw_close_back is not None:
        sb, slvl, ssd = saw_close_back
        return {
            "status": "PENDING",
            "confirmed": False,
            "wick_penetration_confirmed": True,
            "wick_penetration_bar_id": sb.bar_id,
            "rejection_close_back_confirmed": bool(require_close_back),
            "rejection_bar_id": sb.bar_id if require_close_back else None,
            "sweep_idx": None,
            "sweep_bar": None,
            "sweep_level": slvl,
            "sweep_extreme": sb.high if side == "SHORT" else sb.low,
            "sweep_ts_ms": None,
            "shadow_delta": ssd,
            "detail": f"wick + close-back observed ({sb.bar_id}), Shadow Delta failed: {ssd.get('detail')}",
        }
    if saw_wick_only is not None:
        wb, wlvl = saw_wick_only
        return {
            "status": "PENDING",
            "confirmed": False,
            "wick_penetration_confirmed": True,
            "wick_penetration_bar_id": wb.bar_id,
            "rejection_close_back_confirmed": False,
            "rejection_bar_id": None,
            "sweep_idx": None,
            "sweep_bar": None,
            "sweep_level": wlvl,
            "sweep_extreme": wb.high if side == "SHORT" else wb.low,
            "sweep_ts_ms": None,
            "shadow_delta": {"status": "PENDING", "detail": "wick breached pool without close-back rejection"},
            "detail": f"wick penetration only @ {wlvl} ({wb.bar_id}); awaiting close-back rejection",
        }
    return {
        "status": "PENDING",
        "confirmed": False,
        "wick_penetration_confirmed": False,
        "wick_penetration_bar_id": None,
        "rejection_close_back_confirmed": False,
        "rejection_bar_id": None,
        "sweep_idx": None,
        "sweep_bar": None,
        "sweep_level": None,
        "sweep_extreme": None,
        "sweep_ts_ms": None,
        "shadow_delta": {"status": "PENDING", "detail": "awaiting qualifying sweep + rejection candle"},
        "detail": f"no qualifying {'BSL' if side == 'SHORT' else 'SSL'} sweep yet",
    }


BODY_REQUIRED_MODELS = (1, 6, 7, 8)  # User Decision 2: master-skill BODY FVG rule overrides contract WICK!
_C03_MSS_POLICIES = {
    "M1_OR_M5": ({"M1", "M5"}, "ANY_OF"),
    "M1_AND_M5": ({"M1", "M5"}, "ALL_OF"),
    "M1_ONLY": ({"M1"}, "ANY_OF"),
    "M5_ONLY": ({"M5"}, "ANY_OF"),
    "M5_OR_M15": ({"M5", "M15"}, "ANY_OF"),
}


def _effective_mss_timeframe_policy(timeframes: list[str], operator: str, resolution: str | None) -> tuple[str | None, str | None]:
    """Apply an explicit C03 resolution and reject disagreement with the contract's timeframe fields."""
    if not timeframes or len(set(timeframes)) != len(timeframes):
        return None, "C03_MSS_TIMEFRAME_OP: mss_timeframes must be a non-empty unique list"
    if resolution is None:
        if operator == "UNRESOLVED":
            return None, "C03_MSS_TIMEFRAME_OP unresolved: specify an operator or explicit conflict resolution"
        if operator not in ("ANY_OF", "ALL_OF"):
            return None, f"C03_MSS_TIMEFRAME_OP unsupported operator: {operator!r}"
        return operator, None
    policy = _C03_MSS_POLICIES.get(resolution)
    if policy is None:
        return None, f"C03_MSS_TIMEFRAME_OP unsupported resolution: {resolution}"
    expected_tfs, expected_operator = policy
    if len(timeframes) != len(expected_tfs) or set(timeframes) != expected_tfs:
        return None, (
            f"C03_MSS_TIMEFRAME_OP {resolution} requires mss_timeframes={sorted(expected_tfs)}, "
            f"got {timeframes}"
        )
    if operator not in ("UNRESOLVED", expected_operator):
        return None, f"C03_MSS_TIMEFRAME_OP {resolution} conflicts with mss_timeframe_operator={operator}"
    return expected_operator, None


def _mss_reference_config(mss_rule: dict) -> tuple[str | None, int, Decimal | None, str | None]:
    """Resolve only reference modes actually implemented; never substitute the implicit pivot_k=2 default."""
    if not isinstance(mss_rule, dict):
        return "C06_MSS_SWING_DEFINITION: mss_reference_rule must be an object", 2, None, None
    mode = mss_rule.get("swing_mode")
    raw_k = mss_rule.get("pivot_k", 2)
    if not isinstance(raw_k, int) or isinstance(raw_k, bool) or raw_k < 1:
        return "C06_MSS_SWING_DEFINITION: pivot_k must be a positive explicit integer", 2, None, None
    if mode == "EXPLICIT_LEVEL":
        if mss_rule.get("explicit_level") is None:
            return "C06_MSS_SWING_DEFINITION: EXPLICIT_LEVEL requires explicit_level", raw_k, None, None
        try:
            level = to_decimal(mss_rule["explicit_level"])
        except ValueError as exc:
            return f"C06_MSS_SWING_DEFINITION: invalid explicit_level: {exc}", raw_k, None, None
        if level <= 0:
            return "C06_MSS_SWING_DEFINITION: explicit_level must be > 0", raw_k, None, None
        raw_id = mss_rule.get("explicit_swing_id", "EXPLICIT_CONTRACT_SWING")
        if not isinstance(raw_id, str) or not raw_id.strip():
            return "C06_MSS_SWING_DEFINITION: explicit_swing_id must be a non-empty string", raw_k, None, None
        return None, raw_k, level, raw_id.strip()
    if mode == "APPROACH_EXTREME_SWING":
        if "pivot_k" not in mss_rule:
            return "C06_MSS_SWING_DEFINITION: APPROACH_EXTREME_SWING requires explicit pivot_k", 2, None, None
        if mss_rule.get("explicit_level") is not None:
            return "C06_MSS_SWING_DEFINITION: APPROACH_EXTREME_SWING cannot also set explicit_level", raw_k, None, None
        return None, raw_k, None, None
    if mode == "PROTECTED_SWING":
        if "pivot_k" not in mss_rule:
            return "C06_MSS_SWING_DEFINITION: PROTECTED_SWING requires explicit pivot_k", 2, None, None
        if mss_rule.get("explicit_level") is not None:
            return "C06_MSS_SWING_DEFINITION: PROTECTED_SWING cannot also set explicit_level", raw_k, None, None
        return None, raw_k, None, None
    return f"C06_MSS_SWING_DEFINITION: unsupported or missing swing_mode {mode!r}", raw_k, None, None


def _displacement_config_error(disp_def: dict) -> str | None:
    """C05 requires every quantitative displacement/FVG parameter to be explicitly supplied."""
    if not isinstance(disp_def, dict):
        return "C05_DISPLACEMENT_DEFINITION: displacement_definition must be an object"
    required_keys = ("atr_period", "min_atr_multiple", "min_body_ratio", "require_fvg", "min_fvg_size")
    missing = [key for key in required_keys if key not in disp_def or disp_def.get(key) is None]
    if missing:
        return "C05_DISPLACEMENT_DEFINITION: explicit parameters required: " + ", ".join(missing)
    if not isinstance(disp_def["atr_period"], int) or isinstance(disp_def["atr_period"], bool) or disp_def["atr_period"] < 1:
        return "C05_DISPLACEMENT_DEFINITION: atr_period must be a positive integer"
    if not isinstance(disp_def["require_fvg"], bool):
        return "C05_DISPLACEMENT_DEFINITION: require_fvg must be an explicit boolean"
    try:
        min_atr_multiple = to_decimal(disp_def["min_atr_multiple"])
        min_body_ratio = to_decimal(disp_def["min_body_ratio"])
        min_fvg = to_decimal(disp_def["min_fvg_size"])
    except ValueError as exc:
        return f"C05_DISPLACEMENT_DEFINITION: invalid numeric parameter: {exc}"
    if min_atr_multiple <= 0 or not Decimal("0") <= min_body_ratio <= Decimal("1") or min_fvg < 0:
        return "C05_DISPLACEMENT_DEFINITION: min_atr_multiple must be >0, min_body_ratio in 0..1, min_fvg_size >=0"
    return None


def _check_displacement(
    bars: list[Bar],
    side: str,
    after_ms: int,
    disp_def: dict,
    window: tuple[int, int],
    lure_bar_ids: set[str],
    *,
    primary_model_id: int | None = None,
) -> dict:
    """Step 2: 1-3 finalized candles after the sweep exhibiting displacement AND leaving an FVG.
    User Decision 2: Models #1, #6, #7, #8 mandate BODY FVG boundaries; a contract 'WICK' config
    MUST NOT silently override them!
    """
    config_error = _displacement_config_error(disp_def)
    if config_error:
        return {
            "status": "CONFLICT_UNRESOLVED", "confirmed": False, "evidence": None,
            "displacement_ts_ms": None, "fvg_created": None, "detail": config_error,
        }
    min_fvg = to_decimal(disp_def["min_fvg_size"])
    require_fvg = disp_def["require_fvg"]
    contract_fvg_mode = disp_def.get("fvg_boundary_mode")
    fvg_mode = contract_fvg_mode
    wick_override_blocked = False
    if primary_model_id in BODY_REQUIRED_MODELS and require_fvg:
        if contract_fvg_mode == "WICK":
            wick_override_blocked = True
        fvg_mode = "BODY"  # Master-skill BODY requirement strictly enforced!
    if require_fvg and fvg_mode not in ("WICK", "BODY"):
        return {
            "status": "CONFLICT_UNRESOLVED",
            "confirmed": False,
            "evidence": None,
            "displacement_ts_ms": None,
            "fvg_created": None,
            "detail": "C07_FVG_BOUNDARY_BODY_VS_WICK: displacement_definition.fvg_boundary_mode must be 'WICK' or 'BODY'",
        }
    want_dir = "BEARISH" if side == "SHORT" else "BULLISH"
    want_fvg_side = "BEAR" if side == "SHORT" else "BULL"

    # Find first candle closing strictly after the sweep candle
    post_indices = [i for i, b in enumerate(bars) if b.close_ms > after_ms]
    if not post_indices:
        return {
            "status": "PENDING", "confirmed": False, "evidence": None,
            "displacement_ts_ms": None, "fvg_created": None,
            "contract_fvg_boundary_mode": contract_fvg_mode,
            "effective_fvg_boundary_mode": fvg_mode,
            "contract_wick_override_blocked": wick_override_blocked,
            "detail": "awaiting post-sweep candles for displacement",
        }

    w_min, w_max = window
    for offset in range(w_min - 1, min(w_max, len(post_indices))):
        idx = post_indices[offset]
        if bars[idx].bar_id in lure_bar_ids:
            continue
        ev = check_displacement_candle(bars, idx, want_dir, disp_def)
        if ev is None:
            continue
        fvg_found = None
        if require_fvg:
            # FVG completed on candle idx or idx+1 (3-candle pattern centered on displacement candle)
            for fk in (idx, idx + 1):
                if fk < len(bars):
                    fg = detect_fvg_at(bars, fk, fvg_mode, min_fvg)
                    if fg is not None and fg.side == want_fvg_side:
                        fvg_found = fg
                        break
            if fvg_found is None:
                continue
        return {
            "status": "PASS",
            "confirmed": True,
            "evidence": ev,
            "displacement_ts_ms": bars[idx].close_ms,
            "fvg_created": fvg_found.to_dict() if fvg_found else None,
            "contract_fvg_boundary_mode": contract_fvg_mode,
            "effective_fvg_boundary_mode": fvg_mode,
            "contract_wick_override_blocked": wick_override_blocked,
            "detail": f"displacement confirmed on {bars[idx].bar_id}"
                      + (f" with {fvg_found.fvg_id} (mode={fvg_mode})" if fvg_found else "")
                      + ("; contract WICK override blocked per master-skill BODY rule" if wick_override_blocked else ""),
        }
    return {
        "status": "PENDING", "confirmed": False, "evidence": None,
        "displacement_ts_ms": None, "fvg_created": None,
        "detail": f"no qualifying {w_min}-{w_max} candle post-sweep displacement"
                  + (" leaving FVG" if require_fvg else ""),
    }


def evaluate_collection(
    contract: dict,
    bars_by_tf: dict[str, list[Bar]],
    *,
    htf_aligned: bool | None,
    lure_bar_ids: set[str] | None = None,
    type4_trap_active: bool = False,
) -> dict:
    """Evaluate the 3/3 ordered Collection Gate + Grade A/B/C/D classification."""
    col = contract["collection_requirements"]
    ident = contract["identity"]
    lv = contract["original_levels"]
    resolutions = contract.get("conflict_resolutions")
    side = ident["side"]
    lures = lure_bar_ids or set()
    digits = int(contract.get("symbol_spec", {}).get("digits", 2))

    # --- Step 1: SWEEP + REJECTION / SHADOW DELTA ---
    sweep_tf = col["sweep_timeframe"]
    sweep_bars = bars_by_tf.get(sweep_tf) or []
    sweep_levels = [to_decimal(x) for x in col["required_sweep_levels"]]
    sweep_res = _check_sweep(
        sweep_bars, side, sweep_levels, ident["created_at_ms"],
        col["shadow_delta_requirement"], col["rejection_definition"], sweep_tf,
    )

    # A sweep with no displacement must not block a later, clean one: move on to the next
    # qualifying sweep. The earliest sweep that does displace always wins.
    disp_tf = col["displacement_timeframe"]
    disp_bars = bars_by_tf.get(disp_tf) or []
    disp_res = None
    first_sweep_res = sweep_res
    while sweep_res["confirmed"]:
        disp_res = _check_displacement(
            disp_bars, side, sweep_res["sweep_ts_ms"],
            col["displacement_definition"],
            tuple(col["displacement_candle_window"]),
            lures,
            primary_model_id=contract.get("execution_model", {}).get("primary_entry_model"),
        )
        if disp_res["status"] != "PENDING":
            break
        later = _check_sweep(
            sweep_bars, side, sweep_levels, sweep_res["sweep_ts_ms"] + 1,
            col["shadow_delta_requirement"], col["rejection_definition"], sweep_tf,
        )
        if not later["confirmed"]:
            break
        sweep_res = later

    # Track max favorable sweep extreme across bars after sweep confirmation for SL checks
    sweep_extreme = first_sweep_res["sweep_extreme"]
    if first_sweep_res["confirmed"] and first_sweep_res["sweep_ts_ms"] is not None:
        for b in sweep_bars:
            if b.close_ms >= first_sweep_res["sweep_ts_ms"]:
                if side == "SHORT":
                    sweep_extreme = max(sweep_extreme, b.high)
                else:
                    sweep_extreme = min(sweep_extreme, b.low)

    # --- Step 2: DISPLACEMENT (1-3 candles after sweep leaving FVG; evaluated above) ---
    if disp_res is None:
        disp_res = {
            "status": "PENDING", "confirmed": False, "evidence": None,
            "displacement_ts_ms": None, "fvg_created": None,
            "detail": "waiting for Step 1 SWEEP before displacement",
        }

    # --- Step 3: POST-SWEEP STRUCTURE SHIFT (non-circular, C03/C06/C14 protected) ---
    mss_op = col["mss_timeframe_operator"]
    mss_tfs = list(col["mss_timeframes"])
    mss_rule = col["mss_reference_rule"]
    c03_res = resolve_conflict(resolutions, "C03_MSS_TIMEFRAME_OP")
    mss_op, c03_error = _effective_mss_timeframe_policy(mss_tfs, mss_op, c03_res)
    c06_error, pivot_k, explicit_lvl, explicit_id = _mss_reference_config(mss_rule)
    c14_res = resolve_conflict(resolutions, "C14_MODULE_03_VS_05_ORDER")
    c14_error = None if c14_res == "NON_CIRCULAR_SHIFT_COMPLETES_COLLECTION_THEN_VALIDATES_DELIVERY" else (
        "C14_MODULE_03_VS_05_ORDER unresolved: explicit Sweep -> Displacement -> post-sweep Shift policy required"
    )

    shift_by_tf: dict[str, dict] = {}
    if c03_error:
        shift_status = "CONFLICT_UNRESOLVED"
        shift_confirmed = False
        shift_ts = None
        winning_break = None
        shift_detail = c03_error
    elif c06_error:
        shift_status = "CONFLICT_UNRESOLVED"
        shift_confirmed = False
        shift_ts = None
        winning_break = None
        shift_detail = c06_error
    elif type4_trap_active:
        shift_status = "FAIL"
        shift_confirmed = False
        shift_ts = None
        winning_break = None
        shift_detail = "Type 4 CHoCH Trap rejected as valid MSS"
    elif not sweep_res["confirmed"]:
        shift_status = "PENDING"
        shift_confirmed = False
        shift_ts = None
        winning_break = None
        shift_detail = "waiting for Step 1 SWEEP before evaluating post-sweep shift"
    else:
        z_lo = to_decimal(lv["real_zone_low"])
        z_hi = to_decimal(lv["real_zone_high"])
        raw_disp_def = col["displacement_definition"]
        disp_def = raw_disp_def if _displacement_config_error(raw_disp_def) is None else None
        req_disp = bool(col["structure_shift_definition"].get("require_displacement", True))

        tf_hits = []
        tf_passes = 0
        no_protected_tfs: list[str] = []
        swing_mode = mss_rule.get("swing_mode")
        for tf in mss_tfs:
            tb = bars_by_tf.get(tf) or []
            ref_lvl, ref_id = explicit_lvl, explicit_id
            if ref_lvl is None and swing_mode == "APPROACH_EXTREME_SWING":
                ap = find_approach_swing(tb, side, z_lo, z_hi, k=pivot_k, since_ms=ident["created_at_ms"],
                                         before_ms=sweep_res["sweep_ts_ms"])
                if ap is not None:
                    ref_lvl, ref_id = ap.level, ap.swing_id
            elif ref_lvl is None and swing_mode == "PROTECTED_SWING":
                ps = find_protected_swing(tb, side, k=pivot_k, since_ms=ident["created_at_ms"],
                                          before_ms=sweep_res["sweep_ts_ms"])
                if ps is None:
                    # Fail closed: no confirmed protected swing before the sweep = no MSS reference
                    # on this timeframe (never fall back to an implicit pivot or explicit override).
                    no_protected_tfs.append(tf)
                    shift_by_tf[tf] = {"passed": False, "break": None}
                    continue
                ref_lvl, ref_id = ps.level, ps.swing_id
            st = detect_structure_events(
                tb, k=pivot_k, setup_side=side,
                collection_ts_ms=sweep_res["sweep_ts_ms"],
                disp_def=disp_def,
                explicit_reference_level=ref_lvl,
                explicit_reference_id=ref_id,
                require_displacement=req_disp,
                lure_bar_ids=lures,
            )
            valid = st["valid_mss"]
            if valid:
                tf_passes += 1
                chosen = valid[-1]
                tf_hits.append(chosen)
                shift_by_tf[tf] = {"passed": True, "break": chosen.to_dict(digits)}
            else:
                shift_by_tf[tf] = {"passed": False, "break": None}

        if mss_op == "ALL_OF":
            shift_confirmed = (tf_passes == len(mss_tfs) and tf_passes > 0)
        elif mss_op == "ANY_OF":
            shift_confirmed = (tf_passes > 0)
        else:
            shift_confirmed = False

        if shift_confirmed:
            winning_break = max(tf_hits, key=lambda e: e.confirmation_timestamp)
            shift_ts = winning_break.confirmation_timestamp
            shift_status = "PASS"
            shift_detail = (
                f"post-sweep {winning_break.break_type} on {winning_break.reference_timeframe} "
                f"closed @ {winning_break.break_candle_close} beyond {winning_break.reference_swing_id}"
            )
        else:
            winning_break = None
            shift_ts = None
            shift_status = "PENDING"
            shift_detail = f"awaiting post-sweep MSS ({mss_op} across {mss_tfs})"
            if no_protected_tfs:
                shift_detail += (
                    "; PROTECTED_SWING: no confirmed protected swing before sweep on "
                    + ", ".join(no_protected_tfs)
                )

    # Strict chronological ordering guard: Step 1 -> Step 2 -> Step 3
    steps_met = sum((
        1 if sweep_res["confirmed"] else 0,
        1 if disp_res["confirmed"] else 0,
        1 if shift_confirmed else 0,
    ))
    order_ok = True
    if steps_met == 3:
        order_ok = sweep_res["sweep_ts_ms"] <= disp_res["displacement_ts_ms"] <= shift_ts
        if mss_op == "ALL_OF" and not all(
            hit.confirmation_timestamp >= disp_res["displacement_ts_ms"] for hit in tf_hits
        ):
            order_ok = False

    # Grade classification (A/B/C/D)
    c09_res = resolve_conflict(resolutions, "C09_CONVICTION_B_HTF_ALIGNMENT")
    if steps_met == 3 and order_ok:
        # None is UNKNOWN, not a False opposing fact and never an A upgrade.
        grade = "A" if htf_aligned is True else "B"
    elif steps_met == 2:
        grade = "C"
    else:
        grade = "D"

    any_conflict = c14_error is not None or any(
        s == "CONFLICT_UNRESOLVED" for s in (sweep_res["status"], disp_res["status"], shift_status)
    )
    if any_conflict:
        overall = "CONFLICT_UNRESOLVED"
        authorized = False
        policy_errors = [c03_error, c06_error, c14_error]
        reason = next((detail for detail in policy_errors if detail), None) or next(
            d for s, d in (
                (sweep_res["status"], sweep_res["detail"]),
                (disp_res["status"], disp_res["detail"]),
                (shift_status, shift_detail),
            ) if s == "CONFLICT_UNRESOLVED"
        )
    elif grade == "A":
        overall = "PASS"
        authorized = True
        reason = "Collection Grade A (3/3 ordered + HTF aligned)"
    elif grade == "B":
        if htf_aligned is None:
            # Unknown/neutral/missing evidence cannot be authorized by C09's
            # conflict allowance. Keep the setup re-evaluable rather than turning
            # absent evidence into either a PASS or an affirmative FAIL.
            overall = UNKNOWN
            authorized = False
            reason = "Collection Grade B pending: HTF alignment is UNKNOWN (missing or non-directional evidence)"
        elif c09_res == "ALLOW_CONFLICTED_HTF_WITH_GRADE_B":
            overall = "PASS"
            authorized = True
            reason = "Collection Grade B (3/3 ordered; HTF non-aligned explicitly allowed via C09)"
        elif c09_res == "REQUIRE_HTF_ALIGNMENT_FOR_B":
            overall = "FAIL"
            authorized = False
            reason = "Collection Grade B blocked: C09 requires HTF alignment"
        else:
            overall = "CONFLICT_UNRESOLVED"
            authorized = False
            reason = "C09_CONVICTION_B_HTF_ALIGNMENT unresolved: Grade B without HTF alignment is fail-closed"
    elif not order_ok:
        overall = "FAIL"
        authorized = False
        reason = "Collection elements occurred out of required Sweep -> Displacement -> Shift order"
    else:
        overall = "PENDING" if steps_met < 3 else "FAIL"
        authorized = False
        reason = f"Collection Grade {grade} ({steps_met}/3) — only A/B with 3/3 are authorized"

    collection_ts = None
    if authorized and shift_ts is not None:
        collection_ts = max(sweep_res["sweep_ts_ms"], disp_res["displacement_ts_ms"], shift_ts)

    return {
        "status": overall,
        "authorized": authorized,
        "grade": grade,
        "steps_met": steps_met,
        "order_ok": order_ok,
        "order_policy": {
            "conflict_id": "C14_MODULE_03_VS_05_ORDER",
            "resolution": c14_res,
            "status": "CONFLICT_UNRESOLVED" if c14_error else (
                "FAIL" if steps_met == 3 and not order_ok else ("PENDING" if steps_met < 3 else "PASS")
            ),
            "detail": c14_error or (
                "awaiting required Sweep -> Displacement -> post-sweep Shift sequence"
                if steps_met < 3 else (
                    "observed order violates Sweep -> Displacement -> post-sweep Shift"
                    if not order_ok else "required order confirmed: Sweep -> Displacement -> post-sweep Shift"
                )
            ),
        },
        "reason": reason,
        "collection_ts_ms": collection_ts,
        "sweep_extreme": str(sweep_extreme) if sweep_extreme is not None else None,
        "sweep": {
            k: (str(v) if isinstance(v, Decimal) else v)
            for k, v in sweep_res.items() if k != "sweep_bar"
        },
        "displacement": disp_res,
        "structure_shift": {
            "status": shift_status,
            "confirmed": shift_confirmed,
            "timestamp_ms": shift_ts,
            "detail": shift_detail,
            "by_tf": shift_by_tf,
            "winning_break": winning_break.to_dict(digits) if winning_break else None,
        },
    }
