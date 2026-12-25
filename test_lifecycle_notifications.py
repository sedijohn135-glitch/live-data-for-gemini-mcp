"""Unified-owned lifecycle notification tests (Task 21: notification-authority cutover).

Unified v6.1 is the sole user-facing Telegram authority for the complete lifecycle of every
structured Gemini v6.1 contract. Required behaviors (a)-(o):

(a)  SETUP REGISTERED — WATCHING acknowledgement exactly once (durable, no resend).
(b)  ZONE TOUCHED — WAIT FOR CONFIRMATION exactly once per setup+version; no ENTER NOW.
(c)  TECHNICALLY CONFIRMED — WAIT FOR VALID ENTRY once, concise existing blocker only.
(d)  Confirmation + valid entry in the same evaluation (authorized fake-live): ONLY the
     ENTER NOW ticket is delivered, carrying "Authority: Unified v6.1".
(e)  ENTER NOW suppressed in UNIFIED_SHADOW/paper (truthful persisted evidence) and NEVER
     replaced by a legacy ENTER NOW.
(f)  Genuine late confirmation -> MISSED ENTRY — DO NOT CHASE exactly once (with reason).
(g)  No false MISSED ENTRY notification from pre-confirmation price movement.
(h)  Terminal INVALIDATED / EXPIRED — DO NOT ENTER once per transition, no dup after restart.
(i)  Missing data stays fail-closed: zero notifications, never invalidation, no per-tick spam.
(j)  A correlated legacy record still evaluates/persists but can never send — not even a
     message pending across a restart (central send boundary).
(k)  Non-correlated legacy records keep their exact existing behavior.
(l)  Coalescing priority per evaluation: ENTER NOW > MISSED > INVALIDATED/EXPIRED
     > TECHNICALLY CONFIRMED > ZONE TOUCHED.
(m)  Ambiguous notification delivery -> AMBIGUOUS_MANUAL_CHECK, never a blind retry.
(n)  Read-only views / restart never duplicate or generate notifications.
(o)  No historical/backfilled lifecycle messages at deploy: only genuinely observed
     post-deploy transitions or newly registered contracts may notify.
(p)  NEEDS NEW ANALYSIS is sent once on a genuine NEEDS_REANALYSIS transition, includes
     the available reason, creates no entry evidence, and never spams steady states.

ALL market events are DETERMINISTIC SYNTHETIC streams. Zero live broker calls, zero
production Telegram delivery, zero order execution code.

Run: python test_lifecycle_notifications.py   (records interpreter; CI runs it on 3.13)
"""
import asyncio
import json
import os
import sys
from dataclasses import replace

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
os.environ.setdefault("TELEGRAM_CHAT_ID", "1")

import confirmation                              # noqa: E402
import old                                       # noqa: E402
import test_unified_v6 as tu                     # noqa: E402  (shared synthetic harness)
from confirmation import config as cconfig      # noqa: E402
from confirmation import state as cstate        # noqa: E402
from confirmation.agents import final as cfinal  # noqa: E402
from zf_v6 import lifecycle_notify as ln        # noqa: E402
from zf_v6.config import ZFConfig               # noqa: E402
from zf_v6.db import ZFDatabase                 # noqa: E402
from zf_v6.market_feed import Tick              # noqa: E402
from zf_v6.outbox import OutboxDispatcher, is_informational  # noqa: E402
from zf_v6.registration_ack import maybe_enqueue_registration_ack  # noqa: E402
from zf_v6.unified_authority import UnifiedV6Pipeline  # noqa: E402

T0 = tu.T0
MIN_MS = tu.MIN_MS
SID = "BTC-SCEN-A-SHORT"

# Live-approved conflict resolutions (production-approved payload; paper profile is IGNORED in live).
LIVE_RES = {"C01_MIN_RR": "DUAL_TP1_2_DOL_3", "C02_SINGLE_VS_MULTI_MODEL": "STRICT_SINGLE_PRIMARY_MODEL",
            "C03_MSS_TIMEFRAME_OP": "M1_OR_M5", "C04_INVALIDATION_TIMEFRAME_OP": "ANY_OF_LISTED_TFS",
            "C05_DISPLACEMENT_DEFINITION": "CONTRACT_EXPLICIT_PARAMS",
            "C06_MSS_SWING_DEFINITION": "CONTRACT_EXPLICIT_SWING_RULE",
            "C07_FVG_BOUNDARY_BODY_VS_WICK": "WICK_BOUNDARY",
            "C08_SHADOW_DELTA_TIMEFRAME": "CONTRACT_EXPLICIT_SHADOW_DELTA",
            "C09_CONVICTION_B_HTF_ALIGNMENT": "REQUIRE_HTF_ALIGNMENT_FOR_B",
            "C10_TRAP_SCORE_FORMULA": "DEACTIVATE_NUMERIC_TRAP_SCORE_GATE",
            "C11_SL_BEYOND_PDA_VS_SWEEP": "BEYOND_TRAP_SWEEP_EXTREME_PLUS_SPREAD",
            "C12_KILL_ZONE_WINDOWS": "EXPLICIT_CONTRACT_ALLOWED_KILL_ZONES",
            "C13_XAUUSD_PIP_SIZE": "BROKER_PIP_POSITION",
            "C14_MODULE_03_VS_05_ORDER": "NON_CIRCULAR_SHIFT_COMPLETES_COLLECTION_THEN_VALIDATES_DELIVERY"}

LIVE_AUTH_CFG = ZFConfig(mode="live", live_enter_now_enabled=True,
                         require_news_calendar=True, require_spread_baseline=False)


def _register(cfg=None, contract=None):
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, cfg or tu.PAPER_CFG)
    c = contract or tu.scenario_a_short()
    got = pipe.register_contract(c, tu.BTC_SPEC, tu.contract_created_ms(c))
    return db, pipe, (got if isinstance(got, dict) else c)


def _eval(pipe, bars, bid, ask, now_ms, *, connected=True, news_events=(), persist=True):
    tick = Tick.from_raw("BTCUSD", bid, ask, now_ms, now_ms, 1)
    return pipe.evaluate(SID, 1, tick=tick, raw_bars_by_tf=bars, connected=connected,
                         now_ms=now_ms, news_events=(None if news_events is None else list(news_events)),
                         spread_baseline=10.0, persist=persist)


def _notifs(db, kind=None):
    items = [i for i in db.list_outbox() if i["outbox_id"].startswith("NOTIF:")]
    if kind is None:
        return items
    return [i for i in items if i["outbox_id"].startswith(f"NOTIF:{kind}:")]


def _enter_items(db):
    return [i for i in db.list_outbox() if i["outbox_id"].startswith("OBX:")]


# --------------------------------------------------------------------------------------
# (a) SETUP REGISTERED — WATCHING acknowledgement exactly once
# --------------------------------------------------------------------------------------
def check_a_watching_ack_once():
    async def scenario():
        db, _pipe, contract = _register()
        now = T0 + 1000
        assert maybe_enqueue_registration_ack(db, contract, now, mode="paper") is True
        assert maybe_enqueue_registration_ack(db, contract, now + 1, mode="paper") is False  # idempotent
        items = [i for i in db.list_outbox() if i["outbox_id"].startswith("REG:")]
        assert len(items) == 1 and "SETUP REGISTERED — WATCHING" in items[0]["telegram_text"], items
        assert is_informational(items[0])
        sent = []

        async def send_ok(txt):
            sent.append(txt)
            return True
        disp = OutboxDispatcher(db, tu.PAPER_CFG)
        res = await disp.dispatch_registration_acks(send_fn=send_ok, now_ms_fn=lambda: now + 2000)
        assert len(sent) == 1 and res[0]["state"] == "SENT", (sent, res)
        res2 = await disp.dispatch_registration_acks(send_fn=send_ok, now_ms_fn=lambda: now + 3000)
        assert len(sent) == 1 and res2 == [], (sent, res2)  # never resent
        # The ENTER NOW dispatcher never touches informational items.
        res3 = await disp.dispatch_pending(send_fn=send_ok, latest_tick_fn=lambda s: None,
                                            safety_ok_fn=lambda s, sym, v: (True, "ok"),
                                            now_ms_fn=lambda: now + 4000)
        assert res3 == [] and len(sent) == 1
        assert db.get_outbox(items[0]["outbox_id"])["state"] == "SENT"
        db.close()
    asyncio.run(scenario())


# --------------------------------------------------------------------------------------
# (b) ZONE TOUCHED — WAIT FOR CONFIRMATION once; no ENTER NOW; no duplicate
# --------------------------------------------------------------------------------------
def check_b_zone_touch_wait_once_no_enter_now_no_dup():
    db, pipe, _c = _register()
    bars = tu.synth_btc_short_bars(stage="TOUCH_ONLY")   # closed M5 bars genuinely overlap the zone
    out1 = _eval(pipe, bars, "46500.00", "46501.00", T0 + 12 * MIN_MS)
    assert out1.engine_status == "WATCHING" and out1.confirmation_complete is False, out1.engine_status
    zn = _notifs(db, "ZONE_TOUCHED")
    assert len(zn) == 1, _notifs(db)
    text = zn[0]["telegram_text"]
    assert "ZONE TOUCHED" in text and "WAIT FOR CONFIRMATION" in text, text
    assert "No entry is authorized yet." in text and "46947.24–47174.93" in text, text
    assert "ENTER NOW" not in text, text
    assert _enter_items(db) == []                        # zone touch never authorizes entry
    out2 = _eval(pipe, bars, "46500.00", "46501.00", T0 + 13 * MIN_MS)   # same state re-evaluated
    assert out2.engine_status == "WATCHING"
    assert len(_notifs(db, "ZONE_TOUCHED")) == 1 and len(_notifs(db)) == 1, _notifs(db)  # no dup/spam
    db.close()


# --------------------------------------------------------------------------------------
# (c) TECHNICALLY CONFIRMED — WAIT FOR VALID ENTRY once, concise existing blocker only
# --------------------------------------------------------------------------------------
def check_c_technically_confirmed_once():
    db, pipe, _c = _register(contract=tu.scenario_a_short(max_spread="0.50"))  # wide spread blocks entry
    bars = tu.synth_btc_short_bars()
    out1 = _eval(pipe, bars, "47020.00", "47060.00", T0 + 15 * MIN_MS)
    assert out1.engine_status == "CONFIRMED_AWAITING_ENTRY", out1.engine_status
    assert out1.confirmation_complete is True and out1.technical_confirmation_ts_ms is not None
    tc = _notifs(db, "TECHNICALLY_CONFIRMED")
    assert len(tc) == 1, _notifs(db)
    text = tc[0]["telegram_text"]
    assert "TECHNICALLY CONFIRMED" in text and "WAIT FOR VALID ENTRY" in text, text
    assert "Do not enter yet." in text and "Entry blocker:" in text, text
    assert len(text) < 400, text                        # concise — no gate-matrix dump
    assert _notifs(db, "ZONE_TOUCHED") == []           # coalesced: confirmation outranks zone touch
    assert _enter_items(db) == []                      # not executable (spread blocker) -> no ticket
    out2 = _eval(pipe, bars, "47020.00", "47060.00", T0 + 16 * MIN_MS)         # same state re-evaluated
    assert out2.engine_status == "CONFIRMED_AWAITING_ENTRY"
    assert len(_notifs(db, "TECHNICALLY_CONFIRMED")) == 1 and len(_notifs(db)) == 1, _notifs(db)
    db.close()


# --------------------------------------------------------------------------------------
# (d) Confirmation + valid entry together -> ONLY ENTER NOW in authorized fake-live
# --------------------------------------------------------------------------------------
def check_d_confirm_plus_entry_together_only_enter_now_fake_live():
    async def scenario():
        db, pipe, _c = _register(cfg=LIVE_AUTH_CFG,
                                 contract=tu.scenario_a_short(conflict_resolutions=LIVE_RES))
        bars = tu.synth_btc_short_bars()
        now = T0 + 15 * MIN_MS
        out = _eval(pipe, bars, "47062.41", "47072.41", now)
        assert out.final_decision == "ENTER NOW" and out.engine_status == "EXECUTABLE_ALERTED", out
        assert _notifs(db) == [], _notifs(db)          # coalesced into the ENTER NOW event ONLY
        obx = _enter_items(db)
        assert len(obx) == 1 and obx[0]["state"] == "PENDING", obx
        assert "REAL CONFIRMATION — ENTER NOW" in obx[0]["telegram_text"]
        assert "Authority: Unified v6.1" in obx[0]["telegram_text"], obx[0]["telegram_text"]
        sent = []

        async def send_ok(txt):
            sent.append(txt)
            return True
        disp = OutboxDispatcher(db, LIVE_AUTH_CFG)
        tick = Tick.from_raw("BTCUSD", "47062.41", "47072.41", now, now, 1)
        res = await disp.dispatch_pending(send_fn=send_ok, latest_tick_fn=lambda s: tick,
                                          safety_ok_fn=lambda s, sym, v: (True, "ok"),
                                          now_ms_fn=lambda: now + 500)
        assert len(sent) == 1 and res[0]["state"] == "SENT" and res[0]["sent"] is True, (sent, res)
        assert "Authority: Unified v6.1" in sent[0]
        res2 = await disp.dispatch_pending(send_fn=send_ok, latest_tick_fn=lambda s: tick,
                                           safety_ok_fn=lambda s, sym, v: (True, "ok"),
                                           now_ms_fn=lambda: now + 1000)
        assert len(sent) == 1 and res2 == [], (sent, res2)  # no duplicate, no follow-up messages
        assert _notifs(db) == []
        db.close()
    asyncio.run(scenario())


# --------------------------------------------------------------------------------------
# (e) ENTER NOW suppressed in SHADOW/paper; never replaced by a legacy ENTER NOW
# --------------------------------------------------------------------------------------
def _legacy_enter_now(box, correlated=True):
    now = T0 + 15 * MIN_MS
    st = {"setupId": "LN:H1", "pair": "XAUUSD", "symbol": "XAUUSD", "direction": "BUY"}
    if correlated:
        st["shadowCorrelationId"] = "LN-H1:v1"
    rec = {"id": "LN:H1", "setup": st, "state": "AGENTS_ANALYZING", "created": now, "updated": now,
           "touch": {"t": now - MIN_MS, "px": 2002.0}, "decision": None, "score": None,
           "confidence": None, "gateSince": None, "gateBar": None, "gateLast": None,
           "enterSent": False, "lastKey": None, "pending": None, "lastSent": 0, "sent": 0, "history": []}
    if correlated:
        rec["shadowCorrelationId"] = "LN-H1:v1"
    fin = {"agentName": cfinal.SPEC.name, "finalDecision": "ENTER NOW", "finalScore": 80,
           "finalConfidence": 80, "gatesPassed": True, "mainReasons": ["cutover test"], "board": {},
           "failedGates": [], "failedKeys": [], "shouldNotifyTelegram": False}
    ev = {"final": fin,
          "reports": {"zoneTouch": {"touched": True, "agentName": "ZoneTouchAgent",
                                    "touchTime": now - MIN_MS, "touchPrice": 2002.0},
                      "invalidation": {"invalidated": False}},
          "message": "🟢 REAL CONFIRMATION — ENTER NOW · Setup ID: LN:H1",
          "holdReset": False, "latestClosedM1": now - MIN_MS}
    out = cstate.apply(box, rec, ev, now, cconfig.Config(enabled=True, mode="live",
                                                         unified_single_authority=False))  # UNIFIED_SHADOW
    return rec, fin, out


def check_e_enter_now_suppressed_shadow_paper_never_replaced_by_legacy():
    async def scenario():
        db, pipe, _c = _register()                   # UNIFIED paper/shadow config
        bars = tu.synth_btc_short_bars()
        out = _eval(pipe, bars, "47062.41", "47072.41", T0 + 15 * MIN_MS)
        assert out.final_decision == "ENTER NOW" and out.should_enqueue_outbox is True
        obx = _enter_items(db)
        assert len(obx) == 1 and obx[0]["state"] == "SUPPRESSED_PAPER", obx  # truthful suppression evidence
        assert "Authority: Unified v6.1" in obx[0]["telegram_text"]           # full ticket persisted
        sent = []

        async def send_ok(txt):
            sent.append(txt)
            return True
        tick = Tick.from_raw("BTCUSD", "47062.41", "47072.41", T0 + 15 * MIN_MS, T0 + 15 * MIN_MS, 1)
        res = await OutboxDispatcher(db, tu.PAPER_CFG).dispatch_pending(
            send_fn=send_ok, latest_tick_fn=lambda s: tick,
            safety_ok_fn=lambda s, sym, v: (True, "ok"), now_ms_fn=lambda: T0 + 16 * MIN_MS)
        assert sent == [] and (res == [] or all(r["state"] == "SUPPRESSED_PAPER" for r in res)), (sent, res)
        assert _notifs(db) == []                     # suppression is not replaced by a notification
        db.close()
    asyncio.run(scenario())
    # ... and the legacy correlated pipeline never replaces it with a legacy ENTER NOW.
    box = cstate.ensure_state({})
    box["unifiedCorrelationIds"] = ["LN-H1:v1"]
    rec, fin, _ = _legacy_enter_now(box, correlated=True)
    assert box["outbox"] == [], box["outbox"]      # ZERO legacy ENTER NOW in UNIFIED_SHADOW too
    assert rec["state"] == "CONFIRMED_ENTRY" and not rec["enterSent"] and not fin["shouldNotifyTelegram"]


# --------------------------------------------------------------------------------------
# (f) Genuine late confirmation -> MISSED ENTRY — DO NOT CHASE once, with reason
# --------------------------------------------------------------------------------------
def check_f_genuine_late_confirmation_missed_once():
    db, pipe, _c = _register(contract=tu.scenario_a_short(max_spread="0.50"))
    bars = tu.synth_btc_short_bars()
    out1 = _eval(pipe, bars, "47020.00", "47060.00", T0 + 15 * MIN_MS)
    assert out1.engine_status == "CONFIRMED_AWAITING_ENTRY"
    out2 = _eval(pipe, bars, "46700.00", "46701.00", T0 + 16 * MIN_MS)   # ran beyond max_chase_price
    assert out2.engine_status == "MISSED_ENTRY", out2.engine_status
    me = _notifs(db, "MISSED_ENTRY")
    assert len(me) == 1, _notifs(db)
    text = me[0]["telegram_text"]
    assert "MISSED ENTRY" in text and "DO NOT CHASE" in text and "never chase" in text, text
    out3 = _eval(pipe, bars, "46700.00", "46701.00", T0 + 17 * MIN_MS)   # terminal replay
    assert out3.engine_status == "MISSED_ENTRY"
    assert len(_notifs(db, "MISSED_ENTRY")) == 1, _notifs(db)
    assert _enter_items(db) == []                                        # never a late ENTER NOW
    db.close()


# --------------------------------------------------------------------------------------
# (g) No false MISSED ENTRY notification from pre-confirmation price movement
# --------------------------------------------------------------------------------------
def check_g_no_false_missed_entry_notification():
    db, pipe, _c = _register()
    bars = tu.synth_btc_short_bars(stage="TOUCH_ONLY")
    out = _eval(pipe, bars, "46000.00", "46001.00", T0 + 12 * MIN_MS)    # beyond entry BEFORE confirmation
    assert out.engine_status == "WATCHING", out.engine_status
    assert _notifs(db, "MISSED_ENTRY") == [], _notifs(db)
    assert _enter_items(db) == []
    db.close()


# --------------------------------------------------------------------------------------
# (h) Terminal INVALIDATED / EXPIRED once per transition, no dup after restart
# --------------------------------------------------------------------------------------
def check_h_terminal_once_no_dup_after_restart():
    # INVALIDATED (genuine available-and-opposed M5 close beyond the invalidation level).
    db, pipe, _c = _register()
    bars = tu.synth_btc_short_bars(m5_real_inv=True)
    out = _eval(pipe, bars, "47000.00", "47001.00", T0 + 15 * MIN_MS)
    assert out.engine_status == "INVALIDATED", out.engine_status
    inv = _notifs(db, "INVALIDATED")
    assert len(inv) == 1, _notifs(db)
    text = inv[0]["telegram_text"]
    row = db.get_setup(SID, 1)
    assert "SETUP INVALIDATED" in text and "DO NOT ENTER." in text, text
    assert "Reason: " in text and (row["invalidation_reason"] or "") in text, (text, row["invalidation_reason"])
    _eval(pipe, bars, "47000.00", "47001.00", T0 + 16 * MIN_MS)          # terminal replay: no dup
    assert len(_notifs(db, "INVALIDATED")) == 1
    pipe2 = UnifiedV6Pipeline(db, tu.PAPER_CFG)                          # restart, same db
    _eval(pipe2, bars, "47000.00", "47001.00", T0 + 17 * MIN_MS)
    assert len(_notifs(db, "INVALIDATED")) == 1, _notifs(db)
    db.close()
    # EXPIRED (registered validity window genuinely elapsed).
    c2 = tu.scenario_a_short(valid_until="2026-12-16T08:05:00-05:00")
    db2, pipe_b, _c2 = _register(contract=c2)
    out2 = _eval(pipe_b, tu.synth_btc_short_bars(stage="TOUCH_ONLY"), "46500.00", "46501.00", T0 + 15 * MIN_MS)
    assert out2.engine_status == "EXPIRED", out2.engine_status
    ex = _notifs(db2, "EXPIRED")
    assert len(ex) == 1, _notifs(db2)
    text2 = ex[0]["telegram_text"]
    assert "EXPIRED" in text2 and "DO NOT ENTER." in text2, text2
    _eval(pipe_b, tu.synth_btc_short_bars(stage="TOUCH_ONLY"), "46500.00", "46501.00", T0 + 16 * MIN_MS)
    assert len(_notifs(db2, "EXPIRED")) == 1, _notifs(db2)
    db2.close()


# --------------------------------------------------------------------------------------
# (i) Missing data fail-closed: zero notifications, never invalidation, no per-tick spam
# --------------------------------------------------------------------------------------
def check_i_missing_data_fail_closed():
    db, pipe, _c = _register()                        # require_news_calendar=True
    for i in range(4):                                # repeated ticks with missing feed/bars/news
        out = _eval(pipe, {}, "47000.00", "47001.00", T0 + (12 + i) * MIN_MS,
                    connected=False, news_events=None)
        assert out.final_decision == "WAIT", out.final_decision
        assert out.engine_status not in ("INVALIDATED", "MISSED_ENTRY", "EXPIRED"), out.engine_status
        assert _notifs(db) == [], _notifs(db)         # no notifications, no per-tick spam
        assert _enter_items(db) == []
    row = db.get_setup(SID, 1)
    assert not row["permanent_invalidation"] and row["engine_status"] != "INVALIDATED", row
    db.close()


# --------------------------------------------------------------------------------------
# (j) Correlated legacy evaluates/persists but can never send (incl. pending across restart)
# --------------------------------------------------------------------------------------
def check_j_correlated_legacy_evaluates_but_cannot_send():
    now = T0 + 15 * MIN_MS
    box = cstate.ensure_state({})
    box["unifiedCorrelationIds"] = ["LN-H1:v1"]
    rec, fin, _ = _legacy_enter_now(box, correlated=True)
    assert rec["state"] == "CONFIRMED_ENTRY" and rec["decision"] == "ENTER NOW", rec   # evaluation unchanged
    assert rec["why"] is not None and len(rec["history"]) >= 1, rec                  # Supervisor + state kept
    assert fin["shouldNotifyTelegram"] is False and box["outbox"] == [], (fin, box["outbox"])
    # Follow-up messages stay internal too.
    confirmation.act(box, rec, [("send", "👁 trade health text")], now,
                     cconfig.Config(enabled=True, mode="live", unified_single_authority=False))
    assert box["outbox"] == []
    # The legacy follow notice ("MULTI-AGENT CONFIRMATION") is a defect after cutover - never queued.
    box2 = cstate.ensure_state({})
    box2["records"]["LN:H1"] = _mk_unannounced_correlated_rec(now)
    assert confirmation.announce(box2, now, cconfig.Config(enabled=True, mode="live")) is False
    assert box2["outbox"] == []
    # Central send boundary: a correlated message ALREADY PENDING (e.g. queued before a
    # restart) is dropped unsent; a non-correlated pending message still delivers.
    box3 = {"outbox": [[now, "🟢 OLD PENDING — Setup ID: LN-H1:v1:SC\nENTER NOW (pre-cutover queue)"],
                       [now, "🟡 unrelated legacy message — Setup ID: OTHER-1:SC"]],
            "unifiedCorrelationIds": ["LN-H1:v1"]}
    sent = []

    async def send_fn(txt):
        sent.append(txt)
        return True
    asyncio.run(old.flush(box3, now + MIN_MS, send_fn, lambda: None))
    assert sent == ["🟡 unrelated legacy message — Setup ID: OTHER-1:SC"], sent
    assert box3["outbox"] == [] and box3["suppressedCorrelated"] == 1, box3
    # ":v1" as a whole id must never match ":v10" (no false suppression of other setups).
    box4 = {"outbox": [[now, "🟢 other setup — Setup ID: LN:H1:v10:SC"]], "unifiedCorrelationIds": ["LN-H1:v1"]}
    sent.clear()
    asyncio.run(old.flush(box4, now + MIN_MS, send_fn, lambda: None))
    assert sent == ["🟢 other setup — Setup ID: LN:H1:v10:SC"], sent


def _mk_unannounced_correlated_rec(now):
    st = {"setupId": "LN-H1:v1", "pair": "XAUUSD", "symbol": "XAUUSD", "direction": "BUY",
          "source": "V6", "digits": 2, "timestamp": now, "shadowCorrelationId": "LN-H1:v1",
          "zoneLow": 2000.0, "zoneHigh": 2002.0, "stopLoss": 1995.0, "takeProfits": [2010.0, 2020.0, 2030.0]}
    return {"id": "LN-H1:v1:SC", "setup": st, "shadowCorrelationId": "LN-H1:v1",
            "state": "WAITING_FOR_ZONE_TOUCH", "created": now, "updated": now, "announced": False,
            "touch": None, "decision": None, "score": None, "confidence": None, "gateSince": None,
            "gateBar": None, "gateLast": None, "enterSent": False, "lastKey": None, "pending": None,
            "lastSent": 0, "sent": 0, "history": []}


# --------------------------------------------------------------------------------------
# (k) Non-correlated legacy records keep their exact existing behavior
# --------------------------------------------------------------------------------------
def check_k_non_correlated_legacy_unchanged():
    now = T0 + 15 * MIN_MS
    box = cstate.ensure_state({})
    rec, fin, _ = _legacy_enter_now(box, correlated=False)
    assert len(box["outbox"]) == 1 and "REAL CONFIRMATION — ENTER NOW" in box["outbox"][0][1], box["outbox"]
    assert rec["enterSent"] is True and fin["shouldNotifyTelegram"] is True, (rec, fin)
    sent = []

    async def send_fn(txt):
        sent.append(txt)
        return True
    asyncio.run(old.flush(box, now + MIN_MS, send_fn, lambda: None))
    assert len(sent) == 1 and box["outbox"] == [], (sent, box["outbox"])
    confirmation.act(box, rec, [("send", "👁 follow text")], now, cconfig.Config(enabled=True, mode="live"))
    assert len(box["outbox"]) == 1            # non-correlated follow-up messages still queue
    # A box WITHOUT the correlation set and a record WITHOUT a correlation id is unaffected.
    assert cstate.is_unified_correlated({}, rec) is False


# --------------------------------------------------------------------------------------
# (l) Coalescing priority per evaluation
# --------------------------------------------------------------------------------------
def check_l_coalescing_priority():
    sel = ln.select_lifecycle_notification
    base = dict(prev_engine_status="WATCHING", confirmation_complete=False,
                zone_touched_now=True, prev_zone_obs=False, new_contract=True)
    # ENTER NOW outranks everything (and is never a notification of this module).
    assert sel(enter_now=True, eng_status="MISSED_ENTRY", tech_conf_now_set=True, **base) is None
    # MISSED > INVALIDATED/EXPIRED > TECHNICALLY CONFIRMED > ZONE TOUCHED.
    assert sel(enter_now=False, eng_status="MISSED_ENTRY", tech_conf_now_set=True, **base) == ln.KIND_MISSED_ENTRY
    assert sel(enter_now=False, eng_status="INVALIDATED", tech_conf_now_set=True, **base) == ln.KIND_INVALIDATED
    assert sel(enter_now=False, eng_status="EXPIRED", tech_conf_now_set=True, **base) == ln.KIND_EXPIRED
    assert sel(enter_now=False, eng_status="NEEDS_REANALYSIS", tech_conf_now_set=True,
               **base) == ln.KIND_NEEDS_REANALYSIS
    assert sel(enter_now=False, eng_status="CONFIRMED_AWAITING_ENTRY", tech_conf_now_set=True,
               **base) == ln.KIND_TECHNICALLY_CONFIRMED
    assert sel(enter_now=False, eng_status="WATCHING", tech_conf_now_set=False, **base) == ln.KIND_ZONE_TOUCHED
    # No transition -> None (no spam on steady states).
    steady = dict(prev_engine_status="WATCHING", confirmation_complete=False,
                  zone_touched_now=True, prev_zone_obs=True, new_contract=True)
    assert sel(enter_now=False, eng_status="WATCHING", tech_conf_now_set=False, **steady) is None
    # A setup first-seen after deploy already in the zone is NOT backfilled (see (o)).
    old_seen = dict(prev_engine_status="WATCHING", confirmation_complete=False,
                    zone_touched_now=True, prev_zone_obs=None, new_contract=False)
    assert sel(enter_now=False, eng_status="WATCHING", tech_conf_now_set=False, **old_seen) is None
    # A persisted terminal state is not a new transition; unknown history is not backfilled.
    terminal_seen = dict(base, prev_engine_status="NEEDS_REANALYSIS", new_contract=False)
    assert sel(enter_now=False, eng_status="NEEDS_REANALYSIS", tech_conf_now_set=False,
               **terminal_seen) is None
    unknown_previous = dict(base, prev_engine_status=None, new_contract=False)
    assert sel(enter_now=False, eng_status="NEEDS_REANALYSIS", tech_conf_now_set=False,
               **unknown_previous) is None


# --------------------------------------------------------------------------------------
# (m) Ambiguous notification delivery -> AMBIGUOUS_MANUAL_CHECK, never a blind retry
# --------------------------------------------------------------------------------------
def check_m_ambiguous_delivery_no_blind_retry():
    async def scenario():
        db, _pipe, contract = _register()
        now = T0 + MIN_MS
        assert ln.maybe_enqueue_lifecycle_notification(db, contract, ln.KIND_ZONE_TOUCHED, now,
                                                       mode="paper") is True
        calls = []

        async def send_boom(txt):
            calls.append(txt)
            raise TimeoutError("timed out after the request may have been delivered")
        disp = OutboxDispatcher(db, tu.PAPER_CFG)
        res = await disp.dispatch_lifecycle_notifications(send_fn=send_boom, now_ms_fn=lambda: now + 1)
        assert len(calls) == 1 and res[0]["state"] == "AMBIGUOUS_MANUAL_CHECK", (calls, res)
        row = db.get_outbox(ln.notif_outbox_id(ln.KIND_ZONE_TOUCHED, SID, 1))
        assert row["state"] == "AMBIGUOUS_MANUAL_CHECK" and row["attempts"] == 1, row
        res2 = await disp.dispatch_lifecycle_notifications(send_fn=send_boom, now_ms_fn=lambda: now + 2)
        assert len(calls) == 1 and res2 == [], (calls, res2)  # no blind retry after restart/drain
        # Non-ACK is ambiguous too; a later distinct notification still delivers normally.
        assert ln.maybe_enqueue_lifecycle_notification(db, contract, ln.KIND_EXPIRED, now + 3,
                                                       mode="paper") is True
        non_calls = []

        async def send_false(txt):
            non_calls.append(txt)
            return False
        res3 = await disp.dispatch_lifecycle_notifications(send_fn=send_false, now_ms_fn=lambda: now + 4)
        assert len(non_calls) == 1 and res3[0]["state"] == "AMBIGUOUS_MANUAL_CHECK", res3
        assert ln.maybe_enqueue_lifecycle_notification(db, contract, ln.KIND_INVALIDATED, now + 5,
                                                       reason="opposed HTF", mode="paper") is True
        ok_calls = []

        async def send_ok(txt):
            ok_calls.append(txt)
            return True
        res4 = await disp.dispatch_lifecycle_notifications(send_fn=send_ok, now_ms_fn=lambda: now + 6)
        assert len(ok_calls) == 1 and res4[0]["state"] == "SENT", (ok_calls, res4)
        res5 = await disp.dispatch_lifecycle_notifications(send_fn=send_ok, now_ms_fn=lambda: now + 7)
        assert len(ok_calls) == 1 and res5 == [], (ok_calls, res5)  # SENT never resent
        db.close()
    asyncio.run(scenario())


# --------------------------------------------------------------------------------------
# (n) Read-only views and restarts never duplicate or generate notifications
# --------------------------------------------------------------------------------------
def check_n_no_dup_from_status_reads_and_restart():
    async def scenario():
        db, pipe, _c = _register()
        bars = tu.synth_btc_short_bars(stage="TOUCH_ONLY")
        _eval(pipe, bars, "46500.00", "46501.00", T0 + 12 * MIN_MS)
        assert len(_notifs(db)) == 1
        pipe.status_summary()                          # read-only view
        pipe2 = UnifiedV6Pipeline(db, tu.PAPER_CFG)   # restart, same db
        pipe2.status_summary()                        # read-only view after restart
        _eval(pipe2, bars, "46500.00", "46501.00", T0 + 12 * MIN_MS, persist=False)   # read-only eval
        _eval(pipe2, bars, "46500.00", "46501.00", T0 + 13 * MIN_MS, persist=False)
        assert len(_notifs(db)) == 1, _notifs(db)     # zero new notifications from reads/restart
        sent = []

        async def send_ok(txt):
            sent.append(txt)
            return True
        disp = OutboxDispatcher(db, tu.PAPER_CFG)
        res = await disp.dispatch_lifecycle_notifications(send_fn=send_ok, now_ms_fn=lambda: T0 + 14 * MIN_MS)
        assert len(sent) == 1 and res[0]["state"] == "SENT", (sent, res)
        disp2 = OutboxDispatcher(db, tu.PAPER_CFG)    # restart the dispatcher
        res2 = await disp2.dispatch_lifecycle_notifications(send_fn=send_ok, now_ms_fn=lambda: T0 + 15 * MIN_MS)
        assert len(sent) == 1 and res2 == [], (sent, res2)
        db.close()
    asyncio.run(scenario())


# --------------------------------------------------------------------------------------
# (o) No historical/backfilled lifecycle messages at deploy
# --------------------------------------------------------------------------------------
def check_o_no_backfill_at_deploy():
    # A contract registered BEFORE the cutover code (no new-contract marker, no observed
    # zone flag): price is already inside the zone at deploy time -> ZERO notifications.
    db, pipe, _c = _register()
    bars = tu.synth_btc_short_bars(stage="TOUCH_ONLY")
    row = db.get_setup(SID, 1)
    st = json.loads(row["state_json"])
    st.pop("lifecycle_notify_new_contract", None)
    st.pop("zone_touch_last_observed", None)
    row["state_json"] = json.dumps(st, ensure_ascii=False, sort_keys=True)
    db.upsert_setup(row)
    out = _eval(pipe, bars, "46500.00", "46501.00", T0 + 12 * MIN_MS)
    assert out.engine_status == "WATCHING"
    assert _notifs(db) == [], _notifs(db)             # current state is never replayed as history
    st2 = json.loads(db.get_setup(SID, 1)["state_json"])
    assert st2.get("zone_touch_last_observed") is True   # but the fact IS observed going forward
    db.close()
    # A setup already CONFIRMED_AWAITING_ENTRY before deploy (confirmation identity already
    # persisted): re-evaluation -> ZERO TECHNICALLY CONFIRMED backfill.
    db2, pipe2, _c2 = _register(contract=tu.scenario_a_short(max_spread="0.50"))
    bars2 = tu.synth_btc_short_bars()
    row2 = db2.get_setup(SID, 1)
    stx = json.loads(row2["state_json"])
    stx.pop("lifecycle_notify_new_contract", None)
    stx["technical_confirmation_ts_ms"] = T0 + 5 * MIN_MS
    stx["zone_touch_last_observed"] = True
    stx["technical_confirmation_event_id"] = "PRE-DEPLOY"
    stx["technical_confirmation_available_at_ms"] = T0 + 5 * MIN_MS
    row2["state_json"] = json.dumps(stx, ensure_ascii=False, sort_keys=True)
    row2["engine_status"] = "CONFIRMED_AWAITING_ENTRY"
    row2["confirmation_complete"] = 1
    row2["setup_valid"] = 1
    db2.upsert_setup(row2)
    out2 = _eval(pipe2, bars2, "47020.00", "47060.00", T0 + 16 * MIN_MS)
    assert out2.engine_status == "CONFIRMED_AWAITING_ENTRY", out2.engine_status
    assert _notifs(db2) == [], _notifs(db2)           # no historical notification merely because deployed
    db2.close()


# --------------------------------------------------------------------------------------
# (p) NEEDS NEW ANALYSIS once, with reason; no entry evidence or duplicate delivery
# --------------------------------------------------------------------------------------
def check_p_needs_reanalysis_notification_once_without_entry():
    async def scenario():
        db, _pipe, contract = _register()
        now = T0 + 18 * MIN_MS
        reason = "PDA zone consumed (3 touches > max 2); request Gemini reanalysis"
        assert ln.maybe_enqueue_lifecycle_notification(
            db, contract, ln.KIND_NEEDS_REANALYSIS, now, reason=reason, mode="paper") is True
        # The same logical transition can never enqueue a second item, even if called again.
        assert ln.maybe_enqueue_lifecycle_notification(
            db, contract, ln.KIND_NEEDS_REANALYSIS, now + 1, reason=reason, mode="paper") is False
        items = _notifs(db, "NEEDS_REANALYSIS")
        assert len(items) == 1 and len(_notifs(db)) == 1, _notifs(db)
        item = items[0]
        text = item["telegram_text"]
        assert "NEEDS NEW ANALYSIS" in text, text
        assert "Status: NEEDS_REANALYSIS — DO NOT ENTER." in text, text
        assert reason in text, text
        assert "This setup version is no longer monitored." in text, text
        assert "No entry is authorized." in text, text
        assert "ENTER NOW" not in text, text
        assert item["mode"] == "paper" and item["candidate_exec_price"] == "", item
        assert _enter_items(db) == []
        fallback = ln.build_notification_text(contract, ln.KIND_NEEDS_REANALYSIS)
        assert "Reason: request Gemini reanalysis" in fallback, fallback
        sent = []
        async def send_ok(txt):
            sent.append(txt)
            return True
        disp = OutboxDispatcher(db, tu.PAPER_CFG)
        res = await disp.dispatch_lifecycle_notifications(
            send_fn=send_ok, now_ms_fn=lambda: now + 2000)
        assert len(sent) == 1 and sent[0] == text, (sent, text)
        assert len(res) == 1 and res[0]["state"] == "SENT", res
        # A restart/drain must not resend the acknowledged notification.
        disp2 = OutboxDispatcher(db, tu.PAPER_CFG)
        res2 = await disp2.dispatch_lifecycle_notifications(
            send_fn=send_ok, now_ms_fn=lambda: now + 3000)
        assert len(sent) == 1 and res2 == [], (sent, res2)
        assert _enter_items(db) == []
        db.close()
    asyncio.run(scenario())
# --------------------------------------------------------------------------------------
# (p2) Full Unified three-touch transition carries the actual PDA reason exactly once
# --------------------------------------------------------------------------------------
def check_p2_three_touch_transition_includes_real_pda_reason():
    contract = dict(tu.scenario_a_short())
    contract["pda_context"] = dict(contract["pda_context"])
    contract["pda_context"]["pda_anchor"] = {"timeframe": "M5", "max_valid_touches": 2}
    db, pipe, registered = _register(contract=contract)

    def closed_bars(now_ms):
        bars = tu.synth_btc_short_bars(stage="TOUCH_ONLY")
        retimed = []
        for offset, bar in enumerate(bars["M5"]):
            close_ms = T0 + offset * 5 * MIN_MS
            retimed.append(replace(bar, open_ms=close_ms - 5 * MIN_MS, close_ms=close_ms))
        bars["M5"] = retimed
        assert bars["M5"][-1].close_ms == T0 + 10 * MIN_MS
        return bars

    reason = "PDA zone consumed (3 touches > max 2); request Gemini reanalysis"
    out1 = _eval(pipe, closed_bars(T0 + 6 * MIN_MS), "46500.00", "46501.00", T0 + 6 * MIN_MS)
    assert out1.engine_status == "WATCHING", out1.engine_status
    assert len(_notifs(db, "ZONE_TOUCHED")) == 1
    assert _notifs(db, "NEEDS_REANALYSIS") == []
    assert _enter_items(db) == []

    out2 = _eval(pipe, closed_bars(T0 + 11 * MIN_MS), "46500.00", "46501.00", T0 + 11 * MIN_MS)
    assert out2.engine_status == "NEEDS_REANALYSIS", out2.engine_status
    assert out2.final_decision == "NEEDS_NEW_ANALYSIS", out2.final_decision
    items = _notifs(db, "NEEDS_REANALYSIS")
    assert len(items) == 1 and len(_notifs(db)) == 2, _notifs(db)
    text = items[0]["telegram_text"]
    assert reason in text, text
    assert "NEEDS NEW ANALYSIS" in text and "No entry is authorized." in text, text
    assert "Reason: request Gemini reanalysis" not in text, text
    assert _enter_items(db) == []
    assert db.list_setups(active_only=True) == []

    # Terminal replay must not create a duplicate or any entry evidence.
    out3 = _eval(pipe, closed_bars(T0 + 12 * MIN_MS), "46500.00", "46501.00", T0 + 12 * MIN_MS)
    assert out3.engine_status == "NEEDS_REANALYSIS", out3.engine_status
    assert len(_notifs(db, "NEEDS_REANALYSIS")) == 1 and len(_notifs(db)) == 2, _notifs(db)
    assert _enter_items(db) == []
    db.close()
if __name__ == "__main__":
    print(f"=== lifecycle notification tests — python {sys.version.split()[0]} ===")
    for fn in (
        check_a_watching_ack_once,
        check_b_zone_touch_wait_once_no_enter_now_no_dup,
        check_c_technically_confirmed_once,
        check_d_confirm_plus_entry_together_only_enter_now_fake_live,
        check_e_enter_now_suppressed_shadow_paper_never_replaced_by_legacy,
        check_f_genuine_late_confirmation_missed_once,
        check_g_no_false_missed_entry_notification,
        check_h_terminal_once_no_dup_after_restart,
        check_i_missing_data_fail_closed,
        check_j_correlated_legacy_evaluates_but_cannot_send,
        check_k_non_correlated_legacy_unchanged,
        check_l_coalescing_priority,
        check_m_ambiguous_delivery_no_blind_retry,
        check_n_no_dup_from_status_reads_and_restart,
        check_o_no_backfill_at_deploy,
        check_p_needs_reanalysis_notification_once_without_entry,
        check_p2_three_touch_transition_includes_real_pda_reason,
    ):
        fn()
        print(f"PASS {fn.__name__}")
    print("ALL LIFECYCLE NOTIFICATION TESTS PASSED")
