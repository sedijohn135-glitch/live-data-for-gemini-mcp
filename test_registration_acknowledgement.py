"""Task 20 regression suite: Unified-owned Telegram registration acknowledgement.

Required behavior:
- After durable successful registration AND established active monitoring, exactly ONE
  logical acknowledgement "SETUP REGISTERED — WATCHING" per setup_id + setup_version
  (deterministic outbox id REG:<setup_id>:v<setup_version>, INSERT OR IGNORE).
- The message carries the Gemini MASTER V6 analysis source, Unified v6.1 authority,
  the 32 agents + Supervisor as SHADOW/non-authoritative, setup_id/version/symbol/side,
  the exact unmodified registered zone, and no entry authorization.
- "NO TRADE" is never the headline and never cancels/parks/suppresses active monitoring.
- Rejected/failed registrations and already-terminal setups produce NO acknowledgement.
- Repeated status reads / reevaluations / re-registrations produce no duplicate.
- Correlated legacy + Unified records cannot produce duplicate acknowledgements and the
  32-agent record is never labeled as the source of the Unified analysis.
- Ambiguous Telegram delivery preserves the existing no-blind-retry behavior.
- The acknowledgement never sets setup_valid/confirmation_complete/execution_valid and
  never creates confirmation, first-eligible entry, dispatch evidence or ENTER NOW.

Interpreter: local CPython 3.11.2 (Python 3.13 runs in CI).
"""
import asyncio
import json
from types import SimpleNamespace

import confirmation
from confirmation import state as cstate
from zf_v6.db import ZFDatabase
from zf_v6.engine import ZeroFloatEngine
from zf_v6.market_feed import Tick
from zf_v6.outbox import OutboxDispatcher, is_informational
from zf_v6.registration_ack import (
    DEFAULT_SOURCE_LABEL,
    build_registration_ack_text,
    is_registration_ack,
    maybe_enqueue_registration_ack,
    reg_ack_outbox_id,
)
from zf_v6.unified_authority import UnifiedV6Pipeline

import test_unified_v6 as tu

T0 = tu.T0
MIN = 60_000


def _register(db, setup_id="BTC-REG-ACK"):
    eng = ZeroFloatEngine(db, tu.PAPER_CFG)
    c = tu.scenario_a_short(setup_id=setup_id)
    contract = eng.register_contract(c, tu.BTC_SPEC, tu.contract_created_ms(c))
    return eng, contract


async def _ok_send(text):
    _SENT.append(text)
    return True


_SENT: list[str] = []


def _reg_items(db):
    return [i for i in db.list_outbox() if is_registration_ack(i)]


# ---------------------------------------------------------------- a: exactly one ack

def check_exactly_one_ack_for_active_registration():
    _SENT.clear()
    db = ZFDatabase(":memory:")
    eng, contract = _register(db)
    assert maybe_enqueue_registration_ack(db, contract, T0 + 1000, mode="paper") is True
    items = _reg_items(db)
    assert len(items) == 1, items
    item = items[0]
    assert item["outbox_id"] == reg_ack_outbox_id("BTC-REG-ACK", 1) == "REG:BTC-REG-ACK:v1"
    assert item["state"] == "PENDING"
    assert item["dedup_key"] == "BTC-REG-ACK:v1:REGISTRATION_ACK"
    disp = OutboxDispatcher(db, tu.PAPER_CFG)
    res = asyncio.run(disp.dispatch_registration_acks(send_fn=_ok_send, now_ms_fn=lambda: T0 + 2000))
    assert len(_SENT) == 1 and res[0]["state"] == "SENT" and res[0]["sent"] is True
    assert _SENT[0] == item["telegram_text"]
    # a second dispatch produces NO second acknowledgement
    res2 = asyncio.run(disp.dispatch_registration_acks(send_fn=_ok_send, now_ms_fn=lambda: T0 + 3000))
    assert len(_SENT) == 1 and res2 == []
    assert db.get_outbox(item["outbox_id"])["state"] == "SENT"
    db.close()
    print("PASS check_exactly_one_ack_for_active_registration")


# ---------------------------------------------------------------- b: message content

def check_message_source_authority_zone_content():
    db = ZFDatabase(":memory:")
    eng, contract = _register(db, "BTC-REG-ACK-B")
    maybe_enqueue_registration_ack(db, contract, T0 + 1000, mode="paper")
    text = _reg_items(db)[0]["telegram_text"]
    lines = text.splitlines()
    assert lines[0] == "SETUP REGISTERED — WATCHING", lines[0]
    assert "Analysis source: Gemini MASTER V6 — v6.1 contract" in lines
    assert f"Analysis source: {DEFAULT_SOURCE_LABEL}" in lines
    assert "Initial analysis: NO TRADE NOW — real zone submitted for monitoring" in lines
    assert "Monitoring / confirmation / entry authority: Unified v6.1" in lines
    assert "Comparison engine: 32 agents + Supervisor — SHADOW / non-authoritative" in lines
    assert "Setup: BTC-REG-ACK-B · v1" in lines
    assert "Symbol / side: BTCUSD / SHORT" in lines
    lv = contract["original_levels"]
    assert f"Registered zone: {lv['real_zone_low']}–{lv['real_zone_high']}" in lines
    assert "No entry is authorized yet." in text
    # never a confirmation/entry claim or forbidden headline
    for forbidden in ("ENTER NOW", "REAL CONFIRMATION", "33-agent confirmed", "Multi-agent confirmed"):
        assert forbidden not in text, forbidden
    # the exact stored zone is reproduced, never modified/widened/recentered
    assert lv["real_zone_low"] in text and lv["real_zone_high"] in text
    db.close()
    print("PASS check_message_source_authority_zone_content")


# ---------------------------------------------------------------- c: NO TRADE not headline; monitoring kept

def check_no_trade_not_headline_and_monitoring_kept():
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, tu.PAPER_CFG)
    c = tu.scenario_a_short(setup_id="BTC-REG-ACK-C")
    contract = pipe.register_contract(c, tu.BTC_SPEC, tu.contract_created_ms(c))
    assert maybe_enqueue_registration_ack(db, contract, T0 + 1000, mode="paper") is True
    text = _reg_items(db)[0]["telegram_text"]
    assert not text.splitlines()[0].startswith("NO TRADE")
    assert text.splitlines()[0] == "SETUP REGISTERED — WATCHING"
    # "NO TRADE NOW" never cancels, parks or suppresses active monitoring
    row = db.get_setup("BTC-REG-ACK-C", 1)
    assert row["engine_status"] == "WATCHING" and not row["permanent_invalidation"]
    assert not row["needs_reanalysis_reason"]
    assert [r["setup_id"] for r in db.list_setups(active_only=True)] == ["BTC-REG-ACK-C"]
    out = pipe.evaluate("BTC-REG-ACK-C", 1, tick=Tick.from_raw("BTCUSD", "46500.00", "46501.00",
                                                                 T0 + 15 * MIN, T0 + 15 * MIN, 1),
                        raw_bars_by_tf=tu.synth_btc_short_bars(stage="TOUCH_ONLY"),
                        connected=True, now_ms=T0 + 15 * MIN, news_events=(), spread_baseline=10.0)
    assert out.gate_matrix, "monitoring must keep processing the registered setup"
    assert out.engine_status not in ("CANCELLED", "EXPIRED", "INVALIDATED"), out.engine_status
    assert [r["setup_id"] for r in db.list_setups(active_only=True)] == ["BTC-REG-ACK-C"]
    db.close()
    print("PASS check_no_trade_not_headline_and_monitoring_kept")


# ---------------------------------------------------------------- d: rejected/failed registration no ack

def check_rejected_or_inactive_registration_no_ack():
    db = ZFDatabase(":memory:")
    eng = ZeroFloatEngine(db, tu.PAPER_CFG)
    # (1) rejected/invalid contract: register_contract raises -> no acknowledgement
    bad = tu.scenario_a_short(setup_id="BTC-REG-BAD")
    bad.pop("ilos_context")
    try:
        eng.register_contract(bad, tu.BTC_SPEC, tu.contract_created_ms(bad))
        raise AssertionError("invalid contract must be rejected")
    except ValueError:
        pass
    assert _reg_items(db) == []
    # (2) a contract that was never durably registered -> no false WATCHING claim
    valid = tu.scenario_a_short(setup_id="BTC-REG-NEVER")
    assert maybe_enqueue_registration_ack(db, valid, T0 + 1000, mode="paper") is False
    assert _reg_items(db) == []
    # (3) already terminal/inactive setup -> no false WATCHING message
    eng2, contract = _register(db, "BTC-REG-DEAD")
    db.conn.execute("UPDATE zf_setups SET engine_status='INVALIDATED', permanent_invalidation=1 "
                    "WHERE setup_id='BTC-REG-DEAD'")
    assert maybe_enqueue_registration_ack(db, contract, T0 + 2000, mode="paper") is False
    assert _reg_items(db) == []
    db.close()
    print("PASS check_rejected_or_inactive_registration_no_ack")


# ---------------------------------------------------------------- e: no repeat on status reads / reevaluations

def check_status_reads_reevaluations_reregistration_no_repeat():
    _SENT.clear()
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, tu.PAPER_CFG)
    c = tu.scenario_a_short(setup_id="BTC-REG-ACK-E")
    contract = pipe.register_contract(c, tu.BTC_SPEC, tu.contract_created_ms(c))
    assert maybe_enqueue_registration_ack(db, contract, T0 + 1000, mode="paper") is True
    disp = OutboxDispatcher(db, tu.PAPER_CFG)
    asyncio.run(disp.dispatch_registration_acks(send_fn=_ok_send, now_ms_fn=lambda: T0 + 2000))
    assert len(_SENT) == 1
    # repeated status reads
    for _ in range(3):
        pipe.status_summary(symbol="BTCUSD")
    assert len(_reg_items(db)) == 1 and len(_SENT) == 1
    # a subsequent reevaluation
    pipe.evaluate("BTC-REG-ACK-E", 1, tick=Tick.from_raw("BTCUSD", "46500.00", "46501.00",
                                                          T0 + 16 * MIN, T0 + 16 * MIN, 1),
                  raw_bars_by_tf=tu.synth_btc_short_bars(stage="TOUCH_ONLY"),
                  connected=True, now_ms=T0 + 16 * MIN, news_events=(), spread_baseline=10.0)
    assert len(_reg_items(db)) == 1
    # idempotent re-registration of the same contract contents -> still exactly one
    contract2 = pipe.register_contract(c, tu.BTC_SPEC, tu.contract_created_ms(c))
    assert maybe_enqueue_registration_ack(db, contract2, T0 + 3000, mode="paper") is False
    assert len(_reg_items(db)) == 1
    res = asyncio.run(disp.dispatch_registration_acks(send_fn=_ok_send, now_ms_fn=lambda: T0 + 4000))
    assert res == [] and len(_SENT) == 1
    db.close()
    print("PASS check_status_reads_reevaluations_reregistration_no_repeat")


# ---------------------------------------------------------------- f: legacy + Unified no duplicate

def check_correlated_legacy_and_unified_no_duplicate_ack():
    # The legacy follow-notice (confirmation.announce) must never announce a record that
    # belongs to a Unified contract (shadowCorrelationId): Unified owns its acknowledgement.
    box = confirmation.ensure_state({})
    corr = {"id": "BTC-CORR-F:v1", "shadowCorrelationId": "BTC-CORR-F:v1", "announced": False,
            "state": "WAITING_FOR_ZONE_TOUCH",
            "setup": {"setupId": "BTC-CORR-F:v1", "source": "MASTER_V6", "pair": "BTCUSD", "symbol": "BTCUSD",
                      "digits": 2, "direction": "SHORT", "zoneLow": 46947.24, "zoneHigh": 47174.93,
                      "stopLoss": 47480.00, "takeProfits": [46129.13], "timestamp": T0}}
    plain = {"id": "PLAIN-F:v1", "announced": False, "state": "WAITING_FOR_ZONE_TOUCH",
             "setup": {"setupId": "PLAIN-F:v1", "source": "V6", "pair": "BTCUSD", "symbol": "BTCUSD",
                       "digits": 2, "direction": "SHORT", "zoneLow": 46947.24, "zoneHigh": 47174.93,
                       "stopLoss": 47480.00, "takeProfits": [46129.13], "timestamp": T0}}
    box["records"] = {corr["id"]: corr, plain["id"]: plain}
    queued = confirmation.announce(box, T0, SimpleNamespace(max_age_min=240))
    texts = [t for _, t in box["outbox"]]
    assert queued is True and len(texts) == 1, texts
    assert "BTC-CORR-F" not in texts[0], texts[0]          # correlated record NOT announced
    assert "PLAIN-F" in texts[0]                            # ordinary legacy records still are
    assert corr["announced"] is True and plain["announced"] is True
    # and the Unified side produces exactly one logical acknowledgement for the same identity
    db = ZFDatabase(":memory:")
    eng, contract = _register(db, "BTC-CORR-F")
    assert maybe_enqueue_registration_ack(db, contract, T0 + 1000, mode="paper") is True
    assert len(_reg_items(db)) == 1
    db.close()
    print("PASS check_correlated_legacy_and_unified_no_duplicate_ack")


# ---------------------------------------------------------------- g: 32-agent record not source, no second ENTER NOW

def check_shadow_record_not_source_and_no_second_enter_now():
    db = ZFDatabase(":memory:")
    eng, contract = _register(db, "BTC-CORR-G")
    raw_corr = __import__("zf_v6.shadow", fromlist=["legacy_raw_from_v61_contract"]).legacy_raw_from_v61_contract(contract, 2)
    assert raw_corr["source"] == "MASTER_V6" and raw_corr["shadowCorrelationId"] == "BTC-CORR-G:v1"
    # build the message: the 32-agent + Supervisor record is SHADOW / non-authoritative and
    # is never labeled as the source of the Unified analysis
    text = build_registration_ack_text(contract)
    assert "Analysis source: Gemini MASTER V6 — v6.1 contract" in text
    assert "32 agents" not in text.split("Analysis source:")[1].splitlines()[0]
    assert "Comparison engine: 32 agents + Supervisor — SHADOW / non-authoritative" in text
    # dispatch produces exactly one informational message and never an ENTER NOW
    _SENT.clear()
    maybe_enqueue_registration_ack(db, contract, T0 + 1000, mode="paper")
    disp = OutboxDispatcher(db, tu.PAPER_CFG)
    asyncio.run(disp.dispatch_registration_acks(send_fn=_ok_send, now_ms_fn=lambda: T0 + 2000))
    assert len(_SENT) == 1 and "ENTER NOW" not in _SENT[0]
    assert [i for i in db.list_outbox() if not is_informational(i)] == []  # no ENTER NOW outbox item (NOTIF: allowed - Task 21)
    db.close()
    print("PASS check_shadow_record_not_source_and_no_second_enter_now")


# ---------------------------------------------------------------- h: ambiguous delivery no blind retry

def check_ambiguous_delivery_no_blind_retry():
    db = ZFDatabase(":memory:")
    eng, contract = _register(db, "BTC-REG-ACK-H")
    maybe_enqueue_registration_ack(db, contract, T0 + 1000, mode="paper")
    disp = OutboxDispatcher(db, tu.PAPER_CFG)
    calls = []

    async def flaky(text):
        calls.append(text)
        raise ConnectionError("network gone mid-send")

    res = asyncio.run(disp.dispatch_registration_acks(send_fn=flaky, now_ms_fn=lambda: T0 + 2000))
    assert len(calls) == 1 and res[0]["state"] == "AMBIGUOUS_MANUAL_CHECK" and res[0]["sent"] is False
    # a later dispatch does NOT blindly retry an ambiguously delivered acknowledgement
    res2 = asyncio.run(disp.dispatch_registration_acks(send_fn=flaky, now_ms_fn=lambda: T0 + 3000))
    assert len(calls) == 1 and res2 == []
    assert db.get_outbox(reg_ack_outbox_id("BTC-REG-ACK-H", 1))["state"] == "AMBIGUOUS_MANUAL_CHECK"
    # non-ACK (False from transport) -> same no-blind-retry ambiguous handling
    eng2, contract2 = _register(db, "BTC-REG-ACK-H2")
    maybe_enqueue_registration_ack(db, contract2, T0 + 4000, mode="paper")
    res3 = asyncio.run(disp.dispatch_registration_acks(send_fn=lambda text: _false_send(),
                                                        now_ms_fn=lambda: T0 + 5000))
    assert res3[0]["state"] == "AMBIGUOUS_MANUAL_CHECK" and res3[0]["reason"] == "non_ack"

    async def _never(text):  # must not be called again for the ambiguous item
        raise AssertionError("no blind retry allowed")

    res4 = asyncio.run(disp.dispatch_registration_acks(send_fn=_never, now_ms_fn=lambda: T0 + 6000))
    assert res4 == []
    db.close()
    print("PASS check_ambiguous_delivery_no_blind_retry")


async def _false_send():
    return False


# ---------------------------------------------------------------- i: no flags / entry evidence changed

def check_ack_does_not_alter_flags_or_entry_gating():
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, tu.PAPER_CFG)
    c = tu.scenario_a_short(setup_id="BTC-REG-ACK-I")
    contract = pipe.register_contract(c, tu.BTC_SPEC, tu.contract_created_ms(c))
    tick = Tick.from_raw("BTCUSD", "46500.00", "46501.00", T0 + 15 * MIN, T0 + 15 * MIN, 1)
    bars = tu.synth_btc_short_bars(stage="TOUCH_ONLY")
    out1 = pipe.evaluate("BTC-REG-ACK-I", 1, tick=tick, raw_bars_by_tf=bars, connected=True,
                         now_ms=T0 + 15 * MIN, news_events=(), spread_baseline=10.0)
    flags_before = (out1.setup_valid, out1.confirmation_complete, out1.execution_valid,
                    out1.first_eligible_event_ts_ms, out1.alert_dispatch_ts_ms)
    row_before = db.get_setup("BTC-REG-ACK-I", 1)
    row_flags_before = (row_before["setup_valid"], row_before["confirmation_complete"],
                        row_before["execution_valid"],
                        json.loads(row_before["state_json"]).get("alerted_dedup_key"))
    # the acknowledgement is informational: it must not set/alter any of these
    maybe_enqueue_registration_ack(db, contract, T0 + 1000, mode="paper")
    out2 = pipe.evaluate("BTC-REG-ACK-I", 1, tick=tick, raw_bars_by_tf=bars, connected=True,
                         now_ms=T0 + 16 * MIN, news_events=(), spread_baseline=10.0)
    flags_after = (out2.setup_valid, out2.confirmation_complete, out2.execution_valid,
                   out2.first_eligible_event_ts_ms, out2.alert_dispatch_ts_ms)
    assert flags_before == flags_after, (flags_before, flags_after)
    row_after = db.get_setup("BTC-REG-ACK-I", 1)
    row_flags_after = (row_after["setup_valid"], row_after["confirmation_complete"],
                       row_after["execution_valid"],
                       json.loads(row_after["state_json"]).get("alerted_dedup_key"))
    assert row_flags_before == row_flags_after, (row_flags_before, row_flags_after)
    assert out2.should_enqueue_outbox is False and out2.should_emit_live is False
    assert out2.first_eligible_event_ts_ms is None and out2.alert_dispatch_ts_ms is None
    assert [i for i in db.list_outbox() if not is_informational(i)] == []  # no ENTER NOW item (NOTIF: allowed - Task 21)
    # the ack item itself carries NO entry/dispatch evidence
    item = _reg_items(db)[0]
    assert item["candidate_exec_price"] == "" and item["confirmation_ts_ms"] == 0
    assert item["first_eligible_event_ts_ms"] == 0 and item["dispatch_ts_ms"] is None
    assert item["valid_entry_low"] == contract["original_levels"]["real_zone_low"]
    assert item["valid_entry_high"] == contract["original_levels"]["real_zone_high"]
    db.close()
    print("PASS check_ack_does_not_alter_flags_or_entry_gating")


# ---------------------------------------------------------------- j: existing dispatch behavior unchanged

def check_existing_enter_now_dispatch_behavior_unchanged():
    _SENT.clear()
    db = ZFDatabase(":memory:")
    eng, contract = _register(db, "BTC-REG-ACK-J")
    maybe_enqueue_registration_ack(db, contract, T0 + 1000, mode="paper")
    # a pre-existing-style ENTER NOW outbox item (non-REG) in the SAME outbox
    db.enqueue_outbox({
        "outbox_id": "OBX:BTC-REG-ACK-J:v1:CONF:1", "dedup_key": "BTC-REG-ACK-J:v1:CONF:1",
        "setup_id": "BTC-REG-ACK-J", "setup_version": 1, "symbol": "BTCUSD", "side": "SHORT",
        "mode": "paper", "state": "PENDING", "attempts": 0, "telegram_text": "REAL CONFIRMATION — ENTER NOW",
        "valid_entry_low": "46000.00", "valid_entry_high": "47000.00", "candidate_exec_price": "46500.00",
        "quote_side": "BID", "confirmation_ts_ms": T0, "first_eligible_event_ts_ms": T0,
        "dispatch_ts_ms": None, "last_error": None, "created_at_ms": T0, "updated_at_ms": T0,
    })
    disp = OutboxDispatcher(db, tu.PAPER_CFG)

    async def never(text):
        raise AssertionError("paper mode must not send ENTER NOW")

    # dispatch_pending keeps its existing behavior: ENTER NOW -> SUPPRESSED_PAPER, nothing sent
    res = asyncio.run(disp.dispatch_pending(
        send_fn=never,
        latest_tick_fn=lambda sym: None,
        safety_ok_fn=lambda sid, sym, ver: (True, "ok"),
        now_ms_fn=lambda: T0 + 2000,
    ))
    assert len(res) == 1 and res[0]["state"] == "SUPPRESSED_PAPER" and res[0]["sent"] is False
    # ...and it never touches the registration acknowledgement (still PENDING)
    assert db.get_outbox(reg_ack_outbox_id("BTC-REG-ACK-J", 1))["state"] == "PENDING"
    # the registration acknowledgement dispatches independently of paper/live ENTER NOW suppression
    res2 = asyncio.run(disp.dispatch_registration_acks(send_fn=_ok_send, now_ms_fn=lambda: T0 + 3000))
    assert res2[0]["state"] == "SENT" and len(_SENT) == 1
    db.close()
    print("PASS check_existing_enter_now_dispatch_behavior_unchanged")


if __name__ == "__main__":
    check_exactly_one_ack_for_active_registration()
    check_message_source_authority_zone_content()
    check_no_trade_not_headline_and_monitoring_kept()
    check_rejected_or_inactive_registration_no_ack()
    check_status_reads_reevaluations_reregistration_no_repeat()
    check_correlated_legacy_and_unified_no_duplicate_ack()
    check_shadow_record_not_source_and_no_second_enter_now()
    check_ambiguous_delivery_no_blind_retry()
    check_ack_does_not_alter_flags_or_entry_gating()
    check_existing_enter_now_dispatch_behavior_unchanged()
    print("ALL REGISTRATION ACKNOWLEDGEMENT CHECKS PASSED (CPython 3.11.2 local)")
