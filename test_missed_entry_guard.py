"""MISSED_ENTRY blocker regression tests (production failure XAUUSD-20261222-1717-PR44-B-LONG).

An unexpired, structurally valid fresh setup with no technical confirmation and no eligible entry
must NOT become MISSED_ENTRY merely because current price is beyond a future LONG entry (above it),
a future SHORT entry (below it), the chase limit or TP1, or because ILOS/collection/trap are
PENDING or feed/news/session gates block execution: it must stay WATCHING and active for
subsequent evaluations. All gates stay fail-closed; no confirmation, execution validity or
ENTER NOW is fabricated.

A genuinely confirmed/eligible opportunity that later becomes stale must STILL produce
MISSED_ENTRY / DO-NOT-CHASE semantics ("(never chase)"), never a late ENTER NOW.

Existing invalidation and ILOS PENDING/UNKNOWN/FAIL tests are intentionally unchanged; the full
suites (test_zf_v6 / test_unified_v6 / test_phase5b ...) prove they still pass.

Run: python test_missed_entry_guard.py   (CI runs it on Python 3.13)
"""
import sys
from decimal import Decimal

import test_unified_v6 as tu      # shared synthetic harness
import test_zf_v6 as tz           # ZeroFloatEngine harness (existing tests untouched)
from zf_v6.config import ZFConfig
from zf_v6.db import ZFDatabase
from zf_v6.market_feed import Tick
from zf_v6.models import compute_model_execution_zone
from zf_v6.unified_authority import UnifiedV6Pipeline

T0 = tu.T0
MIN = tu.MIN_MS


def _b_long_fresh():
    """Future LONG pullback contract. The fixture's Scenario-B ILOS conditions are neutralized to
    the always-unknown shape (`never_triggered`, same as scenario_a_short) so this test exercises
    the MISSED_ENTRY guard, not the Scenario-B objective-transition rules."""
    c = tu.scenario_b_long(thesis_dir="LONG")
    c["ilos_context"]["relevant_htf_conditions"] = {"op": "FACT", "key": "never_triggered"}
    c["ilos_context"]["thesis_invalidation_conditions"] = {"op": "FACT", "key": "never_triggered"}
    return c


def _pre_long_bars():
    """Long-side market bars BEFORE the SSL sweep/displacement/MSS: collection stays PENDING
    (the synthetic builder's M5/M15 aggregates would carry the sweep, so only HTF + pre-sweep M1)."""
    lb = tu.synth_btc_long_bars()
    return {"H1": lb["H1"], "H4": lb["H4"], "D1": lb["D1"], "M1": lb["M1"][:10]}


def _eval(pipe, cid, bars, bid, ask, now, connected=True, queue_fault=None, news_events=()):
    t = Tick.from_raw("BTCUSD", bid, ask, now, now, 1)
    return pipe.evaluate(cid, 1, tick=t, raw_bars_by_tf=bars, connected=connected, now_ms=now,
                         news_events=news_events, spread_baseline=10.0, queue_fault=queue_fault)


def _assert_no_fabrication(out, db):
    assert out.confirmation_complete is False, out.confirmation_complete
    assert out.execution_valid is False, out.execution_valid
    assert out.zero_float_status != "PASS", out.zero_float_status
    assert out.should_enqueue_outbox is False and out.should_emit_live is False, out
    assert out.first_eligible_event_ts_ms is None, out.first_eligible_event_ts_ms
    # Never a late / phantom ENTER NOW (informational Unified lifecycle notifications from
    # genuinely observed transitions are allowed - Task 21).
    assert [i for i in db.list_outbox() if not i["outbox_id"].startswith("NOTIF:")] == [], db.list_outbox()


def check_fresh_future_long_below_price_stays_watching():
    """Fresh future LONG (zone below current price; price beyond the chase limit): the anti-chase
    guard fires at the model layer but WITHOUT confirmed/eligible evidence it must NOT park the
    setup -> WATCHING, active, nothing fabricated."""
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, tu.PAPER_CFG)
    c = _b_long_fresh()
    pipe.register_contract(c, tu.BTC_SPEC, tu.contract_created_ms(c))
    out = _eval(pipe, "BTC-SCEN-B-LONG", _pre_long_bars(), "45100.00", "45101.00", T0 + 10 * MIN)
    assert out.engine_status == "WATCHING" and out.final_decision == "WAIT", (out.engine_status, out.final_decision)
    assert out.engine_status != "MISSED_ENTRY"
    assert out.technical_confirmation_ts_ms is None, out.technical_confirmation_ts_ms
    # The premature trigger (price beyond max_chase_price) IS present in this scenario:
    assert any("never chase" in r for r in out.blocking_reasons), out.blocking_reasons
    _assert_no_fabrication(out, db)
    assert [r["setup_id"] for r in db.list_setups(active_only=True)] == ["BTC-SCEN-B-LONG"]
    db.close()
    print("PASS check_fresh_future_long_below_price_stays_watching")


def check_fresh_future_short_above_price_stays_watching():
    """Fresh future SHORT (zone above current price; price below the chase limit): symmetric case
    -> WATCHING, never MISSED_ENTRY."""
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, tu.PAPER_CFG)
    c = tu.scenario_a_short()
    pipe.register_contract(c, tu.BTC_SPEC, tu.contract_created_ms(c))
    out = _eval(pipe, "BTC-SCEN-A-SHORT", tu.synth_btc_short_bars(stage="TOUCH_ONLY"),
                "46500.00", "46501.00", T0 + 15 * MIN)
    assert out.engine_status == "WATCHING" and out.final_decision == "WAIT", (out.engine_status, out.final_decision)
    assert out.technical_confirmation_ts_ms is None, out.technical_confirmation_ts_ms
    assert any("never chase" in r for r in out.blocking_reasons), out.blocking_reasons
    _assert_no_fabrication(out, db)
    assert [r["setup_id"] for r in db.list_setups(active_only=True)] == ["BTC-SCEN-A-SHORT"]
    db.close()
    print("PASS check_fresh_future_short_above_price_stays_watching")


def check_second_evaluation_still_processes_same_setup():
    """The parked-fix regression: after the first evaluation the setup must remain WATCHING/active
    and a second evaluation must still fully process it (not short-circuit / not vanish)."""
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, tu.PAPER_CFG)
    c = _b_long_fresh()
    pipe.register_contract(c, tu.BTC_SPEC, tu.contract_created_ms(c))
    pre = _pre_long_bars()
    out1 = _eval(pipe, "BTC-SCEN-B-LONG", pre, "45100.00", "45101.00", T0 + 10 * MIN)
    out2 = _eval(pipe, "BTC-SCEN-B-LONG", pre, "45100.00", "45101.00", T0 + 11 * MIN)
    assert out1.engine_status == "WATCHING" and out2.engine_status == "WATCHING", (out1.engine_status, out2.engine_status)
    assert out2.gate_matrix, "second evaluation must process the full gate matrix again"
    assert out2.technical_confirmation_ts_ms is None and out2.first_eligible_event_ts_ms is None
    assert [i for i in db.list_outbox() if not i["outbox_id"].startswith("NOTIF:")] == []
    assert [r["setup_id"] for r in db.list_setups(active_only=True)] == ["BTC-SCEN-B-LONG"]
    db.close()
    print("PASS check_second_evaluation_still_processes_same_setup")


def check_pending_collection_and_blocks_cannot_create_missed_entry():
    """Pending collection + stale/disconnected feed + queue fault + NY-lunch session block +
    news-calendar-required (missing calendar = hard safety block): all fail-closed, but none of
    them may create MISSED_ENTRY."""
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, tu.PAPER_CFG)   # require_news_calendar=True
    c = tu.scenario_a_short()
    pipe.register_contract(c, tu.BTC_SPEC, tu.contract_created_ms(c))
    now = T0 + 4 * 60 * MIN + 30 * MIN           # 12:30 NY -> is_ny_lunch session block
    out = _eval(pipe, "BTC-SCEN-A-SHORT", tu.synth_btc_short_bars(stage="TOUCH_ONLY"),
                "46500.00", "46501.00", now, connected=False, queue_fault="STALE_TEST", news_events=None)
    assert out.engine_status == "WATCHING", out.engine_status          # never MISSED_ENTRY
    assert out.final_decision == "WAIT", out.final_decision
    g = out.gate_matrix
    assert g["U04_BROKER_CONNECTED"]["status"] == "FAIL", g["U04_BROKER_CONNECTED"]      # feed block
    assert g["U08_SESSION_KILL_ZONE"]["status"] == "FAIL", g["U08_SESSION_KILL_ZONE"]    # session block
    assert g["U06_HARD_SAFETY_BLOCKS"]["status"] == "FAIL", g["U06_HARD_SAFETY_BLOCKS"]  # news/feed safety
    assert g["U11_COLLECTION_SWEEP"]["status"] == "PENDING", g["U11_COLLECTION_SWEEP"]   # collection pending
    _assert_no_fabrication(out, db)
    db.close()
    print("PASS check_pending_collection_and_blocks_cannot_create_missed_entry")


def check_genuine_late_confirmation_still_missed_entry_do_not_chase():
    """A genuinely CONFIRMED opportunity (technical confirmation recorded) that later becomes
    stale must still produce MISSED_ENTRY with DO-NOT-CHASE semantics, never a late ENTER NOW."""
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, tu.PAPER_CFG)
    c = tu.scenario_a_short(max_spread="0.50")   # wide spread keeps it CONFIRMED_AWAITING_ENTRY
    pipe.register_contract(c, tu.BTC_SPEC, tu.contract_created_ms(c))
    out1 = _eval(pipe, "BTC-SCEN-A-SHORT", tu.synth_btc_short_bars(), "47020.00", "47060.00", T0 + 15 * MIN)
    assert out1.engine_status == "CONFIRMED_AWAITING_ENTRY", out1.engine_status
    assert out1.confirmation_complete is True and out1.technical_confirmation_ts_ms is not None
    # Later: price runs beyond max_chase_price -> genuine late -> MISSED_ENTRY / DO NOT CHASE.
    out2 = _eval(pipe, "BTC-SCEN-A-SHORT", tu.synth_btc_short_bars(), "46700.00", "46701.00", T0 + 16 * MIN)
    assert out2.engine_status == "MISSED_ENTRY" and out2.final_decision == "MISSED_ENTRY", (out2.engine_status,)
    assert out2.technical_confirmation_ts_ms is not None                    # the evidence that made it genuine
    assert any("never chase" in r for r in out2.blocking_reasons), out2.blocking_reasons  # DO NOT CHASE
    # Never a late ENTER NOW: the only outbox items are informational Unified lifecycle
    # notifications (Task 21): the TECHNICALLY CONFIRMED wait notice from out1 and the
    # MISSED ENTRY / DO NOT CHASE notice from out2 - never an ENTER NOW candidate.
    assert out2.should_enqueue_outbox is False
    obx = db.list_outbox()
    assert all(i["outbox_id"].startswith("NOTIF:") for i in obx), obx
    assert any(i["outbox_id"].startswith("NOTIF:MISSED_ENTRY:") for i in obx), obx
    db.close()
    print("PASS check_genuine_late_confirmation_still_missed_entry_do_not_chase")


def check_genuine_late_engine_and_eligibility_paths_preserved():
    """ZeroFloatEngine single-eval genuine late (existing test_zf_v6 #13 semantics, unchanged) and
    the eligibility-late path (aborted dispatch -> MARKED_MISSED_ENTRY) both still fire."""
    # Engine genuine: full confirmation + price beyond chase -> MISSED_ENTRY (unchanged).
    out, _eng, db = tz.run_eval(tz.base_short_contract(), tz.make_clean_short_bars(), bid="1996.50", ask="1996.70")
    assert out.engine_status == "MISSED_ENTRY" and not out.execution_valid, out.engine_status
    assert any("never chase" in r for r in out.blocking_reasons), out.blocking_reasons
    db.close()
    # Engine premature class: same beyond-chase price WITHOUT completed confirmation -> WATCHING.
    out, _eng, db = tz.run_eval(tz.base_short_contract(), tz.make_clean_short_bars(no_disp=True), bid="1996.50", ask="1996.70")
    assert out.engine_status == "WATCHING" and out.confirmation_complete is False, (out.engine_status,)
    db.close()
    # Eligibility-late: immediate-entry-only contract aborted before delivery -> explicit MISSED_ENTRY.
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, ZFConfig(mode="live", live_enter_now_enabled=True))
    c = tu.scenario_a_short()
    pipe.register_contract(c, tu.BTC_SPEC, tu.contract_created_ms(c))
    res = pipe.rearm_after_aborted_dispatch("BTC-SCEN-A-SHORT", 1, "STALE_OUT_OF_RANGE", T0 + 16 * MIN)
    assert res["action"] == "MARKED_MISSED_ENTRY", res
    assert db.get_setup("BTC-SCEN-A-SHORT", 1)["engine_status"] == "MISSED_ENTRY"
    # Never a late ENTER NOW: only the informational MISSED ENTRY notification may be queued.
    obx = db.list_outbox()
    assert all(i["outbox_id"].startswith("NOTIF:MISSED_ENTRY:") for i in obx), obx
    db.close()
    print("PASS check_genuine_late_engine_and_eligibility_paths_preserved")


def check_model_boundary_late_verdict_preserved():
    """Do not weaken genuine late detection at the model layer: with verified collection evidence,
    a price beyond the authorized execution boundaries still reports missed_entry (the engine is
    what now demands confirmed/eligible evidence before honoring it)."""
    c = tu.scenario_a_short()
    col = {
        "sweep": {"confirmed": True, "sweep_ts_ms": T0 + 5 * MIN, "sweep_level": "47038.00",
                  "sweep_extreme": "47038.00"},
        "displacement": {"confirmed": True, "displacement_ts_ms": T0 + 6 * MIN,
                         "fvg_created": {"lower": "46980.00", "upper": "46995.00", "boundary_mode": "WICK"}},
        "structure_shift": {"confirmed": True, "timestamp_ms": T0 + 7 * MIN},
    }
    res = compute_model_execution_zone(c, executable_price=Decimal("46850.00"), collection_result=col,
                                       ifvg_result={"status": "PENDING"}, bars_by_tf={})
    assert res["missed_entry"] is True and res["status"] == "FAIL", (res["status"], res["missed_entry"])
    assert "outside authorized range" in res["reason"], res["reason"]
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, tu.PAPER_CFG)
    pipe.register_contract(c, tu.BTC_SPEC, tu.contract_created_ms(c))
    # and the same model-level verdict with NO prior confirmation/eligibility must stay WATCHING:
    out = _eval(pipe, "BTC-SCEN-A-SHORT", tu.synth_btc_short_bars(stage="TOUCH_ONLY"), "46850.00", "46851.00", T0 + 15 * MIN)
    assert out.engine_status == "WATCHING", out.engine_status
    assert out.technical_confirmation_ts_ms is None
    assert [i for i in db.list_outbox() if not i["outbox_id"].startswith("NOTIF:")] == []
    db.close()
    print("PASS check_model_boundary_late_verdict_preserved")


if __name__ == "__main__":
    print(f"=== missed-entry guard tests — python {sys.version.split()[0]} ===")
    check_fresh_future_long_below_price_stays_watching()
    check_fresh_future_short_above_price_stays_watching()
    check_second_evaluation_still_processes_same_setup()
    check_pending_collection_and_blocks_cannot_create_missed_entry()
    check_genuine_late_confirmation_still_missed_entry_do_not_chase()
    check_genuine_late_engine_and_eligibility_paths_preserved()
    check_model_boundary_late_verdict_preserved()
    print("ALL MISSED-ENTRY GUARD TESTS PASSED")
