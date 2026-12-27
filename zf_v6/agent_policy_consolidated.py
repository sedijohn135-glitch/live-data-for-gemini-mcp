"""Consolidated agent policy evaluator — real callable gates over ONE immutable snapshot.

This module is the execution half of the agent policy consolidation (the registry is
zf_v6/agent_policy_registry.py, the shared snapshot + shadow comparison is zf_v6/agent_policy.py).

Design rules (see docs/AGENT_POLICY_CONSOLIDATION.md):
  * FEATURE PROVIDERS read ONLY from the already-built immutable feature snapshot
    (`features`) — never from live globals, never from a second market read. The snapshot is
    built once per evaluation and shared by every provider.
  * REQUIRED HARD GATES (G01..G28) consume the providers' real outputs plus the real
    reconciled agent outputs (`agent_res["reconciled"]`) already computed by
    zf_v6/agent_bridge.py. A gate returns PASS, FAIL or UNKNOWN. Missing data is UNKNOWN
    (fail closed): PENDING / UNSUPPORTED / CONFLICT_UNRESOLVED / BLOCK are NEVER PASS.
  * Role outcomes classify all 33 registry names honestly: only HARD_CANONICAL services map to a
    required gate; measure-only, disabled, soft-watch, post-signal and delegated roles are
    explicitly marked and NEVER counted as a veto and NEVER reported as a success.
  * The verdict is "ENTER NOW" only when EVERY required hard gate is PASS. It is a policy view
    consumed by unified_authority (which stays the single final decision authority, applies
    U32 outbox dedup before and U33 FinalInspector after, and alone emits REAL CONFIRMATION).
"""
from __future__ import annotations

from types import MappingProxyType

from .agent_policy_registry import (
    DISABLED,
    HARD_CANONICAL,
    MEASURE_ONLY,
    MERGED,
    SOFT_WATCH,
    export_policy_registry,
)

CONSOLIDATED_VERSION = "agent_policy_consolidated.v1"
PASS = "PASS"
FAIL = "FAIL"
UNKNOWN = "UNKNOWN"


def _cget(obj, *keys, default=None):
    cur = obj
    for k in keys:
        if cur is None:
            return default
        try:
            cur = cur[k]
        except (KeyError, IndexError, TypeError):
            return default
    return default if cur is None else cur


def _as_list(value) -> list:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


# ----------------------------------------------------------------------------------------
# 1. Feature providers — every value comes from the single immutable snapshot
# ----------------------------------------------------------------------------------------

def _p_atr(f):
    return {"M1": _cget(f, "atr", "M1"), "M5": _cget(f, "atr", "M5"), "period": _cget(f, "atr", "period")}


def _p_swings(f):
    return {tf: _cget(f, "swings", tf, "count") for tf in ("M1", "M5", "M15")}


def _p_sweep(f):
    return {"status": _cget(f, "sweep", "status"), "confirmed": _cget(f, "sweep", "confirmed"),
            "sweep_ts_ms": _cget(f, "sweep", "sweep_ts_ms")}


def _p_displacement(f):
    return {"status": _cget(f, "displacement", "status"), "confirmed": _cget(f, "displacement", "confirmed")}


def _p_fvg(f):
    return {"collection_status": _cget(f, "fvg", "collection_status"),
            "ifvg_status": _cget(f, "fvg", "ifvg_status"),
            "type4_trap_detected": bool(_cget(f, "fvg", "type4_trap_detected", default=False))}


def _p_mss(f):
    return {"status": _cget(f, "mss", "status"), "confirmed": _cget(f, "mss", "confirmed")}


def _p_spread(f):
    return {"value": _cget(f, "spread", "value"), "spread_ok": _cget(f, "spread", "spread_ok")}


def _p_liquidity_distances(f):
    return dict(_cget(f, "liquidity_distances", default={}) or {})


def _p_feed_health(f):
    return {"feed_reliable": _cget(f, "canonical", "feed_reliable"),
            "connected": _cget(f, "canonical", "connected"),
            "feed_issues": _as_list(_cget(f, "canonical", "feed_issues"))}


def _p_zone_touch(f):
    return {"zone_touched": _cget(f, "canonical", "zone_touched")}


def _p_session(f):
    return dict(_cget(f, "canonical", "session", default={}) or {})


def _p_invalidation(f):
    return dict(_cget(f, "canonical", "invalidation", default={}) or {})


def _p_ilos(f):
    return dict(_cget(f, "canonical", "ilos", default={}) or {})


def _p_trap(f):
    return dict(_cget(f, "canonical", "trap", default={}) or {})


def _p_collection(f):
    return dict(_cget(f, "canonical", "collection", default={}) or {})


def _p_ifvg(f):
    return dict(_cget(f, "canonical", "ifvg", default={}) or {})


def _p_pda(f):
    return dict(_cget(f, "canonical", "pda", default={}) or {})


def _p_model(f):
    return dict(_cget(f, "canonical", "model", default={}) or {})


def _p_risk(f):
    return dict(_cget(f, "canonical", "risk", default={}) or {})


def _p_model_filters(f):
    return dict(_cget(f, "canonical", "model_filters", default={}) or {})


def _p_contract(f):
    return dict(_cget(f, "canonical", "contract", default={}) or {})


def _p_live_htf(f):
    return dict(_cget(f, "canonical", "live_htf", default={}) or {})


def _p_timing(f):
    return {"now_ms": _cget(f, "canonical", "now_ms"),
            "confirmation_ts_ms": _cget(f, "canonical", "confirmation_ts_ms"),
            "quote_ts_ms": _cget(f, "canonical", "quote_ts_ms")}


def _p_contract_ast(f):
    return dict(_cget(f, "canonical", "ast", default={}) or {})


FEATURE_PROVIDERS = (
    ("atr", _p_atr),
    ("swings", _p_swings),
    ("sweep", _p_sweep),
    ("displacement", _p_displacement),
    ("fvg", _p_fvg),
    ("mss", _p_mss),
    ("spread", _p_spread),
    ("liquidity_distances", _p_liquidity_distances),
    ("feed_health", _p_feed_health),
    ("zone_touch", _p_zone_touch),
    ("session", _p_session),
    ("invalidation", _p_invalidation),
    ("ilos", _p_ilos),
    ("trap", _p_trap),
    ("collection", _p_collection),
    ("ifvg", _p_ifvg),
    ("pda", _p_pda),
    ("model", _p_model),
    ("risk", _p_risk),
    ("model_filters", _p_model_filters),
    ("contract", _p_contract),
    ("live_htf", _p_live_htf),
    ("timing", _p_timing),
    ("contract_ast", _p_contract_ast),
)

FEATURE_PROVIDER_NAMES = tuple(name for name, _fn in FEATURE_PROVIDERS)

_PROVIDER_CACHE: dict[int, tuple[object, MappingProxyType]] = {}


def _freeze(obj):
    if isinstance(obj, MappingProxyType):
        return obj
    if isinstance(obj, dict):
        return MappingProxyType({str(k): _freeze(v) for k, v in obj.items()})
    if isinstance(obj, (list, tuple)):
        return tuple(_freeze(v) for v in obj)
    return obj


def run_feature_providers(features) -> MappingProxyType:
    """Run every provider ONCE per immutable snapshot (cached by object identity)."""
    key = id(features)
    hit = _PROVIDER_CACHE.get(key)
    if hit is not None and hit[0] is features:
        return hit[1]
    out: dict[str, object] = {}
    for name, fn in FEATURE_PROVIDERS:
        try:
            out[name] = _freeze(fn(features))
        except Exception as exc:  # a failing provider yields NO data (fail closed), never a pass
            out[name] = _freeze({"_provider_error": f"{type(exc).__name__}: {exc}"})
    frozen = _freeze(out)
    if len(_PROVIDER_CACHE) >= 16:
        _PROVIDER_CACHE.clear()
    _PROVIDER_CACHE[key] = (features, frozen)
    return frozen


# ----------------------------------------------------------------------------------------
# 2. Required hard gates (consume provider outputs + real reconciled agent outputs)
# ----------------------------------------------------------------------------------------

def _norm(status, *, allow_na: bool = False) -> str:
    s = str(status or UNKNOWN)
    if s == PASS:
        return PASS
    if allow_na and s == "NOT_APPLICABLE":
        return PASS
    if s in (FAIL, "BLOCK", "UNSUPPORTED", "CONFLICT_UNRESOLVED", "PENDING"):
        return FAIL
    return UNKNOWN


def _rec(ctx, key: str) -> dict:
    rec = (ctx["agent_res"].get("reconciled") or {}).get(key)
    return rec if isinstance(rec, dict) else {}


def _g01_contract(p, ctx):
    c = p["contract"]
    has_i = bool(c.get("has_identity"))
    has_f = bool(c.get("has_final_gates"))
    has_e = bool(c.get("has_execution_model"))
    detail = f"identity={has_i} final_gates={has_f} execution_model={has_e}"
    if has_i and has_f and has_e:
        return PASS, detail
    if not has_i and not has_f and not has_e:
        return UNKNOWN, f"contract snapshot missing ({detail})"
    # A contract present but structurally incomplete is an explicit FAIL, never a silent pass.
    return FAIL, f"incomplete contract ({detail})"


def _g02_single_primary_model(p, ctx):
    sup = p["model"].get("support_status")
    if not sup:
        return UNKNOWN, "model support_status missing"
    return (PASS if sup == "IMPLEMENTED" else FAIL), f"support_status={sup} model_id={p['model'].get('model_id')}"


def _g03_setup_not_expired(p, ctx):
    if p["contract"].get("has_identity") is not True:
        return UNKNOWN, "contract identity missing (expiry unknown)"
    if p["contract"].get("has_valid_until") is not True:
        return UNKNOWN, "identity.valid_until_ms field absent (expiry unknown)"
    vu = p["contract"].get("valid_until_ms")
    now = p["timing"].get("now_ms")
    if vu is None:
        # identity.valid_until is a required contract field that may be explicitly null
        # (no expiry configured -> legacy U03 treats it as not expired).
        return PASS, "no valid_until configured"
    if now is None:
        return UNKNOWN, "now_ms missing"
    return (FAIL if now > vu else PASS), f"now_ms={now} valid_until_ms={vu}"


def _g04_broker_connected(p, ctx):
    c = p["feed_health"].get("connected")
    if c is None:
        return UNKNOWN, "connected missing"
    return (PASS if c else FAIL), f"connected={c}"


def _g05_feed_and_data_health(p, ctx):
    ok = p["feed_health"].get("feed_reliable")
    if ok is None:
        return UNKNOWN, "feed_reliable missing"
    issues = list(p["feed_health"].get("feed_issues") or ())
    return (PASS if ok else FAIL), ("feed reliable" if ok else ", ".join(str(x) for x in issues) or "feed unreliable")


def _g06_hard_safety_news_spread(p, ctx):
    a = ctx["agent_res"]
    fails, unknowns = [], []
    lir_on = False
    try:
        from .mode_store import lir_active
        lir_on = lir_active()
    except Exception:
        lir_on = False
    news_prefixes = ("ABNORMAL_SPREAD",) if lir_on else ("HIGH_IMPACT_NEWS", "ABNORMAL_SPREAD")
    unknown_prefixes = ("SPREAD_BASELINE_PENDING",) if lir_on else ("NEWS_CALENDAR_UNAVAILABLE", "SPREAD_BASELINE_PENDING")
    for b in _as_list(a.get("safety_blocks")):
        if str(b).startswith(news_prefixes):
            fails.append(str(b))
    for m in _as_list(a.get("missing_required")):
        if str(m).startswith(unknown_prefixes):
            unknowns.append(str(m))
    news_eff = _rec(ctx, "news").get("effective_status")
    spread_eff = _rec(ctx, "spread").get("effective_status")
    if news_eff == "BLOCK" and not lir_on:
        fails.append("news=BLOCK")
    if spread_eff == "BLOCK":
        fails.append("spread=BLOCK")
    if p["risk"].get("spread_ok") is False:
        fails.append("risk.spread_ok=False")
    if fails:
        return FAIL, "; ".join(fails)
    if unknowns:
        return UNKNOWN, "; ".join(unknowns)
    if not spread_eff:
        return UNKNOWN, "spread reconciled output missing"
    if lir_on:
        return PASS, f"LIR: news removed; spread={spread_eff} spread_ok={p['risk'].get('spread_ok')}"
    if not news_eff:
        return UNKNOWN, "news/spread reconciled output missing"
    return PASS, f"news={news_eff} spread={spread_eff} spread_ok={p['risk'].get('spread_ok')}"


def _g07_permanent_invalidation(p, ctx):
    inv = p["invalidation"]
    conf = p["timing"].get("confirmation_ts_ms")
    if inv.get("invalidated") is True:
        return FAIL, str(inv.get("reason") or "invalidated")
    inv_ts = inv.get("invalidation_ts_ms")
    if conf is not None and inv_ts is not None and inv_ts <= conf:
        return FAIL, "same-timestamp invalidation race"
    st = inv.get("status")
    if not st:
        return UNKNOWN, "invalidation status missing"
    return (PASS if st == PASS else _norm(st)), f"status={st}"


def _g08_session_kill_zone(p, ctx):
    s = p["session"]
    kz, lunch, weekend = s.get("kz_ok"), s.get("lunch"), s.get("weekend")
    if kz is None or lunch is None or weekend is None:
        return UNKNOWN, "session data missing"
    ok = bool(kz) and not bool(lunch) and not bool(weekend)
    try:
        from .mode_store import lir_active
        if lir_active():
            return PASS, f"LIR: clock/session/NY lunch/weekend removed (kz_ok={kz} lunch={lunch} weekend={weekend})"
    except Exception:
        pass
    return (PASS if ok else FAIL), f"kz_ok={kz} lunch={lunch} weekend={weekend} ny={s.get('ny_time')}"


def _g09_ilos(p, ctx):
    st = p["ilos"].get("status")
    if not st:
        return UNKNOWN, "ilos status missing"
    return (PASS if st == PASS else _norm(st)), str(p["ilos"].get("reason") or st)


def _g10_trap(p, ctx):
    st = p["trap"].get("status")
    if not st:
        return UNKNOWN, "trap status missing"
    return (PASS if st == PASS else _norm(st)), f"{p['trap'].get('phase')}: status={st}"


def _g11_sweep(p, ctx):
    st = p["collection"].get("sweep_status")
    if not st:
        return UNKNOWN, "sweep status missing"
    return (PASS if st == PASS else _norm(st)), f"sweep={st} confirmed={p['collection'].get('sweep_confirmed')}"


def _g12_shadow_delta(p, ctx):
    st = p["collection"].get("shadow_delta_status")
    if not st:
        return UNKNOWN, "shadow_delta status missing"
    return _norm(st, allow_na=True), f"shadow_delta={st}"


def _g13_displacement(p, ctx):
    st = p["collection"].get("displacement_status")
    if not st:
        return UNKNOWN, "displacement status missing"
    return (PASS if st == PASS else _norm(st)), f"displacement={st}"


def _g14_mss(p, ctx):
    st = p["collection"].get("shift_status")
    if not st:
        return UNKNOWN, "structure_shift status missing"
    return (PASS if st == PASS else _norm(st)), f"mss={st} confirmed={p['collection'].get('shift_confirmed')}"


def _g15_collection_grade(p, ctx):
    st = p["collection"].get("status")
    if not st:
        return UNKNOWN, "collection status missing"
    return (PASS if st == PASS else _norm(st)), f"grade={p['collection'].get('grade')} status={st}"


def _g16_ifvg(p, ctx):
    st = p["ifvg"].get("status")
    if not st:
        return UNKNOWN, "ifvg status missing"
    return _norm(st, allow_na=True), f"ifvg={st}"


def _g17_manipulation_traps(p, ctx):
    ifvg, mf, trap, coll = p["ifvg"], p["model_filters"], p["trap"], p["collection"]
    if ifvg.get("status") is None or trap.get("status") is None:
        return UNKNOWN, "ifvg/trap status missing"
    t4 = ifvg.get("type4_trap_detected")
    hrc = mf.get("high_resistance_detected")
    if t4 is True:
        return FAIL, "type4 CHoCH trap detected"
    if hrc is True:
        return FAIL, "high resistance condition detected (model #16)"
    if t4 is None or hrc is None:
        return UNKNOWN, "manipulation inputs missing"
    lures, shift_confirmed = trap.get("lure_count"), coll.get("shift_confirmed")
    if lures is None or shift_confirmed is None:
        return UNKNOWN, "trap lure/shift data missing"
    if lures and not shift_confirmed:
        return UNKNOWN, f"lure bars={lures} without confirmed MSS"
    return PASS, f"type4=False hrc=False lures={lures}"


def _g18_pda(p, ctx):
    pda = p["pda"]
    st = pda.get("status")
    if not st:
        return UNKNOWN, "pda status missing"
    try:
        from .mode_store import lir_active
        if lir_active() and st == FAIL and pda.get("zone_consumed"):
            # /lir: touch limit + "PDA zone consumed" removed — the zone stays valid.
            return PASS, f"LIR: touch limit removed ({pda.get('touches')} touches); zone stays valid"
    except Exception:
        pass
    return (PASS if st == PASS else _norm(st)), str(pda.get("reason") or st)


def _g19_false_confirm(p, ctx):
    rec = _rec(ctx, "falseConfirm")
    eff = rec.get("effective_status")
    if not eff:
        return UNKNOWN, "falseConfirm reconciled output missing"
    if eff == "BLOCK":
        return FAIL, str(rec.get("note") or "FALSE_CONFIRMATION_PROOF")
    return PASS, f"effective_status={eff}"


def _g20_qc_supervisor(p, ctx):
    a = ctx["agent_res"]
    stuck = a.get("supervisor_stuck")
    if stuck:
        return FAIL, f"supervisor_stuck={stuck}"
    qc_eff = _rec(ctx, "qc").get("effective_status")
    sup_eff = _rec(ctx, "supervisor").get("effective_status")
    if qc_eff == "BLOCK":
        return FAIL, "qc=BLOCK"
    if sup_eff == "FAIL":
        return FAIL, "supervisor=FAIL"
    if not qc_eff or not sup_eff:
        return UNKNOWN, f"qc={qc_eff or 'missing'} supervisor={sup_eff or 'missing'}"
    return PASS, f"qc={qc_eff} supervisor={sup_eff}"


def _g21_risk_rr(p, ctx):
    st = p["risk"].get("status")
    if not st:
        return UNKNOWN, "risk status missing"
    try:
        from .mode_store import lir_active
        if lir_active():
            # /lir: RR minimums and SL limits removed — only the spread stays (point 3).
            if p["risk"].get("spread_ok") is False:
                return FAIL, f"LIR: spread {p['risk'].get('spread')} exceeds contract maximum"
            return PASS, "LIR: RR/SL limits removed; spread within maximum"
    except Exception:
        pass
    return (PASS if st == PASS else _norm(st)), f"risk={st}"


def _g22_contract_ast(p, ctx):
    ast = p["contract_ast"]
    st = ast.get("status")
    if not st:
        return UNKNOWN, "contract AST status missing"
    detail = f"macro={ast.get('macro')} reeval={ast.get('reeval')} mand={ast.get('mandatory')} forb={ast.get('forbidden')}"
    if st == PASS or st == "NOT_APPLICABLE":
        return PASS, detail
    if st == FAIL:
        return FAIL, detail
    return UNKNOWN, f"ast={st} {detail}"


def _g23_model_trigger_price(p, ctx):
    m = p["model"]
    st = m.get("status")
    if st in (FAIL, "BLOCK"):
        return FAIL, f"model={st}"
    if st == PASS and m.get("model_trigger_verified") is True and m.get("execution_price_valid") is True:
        return PASS, f"model={m.get('model_id')} trigger verified, price valid"
    return UNKNOWN, f"model={st} trigger_verified={m.get('model_trigger_verified')} price_valid={m.get('execution_price_valid')}"


def _g24_required_model_deps(p, ctx):
    if p["contract"].get("has_execution_model") is not True:
        return UNKNOWN, "execution_model/required_context_agents missing"
    a = ctx["agent_res"]
    fails = [str(b) for b in _as_list(a.get("safety_blocks")) if str(b).startswith("MODEL_REQUIRED_")]
    fails += [str(m) for m in _as_list(a.get("missing_required")) if str(m).startswith("MODEL_REQUIRED_")]
    if fails:
        return FAIL, "; ".join(fails)
    required = list(p["contract"].get("required_context_agents") or ())
    unknowns = []
    for key in required:
        r = _rec(ctx, str(key))
        if not r:
            unknowns.append(f"{key}:missing")
            continue
        eff, be = r.get("effective_status"), r.get("blocking_effect")
        if eff in (FAIL, "BLOCK", "UNAVAILABLE") or be in ("MODEL_REQUIRED_BLOCK", "FAIL_REQUIRED_UNAVAILABLE"):
            return FAIL, f"{key}={eff}/{be}"
        if eff not in (PASS, "CAUTION", "ADVISORY"):
            unknowns.append(f"{key}={eff}")
    if unknowns:
        return UNKNOWN, "; ".join(unknowns)
    return PASS, f"required_context_agents={required}"


def _g25_live_htf(p, ctx):
    try:
        from .mode_store import lir_active
        if lir_active():
            return PASS, "LIR: direction/trend/HTF removed (Gemini's own direction)"
    except Exception:
        pass
    missing = [str(m) for m in _as_list(ctx["agent_res"].get("missing_required")) if "HTF_BARS_UNAVAILABLE" in str(m)]
    if missing:
        return UNKNOWN, "; ".join(missing)
    htf_eff = _rec(ctx, "htf").get("effective_status")
    if htf_eff in (FAIL, "BLOCK"):
        return FAIL, f"htf reconciled effective_status={htf_eff}"
    avail = p["live_htf"].get("htf_available")
    if avail is True:
        return PASS, f"htf_available=True aligned={p['live_htf'].get('live_htf_aligned')}"
    return UNKNOWN, f"htf_available={avail}"


def _g26_quote_after_confirmation(p, ctx):
    tim = p["timing"]
    conf, quote = tim.get("confirmation_ts_ms"), tim.get("quote_ts_ms")
    if conf is None or quote is None:
        return UNKNOWN, f"confirmation_ts_ms={conf} quote_ts_ms={quote}"
    if quote < conf:
        return FAIL, f"quote_ts_ms={quote} predates confirmation_ts_ms={conf}"
    return PASS, f"quote_ts_ms={quote} >= confirmation_ts_ms={conf}"


def _g27_no_unexplained_safety_block(p, ctx):
    raw = ctx.get("unexplained")
    if raw is None:
        # The unexplained-block classification was never supplied -> UNKNOWN (fail closed).
        return UNKNOWN, "unexplained safety-block classification missing"
    unexplained = list(raw)
    if unexplained:
        return FAIL, "; ".join(str(x) for x in unexplained)
    return PASS, "zero unexplained legacy safety blocks"


def _live_conviction(orig: str, col_grade: str, pda_rank, htf_aligned: bool, confirmed: bool) -> str:
    """Identical rule to unified_authority._compute_live_conviction (canonical inputs only)."""
    if not confirmed:
        return orig
    if col_grade == "A" and pda_rank == 1 and htf_aligned:
        return "A"
    if col_grade in ("A", "B") and pda_rank in (1, 2) and htf_aligned:
        return "B"
    return "C"


def _g28_conviction_authorized(p, ctx):
    c, coll, htf, tim = p["contract"], p["collection"], p["live_htf"], p["timing"]
    orig, grade, rank = c.get("original_conviction"), coll.get("grade"), c.get("pda_rank")
    conv_req = list(c.get("conviction_required") or ())
    grade_req = list(c.get("collection_grade_required") or ())
    if not orig or grade is None or rank is None or not conv_req or not grade_req:
        return UNKNOWN, "conviction inputs missing"
    st = ctx["_status"]
    def _st(key):
        return st.get(key, UNKNOWN)
    setup_valid = (_st("G03_SETUP_NOT_EXPIRED") == PASS and _st("G07_PERMANENT_INVALIDATION") == PASS
                   and _st("G09_ILOS_THESIS_AND_OBJECTIVE") == PASS and _st("G18_PDA_AND_ZONE_VALID") == PASS)
    pre_keys = ("G10_TRAP_CYCLE_COMPLETE", "G11_COLLECTION_SWEEP", "G12_SHADOW_DELTA_CHECK",
                "G13_COLLECTION_DISPLACEMENT_FVG", "G14_COLLECTION_MSS", "G15_COLLECTION_GRADE",
                "G16_OPPOSING_FVG_IFVG", "G17_MANIPULATION_TRAPS", "G22_CONTRACT_AST_GATES")
    pre_ok = all(_st(k) == PASS for k in pre_keys)
    confirmed = bool(setup_valid and pre_ok and tim.get("confirmation_ts_ms") is not None
                     and p["model"].get("model_trigger_verified") is True)
    live = _live_conviction(str(orig), str(grade), rank, bool(htf.get("live_htf_aligned")), confirmed)
    conv_ok, grade_ok = live in conv_req, grade in grade_req
    detail = (f"confirmation_complete={confirmed} grade={grade} (req {grade_req}) "
              f"conviction={live} (req {conv_req})")
    return (PASS if (conv_ok and grade_ok) else FAIL), detail


# Ordered required hard gates. U32 outbox dedup (enforced by unified_authority BEFORE this view)
# and U33 FinalInspector (enforced by unified_authority AFTER this view) stay owned by the single
# final authority and are NOT claims of this module.
REQUIRED_HARD_GATES = (
    ("G01_CONTRACT_AND_REGISTRY_VALID", _g01_contract),
    ("G02_SINGLE_PRIMARY_MODEL", _g02_single_primary_model),
    ("G03_SETUP_NOT_EXPIRED", _g03_setup_not_expired),
    ("G04_BROKER_CONNECTED", _g04_broker_connected),
    ("G05_FEED_AND_DATA_HEALTH", _g05_feed_and_data_health),
    ("G06_HARD_SAFETY_NEWS_SPREAD", _g06_hard_safety_news_spread),
    ("G07_PERMANENT_INVALIDATION", _g07_permanent_invalidation),
    ("G08_SESSION_KILL_ZONE", _g08_session_kill_zone),
    ("G09_ILOS_THESIS_AND_OBJECTIVE", _g09_ilos),
    ("G10_TRAP_CYCLE_COMPLETE", _g10_trap),
    ("G11_COLLECTION_SWEEP", _g11_sweep),
    ("G12_SHADOW_DELTA_CHECK", _g12_shadow_delta),
    ("G13_COLLECTION_DISPLACEMENT_FVG", _g13_displacement),
    ("G14_COLLECTION_MSS", _g14_mss),
    ("G15_COLLECTION_GRADE", _g15_collection_grade),
    ("G16_OPPOSING_FVG_IFVG", _g16_ifvg),
    ("G17_MANIPULATION_TRAPS", _g17_manipulation_traps),
    ("G18_PDA_AND_ZONE_VALID", _g18_pda),
    ("G19_FALSE_CONFIRM_PROOF", _g19_false_confirm),
    ("G20_QC_AND_SUPERVISOR_OK", _g20_qc_supervisor),
    ("G21_SL_AND_LIVE_RR", _g21_risk_rr),
    ("G22_CONTRACT_AST_GATES", _g22_contract_ast),
    ("G23_MODEL_TRIGGER_AND_PRICE", _g23_model_trigger_price),
    ("G24_REQUIRED_MODEL_DEPENDENCIES", _g24_required_model_deps),
    ("G25_LIVE_HTF_CONTEXT", _g25_live_htf),
    ("G26_QUOTE_AFTER_CONFIRMATION", _g26_quote_after_confirmation),
    ("G27_NO_UNEXPLAINED_SAFETY_BLOCK", _g27_no_unexplained_safety_block),
    ("G28_CONVICTION_AUTHORIZED", _g28_conviction_authorized),
)

REQUIRED_GATE_NAMES = tuple(k for k, _fn in REQUIRED_HARD_GATES)

# Gates owned by unified_authority (single final decision authority), never claimed here.
DELEGATED_FINAL_CHECKS = MappingProxyType({
    "U32_OUTBOX_DEDUP_FRESHNESS": "unified_authority (applied before this policy view)",
    "U33_FINAL_INSPECTOR": "unified_authority (applied after this policy view; alone authorizes emission)",
})


# ----------------------------------------------------------------------------------------
# 3. 33 role outcomes — honest classification, never a fake success
# ----------------------------------------------------------------------------------------

_ROLE_HARD_GATE = {
    "risk": "G21_SL_AND_LIVE_RR",
    "invalidation": "G07_PERMANENT_INVALIDATION",
    "session": "G08_SESSION_KILL_ZONE",
    "news": "G06_HARD_SAFETY_NEWS_SPREAD",
    "spread": "G06_HARD_SAFETY_NEWS_SPREAD",
    "feed": "G05_FEED_AND_DATA_HEALTH",
    "htf": "G25_LIVE_HTF_CONTEXT",
    "supervisor": "G20_QC_AND_SUPERVISOR_OK",
    "inspector": "U33_FINAL_INSPECTOR",
}
_ROLE_PROVIDER = {
    "intake": "contract", "zone_touch": "zone_touch", "metrics": "atr", "price_action": "fvg",
    "structure": "mss", "liquidity": "sweep", "ltf": "zone_touch", "false_confirm": "spread",
    "magnets": "liquidity_distances", "manipulation": "ifvg", "momentum": "atr", "patterns": "swings",
    "volatility": "atr", "intermarket": "swings", "historian": "swings", "first30": "timing",
    "reporter": "timing", "accountant": "risk", "manager": "timing", "hunter": "swings",
    "institution": "swings", "consensus": "model", "quality": "collection", "final": "collection",
}
_POST_SIGNAL = frozenset({"manager", "hunter", "first30", "accountant"})


def build_role_outcomes(providers, ctx, gates: dict) -> tuple[dict, ...]:
    roles: list[dict] = []
    reconciled = ctx["agent_res"].get("reconciled") or {}
    for spec in export_policy_registry()["agents"]:
        name = spec["name"]
        cls = spec["classification"]
        bk = spec["bridge_key"]
        rec = reconciled.get(bk) if bk else None
        bridge_eff = rec.get("effective_status") if isinstance(rec, dict) else None
        row = {
            "name": name, "classification": cls, "bridge_key": bk,
            "runtime_role": spec["runtime_role"], "policy_can_veto": bool(spec["can_veto"]),
            "bridge_effective_status": bridge_eff, "counted_as_veto": False,
            "success_claimed": False, "gate": None, "provider": _ROLE_PROVIDER.get(name),
            "outcome": None, "status": None,
        }
        if name in _POST_SIGNAL:
            row.update(outcome="POST_SIGNAL_ONLY", status="POST_SIGNAL_ONLY",
                       detail="runs after confirmation via zf_v6/post_signal.py; not a pre-entry gate.")
        elif name == "reporter":
            row.update(outcome="OUTPUT_FORMATTER", status="NOT_RUN",
                       detail="report formatting only; no decision effect.")
        elif name == "final":
            row.update(outcome="DELEGATED_ORCHESTRATOR", status="DELEGATED",
                       detail="superseded by unified_authority single final decision.")
        elif cls == HARD_CANONICAL:
            gkey = _ROLE_HARD_GATE.get(name)
            if gkey in DELEGATED_FINAL_CHECKS:
                row.update(outcome="DELEGATED_FINAL_AUTHORITY", gate=gkey, status="NOT_OWNED_HERE",
                           detail="FinalInspector stays in unified_authority; not claimed as PASS here.")
            elif gkey and gkey in gates:
                st = gates[gkey]["status"]
                row.update(outcome="HARD_GATE", gate=gkey, status=st,
                           counted_as_veto=(st == FAIL), success_claimed=(st == PASS),
                           detail=gates[gkey]["detail"])
            else:
                row.update(outcome="HARD_GATE", status=UNKNOWN, detail="gate mapping missing (fail closed)")
        elif cls == SOFT_WATCH:
            row.update(outcome="WATCH_RANK_ONLY", status="NOT_A_GATE",
                       detail=f"qc output effective={bridge_eff}; ranks WATCH candidates only, never promotes or vetoes.")
        elif cls == DISABLED:
            row.update(outcome="DISABLED", status="DISABLED",
                       detail=f"runtime voter disabled; bridge output effective={bridge_eff} ignored.")
        elif cls == MEASURE_ONLY:
            row.update(outcome="MEASURE_ONLY", status="MEASURE_ONLY",
                       detail=f"advisory measurement only; bridge output effective={bridge_eff} has no veto.")
        else:
            # MERGED into canonical shared features / gates: the real callable is the gate or provider.
            row.update(outcome="MERGED_FEATURE", status="MERGED",
                       detail=f"folded into shared snapshot/gate; bridge output effective={bridge_eff} is audit-only.")
        roles.append(row)
    return tuple(roles)


# ----------------------------------------------------------------------------------------
# 4. Consolidated evaluation entry point
# ----------------------------------------------------------------------------------------

def evaluate_consolidated(features, agent_res: dict | None, *, unexplained=None) -> dict:
    """Run providers + all required hard gates + 33 role outcomes on ONE immutable snapshot."""
    agent_res = agent_res or {}
    providers = run_feature_providers(features)
    ctx = {
        "agent_res": agent_res,
        # None == classification not supplied (G27 UNKNOWN); [] == classified, zero unexplained.
        "unexplained": None if unexplained is None else list(unexplained),
        "_status": {},
    }
    gates: dict[str, dict] = {}
    failed: list[str] = []
    unknown: list[str] = []
    for key, fn in REQUIRED_HARD_GATES:
        try:
            status, detail = fn(providers, ctx)
        except Exception as exc:  # gate crash = UNKNOWN (fail closed), never PASS
            status, detail = UNKNOWN, f"gate_error: {type(exc).__name__}: {exc}"
        status = status if status in (PASS, FAIL, UNKNOWN) else UNKNOWN
        gates[key] = {"status": status, "detail": str(detail), "required": True}
        ctx["_status"][key] = status
        if status == FAIL:
            failed.append(key)
        elif status == UNKNOWN:
            unknown.append(key)

    ok = not failed and not unknown
    roles = build_role_outcomes(providers, ctx, gates)
    return {
        "version": CONSOLIDATED_VERSION,
        "decision": "ENTER NOW" if ok else "WAIT",
        "required_hard_gates_ok": ok,
        "required_gates_total": len(REQUIRED_HARD_GATES),
        "required_gates_passed": sum(1 for g in gates.values() if g["status"] == PASS),
        "failed_required": failed,
        "unknown_required": unknown,
        "gates": gates,
        "roles": list(roles),
        "roles_total": len(roles),
        "feature_provider_names": list(FEATURE_PROVIDER_NAMES),
        "delegated_final_checks": dict(DELEGATED_FINAL_CHECKS),
        "source_snapshot_id": features.get("snapshot_id") if hasattr(features, "get") else None,
        "weighted_scoring_enabled": False,
        "advisory_can_veto": False,
        "emission_allowed": False,
        "telegram_sends": 0,
    }
