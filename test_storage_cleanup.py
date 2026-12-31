"""Automatic storage-cleanup regression tests (synthetic/temp data only).

Covers startup-before-migrate, default-on/opt-out, five rows per setup, 100-row batches,
TRUNCATE checkpoints, protected tables, six-hour/non-blocking workers, daily volume alerts
without disk/DB writes, non-fatal failures, and a real PRAGMA max_page_count full-database
simulation. No production DATA_DIR, Railway, real Telegram, VACUUM, or backup is used.

Run: python test_storage_cleanup.py
"""
import asyncio
from contextlib import contextmanager
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
from types import SimpleNamespace

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
os.environ.setdefault("TELEGRAM_CHAT_ID", "1")

import main  # noqa: E402
import test_storage_bounded_agent_reports as fixtures  # noqa: E402
import zf_v6.db as db_module  # noqa: E402
from zf_v6 import storage_cleanup as cleanup  # noqa: E402
from zf_v6.db import ZFDatabase  # noqa: E402

SID = fixtures.SID


@contextmanager
def prune_env(value):
    previous = os.environ.get(cleanup.PRUNE_ENV)
    if value is None:
        os.environ.pop(cleanup.PRUNE_ENV, None)
    else:
        os.environ[cleanup.PRUNE_ENV] = value
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(cleanup.PRUNE_ENV, None)
        else:
            os.environ[cleanup.PRUNE_ENV] = previous


@contextmanager
def captured_cleanup_logs():
    records = []

    class Collector(logging.Handler):
        def emit(self, record):
            records.append(record)

    logger = logging.getLogger("storage_cleanup")
    handler = Collector()
    previous_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        yield records
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)


def make_report_db(counts=(205, 7)):
    path = os.path.join(tempfile.mkdtemp(), "zf.db")
    db, pipe, _contract, created = fixtures.registered_pipe(path)
    setup_ids = []
    for setup_number, count in enumerate(counts):
        setup_id = SID if setup_number == 0 else f"STORAGE-SETUP-{setup_number}"
        setup_ids.append(setup_id)
        if setup_number:
            contract = fixtures.model1_contract(setup_id)
            pipe.register_contract(contract, fixtures.XAU, created)
        for i in range(count):
            db.record_agent_reports(
                setup_id, 1, created + i, "test-policy",
                {"setup": setup_id, "i": i, "pad": "x" * 100}, created + i,
            )
    return db, path, created, setup_ids


def report_count(db, setup_id=None):
    if setup_id is None:
        return db.conn.execute("SELECT count(*) FROM zf_agent_reports").fetchone()[0]
    return db.conn.execute(
        "SELECT count(*) FROM zf_agent_reports WHERE setup_id=?", (setup_id,),
    ).fetchone()[0]


def latest_ids(db, setup_id):
    return [row[0] for row in db.conn.execute(
        "SELECT id FROM zf_agent_reports WHERE setup_id=? "
        "ORDER BY snapshot_ts_ms DESC, id DESC LIMIT 5", (setup_id,),
    ).fetchall()]


def protected_snapshot(db):
    names = [row[0] for row in db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()]
    result = {}
    for name in names:
        if name == "zf_agent_reports":
            continue
        quoted = name.replace('"', '""')
        result[name] = [tuple(row) for row in db.conn.execute(f'SELECT * FROM "{quoted}"').fetchall()]
    return result


def check_batches_checkpoints_logs_and_protected_tables():
    assert cleanup.KEEP_LAST_PER_SETUP == 5
    assert cleanup.BATCH_SIZE == 100
    assert cleanup.PRUNE_INTERVAL_SECONDS == 6 * 60 * 60
    with prune_env("false"):
        db, _path, _created, setup_ids = make_report_db((205, 7))
    try:
        protected_before = protected_snapshot(db)
        newest_before = {setup_id: latest_ids(db, setup_id) for setup_id in setup_ids}
        statements = []
        db.conn.set_trace_callback(statements.append)
        with captured_cleanup_logs() as records:
            result = cleanup.cleanup_agent_reports(db.conn, phase="test_batches")
        db.conn.set_trace_callback(None)

        assert result["ok"] and result["completed"], result
        assert result["rows_before"] == 212 and result["rows_deleted"] == 202, result
        assert result["rows_after"] == 10 and result["rows_matching_retention"] == 202, result
        assert [batch["rows_deleted"] for batch in result["batches"]] == [100, 100, 2]
        assert all(batch["rows_deleted"] <= 100 for batch in result["batches"])
        assert len(result["checkpoints"]) == len(result["batches"]) + 1 == 4
        assert result["checkpoints"][0]["label"] == "initial"
        assert all(checkpoint["mode"] == "TRUNCATE" and not checkpoint["busy"]
                   for checkpoint in result["checkpoints"])
        assert result["freelist_pages_after"] > result["freelist_pages_before"]
        assert result["wal_bytes_after"] <= result["wal_bytes_before"]
        assert result["vacuum_run"] is False and result["backup_created"] is False
        assert result["main_file_may_not_shrink"] is True
        assert protected_snapshot(db) == protected_before
        for setup_id in setup_ids:
            assert report_count(db, setup_id) == 5
            assert latest_ids(db, setup_id) == newest_before[setup_id]

        checkpoints = [i for i, sql in enumerate(statements)
                       if sql.upper().startswith("PRAGMA WAL_CHECKPOINT(TRUNCATE)")]
        deletes = [i for i, sql in enumerate(statements)
                   if sql.upper().startswith("DELETE FROM ZF_AGENT_REPORTS")]
        assert len(checkpoints) == 4 and len(deletes) == 3, statements
        assert checkpoints[0] < deletes[0]
        for number, delete in enumerate(deletes):
            later_deletes = deletes[number + 1:number + 2]
            assert any(delete < checkpoint < (later_deletes[0] if later_deletes else len(statements) + 1)
                       for checkpoint in checkpoints)
        assert not any("VACUUM" in sql.upper() for sql in statements)

        messages = [record.getMessage() for record in records]
        assert messages and all(message.startswith("STORAGE_CLEANUP") for message in messages), messages
        summary = next(message for message in messages if "event=summary" in message)
        for required in ("rows_deleted=202", "main_bytes=", "wal_bytes=", "freelist_pages="):
            assert required in summary, summary
        print("BATCH_EVIDENCE " + json.dumps({
            "deleted": result["rows_deleted"], "batches": [b["rows_deleted"] for b in result["batches"]],
            "main_bytes_before": result["main_bytes_before"], "main_bytes_after": result["main_bytes_after"],
            "wal_bytes_before": result["wal_bytes_before"], "wal_bytes_after": result["wal_bytes_after"],
            "freelist_pages_before": result["freelist_pages_before"],
            "freelist_pages_after": result["freelist_pages_after"],
        }, sort_keys=True))
    finally:
        db.conn.set_trace_callback(None)
        db.close()
    print("PASS check_batches_checkpoints_logs_and_protected_tables")


def check_retention_partitions_setup_version_and_timestamp_ties():
    with prune_env("false"):
        db, _path, created, _setup_ids = make_report_db((0,))
        second_version = dict(db.get_setup(SID, 1))
        second_version["setup_version"] = 2
        db.upsert_setup(second_version)
        for version in (1, 2):
            for i in range(12):
                # Pairs share snapshot_ts_ms; id must break the tie deterministically.
                db.record_agent_reports(
                    SID, version, created + i // 2, "test-policy",
                    {"version": version, "i": i}, created + i,
                )
        protected_before = protected_snapshot(db)
        newest_before = {
            version: [row[0] for row in db.conn.execute(
                "SELECT id FROM zf_agent_reports WHERE setup_id=? AND setup_version=? "
                "ORDER BY snapshot_ts_ms DESC, id DESC LIMIT 5", (SID, version),
            ).fetchall()]
            for version in (1, 2)
        }
        result = cleanup.cleanup_agent_reports(db.conn, phase="test_versions_and_ties")
        assert result["ok"] and result["completed"], result
        assert result["rows_before"] == 24 and result["rows_deleted"] == 14
        assert result["rows_after"] == 10
        assert [batch["rows_deleted"] for batch in result["batches"]] == [14]
        assert protected_snapshot(db) == protected_before
        for version in (1, 2):
            remaining = [row[0] for row in db.conn.execute(
                "SELECT id FROM zf_agent_reports WHERE setup_id=? AND setup_version=? "
                "ORDER BY snapshot_ts_ms DESC, id DESC", (SID, version),
            ).fetchall()]
            assert remaining == newest_before[version], (version, remaining, newest_before[version])
        db.close()
    print("PASS check_retention_partitions_setup_version_and_timestamp_ties")


def check_startup_before_migrate_default_on_and_opt_out():
    with prune_env("false"):
        db, path, created, setup_ids = make_report_db((12,))
        db.close()
    statements = []
    migrate_counts = []
    real_connect = db_module.sqlite3.connect
    real_migrate = db_module.ZFDatabase.migrate

    def tracing_connect(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        conn.set_trace_callback(statements.append)
        return conn

    def checking_migrate(self, *args, **kwargs):
        migrate_counts.append(report_count(self, SID))
        return real_migrate(self, *args, **kwargs)

    db_module.sqlite3.connect = tracing_connect
    db_module.ZFDatabase.migrate = checking_migrate
    try:
        with prune_env(None):  # no environment variable: automatic cleanup must be ON
            db = db_module.ZFDatabase(path)
            assert report_count(db, SID) == 5
            assert db.startup_cleanup_result["rows_deleted"] == 7
            db.migrate()
            assert migrate_counts == [5], migrate_counts
            for i in range(7):
                db.record_agent_reports(SID, 1, created + 100 + i, "test", {"i": i}, created + 100 + i)
            assert report_count(db, SID) == 12
            db.close()
    finally:
        db_module.sqlite3.connect = real_connect
        db_module.ZFDatabase.migrate = real_migrate

    deletes = [i for i, sql in enumerate(statements)
               if sql.upper().startswith("DELETE FROM ZF_AGENT_REPORTS")]
    checkpoints = [i for i, sql in enumerate(statements)
                   if sql.upper().startswith("PRAGMA WAL_CHECKPOINT(TRUNCATE)")]
    wal = next(i for i, sql in enumerate(statements) if sql.upper() == "PRAGMA JOURNAL_MODE=WAL;")
    migration = next(i for i, sql in enumerate(statements)
                     if "CREATE TABLE IF NOT EXISTS SCHEMA_MIGRATIONS" in sql.upper())
    assert deletes and checkpoints and checkpoints[0] < deletes[0] < wal < migration, statements

    with prune_env("false"):
        db = ZFDatabase(path)
        assert db.startup_cleanup_result is None
        assert report_count(db, SID) == 12
        db.close()
    with prune_env(None):
        db = ZFDatabase(path)
        assert db.startup_cleanup_result["rows_deleted"] == 7
        assert report_count(db, SID) == 5
        db.close()
    print("PASS check_startup_before_migrate_default_on_and_opt_out")


def check_startup_failure_is_nonfatal():
    path = os.path.join(tempfile.mkdtemp(), "zf.db")
    original = db_module.cleanup_agent_reports

    def fail(*args, **kwargs):
        raise RuntimeError("simulated startup cleanup failure")

    db_module.cleanup_agent_reports = fail
    try:
        with prune_env(None), captured_cleanup_logs() as records:
            db = ZFDatabase(path)
            assert db.startup_cleanup_result["ok"] is False
            db.migrate()
            assert db.schema_version() == 12
            db.close()
    finally:
        db_module.cleanup_agent_reports = original
    messages = [record.getMessage() for record in records]
    failure = next((message for message in messages if "event=error phase=startup" in message), None)
    assert failure and failure.startswith("STORAGE_CLEANUP"), messages
    for required in ("rows_deleted=0", "main_bytes=", "wal_bytes=", "freelist_pages="):
        assert required in failure, failure
    print("PASS check_startup_failure_is_nonfatal")


def check_prune_worker_interval_failure_continuation_and_opt_out():
    async def scenario():
        real_sleep = main.asyncio.sleep
        real_prune = main._zf_prune_once
        try:
            intervals, calls = [], []

            async def fake_sleep(seconds):
                intervals.append(seconds)

            async def fail_then_cancel():
                calls.append("call")
                if len(calls) == 1:
                    raise RuntimeError("simulated periodic failure")
                raise asyncio.CancelledError

            main.asyncio.sleep = fake_sleep
            main._zf_prune_once = fail_then_cancel
            with captured_cleanup_logs() as records:
                with prune_env("true"):
                    try:
                        await main.zf_v6_prune_worker()
                    except asyncio.CancelledError:
                        pass
            assert intervals == [21600, 21600], intervals
            assert len(calls) == 2, "worker must continue after the first cleanup failure"
            failure = next(record.getMessage() for record in records
                           if "event=error phase=periodic_worker" in record.getMessage())
            for required in ("rows_deleted=0", "main_bytes=", "wal_bytes=", "freelist_pages="):
                assert required in failure, failure

            intervals.clear()
            calls.clear()

            async def second_sleep_then_cancel(seconds):
                intervals.append(seconds)
                if len(intervals) == 2:
                    raise asyncio.CancelledError

            async def must_not_run():
                calls.append("unexpected")

            main.asyncio.sleep = second_sleep_then_cancel
            main._zf_prune_once = must_not_run
            with prune_env("false"):
                try:
                    await main.zf_v6_prune_worker()
                except asyncio.CancelledError:
                    pass
            assert intervals == [21600, 21600] and calls == []
        finally:
            main.asyncio.sleep = real_sleep
            main._zf_prune_once = real_prune

    asyncio.run(scenario())
    print("PASS check_prune_worker_interval_failure_continuation_and_opt_out")


def check_periodic_cleanup_does_not_block_event_loop():
    async def scenario():
        started = threading.Event()
        release = threading.Event()
        original = cleanup.cleanup_agent_reports
        previous_config = main._ZF_RUNTIME.get("config")

        def blocking_cleanup(*args, **kwargs):
            started.set()
            assert release.wait(2), "test did not release cleanup"
            return {"ok": True}

        cleanup.cleanup_agent_reports = blocking_cleanup
        main._ZF_RUNTIME["config"] = SimpleNamespace(db_path="unused.db")
        task = None
        try:
            task = asyncio.create_task(main._zf_prune_once())
            assert await asyncio.to_thread(started.wait, 1), "cleanup thread did not start"
            await asyncio.wait_for(asyncio.sleep(0.05), timeout=0.5)
            assert not task.done(), "cleanup should still be running in its thread"
            release.set()
            assert (await asyncio.wait_for(task, 1))["ok"] is True
        finally:
            release.set()
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            cleanup.cleanup_agent_reports = original
            main._ZF_RUNTIME["config"] = previous_config

    asyncio.run(scenario())
    print("PASS check_periodic_cleanup_does_not_block_event_loop")


def usage(percent):
    return {
        "path": "/synthetic/volume", "used_percent": percent,
        "used_mib": 405.0, "total_mib": 500.0, "free_mib": 95.0,
    }


def check_volume_alert_threshold_daily_dedup_and_full_disk():
    async def scenario():
        sent = []

        async def fake_send(text):
            sent.append(text)
            return True

        def failed_writer(path, text):
            raise OSError("database or disk is full")

        def forbidden_save():
            raise AssertionError("volume alert must never call save()")

        day1 = int(datetime(2026, 12, 26, 12, tzinfo=cleanup.TIRANA).timestamp() * 1000)
        day2 = day1 + 86_400_000
        gate = cleanup.DailyAlertGate(
            os.path.join(tempfile.mkdtemp(), "alert.json"), writer=failed_writer,
        )
        real_save = main.save
        previous_db = main._ZF_RUNTIME.get("db")
        previous_error = main._ZF_RUNTIME.get("init_error")
        main.save = forbidden_save
        main._ZF_RUNTIME["db"] = None
        main._ZF_RUNTIME["init_error"] = "database or disk is full"
        try:
            with captured_cleanup_logs() as records:
                assert not await main._zf_volume_alert_check(
                    gate, send_fn=fake_send, now=day1, usage=usage(80.0))
                assert await main._zf_volume_alert_check(
                    gate, send_fn=fake_send, now=day1, usage=usage(80.01))
                assert not await main._zf_volume_alert_check(
                    gate, send_fn=fake_send, now=day1 + 3_600_000, usage=usage(99.0))
                assert await main._zf_volume_alert_check(
                    gate, send_fn=fake_send, now=day2, usage=usage(81.0))
        finally:
            main.save = real_save
            main._ZF_RUNTIME["db"] = previous_db
            main._ZF_RUNTIME["init_error"] = previous_error

        assert len(sent) == 2, sent
        assert all("STORAGE_CLEANUP" in text and "80.01%" in text for text in sent[:1])
        assert all(message.startswith("STORAGE_CLEANUP") for message in
                   (record.getMessage() for record in records))
        assert any("alert state write failed" in record.getMessage() for record in records)

        # When the small state write DOES work, a new gate/process honors the same day.
        path = os.path.join(tempfile.mkdtemp(), "alert.json")
        first = cleanup.DailyAlertGate(path)
        assert first.allows(day1)
        first.mark(day1)
        restarted = cleanup.DailyAlertGate(path)
        assert not restarted.allows(day1 + 3_600_000)
        assert restarted.allows(day2)

        # Threshold comparison uses the exact ratio, not its two-decimal display rounding.
        exact_usage = usage(80.0)
        exact_usage["used_percent_exact"] = 80.001
        exact_gate = cleanup.DailyAlertGate(os.path.join(tempfile.mkdtemp(), "alert.json"))
        assert await main._zf_volume_alert_check(
            exact_gate, send_fn=fake_send, now=day2 + 3_600_000, usage=exact_usage,
        )
        assert len(sent) == 3

        # Valid JSON of the wrong shape is corruption, not a reason to prevent bot startup.
        bad_path = os.path.join(tempfile.mkdtemp(), "alert.json")
        Path(bad_path).write_text("[]", encoding="utf-8")
        with captured_cleanup_logs() as bad_records:
            bad_gate = cleanup.DailyAlertGate(bad_path)
            assert bad_gate.allows(day1)
        assert any("expected JSON object" in record.getMessage() for record in bad_records)

    asyncio.run(scenario())
    print("PASS check_volume_alert_threshold_daily_dedup_and_full_disk")


def check_volume_alert_worker_interval_and_failure_continuation():
    async def scenario():
        real_sleep = main.asyncio.sleep
        real_check = main._zf_volume_alert_check
        intervals, calls = [], []

        async def fake_sleep(seconds):
            intervals.append(seconds)
            if len(intervals) == 2:
                raise asyncio.CancelledError

        async def fail_then_stop(gate):
            calls.append(gate)
            if len(calls) == 1:
                raise RuntimeError("simulated alert failure")

        marker = object()
        main.asyncio.sleep = fake_sleep
        main._zf_volume_alert_check = fail_then_stop
        try:
            try:
                await main.zf_v6_volume_alert_worker(marker)
            except asyncio.CancelledError:
                pass
        finally:
            main.asyncio.sleep = real_sleep
            main._zf_volume_alert_check = real_check
        assert intervals == [cleanup.ALERT_CHECK_INTERVAL_SECONDS] * 2 == [900, 900]
        assert calls == [marker, marker], "worker must continue after an alert failure"

    asyncio.run(scenario())
    print("PASS check_volume_alert_worker_interval_and_failure_continuation")


def check_connection_open_failure_is_contained_and_logged():
    original = cleanup.sqlite3.connect

    def fail_open(*args, **kwargs):
        raise sqlite3.OperationalError("database or disk is full")

    cleanup.sqlite3.connect = fail_open
    try:
        with captured_cleanup_logs() as records:
            for dry_run in (False, True):
                result = cleanup.cleanup_agent_reports(
                    os.path.join(tempfile.mkdtemp(), "unopenable.db"),
                    phase="test_open_failure", dry_run=dry_run,
                )
                assert result["ok"] is False and result["completed"] is False
                assert "database or disk is full" in result["error"]
                assert result["rows_deleted"] == 0 and result["rows_after"] == -1
                assert result["main_bytes_before"] == 0
                assert result["freelist_pages_after"] is None
    finally:
        cleanup.sqlite3.connect = original
    messages = [record.getMessage() for record in records]
    assert len([m for m in messages if "event=error" in m]) == 2, messages
    assert all(message.startswith("STORAGE_CLEANUP") for message in messages)
    for message in (m for m in messages if "event=error" in m):
        for required in ("rows_deleted=0", "main_bytes=", "wal_bytes=", "freelist_pages="):
            assert required in message, message
    print("PASS check_connection_open_failure_is_contained_and_logged")


def check_dry_run_has_no_sidecars_and_refuses_live_wal():
    with prune_env("false"):
        db, path, created, _setup_ids = make_report_db((12,))
        db.close()

    def file_state():
        return {
            suffix: (os.path.exists(path + suffix),
                     os.path.getsize(path + suffix) if os.path.exists(path + suffix) else None)
            for suffix in ("", "-wal", "-shm", "-journal")
        }

    before_files = file_state()
    main_before = Path(path).read_bytes()
    result = cleanup.cleanup_agent_reports(path, phase="test_dry_run", dry_run=True)
    assert result["ok"] and result["completed"], result
    assert result["rows_before"] == result["rows_after"] == 12
    assert result["rows_matching_retention"] == 7 and result["rows_deleted"] == 0
    assert result["checkpoints"] == [] and result["batches"] == []
    assert file_state() == before_files, (before_files, file_state())
    assert Path(path).read_bytes() == main_before
    assert not os.path.exists(path + "-wal") and not os.path.exists(path + "-shm")

    # A live WAL is not silently ignored by immutable mode and is not opened with mode=ro
    # side effects. The caller must close/checkpoint first; automatic cleanup is unaffected.
    with prune_env("false"):
        db = ZFDatabase(path)
        db.record_agent_reports(SID, 1, created + 100, "test", {"live": True}, created + 100)
        before_files = file_state()
        refused = cleanup.cleanup_agent_reports(path, phase="test_live_wal_dry_run", dry_run=True)
        assert not refused["ok"] and "dry run refused" in refused["error"], refused
        assert file_state() == before_files
        assert report_count(db, SID) == 13
        db.close()
    print("PASS check_dry_run_has_no_sidecars_and_refuses_live_wal")


def check_boot_volume_alert_precedes_unified_abort():
    async def scenario():
        events = []
        original_gate = main.zf_storage_cleanup.DailyAlertGate
        original_usage = main.zf_storage_cleanup.volume_usage
        original_alert = main._zf_volume_alert_check
        original_boot = main._get_zf_safe
        original_env = main.env
        previous_config = main._ZF_RUNTIME.get("config")

        class FakeGate:
            def __init__(self, path):
                events.append("gate")

        class BootConfig:
            @property
            def operating_mode(self):
                events.append("unified_abort_check")
                return "UNIFIED_PAPER"

        def fake_usage(_directory, **_kwargs):
            events.append("volume")
            return usage(99.0)

        def fake_boot():
            events.append("db")
            return None, None, "database or disk is full"

        async def fake_alert(gate, **kwargs):
            events.append("alert")
            assert kwargs["usage"]["used_percent"] == 99.0
            return True

        values = {
            "MCP_SECRET": "x" * 20,
            "CTRADER_CLIENT_ID": "test-client",
            "CTRADER_CLIENT_SECRET": "test-secret",
            "CTRADER_ACCESS_TOKEN": "test-access",
            "CTRADER_REFRESH_TOKEN": "test-refresh",
        }
        main.zf_storage_cleanup.DailyAlertGate = FakeGate
        main.zf_storage_cleanup.volume_usage = fake_usage
        main._zf_volume_alert_check = fake_alert
        main._get_zf_safe = fake_boot
        main.env = lambda key, default=None: values.get(key, default)
        main._ZF_RUNTIME["config"] = BootConfig()
        try:
            try:
                await main.main()
                raise AssertionError("existing Unified fail-closed abort must be preserved")
            except SystemExit as exc:
                assert "SQLite initialization failed" in str(exc)
        finally:
            main.zf_storage_cleanup.DailyAlertGate = original_gate
            main.zf_storage_cleanup.volume_usage = original_usage
            main._zf_volume_alert_check = original_alert
            main._get_zf_safe = original_boot
            main.env = original_env
            main._ZF_RUNTIME["config"] = previous_config

        assert events[:4] == ["gate", "volume", "db", "alert"], events
        assert events[4:] and set(events[4:]) == {"unified_abort_check"}, events

    asyncio.run(scenario())
    print("PASS check_boot_volume_alert_precedes_unified_abort")


def check_max_page_count_full_database_and_failure_recovery():
    with prune_env("false"):
        db, _path, created, _setup_ids = make_report_db((205,))
    try:
        db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        cap = int(db.conn.execute("PRAGMA page_count").fetchone()[0])
        db.conn.execute(f"PRAGMA max_page_count={int(cap)}")
        assert int(db.conn.execute("PRAGMA max_page_count").fetchone()[0]) == cap
        try:
            db.record_agent_reports(SID, 1, created + 1000, "test", {"blob": "x" * 2_000_000},
                                    created + 1000)
            raise AssertionError("large insert must fail at PRAGMA max_page_count")
        except sqlite3.Error as exc:
            assert "database or disk is full" in str(exc), exc

        page_count_before = int(db.conn.execute("PRAGMA page_count").fetchone()[0])
        with captured_cleanup_logs() as records:
            result = cleanup.cleanup_agent_reports(db.conn, phase="test_max_page_count")
        assert result["ok"] and result["completed"], result
        assert result["rows_deleted"] == 200 and result["rows_after"] == 5
        assert [batch["rows_deleted"] for batch in result["batches"]] == [100, 100]
        assert len(result["checkpoints"]) == 3
        assert result["freelist_pages_after"] > 0
        assert result["page_count_after"] == page_count_before == cap

        # Freed pages are reusable even while the database remains at its maximum page count.
        db.record_agent_reports(SID, 1, created + 1001, "test", {"after": "reuse"}, created + 1001)
        assert report_count(db, SID) == 6

        # A cleanup error is returned/logged, not raised into the bot; the connection still writes.
        db.conn.execute(
            "CREATE TRIGGER test_fail_cleanup_delete BEFORE DELETE ON zf_agent_reports "
            "BEGIN SELECT RAISE(ABORT, 'simulated cleanup failure'); END"
        )
        with captured_cleanup_logs() as failure_records:
            failed = cleanup.cleanup_agent_reports(db.conn, phase="test_cleanup_failure")
        assert not failed["ok"] and "simulated cleanup failure" in failed["error"], failed
        assert report_count(db, SID) == 6
        db.conn.execute("DROP TRIGGER test_fail_cleanup_delete")
        db.record_agent_reports(SID, 1, created + 1002, "test", {"after": "failure"}, created + 1002)
        assert report_count(db, SID) == 7

        messages = [record.getMessage() for record in records + failure_records]
        assert all(message.startswith("STORAGE_CLEANUP") for message in messages)
        assert any("event=error" in message for message in messages)
        print("MAX_PAGE_COUNT_EVIDENCE " + json.dumps({
            "max_page_count": cap,
            "large_insert_error": "database or disk is full",
            "rows_deleted": result["rows_deleted"],
            "page_count_before": page_count_before,
            "page_count_after": result["page_count_after"],
            "main_bytes_before": result["main_bytes_before"],
            "main_bytes_after": result["main_bytes_after"],
            "wal_bytes_before": result["wal_bytes_before"],
            "wal_bytes_after": result["wal_bytes_after"],
            "freelist_pages_before": result["freelist_pages_before"],
            "freelist_pages_after": result["freelist_pages_after"],
            "small_insert_after_cleanup": "OK",
            "cleanup_failure": failed["error"],
            "small_insert_after_failure": "OK",
        }, sort_keys=True))
    finally:
        db.close()
    print("PASS check_max_page_count_full_database_and_failure_recovery")


if __name__ == "__main__":
    check_batches_checkpoints_logs_and_protected_tables()
    check_retention_partitions_setup_version_and_timestamp_ties()
    check_startup_before_migrate_default_on_and_opt_out()
    check_startup_failure_is_nonfatal()
    check_prune_worker_interval_failure_continuation_and_opt_out()
    check_periodic_cleanup_does_not_block_event_loop()
    check_volume_alert_threshold_daily_dedup_and_full_disk()
    check_volume_alert_worker_interval_and_failure_continuation()
    check_connection_open_failure_is_contained_and_logged()
    check_dry_run_has_no_sidecars_and_refuses_live_wal()
    check_boot_volume_alert_precedes_unified_abort()
    check_max_page_count_full_database_and_failure_recovery()
    print("ALL STORAGE CLEANUP TESTS PASSED")
