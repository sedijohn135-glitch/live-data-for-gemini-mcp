"""Phase 5B Comprehensive Verification Suite (5B.1 through 5B.10).

ALL market events are deterministic synthetic fixtures; Scenario A & B levels are the
EXACT unmodified original BTCUSD levels per User Decision 1 (Main DOL = 45535.87 TP2/PDL/SSL,
secondary SSL = 45484.50 PWL, intermediate = 46129.13 TP1, TP3 = 45036.87; NO 44520.00 substitution!).
Zero remote network calls. Zero live broker calls. Zero real Telegram delivery.
"""
import asyncio
import json
from datetime import datetime, timezone
from decimal import Decimal
from unittest import mock

import ctrader
import test_unified_v6 as u6
from zf_v6.agent_bridge import FLAG_POLICY, HARD_FALSE_CONFIRM_PROOFS, run_unified_agents
from zf_v6.collection import evaluate_collection
from zf_v6.config import ZFConfig
from zf_v6.conflicts import (
    APPROVED_LIVE_POLICIES,
    PAPER_ONLY_DEV_PROFILE,
    STRATEGY_CONFLICTS,
    canonical_paper_resolutions,
    is_approved_for_live,
)
from zf_v6.db import ZFDatabase
from zf_v6.decimal_utils import SymbolSpec, to_decimal
from zf_v6.event_stream import EventMarketCache
from zf_v6.market_feed import Bar, MIN_MS, Tick, check_data_health
from zf_v6.outbox import OutboxDispatcher
from zf_v6.post_signal import PostSignalMonitor
from zf_v6.risk import evaluate_risk_and_rr
from zf_v6.shared_facts import build_shared_facts
from zf_v6.trap_rubric import compute_proposed_trap_score
from zf_v6.unified_authority import UnifiedV6Pipeline

BTC_SPEC = SymbolSpec.from_digits("BTCUSD", 2, pip_position=0, tick_size="0.01")
T_INACTIVE = int(datetime(2026, 12, 16, 11, 30, tzinfo=timezone.utc).timestamp() * 1000)  # 06:30 EST (KZ inactive)
T_ACTIVE = int(datetime(2026, 12, 16, 13, 0, tzinfo=timezone.utc).timestamp() * 1000)     # 08:00 EST (strict 07:00-09:00 NY!)
PAPER_CFG = ZFConfig(mode="paper", live_enter_now_enabled=False, paper_dev_profile="paper_c01_c14",
                     require_news_calendar=True, require_spread_baseline=False)


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat()


def exact_scenario_a(created_ms: int = T_ACTIVE, model_id: int = 1, allow_rearm: bool = True) -> dict:
    """EXACT unmodified original BTCUSD Scenario A SHORT (User Decision 1: Main DOL = 45535.87!)."""
    c = u6.scenario_a_short(
        setup_id="BTC-ORIG-A-SHORT",
        created_at=_iso(created_ms),
        valid_until=_iso(created_ms + 8 * 3_600_000),
        primary_model=model_id,
        exec_method="FIRST_VALID_RETRACEMENT" if model_id == 1 else "MARKET_ON_CONFIRMED_CLOSE",
        post_action="WAIT_FOR_RETRACEMENT_TOUCH" if model_id == 1 else "EXECUTE_IMMEDIATELY_ON_QUOTE",
        retracement_required=(model_id == 1),
        boundary_mode="BODY",
    )
    # Apply EXACT User Decision 1 objective structure (Main DOL = TP2/PDL/SSL 45535.87 — NOT TP3!)
    c["ilos_context"]["primary_liquidity_objective"] = {"level": "45535.87", "side": "SSL"}
    c["ilos_context"]["original_primary_objective"] = {"level": "45535.87", "side": "SSL"}
    c["ilos_context"]["scenario_objective"] = {"level": "45535.87", "side": "SSL"}
    c["ilos_context"]["current_dol"] = {"level": "45535.87", "side": "SSL"}
    c["ilos_context"]["secondary_ssl"] = {"level": "45484.50", "side": "SSL"}
    c["ilos_context"]["intermediate_target"] = {"level": "46129.13", "side": "SSL"}
    c["original_levels"]["asian_high_context"] = "46664.50"
    c["execution_model"]["allow_retracement_rearm"] = allow_rearm
    return c


def exact_scenario_b(created_ms: int = T_INACTIVE) -> dict:
    """EXACT unmodified original BTCUSD Scenario B LONG (NO 44520.00 substitution!)."""
    c = u6.scenario_b_long(thesis_dir="SHORT")
    c["identity"]["created_at"] = _iso(created_ms)
    c["identity"]["valid_until"] = _iso(created_ms + 8 * 3_600_000)
    c["identity"]["setup_id"] = "BTC-ORIG-B-LONG"
    # Replace synthetic 44520.00 with exact original PDL/SSL 45535.87!
    c["ilos_context"]["primary_liquidity_objective"] = {"level": "45535.87", "side": "SSL"}
    c["ilos_context"]["original_primary_objective"] = {"level": "45535.87", "side": "SSL"}
    c["ilos_context"]["objective_collection_required"] = {"level": "45535.87", "side": "SSL"}
    c["trap_context"]["required_liquidity_events"] = [{"side": "SSL", "level": "45535.87", "timeframe": "M1"}]
    c["collection_requirements"]["required_sweep_levels"] = ["45535.87"]
    c["collection_requirements"]["sweep_sequence"] = ["SSL_SWEEP_45535_87", "BULLISH_DISP", "BULLISH_MSS"]
    return c


def test_5b8_exact_decimal_rr_and_cost_fields():
    c = exact_scenario_a(T_ACTIVE)
    # 1. BID = 46920.00 -> exact unrounded TP1=1.412267857, TP2/DOL=2.471660714, TP3=3.362732143
    t1 = Tick.from_raw("BTCUSD", "46920.00", "46930.00", T_ACTIVE + 14 * MIN_MS, T_ACTIVE + 14 * MIN_MS, 1)
    r1 = evaluate_risk_and_rr(c, t1, BTC_SPEC)
    assert r1["status"] == "FAIL", r1
    assert r1["main_dol"] == "45535.87", r1
    assert r1["gross_rr_per_target"]["tp1"].startswith("1.412267857"), r1["gross_rr_per_target"]
    assert r1["gross_rr_per_target"]["tp2"].startswith("2.471660714"), r1["gross_rr_per_target"]
    assert Decimal(r1["gross_rr_per_target"]["tp3"]).quantize(Decimal("0.000000001")) == Decimal("3.362732143"), r1["gross_rr_per_target"]
    assert r1["gross_rr_per_target"]["main_dol"] == r1["gross_rr_per_target"]["tp2"]
    assert r1["estimated_net_rr_per_target"]["tp1"] is None
    assert r1["commission_model"] == "UNKNOWN_NOT_INVENTED"
    assert r1["slippage_assumption"] == "UNKNOWN_NOT_INVENTED"
    assert r1["spread_handling"] == "EMBEDDED_IN_EXECUTABLE_QUOTE_SIDE_NO_DOUBLE_COUNT"
    assert r1["projected_entry_used"] is False

    # 2. BID = 47034.00 -> exact unrounded TP1=2.028856502, TP2/DOL=3.359035874, TP3=4.477869955
    t2 = Tick.from_raw("BTCUSD", "47034.00", "47044.00", T_ACTIVE + 14 * MIN_MS, T_ACTIVE + 14 * MIN_MS, 2)
    r2 = evaluate_risk_and_rr(c, t2, BTC_SPEC)
    assert r2["status"] == "PASS", r2
    assert Decimal(r2["gross_rr_per_target"]["tp1"]).quantize(Decimal("0.000000001")) == Decimal("2.028856502"), r2["gross_rr_per_target"]
    assert Decimal(r2["gross_rr_per_target"]["tp2"]).quantize(Decimal("0.000000001")) == Decimal("3.359035874"), r2["gross_rr_per_target"]
    assert Decimal(r2["gross_rr_per_target"]["tp3"]).quantize(Decimal("0.000000001")) == Decimal("4.477869955"), r2["gross_rr_per_target"]

    # 3. BID = 47062.41 (projected entry price quoted live) -> PASS
    t3 = Tick.from_raw("BTCUSD", "47062.41", "47072.41", T_ACTIVE + 14 * MIN_MS, T_ACTIVE + 14 * MIN_MS, 3)
    r3 = evaluate_risk_and_rr(c, t3, BTC_SPEC)
    assert r3["status"] == "PASS" and Decimal(r3["gross_rr_per_target"]["tp1"]) > Decimal("2.2")

    # 4. Exact TP1=2.0 boundary: 3*E = 2*SL + TP1 = 94960 + 46129.13 = 141089.13 -> E = 47029.71!
    t_b_pass = Tick.from_raw("BTCUSD", "47029.71", "47039.71", T_ACTIVE + 14 * MIN_MS, T_ACTIVE + 14 * MIN_MS, 4)
    t_b_fail = Tick.from_raw("BTCUSD", "47029.70", "47039.70", T_ACTIVE + 14 * MIN_MS, T_ACTIVE + 14 * MIN_MS, 5)
    assert evaluate_risk_and_rr(c, t_b_pass, BTC_SPEC)["status"] == "PASS"
    assert evaluate_risk_and_rr(c, t_b_fail, BTC_SPEC)["status"] == "FAIL"

    # 5. SL boundary: entry == SL -> FAIL (zero risk)
    t_sl = Tick.from_raw("BTCUSD", "47480.00", "47490.00", T_ACTIVE + 14 * MIN_MS, T_ACTIVE + 14 * MIN_MS, 6)
    assert evaluate_risk_and_rr(c, t_sl, BTC_SPEC)["status"] == "FAIL"

    # 6. Cross-field DOL guard: mismatched current_dol vs scenario_objective -> FAIL!
    c_bad = json.loads(json.dumps(c))
    c_bad["ilos_context"]["scenario_objective"] = {"level": "45535.87", "side": "SSL"}
    c_bad["ilos_context"]["current_dol"] = {"level": "45036.87", "side": "SSL"}
    r_bad = evaluate_risk_and_rr(c_bad, t2, BTC_SPEC)
    assert r_bad["status"] == "FAIL", r_bad
    print("OK 5B.8: Exact BTCUSD Scenario A Decimal RR, boundaries, cost honesty & DOL cross-field guard")


def test_5b3_ctrader_per_side_and_bar_close():
    ct = ctrader.CTrader("id", "sec", {"access": "a", "refresh": "r"})
    ct.symbols["BTCUSD"] = 100
    closed_events = []
    ct.add_bar_close_listener(lambda sid, tf, bar, rx: closed_events.append((sid, tf, bar[0])))

    m1 = ct._handle_spot_payload({"symbolId": 100, "bid": "4703400000", "timestamp": 1000,
                                  "trendbar": [{"period": "M1", "low": "4700000000", "utcTimestampInMinutes": 10}]}, now_ms=1010)
    assert m1["quote_validity"] == "MISSING_SIDE" and m1["broker_sequence"] is None and m1["local_ingress_sequence"] == 1
    assert ct.prices[100] == {"bid": 47034.0}
    m2 = ct._handle_spot_payload({"symbolId": 100, "ask": "4704400000", "timestamp": 41000,
                                  "trendbar": [{"period": "M1", "low": "4701000000", "utcTimestampInMinutes": 11}]}, now_ms=41010)
    assert m2["quote_validity"] == "STALE_OPPOSITE_SIDE"
    assert m2["bid_receive_ts_ms"] == 1010 and m2["ask_receive_ts_ms"] == 41010
    assert len(closed_events) == 1 and closed_events[0] == (100, "M1", 10 * MIN_MS)
    m3 = ct._handle_spot_payload({"symbolId": 100, "bid": "4705000000", "ask": "4704000000", "timestamp": 41100}, now_ms=41110)
    assert m3["quote_validity"] == "CROSSED_QUOTE"
    bad_tick = Tick.from_raw("BTCUSD", "47050.00", "47040.00", 41100, 41110, 0, quote_validity="CROSSED_QUOTE")
    rep = check_data_health("BTCUSD", tick=bad_tick, bars_by_tf={}, connected=True, now_ms=41120)
    assert not rep.reliable and any("CROSSED" in x for x in rep.issues), rep
    print("OK 5B.3: cTrader independent per-side timestamps, seq separation, crossed/stale detection & bar-close rollover")


def test_5b1_5b2_5b4_batch_race_and_revalidation():
    import zf_v6.shared_facts as _sf

    async def _run():
        db = ZFDatabase(":memory:")
        live_cfg = ZFConfig(mode="live", live_enter_now_enabled=True)
        pipe = UnifiedV6Pipeline(db, live_cfg)
        c = exact_scenario_a(T_ACTIVE, model_id=1, allow_rearm=True)
        pipe.register_contract(c, BTC_SPEC, T_ACTIVE)
        bars = u6.synth_btc_short_bars(T_ACTIVE)
        cache = EventMarketCache()
        cache.warm_from_bars("BTCUSD", bars, T_ACTIVE + 14 * MIN_MS)
        cache.set_news([], T_ACTIVE + 14 * MIN_MS)
        outbox = OutboxDispatcher(db, live_cfg)

        sent = []
        orig_approved = _sf.is_approved_for_live
        _sf.is_approved_for_live = lambda cid, res: True
        try:
            # --- Case A: OUTSIDE -> INSIDE (47034) -> OUTSIDE (46910) inside same batch! ---
            t_out1 = Tick.from_raw("BTCUSD", "46920.00", "46930.00", T_ACTIVE + 14 * MIN_MS + 100, T_ACTIVE + 14 * MIN_MS + 100, 1)
            t_in = Tick.from_raw("BTCUSD", "47034.00", "47044.00", T_ACTIVE + 14 * MIN_MS + 200, T_ACTIVE + 14 * MIN_MS + 200, 2)
            t_out2 = Tick.from_raw("BTCUSD", "46910.00", "46920.00", T_ACTIVE + 14 * MIN_MS + 300, T_ACTIVE + 14 * MIN_MS + 300, 3)
            for tk in (t_out1, t_in, t_out2):
                cache.ingest_tick(tk)
            pipe.evaluate("BTC-ORIG-A-SHORT", 1, tick=t_out1, raw_bars_by_tf=bars, connected=True, now_ms=t_out1.received_ms, news_events=[], spread_baseline=10.0)
            ob_in = pipe.evaluate("BTC-ORIG-A-SHORT", 1, tick=t_in, raw_bars_by_tf=bars, connected=True, now_ms=t_in.received_ms, news_events=[], spread_baseline=10.0)
            assert ob_in.should_enqueue_outbox is True, ob_in.blocking_reasons
            pipe.evaluate("BTC-ORIG-A-SHORT", 1, tick=t_out2, raw_bars_by_tf=bars, connected=True, now_ms=t_out2.received_ms, news_events=[], spread_baseline=10.0)

            aborted_log = []

            def _reval(item, lt, now):
                fo = pipe.evaluate(item["setup_id"], item["setup_version"], tick=lt, raw_bars_by_tf=bars,
                                   connected=True, now_ms=now, news_events=[], spread_baseline=10.0,
                                   persist=False, for_dispatch_revalidation=True)
                return fo.final_decision == "ENTER NOW", ",".join(fo.blocking_reasons), fo.telegram_text, {"dispatch_quote": fo.evidence.get("risk", {}).get("executable_price")}

            async def _send(txt):
                sent.append(txt)
                return True

            res = await outbox.dispatch_pending(
                send_fn=_send, latest_tick_fn=cache.latest_tick, safety_ok_fn=lambda s, sym, v: (True, "ok"),
                now_ms_fn=lambda: t_out2.received_ms + 10, revalidate_dispatch_fn=_reval,
                on_abort_fn=lambda it, rsn, ts: (pipe.rearm_after_aborted_dispatch(it["setup_id"], it["setup_version"], rsn, ts), aborted_log.append(rsn)),
            )
            assert not sent and res[0]["dispatch_state"] == "DISPATCH_ABORTED" and aborted_log
            assert db.get_setup("BTC-ORIG-A-SHORT", 1)["engine_status"] == "CONFIRMED_AWAITING_ENTRY"

            # --- Case B: Re-armed setup re-enters at 47036, newer valid tick 47038 updates ticket! ---
            t_re = Tick.from_raw("BTCUSD", "47036.00", "47046.00", T_ACTIVE + 14 * MIN_MS + 500, T_ACTIVE + 14 * MIN_MS + 500, 4)
            cache.ingest_tick(t_re)
            o_re = pipe.evaluate("BTC-ORIG-A-SHORT", 1, tick=t_re, raw_bars_by_tf=bars, connected=True, now_ms=t_re.received_ms, news_events=[], spread_baseline=10.0)
            assert o_re.should_enqueue_outbox is True, o_re.blocking_reasons
            assert o_re.trace_event["first_eligible_quote"] == "47034.00"
            t_newer = Tick.from_raw("BTCUSD", "47038.00", "47048.00", T_ACTIVE + 14 * MIN_MS + 550, T_ACTIVE + 14 * MIN_MS + 550, 5)
            cache.ingest_tick(t_newer)
            delivered_states = []
            res2 = await outbox.dispatch_pending(
                send_fn=_send, latest_tick_fn=cache.latest_tick, safety_ok_fn=lambda s, sym, v: (True, "ok"),
                now_ms_fn=lambda: t_newer.received_ms + 10, revalidate_dispatch_fn=_reval,
                on_delivery_fn=lambda it, st, ts, au: delivered_states.append(st),
            )
            assert len(sent) == 1 and "LIVE ENTRY BID: 47038.00" in sent[0], sent
            assert delivered_states == ["DELIVERY_ACKNOWLEDGED"] and res2[0]["dispatch_state"] == "DELIVERY_ACKNOWLEDGED"

            # --- Case C: Immediate-entry model aborted dispatch -> MISSED_ENTRY (never converted!) ---
            c_imm = exact_scenario_a(T_ACTIVE, model_id=4, allow_rearm=False)
            c_imm["identity"]["setup_id"] = "BTC-IMM-M4"
            pipe.register_contract(c_imm, BTC_SPEC, T_ACTIVE)
            act = pipe.rearm_after_aborted_dispatch("BTC-IMM-M4", 1, "spread spike", T_ACTIVE + 15 * MIN_MS)
            assert act["action"] == "MARKED_MISSED_ENTRY"
            assert db.get_setup("BTC-IMM-M4", 1)["engine_status"] == "MISSED_ENTRY"
        finally:
            _sf.is_approved_for_live = orig_approved
        db.close()

    asyncio.run(_run())
    print("OK 5B.1/5B.2/5B.4: Batch race fix, dispatch revalidation, live quote update, re-arm vs MISSED_ENTRY")


def test_5b5_5b6_audit_flags_qc_supervisor():
    from zf_v6.contract import parse_and_validate_contract
    c = parse_and_validate_contract(exact_scenario_a(T_ACTIVE), BTC_SPEC)
    bars = u6.synth_btc_short_bars(T_ACTIVE)
    tk = Tick.from_raw("BTCUSD", "47034.00", "47044.00", T_ACTIVE + 14 * MIN_MS, T_ACTIVE + 14 * MIN_MS, 1)
    shared = build_shared_facts(contract=c, spec=BTC_SPEC, tick=tk, raw_bars_by_tf=bars, connected=True,
                                now_ms=T_ACTIVE + 14 * MIN_MS, mode="paper", paper_dev_profile="paper_c01_c14",
                                news_events=[], spread_baseline=10.0,
                                external_facts={"critical_qc_issue": {"value": True, "detail": "synthetic schema error"},
                                                "critical_agent_failure": {"value": True, "detail": "synthetic crash"}})
    res = run_unified_agents(shared, run_spot_check=True)
    req_fields = {"raw_status", "raw_score", "raw_flags", "raw_evidence", "canonical_status",
                  "canonical_evidence", "effective_status", "policy_classification", "override_reason", "blocking_effect"}
    for k, rec in res["reconciled"].items():
        assert req_fields.issubset(rec.keys()), f"{k} missing fields: {req_fields - rec.keys()}"
    assert len(FLAG_POLICY) == 9
    assert {"PUSH_ERASED", "OPPOSITE_ENGULFING", "BACK_INTO_ZONE"} == HARD_FALSE_CONFIRM_PROOFS
    assert any("QC_CRITICAL_ISSUES" in b for b in res["safety_blocks"])
    assert any("SUPERVISOR_CRITICAL_FAULT" in b for b in res["safety_blocks"])
    assert res["supervisor_stuck"] and res["reconciled"]["supervisor"]["effective_status"] == "FAIL"
    print("OK 5B.5/5B.6: 10-field per-agent audit, 9 named flags, no retracement exemption, QC & Supervisor blocks")


def test_5b7_post_signal_real_agents_and_ledgers():
    db = ZFDatabase(":memory:")
    db.migrate()
    ps = PostSignalMonitor(db)
    bars = u6.synth_btc_short_bars(T_ACTIVE)
    ps.record_signal_emitted(setup_id="PS-T1", setup_version=1, symbol="BTCUSD", side="SHORT", mode="live",
                             reference_alert_price="47034.00", sl="47480.00", tp1="46129.13",
                             tp2="45535.87", tp3="45036.87", now_ms=T_ACTIVE,
                             zone_low="46947.24", zone_high="47174.93", invalidation_level="47452.93",
                             delivery_acked=True)
    m_rep = ps.run_trade_health_manager("PS-T1", 1, bars_m1=bars["M1"], bars_m5=bars["M5"],
                                        bid=47000.0, ask=47010.0, now_ms=T_ACTIVE + 10 * MIN_MS)
    f30_rep = ps.run_first30_guard("PS-T1", 1, bars_m5=bars["M5"], now_ms=T_ACTIVE + 10 * MIN_MS)
    h_rep = ps.run_stop_hunt_hunter(parent_setup_id="PS-T1", symbol="BTCUSD", side="SHORT",
                                    zone_low=46947.24, zone_high=47174.93, entry=47034.0, sl=47480.0, tp1=46129.13,
                                    bars_m1=bars["M1"], bars_m5=bars["M5"],
                                    hunt_from_ms=T_ACTIVE, hunt_until_ms=T_ACTIVE + 60 * MIN_MS, now_ms=T_ACTIVE + 15 * MIN_MS)
    for i in range(3):
        ps.record_accountant_outcome(ledger_kind="hypothetical", setup_id=f"H{i}", setup_version=1, worked=False, entered=False, now_ms=T_ACTIVE)
        ps.record_accountant_outcome(ledger_kind="paper_simulated", setup_id=f"P{i}", setup_version=1, worked=False, entered=True, now_ms=T_ACTIVE)
    assert ps.user_confirmed_daily_losses(T_ACTIVE) == 0
    ps.acknowledge_manual_entry("PS-T1", 1, "47030.00", T_ACTIVE + 1000, T_ACTIVE + 2000)
    ps.acknowledge_manual_exit("PS-T1", 1, "47480.00", T_ACTIVE + 60_000, T_ACTIVE + 61_000, worked=False)
    assert ps.user_confirmed_daily_losses(T_ACTIVE) == 1
    assert ps.invocations["manager"] == 1 and ps.invocations["first30"] == 1 and ps.invocations["hunter"] == 1
    assert ps.invocations["accountant"] == 7
    assert "health" in m_rep and "falseConfirmation" in f30_rep and "trapDetected" in h_rep
    db.close()
    print("OK 5B.7: Real manager, first30, hunter, accountant executed with 4 strictly isolated ledgers")


def test_5b9_original_no_trade_e2e_replay():
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, PAPER_CFG)
    ca = exact_scenario_a(created_ms=T_INACTIVE)
    ca["conflict_resolutions"] = {}  # raw Gemini contract without explicit conflict overrides -> labeled PAPER assumptions!
    cb = exact_scenario_b(created_ms=T_INACTIVE)
    pipe.register_contract(ca, BTC_SPEC, T_INACTIVE)
    pipe.register_contract(cb, BTC_SPEC, T_INACTIVE)

    # Phase 1: Original NO TRADE (06:30 EST KZ inactive, Grade D 1/3, Trap 6/9 ENGINEERING)
    bars_init = u6.synth_btc_short_bars(T_INACTIVE)
    bars_init["M1"] = bars_init["M1"][:10]
    t0 = Tick.from_raw("BTCUSD", "46920.00", "46930.00", T_INACTIVE + 5 * MIN_MS, T_INACTIVE + 5 * MIN_MS, 1)
    oa0 = pipe.evaluate("BTC-ORIG-A-SHORT", 1, tick=t0, raw_bars_by_tf=bars_init, connected=True, now_ms=T_INACTIVE + 5 * MIN_MS, news_events=[], spread_baseline=10.0)
    ob0 = pipe.evaluate("BTC-ORIG-B-LONG", 1, tick=t0, raw_bars_by_tf=bars_init, connected=True, now_ms=T_INACTIVE + 5 * MIN_MS, news_events=[], spread_baseline=10.0)
    assert oa0.final_decision == "WAIT"
    assert ob0.final_decision in ("NEEDS_NEW_ANALYSIS", "WAIT")
    assert json.loads(db.get_setup("BTC-ORIG-B-LONG", 1)["contract_json"])["ilos_context"]["primary_liquidity_objective"]["level"] == "45535.87"

    # Phase 2: NY AM KZ opens, Scenario A completes -> ENTER NOW at 47034 with Main DOL 45535.87!
    bars_ok = u6.synth_btc_short_bars(T_ACTIVE)
    t_go = Tick.from_raw("BTCUSD", "47034.00", "47044.00", T_ACTIVE + 14 * MIN_MS, T_ACTIVE + 14 * MIN_MS, 2)
    oa1 = pipe.evaluate("BTC-ORIG-A-SHORT", 1, tick=t_go, raw_bars_by_tf=bars_ok, connected=True, now_ms=T_ACTIVE + 14 * MIN_MS, news_events=[], spread_baseline=10.0)
    assert oa1.final_decision == "ENTER NOW", oa1.blocking_reasons
    assert oa1.evidence["risk"]["main_dol"] == "45535.87"
    assert oa1.paper_only_assumptions
    ob1 = pipe.evaluate("BTC-ORIG-B-LONG", 1, tick=t_go, raw_bars_by_tf=bars_ok, connected=True, now_ms=T_ACTIVE + 14 * MIN_MS, news_events=[], spread_baseline=10.0,
                        external_facts={"objective_collected": {"value": False, "timestamp_ms": T_ACTIVE + 14 * MIN_MS}})
    assert ob1.final_decision in ("NEEDS_NEW_ANALYSIS", "WAIT")
    db.close()
    print("OK 5B.9: Exact original NO TRADE E2E continuous replay & immutable context preserved")


def test_5b10_unified_registry_and_decoupled_c10():
    assert len(APPROVED_LIVE_POLICIES) == 14
    canon = canonical_paper_resolutions()
    assert set(canon.keys()) == set(STRATEGY_CONFLICTS.keys())
    for cid, pol in canon.items():
        assert pol in STRATEGY_CONFLICTS[cid].allowed_resolutions, f"drift on {cid}: {pol}"
        # Paper profile choices do not grant LIVE approval by themselves.
        # They may equal an independently operator-approved value.
        assert is_approved_for_live(cid, pol) is (
            pol in APPROVED_LIVE_POLICIES.get(cid, ())
        )

    # The paper profile is not a LIVE authority.
    # Verify explicitly that removing one operator approval fails closed.
    with mock.patch.dict(APPROVED_LIVE_POLICIES, {}, clear=True):
        for cid, pol in canon.items():
            assert is_approved_for_live(cid, pol) is False
    assert set(PAPER_ONLY_DEV_PROFILE.keys()).issubset(set(STRATEGY_CONFLICTS.keys()))
    from zf_v6.contract import parse_and_validate_contract
    c = parse_and_validate_contract(exact_scenario_a(T_ACTIVE), BTC_SPEC)
    bars_wick_only = u6.synth_btc_short_bars(T_ACTIVE)
    # Force bar 10 to close ABOVE BSL 47046.20 (wick penetration WITHOUT rejection close-back!)
    bars_wick_only["M1"][10] = u6.mk_bar("M1", T_ACTIVE, 10, 47035, 47120, 47030, 47080)
    col = evaluate_collection(c, bars_wick_only, htf_aligned=True)
    assert col["sweep"]["wick_penetration_confirmed"] is True
    assert col["sweep"]["rejection_close_back_confirmed"] is False
    tr = compute_proposed_trap_score(
        pool_defined=True, location_engaged=True, sweep_executed=True,
        rejection_close_back=False, shadow_delta_ok=False, displacement_ok=False,
        shift_ok=False, no_disqualifier=None, kill_zone_ok=True, data_sufficient=False,
    )
    assert tr["data_sufficient"] is False
    assert tr["components"].get("no_disqualifier_present", False) is False
    assert tr["score"] < 9
    assert tr["equivalence_to_gemini_original_established"] is False
    assert "original_gemini_trap_score" in tr and "live_trap_score" in tr
    print("OK 5B.10: Unified C01-C14 policy registry (zero enum drift) & decoupled C10 Trap rubric")


if __name__ == "__main__":
    test_5b8_exact_decimal_rr_and_cost_fields()
    test_5b3_ctrader_per_side_and_bar_close()
    test_5b1_5b2_5b4_batch_race_and_revalidation()
    test_5b5_5b6_audit_flags_qc_supervisor()
    test_5b7_post_signal_real_agents_and_ledgers()
    test_5b9_original_no_trade_e2e_replay()
    test_5b10_unified_registry_and_decoupled_c10()
    print("\nALL PHASE 5B VERIFICATION TESTS PASSED!")
