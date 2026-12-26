"""Phase 13 / 5B.8: Exact Decimal SL, TP, Live Spread, Cost Separation & Live RR Engine.

Hard rules:
- Preserves Gemini's exact structural SL and TP1/TP2/TP3; NEVER distorts SL/TP to force RR.
- Calculates live RR strictly from executable quote: ASK for BUY/LONG, BID for SELL/SHORT.
- Authorizes strictly on UNROUNDED Decimal ratios (display rounding ROUND_DOWN NEVER promotes 1.999 -> 2.00!).
- Cross-field validation prevents unauthorized Main DOL substitution (e.g., TP3 replacing authorized objective).
- Separates gross RR from estimated net RR and marks unknown commission/slippage explicitly.
- Zero double-counting of spread (entry/exit quote-side already reflects bid-ask spread!).
"""
from decimal import Decimal, ROUND_DOWN

from .conflicts import resolve_conflict
from .decimal_utils import XAUUSD_SL_PIP_SIZE, SymbolSpec, fmt_price, fmt_ratio, to_decimal
from .market_feed import Tick, executable_quote

DISPLAY_ROUNDING = "ROUND_DOWN"
AUTH_COMPARISON = "UNROUNDED_DECIMAL"

# Authorized XAUUSD-only SL policy. The pip unit is deliberately independent of
# SymbolSpec.pip_size: broker pip_position controls display/tick conversion, not
# the fixed gold SL unit (1 SL pip = 0.10 price units = $0.10 for XAUUSD).
XAUUSD_SL_MIN_PIPS = Decimal("30")
XAUUSD_SL_MAX_PIPS = Decimal("60")
XAUUSD_SL_MIN_USD = XAUUSD_SL_PIP_SIZE * XAUUSD_SL_MIN_PIPS
XAUUSD_SL_MAX_USD = XAUUSD_SL_PIP_SIZE * XAUUSD_SL_MAX_PIPS


def _fmt_rr_down(val: Decimal | None) -> str | None:
    if val is None:
        return None
    return str(val.quantize(Decimal("0.01"), rounding=ROUND_DOWN))


def evaluate_risk_and_rr(
    contract: dict,
    tick: Tick,
    spec: SymbolSpec,
    *,
    sweep_extreme: Decimal | None = None,
    commission_per_unit: Decimal | None = None,
    slippage_price_units: Decimal | None = None,
) -> dict:
    """Validate executable quote, spread, SL protection, cross-field objective integrity, and live RR."""
    ident = contract["identity"]
    lv = contract["original_levels"]
    ilos = contract["ilos_context"]
    fg = contract["final_gates"]
    resolutions = contract.get("conflict_resolutions")
    side = ident["side"]
    s = 1 if side == "LONG" else -1
    symbol = spec.symbol

    exec_price, quote_side = executable_quote(side, tick)
    spread = tick.spread
    max_spread = to_decimal(fg["maximum_spread"])
    spread_ok = Decimal("0") <= spread <= max_spread

    sl = to_decimal(lv["structural_sl"])
    tp1 = to_decimal(lv["tp1"])
    tp2 = to_decimal(lv["tp2"]) if lv.get("tp2") is not None else None
    tp3 = to_decimal(lv["tp3"]) if lv.get("tp3") is not None else None

    # Resolve Main DOL strictly from authorized institutional objective (NOT by TP index or largest reward!)
    scen_obj = ilos.get("scenario_objective") or ilos["current_dol"]
    orig_obj = ilos.get("original_primary_objective") or ilos["primary_liquidity_objective"]
    dol = to_decimal(ilos["current_dol"]["level"])

    # Cross-field objective / target integrity validation (Phase 5B.8)
    cross_field_issues: list[str] = []
    if to_decimal(scen_obj["level"]) != dol:
        cross_field_issues.append(
            f"OBJECTIVE_MISMATCH: current_dol {dol} != authorized scenario_objective {scen_obj['level']}"
        )
    # Prevent choosing a more distant DOL purely to inflate RR beyond the scenario objective
    if (dol > to_decimal(scen_obj["level"]) if s > 0 else dol < to_decimal(scen_obj["level"])):
        cross_field_issues.append(
            f"UNAUTHORIZED_DOL_EXTENSION: current_dol {dol} extends beyond authorized objective {scen_obj['level']}"
        )
    if ilos["current_dol"]["side"] != ("BSL" if s > 0 else "SSL"):
        cross_field_issues.append(
            f"OBJECTIVE_SIDE_MISMATCH: current_dol side {ilos['current_dol']['side']} incompatible with {side}"
        )
    if tp2 is not None and ((tp2 <= tp1) if s > 0 else (tp2 >= tp1)):
        cross_field_issues.append(f"TP_ORDER_INVALID: tp2 {tp2} not beyond tp1 {tp1}")
    if tp3 is not None and tp2 is not None and ((tp3 <= tp2) if s > 0 else (tp3 >= tp2)):
        cross_field_issues.append(f"TP_ORDER_INVALID: tp3 {tp3} not beyond tp2 {tp2}")

    # Live risk & RR computed strictly from executable ASK (BUY) / BID (SELL) — NEVER projected_entry!
    risk = (exec_price - sl) * s
    if risk <= 0:
        return {
            "status": "FAIL",
            "executable_price": fmt_price(exec_price, spec.digits),
            "quote_side": quote_side,
            "projected_entry_used": False,
            "spread": fmt_price(spread, spec.digits),
            "spread_ok": spread_ok,
            "sl": fmt_price(sl, spec.digits),
            "sl_ok": False,
            "main_dol": fmt_price(dol, spec.digits),
            "original_primary_objective": fmt_price(to_decimal(orig_obj["level"]), spec.digits),
            "live_rr_tp1": None,
            "live_rr_target": None,
            "live_rr_formatted": "—",
            "cross_field_issues": cross_field_issues,
            "reason": f"SL {fmt_price(sl, spec.digits)} already breached or on wrong side of live {quote_side} {fmt_price(exec_price, spec.digits)}",
        }

    rew_tp1 = (tp1 - exec_price) * s
    rew_tp2 = ((tp2 - exec_price) * s) if tp2 is not None else None
    rew_tp3 = ((tp3 - exec_price) * s) if tp3 is not None else None
    rew_dol = (dol - exec_price) * s

    # Unrounded exact Decimal gross RR (used for ALL gate comparisons!)
    rr_tp1 = rew_tp1 / risk
    rr_tp2 = (rew_tp2 / risk) if rew_tp2 is not None else None
    rr_tp3 = (rew_tp3 / risk) if rew_tp3 is not None else None
    rr_dol = rew_dol / risk

    # Estimated net RR (trading costs) — NEVER invent commission or slippage!
    # Entry spread is NOT subtracted again because entry uses ASK (BUY) / BID (SELL).
    # Exit slippage / commission are applied ONLY if explicitly supplied.
    has_comm = commission_per_unit is not None
    has_slip = slippage_price_units is not None
    if has_comm or has_slip:
        extra_cost = (commission_per_unit or Decimal("0")) + (slippage_price_units or Decimal("0"))
        adj_risk = risk + extra_cost
        est_net = {
            "tp1": str(((rew_tp1 - extra_cost) / adj_risk).quantize(Decimal("0.01"), rounding=ROUND_DOWN)),
            "tp2": str(((rew_tp2 - extra_cost) / adj_risk).quantize(Decimal("0.01"), rounding=ROUND_DOWN)) if rew_tp2 is not None else None,
            "tp3": str(((rew_tp3 - extra_cost) / adj_risk).quantize(Decimal("0.01"), rounding=ROUND_DOWN)) if rew_tp3 is not None else None,
            "main_dol": str(((rew_dol - extra_cost) / adj_risk).quantize(Decimal("0.01"), rounding=ROUND_DOWN)),
        }
        cost_status = "ESTIMATED_WITH_SUPPLIED_COSTS"
    else:
        est_net = {"tp1": None, "tp2": None, "tp3": None, "main_dol": None}
        cost_status = "UNAVAILABLE_UNKNOWN_COMMISSION_SLIPPAGE"

    # Check C11: SL placement beyond sweep/trap extreme vs PDA only
    c11 = resolve_conflict(resolutions, "C11_SL_BEYOND_PDA_VS_SWEEP")
    sl_ok = True
    sl_issues: list[str] = []
    if c11 is None:
        sl_ok = False
        sl_issues.append("C11_SL_BEYOND_PDA_VS_SWEEP unresolved")
    elif c11 == "BEYOND_TRAP_SWEEP_EXTREME_PLUS_SPREAD" and sweep_extreme is not None:
        min_safe_sl = (sweep_extreme - spread) if s > 0 else (sweep_extreme + spread)
        if (sl >= min_safe_sl) if s > 0 else (sl <= min_safe_sl):
            sl_ok = False
            sl_issues.append(
                f"SL {fmt_price(sl, spec.digits)} does not clear sweep extreme "
                f"{fmt_price(sweep_extreme, spec.digits)} + spread {fmt_price(spread, spec.digits)}"
            )

    # ADDITIONS 3 Rule 5 dynamic SL sanity
    sl_override_reason = lv.get("sl_override_reason")
    if symbol.startswith("BTC"):
        pct_cap = exec_price * Decimal("0.012")
        if risk < Decimal("50"):
            sl_issues.append(f"BTCUSD SL distance ${risk:.2f} below ADDITIONS 3 Rule 5 min $50")
            sl_ok = False
        elif risk > pct_cap:
            sl_issues.append(f"BTCUSD SL distance ${risk:.2f} exceeds ADDITIONS 3 Rule 5 1.2% ceiling (${pct_cap:.2f})")
            sl_ok = False
        elif risk > Decimal("150") and not sl_override_reason:
            sl_issues.append(
                f"BTCUSD SL distance ${risk:.2f} > $150 standard requires explicit sl_override_reason "
                "(volatility/trap extreme + spread, within 0.5%-1.2%)"
            )
            sl_ok = False
    elif symbol == "XAUUSD":
        # C13 remains a required compatibility declaration, but no declared label or
        # broker pip_position can change the authorized fixed SL-pip conversion.
        c13 = resolve_conflict(resolutions, "C13_XAUUSD_PIP_SIZE")
        if c13 is None:
            sl_issues.append("C13_XAUUSD_PIP_SIZE unresolved: confirm fixed XAUUSD SL pip $0.10")
            sl_ok = False
        elif c13 == "XAU_PIP_1_00":
            # Deprecated contradictory label: retain schema compatibility, but never
            # silently treat it as authorization for a different SL dollar policy.
            sl_issues.append("C13_XAUUSD_PIP_SIZE XAU_PIP_1_00 is deprecated; fixed SL pip is $0.10")
            sl_ok = False
        else:
            sl_pips = risk / XAUUSD_SL_PIP_SIZE
            if risk < XAUUSD_SL_MIN_USD:
                sl_issues.append(
                    f"XAUUSD SL {sl_pips:.1f} pips (${risk:.2f}) below 30 pips ($3.00) minimum"
                )
                sl_ok = False
            elif risk > XAUUSD_SL_MAX_USD:
                sl_issues.append(
                    f"XAUUSD SL {sl_pips:.1f} pips (${risk:.2f}) above 60 pips ($6.00) maximum"
                )
                sl_ok = False
            # Never widen/narrow structural_sl to fit. An override reason cannot
            # authorize a distance outside this inclusive range.

    # Check C01: UNROUNDED Decimal gate comparisons!
    c01 = resolve_conflict(resolutions, "C01_MIN_RR")
    min_rr_raw = fg.get("minimum_rr")
    rr_target_key = fg.get("minimum_rr_target", "UNRESOLVED")
    rr_target_map = {"TP1": rr_tp1, "TP2": rr_tp2, "TP3": rr_tp3, "DOL": rr_dol}
    rr_measured = rr_target_map.get(rr_target_key)
    dual_cfg = fg.get("dual_target_rr")
    dual_eval = {
        "tp1_rr_exact": str(rr_tp1),
        "dol_rr_exact": str(rr_dol),
        "tp1_rr": _fmt_rr_down(rr_tp1),
        "dol_rr": _fmt_rr_down(rr_dol),
        "tp1_min_2_ok": rr_tp1 >= Decimal("2.0"),
        "dol_min_3_ok": rr_dol >= Decimal("3.0"),
        "pure_07a_tp1_3_ok": rr_tp1 >= Decimal("3.0"),
        "pure_07d_tp1_2_ok": rr_tp1 >= Decimal("2.0"),
        "comparison_mode": AUTH_COMPARISON,
        "display_rounding": DISPLAY_ROUNDING,
    }

    if c01 is None:
        rr_status = "CONFLICT_UNRESOLVED"
        rr_reason = "C01_MIN_RR unresolved: specify 1:3 vs 1:2 vs DUAL_TP1_2_DOL_3 and target (TP1/TP2/DOL)"
    elif c01 == "DUAL_TP1_2_DOL_3":
        tp1_min = Decimal(str((dual_cfg or {}).get("tp1_min_rr", "2.0")))
        dol_min = Decimal(str((dual_cfg or {}).get("dol_min_rr", "3.0")))
        ok_tp1 = rr_tp1 >= tp1_min      # STRICT UNROUNDED DECIMAL!
        ok_dol = rr_dol >= dol_min      # STRICT UNROUNDED DECIMAL!
        if ok_tp1 and ok_dol:
            rr_status = "PASS"
            rr_reason = (
                f"dual-target RR PASS (unrounded): TP1={_fmt_rr_down(rr_tp1)}>={tp1_min} "
                f"AND MainDOL({fmt_price(dol, spec.digits)})={_fmt_rr_down(rr_dol)}>={dol_min}"
            )
        else:
            rr_status = "FAIL"
            rr_reason = (
                f"dual-target RR FAIL (unrounded): TP1={_fmt_rr_down(rr_tp1)} (min {tp1_min}), "
                f"MainDOL({fmt_price(dol, spec.digits)})={_fmt_rr_down(rr_dol)} (min {dol_min})"
            )
        rr_measured = rr_tp1
        rr_target_key = "TP1+DOL"
    elif min_rr_raw is None or rr_target_key == "UNRESOLVED":
        rr_status = "CONFLICT_UNRESOLVED"
        rr_reason = "C01_MIN_RR unresolved: specify minimum_rr and minimum_rr_target (TP1/TP2/DOL)"
    elif rr_measured is None:
        rr_status = "FAIL"
        rr_reason = f"minimum_rr_target={rr_target_key} is missing on this setup"
    else:
        min_rr = Decimal(str(min_rr_raw))
        if rr_measured >= min_rr:
            rr_status = "PASS"
            rr_reason = f"live RR on {rr_target_key} = {_fmt_rr_down(rr_measured)} >= {min_rr} (unrounded)"
        else:
            rr_status = "FAIL"
            rr_reason = f"live RR on {rr_target_key} = {_fmt_rr_down(rr_measured)} < {min_rr} (unrounded; never distort SL/TP)"

    if cross_field_issues:
        overall = "FAIL"
        reason = "; ".join(cross_field_issues)
    elif not spread_ok:
        overall = "FAIL"
        reason = f"spread {fmt_price(spread, spec.digits)} exceeds maximum_spread {fmt_price(max_spread, spec.digits)}"
    elif any("unresolved" in i for i in sl_issues) or rr_status == "CONFLICT_UNRESOLVED":
        overall = "CONFLICT_UNRESOLVED"
        reason = "; ".join([i for i in sl_issues if "unresolved" in i] + ([rr_reason] if rr_status == "CONFLICT_UNRESOLVED" else []))
    elif not sl_ok:
        overall = "FAIL"
        reason = "; ".join(sl_issues)
    elif rr_status != "PASS":
        overall = "FAIL"
        reason = rr_reason
    else:
        overall = "PASS"
        reason = f"{rr_reason}; spread {fmt_price(spread, spec.digits)} OK; SL protected"

    return {
        "status": overall,
        "executable_price": fmt_price(exec_price, spec.digits),
        "selected_entry_price": fmt_price(exec_price, spec.digits),
        "quote_side": quote_side,
        "bid": fmt_price(tick.bid, spec.digits),
        "ask": fmt_price(tick.ask, spec.digits),
        "spread": fmt_price(spread, spec.digits),
        "spread_ok": spread_ok,
        "projected_entry_used": False,
        "sl": fmt_price(sl, spec.digits),
        "structural_sl": fmt_price(sl, spec.digits),
        "sl_ok": sl_ok,
        "sl_issues": sl_issues,
        "risk_distance": fmt_price(risk, spec.digits),
        "tp1": fmt_price(tp1, spec.digits),
        "tp2": fmt_price(tp2, spec.digits) if tp2 is not None else None,
        "tp3": fmt_price(tp3, spec.digits) if tp3 is not None else None,
        "main_dol": fmt_price(dol, spec.digits),
        "original_primary_objective": fmt_price(to_decimal(orig_obj["level"]), spec.digits),
        "reward_distances": {
            "tp1": fmt_price(rew_tp1, spec.digits),
            "tp2": fmt_price(rew_tp2, spec.digits) if rew_tp2 is not None else None,
            "tp3": fmt_price(rew_tp3, spec.digits) if rew_tp3 is not None else None,
            "main_dol": fmt_price(rew_dol, spec.digits),
        },
        "gross_rr_per_target": {
            "tp1": str(rr_tp1),
            "tp2": str(rr_tp2) if rr_tp2 is not None else None,
            "tp3": str(rr_tp3) if rr_tp3 is not None else None,
            "main_dol": str(rr_dol),
        },
        "estimated_net_rr_per_target": est_net,
        "cost_assumptions": cost_status,
        "commission_model": "SUPPLIED" if has_comm else "UNKNOWN_NOT_INVENTED",
        "slippage_assumption": "SUPPLIED" if has_slip else "UNKNOWN_NOT_INVENTED",
        "spread_handling": "EMBEDDED_IN_EXECUTABLE_QUOTE_SIDE_NO_DOUBLE_COUNT",
        "rounding_policy": {"authorization": AUTH_COMPARISON, "display": DISPLAY_ROUNDING},
        "cross_field_issues": cross_field_issues,
        "live_rr_tp1": _fmt_rr_down(rr_tp1),
        "live_rr_tp2": _fmt_rr_down(rr_tp2),
        "live_rr_tp3": _fmt_rr_down(rr_tp3),
        "live_rr_dol": _fmt_rr_down(rr_dol),
        "dual_target_comparison": dual_eval,
        "live_rr_target": _fmt_rr_down(rr_measured),
        "live_rr_target_label": rr_target_key,
        "live_rr_formatted": f"1:{_fmt_rr_down(rr_measured if rr_measured is not None else rr_tp1)}",
        "reason": reason,
    }
