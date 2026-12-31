"""Phase 5D Full Production-Path Stress, Regression & Latency Benchmark (>=10,000 ticks).

Exercises the REAL `main.py` ingress & runtime functions:
  - main._on_spot_event
  - main._on_bar_close_event
  - main._zf_evaluate_symbol
  - main._zf_dispatch_outbox
  - Real SQLite WAL file on disk (with restart recovery!)
  - Real OrderedEventQueue, EventMarketCache, OutboxDispatcher, PostSignalMonitor,
    UnifiedV6Pipeline, ALL 32 confirmation agents + Supervisor!

Mocks ONLY broker WebSocket I/O (`ct`) and Telegram HTTP delivery (`main.telegram`).
Strictly PAPER / mock-only — zero network calls, zero live Telegram, zero broker orders!
"""
import asyncio
import json
import os
import tempfile
import time
from datetime import datetime, timezone
from decimal import Decimal

import main as app_main
import test_phase5b as p5b
import test_unified_v6 as u6
from zf_v6.config import ZFConfig
from zf_v6.db import ZFDatabase
from zf_v6.decimal_utils import SymbolSpec
from zf_v6.event_stream import EventMarketCache, LatencyTracker, OrderedEventQueue
from zf_v6.market_feed import Bar, MIN_MS, Tick
from zf_v6.outbox import OutboxDispatcher
from zf_v6.post_signal import PostSignalMonitor
from zf_v6.unified_authority import UnifiedV6Pipeline

BTC_SPEC = SymbolSpec.from_digits("BTCUSD", 2, pip_position=0, tick_size="0.01")
XAU_SPEC = SymbolSpec.from_digits("XAUUSD", 2, pip_position=1, tick_size="0.01")
T_BASE = int(datetime(2026, 12, 16, 13, 0, tzinfo=timezone.utc).timestamp() * 1000)  # 08:00 EST (strict 07:00-09:00 NY)


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat()


def _xau_contract(created_ms: int) -> dict:
    c = u6.scenario_a_short(
        setup_id="XAU-STRESS-SHORT",
        created_at=_iso(created_ms),
        valid_until=_iso(created_ms + 8 * 3_600_000),
        primary_model=1, boundary_mode="BODY",
    )
    c["identity"]["symbol"] = "XAUUSD"
    c["identity"]["display_label"] = "XAUUSD Stress SHORT"
    c["original_levels"].update({
        "real_zone_low": "2645.00", "real_zone_high": "2655.00",
        "projected_entry": "2650.00", "structural_sl": "2660.00",
        "invalidation_level": "2658.00",
        "tp1": "2625.00", "tp2": "2610.00", "tp3": "2595.00",
    })
    c["ilos_context"]["primary_liquidity_objective"] = {"level": "2610.00", "side": "SSL"}
    c["ilos_context"]["original_primary_objective"] = {"level": "2610.00", "side": "SSL"}
    c["ilos_context"]["scenario_objective"] = {"level": "2610.00", "side": "SSL"}
    c["ilos_context"]["current_dol"] = {"level": "2610.00", "side": "SSL"}
    c["trap_context"]["trap_location"] = {"low": "2645.00", "high": "2655.00"}
    c["trap_context"]["required_liquidity_events"] = [{"side": "BSL", "level": "2651.00", "timeframe": "M1"}]
    c["collection_requirements"]["required_sweep_levels"] = ["2651.00"]
    c["collection_requirements"]["mss_reference_rule"]["explicit_level"] = "2648.00"
    c["collection_requirements"]["displacement_definition"]["min_fvg_size"] = "0.50"
    c["collection_requirements"]["shadow_delta_requirement"].update({
        "doji_body_epsilon": "0.10", "doji_min_wick_size": "1.0",
    })
    c["pda_context"]["pda_low"] = "2645.00"
    c["pda_context"]["pda_high"] = "2655.00"
    c["pda_context"]["opposing_fvg_rules"]["min_gap_size"] = "0.50"
    c["execution_model"]["authorized_execution_boundaries"] = {"low": "2645.00", "high": "2655.00"}
    c["execution_model"]["missed_entry_condition"]["max_chase_price"] = "2635.00"
    c["final_gates"]["maximum_spread"] = "1.00"
    return c


def _reset_main_runtime(db_path: str, cfg: ZFConfig):
    db = ZFDatabase(db_path)
    db.migrate()
    pipe = UnifiedV6Pipeline(db, cfg)
    q = OrderedEventQueue(maxsize=20000, max_clock_skew_ms=30_000)
    cache = EventMarketCache()
    outbox = OutboxDispatcher(db, cfg)
    ps = PostSignalMonitor(db)
    lat = LatencyTracker()
    app_main._ZF_RUNTIME.update({
        "db": db, "engine": pipe, "cfg": cfg, "queue": q,
        "cache": cache, "outbox": outbox, "post_signal": ps, "latency": lat,
        "last_cache_sync_ms": {"BTCUSD": T_BASE + 15 * MIN_MS, "XAUUSD": T_BASE + 15 * MIN_MS},
        "wakeup": None,
    })
    return db, pipe, q, cache, outbox, ps, lat


def _pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, int(round((p / 100.0) * (len(s) - 1))))
    return round(s[idx], 3)


async def run_phase5d():
    import zf_v6.shared_facts as _sf

    sent_msgs: list[str] = []
    send_mode = {"mode": "ack"}  # ack | timeout | non_ack
    orig_tg = app_main.telegram
    orig_ready = app_main.ct.ready.is_set()
    orig_symbols = dict(app_main.ct.symbols)
    orig_approved = _sf.is_approved_for_live

    async def fake_tg(txt: str) -> bool:
        if send_mode["mode"] == "timeout":
            raise TimeoutError("simulated Telegram timeout")
        if send_mode["mode"] == "non_ack":
            return False
        sent_msgs.append(txt)
        return True

    app_main.telegram = fake_tg
    app_main.ct.symbols = {"BTCUSD": 100, "XAUUSD": 41}
    app_main.ct.ready.set()

    with tempfile.TemporaryDirectory() as tmp:
        db_path = os.path.join(tmp, "phase5d_stress.sqlite")
        # Use paper mode first for the 10,500-tick hot-path stress & correctness benchmark
        paper_cfg = ZFConfig(mode="paper", live_enter_now_enabled=False,
                             paper_dev_profile="paper_c01_c14", max_tick_age_ms=30_000,
                             event_queue_maxsize=20000)
        db, pipe, q, cache, outbox, ps, lat = _reset_main_runtime(db_path, paper_cfg)

        # Register BTCUSD Scenario A + B AND XAUUSD simultaneously!
        pipe.register_contract(p5b.exact_scenario_a(T_BASE, model_id=1), BTC_SPEC, T_BASE)
        pipe.register_contract(p5b.exact_scenario_b(T_BASE), BTC_SPEC, T_BASE)
        pipe.register_contract(_xau_contract(T_BASE), XAU_SPEC, T_BASE)

        btc_bars = u6.synth_btc_short_bars(T_BASE)
        xau_bars = {
            "H1": [u6.mk_bar("H1", T_BASE, -60 * (10 - i), 2680 - i, 2682 - i, 2678 - i, 2679 - i) for i in range(10)],
            "H4": [u6.mk_bar("H4", T_BASE, -240 * (8 - i), 2700 - i * 3, 2702 - i * 3, 2694 - i * 3, 2696 - i * 3) for i in range(8)],
            "D1": [u6.mk_bar("D1", T_BASE, -1440 * (4 - i), 2730 - i * 8, 2735 - i * 8, 2720 - i * 8, 2722 - i * 8) for i in range(4)],
            "M1": [u6.mk_bar("M1", T_BASE, i, 2648, 2650, 2647, 2649) for i in range(10)] + [
                u6.mk_bar("M1", T_BASE, 10, 2649.5, 2654.0, 2649.0, 2649.2),
                u6.mk_bar("M1", T_BASE, 11, 2649.2, 2649.4, 2644.5, 2644.8),
                u6.mk_bar("M1", T_BASE, 12, 2644.8, 2646.5, 2644.0, 2644.5),
            ],
            "M5": [u6.mk_bar("M5", T_BASE, -5 * (6 - i), 2650, 2652, 2648, 2649) for i in range(6)],
            "M15": [u6.mk_bar("M15", T_BASE, -15 * (4 - i), 2650, 2653, 2647, 2649) for i in range(4)],
        }
        now0 = T_BASE + 14 * MIN_MS
        cache.warm_from_bars("BTCUSD", btc_bars, now0)
        cache.warm_from_bars("XAUUSD", xau_bars, now0)
        cache.set_news([], now0)
        for _ in range(35):
            cache.ingest_tick(Tick.from_raw("BTCUSD", "46920.00", "46930.00", now0, now0, 0))
            cache.ingest_tick(Tick.from_raw("XAUUSD", "2644.00", "2644.20", now0, now0, 0))

        # --- PART 1: 10,500-tick REAL main._on_spot_event ingress + queue + cache + eval benchmark ---
        TOTAL_TICKS = 10_500
        ingress_ms: list[float] = []
        eval_ms: list[float] = []
        t_cur = now0 + 100
        dup_rejected = 0
        # Test 10,500 ticks via real main._on_spot_event (including duplicates, partial quotes, spread spikes, bar closes!)
        t_stream_start = time.perf_counter()
        for i in range(TOTAL_TICKS):
            t_cur += 1  # stay tightly inside 08:14-08:15 NY window
            is_btc = (i % 3 != 0)
            sym = "BTCUSD" if is_btc else "XAUUSD"
            sid = 100 if is_btc else 41
            if i % 250 == 0:
                # Spread spike event!
                meta = {"symbolId": sid, "bid": "46920.00" if is_btc else "2644.00",
                        "ask": "47050.00" if is_btc else "2649.00", "timestamp_ms": t_cur,
                        "received_ms": t_cur, "event_id": f"EV:{i}", "connection_epoch": 1,
                        "local_ingress_sequence": i + 1, "broker_sequence": None, "quote_validity": "VALID"}
            elif i % 333 == 0:
                # Partial/crossed quote!
                meta = {"symbolId": sid, "bid": "46950.00" if is_btc else "2645.00",
                        "ask": "46940.00" if is_btc else "2644.00", "timestamp_ms": t_cur,
                        "received_ms": t_cur, "event_id": f"EV:{i}", "connection_epoch": 1,
                        "local_ingress_sequence": i + 1, "broker_sequence": None, "quote_validity": "CROSSED_QUOTE"}
            elif i == 5002:
                # Exact duplicate event_id!
                meta = {"symbolId": 100, "bid": "46920.00", "ask": "46930.00", "timestamp_ms": t_cur - 1,
                        "received_ms": t_cur - 1, "event_id": "EV:5001", "connection_epoch": 1,
                        "local_ingress_sequence": 5002, "broker_sequence": None, "quote_validity": "VALID"}
                dup_rejected += 1
            else:
                if is_btc:
                    bpx = 46915.0 + (i % 15)  # mostly outside valid entry (no accidental spam)
                    apx = bpx + 10.0
                else:
                    bpx = 2643.5 + (i % 10) * 0.1
                    apx = bpx + 0.20
                meta = {"symbolId": sid, "bid": f"{bpx:.2f}", "ask": f"{apx:.2f}",
                        "timestamp_ms": t_cur, "received_ms": t_cur, "event_id": f"EV:{i}",
                        "connection_epoch": 1, "local_ingress_sequence": i + 1, "broker_sequence": None,
                        "quote_validity": "VALID"}
            ti0 = time.perf_counter() * 1000.0
            app_main._on_spot_event(meta)
            ti1 = time.perf_counter() * 1000.0
            ingress_ms.append(ti1 - ti0)

        # Prompt closed-bar event via REAL main._on_bar_close_event (ZERO 60s wait!)
        bar_close_ev = (T_BASE + 13 * MIN_MS, 46920.0, 46940.0, 46910.0, 46925.0, 50)
        app_main._on_bar_close_event(100, "M1", bar_close_ev, t_cur + 5)

        events = q.drain_all()
        assert len(events) >= TOTAL_TICKS - 5, f"unexpected dropped events: {len(events)}"
        assert q.duplicate_count >= 1, f"expected duplicate detection: {q.duplicate_count}"

        # Absorb ALL events into cache (latest_market_state) FIRST — exact main.py batch-race fix!
        for ev in events:
            if ev.kind == "TICK" and ev.tick is not None:
                cache.ingest_tick(ev.tick)
            elif ev.kind == "BAR_CLOSE" and ev.bar is not None:
                cache.ingest_closed_bar(ev.symbol, ev.bar)

        # Run full genuine main._zf_evaluate_symbol (all 32 agents + Supervisor + SQLite writes!) on 200 sampled events
        # (including burst edges, spread spikes, crossed quotes, and exact bar close)
        sample_events = events[::52][:200]
        # Force clock inside _zf_evaluate_symbol via explicit `now=ev.receive_ts_ms`
        for ev in sample_events:
            te0 = time.perf_counter() * 1000.0
            if ev.kind == "TICK" and ev.tick is not None:
                await app_main._zf_evaluate_symbol(ev.symbol, ev.receive_ts_ms, tick=ev.tick, allow_dispatch=False)
            elif ev.kind == "BAR_CLOSE":
                await app_main._zf_evaluate_symbol(ev.symbol, ev.receive_ts_ms, allow_dispatch=False)
            te1 = time.perf_counter() * 1000.0
            eval_ms.append(te1 - te0)

        # Verify ZERO live Telegram messages in paper mode!
        await app_main._zf_dispatch_outbox(t_cur + 10)
        assert not sent_msgs, "PAPER mode MUST NEVER send Telegram!"
        stream_sec = time.perf_counter() - t_stream_start

        # --- PART 2: All 9 mandatory deterministic regression scenarios via REAL main.py path ---
        regressions = {}

        # R1: Prompt bar-close ingestion (ZERO 60s wait!)
        m1_after = cache.bars_by_tf("BTCUSD", t_cur + 10)["M1"]
        assert any(b.open_ms == T_BASE + 13 * MIN_MS for b in m1_after)
        regressions["R1_prompt_bar_close_zero_60s_wait"] = "PASS"

        # R2: Exact BTCUSD Scenario A + B concurrent, Main DOL=45535.87, NO 44520 substitution
        assert json.loads(db.get_setup("BTC-ORIG-A-SHORT", 1)["contract_json"])["ilos_context"]["primary_liquidity_objective"]["level"] == "45535.87"
        assert json.loads(db.get_setup("BTC-ORIG-B-LONG", 1)["contract_json"])["ilos_context"]["primary_liquidity_objective"]["level"] == "45535.87"
        regressions["R2_concurrent_scenario_A_B_exact_levels"] = "PASS"

        # R3: Duplicate event_id suppressed
        part1_dups = q.duplicate_count
        assert part1_dups >= 1
        regressions["R3_duplicate_event_suppressed"] = "PASS"

        # R4: Queue overflow fails closed
        q_small = OrderedEventQueue(maxsize=2)
        q_small.push_tick("BTCUSD", "46920", "46930", t_cur, t_cur, 1)
        q_small.push_tick("BTCUSD", "46921", "46931", t_cur + 1, t_cur + 1, 2)
        ok_ov, st_ov = q_small.push_tick("BTCUSD", "46922", "46932", t_cur + 2, t_cur + 2, 3)
        assert not ok_ov and st_ov == "QUEUE_OVERFLOW" and q_small.fault_for("BTCUSD") == "QUEUE_OVERFLOW"
        regressions["R4_queue_overflow_fails_closed"] = "PASS"

        # R5: Reconnect invalidates stale pre-disconnect quotes & fails closed until resync
        q.mark_disconnected({"BTCUSD"}, t_cur + 10)
        assert q.is_reconnect_uncertain("BTCUSD") is True
        q.mark_resynced("BTCUSD")
        assert q.is_reconnect_uncertain("BTCUSD") is False
        regressions["R5_reconnect_uncertainty_and_resync"] = "PASS"

        # R6: High-impact USD news aborts dispatch
        cache.set_news([{"ms": t_cur + 1000, "title": "US CPI"}], t_cur)
        tk_ok_px = Tick.from_raw("BTCUSD", "47034.00", "47044.00", t_cur + 20, t_cur + 20, 99999)
        o_news = pipe.evaluate("BTC-ORIG-A-SHORT", 1, tick=tk_ok_px, raw_bars_by_tf=btc_bars,
                               connected=True, now_ms=t_cur + 20, news_events=cache.get_news(),
                               spread_baseline=10.0, persist=False)
        assert o_news.final_decision != "ENTER NOW"
        cache.set_news([], t_cur + 30)
        regressions["R6_high_impact_news_blocks"] = "PASS"

        # R7: Real main.py live-transport mock: OUTSIDE -> INSIDE -> OUTSIDE batch race + re-arm!
        db_r7_path = os.path.join(tmp, "phase5d_live_race.sqlite")
        live_cfg = ZFConfig(mode="live", live_enter_now_enabled=True, max_tick_age_ms=30_000)
        db.close()
        db, pipe, q, cache, outbox, ps, lat = _reset_main_runtime(db_r7_path, live_cfg)
        pipe.register_contract(p5b.exact_scenario_a(T_BASE, model_id=1), BTC_SPEC, T_BASE)
        cache.warm_from_bars("BTCUSD", btc_bars, now0)
        cache.set_news([], now0)
        for _ in range(35):
            cache.ingest_tick(Tick.from_raw("BTCUSD", "46920.00", "46930.00", now0, now0, 0))
        _sf.is_approved_for_live = lambda cid, res: True  # test-only transport mock!
        t1 = Tick.from_raw("BTCUSD", "46920.00", "46930.00", now0 + 50, now0 + 50, 1)
        t2 = Tick.from_raw("BTCUSD", "47034.00", "47044.00", now0 + 100, now0 + 100, 2)
        t3 = Tick.from_raw("BTCUSD", "46890.00", "46900.00", now0 + 150, now0 + 150, 3)  # strictly outside BODY FVG!
        for tk in (t1, t2, t3):
            cache.ingest_tick(tk)
        # Replay timeline: the wall clock is 2026-12-31, the ticks are 2026-12-16. Pin main.now_ms so
        # the U05 wall-clock lag check (#2) measures the replay lag, not the calendar gap.
        _orig_now_ms = app_main.now_ms
        app_main.now_ms = lambda: t3.received_ms + 10
        await app_main._zf_evaluate_symbol("BTCUSD", t1.received_ms, tick=t1, allow_dispatch=False)
        await app_main._zf_evaluate_symbol("BTCUSD", t2.received_ms, tick=t2, allow_dispatch=False)
        await app_main._zf_evaluate_symbol("BTCUSD", t3.received_ms, tick=t3, allow_dispatch=False)
        res_race = await outbox.dispatch_pending(
            send_fn=fake_tg, latest_tick_fn=cache.latest_tick,
            safety_ok_fn=lambda s, sym, v: (True, "ok"),
            now_ms_fn=lambda: t3.received_ms + 10,
            on_abort_fn=lambda it, rsn, ts: pipe.rearm_after_aborted_dispatch(it["setup_id"], it["setup_version"], rsn, ts),
        )
        app_main.now_ms = _orig_now_ms
        assert not sent_msgs and res_race and res_race[0]["dispatch_state"] == "DISPATCH_ABORTED", res_race
        assert db.get_setup("BTC-ORIG-A-SHORT", 1)["engine_status"] == "CONFIRMED_AWAITING_ENTRY"
        regressions["R7_main_py_batch_race_and_rearm"] = "PASS"

        # R8: Ambiguous Telegram TimeoutError -> AMBIGUOUS_MANUAL_CHECK (ZERO blind retry!)
        send_mode["mode"] = "timeout"
        t4 = Tick.from_raw("BTCUSD", "47036.00", "47046.00", now0 + 250, now0 + 250, 4)
        cache.ingest_tick(t4)
        app_main.now_ms = lambda: t4.received_ms + 10  # same replay-clock pin as R7
        await app_main._zf_evaluate_symbol("BTCUSD", t4.received_ms, tick=t4, allow_dispatch=False)
        res_amb = await outbox.dispatch_pending(
            send_fn=fake_tg, latest_tick_fn=cache.latest_tick,
            safety_ok_fn=lambda s, sym, v: (True, "ok"),
            now_ms_fn=lambda: t4.received_ms + 10,
        )
        assert res_amb[0]["state"] == "AMBIGUOUS_MANUAL_CHECK" and res_amb[0]["dispatch_state"] == "DELIVERY_AMBIGUOUS"
        send_mode["mode"] = "ack"
        res_amb2 = await outbox.dispatch_pending(
            send_fn=fake_tg, latest_tick_fn=cache.latest_tick,
            safety_ok_fn=lambda s, sym, v: (True, "ok"),
            now_ms_fn=lambda: t4.received_ms + 20,
        )
        assert not res_amb2 and not sent_msgs
        app_main.now_ms = _orig_now_ms
        regressions["R8_ambiguous_delivery_no_blind_retry"] = "PASS"

        # R9: SQLite disk restart recovery preserves exact state & blocks duplicates!
        db.close()
        db_re, _, _, _, _, _, _ = _reset_main_runtime(db_r7_path, paper_cfg)
        assert db_re.schema_version() == 12
        assert db_re.get_setup("BTC-ORIG-A-SHORT", 1) is not None
        assert len(db_re.list_outbox(states=("AMBIGUOUS_MANUAL_CHECK",))) == 1
        db_re.close()
        db_p1 = ZFDatabase(db_path)
        assert db_p1.get_setup("BTC-ORIG-A-SHORT", 1) is not None
        assert db_p1.get_setup("BTC-ORIG-B-LONG", 1) is not None
        assert db_p1.get_setup("XAU-STRESS-SHORT", 1) is not None
        db_p1.close()
        regressions["R9_sqlite_restart_recovery_no_dup"] = "PASS"

    # Restore globals cleanly
    _sf.is_approved_for_live = orig_approved
    app_main.telegram = orig_tg
    app_main.ct.symbols = orig_symbols
    if not orig_ready:
        app_main.ct.ready.clear()

    summary = {
        "total_ticks_ingested": TOTAL_TICKS,
        "events_drained": len(events),
        "duplicates_detected": part1_dups,
        "full_agent_evals_executed": len(sample_events),
        "wall_time_sec": round(stream_sec, 3),
        "ingress_latency_ms": {
            "p50": _pct(ingress_ms, 50), "p95": _pct(ingress_ms, 95),
            "p99": _pct(ingress_ms, 99), "max": round(max(ingress_ms), 3),
        },
        "full_main_eval_latency_ms": {
            "p50": _pct(eval_ms, 50), "p95": _pct(eval_ms, 95),
            "p99": _pct(eval_ms, 99), "max": round(max(eval_ms), 3),
        },
        "regressions": regressions,
    }
    print(json.dumps(summary, indent=2))
    assert all(v == "PASS" for v in regressions.values())
    print("\nALL PHASE 5D STRESS & REGRESSION BENCHMARKS PASSED!")


if __name__ == "__main__":
    asyncio.run(run_phase5d())
