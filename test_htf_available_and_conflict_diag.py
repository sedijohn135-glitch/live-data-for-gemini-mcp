"""HTF availability tri-state + unresolved-conflict diagnostic regression suite.

Part 1 - contract-facing `htf_available` fact is TRI-STATE (same pattern as the
d1/h4/h1_aligned facts from PR #47):
  - True  = HTF data available
  - None  = HTF data unavailable (UNKNOWN) - must NEVER satisfy equals:true OR
    equals:false as affirmative evidence (conditions._eval_fact maps None -> UNKNOWN
    before any comparator).
The RAW boolean live_htf["htf_available"] is preserved for the agent_bridge hard
safety block (HTF_BARS_UNAVAILABLE) which must keep denying confirmation /
execution_valid / ENTER NOW while data is missing. Missing HTF must leave an ILOS
relevant-condition setup UNKNOWN/WATCHING, active and re-evaluable (never parked
via needs_reanalysis). Genuine available-and-opposed HTF invalidation is unchanged.

Part 2 - read-only `unresolved_conflicts` diagnostic (conflicts.unresolved_conflict_entries,
surfaced by both status_summary twins): every full gate/blocking entry whose status is
CONFLICT_UNRESOLVED, including its conflict ID, can never be hidden by the
blocking_reasons[:10] display truncation. Gate keys + gate details only - never the
contract or secrets. No gate behavior or stored setup state changes.

Interpreter: local CPython 3.11.2 (Python 3.13 runs in CI).
"""
import json

from zf_v6.config import ZFConfig
from zf_v6.conflicts import unresolved_conflict_entries
from zf_v6.contract import parse_and_validate_contract
from zf_v6.db import ZFDatabase
from zf_v6.engine import ZeroFloatEngine, _evaluate_ilos as engine_evaluate_ilos
from zf_v6.market_feed import Tick
from zf_v6.shared_facts import compute_live_htf_context, evaluate_ilos_v2
from zf_v6.unified_authority import UnifiedV6Pipeline

import test_unified_v6 as tu

T0 = tu.T0
MIN = 60_000

# No paper_c01_c14 auto-fill: unresolved conflict resolutions stay fail-closed.
NO_PROFILE_CFG = ZFConfig(
    mode="paper",
    live_enter_now_enabled=False,
    paper_dev_profile="",
    require_news_calendar=False,
    require_spread_baseline=False,
)


def _bars_without(*drop):
    b = tu.synth_btc_short_bars(stage="TOUCH_ONLY")
    return {k: v for k, v in b.items() if k not in drop}


def _eval(pipe, cid, bars, bid, ask, now, connected=True):
    t = Tick.from_raw("BTCUSD", bid, ask, now, now, 1)
    return pipe.evaluate(cid, 1, tick=t, raw_bars_by_tf=bars, connected=connected, now_ms=now,
                         news_events=(), spread_baseline=10.0)


def _fresh_rel(setup_id, rel_condition):
    """a_short contract with a caller-chosen relevant_htf_conditions."""
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, tu.PAPER_CFG)
    c = tu.scenario_a_short(setup_id=setup_id)
    c["ilos_context"]["relevant_htf_conditions"] = rel_condition
    pipe.register_contract(c, tu.BTC_SPEC, tu.contract_created_ms(c))
    return db, pipe


# ---------------------------------------------------------------- fact publication units

def check_fact_unavailable_is_unknown_for_every_comparator():
    for cmp in ({"equals": True}, {"equals": False}, {}):
        node = {"op": "FACT", "key": "htf_available", **cmp}
        c = parse_and_validate_contract(tu.scenario_a_short(setup_id="BTC-AV-UNIT"), tu.BTC_SPEC)
        c["ilos_context"]["relevant_htf_conditions"] = node
        r = evaluate_ilos_v2(c, {}, {"htf_available": False, "d1_aligned": None, "h4_aligned": None,
                                     "h1_aligned": None, "live_htf_aligned": False})
        assert r["htf_ast"]["status"] == "UNKNOWN", (cmp, r["htf_ast"])
        assert r["status"] == "UNKNOWN" and r["needs_reanalysis"] is False, (cmp, r)
        assert "HIT_NEEDS" not in json.dumps(r), r
    print("PASS check_fact_unavailable_is_unknown_for_every_comparator")


def check_fact_available_true_passes_equals_true_only():
    c = parse_and_validate_contract(tu.scenario_a_short(setup_id="BTC-AV-UNIT2"), tu.BTC_SPEC)
    c["ilos_context"]["relevant_htf_conditions"] = {"op": "FACT", "key": "htf_available", "equals": True}
    r = evaluate_ilos_v2(c, {}, {"htf_available": True, "d1_aligned": True, "h4_aligned": True,
                                 "h1_aligned": True, "live_htf_aligned": True})
    assert r["htf_ast"]["status"] == "PASS", r["htf_ast"]
    c["ilos_context"]["relevant_htf_conditions"] = {"op": "FACT", "key": "htf_available", "equals": False}
    r = evaluate_ilos_v2(c, {}, {"htf_available": True, "d1_aligned": True, "h4_aligned": True,
                                 "h1_aligned": True, "live_htf_aligned": True})
    assert r["htf_ast"]["status"] == "FAIL", r["htf_ast"]  # genuine True never satisfies equals:false
    print("PASS check_fact_available_true_passes_equals_true_only")


def check_engine_twin_never_fabricates_htf_available():
    # engine _evaluate_ilos has no availability concept -> missing fact stays UNKNOWN,
    # never an affirmative equals:true/equals:false match.
    c = parse_and_validate_contract(tu.scenario_a_short(setup_id="BTC-AV-ENG"), tu.BTC_SPEC)
    c["ilos_context"]["relevant_htf_conditions"] = {"op": "FACT", "key": "htf_available", "equals": True}
    r = engine_evaluate_ilos(c, {})
    assert r["htf_ast"]["status"] == "UNKNOWN", r["htf_ast"]
    assert r.get("needs_reanalysis") is False, r
    print("PASS check_engine_twin_never_fabricates_htf_available")


def check_producer_raw_bool_still_false_when_unavailable():
    h = compute_live_htf_context({}, "SHORT")
    assert h["htf_available"] is False  # raw safety input unchanged
    print("PASS check_producer_raw_bool_still_false_when_unavailable")


# ---------------------------------------------------------------- end-to-end: cold HTF

def check_cold_htf_eval_unknown_watching_active_no_park():
    db, pipe = _fresh_rel("BTC-HTF-AVAIL", {"op": "FACT", "key": "htf_available", "equals": True})
    out = _eval(pipe, "BTC-HTF-AVAIL", _bars_without("D1", "H4"), "46500.00", "46501.00", T0 + 15 * MIN)
    assert out.evidence["live_htf"]["htf_available"] is False, out.evidence["live_htf"]
    assert out.evidence["ilos"]["htf_ast"]["status"] == "UNKNOWN", out.evidence["ilos"]["htf_ast"]
    assert out.evidence["ilos"]["status"] == "UNKNOWN", out.evidence["ilos"]
    assert out.evidence["ilos"]["needs_reanalysis"] is False, out.evidence["ilos"]
    assert out.engine_status == "WATCHING" and out.final_decision == "WAIT", (out.engine_status, out.final_decision)
    assert out.confirmation_complete is False and out.execution_valid is False
    assert out.should_enqueue_outbox is False and out.should_emit_live is False
    assert out.first_eligible_event_ts_ms is None and out.telegram_text is None
    row = db.get_setup("BTC-HTF-AVAIL", 1)
    assert row["engine_status"] == "WATCHING", row["engine_status"]
    assert not row["needs_reanalysis_reason"], row["needs_reanalysis_reason"]
    assert [r["setup_id"] for r in db.list_setups(active_only=True)] == ["BTC-HTF-AVAIL"]
    # Never an ENTER NOW item (informational Unified lifecycle notifications allowed - Task 21).
    assert [i for i in db.list_outbox() if not i["outbox_id"].startswith("NOTIF:")] == []
    db.close()
    print("PASS check_cold_htf_eval_unknown_watching_active_no_park")


def check_hard_htf_safety_still_denies_confirmation_execution():
    db, pipe = _fresh_rel("BTC-HTF-AVAIL-HS", {"op": "FACT", "key": "htf_available", "equals": True})
    out = _eval(pipe, "BTC-HTF-AVAIL-HS", _bars_without("D1", "H4"), "46500.00", "46501.00", T0 + 15 * MIN)
    assert "HTF_BARS_UNAVAILABLE" in out.agent_summary["missing_required"], out.agent_summary
    assert out.confirmation_complete is False and out.execution_valid is False
    assert out.should_emit_live is False and out.should_enqueue_outbox is False
    db.close()
    print("PASS check_hard_htf_safety_still_denies_confirmation_execution")


def check_second_evaluation_still_processes_setup():
    db, pipe = _fresh_rel("BTC-HTF-AVAIL2", {"op": "FACT", "key": "htf_available", "equals": True})
    out1 = _eval(pipe, "BTC-HTF-AVAIL2", _bars_without("D1", "H4"), "46500.00", "46501.00", T0 + 15 * MIN)
    assert out1.engine_status == "WATCHING", out1.engine_status
    out2 = _eval(pipe, "BTC-HTF-AVAIL2", tu.synth_btc_short_bars(stage="TOUCH_ONLY"),
                 "46500.00", "46501.00", T0 + 16 * MIN)
    assert out2.gate_matrix, "second evaluation must process the full gate matrix"
    assert out2.evidence["live_htf"]["htf_available"] is True, out2.evidence["live_htf"]
    assert out2.evidence["ilos"]["htf_ast"]["status"] == "PASS", out2.evidence["ilos"]["htf_ast"]
    assert out2.engine_status not in ("INVALIDATED", "NEEDS_REANALYSIS", "MISSED_ENTRY"), out2.engine_status
    assert [r["setup_id"] for r in db.list_setups(active_only=True)] == ["BTC-HTF-AVAIL2"]
    db.close()
    print("PASS check_second_evaluation_still_processes_setup")


# ---------------------------------------------------------------- genuine opposed HTF unchanged

def check_genuine_available_opposed_htf_still_invalidates():
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, tu.PAPER_CFG)
    c = tu.scenario_b_long(setup_id="BTC-AV-OPP", thesis_dir="LONG")
    c["ilos_context"]["relevant_htf_conditions"] = {"op": "FACT", "key": "never_triggered"}
    c["ilos_context"]["thesis_invalidation_conditions"] = {"op": "FACT", "key": "d1_aligned", "equals": False}
    pipe.register_contract(c, tu.BTC_SPEC, tu.contract_created_ms(c))
    bars = {k: v for k, v in tu.synth_btc_short_bars(stage="TOUCH_ONLY").items() if k in ("H1", "H4", "D1")}
    out = _eval(pipe, "BTC-AV-OPP", bars, "46500.00", "46501.00", T0 + 10 * MIN)
    assert out.evidence["live_htf"]["htf_available"] is True
    assert out.evidence["ilos"]["thesis_inv_ast"]["status"] == "PASS", out.evidence["ilos"]["thesis_inv_ast"]
    assert out.evidence["ilos"]["objective_status"] == "THESIS_INVALIDATED", out.evidence["ilos"]
    assert out.evidence["ilos"]["needs_reanalysis"] is True
    assert out.engine_status == "NEEDS_REANALYSIS", out.engine_status
    assert db.list_setups(active_only=True) == []
    db.close()
    print("PASS check_genuine_available_opposed_htf_still_invalidates")


# ---------------------------------------------------------------- conflict diagnostics

def check_unresolved_conflicts_not_hidden_by_ten():
    gm = {f"U{i:02d}_G": {"status": ("PENDING" if i % 2 else "FAIL"), "detail": f"gate {i} not ready", "hard": True}
          for i in range(1, 15)}
    gm["U15_COLLECTION_3_3"] = {
        "status": "CONFLICT_UNRESOLVED", "hard": True,
        "detail": "C09_CONVICTION_B_HTF_ALIGNMENT unresolved: Grade B without HTF alignment is fail-closed"}
    gm["U08_MSS_SHIFT"] = {
        "status": "CONFLICT_UNRESOLVED", "hard": True,
        "detail": "C03_MSS_TIMEFRAME_OP unresolved: specify an operator or explicit conflict resolution"}
    gm["U21_SL_AND_LIVE_RR"] = {
        "status": "CONFLICT_UNRESOLVED", "hard": True,
        "detail": "risk unresolved: C01_MIN_RR unresolved: specify 1:3 vs 1:2 vs DUAL_TP1_2_DOL_3; "
                  "C11_SL_BEYOND_PDA_VS_SWEEP unresolved; "
                  "C13_XAUUSD_PIP_SIZE unresolved: confirm IC Markets gold pip size"}
    # 14 earlier blocking entries; every conflict entry sits AFTER position 10.
    blocking = [f"U{i:02d}_G=PENDING: gate {i} not ready" for i in range(1, 12)]
    blocking += [
        "U15_COLLECTION_3_3=CONFLICT_UNRESOLVED: C09_CONVICTION_B_HTF_ALIGNMENT unresolved: "
        "Grade B without HTF alignment is fail-closed",
        "U08_MSS_SHIFT=CONFLICT_UNRESOLVED: C03_MSS_TIMEFRAME_OP unresolved: "
        "specify an operator or explicit conflict resolution",
        "U21_SL_AND_LIVE_RR=CONFLICT_UNRESOLVED: risk unresolved: C01_MIN_RR unresolved: "
        "specify 1:3 vs 1:2 vs DUAL_TP1_2_DOL_3; C11_SL_BEYOND_PDA_VS_SWEEP unresolved; "
        "C13_XAUUSD_PIP_SIZE unresolved: confirm IC Markets gold pip size",
    ]
    st = {"gate_matrix": gm, "blocking_reasons": blocking}
    # The status_summary [:10] view hides ALL three conflict entries...
    assert not any("=CONFLICT_UNRESOLVED" in e for e in st["blocking_reasons"][:10])
    # ...but the new diagnostic returns every one of them, full, with conflict IDs.
    entries = unresolved_conflict_entries(st)
    assert len(entries) == 3, entries
    joined = "\n".join(entries)
    for cid in ("C01_MIN_RR", "C03_MSS_TIMEFRAME_OP", "C09_CONVICTION_B_HTF_ALIGNMENT",
                "C11_SL_BEYOND_PDA_VS_SWEEP", "C13_XAUUSD_PIP_SIZE"):
        assert cid in joined, (cid, entries)
    # legacy rows without gate_matrix: the FULL stored blocking list is still scanned
    legacy = unresolved_conflict_entries({"blocking_reasons": blocking})
    assert len(legacy) == 3, legacy
    assert all(e in legacy for e in entries), (legacy, entries)
    # read-only: the input state is never mutated
    assert st["gate_matrix"] is gm and len(st["blocking_reasons"]) == 14
    print("PASS check_unresolved_conflicts_not_hidden_by_ten")


def check_status_summary_exposes_conflicts_end_to_end():
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, NO_PROFILE_CFG)
    # No paper profile + empty conflict_resolutions: C01/C11 (C13 is XAUUSD-only) must
    # surface as CONFLICT_UNRESOLVED with their IDs - deterministic on any symbol.
    c = tu.scenario_a_short(setup_id="BTC-AV-DIAG", conflict_resolutions={})
    pipe.register_contract(c, tu.BTC_SPEC, tu.contract_created_ms(c))
    out = _eval(pipe, "BTC-AV-DIAG", tu.synth_btc_short_bars(stage="TOUCH_ONLY"),
                "46500.00", "46501.00", T0 + 10 * MIN)
    st = json.loads(db.get_setup("BTC-AV-DIAG", 1)["state_json"])
    assert st["gate_matrix"]["U21_SL_AND_LIVE_RR"]["status"] == "CONFLICT_UNRESOLVED", st["gate_matrix"]["U21_SL_AND_LIVE_RR"]
    full_blocking_conflicts = [e for e in st["blocking_reasons"] if "=CONFLICT_UNRESOLVED" in e]
    assert full_blocking_conflicts, st["blocking_reasons"]
    summary = pipe.status_summary(symbol="BTCUSD")
    item = next(s for s in summary["setups"] if s["setup_id"] == "BTC-AV-DIAG")
    diag = item["unresolved_conflicts"]
    assert diag == unresolved_conflict_entries(st), diag
    joined = "\n".join(diag)
    assert "C01_MIN_RR" in joined and "C11_SL_BEYOND_PDA_VS_SWEEP" in joined, joined
    for e in full_blocking_conflicts:
        assert e in diag, (e, diag)  # nothing hidden by the [:10] view
    # the existing [:10] truncation stays untouched (read-only change)
    assert item["blocking_reasons"] == st["blocking_reasons"][:10]
    # no contract values / secrets leak: gate keys + gate details only
    for secret in ("structural_sl", "47480.00", "46129.13", "conflict_resolutions", "BROKER_PIP_POSITION"):
        assert secret not in joined, (secret, joined)
    # twin surface (ZeroFloatEngine.status_summary) exposes the same field
    twin = ZeroFloatEngine(db, NO_PROFILE_CFG).status_summary(symbol="BTCUSD")
    twin_item = next(s for s in twin["setups"] if s["setup_id"] == "BTC-AV-DIAG")
    assert twin_item["unresolved_conflicts"] == diag, twin_item["unresolved_conflicts"]
    db.close()
    print("PASS check_status_summary_exposes_conflicts_end_to_end")


if __name__ == "__main__":
    check_fact_unavailable_is_unknown_for_every_comparator()
    check_fact_available_true_passes_equals_true_only()
    check_engine_twin_never_fabricates_htf_available()
    check_producer_raw_bool_still_false_when_unavailable()
    check_cold_htf_eval_unknown_watching_active_no_park()
    check_hard_htf_safety_still_denies_confirmation_execution()
    check_second_evaluation_still_processes_setup()
    check_genuine_available_opposed_htf_still_invalidates()
    check_unresolved_conflicts_not_hidden_by_ten()
    check_status_summary_exposes_conflicts_end_to_end()
    print("ALL HTF AVAILABILITY + CONFLICT DIAGNOSTIC CHECKS PASSED (CPython 3.11.2 local)")
