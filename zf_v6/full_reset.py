"""Full operator reset of the ZF v6 runtime state, designed to run INSIDE the live service process.

Why in-process instead of deleting the file from a console:
- The service is a single process (`python main.py`) that owns the only SQLite connection
  (`ZFDatabase.conn`) plus every background writer. Resetting from inside that process means no
  database file is ever unlinked or replaced under an active writer.
- `schema_migrations` is NEVER touched, so the schema the application's own migrations already built
  stays valid; re-running migrations on populated tables would fail (measured: `duplicate column
  name: evidence_json`).
- Rows are deleted children-first because `zf_agent_reports` / `zf_events` / `zf_outbox` / `zf_signals`
  carry foreign keys onto `zf_setups` and the connection runs with `PRAGMA foreign_keys=ON`.

Scope: ZF v6 rows + legacy setup/monitoring/notification state. It deliberately does NOT touch
credentials (`ctrader_tokens`), the Telegram anti-replay offsets, environment variables, the volume,
the operating mode, the news configuration or any LIVE setting.
"""
import logging
from pathlib import Path

log = logging.getLogger("zf_v6")

# Children of zf_setups first (foreign_keys=ON), then the parent, then the standalone tables.
APP_TABLES_DELETE_ORDER = (
    "zf_agent_reports",
    "zf_events",
    "zf_outbox",
    "zf_signals",
    "zf_setups",
    "zf_legacy_watches",
    "zf_event_log",
    "zf_post_signal",
    "zf_replay_runs",
    "zf_shadow_comparisons",
)
MIGRATION_TABLE = "schema_migrations"

# Legacy state.json keys that hold setups, monitoring history or pending notifications.
LEGACY_RESET_KEYS = ("setups", "journal", "last_report", "hybrid", "spreads", "hybrid_report",
                     "v11_alarms", "v6", "v13", "confirm", "telegram_archive")
# Never reset: broker credentials, the "Telegram connected once" marker and the update offset that
# stops historical commands from being replayed.
LEGACY_KEEP_KEYS = ("ctrader_tokens", "telegram_checked", "telegram_update_offset")


def _table_names(conn):
    return {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}


def database_counts(db):
    """Row count of every application table (schema_migrations reported separately, never reset)."""
    conn = db.conn
    present = _table_names(conn)
    counts = {}
    for table in APP_TABLES_DELETE_ORDER:
        if table in present:
            counts[table] = int(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0])
    if MIGRATION_TABLE in present:
        counts[MIGRATION_TABLE] = int(conn.execute(f"SELECT count(*) FROM {MIGRATION_TABLE}").fetchone()[0])
    return counts


def database_integrity(db):
    """(integrity_check, schema_version) read back from the database itself."""
    conn = db.conn
    row = conn.execute("PRAGMA integrity_check").fetchone()
    integrity = row[0] if row else "unknown"
    try:
        version = db.schema_version()
    except Exception:
        version = -1
    return integrity, version


def reset_database(db, vacuum=True):
    """Delete every row of every application table, keeping the schema the migrations built.

    Runs on the caller's existing connection inside one immediate transaction, so no other task can
    observe a half-deleted database. Returns a plain dict; never raises for the optional VACUUM.
    """
    conn = db.conn
    present = _table_names(conn)
    before = database_counts(db)
    deleted = {}
    conn.execute("BEGIN IMMEDIATE")
    try:
        for table in APP_TABLES_DELETE_ORDER:
            if table not in present:
                continue
            cur = conn.execute(f"DELETE FROM {table}")
            deleted[table] = cur.rowcount if cur.rowcount and cur.rowcount > 0 else before.get(table, 0)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    # Return the freed pages to the volume. Measured earlier: DELETE alone returns ZERO bytes.
    vacuum_note = "skipped"
    if vacuum:
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("VACUUM")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            vacuum_note = "ok"
        except Exception as exc:  # a busy database must not fail the reset that already committed
            vacuum_note = f"failed: {type(exc).__name__}"
            log.warning("full reset VACUUM failed: %s", exc)
    integrity, version = database_integrity(db)
    after = database_counts(db)
    return {"deleted": deleted, "before": before, "after": after,
            "integrity_check": integrity, "schema_version": version, "vacuum": vacuum_note}


def legacy_counts(state):
    """Counts of the legacy setup/monitoring/notification records that a reset would clear."""
    confirm = (state.get("confirm") or {}) if isinstance(state.get("confirm"), dict) else {}
    v6box = (state.get("v6") or {}) if isinstance(state.get("v6"), dict) else {}
    v13box = (state.get("v13") or {}) if isinstance(state.get("v13"), dict) else {}
    return {
        "ilos_setups": len(state.get("setups") or {}) if isinstance(state.get("setups"), dict) else 0,
        "journal_entries": len(state.get("journal") or []) if isinstance(state.get("journal"), list) else 0,
        "v6_watches": len(v6box.get("watches") or {}),
        "v6_sent_keys": len(v6box.get("sent") or []),
        "v13_setups": len(v13box.get("setups") or []),
        "v13_outbox": len(v13box.get("outbox") or []),
        "confirm_records": len(confirm.get("records") or {}),
        "confirm_outbox": len(confirm.get("outbox") or []),
        "v11_alarms": len(state.get("v11_alarms") or {}) if isinstance(state.get("v11_alarms"), dict) else 0,
        "telegram_archive": len(state.get("telegram_archive") or {}) if isinstance(state.get("telegram_archive"), dict) else 0,
    }


def _clear_dict_in_place(holder, key, default=None):
    """Empty holder[key] without replacing the dict object (live loops keep references to it)."""
    current = holder.get(key)
    if isinstance(current, dict):
        current.clear()
        if default:
            current.update(default)
        return current
    holder[key] = dict(default or {})
    return holder[key]


def _clear_list_in_place(holder, key):
    current = holder.get(key)
    if isinstance(current, list):
        del current[:]
        return current
    holder[key] = []
    return holder[key]


def reset_legacy_state(state, v6_mod, old_mod, confirmation_mod):
    """Reset the legacy setup/monitoring/notification boxes of state.json IN PLACE.

    In place is a hard requirement: `confirmation.run()` and its sender hold a direct reference to
    `state["confirm"]`, so replacing that dict would leave the live loop on the old object and the
    stale outbox would still be delivered. `state` itself is never replaced either.

    Credentials and the Telegram anti-replay offsets are left untouched.
    """
    before = legacy_counts(state)
    # The confirmation box: mutate the very object the running loop holds.
    box = confirmation_mod.ensure_state(state)
    for key in ("records", "ledger", "daily", "monthly", "files"):
        _clear_dict_in_place(box, key)
    _clear_list_in_place(box, "outbox")
    score = box.get("score")
    fresh = confirmation_mod.state.new_score() if hasattr(confirmation_mod, "state") else \
        {"entered": [0, 0], "skipped": [0, 0], "r": 0.0, "closed": 0}
    if isinstance(score, dict):
        score.clear()
        score.update(fresh)
    else:
        box["score"] = fresh
    for key in ("unifiedCorrelationIds", "mm"):
        box.pop(key, None)
    # Legacy v6 / v13 boxes.
    v6box = state.get("v6")
    if isinstance(v6box, dict):
        _clear_dict_in_place(v6box, "watches")
        _clear_list_in_place(v6box, "sent")
    else:
        v6_mod.ensure_state(state)
    v13box = state.get("v13")
    if isinstance(v13box, dict):
        _clear_list_in_place(v13box, "setups")
        _clear_list_in_place(v13box, "outbox")
    else:
        old_mod.ensure_state(state, "v13")
    # Plain legacy collections.
    _clear_dict_in_place(state, "setups")
    _clear_list_in_place(state, "journal")
    _clear_dict_in_place(state, "v11_alarms")
    _clear_dict_in_place(state, "spreads")
    _clear_dict_in_place(state, "hybrid", {"seen": {}, "fires": [], "sweeps": [], "open": []})
    for key in ("last_report", "hybrid_report", "telegram_archive"):
        state.pop(key, None)
    confirmation_mod.ensure_state(state)  # re-repair in place, as the app does at startup
    return {"before": before, "after": legacy_counts(state),
            "kept": [k for k in LEGACY_KEEP_KEYS if k in state]}


def remove_runtime_logs(data_dir):
    """Delete the append-only JSONL monitoring logs. Both recreate their file and parent on demand."""
    data_dir = Path(data_dir)
    removed = []
    for name in ("confirmation.jsonl", "confirmation.jsonl.1", "hybrid.jsonl", "hybrid.jsonl.1"):
        path = data_dir / name
        try:
            if path.exists():
                path.unlink()
                removed.append(name)
        except OSError as exc:
            log.warning("could not remove %s: %s", name, exc)
    return removed
