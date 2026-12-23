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
- Nothing here runs automatically. Every mutating helper must be called explicitly by the
  operator, and every one of them is dry-run by default.
- No helper in this module can touch setup / contract / audit / dedup state:
  `zf_setups`, `zf_events`, `zf_signals`, `zf_outbox`, `zf_shadow_comparisons`,
  `zf_legacy_watches`, `zf_post_signal`, `zf_replay_runs` and `schema_migrations` are
  explicitly protected. The only table any retention helper may prune is `zf_agent_reports`.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

# Tables that hold setup / contract / audit / dedup state. NEVER pruned by this module.
PROTECTED_TABLES = (
    "zf_setups",
    "zf_events",
    "zf_signals",
    "zf_outbox",
    "zf_shadow_comparisons",
    "zf_legacy_watches",
    "zf_post_signal",
    "zf_replay_runs",
    "schema_migrations",
)

# The ONLY table retention may ever touch (write-only diagnostic snapshots, no readers).
PRUNABLE_TABLES = ("zf_agent_reports",)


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
    """Smallest safe recovery, derived from the measured report. PROPOSAL ONLY - nothing runs."""
    ar = report.get("agent_reports") or {}
    steps: list[dict[str, Any]] = [
        {
            "step": 1,
            "action": "BACKUP (non-destructive, consistent)",
            "detail": ("Use the SQLite online backup API to copy the database to a file OUTSIDE the "
                       "volume (or to operator-controlled storage) BEFORE any other step. "
                       "python -c \"from zf_v6.storage_report import backup_database; "
                       "print(backup_database('<db path>', '<backup path>'))\""),
        },
        {
            "step": 2,
            "action": "MEASURE (this report)",
            "detail": "Confirm which object dominates before changing anything.",
        },
    ]
    if ar.get("rows"):
        steps.append({
            "step": 3,
            "action": "RETENTION on zf_agent_reports ONLY (dry-run first)",
            "detail": (f"Keep the newest N snapshots per setup. Dry run: "
                       f"prune_agent_reports(db_path, keep_last_per_setup=5, dry_run=True). "
                       f"Nothing outside zf_agent_reports can be touched; setup/contract/audit/dedup "
                       f"tables are refused."),
            "measured_rows": ar.get("rows"),
            "measured_mib": ar.get("estimated_mib"),
        })
    steps.append({
        "step": 4,
        "action": "CHECKPOINT the WAL (explicit, safe)",
        "detail": "checkpoint_wal(db_path, mode='TRUNCATE') AFTER the backup, only if the WAL is large.",
    })
    steps.append({
        "step": 5,
        "action": "RECLAIM free pages (optional, after backup only)",
        "detail": ("VACUUM returns freed pages to the filesystem; it needs temporary free space "
                   "comparable to the database size, so only run it once space exists and only "
                   "after the backup is verified."),
    })
    return {
        "automatic": False,
        "nothing_runs_automatically": True,
        "never_delete": ["the database file", "the -wal/-shm files", "the Railway volume"],
        "protected_tables": list(PROTECTED_TABLES),
        "prunable_tables": list(PRUNABLE_TABLES),
        "steps": steps,
        "root_cause_fix": (
            "The unbounded producer itself is fixed in code (bounded agent-report snapshots), so "
            "growth stops without enlarging the volume and without deleting anything."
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
    """Bounded retention for the write-only agent-report snapshots.

    DRY RUN BY DEFAULT. Refuses every table except `zf_agent_reports`, so setup / contract /
    audit / dedup state can never be touched. Never runs automatically.
    """
    if table not in PRUNABLE_TABLES:
        raise ValueError(
            f"refusing to prune {table!r}: only {PRUNABLE_TABLES} may ever be pruned; "
            f"protected tables are {list(PROTECTED_TABLES)}"
        )
    if not isinstance(keep_last_per_setup, int) or keep_last_per_setup < 1:
        raise ValueError("keep_last_per_setup must be an integer >= 1")
    path = Path(db_path)
    conn = sqlite3.connect(str(path), timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        total = conn.execute("SELECT count(*) FROM zf_agent_reports").fetchone()[0]
        victims = conn.execute(
            """
            SELECT id FROM (
                SELECT id, row_number() OVER (
                    PARTITION BY setup_id, setup_version ORDER BY snapshot_ts_ms DESC, id DESC
                ) AS rn FROM zf_agent_reports
            ) WHERE rn > ?
            """,
            (keep_last_per_setup,),
        ).fetchall()
        victim_ids = [r["id"] for r in victims]
        freed_estimate = 0
        if victim_ids:
            q = ",".join("?" for _ in victim_ids)
            freed_estimate = conn.execute(
                f"SELECT COALESCE(sum(length(reports_json)), 0) FROM zf_agent_reports WHERE id IN ({q})",
                victim_ids).fetchone()[0]
        deleted = 0
        if not dry_run and victim_ids:
            q = ",".join("?" for _ in victim_ids)
            cur = conn.execute(f"DELETE FROM zf_agent_reports WHERE id IN ({q})", victim_ids)
            deleted = cur.rowcount
        after_total = conn.execute("SELECT count(*) FROM zf_agent_reports").fetchone()[0]
        return {
            "table": table,
            "dry_run": bool(dry_run),
            "keep_last_per_setup": keep_last_per_setup,
            "rows_before": total,
            "rows_matching_retention": len(victim_ids),
            "rows_deleted": deleted,
            "rows_after": after_total,
            "estimated_reclaim_bytes": freed_estimate,
            "estimated_reclaim_mib": _mb(freed_estimate),
            "protected_tables_untouched": list(PROTECTED_TABLES),
            "note": ("DRY RUN: nothing was deleted." if dry_run
                     else "Only zf_agent_reports rows were deleted; run backup_database first and "
                          "checkpoint_wal/VACUUM afterwards to return pages to the filesystem."),
        }
    finally:
        conn.close()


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
    lines.append("recovery proposal (NOTHING RUNS AUTOMATICALLY):")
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
