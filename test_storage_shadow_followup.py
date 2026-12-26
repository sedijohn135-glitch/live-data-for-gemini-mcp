"""Follow-up regression proofs for bounded policy-shadow diagnostics and storage startup.

Synthetic/temp databases only. No production DATA_DIR, Railway, real Telegram, broker, VACUUM,
backup, merge, deployment, or production deletion is used.

Run: python test_storage_shadow_followup.py
"""
import asyncio
from contextlib import contextmanager
import dataclasses
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
os.environ.setdefault("TELEGRAM_CHAT_ID", "1")

import main  # noqa: E402
import test_storage_bounded_agent_reports as fixtures  # noqa: E402
import test_unified_v6 as tu  # noqa: E402
import zf_v6.db as db_module  # noqa: E402
import zf_v6.unified_authority as authority  # noqa: E402
from zf_v6 import storage_cleanup as cleanup  # noqa: E402
from zf_v6.config import load_config  # noqa: E402
from zf_v6.db import ZFDatabase  # noqa: E402
from zf_v6.market_feed import Tick  # noqa: E402
from zf_v6.unified_authority import UnifiedV6Pipeline  # noqa: E402

SID = fixtures.SID
VER = fixtures.VER


@contextmanager
def environment(**values):
    previous = {key: os.environ.get(key) for key in values}
    try:
        for key, value in values.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


@contextmanager
def captured_cleanup_logs():
    records = []

    class Collector(logging.Handler):
        def emit(self, record):
            records.append(record)

    logger = logging.getLogger("storage_cleanup")
    handler = Collector()
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        yield records
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)


def outcome_evidence(out):
    """Authoritative decision/gate/emission evidence; diagnostic row counts are excluded."""
    return {
        "decision": out.final_decision,
        "engine_status": out.engine_status,
        "setup_valid": out.setup_valid,
        "confirmation_complete": out.confirmation_complete,
        "execution_valid": out.execution_valid,
        "zero_float_status": out.zero_float_status,
        "gates": out.gate_matrix,
        "blocking_reasons": out.blocking_reasons,
        "inspector": out.inspector_result,
        "should_enqueue_outbox": out.should_enqueue_outbox,
        "should_emit_live": out.should_emit_live,
        "telegram_text": out.telegram_text,
    }


def run_watching_100(*, force_every_write):
    """Run the reported consolidated/WATCHING shape with old or new persistence policy."""
    cfg = dataclasses.replace(fixtures.PAPER_CFG, agent_policy="consolidated")
    db = ZFDatabase(":memory:")
    pipe = UnifiedV6Pipeline(db, cfg)
    contract = fixtures.model1_contract()
    created = int(datetime.fromisoformat(contract["identity"]["created_at"]).timestamp() * 1000)
    pipe.register_contract(contract, fixtures.XAU, created)
    bars = fixtures.neutral_bars(created)
    evidence = []
    for k in range(100):
        now = created + 20 * 60_000 + k * 200
        tick = Tick.from_raw("XAUUSD", "2650.00", "2650.10", now, now, k + 1)
        out = pipe.evaluate(
            SID, VER, tick=tick, raw_bars_by_tf=bars, connected=True, now_ms=now,
            news_events=[], spread_baseline=1.0, persist=True,
        )
        evidence.append(outcome_evidence(out))
    payload_avg = db.conn.execute(
        "SELECT avg(length(CAST(feature_snapshot_json AS BLOB)) + "
        "length(CAST(reasons_json AS BLOB))) FROM zf_agent_policy_shadow"
    ).fetchone()[0]
    result = {
        "evidence": evidence,
        "shadow_rows": db.count_agent_policy_shadow(),
        "report_rows": db.conn.execute("SELECT count(*) FROM zf_agent_reports").fetchone()[0],
        "outbox": db.list_outbox(),
        "signals": db.list_signals(),
        "payload_avg": payload_avg,
        "state": json.loads(db.get_setup(SID, VER)["state_json"]),
    }
    db.close()
    return result


def check_1_reproduction_and_watch_coalescing():
    # Read the real environment parser, not just a dataclass override.
    with environment(ZF_V6_AGENT_POLICY="consolidated", ZF_V6_PRUNE_REPORTS="false"):
        assert load_config().agent_policy == "consolidated"
        original = authority.should_record_agent_policy_shadow
        authority.should_record_agent_policy_shadow = lambda *args, **kwargs: True
        try:
            old = run_watching_100(force_every_write=True)
        finally:
            authority.should_record_agent_policy_shadow = original
        new = run_watching_100(force_every_write=False)

    assert old["shadow_rows"] == 100, old["shadow_rows"]  # independent old-policy reproduction
    assert old["report_rows"] == new["report_rows"] == 1
    assert new["shadow_rows"] == 1, new["shadow_rows"]
    assert new["state"]["agent_policy_shadow_writes"] == 1
    # Every authoritative result is exactly unchanged across all 100 ticks.
    assert new["evidence"] == old["evidence"]
    assert all(item["decision"] == "WAIT" and item["engine_status"] == "WATCHING"
               for item in new["evidence"])
    assert new["outbox"] == old["outbox"] and new["signals"] == old["signals"]
    print("SHADOW_REPRO_AB " + json.dumps({
        "ticks": 100, "old_shadow_rows": old["shadow_rows"], "new_shadow_rows": new["shadow_rows"],
        "report_rows": new["report_rows"],
        "old_avg_feature_plus_reasons_bytes": round(old["payload_avg"] or 0, 1),
        "decision_gate_emission_evidence_identical": True,
    }, sort_keys=True))
    print("PASS check_1_reproduction_and_watch_coalescing")


def shadow_signature(**overrides):
    kwargs = {
        "decision": "WAIT", "engine_status": "WATCHING", "zero_float_status": "PENDING",
        "legacy_decision": "WAIT", "legacy_engine_status": "WATCHING",
        "proposed_decision": "WAIT", "policy_mode": "consolidated",
        "blocking_reasons": ["U05_FEED=FAIL: STALE_M1_CANDLES(1200ms>180000ms)"],
        "policy_reasons": ["consolidated gate pending (1)"], "promotion": None,
    }
    kwargs.update(overrides)
    return authority.agent_policy_shadow_decision_signature(**kwargs)


def run_enter_now(*, force_every_write):
    contract = tu.scenario_a_short(dynamic_opp_fvg=True)
    bars = tu.synth_btc_short_bars(with_opp_fvg=True, opp_fvg_inverted=True)
    cfg = dataclasses.replace(tu.PAPER_CFG, agent_policy="consolidated")
    out, db, _pipe = tu.eval_pipe(
        contract, bars, bid="47062.41", ask="47072.41", cfg=cfg, news_events=[],
    )
    result = {
        "evidence": outcome_evidence(out), "outbox": db.list_outbox(),
        "signals": db.list_signals(), "shadow_rows": db.count_agent_policy_shadow(),
    }
    db.close()
    return result


def check_2_transitions_heartbeat_and_enter_now_unchanged():
    heartbeat = authority.AGENT_POLICY_SHADOW_HEARTBEAT_MS
    assert heartbeat == 15 * 60 * 1000
    base = shadow_signature()
    # Numeric-only volatile evidence is normalized; every decision/status/reason category is not.
    assert base == shadow_signature(
        blocking_reasons=["U05_FEED=FAIL: STALE_M1_CANDLES(999999ms>180000ms)"],
        policy_reasons=["consolidated gate pending (999)"],
    )
    for change in (
        {"decision": "ENTER NOW"}, {"engine_status": "CONFIRMED_AWAITING_ENTRY"},
        {"zero_float_status": "PASS"}, {"legacy_decision": "AVOID"},
        {"legacy_engine_status": "INVALIDATED"}, {"proposed_decision": "ENTER NOW"},
        {"policy_mode": "shadow"},
        {"blocking_reasons": ["U09_OBJECTIVE=FAIL: scenario objective SSL already hit"]},
        {"policy_reasons": ["a different reason category"]},
        {"promotion": {"from": "WAIT", "to": "ENTER NOW"}},
        {"consolidated_evaluation": {"decision": "ENTER NOW", "required_gates_passed": 28}},
    ):
        assert shadow_signature(**change) != base, change

    state = {}
    assert authority.should_record_agent_policy_shadow(state, base, 1000) is True
    state = {"agent_policy_shadow_sig": base, "agent_policy_shadow_ts_ms": 1000}
    assert authority.should_record_agent_policy_shadow(state, base, 1000 + heartbeat - 1) is False
    assert authority.should_record_agent_policy_shadow(state, base, 1000 + heartbeat) is True
    assert authority.should_record_agent_policy_shadow(state, shadow_signature(decision="AVOID"), 1001) is True

    # Actual pipeline: a reason transition writes immediately, an unchanged tick does not,
    # and the exact 15-minute boundary writes a heartbeat with the SAME signature.
    with environment(ZF_V6_PRUNE_REPORTS="false"):
        cfg = dataclasses.replace(fixtures.PAPER_CFG, agent_policy="consolidated")
        db = ZFDatabase(":memory:")
        pipe = UnifiedV6Pipeline(db, cfg)
        contract = fixtures.model1_contract()
        created = int(datetime.fromisoformat(contract["identity"]["created_at"]).timestamp() * 1000)
        pipe.register_contract(contract, fixtures.XAU, created)
        bars = fixtures.neutral_bars(created)
        start = created + 20 * 60_000
        points = (
            (start, True), (start + 200, False), (start + 400, False),
            (start + 200 + heartbeat, False),
        )
        signatures = []
        for sequence, (now, connected) in enumerate(points, 1):
            out = pipe.evaluate(
                SID, VER, tick=Tick.from_raw("XAUUSD", "2650.00", "2650.10", now, now, sequence),
                raw_bars_by_tf=bars, connected=connected, now_ms=now,
                news_events=[], spread_baseline=1.0, persist=True,
            )
            assert out.final_decision == "WAIT" and out.engine_status == "WATCHING"
            current = json.loads(db.get_setup(SID, VER)["state_json"])
            signatures.append(current["agent_policy_shadow_sig"])
            expected_rows = (1, 2, 2, 3)[sequence - 1]
            assert db.count_agent_policy_shadow() == expected_rows, sequence
            assert current["agent_policy_shadow_writes"] == expected_rows
        assert signatures[0] != signatures[1]
        assert signatures[1] == signatures[2] == signatures[3]
        db.close()

    # Canonical ENTER NOW fixture: old versus new persistence has identical gates and emission.
    with environment(ZF_V6_PRUNE_REPORTS="false"):
        original = authority.should_record_agent_policy_shadow
        authority.should_record_agent_policy_shadow = lambda *args, **kwargs: True
        try:
            old = run_enter_now(force_every_write=True)
        finally:
            authority.should_record_agent_policy_shadow = original
        new = run_enter_now(force_every_write=False)
    assert old["evidence"]["decision"] == new["evidence"]["decision"] == "ENTER NOW"
    assert new["evidence"]["should_enqueue_outbox"] is True
    assert new["evidence"]["should_emit_live"] is False  # paper double guard remains unchanged
    assert new["evidence"] == old["evidence"]
    assert new["outbox"] == old["outbox"] and len(new["outbox"]) == 1
    assert new["signals"] == old["signals"] and len(new["signals"]) == 1
    assert new["shadow_rows"] == old["shadow_rows"] == 1
    print("PASS check_2_transitions_heartbeat_and_enter_now_unchanged")


def insert_shadow(db, setup_id, version, created_at_ms, sequence, pad="x" * 128):
    db.record_agent_policy_shadow({
        "shadow_id": f"SHADOW:{setup_id}:v{version}:{created_at_ms}:{sequence}",
        "setup_id": setup_id, "setup_version": version, "symbol": "XAUUSD", "side": "SHORT",
        "snapshot_id": f"SNAP:{sequence}", "cycle_id": f"CYCLE:{sequence}",
        "policy_mode": "consolidated", "policy_version": "test", "registry_version": "test",
        "rollback_flag": "ZF_V6_AGENT_POLICY", "legacy_decision": "WAIT",
        "legacy_engine_status": "WATCHING", "proposed_decision": "WAIT", "decision_changed": 0,
        "gate_differences_json": "[]", "reasons_json": json.dumps(["same reason", sequence]),
        "blocks_classified_json": "[]", "hard_blocks_lost_json": "[]", "unexplained_json": "[]",
        "advisory_veto_removals_json": "[]", "counterfactual_decision": "WAIT",
        "counterfactual_would_relax": 0, "would_remove_vetoes_json": "[]",
        "emission_allowed": 0, "feature_snapshot_json": json.dumps({"sequence": sequence, "pad": pad}),
        "telegram_sends": 0, "created_at_ms": created_at_ms,
    })


def table_snapshot(db, excluded):
    names = [row[0] for row in db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()]
    result = {}
    for name in names:
        if name in excluded:
            continue
        quoted = name.replace('"', '""')
        result[name] = [tuple(row) for row in db.conn.execute(f'SELECT * FROM "{quoted}"').fetchall()]
    return result


def check_3_shadow_retention_partition_and_reader_audit():
    with environment(ZF_V6_PRUNE_REPORTS="false"):
        db, pipe, _contract, created = fixtures.registered_pipe(":memory:")
        for version in (1, 2):
            contract = fixtures.model1_contract("SETUP-A")
            contract["identity"]["setup_version"] = version
            pipe.register_contract(contract, fixtures.XAU, created)
        # A has two versions: shadow must share five slots across BOTH, unlike reports.
        for version, count in ((1, 7), (2, 6)):
            for i in range(count):
                insert_shadow(db, "SETUP-A", version, 1000 + i // 2, f"A-{version}-{i}")
        for i in range(8):
            insert_shadow(db, "SETUP-B", 1, 2000 + i // 2, f"B-{i}")
        for version in (1, 2):
            for i in range(6):
                db.record_agent_reports("SETUP-A", version, 1000 + i, "test", {"i": i}, 1000 + i)
        protected_before = table_snapshot(db, {"zf_agent_reports", "zf_agent_policy_shadow"})
        expected_shadow = {}
        for setup_id in ("SETUP-A", "SETUP-B"):
            expected_shadow[setup_id] = [row[0] for row in db.conn.execute(
                "SELECT shadow_id FROM zf_agent_policy_shadow WHERE setup_id=? "
                "ORDER BY created_at_ms DESC, rowid DESC LIMIT 5", (setup_id,),
            ).fetchall()]
        result = cleanup.cleanup_agent_reports(
            db.conn, phase="test_shadow_retention", table="zf_agent_policy_shadow",
        )
        assert result["ok"] and result["completed"], result
        assert result["retention_partition"] == ["setup_id"]
        assert result["timestamp_column"] == "created_at_ms"
        assert result["rows_before"] == 21 and result["rows_deleted"] == 11
        assert result["rows_after"] == 10
        assert all(batch["rows_deleted"] <= 100 for batch in result["batches"])
        assert all(point["mode"] == "TRUNCATE" and not point["busy"]
                   for point in result["checkpoints"])
        for setup_id, expected in expected_shadow.items():
            remaining = [row[0] for row in db.conn.execute(
                "SELECT shadow_id FROM zf_agent_policy_shadow WHERE setup_id=? "
                "ORDER BY created_at_ms DESC, rowid DESC", (setup_id,),
            ).fetchall()]
            assert remaining == expected and len(remaining) == 5
        assert db.conn.execute(
            "SELECT count(*) FROM zf_agent_policy_shadow WHERE setup_id='SETUP-A'"
        ).fetchone()[0] == 5  # not ten: setup_version is intentionally absent
        assert db.conn.execute("SELECT count(*) FROM zf_agent_reports").fetchone()[0] == 12
        assert table_snapshot(db, {"zf_agent_reports", "zf_agent_policy_shadow"}) == protected_before

        # Reports keep their original (setup_id, setup_version) partition and do not touch shadow.
        shadow_before = [tuple(row) for row in db.conn.execute(
            "SELECT * FROM zf_agent_policy_shadow ORDER BY rowid"
        ).fetchall()]
        report_result = cleanup.cleanup_agent_reports(db.conn, phase="test_report_partition")
        assert report_result["retention_partition"] == ["setup_id", "setup_version"]
        assert report_result["rows_after"] == 10  # five for EACH version
        assert [tuple(row) for row in db.conn.execute(
            "SELECT * FROM zf_agent_policy_shadow ORDER BY rowid"
        ).fetchall()] == shadow_before
        try:
            cleanup.cleanup_agent_reports(db.conn, table="zf_signals")
            raise AssertionError("protected signal table must be refused")
        except ValueError as exc:
            assert "refusing to prune" in str(exc)
        db.close()

    # Production signal/emission modules have no shadow reader. The new dedup reads setup
    # state_json bookkeeping, not zf_agent_policy_shadow; diagnostic DB methods remain separate.
    for module in ("emission_authority.py", "outbox.py", "post_signal.py",
                   "lifecycle_notify.py", "engine.py"):
        text = (Path("zf_v6") / module).read_text(encoding="utf-8")
        assert "list_agent_policy_shadow" not in text, module
        assert "count_agent_policy_shadow" not in text, module
        assert "agent_policy_shadow_summary" not in text, module
        assert "FROM zf_agent_policy_shadow" not in text, module

    # Explicit plan and large interleaved-history proof for the cross-version victim query.
    with environment(ZF_V6_PRUNE_REPORTS="false"):
        large = ZFDatabase(":memory:")
        large.migrate()
        large.conn.execute("BEGIN")
        for i in range(20_000):
            for version in (1, 2):
                insert_shadow(large, "LARGE", version, 1000 + i * 2 + version, i * 2 + version)
        large.conn.execute("COMMIT")
        plan = [row[3] for row in large.conn.execute(
            "EXPLAIN QUERY PLAN " + cleanup._victim_select("zf_agent_policy_shadow"), (4, 100),
        ).fetchall()]
        assert any(detail.startswith("SEARCH newer USING") and "INDEX" in detail
                   for detail in plan), plan
        assert not any(detail.startswith("SCAN newer") for detail in plan), plan
        progress_calls = [0]

        def progress():
            progress_calls[0] += 1
            return 0

        large.conn.set_progress_handler(progress, 1000)
        started = time.monotonic()
        victims = large.conn.execute(
            cleanup._victim_select("zf_agent_policy_shadow"), (4, 100),
        ).fetchall()
        elapsed = time.monotonic() - started
        large.conn.set_progress_handler(None, 1000)
        assert len(victims) == 100
        assert progress_calls[0] < 250, (progress_calls[0], plan)  # <250k VM opcodes
        assert elapsed < 5.0, elapsed
        print("LARGE_HISTORY_QUERY_EVIDENCE " + json.dumps({
            "rows": 40_000, "versions": 2, "victims": len(victims),
            "vm_opcodes_approx": progress_calls[0] * 1000,
            "seconds": round(elapsed, 5), "plan": plan,
        }, sort_keys=True))
        large.close()
    print("PASS check_3_shadow_retention_partition_and_reader_audit")


def check_4_bounded_startup_background_and_health_responsiveness():
    initial_rows = 2005
    expected_foreground = initial_rows - 100

    async def scenario(path):
        started = threading.Event()
        release = threading.Event()
        real_cleanup = db_module.cleanup_agent_reports
        foreground = []

        def controlled_cleanup(*args, **kwargs):
            phase = kwargs.get("phase")
            if phase == "startup":
                foreground.append(kwargs)
                return real_cleanup(*args, **kwargs)
            if phase == "startup_background":
                started.set()
                assert release.wait(5), "test did not release background cleanup"
                return real_cleanup(*args, **kwargs)
            return real_cleanup(*args, **kwargs)

        db_module.cleanup_agent_reports = controlled_cleanup
        previous_runtime = {key: main._ZF_RUNTIME.get(key)
                            for key in ("db", "engine", "config", "init_error")}
        db = None
        try:
            with environment(ZF_V6_PRUNE_REPORTS="true"):
                before = time.monotonic()
                db = ZFDatabase(path)  # must return while the background cleanup is blocked
                startup_elapsed = time.monotonic() - before
            assert startup_elapsed < 2.0, startup_elapsed
            assert len(foreground) == 2
            assert all(call.get("max_batches") == cleanup.STARTUP_MAX_BATCHES_PER_TABLE == 1
                       for call in foreground)
            assert all(len(result["batches"]) <= 1
                       for result in db.startup_cleanup_results.values())
            assert all(result["background_required"]
                       for result in db.startup_cleanup_results.values())
            # One foreground batch deletes 100; the blocked remainder stays untouched.
            assert db.conn.execute("SELECT count(*) FROM zf_agent_reports").fetchone()[0] == expected_foreground
            assert db.count_agent_policy_shadow() == expected_foreground
            assert await asyncio.to_thread(started.wait, 1), "background cleanup did not start"
            assert not db.wait_for_startup_cleanup(0)

            cfg = dataclasses.replace(
                tu.PAPER_CFG, db_path=path, db_path_source="ZF_V6_DB_PATH",
            )
            engine = UnifiedV6Pipeline(db, cfg)
            main._ZF_RUNTIME.update({"db": db, "engine": engine, "config": cfg, "init_error": None})
            health_started = time.monotonic()
            response = await asyncio.wait_for(main.health(None), timeout=0.5)
            health_elapsed = time.monotonic() - health_started
            assert response.status_code == 200
            assert json.loads(response.body)["status"] == "ok"
            assert health_elapsed < 0.5 and not db.wait_for_startup_cleanup(0)

            release.set()
            assert await asyncio.to_thread(db.wait_for_startup_cleanup, 5)
            assert db.conn.execute("SELECT count(*) FROM zf_agent_reports").fetchone()[0] == 5
            assert db.count_agent_policy_shadow() == 5
            assert all(result["ok"] and result["completed"]
                       for result in db.startup_background_cleanup_results.values())
            print("STARTUP_HEALTH_EVIDENCE " + json.dumps({
                "foreground_batches_per_table": 1,
                "initial_rows_per_table": initial_rows,
                "rows_after_foreground_per_table": expected_foreground,
                "rows_after_background_per_table": 5,
                "startup_seconds": round(startup_elapsed, 4),
                "health_seconds_while_background_blocked": round(health_elapsed, 4),
            }, sort_keys=True))
        finally:
            release.set()
            if db is not None:
                await asyncio.to_thread(db.wait_for_startup_cleanup, 5)
                db.close()
            db_module.cleanup_agent_reports = real_cleanup
            main._ZF_RUNTIME.update(previous_runtime)

    path = os.path.join(tempfile.mkdtemp(), "startup.db")
    with environment(ZF_V6_PRUNE_REPORTS="false"):
        db, _pipe, _contract, _created = fixtures.registered_pipe(path)
        for i in range(initial_rows):
            db.record_agent_reports(SID, VER, 1000 + i, "test", {"i": i}, 1000 + i)
            insert_shadow(db, SID, VER, 1000 + i, i)
        db.close()
    asyncio.run(scenario(path))
    print("PASS check_4_bounded_startup_background_and_health_responsiveness")


class FakeFreelistConnection:
    def __init__(self, pages, page_size=4096, error=None):
        self.pages = pages
        self.page_size = page_size
        self.error = error

    def execute(self, sql):
        if self.error:
            raise self.error
        value = self.page_size if "page_size" in sql else self.pages
        return SimpleNamespace(fetchone=lambda: (value,))


def check_5_freelist_adjusted_volume_alert():
    directory = tempfile.mkdtemp()
    real_statvfs = cleanup.os.statvfs
    # 1000 blocks: raw used=900 (90%), raw available=100 (10%).
    cleanup.os.statvfs = lambda _path: SimpleNamespace(
        f_frsize=4096, f_blocks=1000, f_bfree=100, f_bavail=100,
    )
    try:
        # 150 freed pages = 15% of the volume: effective usage is 75%, so no 80% alert.
        below = cleanup.volume_usage(directory, conn=FakeFreelistConnection(150))
        assert below["filesystem_used_percent_exact"] == 90.0
        assert below["used_percent_exact"] == 75.0
        assert below["sqlite_freelist_bytes"] == 150 * 4096
        assert below["used_bytes"] == below["filesystem_used_bytes"] - 150 * 4096
        assert below["free_bytes"] == below["filesystem_free_bytes"] + 150 * 4096

        # Only 50 free pages = 5%: effective usage is 85%, so the direct alert is sent.
        above = cleanup.volume_usage(directory, conn=FakeFreelistConnection(50))
        assert above["used_percent_exact"] == 85.0
        sent = []

        async def fake_send(text):
            sent.append(text)
            return True

        async def alerts():
            gate = cleanup.DailyAlertGate(os.path.join(tempfile.mkdtemp(), "alert.json"))
            now = int(datetime(2026, 12, 26, 12, tzinfo=cleanup.TIRANA).timestamp() * 1000)
            assert not await main._zf_volume_alert_check(
                gate, send_fn=fake_send, now=now, usage=below,
            )
            assert await main._zf_volume_alert_check(
                gate, send_fn=fake_send, now=now + 1000, usage=above,
            )

        asyncio.run(alerts())
        assert len(sent) == 1 and "85.00%" in sent[0]
        assert "SQLite freelist" in sent[0]
        assert "zf_agent_reports" in sent[0] and "zf_agent_policy_shadow" in sent[0]

        # Freelist read failure falls back to truthful raw usage instead of blocking alerts.
        broken = cleanup.volume_usage(
            directory, conn=FakeFreelistConnection(0, error=sqlite3.OperationalError("read failed")),
        )
        assert broken["used_percent_exact"] == 90.0
        assert "read failed" in broken["freelist_error"]

        # Path fallback is sidecar-free: immutable only with no WAL/journal, refusal otherwise.
        plain_path = os.path.join(tempfile.mkdtemp(), "plain.db")
        plain = sqlite3.connect(plain_path)
        plain.execute("CREATE TABLE evidence (value TEXT)")
        plain.executemany("INSERT INTO evidence VALUES (?)", [("x" * 1000,)] * 100)
        plain.execute("DELETE FROM evidence")
        plain.commit()
        plain.close()
        before_files = {suffix: os.path.getsize(plain_path + suffix)
                        for suffix in ("", "-wal", "-shm", "-journal")
                        if os.path.exists(plain_path + suffix)}
        stats = cleanup._sqlite_freelist_stats(plain_path)
        assert stats["freelist_pages"] > 0 and "error" not in stats, stats
        after_files = {suffix: os.path.getsize(plain_path + suffix)
                       for suffix in ("", "-wal", "-shm", "-journal")
                       if os.path.exists(plain_path + suffix)}
        assert after_files == before_files

        live_path = os.path.join(tempfile.mkdtemp(), "live.db")
        live = sqlite3.connect(live_path)
        live.execute("PRAGMA journal_mode=WAL")
        live.execute("CREATE TABLE evidence (value TEXT)")
        live.execute("INSERT INTO evidence VALUES ('live')")
        live.commit()
        assert os.path.getsize(live_path + "-wal") > 0
        before_files = {suffix: os.path.getsize(live_path + suffix)
                        for suffix in ("", "-wal", "-shm", "-journal")
                        if os.path.exists(live_path + suffix)}
        refused = cleanup._sqlite_freelist_stats(live_path)
        assert refused["freelist_pages"] is None and "refused" in refused["error"]
        after_files = {suffix: os.path.getsize(live_path + suffix)
                       for suffix in ("", "-wal", "-shm", "-journal")
                       if os.path.exists(live_path + suffix)}
        assert after_files == before_files
        live.close()
        print("FREELIST_ALERT_EVIDENCE " + json.dumps({
            "raw_percent": below["filesystem_used_percent_exact"],
            "freelist_pages": below["sqlite_freelist_pages"],
            "adjusted_percent_below": below["used_percent_exact"],
            "adjusted_percent_above": above["used_percent_exact"],
            "alerts_sent": len(sent),
        }, sort_keys=True))
    finally:
        cleanup.os.statvfs = real_statvfs
    print("PASS check_5_freelist_adjusted_volume_alert")


def check_6_startup_logs_row_count_for_every_table():
    with environment(ZF_V6_PRUNE_REPORTS="false"):
        db, _pipe, _contract, _created = fixtures.registered_pipe(":memory:")
        db.record_agent_reports(SID, VER, 1000, "test", {"i": 1}, 1000)
        insert_shadow(db, SID, VER, 1000, 1)
        with captured_cleanup_logs() as records:
            db.migrate()  # every open logs counts, even when no migration is pending
        names = [row[0] for row in db.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()]
        assert set(db.startup_table_row_counts) == set(names)
        messages = [record.getMessage() for record in records]
        for name in names:
            quoted = name.replace('"', '""')
            expected = int(db.conn.execute(f'SELECT count(*) FROM "{quoted}"').fetchone()[0])
            assert db.startup_table_row_counts[name] == expected, name
            required = f"event=startup_table_count table={name} rows={expected}"
            assert any(required in message for message in messages), (name, required)
        assert db.startup_table_row_counts["zf_agent_reports"] == 1
        assert db.startup_table_row_counts["zf_agent_policy_shadow"] == 1
        db.close()
    print("PASS check_6_startup_logs_row_count_for_every_table")


if __name__ == "__main__":
    check_1_reproduction_and_watch_coalescing()
    check_2_transitions_heartbeat_and_enter_now_unchanged()
    check_3_shadow_retention_partition_and_reader_audit()
    check_4_bounded_startup_background_and_health_responsiveness()
    check_5_freelist_adjusted_volume_alert()
    check_6_startup_logs_row_count_for_every_table()
    print("ALL STORAGE SHADOW FOLLOW-UP TESTS PASSED")
