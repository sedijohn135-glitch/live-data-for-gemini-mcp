"""Task 13 STEP 2 regression suite: HTF alignment facts are TRI-STATE.

d1_aligned / h4_aligned / h1_aligned:
  - True  = HTF available and aligned with the setup side
  - False = HTF available and affirmatively opposed
  - None  = HTF data unavailable (missing data is NOT evidence of misalignment)

An unavailable fact must evaluate as UNKNOWN and can NEVER satisfy a
thesis_invalidation_conditions check via equals:false (the production A defect:
stale feed / closed session made D1 unavailable and the setup was parked as
genuinely invalid). Genuine available opposing HTF evidence must keep its
existing THESIS_INVALIDATED / NEEDS_REANALYSIS behavior. Missing data must never
authorize confirmation / execution_valid / ENTER NOW.

Interpreter: local CPython 3.11.2 (Python 3.13 runs in CI).
"""
import json

from zf_v6.db import ZFDatabase
from zf_v6.engine import _evaluate_ilos as engine_evaluate_ilos
from zf_v6.contract import parse_and_validate_contract
from zf_v6.market_feed import Tick
from zf_v6.shared_facts import compute_live_htf_context, evaluate_ilos_v2
from zf_v6.unified_authority import UnifiedV6Pipeline

import test_unified_v6 as tu

T0 = tu.T0
MIN = 60_000


def _bars_without(*drop):
    b = tu.synth_btc_short_bars(stage="TOUCH_ONLY")
    return {k: v for k, v in b.items() if k not in drop}


def _eval(pipe, cid, bars, bid, ask, now, connected=True):
    t = Tick.from_raw("BTCUSD", bid, ask, now, now, 1)
    return pipe.evaluate(cid, 1, tick=t, raw_bars_by_tf=bars, connected=connected, now_ms=now,
                         news_events=(), spread_baseline=10.0)


def _fresh_short(inv_condition, *, setup_id="BTC-HTF-TRI"):
    """a_short contract with a caller-chosen thesis_invalidation_conditions."""
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, tu.PAPER_CFG)
    c = tu.scenario_a_short(setup_id=setup_id)
    c["ilos_context"]["thesis_invalidation_conditions"] = inv_condition
    pipe.register_contract(c, tu.BTC_SPEC, tu.contract_created_ms(c))
    return db, pipe


def _assert_still_watching_and_fabrication_free(out, db, setup_id):
    assert out.evidence["ilos"]["needs_reanalysis"] is False, out.evidence["ilos"]
    assert "THESIS_INVALIDATED" not in json.dumps(out.evidence["ilos"]), out.evidence["ilos"]
    assert out.engine_status == "WATCHING", out.engine_status
    assert out.confirmation_complete is False
    assert out.execution_valid is False
    assert out.zero_float_status != "PASS"
    assert out.should_enqueue_outbox is False and out.should_emit_live is False
    assert out.first_eligible_event_ts_ms is None
    # Never an ENTER NOW item (informational Unified lifecycle notifications allowed - Task 21).
    assert [i for i in db.list_outbox() if not i["outbox_id"].startswith("NOTIF:")] == []
    row = db.get_setup(setup_id, 1)
    assert row["engine_status"] == "WATCHING"
    assert not row["needs_reanalysis_reason"]
    assert [r["setup_id"] for r in db.list_setups(active_only=True)] == [setup_id]


# ---------------------------------------------------------------- producer units

def check_producer_unavailable_htf_yields_none():
    h = compute_live_htf_context({}, "SHORT")
    assert h["htf_available"] is False
    assert h["d1_aligned"] is None and h["h4_aligned"] is None and h["h1_aligned"] is None
    print("PASS check_producer_unavailable_htf_yields_none")


def check_producer_per_timeframe_tristate():
    # D1 missing -> d1_aligned None while H4/H1 stay genuinely computed
    h = compute_live_htf_context(_bars_without("D1"), "SHORT")
    assert h["d1_aligned"] is None, h["d1_aligned"]
    assert h["h4_aligned"] is True and h["h1_aligned"] is True, h
    # H4 / H1 missing -> None only for the missing timeframe
    h = compute_live_htf_context(_bars_without("H4"), "SHORT")
    assert h["h4_aligned"] is None and h["d1_aligned"] is True and h["h1_aligned"] is True, h
    h = compute_live_htf_context(_bars_without("H1"), "SHORT")
    assert h["h1_aligned"] is None and h["d1_aligned"] is True and h["h4_aligned"] is True, h
    print("PASS check_producer_per_timeframe_tristate")


def check_producer_available_aligned_true_and_opposed_false():
    bars = tu.synth_btc_short_bars()  # D1/H4/H1 biases all BEARISH (deterministic synth)
    aligned = compute_live_htf_context(bars, "SHORT")   # want BEARISH -> aligned
    assert aligned["d1_aligned"] is True and aligned["h4_aligned"] is True and aligned["h1_aligned"] is True, aligned
    opposed = compute_live_htf_context(bars, "LONG")    # want BULLISH -> affirmatively opposed
    assert opposed["d1_aligned"] is False and opposed["h4_aligned"] is False and opposed["h1_aligned"] is False, opposed
    print("PASS check_producer_available_aligned_true_and_opposed_false")


# ---------------------------------------------------------------- end-to-end: unavailable

def check_unavailable_d1_no_thesis_invalidation_stays_watching():
    db, pipe = _fresh_short({"op": "FACT", "key": "d1_aligned", "equals": False})
    out = _eval(pipe, "BTC-HTF-TRI", _bars_without("D1"), "46500.00", "46501.00", T0 + 15 * MIN)
    assert out.evidence["live_htf"]["d1_aligned"] is None, out.evidence["live_htf"]["d1_aligned"]
    assert out.evidence["ilos"]["thesis_inv_ast"]["status"] == "UNKNOWN", out.evidence["ilos"]["thesis_inv_ast"]
    _assert_still_watching_and_fabrication_free(out, db, "BTC-HTF-TRI")
    db.close()
    print("PASS check_unavailable_d1_no_thesis_invalidation_stays_watching")


def check_unavailable_h4_h1_no_thesis_invalidation_stays_watching():
    for tf, fact in (("H4", "h4_aligned"), ("H1", "h1_aligned")):
        db, pipe = _fresh_short({"op": "FACT", "key": fact, "equals": False}, setup_id="BTC-HTF-TRI2")
        out = _eval(pipe, "BTC-HTF-TRI2", _bars_without(tf), "46500.00", "46501.00", T0 + 15 * MIN)
        assert out.evidence["live_htf"][fact] is None, (tf, out.evidence["live_htf"][fact])
        assert out.evidence["ilos"]["thesis_inv_ast"]["status"] == "UNKNOWN", out.evidence["ilos"]["thesis_inv_ast"]
        _assert_still_watching_and_fabrication_free(out, db, "BTC-HTF-TRI2")
        db.close()
    print("PASS check_unavailable_h4_h1_no_thesis_invalidation_stays_watching")


def check_second_evaluation_processes_setup_after_data_returns():
    db, pipe = _fresh_short({"op": "FACT", "key": "d1_aligned", "equals": False})
    out1 = _eval(pipe, "BTC-HTF-TRI", _bars_without("D1"), "46500.00", "46501.00", T0 + 15 * MIN)
    assert out1.engine_status == "WATCHING" and out1.evidence["live_htf"]["d1_aligned"] is None
    # Data comes back: a second evaluation must fully reprocess the setup (never permanently parked)
    out2 = _eval(pipe, "BTC-HTF-TRI", tu.synth_btc_short_bars(stage="TOUCH_ONLY"),
                 "46500.00", "46501.00", T0 + 16 * MIN)
    assert out2.gate_matrix, "second evaluation must process the full gate matrix"
    assert out2.evidence["live_htf"]["d1_aligned"] is True, out2.evidence["live_htf"]["d1_aligned"]
    # equals:false against a genuine True is an affirmative FAIL (condition not met -> no
    # invalidation); UNKNOWN is reserved for unavailable/None facts.
    assert out2.evidence["ilos"]["thesis_inv_ast"]["status"] == "FAIL", out2.evidence["ilos"]["thesis_inv_ast"]
    assert out2.engine_status not in ("INVALIDATED", "NEEDS_REANALYSIS", "MISSED_ENTRY"), out2.engine_status
    assert [r["setup_id"] for r in db.list_setups(active_only=True)] == ["BTC-HTF-TRI"]
    db.close()
    print("PASS check_second_evaluation_processes_setup_after_data_returns")


# ---------------------------------------------------------------- available data

def check_available_aligned_true_never_matches_equals_false():
    db, pipe = _fresh_short({"op": "FACT", "key": "d1_aligned", "equals": False})
    out = _eval(pipe, "BTC-HTF-TRI", tu.synth_btc_short_bars(stage="TOUCH_ONLY"),
                "46500.00", "46501.00", T0 + 15 * MIN)
    assert out.evidence["live_htf"]["d1_aligned"] is True
    # equals:false against a genuine True is an affirmative FAIL (condition not met -> safe);
    # it must never PASS into THESIS_INVALIDATED.
    assert out.evidence["ilos"]["thesis_inv_ast"]["status"] == "FAIL", out.evidence["ilos"]["thesis_inv_ast"]
    _assert_still_watching_and_fabrication_free(out, db, "BTC-HTF-TRI")
    db.close()
    print("PASS check_available_aligned_true_never_matches_equals_false")


def check_available_opposed_false_keeps_genuine_invalidation():
    """Available, genuinely opposing HTF retains the existing THESIS_INVALIDATED -> FAIL /
    NEEDS_REANALYSIS behavior (the fix must not soften real opposing evidence)."""
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, tu.PAPER_CFG)
    c = tu.scenario_b_long(setup_id="BTC-HTF-OPP", thesis_dir="LONG")
    c["ilos_context"]["relevant_htf_conditions"] = {"op": "FACT", "key": "never_triggered"}
    c["ilos_context"]["thesis_invalidation_conditions"] = {"op": "FACT", "key": "d1_aligned", "equals": False}
    pipe.register_contract(c, tu.BTC_SPEC, tu.contract_created_ms(c))
    # D1/H4/H1 present with BEARISH bias = affirmatively opposed to a LONG setup; no M1/M5
    # bars so no objective sweep can preempt the thesis-invalidation branch.
    bars = {k: v for k, v in tu.synth_btc_short_bars(stage="TOUCH_ONLY").items() if k in ("H1", "H4", "D1")}
    out = _eval(pipe, "BTC-HTF-OPP", bars, "46500.00", "46501.00", T0 + 10 * MIN)
    assert out.evidence["live_htf"]["d1_aligned"] is False, out.evidence["live_htf"]["d1_aligned"]
    assert out.evidence["ilos"]["thesis_inv_ast"]["status"] == "PASS", out.evidence["ilos"]["thesis_inv_ast"]
    assert out.evidence["ilos"]["objective_status"] == "THESIS_INVALIDATED", out.evidence["ilos"]
    assert out.evidence["ilos"]["needs_reanalysis"] is True
    assert out.engine_status == "NEEDS_REANALYSIS", out.engine_status
    row = db.get_setup("BTC-HTF-OPP", 1)
    assert "thesis invalidation" in row["needs_reanalysis_reason"], row["needs_reanalysis_reason"]
    assert db.list_setups(active_only=True) == []
    db.close()
    print("PASS check_available_opposed_false_keeps_genuine_invalidation")


def check_shared_evaluator_opposed_false_still_invalidates():
    # Evaluator-level guard: a genuine False fact still satisfies equals:false end to end.
    c = parse_and_validate_contract(tu.scenario_a_short(setup_id="BTC-HTF-OPP2"), tu.BTC_SPEC)
    c["ilos_context"]["thesis_invalidation_conditions"] = {"op": "FACT", "key": "d1_aligned", "equals": False}
    r = evaluate_ilos_v2(c, {}, {"htf_available": True, "d1_aligned": False, "h4_aligned": False,
                                 "h1_aligned": False, "live_htf_aligned": False})
    assert r["thesis_inv_ast"]["status"] == "PASS", r["thesis_inv_ast"]
    assert r["objective_status"] == "THESIS_INVALIDATED" and r["needs_reanalysis"] is True, r
    print("PASS check_shared_evaluator_opposed_false_still_invalidates")


# ---------------------------------------------------------------- engine-side producer

def check_engine_declared_unknown_bias_is_not_false_invalidation():
    c = parse_and_validate_contract(tu.scenario_a_short(setup_id="BTC-HTF-ENG1"), tu.BTC_SPEC)
    c["ilos_context"]["d1_bias"] = "UNKNOWN"
    c["ilos_context"]["thesis_invalidation_conditions"] = {"op": "FACT", "key": "d1_aligned", "equals": False}
    r = engine_evaluate_ilos(c, {})
    assert r["thesis_inv_ast"]["status"] == "UNKNOWN", r["thesis_inv_ast"]
    assert "THESIS_INVALIDATED" not in json.dumps(r), r
    assert r.get("needs_reanalysis") is False, r
    print("PASS check_engine_declared_unknown_bias_is_not_false_invalidation")


def check_engine_declared_opposed_bias_still_invalidates():
    c = parse_and_validate_contract(tu.scenario_a_short(setup_id="BTC-HTF-ENG2"), tu.BTC_SPEC)
    c["ilos_context"]["d1_bias"] = "BULLISH"  # want BEARISH for SHORT -> genuinely opposed
    c["ilos_context"]["thesis_invalidation_conditions"] = {"op": "FACT", "key": "d1_aligned", "equals": False}
    r = engine_evaluate_ilos(c, {})
    assert r["thesis_inv_ast"]["status"] == "PASS", r["thesis_inv_ast"]
    # engine-side vocabulary for the genuine invalidation is THESIS_CHANGED (unchanged behavior)
    assert r["objective_status"] == "THESIS_CHANGED" and r["needs_reanalysis"] is True, r
    print("PASS check_engine_declared_opposed_bias_still_invalidates")


if __name__ == "__main__":
    check_producer_unavailable_htf_yields_none()
    check_producer_per_timeframe_tristate()
    check_producer_available_aligned_true_and_opposed_false()
    check_unavailable_d1_no_thesis_invalidation_stays_watching()
    check_unavailable_h4_h1_no_thesis_invalidation_stays_watching()
    check_second_evaluation_processes_setup_after_data_returns()
    check_available_aligned_true_never_matches_equals_false()
    check_available_opposed_false_keeps_genuine_invalidation()
    check_shared_evaluator_opposed_false_still_invalidates()
    check_engine_declared_unknown_bias_is_not_false_invalidation()
    check_engine_declared_opposed_bias_still_invalidates()
    print("ALL HTF FACT TRI-STATE CHECKS PASSED (CPython 3.11.2 local)")
