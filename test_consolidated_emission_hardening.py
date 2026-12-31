"""Acceptance tests for consolidated-only V6 ENTER NOW emission hardening.

All transport is fake.  The market fixture and the 28 consolidated gates/FinalInspector are real;
the repository's existing test-only live-policy approval hook is used only for the live fixture.
No test calls Telegram, Railway, watch/clear tools, or a broker order API.
"""
from __future__ import annotations

import asyncio
import copy
import json
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

import confirmation
import confirmation.config as cconfig
import confirmation.state as cstate
import old
import test_consolidated_confirmation_wiring as wiring
import test_unified_v6 as tu
import test_zf_v6 as legacy_fixture
import zf_v6.agent_policy as agent_policy
import zf_v6.shared_facts as shared_facts
import zf_v6.unified_authority as unified_module
from confirmation.agents import final as confirmation_final
from zf_v6.config import ZFConfig, load_config
from zf_v6.db import ZFDatabase
from zf_v6.emission_authority import (
    UNIFIED_AUTHORITY,
    validate_consolidated_provenance,
)
from zf_v6.engine import ZeroFloatEngine
from zf_v6.market_feed import Tick
from zf_v6.outbox import OutboxDispatcher
from zf_v6.unified_authority import UnifiedV6Pipeline

T0 = wiring.T0
MIN = wiring.MIN
NOW = T0 + 15 * MIN


@pytest.fixture(autouse=True)
def _clean_policy_env(monkeypatch):
    # The live fixture uses the same explicit test hook as the pre-existing transport tests.
    monkeypatch.setattr(shared_facts, "is_approved_for_live", lambda cid, value: True)
    monkeypatch.delenv("ZF_V6_AGENT_POLICY", raising=False)
    cconfig.settings.cache_clear()
    yield
    cconfig.settings.cache_clear()


def _cfg(policy="consolidated", *, mode="live", operating_mode="UNIFIED_LIVE", live=True):
    return ZFConfig(
        mode=mode,
        live_enter_now_enabled=live,
        operating_mode=operating_mode,
        agent_policy=policy,
        paper_dev_profile="paper_c01_c14" if mode == "paper" else "",
        require_news_calendar=True,
        require_spread_baseline=False,
    )


def _inputs():
    return wiring._enter_now_inputs()


def _entry_rows(db):
    """ENTRY tickets only; REG:/NOTIF: are intentionally informational, not entry emissions."""
    return [row for row in db.list_outbox() if str(row.get("outbox_id") or "").startswith("OBX:")]


def _evaluate(db, cfg, contract, bars, *, now=NOW):
    pipe = UnifiedV6Pipeline(db, cfg)
    pipe.register_contract(contract, tu.BTC_SPEC, tu.contract_created_ms(contract))
    tick = Tick.from_raw(contract["identity"]["symbol"], wiring.ENTER_BID, wiring.ENTER_ASK, now, now, 1)
    out = pipe.evaluate(
        contract["identity"]["setup_id"], contract["identity"]["setup_version"],
        tick=tick, raw_bars_by_tf=bars, connected=True, now_ms=now,
        news_events=[], spread_baseline=10.0, persist=True,
    )
    return pipe, out, tick


def _revalidation(pipe, bars):
    """The same fresh UnifiedOutcome evidence contract wired in main._zf_dispatch_outbox."""
    def revalidate(item, latest_tick, now_ms):
        fresh = pipe.evaluate(
            item["setup_id"], item["setup_version"], tick=latest_tick, raw_bars_by_tf=bars,
            connected=True, now_ms=now_ms, news_events=[], spread_baseline=10.0,
            persist=False, for_dispatch_revalidation=True,
        )
        ok = fresh.final_decision == "ENTER NOW" and fresh.inspector_result.get("approved") is True
        audit = {
            "dispatch_snapshot_id": fresh.trace_event.get("snapshot_id"),
            "dispatch_quote": fresh.evidence.get("risk", {}).get("executable_price"),
            "dispatch_timestamp": now_ms,
            "dispatch_validation_result": "APPROVED" if ok else "ABORTED",
            "blocking_reasons": fresh.blocking_reasons[:6],
            "authority": UNIFIED_AUTHORITY,
            "final_decision": fresh.final_decision,
            "inspector_approved": fresh.inspector_result.get("approved") is True,
            "dispatch_quote_ts_ms": fresh.trace_event.get("quote_ts_ms"),
            "emission_provenance": fresh.evidence.get("emission_provenance"),
        }
        return ok, ", ".join(fresh.blocking_reasons[:3]), fresh.telegram_text, audit
    return revalidate


async def _dispatch(db, cfg, pipe, bars, tick, sent, *, now=NOW + 1000, revalidate=True):
    async def fake_send(text):
        sent.append(text)
        return True

    return await OutboxDispatcher(db, cfg).dispatch_pending(
        send_fn=fake_send,
        latest_tick_fn=lambda symbol: tick,
        safety_ok_fn=lambda *args: (True, "ok"),
        now_ms_fn=lambda: now,
        revalidate_dispatch_fn=_revalidation(pipe, bars) if revalidate else None,
    )


def _counts(db):
    return len(_entry_rows(db)), len(db.list_signals()), len(db.list_emission_authorizations())


def test_valid_consolidated_live_emits_once_with_real_proof_and_restart_dedup(tmp_path):
    contract, bars = _inputs()
    path = tmp_path / "consolidated-live.db"
    db = ZFDatabase(path)
    cfg = _cfg()
    pipe, out, tick = _evaluate(db, cfg, contract, bars)
    assert out.final_decision == "ENTER NOW", out.blocking_reasons
    ce = out.evidence["agent_policy_shadow"]["consolidated_evaluation"]
    assert ce["required_gates_total"] == ce["required_gates_passed"] == 28
    assert len(ce["gates"]) == 28 and all(g["status"] == "PASS" for g in ce["gates"].values())
    assert out.inspector_result["approved"] is True
    assert out.evidence["emission_provenance"]["final_invariants_valid"] is True
    assert out.evidence["emission_provenance"]["symbol"] == out.symbol
    assert out.evidence["emission_provenance"]["quote"]["ts_ms"] == NOW
    assert _counts(db) == (1, 1, 1)
    item = _entry_rows(db)[0]
    proof = db.get_emission_authorization(item["dedup_key"])
    assert validate_consolidated_provenance(
        proof, setup_id=out.setup_id, setup_version=out.setup_version, dedup_key=item["dedup_key"],
        symbol=out.symbol,
    ) == (True, "VALID")

    sent = []
    result = asyncio.run(_dispatch(db, cfg, pipe, bars, tick, sent))
    assert len(sent) == 1 and result[0]["state"] == "SENT", result
    assert _counts(db) == (1, 1, 1)

    # Duplicate evaluation and an attempted duplicate atomic write add nothing.
    duplicate = pipe.evaluate(
        out.setup_id, out.setup_version, tick=tick, raw_bars_by_tf=bars, connected=True,
        now_ms=NOW + 2000, news_events=[], spread_baseline=10.0, persist=True,
    )
    assert duplicate.should_enqueue_outbox is False and duplicate.should_emit_live is False
    assert db.enqueue_consolidated_emission(item, db.list_signals()[0], proof) is False
    assert _counts(db) == (1, 1, 1)
    db.close()

    # Restart: SENT is not drained again and re-evaluation cannot regenerate the signal.
    restarted = ZFDatabase(path)
    restarted_pipe = UnifiedV6Pipeline(restarted, cfg)
    sent_restart = []
    assert asyncio.run(_dispatch(restarted, cfg, restarted_pipe, bars, tick, sent_restart, now=NOW + 3000)) == []
    assert sent_restart == []
    again = restarted_pipe.evaluate(
        out.setup_id, out.setup_version, tick=tick, raw_bars_by_tf=bars, connected=True,
        now_ms=NOW + 4000, news_events=[], spread_baseline=10.0, persist=True,
    )
    assert again.should_enqueue_outbox is False and _counts(restarted) == (1, 1, 1)
    restarted.close()


@pytest.mark.parametrize("status", ["FAIL", "UNKNOWN"])
def test_legacy_enter_now_is_blocked_when_consolidated_gate_is_not_pass(monkeypatch, status):
    real_evaluate = agent_policy.evaluate_consolidated

    def blocked(features, agent_res, **kwargs):
        ce = real_evaluate(features, agent_res, **kwargs)
        gate = next(iter(ce["gates"]))
        ce["gates"][gate]["status"] = status
        ce["decision"] = "WAIT"
        ce["required_hard_gates_ok"] = False
        ce["required_gates_passed"] = 27
        ce["failed_required"] = [gate] if status == "FAIL" else []
        ce["unknown_required"] = [gate] if status == "UNKNOWN" else []
        return ce

    monkeypatch.setattr(agent_policy, "evaluate_consolidated", blocked)
    contract, bars = _inputs()
    db = ZFDatabase(":memory:")
    _, out, _ = _evaluate(db, _cfg(mode="paper", operating_mode="UNIFIED_PAPER", live=False), contract, bars)
    assert out.final_decision == "WAIT"
    assert _counts(db) == (0, 0, 0)
    db.close()


def test_consolidated_exception_and_atomic_write_exception_emit_zero(monkeypatch, tmp_path):
    contract, bars = _inputs()
    real_evaluate_shadow = unified_module.evaluate_shadow
    db = ZFDatabase(":memory:")
    monkeypatch.setattr(unified_module, "evaluate_shadow", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("synthetic")))
    _, out, _ = _evaluate(db, _cfg(mode="paper", operating_mode="UNIFIED_PAPER", live=False), contract, bars)
    assert out.final_decision == "WAIT" and _counts(db) == (0, 0, 0)
    db.close()

    # A failure after the outbox insert begins must roll back all three consolidated writes.
    monkeypatch.setattr(unified_module, "evaluate_shadow", real_evaluate_shadow)
    path = tmp_path / "atomic.db"
    db = ZFDatabase(path)
    cfg = _cfg()
    pipe = UnifiedV6Pipeline(db, cfg)
    pipe.register_contract(contract, tu.BTC_SPEC, tu.contract_created_ms(contract))
    monkeypatch.setattr(db, "insert_signal", lambda signal: (_ for _ in ()).throw(RuntimeError("synthetic write")))
    tick = Tick.from_raw(contract["identity"]["symbol"], wiring.ENTER_BID, wiring.ENTER_ASK, NOW, NOW, 1)
    with pytest.raises(RuntimeError, match="synthetic write"):
        pipe.evaluate(
            contract["identity"]["setup_id"], 1, tick=tick, raw_bars_by_tf=bars,
            connected=True, now_ms=NOW, news_events=[], spread_baseline=10.0, persist=True,
        )
    assert _counts(db) == (0, 0, 0) and not db.conn.in_transaction
    db.close()


def test_authorization_insert_failure_rolls_back_outbox_and_signal():
    contract, bars = _inputs()
    db = ZFDatabase(":memory:")
    cfg = _cfg()
    pipe = UnifiedV6Pipeline(db, cfg)
    pipe.register_contract(contract, tu.BTC_SPEC, tu.contract_created_ms(contract))
    db.conn.execute(
        """CREATE TRIGGER reject_consolidated_authorization
        BEFORE INSERT ON zf_emission_authorizations BEGIN
            SELECT RAISE(ABORT, 'synthetic authorization write');
        END"""
    )
    tick = Tick.from_raw(contract["identity"]["symbol"], wiring.ENTER_BID, wiring.ENTER_ASK, NOW, NOW, 1)
    with pytest.raises(sqlite3.IntegrityError, match="synthetic authorization write"):
        pipe.evaluate(
            contract["identity"]["setup_id"], 1, tick=tick, raw_bars_by_tf=bars,
            connected=True, now_ms=NOW, news_events=[], spread_baseline=10.0, persist=True,
        )
    assert _counts(db) == (0, 0, 0) and not db.conn.in_transaction
    db.close()


def test_direct_zero_float_engine_cannot_store_or_emit_in_consolidated_mode():
    bars = legacy_fixture.make_clean_short_bars()
    contract = legacy_fixture.base_short_contract(setup_id="CONSOLIDATED-DIRECT")
    db = ZFDatabase(":memory:")
    engine = ZeroFloatEngine(db, _cfg())
    engine.register_contract(contract, legacy_fixture.XAU_SPEC, legacy_fixture.T0)
    legacy_now = legacy_fixture.T0 + 15 * legacy_fixture.MIN_MS
    tick = Tick.from_raw("XAUUSD", "1999.45", "1999.65", legacy_now, legacy_now, 1)
    out = engine.evaluate_setup(
        "CONSOLIDATED-DIRECT", 1, tick=tick, raw_bars_by_tf=bars, connected=True, now_ms=legacy_now,
    )
    assert out.engine_status == "WATCHING"
    assert out.should_emit_signal is False and out.telegram_text is None and out.signal_record is None
    assert any("CONSOLIDATED_AUTHORITY_REQUIRED" in reason for reason in out.blocking_reasons)
    assert _counts(db) == (0, 0, 0)
    db.close()

    # Legacy rollback retains the old independent engine behavior (including its direct config).
    legacy_db = ZFDatabase(":memory:")
    legacy = ZeroFloatEngine(legacy_db, ZFConfig(mode="live", live_enter_now_enabled=True, agent_policy="legacy"))
    legacy.register_contract(legacy_fixture.base_short_contract(setup_id="LEGACY-ROLLBACK"), legacy_fixture.XAU_SPEC, legacy_fixture.T0)
    legacy_out = legacy.evaluate_setup(
        "LEGACY-ROLLBACK", 1, tick=tick, raw_bars_by_tf=bars, connected=True, now_ms=legacy_now,
    )
    assert legacy_out.should_emit_signal is True and len(legacy_db.list_signals()) == 1
    assert legacy_db.list_emission_authorizations() == []
    legacy_db.close()


def test_invalid_direct_consolidated_live_config_creates_no_entry_row():
    contract, bars = _inputs()
    db = ZFDatabase(":memory:")
    # Deliberately omit operating_mode: dataclass default is UNIFIED_PAPER, not a valid live cutover.
    cfg = ZFConfig(mode="live", live_enter_now_enabled=True, agent_policy="consolidated",
                   require_news_calendar=True, require_spread_baseline=False)
    _, out, _ = _evaluate(db, cfg, contract, bars)
    assert out.final_decision == "WAIT"
    assert any("CONSOLIDATED_LIVE_CONFIG=FAIL" in reason for reason in out.blocking_reasons)
    assert _counts(db) == (0, 0, 0)
    db.close()


def test_missing_persisted_provenance_and_compatibility_callback_never_send():
    contract, bars = _inputs()
    db = ZFDatabase(":memory:")
    cfg = _cfg()
    pipe, out, tick = _evaluate(db, cfg, contract, bars)
    item = _entry_rows(db)[0]
    db.conn.execute("DELETE FROM zf_emission_authorizations WHERE dedup_key = ?", (item["dedup_key"],))
    sent = []
    result = asyncio.run(_dispatch(db, cfg, pipe, bars, tick, sent))
    assert sent == [] and result[0]["state"] == "FAILED_EXPIRED"
    assert "CONSOLIDATED_PROVENANCE=FAIL" in result[0]["reason"]
    db.close()

    # A valid persisted row still cannot borrow a compatibility callback with no fresh proof.
    db = ZFDatabase(":memory:")
    pipe, out, tick = _evaluate(db, cfg, contract, bars)
    sent = []

    async def compatibility_dispatch():
        async def fake_send(text):
            sent.append(text)
            return True
        return await OutboxDispatcher(db, cfg).dispatch_pending(
            send_fn=fake_send, latest_tick_fn=lambda symbol: tick,
            safety_ok_fn=lambda *args: (True, "ok"), now_ms_fn=lambda: NOW + 1000,
            revalidate_dispatch_fn=lambda item, latest, now: (
                True, "OK", "legacy compatibility ENTER NOW", {"dispatch_validation_result": "APPROVED"}
            ),
        )

    result = asyncio.run(compatibility_dispatch())
    assert sent == [] and result[0]["state"] == "FAILED_EXPIRED"
    assert "CONSOLIDATED_FRESH_PROVENANCE=FAIL" in result[0]["reason"]
    assert _counts(db) == (1, 1, 1)  # the staged row is marked failed, not duplicated
    db.close()


@pytest.mark.parametrize("prefix", ["REG:", "NOTIF:"])
def test_informational_prefix_cannot_bypass_consolidated_entry_proof(prefix):
    contract, bars = _inputs()
    db = ZFDatabase(":memory:")
    cfg = _cfg()
    pipe, out, tick = _evaluate(db, cfg, contract, bars)
    item = _entry_rows(db)[0]
    forged_id = prefix + "forged-entry-ticket"
    db.conn.execute("UPDATE zf_outbox SET outbox_id = ? WHERE outbox_id = ?",
                    (forged_id, item["outbox_id"]))
    sent = []

    async def fake_send(text):
        sent.append(text)
        return True

    dispatcher = OutboxDispatcher(db, cfg)
    assert asyncio.run(dispatcher.dispatch_registration_acks(
        send_fn=fake_send, now_ms_fn=lambda: NOW + 1000)) == []
    assert asyncio.run(dispatcher.dispatch_lifecycle_notifications(
        send_fn=fake_send, now_ms_fn=lambda: NOW + 1000)) == []
    result = asyncio.run(dispatcher.dispatch_pending(
        send_fn=fake_send, latest_tick_fn=lambda symbol: tick,
        safety_ok_fn=lambda *args: (True, "ok"), now_ms_fn=lambda: NOW + 1000,
        revalidate_dispatch_fn=_revalidation(pipe, bars),
    ))
    assert sent == [] and result[0]["state"] == "FAILED_EXPIRED", result
    assert "outbox/dedup identity mismatch" in result[0]["reason"], result
    assert db.get_outbox(forged_id)["state"] == "FAILED_EXPIRED"
    assert len(db.list_signals()) == len(db.list_emission_authorizations()) == 1
    db.close()


def test_final_inspector_failure_and_revalidation_exception_send_zero(monkeypatch):
    contract, bars = _inputs()
    real_inspector = unified_module.unified_inspector
    real_evaluate_shadow = unified_module.evaluate_shadow
    for failure in ("inspector", "exception"):
        db = ZFDatabase(":memory:")
        cfg = _cfg()
        pipe, out, tick = _evaluate(db, cfg, contract, bars)
        if failure == "inspector":
            monkeypatch.setattr(
                unified_module, "unified_inspector",
                lambda **kwargs: {"approved": False, "defects": ["synthetic inspector failure"], "checked": 1},
            )
        original_revalidation = _revalidation(pipe, bars)

        def raising_revalidation(item, latest_tick, now_ms):
            if failure == "exception":
                raise RuntimeError("synthetic dispatch exception")
            return original_revalidation(item, latest_tick, now_ms)

        sent = []

        async def fake_send(text):
            sent.append(text)
            return True

        awaitable = OutboxDispatcher(db, cfg).dispatch_pending(
            send_fn=fake_send, latest_tick_fn=lambda symbol: tick,
            safety_ok_fn=lambda *args: (True, "ok"), now_ms_fn=lambda: NOW + 1000,
            revalidate_dispatch_fn=raising_revalidation,
        )
        result = asyncio.run(awaitable)
        # A business refusal (inspector) stays FAILED_EXPIRED. An exception raised by revalidation
        # is a pre-network internal failure and is recorded as DISPATCH_ABORTED. Both send zero.
        expected_state = "DISPATCH_ABORTED" if failure == "exception" else "FAILED_EXPIRED"
        assert sent == [] and result[0]["state"] == expected_state, (failure, result)
        assert _counts(db) == (1, 1, 1)
        db.close()
        # Restore explicitly without undoing the autouse live-policy fixture.
        monkeypatch.setattr(unified_module, "unified_inspector", real_inspector)
        monkeypatch.setattr(unified_module, "evaluate_shadow", real_evaluate_shadow)


def test_consolidated_paper_is_suppressed_and_legacy_dispatch_is_unchanged():
    contract, bars = _inputs()
    paper_db = ZFDatabase(":memory:")
    paper_cfg = _cfg(mode="paper", operating_mode="UNIFIED_PAPER", live=False)
    paper_pipe, paper_out, paper_tick = _evaluate(paper_db, paper_cfg, contract, bars)
    assert paper_out.final_decision == "ENTER NOW"
    assert _entry_rows(paper_db)[0]["state"] == "SUPPRESSED_PAPER"
    sent = []
    assert asyncio.run(_dispatch(paper_db, paper_cfg, paper_pipe, bars, paper_tick, sent, revalidate=False)) == []
    assert sent == [] and _counts(paper_db) == (1, 1, 1)
    paper_db.close()

    # Non-consolidated legacy dispatch keeps its previous no-provenance behavior.
    legacy_db = ZFDatabase(":memory:")
    legacy_cfg = _cfg(policy="legacy")
    legacy_pipe, legacy_out, legacy_tick = _evaluate(legacy_db, legacy_cfg, contract, bars)
    assert legacy_out.final_decision == "ENTER NOW" and legacy_db.list_emission_authorizations() == []
    sent = []
    result = asyncio.run(_dispatch(legacy_db, legacy_cfg, legacy_pipe, bars, legacy_tick, sent, revalidate=False))
    assert len(sent) == 1 and result[0]["state"] == "SENT"
    legacy_db.close()


def _apply_legacy_enter_now(cfg, *, v13=False):
    box = cstate.ensure_state({})
    setup = {"setupId": "V13-X" if v13 else "V6-X", "source": "V13" if v13 else "MASTER_V6",
             "pair": "XAUUSD", "symbol": "XAUUSD", "direction": "BUY"}
    rec = {"id": setup["setupId"], "setup": setup, "state": "AGENTS_ANALYZING", "created": NOW, "updated": NOW,
           "touch": {"t": NOW - MIN, "px": 2002.0}, "decision": None, "score": None, "confidence": None,
           "gateSince": None, "gateBar": None, "gateLast": None, "enterSent": False,
           "lastKey": None, "pending": None, "lastSent": 0, "sent": 0, "history": []}
    fin = {"agentName": confirmation_final.SPEC.name, "finalDecision": "ENTER NOW", "finalScore": 80,
           "finalConfidence": 80, "gatesPassed": True, "mainReasons": ["test"], "board": {},
           "failedGates": [], "failedKeys": [], "shouldNotifyTelegram": False}
    ev = {"final": fin, "reports": {"zoneTouch": {"touched": True, "agentName": "ZoneTouchAgent",
           "touchTime": NOW - MIN, "touchPrice": 2002.0}, "invalidation": {"invalidated": False}},
           "message": ("🟢 REAL CONFIRMATION — ENTER NOW · V13\nSource: V13\nSetup ID: V13-X"
                       if v13 else "🟢 REAL CONFIRMATION — ENTER NOW · V6\nSource: V6\nSetup ID: V6-X"),
           "holdReset": False, "latestClosedM1": NOW - MIN}
    cstate.apply(box, rec, ev, NOW, cfg)
    return box, rec, fin


def test_consolidated_confirmation_blocks_untrusted_queue_but_v13_uses_trusted_path():
    cfg = cconfig.Config(enabled=True, mode="live", consolidated_single_authority=True)
    box, rec, fin = _apply_legacy_enter_now(cfg)
    assert rec["decision"] == "ENTER NOW" and rec["state"] == "CONFIRMED_ENTRY"  # analysis remains
    assert box["outbox"] == [] and not rec["enterSent"] and not fin["shouldNotifyTelegram"]

    # Unknown mixed-queue entries are dropped after restart, even with a copied V13 title.
    box["outbox"].append([NOW, "🟢 REAL CONFIRMATION — ENTER NOW\nSource: V6\nSetup ID: V6-X"])
    box["outbox"].append([NOW, "🟢 REAL CONFIRMATION — ENTER NOW · V13\nSource: V13\nSetup ID: V13-X"])
    sent = []
    async def fake_send(text):
        sent.append(text)
        return True
    asyncio.run(old.flush(box, NOW + MIN, fake_send, lambda: None, consolidated_single_authority=True))
    assert sent == [] and box["outbox"] == []

    v13_box, v13_rec, _ = _apply_legacy_enter_now(cfg, v13=True)
    assert v13_box["outbox"] == [] and v13_rec["enterSent"] is True
    trusted_key = cstate.CONSOLIDATED_V13_OUTBOX
    assert len(v13_box[trusted_key]) == 1
    assert len(cstate.ensure_state({"confirm": v13_box})[trusted_key]) == 1  # restart preserves trusted origin
    v13_sent = []
    async def fake_v13_send(text):
        v13_sent.append(text)
        return True
    asyncio.run(old.flush(v13_box, NOW + MIN, fake_v13_send, lambda: None, outbox_key=trusted_key))
    assert len(v13_sent) == 1 and v13_box[trusted_key] == []

    legacy_box, _, _ = _apply_legacy_enter_now(
        cconfig.Config(enabled=True, mode="live", consolidated_single_authority=False), v13=True)
    assert len(legacy_box["outbox"]) == 1 and trusted_key not in legacy_box  # legacy/shadow layout unchanged


def test_consolidated_v13_send_loop_uses_only_the_trusted_sender(monkeypatch):
    from types import SimpleNamespace

    cfg = cconfig.Config(enabled=True, mode="live", consolidated_single_authority=True)
    box, rec, _ = _apply_legacy_enter_now(cfg, v13=True)
    trusted_key = cstate.CONSOLIDATED_V13_OUTBOX
    trusted_text = box[trusted_key][0][1]
    box["outbox"].extend([
        [NOW, "📊 report"],
        [NOW, "🟢 REAL CONFIRMATION — ENTER NOW · V6\nSource: V6\nSetup ID: V6-X"],
    ])
    generic_sent, trusted_sent = [], []

    async def generic(text):
        generic_sent.append(text)
        return True

    async def trusted(text):
        trusted_sent.append(text)
        return True

    deps = SimpleNamespace(telegram=generic, telegram_v13=trusted, now=lambda: NOW + MIN, save=lambda: None)
    sleeps = 0
    async def one_cycle(_seconds):
        nonlocal sleeps
        sleeps += 1
        if sleeps > 1:
            raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", one_cycle)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(confirmation.send_loop(deps, cfg, box))
    assert generic_sent == ["📊 report"] and trusted_sent == [trusted_text]
    assert box["outbox"] == [] and box[trusted_key] == []


def test_main_blocks_forged_tickets_and_preserves_trusted_ilos_v13_and_reports(monkeypatch):
    import main

    monkeypatch.setenv("ZF_V6_AGENT_POLICY", "consolidated")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "fake-chat")
    calls = []

    def forbidden_urlopen(*args, **kwargs):
        calls.append("urlopen")
        raise AssertionError("network transport must not be called for a blocked V6 ticket")

    monkeypatch.setattr(main.urllib.request, "urlopen", forbidden_urlopen)
    v6_ticket = "🟢 REAL CONFIRMATION — ENTER NOW\nSource: V6"
    assert asyncio.run(main._telegram_send(v6_ticket, archive=False)) is False
    assert asyncio.run(main.telegram_once(v6_ticket)) is False
    assert asyncio.run(main.telegram_once(v6_ticket + "\nAuthority: Unified v6.1")) is False
    # Copied V13 source/setup lines cannot exempt a V6 title from the consolidated boundary.
    forged_v13 = v6_ticket + "\nSource: V13\nSetup ID: V13-X"
    assert old.is_v6_enter_now_text(forged_v13)
    assert asyncio.run(main._telegram_send(forged_v13, archive=False)) is False
    assert asyncio.run(main.telegram_once(forged_v13)) is False
    forged_v13_title = "🟢 REAL CONFIRMATION — ENTER NOW · V13\nSource: V13\nSetup ID: V13-X"
    late_forged = "⚠️ I VONUAR 2 min (Telegram nuk e mori në kohë)\n" + v6_ticket
    assert asyncio.run(main._telegram_send(forged_v13_title, archive=False)) is False
    assert asyncio.run(main.telegram_once(forged_v13_title)) is False
    assert old.is_v6_enter_now_text(late_forged)
    assert asyncio.run(main._telegram_send(late_forged, archive=False)) is False
    assert calls == []

    class FakeResponse:
        def close(self):
            return None

    def fake_urlopen(*args, **kwargs):
        calls.append("urlopen")
        return FakeResponse()

    monkeypatch.setattr(main.urllib.request, "urlopen", fake_urlopen)
    ilos = "🎯 HYR TANI — BUY XAUUSD\nÇmimi: 2000.00\n(ILOS: CONFIRMED)"
    report = "📊 Weekly report\nENTER NOW alerts modeled: 2/3"
    v13 = "🟢 V13 · XAUUSD BUY · ZONA U PREK → HYR TANI"
    v13_confirmation = "🟢 REAL CONFIRMATION — ENTER NOW · V13\nSource: V13\nSetup ID: V13-X"
    assert asyncio.run(main._telegram_send(ilos, archive=False)) is True
    assert asyncio.run(main._telegram_send(report, archive=False)) is True
    assert asyncio.run(main._telegram_send(v13, archive=False)) is True
    # The identical green title is refused generically and allowed only via CONFIRM's trusted path.
    assert asyncio.run(main.CONFIRM.telegram(v13_confirmation)) is False
    assert asyncio.run(main.CONFIRM.telegram_v13(v13_confirmation)) is True
    assert calls == ["urlopen"] * 4

    sent_hyr = []
    async def fake_telegram(text):
        sent_hyr.append(text)
        return True
    monkeypatch.setattr(main, "telegram", fake_telegram)
    assert asyncio.run(main.send_hyr("XAUUSD", "buy", 2000.0, 1990.0, [2010.0], 2, "ILOS: CONFIRMED")) is None
    assert len(sent_hyr) == 1 and "HYR TANI" in sent_hyr[0]

    assert old.is_v6_enter_now_text("MULTISNIPER07 v6.0\nREAL CONFIRMATION — ENTER NOW\nSHORT XAUUSD")
    assert not old.is_v6_enter_now_text(ilos)
    assert not old.is_v6_enter_now_text(report)
    assert not old.is_v6_enter_now_text(v13)
    assert old.is_v6_enter_now_text(v13_confirmation)  # layout only; trusted origin comes from the queue


def test_transport_fail_closed_on_env_engine_mismatch(monkeypatch):
    import main
    from types import SimpleNamespace

    monkeypatch.setenv("ZF_V6_AGENT_POLICY", "legacy")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "fake-chat")
    monkeypatch.setattr(main, "_ZF_RUNTIME", {
        "config": SimpleNamespace(agent_policy="consolidated"),
    })
    monkeypatch.setattr(main.urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("mismatched consolidated config must not reach transport")))
    ticket = "🟢 REAL CONFIRMATION — ENTER NOW · V6\nSource: V6"
    assert asyncio.run(main._telegram_send(ticket, archive=False)) is False
    assert asyncio.run(main.telegram_once(ticket)) is False


def test_unified_transport_permit_is_task_local_and_reset(monkeypatch):
    import main
    from types import SimpleNamespace

    monkeypatch.setenv("ZF_V6_AGENT_POLICY", "consolidated")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "fake-chat")
    calls = []

    class FakeResponse:
        def close(self):
            return None

    def fake_urlopen(*args, **kwargs):
        assert main._ZF_VALIDATED_OUTBOX_SEND.get() is True  # only inside the validated send
        calls.append("send")
        return FakeResponse()

    monkeypatch.setattr(main.urllib.request, "urlopen", fake_urlopen)
    ticket = "🟢 REAL CONFIRMATION — ENTER NOW\nAuthority: forged text is irrelevant"

    class FakeOutbox:
        async def dispatch_registration_acks(self, **kwargs):
            return []

        async def dispatch_lifecycle_notifications(self, **kwargs):
            return []

        async def dispatch_pending(self, **kwargs):
            assert main._ZF_VALIDATED_OUTBOX_SEND.get() is False  # not for the whole drain
            await kwargs["send_fn"](ticket)
            assert main._ZF_VALIDATED_OUTBOX_SEND.get() is False  # reset before the next callback/item
            return [{"state": "SENT"}]

    monkeypatch.setattr(main, "_get_zf", lambda: (
        SimpleNamespace(), SimpleNamespace(config=SimpleNamespace(agent_policy="consolidated")),
    ))
    monkeypatch.setattr(main, "_ZF_RUNTIME", {
        "cache": SimpleNamespace(latest_tick=lambda symbol: None),
        "queue": SimpleNamespace(), "outbox": FakeOutbox(),
        "post_signal": SimpleNamespace(), "dispatch_wakeup": None,
    })
    result = asyncio.run(main._zf_dispatch_outbox())
    assert result == [{"state": "SENT"}] and calls == ["send"]
    assert main._ZF_VALIDATED_OUTBOX_SEND.get() is False
    assert asyncio.run(main.telegram_once(ticket)) is False
    assert calls == ["send"]


def test_real_main_dispatch_validates_then_permits_exactly_one_transport(monkeypatch):
    import main
    from types import SimpleNamespace
    from zf_v6.event_stream import EventMarketCache, OrderedEventQueue
    from zf_v6.post_signal import PostSignalMonitor

    monkeypatch.setenv("ZF_V6_AGENT_POLICY", "consolidated")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "fake-chat")
    contract, bars = _inputs()
    db = ZFDatabase(":memory:")
    cfg = _cfg()
    pipe, out, tick = _evaluate(db, cfg, contract, bars)
    assert out.final_decision == "ENTER NOW"
    # Remove only this test DB's informational rows so the assertion isolates the ENTRY ticket.
    db.conn.execute("DELETE FROM zf_outbox WHERE outbox_id NOT LIKE 'OBX:%'")

    cache = EventMarketCache()
    cache.warm_from_bars(out.symbol, bars, NOW)
    # Production readiness requires a real 30-sample spread baseline.  Supply chronological
    # synthetic pre-ticks, then the actual dispatch tick; do not bypass the G06 safety gate.
    for sequence in range(100, 130):
        ts = NOW - 30_000 + (sequence - 100) * 1000
        cache.ingest_tick(Tick.from_raw(
            out.symbol, wiring.ENTER_BID, wiring.ENTER_ASK, ts, ts, sequence,
        ))
    cache.ingest_tick(tick)
    assert cache.get_spread_baseline(out.symbol) == 10.0
    cache.set_news([], NOW)
    queue = OrderedEventQueue(maxsize=16, max_clock_skew_ms=30_000)
    runtime = {
        "db": db, "engine": pipe, "config": cfg, "cache": cache, "queue": queue,
        "outbox": OutboxDispatcher(db, cfg), "post_signal": PostSignalMonitor(db),
    }
    monkeypatch.setattr(main, "_ZF_RUNTIME", runtime)
    monkeypatch.setattr(main, "now_ms", lambda: NOW + 1000)
    monkeypatch.setattr(main.ct, "ready", SimpleNamespace(is_set=lambda: True))
    monkeypatch.setattr(main, "_zf_broker_specs", lambda: {})
    monkeypatch.setattr(main, "zf_check_live_readiness", lambda *a, **k: {"ready": True, "blockers": []})
    monkeypatch.setattr(main, "follow_unified_entry", lambda *a, **k: None)
    monkeypatch.setattr(main.telegram_commands, "archive_sent", lambda *a, **k: False)
    monkeypatch.setattr(main, "save", lambda: None)

    sent = []

    class FakeResponse:
        def close(self):
            return None

    def fake_urlopen(request, timeout=None):
        assert main._ZF_VALIDATED_OUTBOX_SEND.get() is True
        sent.append(json.loads(request.data.decode("utf-8"))["text"])
        return FakeResponse()

    monkeypatch.setattr(main.urllib.request, "urlopen", fake_urlopen)
    result = asyncio.run(main._zf_dispatch_outbox())
    assert len(result) == 1 and result[0]["state"] == "SENT", (
        result[0].get("reason"), result[0].get("dispatch_audit", {}).get("final_decision"),
        result[0].get("dispatch_audit", {}).get("blocking_reasons"),
    )
    assert len(sent) == 1 and "Authority: Unified v6.1" in sent[0]
    assert result[0]["dispatch_audit"]["emission_provenance"]["created_at_ms"] == NOW + 1000
    assert main._ZF_VALIDATED_OUTBOX_SEND.get() is False

    # The exact delivered artifact cannot be replayed through the direct transport after reset.
    assert asyncio.run(main.telegram_once(sent[0])) is False
    assert len(sent) == 1
    db.close()


def test_consolidated_env_flag_and_precedence(monkeypatch):
    monkeypatch.setenv("OPERATING_MODE", "UNIFIED_LIVE")
    monkeypatch.setenv("ZF_V6_MODE", "paper")
    monkeypatch.setenv("ZF_V6_LIVE_ENTER_NOW", "true")
    monkeypatch.setenv("ZF_V6_AGENT_POLICY", "consolidated")
    cconfig.settings.cache_clear()
    cfg = load_config()
    cc = cconfig.settings()
    assert cfg.operating_mode == "UNIFIED_LIVE" and cfg.mode == "paper" and not cfg.live_enter_now_enabled
    assert cfg.agent_policy == "consolidated"
    assert cc.consolidated_single_authority is True and cc.allow_legacy_v6 is False
    monkeypatch.setenv("ZF_V6_AGENT_POLICY", "unknown")
    cconfig.settings.cache_clear()
    assert cconfig.settings().consolidated_single_authority is False


def test_migration_007_is_additive_and_old_rows_fail_closed(tmp_path, monkeypatch):
    import zf_v6.db as db_module

    real_dir = Path(db_module.MIGRATIONS_DIR)
    capped = tmp_path / "migrations6"
    capped.mkdir()
    for source in real_dir.glob("*.sql"):
        if int(source.name.split("_", 1)[0]) <= 6:
            (capped / source.name).write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(db_module, "MIGRATIONS_DIR", capped)
    path = tmp_path / "old.db"
    db = ZFDatabase(path)
    assert db.migrate() == [1, 2, 3, 4, 5, 6]
    db.conn.execute("CREATE TABLE upgrade_probe (k TEXT PRIMARY KEY, v TEXT)")
    db.conn.execute("INSERT INTO upgrade_probe VALUES ('alpha', 'kept')")
    before_schema = {row["name"]: row["sql"] for row in db.conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
    db.close()
    monkeypatch.setattr(db_module, "MIGRATIONS_DIR", real_dir)
    upgraded = ZFDatabase(path)
    assert upgraded.migrate() == [7, 8, 9, 10, 11, 12] and upgraded.schema_version() == 12
    after_schema = {row["name"]: row["sql"] for row in upgraded.conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
    assert all(after_schema.get(name) == sql for name, sql in before_schema.items())
    assert "zf_emission_authorizations" in after_schema
    assert "idx_zf_emission_authorizations_setup" in after_schema
    # Migration 008 (/lir zone models) is strictly additive too: no existing table changed.
    assert "zf_zone_emissions" in after_schema
    assert "zf_ab_state" in after_schema
    assert upgraded.conn.execute("SELECT v FROM upgrade_probe WHERE k = 'alpha'").fetchone()[0] == "kept"
    assert upgraded.get_emission_authorization("missing") is None
    assert upgraded.migrate() == []
    upgraded.close()


def _store_proof_payload(db, item, payload):
    """Rewrite a genuine test artifact while keeping its relational envelope coherent."""
    db.conn.execute(
        """UPDATE zf_emission_authorizations SET
           setup_id = ?, setup_version = ?, authority = ?, policy_mode = ?, snapshot_id = ?,
           provenance_json = ?, created_at_ms = ? WHERE dedup_key = ?""",
        (payload["setup_id"], payload["setup_version"], payload["authority"], payload["policy_mode"],
         payload["snapshot_id"], json.dumps(payload, ensure_ascii=False, sort_keys=True),
         payload["created_at_ms"], item["dedup_key"]),
    )


@pytest.mark.parametrize("corruption", [
    "malformed_json", "duplicate_json_key", "envelope_mismatch", "setup_mismatch",
    "unknown_authority", "unknown_gate", "unknown_field", "float_gate_census", "non_pass_gate", "inspector_defect",
    "wrong_quote_side", "attempt_mismatch", "proof_symbol_mismatch", "outbox_symbol_mismatch",
    "signal_symbol_mismatch", "quote_side_mismatch", "entry_range_mismatch",
    "outbox_ticket_mismatch", "signal_event_mismatch",
])
def test_corrupted_genuine_authorization_never_dispatches(corruption):
    contract, bars = _inputs()
    db = ZFDatabase(":memory:")
    cfg = _cfg()
    pipe, out, tick = _evaluate(db, cfg, contract, bars)
    item = _entry_rows(db)[0]
    authorization = db.get_emission_authorization(item["dedup_key"])
    payload = json.loads(authorization["provenance_json"])

    if corruption == "malformed_json":
        db.conn.execute("UPDATE zf_emission_authorizations SET provenance_json = '{' WHERE dedup_key = ?",
                        (item["dedup_key"],))
    elif corruption == "duplicate_json_key":
        raw = authorization["provenance_json"]
        needle = '"authority": "unified_authority"'
        assert needle in raw
        db.conn.execute("UPDATE zf_emission_authorizations SET provenance_json = ? WHERE dedup_key = ?",
                        (raw.replace(needle, needle + ', "authority": "unified_authority"', 1), item["dedup_key"]))
    elif corruption == "envelope_mismatch":
        db.conn.execute("UPDATE zf_emission_authorizations SET snapshot_id = 'SNAP:forged' WHERE dedup_key = ?",
                        (item["dedup_key"],))
    else:
        if corruption == "setup_mismatch":
            payload["setup_id"] = "OTHER-SETUP"
        elif corruption == "unknown_authority":
            payload["authority"] = "independent_engine"
        elif corruption == "unknown_gate":
            gates = payload["consolidated_evaluation"]["gates"]
            first = next(iter(gates))
            gates["G99_UNKNOWN"] = gates.pop(first)
        elif corruption == "unknown_field":
            payload["unversioned_unknown_evidence"] = True
        elif corruption == "float_gate_census":
            payload["consolidated_evaluation"]["required_gates_passed"] = 28.0
        elif corruption == "non_pass_gate":
            first = next(iter(payload["consolidated_evaluation"]["gates"]))
            payload["consolidated_evaluation"]["gates"][first]["status"] = "UNKNOWN"
        elif corruption == "inspector_defect":
            payload["inspector"]["defects"] = ["contradictory approved evidence"]
        elif corruption == "wrong_quote_side":
            # The genuine fixture is SHORT/BID; ASK must not become its executable price.
            payload["quote"]["executable_price"] = payload["quote"]["ask"]
        elif corruption == "attempt_mismatch":
            payload["execution"]["attempt"] = 1  # leave base dedup/signal key: inconsistent :a1 proof
        elif corruption == "proof_symbol_mismatch":
            payload["symbol"] = "OTHER-MARKET"
        elif corruption == "outbox_symbol_mismatch":
            db.conn.execute("UPDATE zf_outbox SET symbol = 'OTHER-MARKET' WHERE outbox_id = ?",
                            (item["outbox_id"],))
        elif corruption == "signal_symbol_mismatch":
            db.conn.execute("UPDATE zf_signals SET symbol = 'OTHER-MARKET' WHERE dedup_key = ?",
                            (item["dedup_key"],))
        elif corruption == "quote_side_mismatch":
            db.conn.execute("UPDATE zf_outbox SET quote_side = 'ASK' WHERE outbox_id = ?",
                            (item["outbox_id"],))
        elif corruption == "entry_range_mismatch":
            db.conn.execute("UPDATE zf_outbox SET valid_entry_low = '46900.01' WHERE outbox_id = ?",
                            (item["outbox_id"],))
        elif corruption == "outbox_ticket_mismatch":
            db.conn.execute("UPDATE zf_outbox SET telegram_text = telegram_text || '\nforged' WHERE outbox_id = ?",
                            (item["outbox_id"],))
        elif corruption == "signal_event_mismatch":
            signal = db.get_signal(item["dedup_key"])
            evidence = json.loads(signal["evidence_json"])
            evidence["snapshot_id"] = "SNAP:forged"
            db.conn.execute("UPDATE zf_signals SET evidence_json = ? WHERE dedup_key = ?",
                            (json.dumps(evidence, sort_keys=True), item["dedup_key"]))
        if corruption not in (
            "outbox_symbol_mismatch", "signal_symbol_mismatch", "quote_side_mismatch", "entry_range_mismatch",
            "outbox_ticket_mismatch", "signal_event_mismatch",
        ):
            _store_proof_payload(db, item, payload)

    sent = []
    result = asyncio.run(_dispatch(db, cfg, pipe, bars, tick, sent))
    assert sent == [], (corruption, result)
    assert len(result) == 1 and result[0]["state"] == "FAILED_EXPIRED", (corruption, result)
    assert "CONSOLIDATED_PROVENANCE=FAIL" in result[0]["reason"], (corruption, result)
    assert _counts(db) == (1, 1, 1)
    db.close()


@pytest.mark.parametrize("retimestamp_replay", [False, True])
def test_replayed_genuine_dispatch_audit_is_not_fresh(retimestamp_replay):
    contract, bars = _inputs()
    db = ZFDatabase(":memory:")
    cfg = _cfg()
    pipe, out, tick = _evaluate(db, cfg, contract, bars)
    item = _entry_rows(db)[0]
    # Capture a real Unified revalidation artifact; no transport is called while capturing it.
    genuine = _revalidation(pipe, bars)(item, tick, NOW + 1000)
    assert genuine[0] is True
    replay = copy.deepcopy(genuine[3])
    dispatch_now = NOW + 2000
    if retimestamp_replay:
        # Even changing only the outer timestamp cannot make the old inner proof fresh.
        replay["dispatch_timestamp"] = dispatch_now

    sent = []
    async def fake_send(text):
        sent.append(text)
        return True

    result = asyncio.run(OutboxDispatcher(db, cfg).dispatch_pending(
        send_fn=fake_send, latest_tick_fn=lambda symbol: tick,
        safety_ok_fn=lambda *args: (True, "ok"), now_ms_fn=lambda: dispatch_now,
        revalidate_dispatch_fn=lambda item, latest, now: (True, "OK", genuine[2], replay),
    ))
    assert sent == [] and result[0]["state"] == "FAILED_EXPIRED", result
    assert "CONSOLIDATED_FRESH_PROVENANCE=FAIL" in result[0]["reason"], result
    assert _counts(db) == (1, 1, 1)
    db.close()


def test_fresh_dispatch_rejects_wrong_tick_symbol_even_with_replayed_quote_identity():
    contract, bars = _inputs()
    db = ZFDatabase(":memory:")
    cfg = _cfg()
    pipe, out, tick = _evaluate(db, cfg, contract, bars)
    item = _entry_rows(db)[0]
    dispatch_now = NOW + 1000
    genuine = _revalidation(pipe, bars)(item, tick, dispatch_now)
    assert genuine[0] is True
    # Keep event id, timestamps, Bid/Ask and proof byte-identical; change only the market.
    wrong_market = replace(tick, symbol="OTHER-MARKET")

    sent = []
    async def fake_send(text):
        sent.append(text)
        return True

    result = asyncio.run(OutboxDispatcher(db, cfg).dispatch_pending(
        send_fn=fake_send, latest_tick_fn=lambda symbol: wrong_market,
        safety_ok_fn=lambda *args: (True, "ok"), now_ms_fn=lambda: dispatch_now,
        revalidate_dispatch_fn=lambda item, latest, now: (True, "OK", genuine[2], genuine[3]),
    ))
    assert sent == [] and result[0]["state"] == "FAILED_EXPIRED", result
    assert "market symbol mismatch" in result[0]["reason"], result
    assert _counts(db) == (1, 1, 1)
    db.close()


def test_fresh_dispatch_must_keep_the_persisted_confirmation_identity():
    contract, bars = _inputs()
    db = ZFDatabase(":memory:")
    cfg = _cfg()
    pipe, out, tick = _evaluate(db, cfg, contract, bars)
    item = _entry_rows(db)[0]
    dispatch_now = NOW + 1000
    genuine = _revalidation(pipe, bars)(item, tick, dispatch_now)
    assert genuine[0] is True
    tampered = copy.deepcopy(genuine[3])
    quote = tampered["emission_provenance"]["quote"]
    quote["confirmation_ts_ms"] += 1  # chronology/hash still look plausible; identity is different

    sent = []
    async def fake_send(text):
        sent.append(text)
        return True

    result = asyncio.run(OutboxDispatcher(db, cfg).dispatch_pending(
        send_fn=fake_send, latest_tick_fn=lambda symbol: tick,
        safety_ok_fn=lambda *args: (True, "ok"), now_ms_fn=lambda: dispatch_now,
        revalidate_dispatch_fn=lambda item, latest, now: (True, "OK", genuine[2], tampered),
    ))
    assert sent == [] and result[0]["state"] == "FAILED_EXPIRED", result
    assert "fresh/persisted confirmation identity mismatch" in result[0]["reason"], result
    assert _counts(db) == (1, 1, 1)
    db.close()


def test_genuine_retracement_rearm_binds_a1_attempt_and_sends_only_new_ticket():
    contract = tu.scenario_a_short(
        primary_model=1, exec_method="FVG_ENTRY", post_action="WAIT_FOR_FVG_TOUCH",
        retracement_required=True, dynamic_opp_fvg=True,
    )
    _, bars = _inputs()
    hit = tu.T0 + 14 * tu.MIN_MS + 1000
    db = ZFDatabase(":memory:")
    cfg = _cfg()
    pipe = UnifiedV6Pipeline(db, cfg)
    pipe.register_contract(contract, tu.BTC_SPEC, tu.contract_created_ms(contract))
    tick = Tick.from_raw("BTCUSD", "47034.00", "47044.00", hit, hit, 2)
    first = pipe.evaluate(
        contract["identity"]["setup_id"], 1, tick=tick, raw_bars_by_tf=bars,
        connected=True, now_ms=hit, news_events=[], spread_baseline=10.0,
    )
    assert first.final_decision == "ENTER NOW", first.blocking_reasons
    base_item = _entry_rows(db)[0]
    base_key = base_item["dedup_key"]
    assert not base_key.endswith(":a1")

    bad_tick = Tick.from_raw("BTCUSD", "45000.00", "45010.00", hit + 1000, hit + 1000, 3)
    aborts = []

    async def fake_send(text):
        raise AssertionError("an out-of-range abort must not send")

    def on_abort(item, reason, now):
        action = pipe.rearm_after_aborted_dispatch(item["setup_id"], item["setup_version"], reason, now)
        aborts.append(action)

    aborted = asyncio.run(OutboxDispatcher(db, cfg).dispatch_pending(
        send_fn=fake_send, latest_tick_fn=lambda symbol: bad_tick,
        safety_ok_fn=lambda *args: (True, "ok"), now_ms_fn=lambda: hit + 1000,
        revalidate_dispatch_fn=_revalidation(pipe, bars), on_abort_fn=on_abort,
    ))
    assert aborted[0]["state"] == "FAILED_EXPIRED" and not aborts[0]["action"] == "NOOP_TERMINAL"
    assert aborts[0]["action"] == "REARMED_CONFIRMED_AWAITING_ENTRY"

    hit2 = hit + 2000
    tick2 = Tick.from_raw("BTCUSD", "47034.00", "47044.00", hit2, hit2, 4)
    second = pipe.evaluate(
        contract["identity"]["setup_id"], 1, tick=tick2, raw_bars_by_tf=bars,
        connected=True, now_ms=hit2, news_events=[], spread_baseline=10.0,
    )
    assert second.final_decision == "ENTER NOW", second.blocking_reasons
    rows = _entry_rows(db)
    assert [row["state"] for row in rows] == ["FAILED_EXPIRED", "PENDING"]
    attempt_item = rows[1]
    assert attempt_item["dedup_key"] == base_key + ":a1"
    base_signal = db.get_signal(base_key)
    attempt_signal = db.get_signal(attempt_item["dedup_key"])
    assert attempt_signal["execution_event_key"] == base_signal["execution_event_key"] + ":a1"
    assert attempt_signal["trigger_summary"] == base_signal["trigger_summary"]
    attempt_proof = json.loads(db.get_emission_authorization(attempt_item["dedup_key"])["provenance_json"])
    assert attempt_proof["execution"]["attempt"] == 1
    assert attempt_proof["execution"]["event_key"] == base_signal["trigger_summary"]

    sent = []
    result = asyncio.run(_dispatch(db, cfg, pipe, bars, tick2, sent, now=hit2 + 1000))
    assert len(sent) == 1 and result[0]["state"] == "SENT", result
    assert result[0]["outbox_id"] == attempt_item["outbox_id"]
    assert _counts(db) == (2, 2, 2)
    db.close()


def test_immediate_only_abort_marks_missed_and_never_reemits_late():
    contract, bars = _inputs()
    db = ZFDatabase(":memory:")
    cfg = _cfg()
    pipe, out, tick = _evaluate(db, cfg, contract, bars)
    assert out.final_decision == "ENTER NOW"
    bad_tick = Tick.from_raw("BTCUSD", "45000.00", "45010.00", NOW + 1000, NOW + 1000, 2)
    actions = []

    async def fake_send(text):
        raise AssertionError("aborted immediate entry must not send")

    result = asyncio.run(OutboxDispatcher(db, cfg).dispatch_pending(
        send_fn=fake_send, latest_tick_fn=lambda symbol: bad_tick,
        safety_ok_fn=lambda *args: (True, "ok"), now_ms_fn=lambda: NOW + 1000,
        revalidate_dispatch_fn=_revalidation(pipe, bars),
        on_abort_fn=lambda item, reason, now: actions.append(
            pipe.rearm_after_aborted_dispatch(item["setup_id"], item["setup_version"], reason, now)
        ),
    ))
    assert result[0]["state"] == "FAILED_EXPIRED"
    assert actions[0]["action"] == "MARKED_MISSED_ENTRY"

    late_tick = Tick.from_raw("BTCUSD", wiring.ENTER_BID, wiring.ENTER_ASK, NOW + 2000, NOW + 2000, 3)
    late = pipe.evaluate(
        out.setup_id, out.setup_version, tick=late_tick, raw_bars_by_tf=bars,
        connected=True, now_ms=NOW + 2000, news_events=[], spread_baseline=10.0,
    )
    assert late.final_decision != "ENTER NOW" and late.should_emit_live is False
    assert len(_entry_rows(db)) == 1 and len(db.list_signals()) == 1
    assert len(db.list_emission_authorizations()) == 1
    db.close()
