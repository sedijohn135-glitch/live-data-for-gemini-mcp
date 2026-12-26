"""Automatic, narrowly-scoped storage maintenance for Unified v6.

Only ``zf_agent_reports`` and ``zf_agent_policy_shadow`` are pruned. Reports retain the
newest five rows per (setup_id, setup_version); shadow rows retain the newest five per
setup_id only (setup_version is deliberately NOT a shadow retention partition). Deletes
commit in batches of at most 100 rows and every batch is followed by
``PRAGMA wal_checkpoint(TRUNCATE)``. There is no VACUUM, database copy, backup, or writes to
any other table.

DELETE returns pages to SQLite's freelist for reuse; without VACUUM it does NOT guarantee that
the main database file shrinks at the OS level. Checkpoint TRUNCATE can shrink the WAL, not
reclaim freelist pages from the main database file. Logs therefore report both file sizes and
freelist pages instead of claiming reclaimed disk space that was not measured.
"""
from __future__ import annotations

from datetime import datetime
import json
import logging
import os
from pathlib import Path
import sqlite3
from typing import Any, Callable
from zoneinfo import ZoneInfo

log = logging.getLogger("storage_cleanup")

PRUNE_ENV = "ZF_V6_PRUNE_REPORTS"
KEEP_LAST_PER_SETUP = 5
BATCH_SIZE = 100
STARTUP_MAX_BATCHES_PER_TABLE = 1  # at most two foreground batches across the two tables
PRUNE_INTERVAL_SECONDS = 6 * 60 * 60
ALERT_CHECK_INTERVAL_SECONDS = 15 * 60
VOLUME_ALERT_THRESHOLD_PERCENT = 80.0
ALERT_STATE_FILENAME = "storage_cleanup_alert.json"
TIRANA = ZoneInfo("Europe/Tirane")

PROTECTED_TABLES = (
    "zf_setups",
    "zf_events",
    "zf_signals",
    "zf_outbox",
    "zf_event_log",
    "zf_shadow_comparisons",
    "zf_emission_authorizations",
    "zf_legacy_watches",
    "zf_post_signal",
    "zf_replay_runs",
    "schema_migrations",
)
PRUNABLE_TABLES = ("zf_agent_reports", "zf_agent_policy_shadow")


def prune_reports_enabled() -> bool:
    """Automatic retention is ON by default; common false values opt out explicitly."""
    raw = os.environ.get(PRUNE_ENV, "true").strip().strip("\"'").lower()
    return raw not in ("false", "0", "no", "off")


def _file_size(path: str | Path | None) -> int:
    if not path:
        return 0
    try:
        return os.path.getsize(path)
    except FileNotFoundError:
        return 0
    except OSError:
        return -1


def _mb(value: int | float | None) -> float:
    return round(value / 1024 / 1024, 3) if value is not None and value >= 0 else -1.0


def _connection_db_path(conn: sqlite3.Connection, target: Any) -> str:
    if not isinstance(target, sqlite3.Connection):
        return str(target)
    try:
        for row in conn.execute("PRAGMA database_list").fetchall():
            if row[1] == "main":
                return str(row[2] or "")
    except sqlite3.Error:
        pass
    return ""


def _stats(conn: sqlite3.Connection | None, db_path: str) -> dict[str, Any]:
    """File sizes and SQLite free-page evidence; no write and no VACUUM.

    ``conn=None`` still reports path-based file evidence when opening SQLite itself failed.
    """
    result: dict[str, Any] = {"db_path": db_path}
    for suffix, key in (("", "main_bytes"), ("-wal", "wal_bytes"),
                        ("-shm", "shm_bytes"), ("-journal", "journal_bytes")):
        result[key] = _file_size(str(db_path) + suffix if db_path else "")
    result["sqlite_total_bytes"] = sum(
        value for key, value in result.items() if key.endswith("_bytes") and value > 0
    )
    if conn is None:
        result["stats_error"] = "SQLite connection unavailable"
        return result
    try:
        result["page_size"] = int(conn.execute("PRAGMA page_size").fetchone()[0])
        result["page_count"] = int(conn.execute("PRAGMA page_count").fetchone()[0])
        result["freelist_pages"] = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
        result["free_bytes"] = result["freelist_pages"] * result["page_size"]
        result["journal_mode"] = str(conn.execute("PRAGMA journal_mode").fetchone()[0])
    except sqlite3.Error as exc:
        result["stats_error"] = f"{type(exc).__name__}: {exc}"
    return result


def _log_stats(level: int, message: str, stats: dict[str, Any], rows_deleted: int,
               *, exc_info: bool = False) -> None:
    """Every maintenance log starts with STORAGE_CLEANUP and carries the required evidence."""
    log.log(
        level,
        "STORAGE_CLEANUP %s rows_deleted=%d main_bytes=%s wal_bytes=%s shm_bytes=%s "
        "journal_bytes=%s sqlite_total_bytes=%s freelist_pages=%s free_bytes=%s page_count=%s",
        message,
        rows_deleted,
        stats.get("main_bytes", "UNKNOWN"),
        stats.get("wal_bytes", "UNKNOWN"),
        stats.get("shm_bytes", "UNKNOWN"),
        stats.get("journal_bytes", "UNKNOWN"),
        stats.get("sqlite_total_bytes", "UNKNOWN"),
        stats.get("freelist_pages", "UNKNOWN"),
        stats.get("free_bytes", "UNKNOWN"),
        stats.get("page_count", "UNKNOWN"),
        exc_info=exc_info,
    )


def log_cleanup_failure(phase: str, exc: Exception, db_path: str | Path | None, *,
                        conn: sqlite3.Connection | None = None, rows_deleted: int = 0) -> None:
    """Contain and log an outer startup/worker failure with the same storage evidence."""
    path = str(db_path) if db_path else ""
    _log_stats(
        logging.ERROR,
        f"event=error phase={phase} error={type(exc).__name__}: {exc}; bot continues",
        _stats(conn, path), rows_deleted, exc_info=True,
    )


def _checkpoint(conn: sqlite3.Connection, db_path: str, label: str,
                checkpoints: list[dict[str, Any]], rows_deleted: int) -> None:
    row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    result = {
        "label": label,
        "mode": "TRUNCATE",
        "busy": int(row[0]),
        "log_frames": int(row[1]),
        "checkpointed_frames": int(row[2]),
    }
    checkpoints.append(result)
    stats = _stats(conn, db_path)
    _log_stats(logging.INFO, f"event=checkpoint label={label} busy={result['busy']} "
               f"log_frames={result['log_frames']} checkpointed_frames={result['checkpointed_frames']}",
               stats, rows_deleted)
    if result["busy"]:
        raise RuntimeError(f"wal_checkpoint(TRUNCATE) busy at {label}")


_TABLE_RETENTION = {
    "zf_agent_reports": {
        "timestamp_column": "snapshot_ts_ms",
        "partition_columns": ("setup_id", "setup_version"),
        "payload_expression": "length(CAST(r.reports_json AS BLOB))",
    },
    "zf_agent_policy_shadow": {
        "timestamp_column": "created_at_ms",
        # Explicitly different from reports: all versions of one setup share five slots.
        "partition_columns": ("setup_id",),
        "payload_expression": " + ".join(
            f"length(CAST(r.{column} AS BLOB))" for column in (
                "feature_snapshot_json", "reasons_json", "gate_differences_json",
                "blocks_classified_json", "hard_blocks_lost_json", "unexplained_json",
                "advisory_veto_removals_json", "would_remove_vetoes_json",
            )
        ),
    },
}


def _victim_select(table: str) -> str:
    """Bounded victim query using each table's real key, timestamp and retention partition."""
    cfg = _TABLE_RETENTION[table]
    timestamp = cfg["timestamp_column"]
    partitions = " AND ".join(
        f"newer.{column} = r.{column}" for column in cfg["partition_columns"]
    )
    # rowid works for reports' INTEGER id and shadow's TEXT shadow_id primary key alike.
    return f"""
SELECT r.rowid, {cfg['payload_expression']}
FROM {table} AS r
WHERE EXISTS (
    SELECT 1
    FROM {table} AS newer
    WHERE {partitions}
      AND (newer.{timestamp} > r.{timestamp}
           OR (newer.{timestamp} = r.{timestamp} AND newer.rowid > r.rowid))
    ORDER BY newer.{timestamp} DESC, newer.rowid DESC
    LIMIT 1 OFFSET ?
)
ORDER BY r.rowid
LIMIT ?
"""


def _dry_run_totals(conn: sqlite3.Connection, keep: int, table: str) -> tuple[int, int]:
    cfg = _TABLE_RETENTION[table]
    timestamp = cfg["timestamp_column"]
    partitions = ", ".join(cfg["partition_columns"])
    row = conn.execute(
        f"""
        SELECT count(*), COALESCE(sum(payload_bytes), 0) FROM (
            SELECT {cfg['payload_expression']} AS payload_bytes,
                   row_number() OVER (
                       PARTITION BY {partitions}
                       ORDER BY {timestamp} DESC, rowid DESC
                   ) AS rn
            FROM {table} AS r
        ) WHERE rn > ?
        """,
        (keep,),
    ).fetchone()
    return int(row[0]), int(row[1])


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,),
    ).fetchone() is not None


def _table_row_count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0])


def log_table_row_counts(conn: sqlite3.Connection) -> dict[str, int | None]:
    """Log an exact row count for every SQLite table, containing per-table read failures."""
    counts: dict[str, int | None] = {}
    try:
        names = [row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()]
    except Exception as exc:
        log.error("STORAGE_CLEANUP event=startup_table_counts error=%s: %s",
                  type(exc).__name__, exc)
        return counts
    for name in names:
        quoted = name.replace('"', '""')
        try:
            count = int(conn.execute(f'SELECT count(*) FROM "{quoted}"').fetchone()[0])
        except Exception as exc:
            counts[name] = None
            log.error("STORAGE_CLEANUP event=startup_table_count table=%s rows=UNKNOWN error=%s: %s",
                      name, type(exc).__name__, exc)
        else:
            counts[name] = count
            log.info("STORAGE_CLEANUP event=startup_table_count table=%s rows=%d", name, count)
    return counts


def cleanup_agent_reports(target: str | Path | sqlite3.Connection, *, phase: str = "manual",
                          keep_last_per_setup: int = KEEP_LAST_PER_SETUP,
                          batch_size: int = BATCH_SIZE, table: str = "zf_agent_reports",
                          dry_run: bool = False, max_batches: int | None = None) -> dict[str, Any]:
    """Prune one allowlisted diagnostic table in committed batches with TRUNCATE checkpoints.

    ``target`` may be an existing autocommit connection (startup) or a path (periodic worker).
    ``max_batches`` bounds foreground work; a victim probe then sets ``background_required``
    instead of scanning or deleting the remaining history. SQLite failures are logged and
    returned as ``ok=False`` so the bot can continue. Argument validation and protected-table
    refusal still raise before any write.
    """
    if table not in PRUNABLE_TABLES:
        raise ValueError(f"refusing to prune {table!r}: only {PRUNABLE_TABLES} may ever be pruned")
    if not isinstance(keep_last_per_setup, int) or keep_last_per_setup < 1:
        raise ValueError("keep_last_per_setup must be an integer >= 1")
    if not isinstance(batch_size, int) or not 1 <= batch_size <= 1000:
        raise ValueError("batch_size must be an integer between 1 and 1000")
    if max_batches is not None and (
        not isinstance(max_batches, int) or not 1 <= max_batches <= 1000
    ):
        raise ValueError("max_batches must be None or an integer between 1 and 1000")

    owns_connection = not isinstance(target, sqlite3.Connection)
    conn: sqlite3.Connection | None = None
    db_path = str(Path(target).absolute()) if owns_connection else ""
    before = _stats(None, db_path)
    result: dict[str, Any] = {
        "ok": True,
        "completed": False,
        "phase": phase,
        "table": table,
        "dry_run": bool(dry_run),
        "keep_last_per_setup": keep_last_per_setup,
        "batch_size": batch_size,
        "max_batches": max_batches,
        "background_required": False,
        "retention_partition": list(_TABLE_RETENTION[table]["partition_columns"]),
        "timestamp_column": _TABLE_RETENTION[table]["timestamp_column"],
        "rows_before": 0,
        "rows_matching_retention": None,
        "rows_deleted": 0,
        "rows_after": 0,
        "estimated_reclaim_bytes": 0,
        "estimated_reclaim_mib": 0.0,
        "batches": [],
        "checkpoints": [],
        "before": before,
        "protected_tables_untouched": [
            name for name in PROTECTED_TABLES + PRUNABLE_TABLES if name != table
        ],
        "main_file_may_not_shrink": True,
        "backup_created": False,
        "vacuum_run": False,
    }
    in_batch = False
    try:
        # Connection creation is inside the containment boundary too: a full/unreadable volume
        # must produce STORAGE_CLEANUP evidence and ok=False, not escape into the bot.
        if owns_connection:
            if dry_run:
                path = Path(target).absolute()
                wal_bytes = _file_size(str(path) + "-wal")
                journal_bytes = _file_size(str(path) + "-journal")
                if wal_bytes != 0 or journal_bytes != 0:
                    raise RuntimeError(
                        "dry run refused with a nonempty/unverifiable WAL or rollback journal "
                        f"(wal_bytes={wal_bytes} journal_bytes={journal_bytes}); close/checkpoint "
                        "the DB first so immutable mode cannot read stale pages or create sidecars"
                    )
                # mode=ro alone can still create -wal/-shm. Immutable mode prevents those writes;
                # refusing a nonempty WAL above prevents silently ignoring committed WAL rows.
                uri = path.as_uri() + "?mode=ro&immutable=1"
                conn = sqlite3.connect(uri, uri=True, timeout=30, isolation_level=None)
            else:
                conn = sqlite3.connect(str(target), timeout=30, isolation_level=None)
            conn.row_factory = sqlite3.Row
        else:
            conn = target
        db_path = _connection_db_path(conn, target)
        before = _stats(conn, db_path)
        result["before"] = before
        _log_stats(logging.INFO, f"event=start phase={phase} dry_run={bool(dry_run)} "
                   f"keep_last_per_setup={keep_last_per_setup} batch_size={batch_size}", before, 0)
        if conn.in_transaction:
            raise RuntimeError("cleanup requires an autocommit connection; no caller transaction was touched")
        if not _table_exists(conn, table):
            result["completed"] = True
            result["skipped"] = f"{table} table not found (before migrations)"
            result["rows_matching_retention"] = 0
            return result

        result["rows_before"] = _table_row_count(conn, table)
        if dry_run:
            matching, payload_bytes = _dry_run_totals(conn, keep_last_per_setup, table)
            result["rows_matching_retention"] = matching
            result["estimated_reclaim_bytes"] = payload_bytes
            result["estimated_reclaim_mib"] = _mb(payload_bytes)
            result["rows_after"] = result["rows_before"]
            result["completed"] = True
            return result

        _checkpoint(conn, db_path, "initial", result["checkpoints"], 0)
        victim_sql = _victim_select(table)
        while True:
            if max_batches is not None and len(result["batches"]) >= max_batches:
                # One bounded probe distinguishes exact completion from remaining history;
                # never count/scan the full remainder in the foreground startup path.
                remaining = conn.execute(victim_sql, (keep_last_per_setup - 1, 1)).fetchone()
                if remaining is not None:
                    result["background_required"] = True
                    break
                result["completed"] = True
                result["rows_matching_retention"] = result["rows_deleted"]
                break
            conn.execute("BEGIN IMMEDIATE")
            in_batch = True
            # OFFSET keep-1 finds the keep-th newer row and then stops. This preserves the
            # exact retention rule without counting every newer row for every historical row.
            victims = conn.execute(
                victim_sql, (keep_last_per_setup - 1, batch_size),
            ).fetchall()
            if not victims:
                conn.execute("COMMIT")
                in_batch = False
                result["completed"] = True
                result["rows_matching_retention"] = result["rows_deleted"]
                break
            ids = [int(row[0]) for row in victims]
            payload_bytes = sum(int(row[1]) for row in victims)
            placeholders = ",".join("?" for _ in ids)
            cur = conn.execute(
                f"DELETE FROM {table} WHERE rowid IN ({placeholders})", ids,
            )
            if cur.rowcount != len(ids):
                raise RuntimeError(f"batch delete count mismatch: expected {len(ids)}, got {cur.rowcount}")
            conn.execute("COMMIT")
            in_batch = False
            result["rows_deleted"] += cur.rowcount
            result["estimated_reclaim_bytes"] += payload_bytes
            batch_number = len(result["batches"]) + 1
            # Preserve evidence of the committed delete even if its checkpoint reports busy.
            result["batches"].append({
                "batch": batch_number,
                "rows_deleted": cur.rowcount,
                "payload_bytes": payload_bytes,
            })
            _checkpoint(conn, db_path, f"batch_{batch_number}", result["checkpoints"],
                        result["rows_deleted"])
            batch_stats = _stats(conn, db_path)
            result["batches"][-1]["stats"] = batch_stats
            _log_stats(logging.INFO, f"event=batch phase={phase} batch={batch_number} "
                       f"batch_rows_deleted={cur.rowcount} payload_bytes={payload_bytes}",
                       batch_stats, result["rows_deleted"])

        result["rows_after"] = _table_row_count(conn, table)
        return result
    except Exception as exc:
        if conn is not None and in_batch:
            try:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
            except Exception as rollback_exc:
                result["rollback_error"] = f"{type(rollback_exc).__name__}: {rollback_exc}"
                _log_stats(logging.ERROR,
                           f"event=rollback_error phase={phase} error={result['rollback_error']}",
                           _stats(conn, db_path), result["rows_deleted"])
        result["ok"] = False
        result["error"] = f"{type(exc).__name__}: {exc}"
        _log_stats(logging.ERROR, f"event=error phase={phase} error={result['error']}",
                   _stats(conn, db_path), result["rows_deleted"])
        return result
    finally:
        try:
            if conn is not None:
                try:
                    result["rows_after"] = (
                        _table_row_count(conn, table) if _table_exists(conn, table) else 0
                    )
                except Exception:
                    result["rows_after"] = -1
            else:
                result["rows_after"] = -1
            result["estimated_reclaim_mib"] = _mb(result["estimated_reclaim_bytes"])
            result["after"] = _stats(conn, db_path)
            for key in ("main_bytes", "wal_bytes", "shm_bytes", "journal_bytes",
                        "sqlite_total_bytes", "freelist_pages", "free_bytes", "page_count"):
                result[f"{key}_before"] = before.get(key)
                result[f"{key}_after"] = result["after"].get(key)
            result["note"] = (
                "DRY RUN: immutable read; no rows deleted, checkpoint, or sidecar creation. "
                "A nonempty/unverifiable WAL/journal is refused rather than read stale." if dry_run else
                f"Only {table} was deleted in bounded batches with wal_checkpoint(TRUNCATE); "
                f"retention partition={result['retention_partition']} "
                f"timestamp={result['timestamp_column']}. Freelist pages are reusable; no "
                "VACUUM/backup ran and main-file OS shrink is not guaranteed."
            )
            _log_stats(logging.INFO if result["ok"] else logging.ERROR,
                       f"event=summary phase={phase} table={table} ok={result['ok']} "
                       f"completed={result['completed']} background_required={result['background_required']} "
                       f"rows_before={result['rows_before']} rows_after={result['rows_after']} "
                       f"freelist_pages_before={before.get('freelist_pages')} "
                       f"freelist_pages_after={result['after'].get('freelist_pages')}",
                       result["after"], result["rows_deleted"])
        except Exception as exc:
            # Evidence collection must not turn a contained cleanup failure into a bot crash.
            result["ok"] = False
            result["evidence_error"] = f"{type(exc).__name__}: {exc}"
            result["after"] = _stats(None, db_path)
            _log_stats(logging.ERROR,
                       f"event=evidence_error phase={phase} error={result['evidence_error']}",
                       result["after"], result["rows_deleted"])
        finally:
            if owns_connection and conn is not None:
                try:
                    conn.close()
                except Exception as exc:
                    result["ok"] = False
                    result["close_error"] = f"{type(exc).__name__}: {exc}"
                    _log_stats(logging.ERROR,
                               f"event=close_error phase={phase} error={result['close_error']}",
                               _stats(None, db_path), result["rows_deleted"])


def _sqlite_freelist_stats(db_path: str | Path | None,
                           conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    """Read SQLite's reusable pages without VACUUM or any database write."""
    owns_connection = conn is None
    local_conn = conn
    try:
        if local_conn is None:
            if not db_path or not Path(db_path).exists():
                return {"freelist_pages": 0, "freelist_bytes": 0}
            path = Path(db_path).absolute()
            wal_bytes = _file_size(str(path) + "-wal")
            journal_bytes = _file_size(str(path) + "-journal")
            if wal_bytes != 0 or journal_bytes != 0:
                return {"freelist_pages": None, "freelist_bytes": 0,
                        "error": "freelist fallback refused with a nonempty/unverifiable WAL or "
                                 f"journal (wal_bytes={wal_bytes} journal_bytes={journal_bytes}); "
                                 "raw filesystem usage will be used"}
            # No sidecars: immutable mode is safe only after the WAL/journal refusal above.
            # The runtime connection remains preferred whenever live-WAL visibility is needed.
            uri = path.as_uri() + "?mode=ro&immutable=1"
            local_conn = sqlite3.connect(uri, uri=True, timeout=5, isolation_level=None)
            local_conn.execute("PRAGMA query_only=ON")
        page_size = int(local_conn.execute("PRAGMA page_size").fetchone()[0])
        pages = int(local_conn.execute("PRAGMA freelist_count").fetchone()[0])
        return {"freelist_pages": pages, "freelist_bytes": pages * page_size}
    except (OSError, sqlite3.Error) as exc:
        return {"freelist_pages": None, "freelist_bytes": 0,
                "error": f"{type(exc).__name__}: {exc}"}
    finally:
        if owns_connection and local_conn is not None:
            try:
                local_conn.close()
            except sqlite3.Error:
                pass


def volume_usage(directory: str | Path | None, db_path: str | Path | None = None,
                 conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    """Statvfs usage with SQLite freelist bytes counted as reusable free space.

    Raw filesystem values remain explicit. DELETE moves pages to the freelist but does not
    shrink the main file, so those bytes are still filesystem-used yet reusable by SQLite.
    """
    target = Path(directory) if directory else Path(".")
    while not target.exists() and target != target.parent:
        target = target.parent
    try:
        st = os.statvfs(target)
        total = st.f_frsize * st.f_blocks
        free = st.f_frsize * st.f_bavail
        used = total - st.f_frsize * st.f_bfree
        raw_percent = used / total * 100 if total else None
        freelist = _sqlite_freelist_stats(db_path, conn) if db_path or conn is not None else {
            "freelist_pages": 0, "freelist_bytes": 0,
        }
        # Clamp only for the arithmetic; retain the measured value separately for diagnostics.
        accounted_free = min(max(0, int(freelist.get("freelist_bytes") or 0)), used)
        effective_used = used - accounted_free
        effective_free = free + accounted_free
        exact_percent = effective_used / total * 100 if total else None
        result = {
            "path": str(target),
            "total_bytes": total,
            "free_bytes": effective_free,
            "used_bytes": effective_used,
            "total_mib": _mb(total),
            "free_mib": _mb(effective_free),
            "used_mib": _mb(effective_used),
            "used_percent": round(exact_percent, 2) if exact_percent is not None else None,
            "used_percent_exact": exact_percent,
            "filesystem_used_bytes": used,
            "filesystem_free_bytes": free,
            "filesystem_used_mib": _mb(used),
            "filesystem_free_mib": _mb(free),
            "filesystem_used_percent": round(raw_percent, 2) if raw_percent is not None else None,
            "filesystem_used_percent_exact": raw_percent,
            "sqlite_freelist_pages": freelist.get("freelist_pages"),
            "sqlite_freelist_bytes": freelist.get("freelist_bytes"),
            "sqlite_freelist_mib": _mb(freelist.get("freelist_bytes")),
        }
        if freelist.get("error"):
            result["freelist_error"] = freelist["error"]
            log.warning("STORAGE_CLEANUP freelist unavailable; using raw filesystem usage: %s",
                        freelist["error"])
        return result
    except OSError as exc:
        return {
            "path": str(target), "error": f"{type(exc).__name__}: {exc}",
            "used_percent": None, "used_percent_exact": None,
        }


def _alert_day(now_ms: int) -> str:
    return datetime.fromtimestamp(now_ms / 1000, TIRANA).date().isoformat()


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    tmp.replace(path)


class DailyAlertGate:
    """At most one successful alert per Tirana day, with best-effort restart persistence.

    The in-memory day is set even when the small state-file write fails, so a full disk cannot
    disable alerts or cause repeated sends in the same process. If the process restarts after
    every state write has failed, cross-restart deduplication cannot be guaranteed.
    """

    def __init__(self, path: str | Path, *, writer: Callable[[Path, str], None] | None = None):
        self.path = Path(path)
        self._writer = writer or _atomic_write
        self._last_alert_day = self._read()

    def _read(self) -> str | None:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                log.warning("STORAGE_CLEANUP alert state ignored path=%s error=expected JSON object; using memory only",
                            self.path)
                return None
            day = payload.get("last_alert_date")
            return day if isinstance(day, str) else None
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError) as exc:
            log.warning("STORAGE_CLEANUP alert state read failed path=%s error=%s; using memory only",
                        self.path, exc)
            return None

    def allows(self, now_ms: int) -> bool:
        return _alert_day(now_ms) != self._last_alert_day

    def mark(self, now_ms: int) -> None:
        day = _alert_day(now_ms)
        self._last_alert_day = day
        try:
            self._writer(self.path, json.dumps({"last_alert_date": day}, sort_keys=True))
        except Exception as exc:
            log.warning("STORAGE_CLEANUP alert state write failed path=%s error=%s; "
                        "Telegram delivery continues with in-memory daily dedup", self.path, exc)
