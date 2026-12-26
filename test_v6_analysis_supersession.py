"""Regression tests for success-first Gemini v6 analysis supersession.

Only the structured production watch_v6 path opts in. Scenarios of one analysis share
identity.created_at (normalized to created_at_ms), so sequential LONG and SHORT registration
preserves both. Older pre-entry zones of the same symbol are cancelled in the same SQLite
transaction as the new row and its registration event. Other symbols, entered/post-signal
state, V13, entry decisions, shadow behavior, and order placement are not changed.

Run: python test_v6_analysis_supersession.py
All database files are temporary; quotes are fake; no Telegram or broker order is sent.
"""
import asyncio
from copy import deepcopy
import json
import os

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
os.environ.setdefault("TELEGRAM_CHAT_ID", "1")

import main  # noqa: E402
import test_unified_v6 as tu  # noqa: E402
import test_watch_v6_validation_errors as fixtures  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from zf_v6.db import ZFDatabase  # noqa: E402
from zf_v6.unified_authority import UnifiedV6Pipeline  # noqa: E402

XAU_OLD_SHORT = "XAUUSD-20261223-1001-A-SHORT"
XAU_OLD_LONG = "XAUUSD-20261223-1001-B-LONG"
BTC_OLD_SHORT = "BTC-SCEN-A-SHORT"
BTC_OLD_LONG = "BTC-SCEN-B-LONG"
XAU_NEW_SHORT = "XAUUSD-20261223-0501-A-SHORT"
XAU_NEW_LONG = "XAUUSD-20261223-0501-B-LONG"
BTC_NEW_SHORT = "BTC-NEW-0900-SHORT"
XAU_NEW_TIME = "2026-12-23T05:01:00-05:00"
BTC_NEW_TIME = "2026-12-16T09:00:00-05:00"


async def _with_fresh_db(fn):
    """Run one async scenario against the real main.py registration path and a temp DB."""
    had_v13 = "v13" in main.state
    v13_before = deepcopy(main.state["v13"]) if had_v13 else None
    box, sent, original_telegram = fixtures._fresh_main()
    try:
        db, _engine = main._get_zf()
        await fn(db, box, sent)
    finally:
        main.telegram = original_telegram
        runtime_db = main._ZF_RUNTIME.get("db")
        if runtime_db is not None:
            runtime_db.close()
        if had_v13:
            main.state["v13"] = v13_before
        else:
            main.state.pop("v13", None)


def _reidentify(contract, setup_id, created_at):
    result = deepcopy(contract)
    result["identity"].update({"setup_id": setup_id, "setup_version": 1, "created_at": created_at})
    return result


def _xau_pair(prefix, created_at):
    return (
        _reidentify(fixtures.model1_xauusd_short(), f"{prefix}-A-SHORT", created_at),
        _reidentify(fixtures.model5_xauusd_long(), f"{prefix}-B-LONG", created_at),
    )


def _btc_pair(prefix, created_at):
    return (
        _reidentify(tu.scenario_a_short(), f"{prefix}-A-SHORT", created_at),
        _reidentify(tu.scenario_b_long(), f"{prefix}-B-LONG", created_at),
    )


async def _register(contract):
    text = await main._run_watch_v6(
        symbol=contract["identity"]["symbol"],
        execution_json=json.dumps(contract),
    )
    assert "Unified v6.1 contract registered" in text, text
    return text


def _row(db, setup_id):
    row = db.get_setup(setup_id, 1)
    assert row is not None, setup_id
    return row


def _assert_status(db, setup_id, status):
    assert _row(db, setup_id)["engine_status"] == status, _row(db, setup_id)


async def _expect_registration_error(contract):
    try:
        await main._run_watch_v6(
            symbol=contract["identity"]["symbol"],
            execution_json=json.dumps(contract),
        )
    except ToolError:
        return
    raise AssertionError(f"registration must fail: {contract['identity']['setup_id']}")


def check_successful_registration_supersedes_only_older_same_symbol_analysis():
    async def scenario(db, box, sent):
        # Two old analyses, each with LONG and SHORT registered sequentially.
        for contract in (
            fixtures.model1_xauusd_short(), fixtures.model5_xauusd_long(),
            tu.scenario_a_short(), tu.scenario_b_long(),
        ):
            await _register(contract)
        for setup_id in (XAU_OLD_SHORT, XAU_OLD_LONG, BTC_OLD_SHORT, BTC_OLD_LONG):
            _assert_status(db, setup_id, "WATCHING")

        # A confirmed but not yet entered old zone is eligible for cancellation.
        db.conn.execute(
            "UPDATE zf_setups SET engine_status='CONFIRMED_AWAITING_ENTRY', setup_valid=1, "
            "confirmation_complete=1, execution_valid=1 WHERE setup_id=?", (XAU_OLD_SHORT,),
        )

        new_short, new_long = _xau_pair("XAUUSD-20261223-0501", XAU_NEW_TIME)
        assert new_short["identity"]["setup_id"] == XAU_NEW_SHORT
        assert new_long["identity"]["setup_id"] == XAU_NEW_LONG
        await _register(new_short)
        _assert_status(db, XAU_NEW_SHORT, "WATCHING")
        for setup_id in (XAU_OLD_SHORT, XAU_OLD_LONG):
            old = _row(db, setup_id)
            assert old["engine_status"] == "CANCELLED", old
            assert old["execution_valid"] == 0 and old["zero_float_status"] == "DENIED", old
            assert XAU_NEW_SHORT in old["needs_reanalysis_reason"], old
        # BTCUSD is completely isolated from the XAUUSD registration.
        _assert_status(db, BTC_OLD_SHORT, "WATCHING")
        _assert_status(db, BTC_OLD_LONG, "WATCHING")

        # The opposite side of the SAME new analysis survives, without resetting the first
        # side's confirmation/entry flags (registration is not an entry-condition change).
        db.conn.execute(
            "UPDATE zf_setups SET engine_status='CONFIRMED_AWAITING_ENTRY', setup_valid=1, "
            "confirmation_complete=1, execution_valid=1 WHERE setup_id=?", (XAU_NEW_SHORT,),
        )
        same_analysis_short_before = deepcopy(_row(db, XAU_NEW_SHORT))
        await _register(new_long)
        assert _row(db, XAU_NEW_SHORT) == same_analysis_short_before
        _assert_status(db, XAU_NEW_LONG, "WATCHING")
        _assert_status(db, BTC_OLD_SHORT, "WATCHING")
        _assert_status(db, BTC_OLD_LONG, "WATCHING")

        # Exact idempotent re-registration creates no row/event/outbox duplicate and changes nothing.
        rows_before = deepcopy(db.list_setups())
        outbox_before = deepcopy(db.list_outbox())
        events_before = deepcopy(db.list_events(XAU_NEW_LONG, 1))
        await _register(new_long)
        assert db.list_setups() == rows_before
        assert db.list_outbox() == outbox_before
        assert db.list_events(XAU_NEW_LONG, 1) == events_before

        # Reverse direction: a new BTCUSD analysis cancels old BTCUSD only, not active XAUUSD.
        btc_new = _reidentify(tu.scenario_a_short(), BTC_NEW_SHORT, BTC_NEW_TIME)
        await _register(btc_new)
        _assert_status(db, BTC_NEW_SHORT, "WATCHING")
        _assert_status(db, BTC_OLD_SHORT, "CANCELLED")
        _assert_status(db, BTC_OLD_LONG, "CANCELLED")
        assert _row(db, XAU_NEW_SHORT) == same_analysis_short_before
        _assert_status(db, XAU_NEW_LONG, "WATCHING")

        assert {r["setup_id"] for r in db.list_setups(active_only=True)} == {
            XAU_NEW_SHORT, XAU_NEW_LONG, BTC_NEW_SHORT,
        }
        assert db.list_signals() == [] and db.list_post_signals() == []
        assert box["records"] == {}  # no new shadow/legacy registration behavior
        assert sent == []  # acknowledgements are only queued; this test sends no Telegram
        assert all("ENTER NOW" not in item["telegram_text"] for item in db.list_outbox())

    asyncio.run(_with_fresh_db(scenario))
    print("PASS check_successful_registration_supersedes_only_older_same_symbol_analysis")


def check_validation_and_storage_failures_leave_old_zones_untouched():
    async def scenario(db, box, sent):
        await _register(fixtures.model1_xauusd_short())
        await _register(fixtures.model5_xauusd_long())
        db.conn.execute(
            "UPDATE zf_setups SET engine_status='CONFIRMED_AWAITING_ENTRY', setup_valid=1, "
            "confirmation_complete=1, execution_valid=1 WHERE setup_id=?", (XAU_OLD_SHORT,),
        )
        original_rows = deepcopy(db.list_setups())
        original_outbox = deepcopy(db.list_outbox())
        original_events = {
            setup_id: deepcopy(db.list_events(setup_id, 1))
            for setup_id in (XAU_OLD_SHORT, XAU_OLD_LONG)
        }

        def assert_unchanged(new_setup_id):
            assert db.list_setups() == original_rows
            assert db.list_outbox() == original_outbox
            assert db.get_setup(new_setup_id, 1) is None
            assert not db.conn.in_transaction
            for setup_id, events in original_events.items():
                assert db.list_events(setup_id, 1) == events
            _assert_status(db, XAU_OLD_SHORT, "CONFIRMED_AWAITING_ENTRY")
            _assert_status(db, XAU_OLD_LONG, "WATCHING")
            assert _row(db, XAU_OLD_SHORT)["execution_valid"] == 1

        # Validation fails before any write, despite the newer analysis timestamp.
        invalid = _reidentify(fixtures.model1_xauusd_short(), "XAUUSD-INVALID-NEW", XAU_NEW_TIME)
        del invalid["trap_context"]["required_liquidity_events"][0]["side"]
        await _expect_registration_error(invalid)
        assert_unchanged("XAUUSD-INVALID-NEW")

        # Fail on the second old row only AFTER the first old row was cancelled inside the
        # transaction. The error must roll back that partial cancellation AND the new insert.
        cancel_failure = _reidentify(
            fixtures.model1_xauusd_short(), "XAUUSD-STORAGE-CANCEL", "2026-12-23T05:02:00-05:00",
        )
        db.conn.execute(
            """
            CREATE TRIGGER test_fail_old_analysis_cancel
            BEFORE UPDATE OF engine_status ON zf_setups
            WHEN NEW.engine_status = 'CANCELLED'
             AND OLD.setup_id = 'XAUUSD-20261223-1001-B-LONG'
             AND (SELECT engine_status FROM zf_setups
                  WHERE setup_id = 'XAUUSD-20261223-1001-A-SHORT') = 'CANCELLED'
            BEGIN
                SELECT RAISE(ABORT, 'injected cancellation storage failure');
            END
            """
        )
        try:
            await _expect_registration_error(cancel_failure)
        finally:
            db.conn.execute("DROP TRIGGER test_fail_old_analysis_cancel")
        assert_unchanged("XAUUSD-STORAGE-CANCEL")
        assert box["records"] == {} and sent == []

    asyncio.run(_with_fresh_db(scenario))
    print("PASS check_validation_and_storage_failures_leave_old_zones_untouched")


def check_entered_trade_post_signal_and_v13_are_untouched():
    async def scenario(db, box, sent):
        await _register(tu.scenario_a_short())
        await _register(tu.scenario_b_long())
        # EXECUTABLE_ALERTED is post-entry-authority monitoring, not an eligible old watch.
        db.conn.execute(
            "UPDATE zf_setups SET engine_status='EXECUTABLE_ALERTED', setup_valid=1, "
            "confirmation_complete=1, execution_valid=1, zero_float_status='PASS' "
            "WHERE setup_id=?", (BTC_OLD_SHORT,),
        )
        entered_row = {
            "record_id": f"PS:{BTC_OLD_SHORT}:v1",
            "setup_id": BTC_OLD_SHORT,
            "setup_version": 1,
            "parent_setup_id": None,
            "symbol": "BTCUSD",
            "side": "SHORT",
            "status": "USER_CONFIRMED_ENTRY",
            "reference_alert_price": "47062.41",
            "actual_entry_price": "46985.50",
            "actual_entry_ts_ms": 1_800_000_000_000,
            "actual_exit_price": None,
            "actual_exit_ts_ms": None,
            "hypothetical_outcome": None,
            "hypothetical_mae_r": None,
            "hypothetical_mfe_r": None,
            "sl": "47480.00",
            "tp1": "46129.13",
            "tp2": "45535.87",
            "tp3": "45036.87",
            "notes_json": json.dumps({"is_real_trade": True, "label": "USER_CONFIRMED_ENTRY"}),
            "created_at_ms": 1_800_000_000_000,
            "updated_at_ms": 1_800_000_000_000,
        }
        db.upsert_post_signal(entered_row)
        main.old.ensure_state(main.state, "v13")
        main.state["v13"]["setups"].append({
            "id": "V13-ENTERED-SENTINEL", "symbol": "BTCUSD", "state": "USER_CONFIRMED_ENTRY",
        })
        setup_before = deepcopy(_row(db, BTC_OLD_SHORT))
        post_signal_before = deepcopy(db.list_post_signals())
        v13_before = deepcopy(main.state["v13"])

        await _register(_reidentify(tu.scenario_a_short(), BTC_NEW_SHORT, BTC_NEW_TIME))

        # The ordinary old WATCHING side is cancelled; the entered side and its ledger are not.
        _assert_status(db, BTC_OLD_LONG, "CANCELLED")
        assert _row(db, BTC_OLD_SHORT) == setup_before
        assert db.list_post_signals() == post_signal_before
        assert db.get_post_signal(entered_row["record_id"])["actual_entry_price"] == "46985.50"
        assert main.state["v13"] == v13_before
        assert db.list_signals() == [] and sent == [] and box["records"] == {}
        _assert_status(db, BTC_NEW_SHORT, "WATCHING")

    asyncio.run(_with_fresh_db(scenario))
    print("PASS check_entered_trade_post_signal_and_v13_are_untouched")


def check_direct_pipeline_default_remains_non_superseding():
    db = ZFDatabase(":memory:")
    try:
        pipe = UnifiedV6Pipeline(db, tu.PAPER_CFG)
        old = tu.scenario_a_short(setup_id="BTC-DEFAULT-OLD")
        new = tu.scenario_a_short(
            setup_id="BTC-DEFAULT-NEW", created_at="2026-12-16T09:00:00-05:00",
        )
        pipe.register_contract(old, tu.BTC_SPEC, tu.contract_created_ms(old))
        pipe.register_contract(new, tu.BTC_SPEC, tu.contract_created_ms(new))
        _assert_status(db, "BTC-DEFAULT-OLD", "WATCHING")
        _assert_status(db, "BTC-DEFAULT-NEW", "WATCHING")
    finally:
        db.close()
    print("PASS check_direct_pipeline_default_remains_non_superseding")


if __name__ == "__main__":
    check_direct_pipeline_default_remains_non_superseding()
    check_successful_registration_supersedes_only_older_same_symbol_analysis()
    check_validation_and_storage_failures_leave_old_zones_untouched()
    check_entered_trade_post_signal_and_v13_are_untouched()
    print("ALL V6 ANALYSIS-SUPERSESSION TESTS PASSED")
