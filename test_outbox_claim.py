"""Atomic outbox claim (zf_outbox) and the state index restored by migration 012.

Two workers may read the same dispatchable row. Only the claim decides who may send it:
claim_outbox() moves the row only while its state is still PENDING/OUTBOX_PENDING, so exactly
one UPDATE succeeds and the loser never reaches send_fn.
"""
import asyncio
import dataclasses
import sqlite3
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

import test_unified_v6 as tu
from zf_v6 import db as db_module
from zf_v6.db import ZFDatabase
from zf_v6.engine import ZeroFloatEngine
from zf_v6.outbox import OutboxDispatcher, find_stuck_dispatch_rows
from zf_v6.registration_ack import maybe_enqueue_registration_ack, reg_ack_outbox_id

T0 = tu.T0
LIVE_CFG = dataclasses.replace(tu.PAPER_CFG, mode="live", live_enter_now_enabled=True,
                               operating_mode="UNIFIED_LIVE")


def _register(db, setup_id):
    eng = ZeroFloatEngine(db, tu.PAPER_CFG)
    c = tu.scenario_a_short(setup_id=setup_id)
    return eng.register_contract(c, tu.BTC_SPEC, tu.contract_created_ms(c))


def _reg_row(db, setup_id):
    """A registration acknowledgement (informational REG: row), PENDING after enqueue."""
    maybe_enqueue_registration_ack(db, _register(db, setup_id), T0 + 1000, mode="paper")
    oid = reg_ack_outbox_id(setup_id, 1)
    assert db.get_outbox(oid)["state"] == "PENDING"
    return oid


def _enter_row(db, setup_id):
    """An ENTER-shaped (non-informational) outbox row for the same registered setup."""
    _register(db, setup_id)
    oid = f"OBX:{setup_id}:v1:CONF:1"
    db.enqueue_outbox({
        "outbox_id": oid, "dedup_key": f"{setup_id}:v1:CONF:1",
        "setup_id": setup_id, "setup_version": 1, "symbol": "BTCUSD", "side": "SHORT",
        "mode": "live", "state": "PENDING", "attempts": 0, "telegram_text": "REAL CONFIRMATION — ENTER NOW",
        "valid_entry_low": "46000.00", "valid_entry_high": "47000.00", "candidate_exec_price": "46500.00",
        "quote_side": "BID", "confirmation_ts_ms": T0, "first_eligible_event_ts_ms": T0,
        "dispatch_ts_ms": None, "last_error": None, "created_at_ms": T0, "updated_at_ms": T0,
    })
    return oid


def _sender():
    sent = []

    async def send(text):
        sent.append(text)
        return True

    return sent, send


# ---------------------------------------------------------------- claim_outbox semantics

def test_two_claims_same_id_first_true_second_false():
    db = ZFDatabase(":memory:")
    oid = _reg_row(db, "CLAIM-TWICE")
    assert db.claim_outbox(oid, T0 + 2000, "DISPATCH_REVALIDATING") is True
    assert db.claim_outbox(oid, T0 + 2001, "DISPATCH_REVALIDATING") is False
    assert db.get_outbox(oid)["state"] == "DISPATCH_REVALIDATING"
    db.close()


def test_sent_row_is_not_claimable_again():
    db = ZFDatabase(":memory:")
    oid = _reg_row(db, "CLAIM-SENT")
    sent, send = _sender()
    disp = OutboxDispatcher(db, tu.PAPER_CFG)
    res = asyncio.run(disp.dispatch_registration_acks(send_fn=send, now_ms_fn=lambda: T0 + 2000))
    assert res[0]["state"] == "SENT" and len(sent) == 1
    assert db.claim_outbox(oid, T0 + 3000, "IN_FLIGHT") is False
    assert db.claim_outbox(oid, T0 + 3000, "DISPATCH_REVALIDATING") is False
    assert db.get_outbox(oid)["state"] == "SENT"
    db.close()


def test_ambiguous_manual_check_row_is_not_claimable():
    db = ZFDatabase(":memory:")
    oid = _reg_row(db, "CLAIM-AMBIG")
    db.update_outbox_state(oid, "AMBIGUOUS_MANUAL_CHECK", T0 + 2000, last_error="test")
    assert db.claim_outbox(oid, T0 + 3000, "DISPATCH_REVALIDATING") is False
    assert db.claim_outbox(oid, T0 + 3000, "IN_FLIGHT") is False
    assert db.get_outbox(oid)["state"] == "AMBIGUOUS_MANUAL_CHECK"
    db.close()


def test_failed_retryable_row_is_not_claimable_by_this_method():
    db = ZFDatabase(":memory:")
    oid = _reg_row(db, "CLAIM-RETRY")
    db.update_outbox_state(oid, "FAILED_RETRYABLE", T0 + 2000, last_error="send error: test")
    assert db.claim_outbox(oid, T0 + 3000, "DISPATCH_REVALIDATING") is False
    assert db.claim_outbox(oid, T0 + 3000, "IN_FLIGHT") is False
    assert db.get_outbox(oid)["state"] == "FAILED_RETRYABLE"
    db.close()


# ---------------------------------------------------------------- only one worker reaches send_fn

def test_informational_race_only_the_claiming_worker_sends():
    """Worker A claims; worker B read the list before the claim and must not send the same row."""
    db = ZFDatabase(":memory:")
    oid = _reg_row(db, "RACE-INFO")
    stale_snapshot = db.list_outbox(states=("PENDING", "OUTBOX_PENDING"))  # worker B's read
    assert db.claim_outbox(oid, T0 + 2000, "DISPATCH_REVALIDATING") is True  # worker A wins
    sent, send = _sender()
    disp = OutboxDispatcher(db, tu.PAPER_CFG)
    with mock.patch.object(db, "list_outbox", return_value=stale_snapshot):
        res = asyncio.run(disp.dispatch_registration_acks(send_fn=send, now_ms_fn=lambda: T0 + 2001))
    assert res == [] and sent == []
    assert db.get_outbox(oid)["state"] == "DISPATCH_REVALIDATING"
    db.close()


def test_enter_path_race_only_the_claiming_worker_sends():
    db = ZFDatabase(":memory:")
    oid = _enter_row(db, "RACE-ENTER")
    stale_snapshot = db.list_outbox(states=("PENDING", "OUTBOX_PENDING"))
    assert db.claim_outbox(oid, T0 + 2000, "DISPATCH_REVALIDATING") is True
    sent, send = _sender()
    disp = OutboxDispatcher(db, LIVE_CFG)
    with mock.patch.object(db, "list_outbox", return_value=stale_snapshot):
        res = asyncio.run(disp.dispatch_pending(
            send_fn=send,
            latest_tick_fn=lambda sym: None,
            safety_ok_fn=lambda sid, sym, ver: (True, "ok"),
            now_ms_fn=lambda: T0 + 2001,
        ))
    assert res == [] and sent == []
    assert db.get_outbox(oid)["state"] == "DISPATCH_REVALIDATING"
    db.close()


def test_single_worker_sends_each_informational_row_exactly_once():
    db = ZFDatabase(":memory:")
    _reg_row(db, "ONCE-INFO")
    sent, send = _sender()
    disp = OutboxDispatcher(db, tu.PAPER_CFG)
    first = asyncio.run(disp.dispatch_registration_acks(send_fn=send, now_ms_fn=lambda: T0 + 2000))
    second = asyncio.run(disp.dispatch_registration_acks(send_fn=send, now_ms_fn=lambda: T0 + 3000))
    assert len(first) == 1 and first[0]["state"] == "SENT"
    assert second == [] and len(sent) == 1
    db.close()


# ---------------------------------------------------------------- migration 012: state index

MIGRATION_012 = Path(db_module.MIGRATIONS_DIR) / "012_restore_outbox_indexes.sql"


def _outbox_indexes(db):
    return {row["name"] for row in db.conn.execute("PRAGMA index_list('zf_outbox')").fetchall()}


def test_migration_012_applies_and_restores_state_index():
    db = ZFDatabase(":memory:")
    assert db.migrate() == list(range(1, 13))
    assert db.schema_version() == 12
    assert "idx_zf_outbox_state" in _outbox_indexes(db)
    cols = [r["name"] for r in db.conn.execute("PRAGMA index_info('idx_zf_outbox_state')").fetchall()]
    assert cols == ["state", "created_at_ms"]
    db.close()


def test_migration_012_is_idempotent_and_restores_a_dropped_index():
    db = ZFDatabase(":memory:")
    assert db.migrate() == list(range(1, 13))
    sql = MIGRATION_012.read_text(encoding="utf-8")
    db.conn.executescript(sql)                       # re-running on an up-to-date schema is a no-op
    assert "idx_zf_outbox_state" in _outbox_indexes(db)
    db.conn.execute("DROP INDEX idx_zf_outbox_state")
    assert "idx_zf_outbox_state" not in _outbox_indexes(db)
    db.conn.executescript(sql)                       # the file alone restores the index
    assert "idx_zf_outbox_state" in _outbox_indexes(db)
    db.close()


def test_migration_012_does_not_touch_existing_outbox_rows():
    db = ZFDatabase(":memory:")
    oid = _reg_row(db, "KEEP-ROWS")
    before = db.get_outbox(oid)
    db.conn.executescript(MIGRATION_012.read_text(encoding="utf-8"))
    assert db.get_outbox(oid) == before
    db.close()


# ---------------------------------------------------------------- failures after claim, before the network

def _good_tick(now):
    return SimpleNamespace(bid=46500.0, ask=46510.0, symbol="BTCUSD", quote_validity="OK",
                           effective_ts_ms=now, event_id="EV:TEST")


def _ok_safety(sid, sym, ver):
    return True, "ok"


def _boom(*_a, **_k):
    raise RuntimeError("injected pre-network failure")


def _ok_reval(item, tick, now):
    return True, "ok", None, {}


def _run_enter(db, *, tick_fn, safety_fn, reval_fn, send, on_abort, now, cfg=None):
    disp = OutboxDispatcher(db, cfg or LIVE_CFG)
    return asyncio.run(disp.dispatch_pending(
        send_fn=send, latest_tick_fn=tick_fn, safety_ok_fn=safety_fn,
        now_ms_fn=lambda: now, revalidate_dispatch_fn=reval_fn, on_abort_fn=on_abort,
    ))


def _assert_internal_abort(db, oid, label, sent, aborts, res):
    row = db.get_outbox(oid)
    assert sent == [], label
    assert row["state"] == "DISPATCH_ABORTED", (label, row["state"])
    assert row["last_error"].startswith("DISPATCH_INTERNAL_ERROR:"), (label, row["last_error"])
    assert row["attempts"] == 0, label
    assert len(aborts) == 1 and aborts[0].startswith("DISPATCH_INTERNAL_ERROR:"), (label, aborts)
    assert len(res) == 1 and res[0]["state"] == "DISPATCH_ABORTED" and res[0]["sent"] is False, (label, res)


def test_pre_network_failures_abort_without_send_and_without_retry():
    cases = {
        "latest_tick": dict(tick_fn=_boom, safety_fn=_ok_safety, reval_fn=_ok_reval),
        "safety_ok": dict(tick_fn=lambda s: _good_tick(T0 + 2000), safety_fn=_boom, reval_fn=_ok_reval),
        "revalidate": dict(tick_fn=lambda s: _good_tick(T0 + 2000), safety_fn=_ok_safety, reval_fn=_boom),
    }
    for label, fns in cases.items():
        db = ZFDatabase(":memory:")
        oid = _enter_row(db, "PRE-" + label.upper())
        sent, send = _sender()
        aborts = []
        res = _run_enter(db, send=send, on_abort=lambda it, rsn, ts: aborts.append(rsn), now=T0 + 2000, **fns)
        _assert_internal_abort(db, oid, label, sent, aborts, res)
        # a later pass must not pick the aborted row up again
        again = _run_enter(db, send=send, on_abort=lambda it, rsn, ts: aborts.append(rsn), now=T0 + 9000, **fns)
        assert again == [] and sent == [] and len(aborts) == 1, label
        db.close()


def test_consolidated_revalidation_exception_is_pre_network_abort():
    """Consolidated rows pass the persisted-provenance gate first; the exception then comes from revalidation."""
    db = ZFDatabase(":memory:")
    oid = _enter_row(db, "PRE-CONS")
    sent, send = _sender()
    aborts = []
    with mock.patch("zf_v6.outbox.is_consolidated_config", return_value=True), \
         mock.patch("zf_v6.outbox.validate_persisted_emission_identity", return_value=(True, "ok")), \
         mock.patch.object(db, "get_emission_authorization", return_value={"stub": True}), \
         mock.patch.object(db, "get_signal", return_value={"stub": True}):
        res = _run_enter(db, send=send, on_abort=lambda it, rsn, ts: aborts.append(rsn), now=T0 + 2000,
                         tick_fn=lambda s: _good_tick(T0 + 2000), safety_fn=_ok_safety, reval_fn=_boom)
    _assert_internal_abort(db, oid, "consolidated", sent, aborts, res)
    db.close()


def test_cancelled_error_is_not_converted_into_an_abort():
    db = ZFDatabase(":memory:")
    oid = _enter_row(db, "PRE-CANCEL")
    sent, send = _sender()
    aborts = []

    def cancel(_sym):
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        _run_enter(db, send=send, on_abort=lambda it, rsn, ts: aborts.append(rsn), now=T0 + 2000,
                   tick_fn=cancel, safety_fn=_ok_safety, reval_fn=_ok_reval)
    assert sent == [] and aborts == []
    assert db.get_outbox(oid)["state"] == "DISPATCH_REVALIDATING"   # left for the startup audit
    db.close()


def test_failing_on_abort_callback_does_not_stop_the_batch_or_resend():
    db = ZFDatabase(":memory:")
    bad = _enter_row(db, "PRE-CBFAIL")
    good = _reg_row(db, "PRE-CBGOOD")
    sent, send = _sender()

    def broken_abort(it, rsn, ts):
        raise RuntimeError("callback failed")

    res = _run_enter(db, send=send, on_abort=broken_abort, now=T0 + 2000,
                     tick_fn=lambda s: None, safety_fn=_ok_safety, reval_fn=_ok_reval)
    assert db.get_outbox(bad)["state"] == "FAILED_EXPIRED"          # business abort, state kept
    assert [r["outbox_id"] for r in res] == [bad]
    assert sent == []
    db.close()


def test_healthy_enter_row_is_sent_exactly_once():
    db = ZFDatabase(":memory:")
    oid = _enter_row(db, "HEALTHY-ENTER")
    sent, send = _sender()
    res = _run_enter(db, send=send, on_abort=None, now=T0 + 2000,
                     tick_fn=lambda s: _good_tick(T0 + 2000), safety_fn=_ok_safety, reval_fn=_ok_reval)
    assert res[0]["state"] == "SENT" and len(sent) == 1
    assert db.get_outbox(oid)["state"] == "SENT"
    again = _run_enter(db, send=send, on_abort=None, now=T0 + 3000,
                       tick_fn=lambda s: _good_tick(T0 + 3000), safety_fn=_ok_safety, reval_fn=_ok_reval)
    assert again == [] and len(sent) == 1
    db.close()


def test_informational_pre_network_failure_aborts_without_send():
    db = ZFDatabase(":memory:")
    oid = _reg_row(db, "PRE-INFO")
    real_update = db.update_outbox_state

    def flaky(outbox_id, state, now_ms, **kw):
        if state == "IN_FLIGHT":
            raise sqlite3.OperationalError("injected: IN_FLIGHT write failed")
        return real_update(outbox_id, state, now_ms, **kw)

    sent, send = _sender()
    disp = OutboxDispatcher(db, tu.PAPER_CFG)
    with mock.patch.object(db, "update_outbox_state", side_effect=flaky):
        res = asyncio.run(disp.dispatch_registration_acks(send_fn=send, now_ms_fn=lambda: T0 + 2000))
    row = db.get_outbox(oid)
    assert sent == []
    assert row["state"] == "DISPATCH_ABORTED" and row["last_error"].startswith("DISPATCH_INTERNAL_ERROR:")
    assert res[0]["state"] == "DISPATCH_ABORTED" and res[0]["sent"] is False
    again = asyncio.run(disp.dispatch_registration_acks(send_fn=send, now_ms_fn=lambda: T0 + 3000))
    assert again == [] and sent == []
    db.close()


def test_transport_timeout_and_http_error_are_ambiguous_and_never_retried():
    for exc in (TimeoutError("network timeout"),
                urllib.error.HTTPError("https://api.telegram.org", 500, "Server Error", None, None)):
        db = ZFDatabase(":memory:")
        oid = _reg_row(db, "AMBIG-" + type(exc).__name__)
        calls = []

        async def send(text, _exc=exc):
            calls.append(text)
            raise _exc

        disp = OutboxDispatcher(db, tu.PAPER_CFG)
        res = asyncio.run(disp.dispatch_registration_acks(send_fn=send, now_ms_fn=lambda: T0 + 2000))
        assert res[0]["state"] == "AMBIGUOUS_MANUAL_CHECK" and len(calls) == 1
        assert db.get_outbox(oid)["state"] == "AMBIGUOUS_MANUAL_CHECK"
        again = asyncio.run(disp.dispatch_registration_acks(send_fn=send, now_ms_fn=lambda: T0 + 3000))
        assert again == [] and len(calls) == 1
        db.close()


def test_enter_transport_timeout_is_ambiguous_and_never_retried():
    db = ZFDatabase(":memory:")
    oid = _enter_row(db, "AMBIG-ENTER")
    calls = []

    async def send(text):
        calls.append(text)
        raise TimeoutError("telegram timeout")

    res = _run_enter(db, send=send, on_abort=None, now=T0 + 2000,
                     tick_fn=lambda s: _good_tick(T0 + 2000), safety_fn=_ok_safety, reval_fn=_ok_reval)
    assert res[0]["state"] == "AMBIGUOUS_MANUAL_CHECK" and len(calls) == 1
    again = _run_enter(db, send=send, on_abort=None, now=T0 + 9000,
                       tick_fn=lambda s: _good_tick(T0 + 9000), safety_fn=_ok_safety, reval_fn=_ok_reval)
    assert again == [] and len(calls) == 1
    assert db.get_outbox(oid)["state"] == "AMBIGUOUS_MANUAL_CHECK"
    db.close()


# ---------------------------------------------------------------- startup audit: read-only

def test_stuck_audit_reports_old_claimed_rows_and_changes_nothing():
    db = ZFDatabase(":memory:")
    now = T0 + 1000 + 10 * 60 * 1000
    old_reval = _enter_row(db, "AUDIT-REVAL")
    assert db.claim_outbox(old_reval, T0 + 1000, "DISPATCH_REVALIDATING")
    old_flight = _reg_row(db, "AUDIT-FLIGHT")
    assert db.claim_outbox(old_flight, T0 + 1000, "DISPATCH_REVALIDATING")
    db.update_outbox_state(old_flight, "IN_FLIGHT", T0 + 1000, attempts=1)
    fresh = _reg_row(db, "AUDIT-FRESH")
    assert db.claim_outbox(fresh, now - 1000, "DISPATCH_REVALIDATING")
    done = _reg_row(db, "AUDIT-DONE")
    db.update_outbox_state(done, "SENT", T0 + 1000, attempts=1, dispatch_ts_ms=T0 + 1000)

    ids = [old_reval, old_flight, fresh, done]
    before = {oid: db.get_outbox(oid) for oid in ids}
    found = find_stuck_dispatch_rows(db, now)

    assert {r["outbox_id"] for r in found} == {old_reval, old_flight}
    assert all("telegram_text" not in r for r in found)
    assert {r["outbox_id"]: r["state"] for r in found} == {old_reval: "DISPATCH_REVALIDATING", old_flight: "IN_FLIGHT"}
    assert {oid: db.get_outbox(oid) for oid in ids} == before          # nothing changed

    sent, send = _sender()
    disp = OutboxDispatcher(db, tu.PAPER_CFG)
    asyncio.run(disp.dispatch_registration_acks(send_fn=send, now_ms_fn=lambda: now))
    assert sent == []                                                  # the audit never causes a send
    db.close()


def test_startup_audit_reports_a_row_claimed_seconds_before_restart(caplog):
    """A fast restart must not hide an orphan: the startup audit uses threshold 0."""
    import logging
    import main as zf_main

    db = ZFDatabase(":memory:")
    oid = _reg_row(db, "AUDIT-FAST-RESTART")
    now = T0 + 60_000
    assert db.claim_outbox(oid, now - 5_000, "DISPATCH_REVALIDATING")   # claimed 5 s before "restart"
    db.update_outbox_state(oid, "IN_FLIGHT", now - 5_000, attempts=1)
    assert find_stuck_dispatch_rows(db, now) == []                       # the 5-minute sweep would miss it
    with caplog.at_level(logging.WARNING, logger="prices"), mock.patch.object(zf_main, "now_ms", return_value=now):
        zf_main._zf_report_stuck_outbox_rows(db)                         # the startup audit must report it
    assert oid in caplog.text and "MANUAL CHECK" in caplog.text
    found = find_stuck_dispatch_rows(db, now, threshold_ms=0)
    assert [r["outbox_id"] for r in found] == [oid]
    db.close()


def test_stuck_audit_returns_nothing_when_no_rows_are_stuck():
    db = ZFDatabase(":memory:")
    _reg_row(db, "AUDIT-NONE")
    assert find_stuck_dispatch_rows(db, T0 + 10_000_000) == []
    db.close()


def test_startup_hook_logs_stuck_rows_and_changes_nothing(caplog):
    import logging
    import main as zf_main

    db = ZFDatabase(":memory:")
    oid = _reg_row(db, "AUDIT-HOOK")
    assert db.claim_outbox(oid, T0 + 1000, "DISPATCH_REVALIDATING")
    before = db.get_outbox(oid)
    with caplog.at_level(logging.WARNING, logger="prices"):
        zf_main._zf_report_stuck_outbox_rows(db)
    assert oid in caplog.text and "MANUAL CHECK" in caplog.text
    assert "not retried automatically" in caplog.text
    assert db.get_outbox(oid) == before
    db.close()


# ---------------------------------------------------------------- any send_fn exception is ambiguous

def _raising_sender(exc):
    calls = []

    async def send(text):
        calls.append(text)
        raise exc

    return calls, send


def _send_exceptions():
    return [
        ValueError("bad payload"),
        RuntimeError("transport bug after the request was accepted"),
        TimeoutError("network timeout"),
        ConnectionError("connection reset"),
        urllib.error.HTTPError("https://api.telegram.org", 400, "Bad Request", None, None),
    ]


def test_every_send_exception_is_ambiguous_and_never_retried_or_failed_retryable():
    for exc in _send_exceptions():
        name = type(exc).__name__
        # informational path
        db = ZFDatabase(":memory:")
        oid = _reg_row(db, "SENDEXC-INFO-" + name)
        calls, send = _raising_sender(exc)
        disp = OutboxDispatcher(db, tu.PAPER_CFG)
        res = asyncio.run(disp.dispatch_registration_acks(send_fn=send, now_ms_fn=lambda: T0 + 2000))
        row = db.get_outbox(oid)
        assert res[0]["state"] == "AMBIGUOUS_MANUAL_CHECK" and res[0]["sent"] is False, (name, res)
        assert row["state"] == "AMBIGUOUS_MANUAL_CHECK", (name, row["state"])
        assert row["last_error"].startswith("DELIVERY_AMBIGUOUS:"), (name, row["last_error"])
        again = asyncio.run(disp.dispatch_registration_acks(send_fn=send, now_ms_fn=lambda: T0 + 3000))
        assert again == [] and len(calls) == 1, name
        db.close()

        # ENTER path
        db = ZFDatabase(":memory:")
        oid = _enter_row(db, "SENDEXC-ENTER-" + name)
        calls, send = _raising_sender(exc)
        res = _run_enter(db, send=send, on_abort=None, now=T0 + 2000,
                         tick_fn=lambda s: _good_tick(T0 + 2000), safety_fn=_ok_safety, reval_fn=_ok_reval)
        row = db.get_outbox(oid)
        assert res[0]["state"] == "AMBIGUOUS_MANUAL_CHECK" and res[0]["sent"] is False, (name, res)
        assert row["state"] == "AMBIGUOUS_MANUAL_CHECK" and row["last_error"].startswith("DELIVERY_AMBIGUOUS:"), name
        again = _run_enter(db, send=send, on_abort=None, now=T0 + 9000,
                           tick_fn=lambda s: _good_tick(T0 + 9000), safety_fn=_ok_safety, reval_fn=_ok_reval)
        assert again == [] and len(calls) == 1, name
        db.close()


def test_cancelled_error_from_send_propagates_on_both_paths():
    async def cancel(_text):
        raise asyncio.CancelledError()

    db = ZFDatabase(":memory:")
    oid = _reg_row(db, "CANCEL-SEND-INFO")
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(OutboxDispatcher(db, tu.PAPER_CFG).dispatch_registration_acks(
            send_fn=cancel, now_ms_fn=lambda: T0 + 2000))
    assert db.get_outbox(oid)["state"] == "IN_FLIGHT"        # left for the startup audit, not retried
    db.close()

    db = ZFDatabase(":memory:")
    oid = _enter_row(db, "CANCEL-SEND-ENTER")
    with pytest.raises(asyncio.CancelledError):
        _run_enter(db, send=cancel, on_abort=None, now=T0 + 2000,
                   tick_fn=lambda s: _good_tick(T0 + 2000), safety_fn=_ok_safety, reval_fn=_ok_reval)
    assert db.get_outbox(oid)["state"] == "IN_FLIGHT"
    db.close()


def test_failing_on_delivery_callback_does_not_stop_the_batch():
    """Item 1 ends AMBIGUOUS (send raises) and item 2 ends SENT; the callback fails on both transitions."""
    db = ZFDatabase(":memory:")
    first = _enter_row(db, "DELIV-A")
    second = _enter_row(db, "DELIV-B")
    sent = []

    async def send(text):
        sent.append(text)
        if len(sent) == 1:
            raise ValueError("first send failed")
        return True

    def broken_delivery(item, state, ts, audit):
        raise RuntimeError("delivery callback failed")

    res = asyncio.run(OutboxDispatcher(db, LIVE_CFG).dispatch_pending(
        send_fn=send, latest_tick_fn=lambda s: _good_tick(T0 + 2000), safety_ok_fn=_ok_safety,
        now_ms_fn=lambda: T0 + 2000, revalidate_dispatch_fn=_ok_reval, on_delivery_fn=broken_delivery,
    ))
    assert {r["outbox_id"]: r["state"] for r in res} == {first: "AMBIGUOUS_MANUAL_CHECK", second: "SENT"}
    assert len(sent) == 2
    assert db.get_outbox(first)["state"] == "AMBIGUOUS_MANUAL_CHECK"
    assert db.get_outbox(second)["state"] == "SENT"
    db.close()


def test_informational_send_exception_does_not_stop_the_next_row():
    db = ZFDatabase(":memory:")
    first = _reg_row(db, "INFO-BATCH-A")
    second = _reg_row(db, "INFO-BATCH-B")
    sent = []

    async def send(text):
        sent.append(text)
        if len(sent) == 1:
            raise ValueError("first send failed")
        return True

    res = asyncio.run(OutboxDispatcher(db, tu.PAPER_CFG).dispatch_registration_acks(
        send_fn=send, now_ms_fn=lambda: T0 + 2000))
    assert {r["outbox_id"]: r["state"] for r in res} == {first: "AMBIGUOUS_MANUAL_CHECK", second: "SENT"}
    assert db.get_outbox(first)["state"] == "AMBIGUOUS_MANUAL_CHECK"
    assert db.get_outbox(second)["state"] == "SENT"
    db.close()


def test_terminal_and_ambiguous_states_are_never_redispatched():
    """SENT, AMBIGUOUS_MANUAL_CHECK, FAILED_EXPIRED and SUPPRESSED_PAPER are never picked up again."""
    for state in ("SENT", "AMBIGUOUS_MANUAL_CHECK", "FAILED_EXPIRED", "SUPPRESSED_PAPER"):
        db = ZFDatabase(":memory:")
        oid = _reg_row(db, "TERMINAL-" + state)
        db.update_outbox_state(oid, state, T0 + 1500, last_error="test")
        assert db.claim_outbox(oid, T0 + 2000, "DISPATCH_REVALIDATING") is False, state
        assert db.claim_outbox(oid, T0 + 2000, "IN_FLIGHT") is False, state
        sent, send = _sender()
        disp = OutboxDispatcher(db, tu.PAPER_CFG)
        res = asyncio.run(disp.dispatch_registration_acks(send_fn=send, now_ms_fn=lambda: T0 + 2000))
        assert res == [] and sent == [], state
        assert db.get_outbox(oid)["state"] == state, state
        db.close()


def test_mark_signal_delivered_failure_keeps_sent_and_batch_going(caplog):
    """zf_signals.delivered_at_ms is audit-only: its failure must not undo SENT, re-send, or stop the batch."""
    import logging

    db = ZFDatabase(":memory:")
    first = _enter_row(db, "MARK-A")
    second = _enter_row(db, "MARK-B")
    sent, send = _sender()

    def broken_mark(dedup_key, ts):
        raise sqlite3.OperationalError("injected: zf_signals update failed")

    disp = OutboxDispatcher(db, LIVE_CFG)
    kwargs = dict(send_fn=send, latest_tick_fn=lambda s: _good_tick(T0 + 2000), safety_ok_fn=_ok_safety,
                  now_ms_fn=lambda: T0 + 2000, revalidate_dispatch_fn=_ok_reval)
    with caplog.at_level(logging.ERROR, logger="zf_v6.outbox"), \
            mock.patch.object(db, "mark_signal_delivered", side_effect=broken_mark):
        res = asyncio.run(disp.dispatch_pending(**kwargs))
    assert {r["outbox_id"]: r["state"] for r in res} == {first: "SENT", second: "SENT"}
    assert len(sent) == 2
    assert db.get_outbox(first)["state"] == "SENT" and db.get_outbox(second)["state"] == "SENT"
    assert "could not set zf_signals.delivered_at_ms" in caplog.text
    again = asyncio.run(disp.dispatch_pending(**{**kwargs, "now_ms_fn": lambda: T0 + 3000}))
    assert again == [] and len(sent) == 2                                # never re-sent
    db.close()


def test_send_returning_false_is_ambiguous_and_never_retried():
    """send_fn -> False (non-ACK) is AMBIGUOUS_MANUAL_CHECK on both paths, with no automatic resend."""
    db = ZFDatabase(":memory:")
    oid = _enter_row(db, "FALSE-ENTER")
    calls = []

    async def send(text):
        calls.append(text)
        return False

    res = _run_enter(db, send=send, on_abort=None, now=T0 + 2000,
                     tick_fn=lambda s: _good_tick(T0 + 2000), safety_fn=_ok_safety, reval_fn=_ok_reval)
    row = db.get_outbox(oid)
    assert res[0]["state"] == "AMBIGUOUS_MANUAL_CHECK" and res[0]["reason"] == "non_ack"
    assert row["state"] == "AMBIGUOUS_MANUAL_CHECK" and row["last_error"].startswith("DELIVERY_AMBIGUOUS:")
    again = _run_enter(db, send=send, on_abort=None, now=T0 + 9000,
                       tick_fn=lambda s: _good_tick(T0 + 9000), safety_fn=_ok_safety, reval_fn=_ok_reval)
    assert again == [] and len(calls) == 1
    db.close()

    db = ZFDatabase(":memory:")
    oid = _reg_row(db, "FALSE-INFO")
    calls = []
    disp = OutboxDispatcher(db, tu.PAPER_CFG)
    res = asyncio.run(disp.dispatch_registration_acks(send_fn=send, now_ms_fn=lambda: T0 + 2000))
    assert res[0]["state"] == "AMBIGUOUS_MANUAL_CHECK" and db.get_outbox(oid)["state"] == "AMBIGUOUS_MANUAL_CHECK"
    again = asyncio.run(disp.dispatch_registration_acks(send_fn=send, now_ms_fn=lambda: T0 + 3000))
    assert again == [] and len(calls) == 1
    db.close()


def test_inflight_row_never_returns_to_pending_or_is_reset_by_enqueue():
    """A row left IN_FLIGHT (crash or CancelledError) is not dispatchable again, and re-enqueueing
    the same outbox_id (INSERT OR IGNORE) cannot reset its state."""
    db = ZFDatabase(":memory:")
    oid = _enter_row(db, "INFLIGHT-KEEP")
    assert db.claim_outbox(oid, T0 + 1000, "DISPATCH_REVALIDATING")
    db.update_outbox_state(oid, "IN_FLIGHT", T0 + 1000, attempts=1)

    row = db.get_outbox(oid)
    replay = dict(row, state="PENDING", attempts=0)
    assert db.enqueue_outbox(replay) is False                            # duplicate insert is ignored
    assert db.get_outbox(oid)["state"] == "IN_FLIGHT"

    sent, send = _sender()
    res = _run_enter(db, send=send, on_abort=None, now=T0 + 9000,
                     tick_fn=lambda s: _good_tick(T0 + 9000), safety_fn=_ok_safety, reval_fn=_ok_reval)
    assert res == [] and sent == []
    assert db.get_outbox(oid)["state"] == "IN_FLIGHT"
    db.close()


def test_each_ambiguous_transition_logs_one_warning_without_secrets(caplog):
    """Every transition into AMBIGUOUS_MANUAL_CHECK logs exactly one warning (id, route, reason).
    The log never carries telegram_text or an exception message (which may hold a token)."""
    import logging

    secret = "SECRET-TOKEN-123"

    def amb_records():
        return [r for r in caplog.records
                if r.name == "zf_v6.outbox" and "AMBIGUOUS_MANUAL_CHECK" in r.getMessage()]

    async def raising(_text):
        raise RuntimeError(f"transport failed with {secret}")

    async def false_send(_text):
        return False

    with caplog.at_level(logging.WARNING, logger="zf_v6.outbox"):
        # ENTER path, exception
        db = ZFDatabase(":memory:")
        e1 = _enter_row(db, "LOG-ENTER-EXC")
        _run_enter(db, send=raising, on_abort=None, now=T0 + 2000,
                   tick_fn=lambda s: _good_tick(T0 + 2000), safety_fn=_ok_safety, reval_fn=_ok_reval)
        db.close()
        # ENTER path, acked=False
        db = ZFDatabase(":memory:")
        e2 = _enter_row(db, "LOG-ENTER-FALSE")
        _run_enter(db, send=false_send, on_abort=None, now=T0 + 2000,
                   tick_fn=lambda s: _good_tick(T0 + 2000), safety_fn=_ok_safety, reval_fn=_ok_reval)
        db.close()
        # informational, exception
        db = ZFDatabase(":memory:")
        i1 = _reg_row(db, "LOG-INFO-EXC")
        asyncio.run(OutboxDispatcher(db, tu.PAPER_CFG).dispatch_registration_acks(
            send_fn=raising, now_ms_fn=lambda: T0 + 2000))
        db.close()
        # informational, acked=False
        db = ZFDatabase(":memory:")
        i2 = _reg_row(db, "LOG-INFO-FALSE")
        asyncio.run(OutboxDispatcher(db, tu.PAPER_CFG).dispatch_registration_acks(
            send_fn=false_send, now_ms_fn=lambda: T0 + 2000))
        db.close()

    recs = amb_records()
    assert len(recs) == 4, [r.getMessage() for r in recs]
    text = "\n".join(r.getMessage() for r in recs)
    for oid in (e1, e2, i1, i2):
        assert sum(oid in r.getMessage() for r in recs) == 1, oid
    assert "route=dispatch_pending reason=RuntimeError" in text
    assert "route=dispatch_pending reason=non_ack" in text
    assert "route=informational reason=RuntimeError" in text
    assert "route=informational reason=non_ack" in text
    assert secret not in text and "REAL CONFIRMATION" not in text


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
