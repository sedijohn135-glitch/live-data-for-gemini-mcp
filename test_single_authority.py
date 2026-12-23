"""Single-authority Unified cutover tests (dispatch authority only).

Covers the required behaviors (Task 21 cutover included):
- UNIFIED_SHADOW: Unified sends no live ENTER NOW; correlated legacy 32-agent records send
  ZERO legacy Telegram messages in EVERY operating mode (the Unified outbox is the sole
  user-facing authority); the legacy decision/Supervisor/state persistence is unchanged.
- UNIFIED_LIVE/UNIFIED_PAPER: correlated legacy 32-agent records send ZERO ENTER NOW messages
  (the Unified outbox is the sole sender); non-correlated legacy records are unchanged.
- One setup event -> at most one authoritative ENTER NOW; restart/reevaluation never duplicate.
- Ambiguous Telegram delivery -> AMBIGUOUS_MANUAL_CHECK, NEVER a blind retry.
- Late confirmation -> MISSED ENTRY / DO NOT CHASE, never a late ENTER NOW.

Run: python test_single_authority.py   (records interpreter; CI runs it on Python 3.13)
"""
import asyncio
import inspect
import os
import sys
import urllib.request

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
os.environ.setdefault("TELEGRAM_CHAT_ID", "1")

import main                                    # noqa: E402
import test_unified_v6 as tu                   # noqa: E402  (shared synthetic harness)
from confirmation import config as cconfig     # noqa: E402
from confirmation import state as cstate       # noqa: E402
from confirmation.agents import final as cfinal  # noqa: E402
from zf_v6.config import ZFConfig              # noqa: E402
from zf_v6.db import ZFDatabase                # noqa: E402
from zf_v6.market_feed import Tick             # noqa: E402
from zf_v6.outbox import OutboxDispatcher      # noqa: E402
from zf_v6.unified_authority import UnifiedV6Pipeline  # noqa: E402

T0 = tu.T0
MIN_MS = tu.MIN_MS
SID = "BTC-SCEN-A-SHORT"

LIVE_DISPATCH_CFG = ZFConfig(mode="live", live_enter_now_enabled=True)


# --------------------------------------------------------------------------------------
# Legacy 32-agent side: correlated-record ENTER NOW suppression (state.apply queue boundary)
# --------------------------------------------------------------------------------------
def _legacy_cfg(single_authority: bool):
    return cconfig.Config(enabled=True, mode="live", unified_single_authority=single_authority)


def _apply_enter_now(cfg, correlated: bool):
    """Drive state.apply straight to a CONFIRMED_ENTRY decision for a legacy record."""
    box = cstate.ensure_state({})
    now = T0 + 15 * MIN_MS
    st = {"setupId": "SA:H1", "pair": "XAUUSD", "symbol": "XAUUSD", "direction": "BUY"}
    if correlated:
        st["shadowCorrelationId"] = "SA-H1:v1"
    rec = {"id": "SA:H1", "setup": st, "state": "AGENTS_ANALYZING", "created": now, "updated": now,
           "touch": {"t": now - MIN_MS, "px": 2002.0}, "decision": None, "score": None, "confidence": None,
           "gateSince": None, "gateBar": None, "gateLast": None, "enterSent": False,
           "lastKey": None, "pending": None, "lastSent": 0, "sent": 0, "history": []}
    if correlated:
        rec["shadowCorrelationId"] = "SA-H1:v1"
    fin = {"agentName": cfinal.SPEC.name, "finalDecision": "ENTER NOW", "finalScore": 80, "finalConfidence": 80,
           "gatesPassed": True, "mainReasons": ["single-authority test"], "board": {}, "failedGates": [],
           "failedKeys": [], "shouldNotifyTelegram": False}
    ev = {"final": fin,
          "reports": {"zoneTouch": {"touched": True, "agentName": "ZoneTouchAgent",
                                    "touchTime": now - MIN_MS, "touchPrice": 2002.0},
                      "invalidation": {"invalidated": False}},
          "message": "ENTER NOW test message", "holdReset": False, "latestClosedM1": now - MIN_MS}
    out = cstate.apply(box, rec, ev, now, cfg)
    return box, rec, fin, out


def check_unified_shadow_correlated_legacy_zero_enter_now():
    """Task 21 cutover — UNIFIED_SHADOW (unified_single_authority=False): a correlated legacy
    record reaches CONFIRMED_ENTRY but sends ZERO legacy Telegram messages. Unified v6.1 is
    the sole user-facing authority for correlated contracts in EVERY operating mode; the
    legacy decision and Supervisor snapshot are unchanged and a suppressed Unified ENTER NOW
    is never replaced by a legacy ENTER NOW."""
    box, rec, fin, _ = _apply_enter_now(_legacy_cfg(False), correlated=True)
    assert box["outbox"] == [], box["outbox"]
    assert not rec["enterSent"] and rec["sent"] == 0 and not fin["shouldNotifyTelegram"], (rec, fin)
    assert rec["state"] == "CONFIRMED_ENTRY" and rec["decision"] == "ENTER NOW", rec  # decision unchanged
    assert rec["why"] is not None  # the Supervisor snapshot is still recorded


def check_unified_live_correlated_legacy_zero_enter_now():
    """UNIFIED_LIVE (unified_single_authority=True): a correlated legacy record reaches the
    CONFIRMED_ENTRY decision but sends ZERO ENTER NOW messages — no second live signal."""
    box, rec, fin, _ = _apply_enter_now(_legacy_cfg(True), correlated=True)
    assert box["outbox"] == [], box["outbox"]
    assert not rec["enterSent"] and rec["sent"] == 0 and not fin["shouldNotifyTelegram"], (rec, fin)
    assert rec["state"] == "CONFIRMED_ENTRY" and rec["decision"] == "ENTER NOW", rec  # decision unchanged
    assert rec["why"] is not None  # the Supervisor snapshot is still recorded


def check_unified_live_non_correlated_legacy_unchanged():
    """UNIFIED_LIVE: a NON-correlated legacy record still notifies — only Unified-correlated
    records are subject to the single-authority suppression."""
    box, rec, fin, _ = _apply_enter_now(_legacy_cfg(True), correlated=False)
    assert len(box["outbox"]) == 1 and box["outbox"][0][1] == "ENTER NOW test message", box["outbox"]
    assert rec["enterSent"] and fin["shouldNotifyTelegram"], rec


def check_correlated_legacy_all_notifications_suppressed():
    """Task 21 cutover: the suppression covers ALL legacy Telegram output for correlated
    records (MISSED MOVE / INVALIDATED / EXPIRED / WAIT / ENTER NOW ...) — not only ENTER NOW.
    The decision and state persistence for the correlated record are unchanged."""
    box = cstate.ensure_state({})
    now = T0 + 15 * MIN_MS
    st = {"setupId": "SA:H1", "pair": "XAUUSD", "symbol": "XAUUSD", "direction": "BUY",
          "shadowCorrelationId": "SA-H1:v1"}
    rec = {"id": "SA:H1", "setup": st, "shadowCorrelationId": "SA-H1:v1", "state": "AGENTS_ANALYZING",
           "created": now, "updated": now, "touch": {"t": now - MIN_MS, "px": 2002.0}, "decision": None,
           "score": None, "confidence": None, "gateSince": None, "gateBar": None, "gateLast": None,
           "enterSent": False, "lastKey": None, "pending": None, "lastSent": 0, "sent": 0, "history": []}
    fin = {"agentName": cfinal.SPEC.name, "finalDecision": "MISSED_MOVE", "finalScore": 0, "finalConfidence": 80,
           "gatesPassed": False, "mainReasons": ["late"], "board": {}, "failedGates": [], "failedKeys": [],
           "shouldNotifyTelegram": False}
    ev = {"final": fin,
          "reports": {"zoneTouch": {"touched": True, "agentName": "ZoneTouchAgent",
                                    "touchTime": now - MIN_MS, "touchPrice": 2002.0},
                      "invalidation": {"invalidated": False}},
          "message": "MISSED MOVE — DO NOT CHASE", "holdReset": False, "latestClosedM1": now - MIN_MS}
    cstate.apply(box, rec, ev, now, _legacy_cfg(True))
    assert box["outbox"] == [], box["outbox"]  # no legacy MISSED MOVE Telegram message either
    assert rec["state"] == "MISSED_MOVE" and rec["decision"] == "MISSED_MOVE" and not rec["enterSent"]


def check_settings_wires_single_authority_flag():
    """settings() derives the flag from OPERATING_MODE (or ZF_V6_MODE): True only for the
    UNIFIED_PAPER/UNIFIED_LIVE modes where the Unified outbox is the sole ENTER NOW sender."""
    saved = {k: os.environ.get(k) for k in ("OPERATING_MODE", "ZF_V6_MODE")}
    try:
        for mode, expected in (("UNIFIED_SHADOW", False), ("LEGACY_COMPATIBILITY", False),
                               ("UNIFIED_PAPER", True), ("UNIFIED_LIVE", True)):
            os.environ["OPERATING_MODE"] = mode
            cconfig.settings.cache_clear()  # settings() is @functools.cache per process
            cfg = cconfig.settings()
            assert cfg.unified_single_authority is expected, (mode, cfg.unified_single_authority)
        os.environ.pop("OPERATING_MODE", None)
        os.environ["ZF_V6_MODE"] = "live"
        cconfig.settings.cache_clear()
        assert cconfig.settings().unified_single_authority is True
        os.environ.pop("ZF_V6_MODE", None)
        cconfig.settings.cache_clear()
        assert cconfig.settings().unified_single_authority is False  # bare default = LEGACY_COMPATIBILITY
    finally:
        cconfig.settings.cache_clear()
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# --------------------------------------------------------------------------------------
# Unified outbox dispatcher: mode gating, idempotency, restart, ambiguous delivery, late entry
# --------------------------------------------------------------------------------------
def _db_with_setup(cfg):
    """A migrated zf db with one real registered setup (outbox rows FK to zf_setups)."""
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, cfg)  # migrates
    pipe.register_contract(tu.scenario_a_short(), tu.BTC_SPEC, T0)
    return db, pipe


def _mk_item(oid="OBX:T-1:v1:CONF:1", state="PENDING", lo="46000.00", hi="48000.00",
             side="SHORT", ts=None):
    ts = T0 if ts is None else ts
    return {"outbox_id": oid, "dedup_key": oid[4:], "setup_id": SID, "setup_version": 1,
            "symbol": "BTCUSD", "side": side, "mode": "live", "state": state, "attempts": 0,
            "telegram_text": "ENTER NOW BTCUSD SHORT (single-authority test)", "valid_entry_low": lo,
            "valid_entry_high": hi, "candidate_exec_price": "47000.00",
            "quote_side": "ASK" if side == "LONG" else "BID",
            "confirmation_ts_ms": ts, "first_eligible_event_ts_ms": ts, "dispatch_ts_ms": None,
            "last_error": None, "created_at_ms": ts, "updated_at_ms": ts}


async def _dispatch(db, cfg, send_fn, tick, on_abort_fn=None):
    disp = OutboxDispatcher(db, cfg)
    return await disp.dispatch_pending(
        send_fn=send_fn, latest_tick_fn=lambda s: tick,
        safety_ok_fn=lambda s, sym, v: (True, "ok"), now_ms_fn=lambda: T0 + MIN_MS,
        on_abort_fn=on_abort_fn)


def check_unified_shadow_paper_sends_no_live_enter_now():
    """UNIFIED_SHADOW/paper: the dispatcher suppresses instead of sending — Unified sends no
    live ENTER NOW while legacy keeps the authority."""
    async def scenario():
        db, _ = _db_with_setup(tu.PAPER_CFG)
        assert db.enqueue_outbox(_mk_item())   # a PENDING candidate in SHADOW/paper mode
        sent = []

        async def send_ok(txt):
            sent.append(txt)
            return True
        res = await _dispatch(db, tu.PAPER_CFG, send_ok,
                              Tick.from_raw("BTCUSD", "47000.00", "47010.00", T0 + MIN_MS, T0 + MIN_MS, 1))
        assert sent == [], sent
        assert res and res[0]["state"] == "SUPPRESSED_PAPER", res
        assert db.get_outbox("OBX:T-1:v1:CONF:1")["state"] == "SUPPRESSED_PAPER"
        db.close()
    asyncio.run(scenario())


def check_one_event_one_send_and_restart_never_resends():
    """One setup event -> exactly one authoritative ENTER NOW; a restart re-drains only
    PENDING rows, so a committed (SENT) notification is never duplicated."""
    async def scenario():
        db, _ = _db_with_setup(LIVE_DISPATCH_CFG)
        item = _mk_item()
        assert db.enqueue_outbox(item) is True
        assert db.enqueue_outbox(item) is False       # INSERT OR IGNORE: same event -> one row
        assert len(db.list_outbox()) == 1
        tick = Tick.from_raw("BTCUSD", "47000.00", "47010.00", T0 + MIN_MS, T0 + MIN_MS, 1)
        sent = []

        async def send_ok(txt):
            sent.append(txt)
            return True
        res1 = await _dispatch(db, LIVE_DISPATCH_CFG, send_ok, tick)
        assert len(sent) == 1 and res1[0]["sent"] is True and res1[0]["state"] == "SENT" \
            and res1[0]["dispatch_state"] == "DELIVERY_ACKNOWLEDGED", res1
        # Restart / next drain cycle: SENT rows are not re-listed -> zero further sends.
        res2 = await _dispatch(db, LIVE_DISPATCH_CFG, send_ok, tick)
        assert len(sent) == 1 and res2 == [], (sent, res2)
        db.close()
    asyncio.run(scenario())


def check_ambiguous_delivery_manual_check_no_blind_retry():
    """Ambiguous transport failure -> AMBIGUOUS_MANUAL_CHECK after ONE attempt; the row is
    never auto-retried (no blind duplicate)."""
    async def scenario():
        db, _ = _db_with_setup(LIVE_DISPATCH_CFG)
        assert db.enqueue_outbox(_mk_item())
        tick = Tick.from_raw("BTCUSD", "47000.00", "47010.00", T0 + MIN_MS, T0 + MIN_MS, 1)
        calls = []

        async def send_timeout(txt):
            calls.append(txt)
            raise TimeoutError("timed out after the request may have been delivered")
        res = await _dispatch(db, LIVE_DISPATCH_CFG, send_timeout, tick)
        assert len(calls) == 1, calls                    # exactly one attempt, never 2-3
        assert res[0]["state"] == "AMBIGUOUS_MANUAL_CHECK", res
        row = db.get_outbox("OBX:T-1:v1:CONF:1")
        assert row["state"] == "AMBIGUOUS_MANUAL_CHECK" and row["attempts"] == 1, row
        # Restart: the ambiguous row is not in the PENDING drain set -> zero retries.
        res2 = await _dispatch(db, LIVE_DISPATCH_CFG, send_timeout, tick)
        assert len(calls) == 1 and res2 == [], (calls, res2)
        db.close()
    asyncio.run(scenario())


def check_late_entry_missed_never_late_enter_now():
    """Late confirmation at dispatch -> STALE_OUT_OF_RANGE abort (MISSED ENTRY / DO NOT CHASE
    semantics), never a late ENTER NOW."""
    async def scenario():
        db, _ = _db_with_setup(LIVE_DISPATCH_CFG)
        assert db.enqueue_outbox(_mk_item())             # valid range [46000, 48000]
        aborts = []

        async def send_ok(txt):
            raise AssertionError("a late ENTER NOW must never be sent")
        # Price has left the valid entry range before dispatch -> abort.
        tick = Tick.from_raw("BTCUSD", "45000.00", "45010.00", T0 + MIN_MS, T0 + MIN_MS, 1)
        res = await _dispatch(db, LIVE_DISPATCH_CFG, send_ok, tick,
                              on_abort_fn=lambda item, reason, now: aborts.append(reason))
        assert res[0]["state"] == "FAILED_EXPIRED" and "STALE_OUT_OF_RANGE" in res[0]["reason"], res
        assert aborts and "STALE_OUT_OF_RANGE" in aborts[0], aborts
        db.close()
    asyncio.run(scenario())


# --------------------------------------------------------------------------------------
# Engine level: duplicate suppression, reevaluation, re-arm -> MISSED_ENTRY
# --------------------------------------------------------------------------------------
def check_duplicate_event_single_enqueue_reevaluation():
    """The same setup event evaluated again (re-evaluation) never creates a second outbox
    signal — one setup event produces at most one authoritative ENTER NOW."""
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, tu.PAPER_CFG)
    pipe.register_contract(tu.scenario_a_short(), tu.BTC_SPEC, T0)
    bars = tu.synth_btc_short_bars()
    t1 = Tick.from_raw("BTCUSD", "47062.41", "47072.41", T0 + 15 * MIN_MS, T0 + 15 * MIN_MS, 1)
    r1 = pipe.evaluate(SID, 1, tick=t1, raw_bars_by_tf=bars, connected=True,
                       now_ms=T0 + 15 * MIN_MS, news_events=[], spread_baseline=10.0)
    r2 = pipe.evaluate(SID, 1, tick=t1, raw_bars_by_tf=bars, connected=True,
                       now_ms=T0 + 15 * MIN_MS + 1000, news_events=[], spread_baseline=10.0)
    assert r1.should_enqueue_outbox is True and r2.should_enqueue_outbox is False, (r1, r2)
    assert len(db.list_outbox()) == 1
    db.close()


def check_rearm_immediate_only_marks_missed_entry():
    """An aborted dispatch on an immediate-entry-only contract re-arms to an explicit
    MISSED_ENTRY (DO NOT CHASE) and never re-enqueues a late ENTER NOW."""
    db, pipe = _db_with_setup(LIVE_DISPATCH_CFG)  # retracement_required=False -> immediate-only
    out = pipe.rearm_after_aborted_dispatch(SID, 1, "STALE_OUT_OF_RANGE", T0 + 16 * MIN_MS)
    assert out["action"] == "MARKED_MISSED_ENTRY", out
    row = db.get_setup(SID, 1)
    assert row["engine_status"] == "MISSED_ENTRY" and row["execution_valid"] == 0, row
    # Never a late ENTER NOW: the only outbox item may be the informational MISSED ENTRY
    # notification (Task 21), never an ENTER NOW candidate.
    pend = db.list_outbox(states=("PENDING", "OUTBOX_PENDING"))
    assert all(i["outbox_id"].startswith("NOTIF:MISSED_ENTRY:") for i in pend), pend
    assert any(i["outbox_id"].startswith("NOTIF:MISSED_ENTRY:") for i in pend), pend  # notified once
    db.close()
    # A retracement-capable contract instead re-arms and stays silent until the retest.
    db2 = ZFDatabase(":memory:")
    pipe2 = UnifiedV6Pipeline(db2, LIVE_DISPATCH_CFG)
    pipe2.register_contract(tu.scenario_a_short(retracement_required=True), tu.BTC_SPEC, T0)
    out2 = pipe2.rearm_after_aborted_dispatch(SID, 1, "STALE_OUT_OF_RANGE", T0 + 17 * MIN_MS)
    assert out2["action"] == "REARMED_CONFIRMED_AWAITING_ENTRY", out2
    assert db2.list_outbox(states=("PENDING", "OUTBOX_PENDING")) == []
    db2.close()


# --------------------------------------------------------------------------------------
# Transport: telegram_once is single-attempt/no-swallow; legacy telegram behavior unchanged
# --------------------------------------------------------------------------------------
def _patched_urlopen(behavior, counter):
    def fake(req, timeout=None):
        counter.append(req)
        return behavior(req)
    return fake


def check_telegram_once_single_attempt_raises_on_ambiguity():
    """telegram_once makes exactly ONE attempt and propagates transport errors so the
    dispatcher can mark AMBIGUOUS_MANUAL_CHECK — no blind duplicate retries."""
    counter = []
    orig = urllib.request.urlopen
    urllib.request.urlopen = _patched_urlopen(lambda req: (_ for _ in ()).throw(TimeoutError("read timed out")), counter)
    try:
        try:
            asyncio.run(main.telegram_once("ENTER NOW test"))
            raise AssertionError("telegram_once must propagate the ambiguous transport failure")
        except TimeoutError:
            pass
        assert len(counter) == 1, f"expected 1 attempt, got {len(counter)}"
    finally:
        urllib.request.urlopen = orig
    # Missing credentials -> definite non-delivery -> False (dispatcher marks manual check).
    saved = os.environ.get("TELEGRAM_BOT_TOKEN")
    os.environ.pop("TELEGRAM_BOT_TOKEN", None)
    try:
        assert asyncio.run(main.telegram_once("ENTER NOW test")) is False
    finally:
        if saved is not None:
            os.environ["TELEGRAM_BOT_TOKEN"] = saved
    # Success path ACKs with exactly one attempt.
    counter.clear()
    urllib.request.urlopen = _patched_urlopen(lambda req: type("Resp", (), {"close": lambda self: None})(), counter)
    try:
        assert asyncio.run(main.telegram_once("ENTER NOW test")) is True
        assert len(counter) == 1, counter
    finally:
        urllib.request.urlopen = orig


def check_legacy_telegram_retry_unchanged():
    """_telegram_send keeps its 3-attempt legacy behavior for all other senders (unchanged)."""
    counter = []
    orig_u, orig_s = urllib.request.urlopen, asyncio.sleep
    urllib.request.urlopen = _patched_urlopen(lambda req: (_ for _ in ()).throw(OSError("net down")), counter)

    async def _no_sleep(_):
        return None
    asyncio.sleep = _no_sleep
    try:
        assert asyncio.run(main.telegram("legacy text")) is False
        assert len(counter) == 3, f"legacy retry behavior changed: {len(counter)} attempts"
    finally:
        urllib.request.urlopen, asyncio.sleep = orig_u, orig_s


def check_dispatch_wired_to_no_retry_transport():
    """The unified outbox dispatch must use the single-attempt transport."""
    src = inspect.getsource(main._zf_dispatch_outbox)
    assert "send_fn=telegram_once" in src, "dispatch must send via telegram_once"
    assert "send_fn=telegram," not in src, "dispatch must not use the blind-retry transport"


if __name__ == "__main__":
    print(f"=== single-authority tests — python {sys.version.split()[0]} ===")
    for fn in (
        check_unified_shadow_correlated_legacy_zero_enter_now,
        check_unified_live_correlated_legacy_zero_enter_now,
        check_unified_live_non_correlated_legacy_unchanged,
        check_correlated_legacy_all_notifications_suppressed,
        check_settings_wires_single_authority_flag,
        check_unified_shadow_paper_sends_no_live_enter_now,
        check_one_event_one_send_and_restart_never_resends,
        check_ambiguous_delivery_manual_check_no_blind_retry,
        check_late_entry_missed_never_late_enter_now,
        check_duplicate_event_single_enqueue_reevaluation,
        check_rearm_immediate_only_marks_missed_entry,
        check_telegram_once_single_attempt_raises_on_ambiguity,
        check_legacy_telegram_retry_unchanged,
        check_dispatch_wired_to_no_retry_transport,
    ):
        fn()
        print(f"PASS {fn.__name__}")
    print("ALL SINGLE-AUTHORITY TESTS PASSED")
