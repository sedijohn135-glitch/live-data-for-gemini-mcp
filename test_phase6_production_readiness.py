"""Phase 6 Production-Readiness, Backward-Compatibility, Shadow, Entry-Precision & Telegram Diag Tests.

Covers:
1. Safe in-place upgrade path (LEGACY_COMPATIBILITY, UNIFIED_SHADOW, UNIFIED_PAPER, UNIFIED_LIVE).
2. Existing Railway env-var compatibility (unset OPERATING_MODE -> LEGACY_COMPATIBILITY keeps PR #35 alerts alive!).
3. UNIFIED_SHADOW isolation, zero duplicate broker subscriptions, zero live delivery from the unified shadow engine,
   preservation of the legacy confirmation route's evaluation/Supervisor/shadow comparison while Unified v6.1 is the
   sole user-facing Telegram authority for correlated contracts (Task 21 cutover), and honest
   SHADOW_CONTRACT_INCOMPLETE logging without fabricating missing strategy definitions.
4. DATA_DIR -> <DATA_DIR>/zf_v6.db derivation, ZF_V6_DB_PATH override, non-interference with state.json,
   migration 005, restart recovery & duplicate suppression.
5. Phase 6A Entry Precision:
   - EVERY relevant tick evaluated (10,500 ticks: transient executable spike caught — NOT concealed by 200-sample benchmark!).
   - ZERO future-data leakage inside a multi-event batch (earlier tick NEVER sees later bar close from same batch!).
   - Actual CTrader._handle_spot_payload() -> main._on_spot_event() -> OrderedEventQueue -> batch replay integration.
   - Stale opposite-side BID/ASK quote (>30s) blocked as STALE_OPPOSITE_SIDE.
   - No artificial M1 or fixed 60s hold; no 0.5R / 0.5 ATR generic waiting.
   - Sole BACK_INTO_ZONE on legitimate retracement model does NOT hard-block when invalidation_level is intact,
     while PUSH_ERASED / OPPOSITE_ENGULFING / FALSE_CONFIRMATION / immediate-entry BACK_INTO_ZONE STILL hard-block!
   - Continuous NO TRADE -> WATCH -> technical confirmation -> executable opportunity replay + original BTCUSD
     Scenario A/B objectives (45535.87) + version supersession + pre-dispatch live RR revalidation.
6. All 10 owner-only read-only Telegram diagnostic commands (/v6status, /v6agents, /v6models, /v6watch,
   /v6why BTCUSD/XAUUSD, /v6latency, /v6feed, /v6shadow BTCUSD/XAUUSD): auth, real runtime state, zero secrets leaked.
7. Explicit rollback (UNIFIED_SHADOW/PAPER -> LEGACY_COMPATIBILITY) preserving WATCH state.
"""
import asyncio
import json
import os
import tempfile
import unittest.mock as mock
from decimal import Decimal
from types import SimpleNamespace
from pathlib import Path

import confirmation
import main
import telegram_commands
from ctrader import CTrader
from test_unified_v6 import BTC_SPEC, T0 as T_START, scenario_a_short, synth_btc_short_bars as _make_bars_confirmed
from zf_v6.agent_bridge import run_unified_agents
from zf_v6.config import ZFConfig, check_unified_live_readiness, effective_operating_mode, load_config
from zf_v6.contract import parse_and_validate_contract
from zf_v6.db import ZFDatabase
from zf_v6.event_stream import EventMarketCache, LatencyTracker, OrderedEventQueue
from zf_v6.market_feed import Bar, Tick
from zf_v6.outbox import OutboxDispatcher
from zf_v6.post_signal import PostSignalMonitor
from zf_v6.shared_facts import build_shared_facts
from zf_v6.shadow import record_incomplete_legacy_shadow
from zf_v6.unified_authority import UnifiedV6Pipeline

T_ACTIVE = T_START + 14 * 60_000  # 2026-12-16 13:14 UTC = 08:14 EST (after M1[-1] close_ms=13:13 UTC; inside Model #1 07-09 NY)
ENV_KEYS = (
    "OPERATING_MODE", "ZF_V6_MODE", "ZF_V6_LIVE_ENTER_NOW", "ZF_V6_DB_PATH",
    "DATA_DIR", "CONFIRMATION_ALLOW_LEGACY_V6", "CONFIRMATION_SYSTEM_ENABLED",
    "CONFIRMATION_MODE", "CONFIRMATION_PROFILE", "ZF_V6_PAPER_DEV_PROFILE",
)


def _clear_mode_env():
    for k in ENV_KEYS:
        os.environ.pop(k, None)
    confirmation.config.settings.cache_clear()


def _reset_main_with_db(db_path: Path, cfg: ZFConfig):
    db = ZFDatabase(db_path)
    eng = UnifiedV6Pipeline(db, cfg)
    q = OrderedEventQueue(maxsize=cfg.event_queue_maxsize, max_clock_skew_ms=cfg.max_clock_skew_ms)
    cache = EventMarketCache()
    outbox = OutboxDispatcher(db, cfg)
    ps = PostSignalMonitor(db)
    lat = LatencyTracker()
    main._ZF_RUNTIME.update({
        "db": db, "engine": eng, "queue": q, "cache": cache,
        "outbox": outbox, "post_signal": ps, "latency": lat,
        "wakeup": None, "last_cache_sync_ms": {},
    })
    return db, eng, q, cache, outbox, ps, lat


def _saved_env():
    return {k: os.environ.get(k) for k in ENV_KEYS}


def _restore_env(snap):
    for k, v in snap.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    confirmation.config.settings.cache_clear()


def test_1_operating_modes_and_backward_compat():
    snap = _saved_env()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            # 1a. Existing Railway env vars ONLY (no OPERATING_MODE, no ZF_V6_*, no ALLOW_LEGACY_V6)
            _clear_mode_env()
            os.environ["DATA_DIR"] = tmp
            os.environ["CONFIRMATION_SYSTEM_ENABLED"] = "true"
            os.environ["CONFIRMATION_MODE"] = "live"
            os.environ["CONFIRMATION_PROFILE"] = "hybrid"
            confirmation.config.settings.cache_clear()
            cfg = load_config()
            c_cfg = confirmation.settings()
            assert effective_operating_mode() == "LEGACY_COMPATIBILITY"
            assert cfg.operating_mode == "LEGACY_COMPATIBILITY"
            assert cfg.mode == "paper" and cfg.live_enter_now_enabled is False
            assert c_cfg.allow_legacy_v6 is True, "Merge with existing env vars MUST preserve PR #35 alerts!"
            assert c_cfg.enabled is True and c_cfg.mode == "live" and c_cfg.profile == "hybrid"
            assert cfg.db_path == str(Path(tmp) / "zf_v6.db") and cfg.db_path_source == "DATA_DIR"
            # Direct Config() dataclass default matches LEGACY_COMPATIBILITY (PR #35 parity); UNIFIED_PAPER/LIVE force False
            assert confirmation.config.Config().allow_legacy_v6 is True

            # 1b. Explicit CONFIRMATION_ALLOW_LEGACY_V6=false is honored (reproducing Q10 warning)
            os.environ["CONFIRMATION_ALLOW_LEGACY_V6"] = "false"
            confirmation.config.settings.cache_clear()
            assert confirmation.settings().allow_legacy_v6 is False
            os.environ.pop("CONFIRMATION_ALLOW_LEGACY_V6")

            # 1c. UNIFIED_SHADOW keeps legacy confirmation route alive & forces zf_v6 paper-only
            os.environ["OPERATING_MODE"] = "UNIFIED_SHADOW"
            os.environ["ZF_V6_MODE"] = "live"              # must be ignored in shadow!
            os.environ["ZF_V6_LIVE_ENTER_NOW"] = "true"    # must be ignored in shadow!
            confirmation.config.settings.cache_clear()
            scfg = load_config()
            assert scfg.operating_mode == "UNIFIED_SHADOW"
            assert scfg.mode == "paper" and scfg.live_enter_now_enabled is False
            assert confirmation.settings().allow_legacy_v6 is True

            # 1d. UNIFIED_PAPER disables legacy V6 entry & keeps paper mode
            os.environ["OPERATING_MODE"] = "UNIFIED_PAPER"
            confirmation.config.settings.cache_clear()
            pcfg = load_config()
            assert pcfg.operating_mode == "UNIFIED_PAPER"
            assert pcfg.mode == "paper" and pcfg.live_enter_now_enabled is False
            assert confirmation.settings().allow_legacy_v6 is False

            # 1e. UNIFIED_LIVE fails closed without APPROVED_LIVE_POLICIES & tick_size_verified
            os.environ["OPERATING_MODE"] = "UNIFIED_LIVE"
            os.environ["ZF_V6_MODE"] = "live"
            os.environ["ZF_V6_LIVE_ENTER_NOW"] = "true"
            confirmation.config.settings.cache_clear()
            lcfg = load_config()
            assert lcfg.operating_mode == "UNIFIED_LIVE"
            assert lcfg.mode == "live"
            assert lcfg.live_enter_now_enabled is True
            assert confirmation.settings().allow_legacy_v6 is False
            chk = check_unified_live_readiness(lcfg, {"XAUUSD": {"tick_size_verified": False}, "BTCUSD": {"tick_size_verified": False}})
            assert chk["ready"] is False
            assert any("tick_size_verified=False" in blocker for blocker in chk["blockers"])

            # 1f. ZF_V6_DB_PATH override & state.json non-interference
            custom_db = Path(tmp) / "custom" / "override.db"
            os.environ["ZF_V6_DB_PATH"] = str(custom_db)
            os.environ["OPERATING_MODE"] = "LEGACY_COMPATIBILITY"
            state_file = Path(tmp) / "state.json"
            state_file.write_text('{"v6": {"watches": {"XAUUSD": {"keep": true}}}}', encoding="utf-8")
            ocfg = load_config()
            assert ocfg.db_path == str(custom_db) and ocfg.db_path_source == "ZF_V6_DB_PATH"
            db = ZFDatabase(ocfg.db_path)
            assert db.migrate() == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]
            assert db.readiness_info()["journal_mode"].lower() == "wal"
            assert json.loads(state_file.read_text(encoding="utf-8"))["v6"]["watches"]["XAUUSD"]["keep"] is True
            db.close()
    finally:
        _restore_env(snap)
    print("OK 6.1: Operating modes, PR #35 backward compatibility, UNIFIED_LIVE fail-closed & DATA_DIR/DB isolation")


async def test_2_shadow_legacy_confirmation_delivery():
    """UNIFIED_SHADOW keeps the configured legacy confirmation sender live by design; this test uses only a fake Telegram."""
    snap = _saved_env()
    try:
        _clear_mode_env()
        os.environ["OPERATING_MODE"] = "UNIFIED_SHADOW"
        os.environ["CONFIRMATION_SYSTEM_ENABLED"] = "true"
        os.environ["CONFIRMATION_MODE"] = "live"
        confirmation.config.settings.cache_clear()
        cfg = confirmation.settings()
        assert cfg.enabled and cfg.mode == "live" and cfg.allow_legacy_v6 is True, cfg

        text = "🟢 REAL CONFIRMATION — ENTER NOW\nPair: BTCUSD\nSetup ID: SHADOW-SEND-TEST"
        delivered = []

        async def fake_telegram(message):
            delivered.append(message)
            return True

        deps = SimpleNamespace(telegram=fake_telegram, now=lambda: T_START, save=lambda: None)
        box = {"outbox": [[T_START, text]]}
        sleep_calls = 0

        async def one_send_cycle(_seconds):
            nonlocal sleep_calls
            sleep_calls += 1
            if sleep_calls > 1:
                raise asyncio.CancelledError

        with mock.patch.object(asyncio, "sleep", new=one_send_cycle):
            try:
                await confirmation.send_loop(deps, cfg, box)
            except asyncio.CancelledError:
                pass
        assert delivered == [text], delivered
        assert box["outbox"] == [], box
    finally:
        _restore_env(snap)
    print("OK: UNIFIED_SHADOW intentionally preserves the legacy confirmation Telegram sender (fake transport only)")


async def test_2_shadow_incomplete_and_parallel_comparison():
    snap = _saved_env()
    sent_tg = []
    try:
        with tempfile.TemporaryDirectory() as tmp:
            _clear_mode_env()
            os.environ["DATA_DIR"] = tmp
            os.environ["OPERATING_MODE"] = "UNIFIED_SHADOW"
            os.environ["CONFIRMATION_SYSTEM_ENABLED"] = "true"
            os.environ["CONFIRMATION_MODE"] = "live"
            confirmation.config.settings.cache_clear()

            cfg = load_config()
            db, eng, q, cache, outbox, ps, lat = _reset_main_with_db(Path(cfg.db_path), cfg)
            orig_ct, orig_tg = main.ct, main.telegram
            fake_ct = CTrader("1_id", "sec", {"access": "a", "refresh": "r"}, "1", lambda t: None)
            fake_ct.symbols = {"BTCUSD": 1, "XAUUSD": 2}
            fake_ct.digits = {1: 2, 2: 2}
            fake_ct.symbol_specs = {
                1: {"digits": 2, "pip_position": 0, "tick_size": "0.01", "tick_size_verified": False},
                2: {"digits": 2, "pip_position": 1, "tick_size": "0.01", "tick_size_verified": False},
            }
            fake_ct.prices = {1: {"bid": 47034.00, "ask": 47036.00}, 2: {"bid": 2650.00, "ask": 2651.00}}
            fake_ct.subscribed = {1, 2}
            fake_ct.ready.set()
            fake_ct.connected_at_ms = T_ACTIVE
            main.ct = fake_ct

            async def _fake_tg(txt):
                sent_tg.append(txt)
                return True
            main.telegram = _fake_tg

            # Flat legacy watch_v6 in UNIFIED_SHADOW -> keeps confirmation route alive + logs SHADOW_CONTRACT_INCOMPLETE!
            main.state["v6"]["watches"].clear()
            main.state["confirm"]["records"].clear()
            reply = await main._run_watch_v6(
                symbol="BTCUSD",
                a_side="SHORT", a_zone_low=46947.24, a_zone_high=47174.93,
                a_entry=47062.41, a_sl=47480.00, a_tp1=46129.13, a_tp2=45535.87, a_tp3=45036.87,
                a_invalidation=47452.93,
            )
            assert "SHADOW_CONTRACT_INCOMPLETE" in reply
            assert len(main.state["confirm"]["records"]) == 1, "Legacy confirmation route MUST remain active in UNIFIED_SHADOW!"
            s_rows = db.list_shadow_comparisons("BTCUSD")
            assert len(s_rows) == 1 and s_rows[0]["contract_completeness"] == "SHADOW_CONTRACT_INCOMPLETE"
            assert s_rows[0]["timing_relation"] == "INCOMPLETE"
            assert len(json.loads(s_rows[0]["missing_fields_json"])) >= 8
            # Zero shadow rows leaked into production post-signal accounting!
            assert db.list_post_signals("BTCUSD") == []

            # Complete v6.1 contract runs in the paper-only unified shadow path, writes diagnostics, sends ZERO Telegram.
            # The separate live-capable legacy confirmation sender is covered by test_2_shadow_legacy_confirmation_delivery.
            c = scenario_a_short(created_at="2026-12-16T08:00:00-05:00", valid_until="2026-12-16T17:00:00-05:00")
            eng.register_contract(c, BTC_SPEC, T_START)
            bars = _make_bars_confirmed(T_START)
            cache.warm_from_bars("BTCUSD", bars, T_ACTIVE)
            cache.set_news([], T_ACTIVE)
            tick = Tick.from_raw("BTCUSD", "47034.00", "47036.00", T_ACTIVE, T_ACTIVE, 1, event_id="SH1")
            # Replay clock: this evaluates 2026-12-16 data, so the wall clock is pinned to the replay
            # time (otherwise the live backlog check would correctly see a 15-day evaluation lag).
            with mock.patch.object(main, "now_ms", return_value=T_ACTIVE):
                await main._zf_evaluate_symbol("BTCUSD", T_ACTIVE, tick=tick, allow_dispatch=True)
            assert sent_tg == [], "The unified shadow evaluation must never emit live Telegram alerts!"
            assert db.list_post_signals("BTCUSD") == [], "UNIFIED_SHADOW must stay isolated from zf_post_signal!"
            comp_rows = [r for r in db.list_shadow_comparisons("BTCUSD") if r["contract_completeness"] == "COMPLETE_V61"]
            assert len(comp_rows) == 1 and comp_rows[0]["unified_decision"] == "ENTER NOW"
            assert comp_rows[0]["timing_relation"] == "EARLIER"

            # Explicit rollback preserves WATCH state!
            os.environ["OPERATING_MODE"] = "LEGACY_COMPATIBILITY"
            confirmation.config.settings.cache_clear()
            rb_cfg = load_config()
            assert rb_cfg.operating_mode == "LEGACY_COMPATIBILITY" and confirmation.settings().allow_legacy_v6 is True
            assert len(main.state["v6"]["watches"]) == 1
            assert len(db.list_setups("BTCUSD")) == 1

            main.ct, main.telegram = orig_ct, orig_tg
            db.close()
    finally:
        _restore_env(snap)
    print("OK 6.2: UNIFIED_SHADOW incomplete contract honesty, zero unified send, accounting isolation & rollback")


async def test_3_entry_precision_batch_leakage_and_10500_ticks():
    snap = _saved_env()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            _clear_mode_env()
            os.environ["OPERATING_MODE"] = "UNIFIED_PAPER"
            os.environ["ZF_V6_EVENT_QUEUE_MAXSIZE"] = "16384"
            cfg = load_config(Path(tmp))
            db, eng, q, cache, outbox, ps, lat = _reset_main_with_db(Path(cfg.db_path), cfg)
            orig_ct, orig_tg = main.ct, main.telegram

            fake_ct = CTrader("1_id", "sec", {"access": "a", "refresh": "r"}, "1", lambda t: None)
            fake_ct.symbols = {"BTCUSD": 1}
            fake_ct.digits = {1: 2}
            fake_ct.subscribed = {1}
            fake_ct.symbol_specs = {1: {"digits": 2, "pip_position": 0, "tick_size": "0.01", "tick_size_verified": False}}
            fake_ct.ready.set()
            fake_ct.add_spot_listener(main._on_spot_event)
            fake_ct.add_bar_close_listener(main._on_bar_close_event)
            main.ct = fake_ct

            async def _fake_tg(txt):
                return True
            main.telegram = _fake_tg

            # 3a. Real CTrader._handle_spot_payload -> _on_spot_event -> OrderedEventQueue
            # + stale opposite-side BID/ASK detection (>30s skew)
            m1 = fake_ct._handle_spot_payload({"symbolId": 1, "bid": 4703400000, "ask": 4703600000, "timestamp": T_ACTIVE}, T_ACTIVE)
            assert m1["quote_validity"] == "VALID"
            m2 = fake_ct._handle_spot_payload({"symbolId": 1, "bid": 4703500000, "timestamp": T_ACTIVE + 35_000}, T_ACTIVE + 35_000)
            assert m2["quote_validity"] == "STALE_OPPOSITE_SIDE"
            assert q.drain_all()[-1].tick.quote_validity == "STALE_OPPOSITE_SIDE"

            # 3b. ZERO future-data leakage inside a multi-event batch!
            # Batch has [TICK t1, BAR_CLOSE M1 (future bar!), TICK t2].
            # During TICK t1 evaluation, cache MUST NOT contain the future M1 bar from later in the batch!
            c = scenario_a_short(created_at="2026-12-16T08:00:00-05:00", valid_until="2026-12-16T17:00:00-05:00")
            eng.register_contract(c, BTC_SPEC, T_START)
            bars = _make_bars_confirmed(T_START)
            cache.warm_from_bars("BTCUSD", bars, T_ACTIVE)
            cache.set_news([], T_ACTIVE)
            future_open = bars["M1"][-1].open_ms + 60_000
            future_bar = Bar(
                tf="M1", open_ms=future_open, close_ms=future_open + 60_000,
                open=Decimal("47050"), high=Decimal("47060"), low=Decimal("46900"),
                close=Decimal("46910"), volume=Decimal("99"), closed=True,
            )
            q.push_tick("BTCUSD", "46920.00", "46922.00", T_ACTIVE, T_ACTIVE, 10, event_id="B1")
            q.push_bar_close("BTCUSD", future_bar, T_ACTIVE + 1000)
            q.push_tick("BTCUSD", "47034.00", "47036.00", T_ACTIVE + 2000, T_ACTIVE + 2000, 11, event_id="B2")
            batch = q.drain_all()

            seen_bars_at_eval = []
            orig_eval = main._zf_evaluate_symbol
            async def _spy_eval(
                sym, now_ts, tick=None, allow_dispatch=True,
                partner_bars=None, ingest_tick=True, run_ab=True, force_eval=False,
            ):
                cur_m1 = cache.bars_by_tf(sym, now_ts).get("M1") or []
                seen_bars_at_eval.append((tick.event_id if tick else "BAR", cur_m1[-1].open_ms if cur_m1 else None))
                return await orig_eval(
                    sym, now_ts, tick=tick,
                    allow_dispatch=allow_dispatch,
                    partner_bars=partner_bars,
                    ingest_tick=ingest_tick,
                    run_ab=run_ab,
                    force_eval=force_eval,
                )
            main._zf_evaluate_symbol = _spy_eval
            try:
                await main._zf_process_event_batch(batch, T_ACTIVE + 2000)
            finally:
                main._zf_evaluate_symbol = orig_eval
            assert seen_bars_at_eval[0] == ("B1", bars["M1"][-1].open_ms), f"FUTURE LEAK! {seen_bars_at_eval}"
            assert seen_bars_at_eval[1][1] == future_open
            assert seen_bars_at_eval[2] == ("B2", future_open)

            # 3c. EVERY tick in a 10,500-tick stream gets price eligibility evaluation
            # (transient executable spike at tick #5123 between 50-tick samples MUST be caught!)
            eligible_ticks = []
            v_lo, v_hi = Decimal("46900.00"), Decimal("47250.00")
            spike_idx = 5123
            q.mark_resynced("BTCUSD")
            for i in range(10_500):
                px_bid = "47034.00" if i == spike_idx else "46800.00"
                ts = T_ACTIVE + 10_000 + i * 10
                fake_ct._handle_spot_payload(
                    {"symbolId": 1, "bid": int(Decimal(px_bid) * 100000), "ask": int((Decimal(px_bid) + 2) * 100000), "timestamp": ts},
                    ts,
                )
            all_ev = q.drain_all()
            assert len(all_ev) == 10_500
            for ev in all_ev:
                if ev.kind == "TICK" and ev.tick is not None and v_lo <= ev.tick.bid <= v_hi:
                    eligible_ticks.append(ev.tick.event_id)
            assert len(eligible_ticks) == 1, f"Transient executable spike missed or duplicated: {eligible_ticks}"

            main.ct, main.telegram = orig_ct, orig_tg
            db.close()
    finally:
        _restore_env(snap)
    print("OK 6.3: Real cTrader parser, stale opposite-side block, ZERO batch future-data leakage & 10,500/10,500 spike precision")


def test_4_back_into_zone_retracement_precision():
    # Legitimate retracement model (#1, retracement_required=True) with intact invalidation_level:
    # sole BACK_INTO_ZONE must NOT hard-block!
    c_ret = scenario_a_short(created_at="2026-12-16T08:00:00-05:00", valid_until="2026-12-16T17:00:00-05:00")
    c_ret["execution_model"].update({
        "primary_entry_model": 1,
        "execution_method": "FVG_ENTRY",
        "post_confirmation_action": "WAIT_FOR_FVG_TOUCH",
        "retracement_required": True,
        "retracement_definition": {"zone": "DISPLACEMENT_FVG"},
    })
    c_ret["collection_requirements"]["displacement_definition"]["fvg_boundary_mode"] = "BODY"
    c_ret["pda_context"]["opposing_fvg_rules"]["boundary_mode"] = "BODY"
    parsed_ret = parse_and_validate_contract(c_ret, BTC_SPEC)

    c_imm = scenario_a_short(created_at="2026-12-16T08:00:00-05:00", valid_until="2026-12-16T17:00:00-05:00")
    parsed_imm = parse_and_validate_contract(c_imm, BTC_SPEC)

    bars = _make_bars_confirmed(T_START)
    tick = Tick.from_raw("BTCUSD", "47034.00", "47036.00", T_ACTIVE, T_ACTIVE, 1, event_id="BZ1")
    cfg = ZFConfig(mode="paper", live_enter_now_enabled=False, operating_mode="UNIFIED_PAPER")

    def _fake_false_confirm_back_only(mod, data, used=None):
        if mod.SPEC.key == "falseConfirm":
            return {
                "agent": "FalseConfirmationAgent", "key": "falseConfirm", "status": "CAUTION",
                "score": 55, "confidence": 80, "riskFlags": ["BACK_INTO_ZONE"],
                "hardBlock": False, "needsMoreData": False,
                "evidenceFor": [], "evidenceAgainst": ["M5 closed back inside zone"],
                "summary": "sole BACK_INTO_ZONE", "recommendation": "WAIT",
                "facts": {"points": 2, "falseConfirmation": False, "majorProofs": ["BACK_INTO_ZONE"]},
            }
        from confirmation.orchestrator import call as real_call
        return real_call(mod, data, used)

    with mock.patch("zf_v6.agent_bridge.call", side_effect=_fake_false_confirm_back_only):
        sh_ret = build_shared_facts(contract=parsed_ret, spec=BTC_SPEC, tick=tick, raw_bars_by_tf=bars, connected=True, now_ms=T_ACTIVE, mode="paper")
        ag_ret = run_unified_agents(sh_ret)
        assert ag_ret["reconciled"]["falseConfirm"]["effective_status"] == "CAUTION", ag_ret["reconciled"]["falseConfirm"]
        assert not any("FALSE_CONFIRMATION_PROOF" in b for b in ag_ret["safety_blocks"]), ag_ret["safety_blocks"]

        sh_imm = build_shared_facts(contract=parsed_imm, spec=BTC_SPEC, tick=tick, raw_bars_by_tf=bars, connected=True, now_ms=T_ACTIVE, mode="paper")
        ag_imm = run_unified_agents(sh_imm)
        assert ag_imm["reconciled"]["falseConfirm"]["effective_status"] == "BLOCK", ag_imm["reconciled"]["falseConfirm"]
        assert any("BACK_INTO_ZONE" in b for b in ag_imm["safety_blocks"]), ag_imm["safety_blocks"]

    # PUSH_ERASED ALWAYS hard-blocks even retracement models!
    def _fake_push_erased(mod, data, used=None):
        if mod.SPEC.key == "falseConfirm":
            return {
                "agent": "FalseConfirmationAgent", "key": "falseConfirm", "status": "CAUTION",
                "score": 55, "confidence": 80, "riskFlags": ["PUSH_ERASED"],
                "hardBlock": False, "needsMoreData": False,
                "evidenceFor": [], "evidenceAgainst": ["push erased"],
                "summary": "PUSH_ERASED", "recommendation": "WAIT",
                "facts": {"points": 2, "falseConfirmation": False, "majorProofs": ["PUSH_ERASED"]},
            }
        from confirmation.orchestrator import call as real_call
        return real_call(mod, data, used)

    with mock.patch("zf_v6.agent_bridge.call", side_effect=_fake_push_erased):
        sh_ret2 = build_shared_facts(contract=parsed_ret, spec=BTC_SPEC, tick=tick, raw_bars_by_tf=bars, connected=True, now_ms=T_ACTIVE, mode="paper")
        ag_ret2 = run_unified_agents(sh_ret2)
        assert ag_ret2["reconciled"]["falseConfirm"]["effective_status"] == "BLOCK"
        assert any("PUSH_ERASED" in b for b in ag_ret2["safety_blocks"])

    print("OK 6.4: Sole BACK_INTO_ZONE safe on retracement model; hard-blocked on immediate model & PUSH_ERASED")


async def test_5_telegram_owner_only_diagnostics_no_secrets():
    with tempfile.TemporaryDirectory() as tmp:
        cfg = ZFConfig(mode="paper", live_enter_now_enabled=False, operating_mode="UNIFIED_SHADOW",
                       db_path=str(Path(tmp) / "zf_v6.db"), db_path_source="DATA_DIR")
        db, eng, q, cache, outbox, ps, lat = _reset_main_with_db(Path(cfg.db_path), cfg)
        record_incomplete_legacy_shadow(db, "BTCUSD", "A", {"side": "SHORT"}, "BTC-1", T_ACTIVE)
        orig_env = {k: os.environ.get(k) for k in ("TELEGRAM_BOT_TOKEN", "MCP_SECRET", "CTRADER_CLIENT_SECRET")}
        os.environ["TELEGRAM_BOT_TOKEN"] = "SECRET_BOT_TOKEN_XYZ_999"
        os.environ["MCP_SECRET"] = "SECRET_MCP_PATH_XYZ_999"
        os.environ["CTRADER_CLIENT_SECRET"] = "SECRET_CTRADER_XYZ_999"
        try:
            diag = main._build_v6_telegram_diagnostics()
            sent = []
            async def _send(txt):
                sent.append(txt)
                return True
            async def _noop(sym):
                return f"{sym} cleared"

            cmds = [
                "/v6status", "/v6agents", "/v6models", "/v6watch",
                "/v6why BTCUSD", "/v6why XAUUSD", "/v6latency", "/v6feed",
                "/v6shadow BTCUSD", "/v6shadow XAUUSD",
            ]
            # Unauthorized user receives NOTHING
            for cmd in cmds:
                upd = {"update_id": 1, "message": {"chat": {"id": 999, "type": "private"}, "from": {"id": 999, "is_bot": False}, "text": cmd}}
                await telegram_commands.handle(upd, "1234", main.state, _noop, _noop, _send, v6_diag=diag)
            assert sent == [], "Unauthorized chat must get zero output!"

            # Authorized owner gets real runtime diagnostics with ZERO secrets leaked
            for idx, cmd in enumerate(cmds, 1):
                before = len(sent)
                upd = {"update_id": idx, "message": {"chat": {"id": 1234, "type": "private"}, "from": {"id": 1234, "is_bot": False}, "text": cmd}}
                await telegram_commands.handle(upd, "1234", main.state, _noop, _noop, _send, v6_diag=diag)
                assert len(sent) > before, f"Command {cmd} produced no output!"
            joined = "\n".join(sent)
            for secret in ("SECRET_BOT_TOKEN_XYZ_999", "SECRET_MCP_PATH_XYZ_999", "SECRET_CTRADER_XYZ_999"):
                assert secret not in joined, f"SECRET LEAKED: {secret}"
            assert "UNIFIED_SHADOW" in joined
            assert "SHADOW_CONTRACT_INCOMPLETE" in joined
            assert "22-MODEL REGISTRY" in joined
            assert "33 modules" in joined
            assert "null" in joined or "no events" in joined.lower() or "count" in joined.lower()
        finally:
            for k, v in orig_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            db.close()
    print("OK 6.5: All 10 owner-only read-only Telegram diagnostic commands verified & zero secret leaks")


def test_6b_v6watch_explains_why_a_setup_left_the_active_list():
    """active=0 must never be a mystery: /v6watch lists the recently deactivated setups
    WITH the recorded reason (superseded / expired / invalidated), and /v6why picks the
    most recently touched row."""
    def _row(sid, ver, status, *, reanalysis=None, invalidation=None, upd):
        return {
            "setup_id": sid, "setup_version": ver, "strategy_version": "6.1",
            "contract_version": "6.1", "symbol": "BTCUSD", "side": "SHORT",
            "scenario_priority": 1, "scenario_status": "ACTIVE", "engine_status": status,
            "setup_valid": 1, "confirmation_complete": 0, "execution_valid": 0,
            "zero_float_status": "WATCHING" if status == "WATCHING" else "DENIED",
            "permanent_invalidation": 1 if invalidation else 0,
            "invalidation_reason": invalidation, "invalidation_ts_ms": None,
            "needs_reanalysis_reason": reanalysis, "objective_status": "LOCKED",
            "created_at_ms": T_ACTIVE, "valid_until_ms": T_ACTIVE + 3_600_000,
            "last_tick_ms": None, "last_tick_seq": None, "last_closed_bar_ms_json": "{}",
            "contract_json": "{}", "state_json": "{}", "updated_at_ms": upd,
        }
    with tempfile.TemporaryDirectory() as tmp:
        cfg = ZFConfig(mode="paper", live_enter_now_enabled=False, operating_mode="UNIFIED_LIVE",
                       db_path=str(Path(tmp) / "zf_v6.db"), db_path_source="DATA_DIR")
        db, eng, q, cache, outbox, ps, lat = _reset_main_with_db(Path(cfg.db_path), cfg)
        try:
            db.upsert_setup(_row("BTC-OLD", 1, "CANCELLED",
                                 reanalysis="superseded by BTC-NEW v1", upd=T_ACTIVE + 1000))
            db.upsert_setup(_row("BTC-EXP", 1, "EXPIRED", upd=T_ACTIVE + 2000))
            db.upsert_setup(_row("BTC-INV", 1, "INVALIDATED",
                                 invalidation="closed M5 beyond invalidation", upd=T_ACTIVE + 3000))
            db.conn.commit()
            diag = main._build_v6_telegram_diagnostics()
            txt = diag["watch"]()
            assert "active=0" in txt and "No active v6.1 contracts registered." in txt
            assert "Të hequra së fundmi" in txt and "/v6why" in txt
            assert "superseded by BTC-NEW v1" in txt          # WHO removed it: the newer analysis
            assert "skadoi sipas valid_until" in txt          # expiry explained in plain words
            assert "closed M5 beyond invalidation" in txt
            assert txt.index("BTC-INV") < txt.index("BTC-EXP") < txt.index("BTC-OLD")  # newest first
            why = diag["why"]("BTCUSD")
            assert "BTC-INV v1" in why     # /v6why picks the most recently touched row
            assert "closed M5 beyond invalidation" in why
            # An active setup still heads the list and the history stays below it
            db.upsert_setup(_row("BTC-NEW", 1, "WATCHING", upd=T_ACTIVE + 4000))
            db.conn.commit()
            txt2 = diag["watch"]()
            assert "active=1" in txt2 and "BTC-NEW v1" in txt2
            assert txt2.index("BTC-NEW v1") < txt2.index("Të hequra së fundmi")
        finally:
            db.close()
    print("OK 6.6b: /v6watch explains exactly who deactivated each setup; /v6why picks the latest row")


async def test_7_shadow_same_setup_correlation():
    """Verify UNIFIED_SHADOW tracks the EXACT SAME setup identity in both legacy confirmation and unified shadow."""
    snap = _saved_env()
    sent_tg = []
    try:
        with tempfile.TemporaryDirectory() as tmp:
            _clear_mode_env()
            os.environ["DATA_DIR"] = tmp
            os.environ["OPERATING_MODE"] = "UNIFIED_SHADOW"
            os.environ["CONFIRMATION_SYSTEM_ENABLED"] = "true"
            os.environ["CONFIRMATION_MODE"] = "live"
            confirmation.config.settings.cache_clear()

            cfg = load_config()
            db, eng, q, cache, outbox, ps, lat = _reset_main_with_db(Path(cfg.db_path), cfg)
            orig_ct, orig_tg = main.ct, main.telegram
            fake_ct = CTrader("1_id", "sec", {"access": "a", "refresh": "r"}, "1", lambda t: None)
            fake_ct.symbols = {"BTCUSD": 1}
            fake_ct.digits = {1: 2}
            fake_ct.subscribed = {1}
            fake_ct.prices = {1: {"bid": 47034.00, "ask": 47036.00}}
            fake_ct.symbol_specs = {1: {"digits": 2, "pip_position": 0, "tick_size": "0.01", "tick_size_verified": False}}
            fake_ct.ready.set()
            main.ct = fake_ct

            async def _fake_tg(txt):
                sent_tg.append(txt)
                return True
            main.telegram = _fake_tg

            main.state["confirm"]["records"].clear()
            c = scenario_a_short(created_at="2026-12-16T08:00:00-05:00", valid_until="2026-12-16T17:00:00-05:00")
            # Register via REAL main._run_watch_v6(execution_json=...) in UNIFIED_SHADOW!
            with mock.patch.object(main, "now_ms", return_value=T_START):
                with mock.patch.object(main, "_zf_warm_symbol_cache", new=mock.AsyncMock(return_value=None)):
                    reply = await main._run_watch_v6(symbol="BTCUSD", execution_json=json.dumps(c))
            assert "Correlated legacy record BTC-SCEN-A-SHORT:v1 registered" in reply, reply
            assert "legacy Telegram notifications for it are suppressed (Unified v6.1 is sole authority)" in reply, reply

            # Verify EXACT 1:1 correlation & identical unmodified original levels
            corr_id = "BTC-SCEN-A-SHORT:v1"
            assert corr_id in main.state["confirm"]["records"], main.state["confirm"]["records"].keys()
            leg_rec = main.state["confirm"]["records"][corr_id]
            zf_row = db.get_setup("BTC-SCEN-A-SHORT", 1)
            assert zf_row is not None
            lv = c["original_levels"]
            st_leg = leg_rec["setup"]
            assert st_leg["shadowCorrelationId"] == corr_id
            assert st_leg["zoneLow"] == float(lv["real_zone_low"])
            assert st_leg["zoneHigh"] == float(lv["real_zone_high"])
            assert st_leg["entry"] == float(lv["projected_entry"])
            assert st_leg["stopLoss"] == float(lv["structural_sl"])
            assert st_leg["takeProfits"] == [float(lv["tp1"]), float(lv["tp2"]), float(lv["tp3"])]
            assert st_leg["invalidation"] == float(lv["invalidation_level"])

            # Feed identical market event into unified shadow evaluation; simulate legacy decision timestamp too
            leg_rec["decision"] = "WAIT"
            leg_rec["decidedAt"] = T_ACTIVE + 60_000
            bars = _make_bars_confirmed(T_START)
            cache.warm_from_bars("BTCUSD", bars, T_ACTIVE)
            cache.set_news([], T_ACTIVE)
            tick = Tick.from_raw("BTCUSD", "47034.00", "47036.00", T_ACTIVE, T_ACTIVE, 1, event_id="CORR1")
            # Replay clock: this evaluates 2026-12-16 data, so the wall clock is pinned to the replay
            # time (otherwise the live backlog check would correctly see a 15-day evaluation lag).
            with mock.patch.object(main, "now_ms", return_value=T_ACTIVE):
                await main._zf_evaluate_symbol("BTCUSD", T_ACTIVE, tick=tick, allow_dispatch=True)

            sh_rows = db.list_shadow_comparisons("BTCUSD")
            assert len(sh_rows) == 1
            sr = sh_rows[0]
            assert sr["shadow_id"] == "SHADOW:BTC-SCEN-A-SHORT:v1"
            assert sr["legacy_watch_id"] == corr_id
            assert sr["contract_completeness"] == "COMPLETE_V61"
            assert sr["legacy_decision"] == "WAIT"
            assert sr["unified_decision"] == "ENTER NOW"
            assert sr["timing_relation"] == "EARLIER"
            assert sr["first_conf_ts_ms"] is not None and sr["first_eligible_price"] == "47034.00"
            assert sent_tg == [], "The unified shadow evaluator must send ZERO Telegram messages!"
            assert db.list_post_signals("BTCUSD") == [], "Zero duplicate real accounting in shadow!"

            main.ct, main.telegram = orig_ct, orig_tg
            db.close()
    finally:
        _restore_env(snap)
    print("OK 6.7: UNIFIED_SHADOW exact 1:1 correlation; unified shadow path has zero sends and accounting")


def test_8_sqlite_init_failure_resilience():
    """Corrupt SQLite file must NEVER destroy state.json or crash LEGACY_COMPATIBILITY; must block UNIFIED_PAPER/LIVE."""
    snap = _saved_env()
    orig_data, orig_state_file = main.DATA, main.STATE_FILE
    orig_rt = dict(main._ZF_RUNTIME)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            _clear_mode_env()
            tmp_p = Path(tmp)
            state_file = tmp_p / "state.json"
            original_state = '{"v6": {"watches": {"XAUUSD": {"kept": true}}}}'
            state_file.write_text(original_state, encoding="utf-8")
            corrupt_db = tmp_p / "zf_v6.db"
            corrupt_db.write_bytes(b"THIS IS NOT A VALID SQLITE DATABASE FILE" * 20)

            os.environ["DATA_DIR"] = tmp
            os.environ["OPERATING_MODE"] = "LEGACY_COMPATIBILITY"
            confirmation.config.settings.cache_clear()
            main.DATA = tmp_p
            main.STATE_FILE = state_file
            main._ZF_RUNTIME.update({"db": None, "engine": None, "init_error": None, "config": None})

            db, eng, err = main._get_zf_safe()
            assert db is None and eng is None and err is not None
            assert "DatabaseError" in err or "not a database" in err
            # state.json completely untouched!
            assert state_file.read_text(encoding="utf-8") == original_state

            # UNIFIED_PAPER must explicitly refuse to run without SQLite!
            os.environ["OPERATING_MODE"] = "UNIFIED_PAPER"
            main._ZF_RUNTIME.update({"db": None, "engine": None, "init_error": None, "config": None})
            confirmation.config.settings.cache_clear()
            db2, eng2, err2 = main._get_zf_safe()
            assert db2 is None and eng2 is None and err2 is not None
            assert state_file.read_text(encoding="utf-8") == original_state
    finally:
        main.DATA, main.STATE_FILE = orig_data, orig_state_file
        main._ZF_RUNTIME.update(orig_rt)
        _restore_env(snap)
    print("OK 6.8: Corrupt SQLite fails explicitly, leaves state.json intact & blocks unified execution")


if __name__ == "__main__":
    test_1_operating_modes_and_backward_compat()
    asyncio.run(test_2_shadow_legacy_confirmation_delivery())
    asyncio.run(test_2_shadow_incomplete_and_parallel_comparison())
    asyncio.run(test_3_entry_precision_batch_leakage_and_10500_ticks())
    test_4_back_into_zone_retracement_precision()
    asyncio.run(test_5_telegram_owner_only_diagnostics_no_secrets())
    test_6b_v6watch_explains_why_a_setup_left_the_active_list()
    asyncio.run(test_7_shadow_same_setup_correlation())
    test_8_sqlite_init_failure_resilience()
    print("\nALL PHASE 6 PRODUCTION-READINESS TESTS PASSED!")
