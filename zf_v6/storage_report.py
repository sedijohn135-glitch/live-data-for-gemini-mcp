"""Task 23: READ-ONLY Unified v6.1 storage diagnostic and safe recovery helpers.

WHY THIS EXISTS
Railway reports the mounted volume at 99% of 500 MB while only ~12 Unified setups exist.
Measured locally (docs/TASK23_STORAGE_REPORT.md) the cause was an unbounded, write-only
`zf_agent_reports` producer. This module produces the MEASURED evidence from the real
deployment instead of guessing, and provides explicitly-invoked, non-destructive recovery
helpers.

SAFETY CONTRACT
- `storage_report()` is strictly READ-ONLY: only SELECT / PRAGMA / stat calls. It never writes,
  never deletes, never checkpoints, never vacuums, never opens the database read-write
  (it uses a read-only URI connection).
- Mutating helpers in THIS module remain explicitly invoked and dry-run by default where
  applicable. Production's separate `storage_cleanup` module runs automatically at startup and
  every six hours, subject to `ZF_V6_PRUNE_REPORTS=false`.
- No helper in this module can touch setup / contract / audit / dedup / emission state:
  `zf_setups`, `zf_events`, `zf_signals`, `zf_outbox`, `zf_event_log`,
  `zf_shadow_comparisons`, `zf_emission_authorizations`, `zf_legacy_watches`,
  `zf_post_signal`, `zf_replay_runs` and `schema_migrations` are explicitly protected.
  Only the two diagnostic tables `zf_agent_reports` and `zf_agent_policy_shadow` may be
  pruned, each with its own documented retention partition.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from .storage_cleanup import (
    PRUNABLE_TABLES,
    PROTECTED_TABLES,
    STARTUP_MAX_BATCHES_PER_TABLE,
)


def _ro_connect(db_path: str | Path) -> sqlite3.Connection:
    """Open the database STRICTLY read-only (URI mode) - impossible to write by accident."""
    uri = f"file:{Path(db_path).absolute()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def _file_size(path: str | Path) -> int:
    """File size in bytes; 0 when the file simply does not exist, -1 when it cannot be read."""
    try:
        return os.path.getsize(path)
    except FileNotFoundError:
        return 0
    except OSError:
        return -1


def _mb(n: int) -> float:
    return round(n / 1024 / 1024, 3) if n is not None and n >= 0 else -1.0


def list_large_files(directory: str | Path | None, limit: int = 25) -> list[dict[str, Any]]:
    """Largest files under `directory` (typically the mounted volume), read-only."""
    if directory is None:
        return []
    root = Path(directory)
    if not root.exists():
        return []
    found: list[tuple[int, str]] = []
    for p in root.rglob("*"):
        try:
            if p.is_file():
                found.append((p.stat().st_size, str(p)))
        except OSError:
            continue
    found.sort(reverse=True)
    return [
        {"path": path, "bytes": size, "mib": _mb(size)}
        for size, path in found[:limit]
    ]


def volume_usage(directory: str | Path | None) -> dict[str, Any]:
    """Free/total space of the filesystem holding `directory` (statvfs, read-only)."""
    target = Path(directory) if directory else Path(".")
    while not target.exists() and target != target.parent:
        target = target.parent
    try:
        st = os.statvfs(target)
        total = st.f_frsize * st.f_blocks
        free = st.f_frsize * st.f_bavail
        used = total - st.f_frsize * st.f_bfree
        return {
            "path": str(target),
            "total_bytes": total, "total_mib": _mb(total),
            "used_bytes": used, "used_mib": _mb(used),
            "free_bytes": free, "free_mib": _mb(free),
            "used_percent": round(used / total * 100, 2) if total else None,
        }
    except OSError as exc:
        return {"path": str(target), "error": f"{type(exc).__name__}: {exc}"}


def storage_report(db_path: str | Path, *, data_dir: str | Path | None = None,
                   top_objects: int = 15) -> dict[str, Any]:
    """MEASURED, strictly read-only storage report for the Unified v6.1 database.

    Safe to run against production at any time: it opens the file read-only and issues only
    SELECT/PRAGMA statements. It never deletes, checkpoints or rewrites anything.
    """
    path = Path(db_path)
    report: dict[str, Any] = {
        "tool": "zf_v6.storage_report",
        "generated_at_ms": int(time.time() * 1000),
        "read_only": True,
        "db_path": str(path.absolute()),
        "exists": path.exists(),
    }
    for suffix, key in (("", "main"), ("-wal", "wal"), ("-shm", "shm"), ("-journal", "journal")):
        report[f"{key}_bytes"] = _file_size(str(path) + suffix)
        report[f"{key}_mib"] = _mb(report[f"{key}_bytes"])
    report["sqlite_total_bytes"] = sum(
        v for k, v in report.items() if k.endswith("_bytes") and isinstance(v, int) and v > 0
    )
    report["sqlite_total_mib"] = _mb(report["sqlite_total_bytes"])
    report["volume"] = volume_usage(data_dir or path.parent)
    report["largest_files"] = list_large_files(data_dir or path.parent)

    if not path.exists():
        report["error"] = "database file not found at the configured path"
        return report

    conn = _ro_connect(path)
    try:
        def one(sql: str, default=None):
            try:
                row = conn.execute(sql).fetchone()
                return row[0] if row is not None else default
            except sqlite3.Error:
                return default

        report["journal_mode"] = str(one("PRAGMA journal_mode", "unknown"))
        report["page_size"] = one("PRAGMA page_size")
        report["page_count"] = one("PRAGMA page_count")
        report["freelist_count"] = one("PRAGMA freelist_count")
        report["auto_vacuum"] = one("PRAGMA auto_vacuum")
        report["wal_autocheckpoint"] = one("PRAGMA wal_autocheckpoint")
        report["schema_version"] = one("SELECT COALESCE(MAX(version), 0) FROM schema_migrations")

        tables: dict[str, Any] = {}
        names = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()]
        for name in names:
            entry: dict[str, Any] = {}
            try:
                entry["rows"] = conn.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
            except sqlite3.Error as exc:
                entry["error"] = str(exc)
            entry["protected"] = name in PROTECTED_TABLES
            tables[name] = entry
        report["tables"] = tables

        # Exact per-object byte usage (dbstat is compiled in on Railway's CPython builds;
        # when unavailable we say so instead of estimating).
        objects: list[dict[str, Any]] = []
        try:
            for row in conn.execute(
                "SELECT name, sum(pgsize) AS sz FROM dbstat GROUP BY name ORDER BY sz DESC LIMIT ?",
                (top_objects,),
            ).fetchall():
                objects.append({"name": row["name"], "bytes": row["sz"], "mib": _mb(row["sz"])})
            report["largest_objects"] = objects
            total_dbstat = conn.execute("SELECT sum(pgsize) FROM dbstat").fetchone()[0]
            report["dbstat_total_bytes"] = total_dbstat
            report["largest_objects_note"] = "exact page-level bytes (dbstat)"
        except sqlite3.Error as exc:
            report["largest_objects"] = []
            report["largest_objects_note"] = f"dbstat unavailable ({exc}); sizes not estimated"

        # Growth evidence for the known producer
        ar: dict[str, Any] = {}
        try:
            ar["rows"] = conn.execute("SELECT count(*) FROM zf_agent_reports").fetchone()[0]
            agg = conn.execute(
                "SELECT avg(length(reports_json)) a, min(length(reports_json)) mn, "
                "max(length(reports_json)) mx, min(snapshot_ts_ms) oldest, max(snapshot_ts_ms) newest "
                "FROM zf_agent_reports").fetchone()
            ar["avg_reports_json_bytes"] = int(agg["a"]) if agg["a"] else 0
            ar["min_reports_json_bytes"] = agg["mn"] or 0
            ar["max_reports_json_bytes"] = agg["mx"] or 0
            ar["oldest_snapshot_ts_ms"] = agg["oldest"]
            ar["newest_snapshot_ts_ms"] = agg["newest"]
            ar["distinct_setups"] = conn.execute(
                "SELECT count(DISTINCT setup_id || ':v' || setup_version) FROM zf_agent_reports").fetchone()[0]
            if agg["oldest"] and agg["newest"] and agg["newest"] > agg["oldest"]:
                span_ms = agg["newest"] - agg["oldest"]
                ar["span_hours"] = round(span_ms / 3_600_000, 3)
                ar["rows_per_hour"] = round(ar["rows"] / (span_ms / 3_600_000), 1)
            now = int(time.time() * 1000)
            for label, window in (("last_hour", 3_600_000), ("last_day", 86_400_000)):
                ar[f"rows_{label}"] = conn.execute(
                    "SELECT count(*) FROM zf_agent_reports WHERE snapshot_ts_ms >= ?",
                    (now - window,)).fetchone()[0]
            ar["estimated_bytes"] = ar["rows"] * ar["avg_reports_json_bytes"]
            ar["estimated_mib"] = _mb(ar["estimated_bytes"])
        except sqlite3.Error as exc:
            ar["error"] = str(exc)
        report["agent_reports"] = ar

        # Setup / outbox / event inventory (protected state - reported, never touched)
        inv: dict[str, Any] = {}
        try:
            inv["setups_total"] = conn.execute("SELECT count(*) FROM zf_setups").fetchone()[0]
            inv["setups_by_status"] = {
                r["engine_status"]: r["n"] for r in conn.execute(
                    "SELECT engine_status, count(*) n FROM zf_setups GROUP BY engine_status").fetchall()
            }
            inv["outbox_by_state"] = {
                r["state"]: r["n"] for r in conn.execute(
                    "SELECT state, count(*) n FROM zf_outbox GROUP BY state").fetchall()
            }
            inv["signals"] = conn.execute("SELECT count(*) FROM zf_signals").fetchone()[0]
            inv["events"] = conn.execute("SELECT count(*) FROM zf_events").fetchone()[0]
            inv["shadow_comparisons"] = conn.execute(
                "SELECT count(*) FROM zf_shadow_comparisons").fetchone()[0]
        except sqlite3.Error as exc:
            inv["error"] = str(exc)
        report["inventory"] = inv

        report["findings"] = _findings(report)
        report["recovery_proposal"] = recovery_proposal(report)
        return report
    finally:
        conn.close()


def _findings(report: dict[str, Any]) -> list[str]:
    """Evidence-derived statements only - every line is computed from the measured values."""
    out: list[str] = []
    ar = report.get("agent_reports") or {}
    tables = report.get("tables") or {}
    if ar.get("rows"):
        share = ""
        if report.get("sqlite_total_bytes"):
            pct = ar.get("estimated_bytes", 0) / report["sqlite_total_bytes"] * 100
            share = f" (~{pct:.1f}% of the SQLite files)"
        out.append(
            f"zf_agent_reports holds {ar['rows']} rows across {ar.get('distinct_setups')} setups, "
            f"avg {ar.get('avg_reports_json_bytes')} B each ~= {ar.get('estimated_mib')} MiB{share}."
        )
        if ar.get("rows_per_hour"):
            newest = ar.get("newest_snapshot_ts_ms") or 0
            age_min = (report.get("generated_at_ms", 0) - newest) / 60000 if newest else None
            freshness = (
                f"newest snapshot is {age_min:.1f} min old" if age_min is not None and age_min >= 0
                else "newest snapshot timestamp is in the future relative to this host clock"
            )
            out.append(
                f"Over the recorded span ({ar.get('span_hours')} h) it averaged ~{ar['rows_per_hour']} "
                f"rows/hour; {ar.get('rows_last_hour')} rows in the last hour and "
                f"{ar.get('rows_last_day')} in the last 24h by this host's clock ({freshness})."
            )
    wal = report.get("wal_bytes", 0)
    if wal and wal > 0:
        out.append(f"WAL file is {report.get('wal_mib')} MiB "
                   f"(journal_mode={report.get('journal_mode')}, wal_autocheckpoint={report.get('wal_autocheckpoint')}).")
    else:
        out.append(f"No WAL growth observed (wal_bytes={wal}, journal_mode={report.get('journal_mode')}).")
    jm = report.get("journal_bytes", -1)
    if isinstance(jm, int) and jm > 0:
        out.append(f"A rollback journal file exists: {report.get('journal_mib')} MiB.")
    for name in ("zf_event_log", "zf_events", "zf_outbox", "zf_signals", "zf_shadow_comparisons"):
        entry = tables.get(name) or {}
        if "rows" in entry:
            out.append(f"{name}: {entry['rows']} rows (protected audit/dedup state - never pruned).")
    vol = report.get("volume") or {}
    if vol.get("used_percent") is not None:
        out.append(f"Volume {vol.get('path')}: {vol.get('used_percent')}% used, "
                   f"{vol.get('free_mib')} MiB free of {vol.get('total_mib')} MiB.")
    return out


def recovery_proposal(report: dict[str, Any]) -> dict[str, Any]:
    """Measured recovery status; automatic work is limited to two diagnostic tables."""
    ar = report.get("agent_reports") or {}
    steps: list[dict[str, Any]] = [
        {
            "step": 1,
            "action": "MEASURE (this read-only report)",
            "detail": "Confirm which file/object dominates before any operator action.",
        },
        {
            "step": 2,
            "action": "AUTOMATIC RETENTION on two diagnostic tables ONLY",
            "detail": ("storage_cleanup runs bounded batches at startup then finishes in the background, "
                       "and repeats every 6 hours; keeps 5 reports/(setup_id,setup_version) and "
                       "5 shadow rows/setup_id, deletes at most 100 rows/batch, and runs "
                       "wal_checkpoint(TRUNCATE) initially and after every batch. "
                       "Set ZF_V6_PRUNE_REPORTS=false to opt out."),
            "measured_rows": ar.get("rows"),
            "measured_mib": ar.get("estimated_mib"),
        },
        {
            "step": 3,
            "action": "VERIFY files, WAL and freelist",
            "detail": ("STORAGE_CLEANUP logs report main/WAL/SHM sizes, deleted rows and free pages. "
                       "DELETE without VACUUM does not guarantee main-file shrink at OS level; no "
                       "VACUUM, backup, other-table pruning, or other DATA_DIR deletion is proposed."),
        },
    ]
    return {
        "automatic": True,
        "nothing_runs_automatically": False,
        "automatic_cleanup": {
            "module": "zf_v6.storage_cleanup",
            "startup_before_migrations": True,
            "startup_max_batches_per_table": STARTUP_MAX_BATCHES_PER_TABLE,
            "startup_remainder": "background thread with a separate SQLite connection",
            "interval_seconds": 6 * 60 * 60,
            "keep_last_per_setup": 5,
            "retention_partitions": {
                "zf_agent_reports": ["setup_id", "setup_version"],
                "zf_agent_policy_shadow": ["setup_id"],
            },
            "batch_size": 100,
            "checkpoint_mode": "TRUNCATE",
            "opt_out_env": "ZF_V6_PRUNE_REPORTS=false",
        },
        "never_delete": ["the database file", "the -wal/-shm files", "the Railway volume"],
        "protected_tables": list(PROTECTED_TABLES),
        "prunable_tables": list(PRUNABLE_TABLES),
        "steps": steps,
        "root_cause_fix": (
            "Agent-report and policy-shadow producers are bounded and old diagnostic rows have "
            "automatic retention; other growth candidates are reported separately and are never "
            "deleted automatically."
        ),
    }


# ----------------------------------------------------------------------------------------
# Explicitly-invoked recovery helpers. NEVER called automatically. Dry-run by default.
# ----------------------------------------------------------------------------------------
def backup_database(db_path: str | Path, dest_path: str | Path) -> dict[str, Any]:
    """Consistent copy via the SQLite ONLINE BACKUP API. Safe on a live database; deletes nothing."""
    src_path = Path(db_path)
    dst_path = Path(dest_path)
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    if dst_path.exists():
        raise ValueError(f"refusing to overwrite an existing backup file: {dst_path}")
    started = int(time.time() * 1000)
    src = _ro_connect(src_path)
    dst = sqlite3.connect(str(dst_path))
    try:
        with dst:
            src.backup(dst)
    finally:
        dst.close()
        src.close()
    return {
        "source": str(src_path.absolute()),
        "destination": str(dst_path.absolute()),
        "backup_bytes": _file_size(dst_path),
        "backup_mib": _mb(_file_size(dst_path)),
        "duration_ms": int(time.time() * 1000) - started,
        "deleted_anything": False,
    }


def checkpoint_wal(db_path: str | Path, mode: str = "PASSIVE") -> dict[str, Any]:
    """Explicit WAL checkpoint. Modes: PASSIVE (default, safest), FULL, RESTART, TRUNCATE."""
    mode_u = str(mode).strip().upper()
    if mode_u not in ("PASSIVE", "FULL", "RESTART", "TRUNCATE"):
        raise ValueError(f"unsupported checkpoint mode: {mode!r}")
    path = Path(db_path)
    before = {s: _file_size(str(path) + s) for s in ("", "-wal", "-shm")}
    conn = sqlite3.connect(str(path), timeout=30, isolation_level=None)
    try:
        row = conn.execute(f"PRAGMA wal_checkpoint({mode_u});").fetchone()
        result = {"busy": row[0], "log_frames": row[1], "checkpointed_frames": row[2]}
    finally:
        conn.close()
    after = {s: _file_size(str(path) + s) for s in ("", "-wal", "-shm")}
    return {
        "mode": mode_u,
        "result": result,
        "before_bytes": before,
        "after_bytes": after,
        "note": "No rows were deleted; a checkpoint only moves committed WAL frames into the main database.",
    }


def prune_agent_reports(db_path: str | Path, *, keep_last_per_setup: int = 5,
                        table: str = "zf_agent_reports", dry_run: bool = True) -> dict[str, Any]:
    """Explicit wrapper around the same bounded, checkpointed retention used automatically.

    Dry-run remains the default and performs no writes/checkpoints/sidecar creation. It uses an
    immutable read only when WAL/journal is empty and refuses a live WAL rather than reading
    stale pages. Non-dry-run deletes at most 100 rows per transaction with TRUNCATE initially
    and after every batch; no VACUUM or backup is invoked. The environment opt-out controls
    automatic runs, not this explicit call.
    """
    from .storage_cleanup import cleanup_agent_reports

    return cleanup_agent_reports(
        db_path, phase="manual", keep_last_per_setup=keep_last_per_setup,
        table=table, dry_run=dry_run,
    )


def format_report(report: dict[str, Any]) -> str:
    """Human-readable rendering of `storage_report` for operator logs."""
    lines = [
        "=== Unified v6.1 STORAGE REPORT (read-only) ===",
        f"generated_at_ms : {report.get('generated_at_ms')}",
        f"db_path         : {report.get('db_path')}  (exists={report.get('exists')})",
        f"main /wal /shm  : {report.get('main_mib')} / {report.get('wal_mib')} / {report.get('shm_mib')} MiB"
        + (f"  / journal {report.get('journal_mib')} MiB" if (report.get('journal_bytes') or 0) > 0 else ""),
        f"sqlite total    : {report.get('sqlite_total_mib')} MiB",
        f"journal_mode    : {report.get('journal_mode')}   wal_autocheckpoint={report.get('wal_autocheckpoint')}",
        f"schema_version  : {report.get('schema_version')}",
    ]
    vol = report.get("volume") or {}
    lines.append(f"volume          : {vol.get('path')} {vol.get('used_percent')}% used, "
                 f"{vol.get('free_mib')} MiB free of {vol.get('total_mib')} MiB")
    lines.append("")
    lines.append("findings:")
    for f in report.get("findings") or []:
        lines.append(f"  - {f}")
    lines.append("")
    lines.append("largest objects:")
    for o in (report.get("largest_objects") or [])[:10]:
        lines.append(f"  - {o['name']}: {o['mib']} MiB")
    lines.append("")
    lines.append("tables (rows; protected state is never pruned):")
    for name, entry in sorted((report.get("tables") or {}).items()):
        flag = " [PROTECTED]" if entry.get("protected") else ""
        lines.append(f"  - {name}: {entry.get('rows')}{flag}")
    lines.append("")
    lines.append("recovery status (automatic cleanup is limited to two diagnostic tables):")
    for s in (report.get("recovery_proposal") or {}).get("steps") or []:
        lines.append(f"  {s['step']}. {s['action']}: {s['detail']}")
    return "\n".join(lines)


if __name__ == "__main__":  # pragma: no cover - operator CLI
    import sys

    target = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("ZF_V6_DB_PATH", "data/zf_v6.db")
    data_dir = sys.argv[2] if len(sys.argv) > 2 else os.environ.get("DATA_DIR")
    rep = storage_report(target, data_dir=data_dir)
    print(format_report(rep))
    print()
    print(json.dumps(rep, ensure_ascii=False, indent=2, default=str))
