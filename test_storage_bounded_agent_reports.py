"""Task 23 — Unified v6.1 storage: unbounded producer, truthful storage errors, read-only diagnostic.

Deterministic SYNTHETIC fixtures only. Zero production access, zero production writes, zero real
Telegram, zero live broker calls, zero order code, zero production data deletion.

Covers:
(a) the unbounded `zf_agent_reports` producer is bounded: repeated evaluations of an unchanged
    market picture no longer insert one ~17 KB row per setup per tick, while the first snapshot
    and every REAL decision-relevant transition are still recorded immediately, and a bounded
    heartbeat still writes periodically;
(b) the evaluation producer itself never deletes snapshot rows (all setup/contract/audit/dedup
    state preserved); separate automatic retention is covered by test_storage_cleanup.py;
(c) `sqlite3.OperationalError` (e.g. "database or disk is full") is reported as
    STORAGE_ERROR / stage "persistence" - never INVALID_REQUEST / contract_validation;
(d) the persistence statement is truthful and matches DB ground truth in all three cases:
    row absent -> registered false; row committed -> registered true and "this request DID
    persist"; committed state UNREADABLE -> registered "UNKNOWN" and never "nothing was stored";
(e) genuine contract validation errors still report INVALID_REQUEST / contract_validation with
    their exact dotted field paths (no regression from the storage classification);
(f) the storage diagnostic is strictly read-only and correctly identifies the producer;
(g) the retention helper is dry-run by default and REFUSES every protected table.

Run: python test_storage_bounded_agent_reports.py
"""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
from datetime import datetime
from decimal import Decimal

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
os.environ.setdefault("TELEGRAM_CHAT_ID", "1")

import main                                                       # noqa: E402
import test_main as tm                                           # noqa: E402
import test_unified_v6 as tu                                     # noqa: E402
import test_watch_v6_validation_errors as tv                    # noqa: E402
from confirmation import state as cstate                         # noqa: E402
from mcp import Client                                           # noqa: E402
from zf_v6.config import ZFConfig                                # noqa: E402
from zf_v6.db import ZFDatabase                                  # noqa: E402
from zf_v6.decimal_utils import SymbolSpec                       # noqa: E402
from zf_v6.market_feed import MIN_MS, Tick                       # noqa: E402
from zf_v6.standard_profile import standard_displacement_definition  # noqa: E402
from zf_v6.storage_report import (                               # noqa: E402
    PROTECTED_TABLES,
    backup_database,
    checkpoint_wal,
    prune_agent_reports,
    storage_report,
)
from zf_v6.unified_authority import (                            # noqa: E402
    AGENT_REPORT_HEARTBEAT_MS,
    UnifiedV6Pipeline,
    agent_report_decision_signature,
    normalize_reason_for_signature,
    should_record_agent_report,
)

XAU = SymbolSpec.from_digits("XAUUSD", 2, pip_position=1, tick_size="0.01")
PAPER_CFG = ZFConfig(mode="paper", live_enter_now_enabled=False, paper_dev_profile="paper_c01_c14",
                     require_news_calendar=True, require_spread_baseline=False)
SID, VER = "XAUUSD-20261223-1001-A-SHORT", 1


# --------------------------------------------------------------------------------------
# fixtures
# --------------------------------------------------------------------------------------
def model1_contract(setup_id=SID):
    c = tv.model1_xauusd_short()
    c["identity"]["setup_id"] = setup_id
    c["collection_requirements"]["displacement_definition"] = standard_displacement_definition(
        "XAUUSD", primary_entry_model=1)
    return c


def neutral_bars(base_ms):
    return {
        "M1": [tu.mk_bar("M1", base_ms, -(20 - i), 2650, 2651, 2649, 2650) for i in range(20)],
        "M5": [tu.mk_bar("M5", base_ms, -5 * (20 - i), 2650, 2651, 2649, 2650) for i in range(20)],
        "M15": [tu.mk_bar("M15", base_ms, -15 * (20 - i), 2650, 2651, 2649, 2650) for i in range(20)],
        "H1": [tu.mk_bar("H1", base_ms, -60 * (12 - i), 2650, 2651, 2649, 2650) for i in range(10)],
        "H4": [tu.mk_bar("H4", base_ms, -240 * (10 - i), 2650, 2651, 2649, 2650) for i in range(8)],
        "D1": [tu.mk_bar("D1", base_ms, -1440 * (5 - i), 2650, 2651, 2649, 2650) for i in range(4)],
    }


def registered_pipe(db_path=None, setup_id=SID):
    db = ZFDatabase(db_path or ":memory:")
    db.migrate(0)
    pipe = UnifiedV6Pipeline(db, PAPER_CFG)
    c = model1_contract(setup_id)
    created = int(datetime.fromisoformat(c["identity"]["created_at"]).timestamp() * 1000)
    pipe.register_contract(c, XAU, created)
    return db, pipe, c, created


def agent_rows(db):
    return db.conn.execute("SELECT count(*) FROM zf_agent_reports").fetchone()[0]


def setup_state(db, setup_id=SID):
    return json.loads(db.get_setup(setup_id, VER)["state_json"])


# --------------------------------------------------------------------------------------
# (a) the unbounded producer is bounded, transitions and heartbeat still recorded
# --------------------------------------------------------------------------------------
def check_a_producer_is_bounded_but_transitions_preserved():
    db, pipe, _c, created = registered_pipe()
    bars = neutral_bars(created)
    now = created + 20 * MIN_MS
    # 1) the FIRST evaluation writes exactly one snapshot
    for k in range(50):
        now += 200
        tick = Tick.from_raw("XAUUSD", "2650.00", "2650.10", now, now, k + 1)
        pipe.evaluate(SID, VER, tick=tick, raw_bars_by_tf=bars, connected=True, now_ms=now,
                      news_events=[], spread_baseline=1.0, persist=True)
    assert agent_rows(db) == 1, f"50 unchanged ticks must write 1 snapshot, got {agent_rows(db)}"
    st = setup_state(db)
    assert st.get("agent_report_sig") and isinstance(st.get("agent_report_ts_ms"), int)
    assert st.get("agent_report_count") == 1
    # the blocking reasons are still stored VERBATIM (with real millisecond counters)
    assert any("ms>" in r for r in st["blocking_reasons"]), st["blocking_reasons"][:2]

    # 2) a REAL decision-relevant transition is snapshotted IMMEDIATELY (never missed)
    before = agent_rows(db)
    m1 = bars["M1"] + [tu.mk_bar("M1", created, 1, 2650, 2662, 2649, 2651)]  # changes feed picture
    now += 200
    tick = Tick.from_raw("XAUUSD", "2650.00", "2650.10", now, now, 500)
    out = pipe.evaluate(SID, VER, tick=tick,
                        raw_bars_by_tf={**bars, "M1": m1}, connected=True, now_ms=now,
                        news_events=[], spread_baseline=1.0, persist=True)
    after_transition = agent_rows(db)
    sig_changed = setup_state(db)["agent_report_sig"] != st["agent_report_sig"]
    if sig_changed:                       # if the market picture really changed, it was captured
        assert after_transition == before + 1, (before, after_transition)
    # deterministic proof of the transition rule itself
    s0 = {"gate_matrix": {"G": {"status": "PENDING"}}, "blocking_reasons": [], "last_trap_phase": "ENGINEERING"}
    sig0 = agent_report_decision_signature(s0, "WATCHING", False, False, False, "PENDING")
    assert should_record_agent_report({}, sig0, 1000) is True                    # first snapshot
    st1 = {"agent_report_sig": sig0, "agent_report_ts_ms": 1000}
    assert should_record_agent_report(st1, sig0, 1200) is False                  # unchanged -> skip
    s2 = {"gate_matrix": {"G": {"status": "PASS"}}, "blocking_reasons": [], "last_trap_phase": "ENGINEERING"}
    sig2 = agent_report_decision_signature(s2, "WATCHING", False, False, False, "PENDING")
    assert sig2 != sig0
    assert should_record_agent_report(st1, sig2, 1200) is True                   # transition -> write
    assert should_record_agent_report(st1, sig0, 1000 + AGENT_REPORT_HEARTBEAT_MS) is True  # heartbeat

    # 3) heartbeat: an unchanged picture still produces a bounded periodic snapshot
    base_ts = setup_state(db)["agent_report_ts_ms"]
    assert agent_rows(db) == 1 + (1 if sig_changed else 0)
    now = base_ts + AGENT_REPORT_HEARTBEAT_MS
    tick = Tick.from_raw("XAUUSD", "2650.00", "2650.10", now, now, 900)
    pipe.evaluate(SID, VER, tick=tick, raw_bars_by_tf=bars, connected=True, now_ms=now,
                  news_events=[], spread_baseline=1.0, persist=True)
    assert agent_rows(db) >= 2, "heartbeat must still write a periodic snapshot"
    db.close()


def check_a2_digit_normalisation_is_signature_only():
    # the volatile millisecond counter must not defeat dedup...
    a = "U05_FEED_AND_DATA_HEALTH=FAIL: STALE_M1_CANDLES(1200200ms>180000ms)"
    b = "U05_FEED_AND_DATA_HEALTH=FAIL: STALE_M1_CANDLES(1200400ms>180000ms)"
    assert normalize_reason_for_signature(a) == normalize_reason_for_signature(b)
    # ...but a different gate/reason category must still change the signature
    c = "U09_ILOS_THESIS_AND_OBJECTIVE=FAIL: Scenario objective SSL already hit"
    assert normalize_reason_for_signature(a) != normalize_reason_for_signature(c)
    s1 = {"gate_matrix": {"U05_FEED_AND_DATA_HEALTH": {"status": "FAIL"}},
          "blocking_reasons": [a], "last_trap_phase": "ENGINEERING"}
    s2 = {"gate_matrix": {"U05_FEED_AND_DATA_HEALTH": {"status": "FAIL"}},
          "blocking_reasons": [b], "last_trap_phase": "ENGINEERING"}
    s3 = {"gate_matrix": {"U05_FEED_AND_DATA_HEALTH": {"status": "PASS"}},
          "blocking_reasons": [], "last_trap_phase": "ENGINEERING"}
    k1 = agent_report_decision_signature(s1, "WATCHING", False, False, False, "PENDING")
    k2 = agent_report_decision_signature(s2, "WATCHING", False, False, False, "PENDING")
    k3 = agent_report_decision_signature(s3, "WATCHING", False, False, False, "PENDING")
    assert k1 == k2, "incrementing ms counter must not create a new signature"
    assert k1 != k3, "a real gate status change must create a new signature"
    # normalisation affects the SIGNATURE only - stored reasons stay verbatim (proven in (a))


# --------------------------------------------------------------------------------------
# (b) nothing is deleted by the fix; all protected state preserved
# --------------------------------------------------------------------------------------
def check_b_no_data_is_deleted():
    tmp = tempfile.mkdtemp()
    dbp = os.path.join(tmp, "zf.db")
    db, pipe, _c, created = registered_pipe(dbp)
    bars = neutral_bars(created)
    now = created + 20 * MIN_MS
    tick = Tick.from_raw("XAUUSD", "2650.00", "2650.10", now, now, 1)
    pipe.evaluate(SID, VER, tick=tick, raw_bars_by_tf=bars, connected=True, now_ms=now,
                  news_events=[], spread_baseline=1.0, persist=True)
    # pre-existing history (simulated legacy rows written before the fix was deployed)
    for i in range(7):
        db.record_agent_reports(SID, VER, now + i, "policy", {"legacy": i}, now + i)
    before_rows = agent_rows(db)
    assert before_rows == 8, before_rows
    setups_before = db.list_setups()
    events_before = db.list_events(SID, VER)
    outbox_before = db.list_outbox()
    # many further evaluations must not delete anything
    for k in range(30):
        now += 200
        tick = Tick.from_raw("XAUUSD", "2650.00", "2650.10", now, now, 100 + k)
        pipe.evaluate(SID, VER, tick=tick, raw_bars_by_tf=bars, connected=True, now_ms=now,
                      news_events=[], spread_baseline=1.0, persist=True)
    assert agent_rows(db) == before_rows, "existing snapshot rows must never be deleted"
    assert len(db.list_setups()) == len(setups_before) == 1
    assert db.get_setup(SID, VER)["contract_json"] == setups_before[0]["contract_json"]
    assert [e["event_key"] for e in db.list_events(SID, VER)] == [e["event_key"] for e in events_before]
    assert db.list_outbox() == outbox_before
    db.close()


# --------------------------------------------------------------------------------------
# (c) + (d) + (e) truthful storage errors through the REAL MCP tool
# --------------------------------------------------------------------------------------
class FakeCT2(tm.FakeCT):
    def symbol_spec(self, name):
        return None


def _fresh():
    main.ct = FakeCT2()
    tmp = tempfile.mkdtemp()
    os.environ["ZF_V6_DB_PATH"] = os.path.join(tmp, "zf.db")
    main._ZF_RUNTIME.clear()
    main._ZF_RUNTIME.update({"db": None, "engine": None, "queue": None, "cache": None,
                             "outbox": None, "post_signal": None, "latency": None, "init_error": None})
    box = cstate.ensure_state(main.state)
    box["records"].clear(); box["outbox"].clear(); box.pop("unifiedCorrelationIds", None)


async def _with_client(fn):
    _fresh()
    app = main.build_app("test-secret-0123456789")
    import uvicorn
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8793, log_level="critical"))
    task = asyncio.create_task(srv.serve())
    while not srv.started:
        await asyncio.sleep(0.05)
    try:
        async with Client("http://127.0.0.1:8793/mcp/test-secret-0123456789") as c:
            return await fn(c)
    finally:
        srv.should_exit = True
        await task


def _payload():
    return model1_contract()


def _report(result):
    text = result.content[0].text
    return json.loads(text[text.find("{"):])


def check_c_and_d_storage_errors_are_truthful():
    DISK_FULL = "database or disk is full"

    async def run(client):
        db, engine = main._get_zf()
        # (c)/(d-1) failure BEFORE the row is written -> ABSENT, STORAGE_ERROR/persistence
        real_upsert = db.upsert_setup
        db.upsert_setup = lambda row: (_ for _ in ()).throw(sqlite3.OperationalError(DISK_FULL))
        r = await client.call_tool("watch_v6", {"symbol": "XAUUSD", "execution_json": json.dumps(_payload())})
        rep = _report(r)
        assert rep["code"] == "STORAGE_ERROR" and rep["stage"] == "persistence", rep
        assert rep["code"] != "INVALID_REQUEST" and rep["stage"] != "contract_validation"
        assert "database or disk is full" in rep["messages"][0]
        assert rep["registered"] is False, rep
        assert "not a contract problem" in rep["registration_note"]
        assert rep["contract_validated"] == "UNKNOWN" and "storage_hint" in rep
        assert db.get_setup(SID, VER) is None                       # ground truth matches
        assert "INVALID_REQUEST" not in r.content[0].text
        db.upsert_setup = real_upsert

        # (d-2) failure AFTER the row was committed -> registered TRUE, "this request DID persist"
        real_event = db.record_event
        db.record_event = lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError(DISK_FULL))
        r2 = await client.call_tool("watch_v6", {"symbol": "XAUUSD", "execution_json": json.dumps(_payload())})
        rep2 = _report(r2)
        assert rep2["code"] == "STORAGE_ERROR" and rep2["stage"] == "persistence"
        assert rep2["registered"] is True, rep2
        assert "IS committed in the database" in rep2["registration_note"]
        assert "DID persist the registration" in rep2["registration_note"]
        assert "Do not resubmit blindly" in rep2["registration_note"]
        row = db.get_setup(SID, VER)                                # ground truth matches
        assert row is not None and row["engine_status"] == "WATCHING"
        db.record_event = real_event

        # (d-3) committed state UNREADABLE -> registered "UNKNOWN", never "nothing was stored"
        real_get = db.get_setup
        boom = lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError(DISK_FULL))
        db.record_event = boom
        db.get_setup = boom
        r3 = await client.call_tool("watch_v6", {"symbol": "XAUUSD", "execution_json": json.dumps(_payload())})
        rep3 = _report(r3)
        assert rep3["code"] == "STORAGE_ERROR" and rep3["stage"] == "persistence"
        assert rep3["registered"] == "UNKNOWN", rep3
        assert "could NOT be verified" in rep3["registration_note"]
        assert "do NOT assume nothing was stored" in rep3["registration_note"]
        assert "No registration was persisted" not in rep3["registration_note"]
        db.record_event = real_event
        db.get_setup = real_get
        assert db.get_setup(SID, VER) is not None      # the row really was there all along
    asyncio.run(_with_client(run))


def check_e_real_validation_errors_still_invalid_request():
    async def run(client):
        bad = _payload()
        del bad["trap_context"]["required_liquidity_events"][0]["side"]
        r = await client.call_tool("watch_v6", {"symbol": "XAUUSD", "execution_json": json.dumps(bad)})
        rep = _report(r)
        assert rep["code"] == "INVALID_REQUEST" and rep["stage"] == "contract_validation", rep
        assert rep["fields"] == ["trap_context.required_liquidity_events[0].side"], rep
        assert rep["registered"] is False
        assert "storage_hint" not in rep
        # and a valid contract still registers normally afterwards
        ok = await client.call_tool("watch_v6", {"symbol": "XAUUSD", "execution_json": json.dumps(_payload())})
        assert not ok.is_error and "SETUP REGISTERED — WATCHING" in ok.content[0].text
    asyncio.run(_with_client(run))


# --------------------------------------------------------------------------------------
# (f) + (g) read-only diagnostic, safe helpers
# --------------------------------------------------------------------------------------
def check_f_storage_report_is_read_only_and_accurate():
    tmp = tempfile.mkdtemp()
    dbp = os.path.join(tmp, "zf.db")
    db, pipe, _c, created = registered_pipe(dbp)
    bars = neutral_bars(created)
    now = created + 20 * MIN_MS
    for i in range(40):
        now += 200
        tick = Tick.from_raw("XAUUSD", "2650.00", "2650.10", now, now, i + 1)
        pipe.evaluate(SID, VER, tick=tick, raw_bars_by_tf=bars, connected=True, now_ms=now,
                      news_events=[], spread_baseline=1.0, persist=True)
    db.close()
    size_before = os.path.getsize(dbp)
    mtime_before = os.path.getmtime(dbp)
    rep = storage_report(dbp, data_dir=tmp)
    assert rep["read_only"] is True and rep["exists"] is True
    assert rep["db_path"] == str(os.path.abspath(dbp))
    for key in ("main_bytes", "wal_bytes", "shm_bytes", "sqlite_total_bytes", "journal_mode"):
        assert key in rep
    assert rep["wal_bytes"] >= 0 and rep["shm_bytes"] >= 0
    assert rep["tables"]["zf_setups"]["rows"] == 1
    assert rep["tables"]["zf_setups"]["protected"] is True
    assert rep["tables"]["zf_events"]["protected"] is True
    assert rep["tables"]["zf_outbox"]["protected"] is True
    assert rep["agent_reports"]["rows"] >= 1
    assert rep["inventory"]["setups_total"] == 1
    assert rep["recovery_proposal"]["nothing_runs_automatically"] is False
    automatic = rep["recovery_proposal"]["automatic_cleanup"]
    assert automatic["startup_before_migrations"] is True
    assert automatic["interval_seconds"] == 6 * 60 * 60
    assert automatic["keep_last_per_setup"] == 5 and automatic["batch_size"] == 100
    assert automatic["checkpoint_mode"] == "TRUNCATE"
    assert "zf_setups" in rep["recovery_proposal"]["protected_tables"]
    assert "zf_agent_reports" in rep["recovery_proposal"]["prunable_tables"]
    # STRICTLY read-only: the file was not written to
    assert os.path.getsize(dbp) == size_before and os.path.getmtime(dbp) == mtime_before
    # a missing database is reported, never created
    missing = os.path.join(tmp, "nope.db")
    rep2 = storage_report(missing)
    assert rep2["exists"] is False and "error" in rep2
    assert not os.path.exists(missing)
    # findings are evidence-derived strings
    assert all(isinstance(f, str) and f for f in rep["findings"])


def check_g_retention_is_dry_run_and_protects_state():
    tmp = tempfile.mkdtemp()
    dbp = os.path.join(tmp, "zf.db")
    db, pipe, _c, created = registered_pipe(dbp)
    bars = neutral_bars(created)
    now = created + 20 * MIN_MS
    tick = Tick.from_raw("XAUUSD", "2650.00", "2650.10", now, now, 1)
    pipe.evaluate(SID, VER, tick=tick, raw_bars_by_tf=bars, connected=True, now_ms=now,
                  news_events=[], spread_baseline=1.0, persist=True)
    for i in range(6):
        db.record_agent_reports(SID, VER, now + i, "policy", {"i": i}, now + i)
    total_before = agent_rows(db)
    db.close()

    # dry run by default: nothing deleted
    res = prune_agent_reports(dbp, keep_last_per_setup=1)
    assert res["dry_run"] is True and res["rows_deleted"] == 0
    assert res["rows_before"] == total_before and res["rows_after"] == total_before
    # Isolate this manual-helper test from the new automatic startup retention.
    previous_prune_env = os.environ.get("ZF_V6_PRUNE_REPORTS")
    os.environ["ZF_V6_PRUNE_REPORTS"] = "false"
    try:
        chk = ZFDatabase(dbp)
        assert agent_rows(chk) == total_before
        chk.close()
    finally:
        if previous_prune_env is None:
            os.environ.pop("ZF_V6_PRUNE_REPORTS", None)
        else:
            os.environ["ZF_V6_PRUNE_REPORTS"] = previous_prune_env

    # refuses every protected table outright
    for table in PROTECTED_TABLES:
        try:
            prune_agent_reports(dbp, keep_last_per_setup=1, table=table, dry_run=False)
            raise AssertionError(f"must refuse to prune {table}")
        except ValueError as exc:
            assert "refusing to prune" in str(exc)

    # explicit non-dry-run prunes ONLY zf_agent_reports, keeping the newest N
    res2 = prune_agent_reports(dbp, keep_last_per_setup=2, dry_run=False)
    assert res2["rows_deleted"] == total_before - 2 and res2["rows_after"] == 2
    assert res2["table"] == "zf_agent_reports"
    chk = ZFDatabase(dbp)
    assert agent_rows(chk) == 2
    assert chk.get_setup(SID, VER) is not None, "setup/contract state must survive retention"
    assert len(chk.list_events(SID, VER)) >= 1, "audit state must survive retention"
    chk.close()

    # backup is non-destructive and refuses to overwrite
    dest = os.path.join(tmp, "backup.db")
    b = backup_database(dbp, dest)
    assert b["deleted_anything"] is False and os.path.exists(dest) and b["backup_bytes"] > 0
    try:
        backup_database(dbp, dest)
        raise AssertionError("must refuse to overwrite an existing backup")
    except ValueError as exc:
        assert "refusing to overwrite" in str(exc)
    # checkpoint is explicit, safe and deletes nothing
    ck = checkpoint_wal(dbp, mode="PASSIVE")
    assert ck["mode"] == "PASSIVE" and "No rows were deleted" in ck["note"]
    assert agent_rows(ZFDatabase(dbp)) == 2


if __name__ == "__main__":
    print(f"=== Task 23 storage tests — python {sys.version.split()[0]} ===")
    for fn in (
        check_a_producer_is_bounded_but_transitions_preserved,
        check_a2_digit_normalisation_is_signature_only,
        check_b_no_data_is_deleted,
        check_c_and_d_storage_errors_are_truthful,
        check_e_real_validation_errors_still_invalid_request,
        check_f_storage_report_is_read_only_and_accurate,
        check_g_retention_is_dry_run_and_protects_state,
    ):
        fn()
        print(f"PASS {fn.__name__}")
    print("ALL TASK 23 STORAGE TESTS PASSED")
