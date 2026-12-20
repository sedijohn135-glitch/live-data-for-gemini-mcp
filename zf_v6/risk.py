"""Phase 13: Exact Decimal SL, TP, Live Spread, and Live RR validation engine.

Hard rules:
- Preserves Gemini's exact structural SL and TP1/TP2/TP3 unless explicit recalculation rule applies.
- NEVER tightens SL or widens TP artificially to force RR compliance.
- Calculates live RR strictly from executable quote: ASK for BUY/LONG, BID for SELL/SHORT.
- Enforces dynamic ADDITIONS 3 Rule 5 SL rules for BTCUSD and XAUUSD.
- Respects unresolved strategy conflicts C01 (1:3 vs 1:2 RR), C11 (PDA vs sweep SL), C13 (XAUUSD pip size).
"""
from decimal import Decimal

from .conflicts import resolve_conflict
from .decimal_utils import SymbolSpec, fmt_price, fmt_ratio, to_decimal
from .market_feed import Tick, executable_quote


def evaluate_risk_and_rr(
    contract: dict,
    tick: Tick,
    spec: SymbolSpec,
    *,
    sweep_extreme: Decimal | None = None,
) -> dict:
    """Validate executable quote, spread, SL protection, dynamic SL rules, and live RR."""
    ident = contract["identity"]
    lv = contract["original_levels"]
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
    dol = to_decimal(contract["ilos_context"]["current_dol"]["level"])

    # Live risk & RR computed strictly from executable ASK (BUY) / BID (SELL)
    risk = (exec_price - sl) * s
    if risk <= 0:
        return {
            "status": "FAIL",
            "executable_price": fmt_price(exec_price, spec.digits),
            "quote_side": quote_side,
            "spread": fmt_price(spread, spec.digits),
            "spread_ok": spread_ok,
            "sl": fmt_price(sl, spec.digits),
            "sl_ok": False,
            "live_rr_tp1": None,
            "live_rr_target": None,
            "live_rr_formatted": "—",
            "reason": f"SL {fmt_price(sl, spec.digits)} already breached or on wrong side of live {quote_side} {fmt_price(exec_price, spec.digits)}",
        }

    rr_tp1 = ((tp1 - exec_price) * s) / risk
    rr_tp2 = (((tp2 - exec_price) * s) / risk) if tp2 is not None else None
    rr_tp3 = (((tp3 - exec_price) * s) / risk) if tp3 is not None else None
    rr_dol = ((dol - exec_price) * s) / risk

    # Check C11: SL placement beyond sweep/trap extreme vs PDA only
    c11 = resolve_conflict(resolutions, "C11_SL_BEYOND_PDA_VS_SWEEP")
    sl_ok = True
    sl_issues: list[str] = []
    if c11 is None:
        sl_ok = False
        sl_issues.append("C11_SL_BEYOND_PDA_VS_SWEEP unresolved")
    elif c11 == "BEYOND_TRAP_SWEEP_EXTREME_PLUS_SPREAD" and sweep_extreme is not None:
        # Must sit strictly beyond sweep extreme + live spread buffer
        min_safe_sl = (sweep_extreme - spread) if s > 0 else (sweep_extreme + spread)
        if (sl >= min_safe_sl) if s > 0 else (sl <= min_safe_sl):
            sl_ok = False
            sl_issues.append(
                f"SL {fmt_price(sl, spec.digits)} does not clear sweep extreme "
                f"{fmt_price(sweep_extreme, spec.digits)} + spread {fmt_price(spread, spec.digits)}"
            )

    # ADDITIONS 3 Rule 5 dynamic SL sanity from skill/master-v6/SKILL.md lines 118-119:
    # - XAUUSD: standard 10-20 pip (expansion up to 25-30 pip or beyond trap extreme w/ explicit reason; C13 pip unit!)
    # - BTCUSD: standard $50-$150 in calm markets; expansion up to 0.5%-1.2% of price w/ explicit reason
    #   beyond trap/pool extreme + spread while preserving RR >= 1:2.
    sl_override_reason = lv.get("sl_override_reason")
    if symbol.startswith("BTC"):
        pct_cap = exec_price * Decimal("0.012")  # 1.2% max volatility expansion ceiling
        if risk < Decimal("50"):
            sl_issues.append(f"BTCUSD SL distance ${risk:.2f} below ADDITIONS 3 Rule 5 min $50")
            sl_ok = False
        elif risk > pct_cap:
            sl_issues.append(
                f"BTCUSD SL distance ${risk:.2f} exceeds ADDITIONS 3 Rule 5 1.2% ceiling (${pct_cap:.2f})"
            )
            sl_ok = False
        elif risk > Decimal("150") and not sl_override_reason:
            sl_issues.append(
                f"BTCUSD SL distance ${risk:.2f} > $150 standard requires explicit sl_override_reason "
                "(volatility/trap extreme + spread, within 0.5%-1.2%)"
            )
            sl_ok = False
    elif symbol == "XAUUSD":
        c13 = resolve_conflict(resolutions, "C13_XAUUSD_PIP_SIZE")
        if c13 is None:
            sl_issues.append("C13_XAUUSD_PIP_SIZE unresolved: confirm IC Markets gold pip size ($0.10 vs $1.00)")
            sl_ok = False
        else:
            pip_size = spec.pip_size if c13 == "BROKER_PIP_POSITION" else (
                Decimal("0.10") if c13 == "XAU_PIP_0_10" else Decimal("1.00")
            )
            sl_pips = risk / pip_size
            if sl_pips < Decimal("10"):
                sl_issues.append(f"XAUUSD SL {sl_pips:.1f} pips below ADDITIONS 3 min 10 pips")
                sl_ok = False
            elif sl_pips > Decimal("30"):
                sl_issues.append(f"XAUUSD SL {sl_pips:.1f} pips exceeds ADDITIONS 3 expansion max 30 pips")
                sl_ok = False
            elif sl_pips > Decimal("20") and not sl_override_reason:
                sl_issues.append(f"XAUUSD SL {sl_pips:.1f} pips > 20 pips requires explicit sl_override_reason")
                sl_ok = False

    # Check C01: minimum RR conflict (1:3 vs 1:2) + provisional dual-target evaluation
    c01 = resolve_conflict(resolutions, "C01_MIN_RR")
    min_rr_raw = fg.get("minimum_rr")
    rr_target_key = fg.get("minimum_rr_target", "UNRESOLVED")
    rr_target_map = {"TP1": rr_tp1, "TP2": rr_tp2, "TP3": rr_tp3, "DOL": rr_dol}
    rr_measured = rr_target_map.get(rr_target_key)
    dual_cfg = fg.get("dual_target_rr")
    dual_eval = {
        "tp1_rr": str(rr_tp1.quantize(Decimal("0.01"))),
        "dol_rr": str(rr_dol.quantize(Decimal("0.01"))),
        "tp1_min_2_ok": rr_tp1 >= Decimal("2.0"),
        "dol_min_3_ok": rr_dol >= Decimal("3.0"),
        "pure_07a_tp1_3_ok": rr_tp1 >= Decimal("3.0"),
        "pure_07d_tp1_2_ok": rr_tp1 >= Decimal("2.0"),
    }

    if c01 is None:
        rr_status = "CONFLICT_UNRESOLVED"
        rr_reason = "C01_MIN_RR unresolved: specify 1:3 vs 1:2 vs DUAL_TP1_2_DOL_3 and target (TP1/TP2/DOL)"
    elif c01 == "DUAL_TP1_2_DOL_3":
        tp1_min = Decimal(str((dual_cfg or {}).get("tp1_min_rr", "2.0")))
        dol_min = Decimal(str((dual_cfg or {}).get("dol_min_rr", "3.0")))
        ok_tp1 = rr_tp1 >= tp1_min
        ok_dol = rr_dol >= dol_min
        if ok_tp1 and ok_dol:
            rr_status = "PASS"
            rr_reason = f"dual-target RR PASS: TP1={fmt_ratio(rr_tp1)}>={fmt_ratio(tp1_min)} AND DOL={fmt_ratio(rr_dol)}>={fmt_ratio(dol_min)}"
        else:
            rr_status = "FAIL"
            rr_reason = f"dual-target RR FAIL: TP1={fmt_ratio(rr_tp1)} (min {fmt_ratio(tp1_min)}), DOL={fmt_ratio(rr_dol)} (min {fmt_ratio(dol_min)})"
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
            rr_reason = f"live RR on {rr_target_key} = {fmt_ratio(rr_measured)} >= {fmt_ratio(min_rr)}"
        else:
            rr_status = "FAIL"
            rr_reason = f"live RR on {rr_target_key} = {fmt_ratio(rr_measured)} < {fmt_ratio(min_rr)} (never distort SL/TP)"

    if not spread_ok:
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
        "quote_side": quote_side,
        "spread": fmt_price(spread, spec.digits),
        "spread_ok": spread_ok,
        "sl": fmt_price(sl, spec.digits),
        "sl_ok": sl_ok,
        "sl_issues": sl_issues,
        "risk_distance": fmt_price(risk, spec.digits),
        "tp1": fmt_price(tp1, spec.digits),
        "tp2": fmt_price(tp2, spec.digits) if tp2 is not None else None,
        "tp3": fmt_price(tp3, spec.digits) if tp3 is not None else None,
        "live_rr_tp1": str(rr_tp1.quantize(Decimal("0.01"))),
        "live_rr_tp2": str(rr_tp2.quantize(Decimal("0.01"))) if rr_tp2 is not None else None,
        "live_rr_tp3": str(rr_tp3.quantize(Decimal("0.01"))) if rr_tp3 is not None else None,
        "live_rr_dol": str(rr_dol.quantize(Decimal("0.01"))),
        "dual_target_comparison": dual_eval,
        "live_rr_target": str(rr_measured.quantize(Decimal("0.01"))) if rr_measured is not None else None,
        "live_rr_target_label": rr_target_key,
        "live_rr_formatted": fmt_ratio(rr_measured if rr_measured is not None else rr_tp1),
        "reason": reason,
    }
