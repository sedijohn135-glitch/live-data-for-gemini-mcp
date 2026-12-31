"""SQLite persistence & forward schema migration runner for MULTISNIPER07 v6.0.

Survives Railway restarts deterministically:
- Stores full structured execution contracts, ILOS/Trap/Collection/PDA/Model state,
  processed tick/bar watermarks (deduplication & out-of-order protection),
  append-only event audit log, deduplicated signals with market evidence JSON,
  legacy non-executable watches, and deterministic replay run metrics.
"""
import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from .storage_cleanup import (
    PRUNABLE_TABLES,
    STARTUP_MAX_BATCHES_PER_TABLE,
    cleanup_agent_reports,
    log_cleanup_failure,
    log_table_row_counts,
    prune_reports_enabled,
)

MIGRATIONS_DIR = Path(__file__).with_name("migrations")


class ZFDatabase:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), timeout=30, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        # Opening SQLite may create an empty file, but no WAL/migration/application write happens
        # before this bounded foreground cleanup of EXISTING diagnostic tables. Any remainder
        # continues after the PRAGMAs on a separate connection. Errors never escape into startup.
        self.startup_cleanup_result = None  # backwards-compatible report-specific result
        self.startup_cleanup_results: dict[str, dict[str, Any]] = {}
        self.startup_background_cleanup_results: dict[str, dict[str, Any]] = {}
        self.startup_table_row_counts: dict[str, int | None] = {}
        self.startup_cleanup_thread: threading.Thread | None = None
        if prune_reports_enabled():
            for table in PRUNABLE_TABLES:
                try:
                    result = cleanup_agent_reports(
                        self.conn, phase="startup", table=table,
                        max_batches=STARTUP_MAX_BATCHES_PER_TABLE,
                    )
                except Exception as exc:  # argument/programming errors are non-fatal too
                    result = {"ok": False, "completed": False, "background_required": False,
                              "error": f"{type(exc).__name__}: {exc}"}
                    log_cleanup_failure("startup", exc, self.db_path, conn=self.conn)
                self.startup_cleanup_results[table] = result
                if table == "zf_agent_reports":
                    self.startup_cleanup_result = result
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA foreign_keys=ON;")
        self.conn.execute("PRAGMA busy_timeout=10000;")
        if any(result.get("background_required") for result in self.startup_cleanup_results.values()):
            # Use a separate connection: the startup connection remains owned by the caller's
            # thread and SQLite's default same-thread check stays enabled.
            self.startup_cleanup_thread = threading.Thread(
                target=self._finish_startup_cleanup,
                name="zf-storage-startup-cleanup",
                daemon=True,
            )
            self.startup_cleanup_thread.start()

    def _finish_startup_cleanup(self) -> None:
        """Finish only tables whose bounded foreground pass left committed work remaining."""
        for table in PRUNABLE_TABLES:
            foreground = self.startup_cleanup_results.get(table) or {}
            if not foreground.get("background_required"):
                continue
            try:
                result = cleanup_agent_reports(
                    self.db_path, phase="startup_background", table=table,
                )
            except Exception as exc:  # defensive: maintenance must never kill the process
                result = {"ok": False, "completed": False,
                          "error": f"{type(exc).__name__}: {exc}"}
                log_cleanup_failure("startup_background", exc, self.db_path)
            self.startup_background_cleanup_results[table] = result

    def wait_for_startup_cleanup(self, timeout: float | None = None) -> bool:
        """Wait for background retention (used by tests/shutdown); False means still running."""
        thread = self.startup_cleanup_thread
        if thread is None:
            return True
        if thread is not threading.current_thread():
            thread.join(timeout)
        return not thread.is_alive()

    def close(self) -> None:
        self.conn.close()

    def migrate(self, now_ms: int = 0) -> list[int]:
        """Apply all unapplied SQL migrations in sorted version order. Returns newly applied versions."""
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at_ms INTEGER NOT NULL
            )
            """
        )
        applied = {
            int(row["version"])
            for row in self.conn.execute("SELECT version FROM schema_migrations").fetchall()
        }
        newly: list[int] = []
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            prefix = path.name.split("_", 1)[0]
            version = int(prefix)
            if version in applied:
                continue
            sql = path.read_text(encoding="utf-8")
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                # executescript commits implicitly in sqlite3; run statements manually inside transaction
                for stmt in _split_sql(sql):
                    self.conn.execute(stmt)
                self.conn.execute(
                    "INSERT INTO schema_migrations (version, name, applied_at_ms) VALUES (?, ?, ?)",
                    (version, path.name, now_ms),
                )
                self.conn.execute("COMMIT")
                newly.append(version)
            except Exception:
                self.conn.execute("ROLLBACK")
                raise
        # Called on every open (even when no migration is pending), after all tables exist.
        self.startup_table_row_counts = log_table_row_counts(self.conn)
        return newly

    def schema_version(self) -> int:
        row = self.conn.execute("SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations").fetchone()
        return int(row["v"]) if row else 0

    def upsert_setup(self, row: dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO zf_setups (
                setup_id, setup_version, strategy_version, contract_version, symbol, side,
                scenario_priority, scenario_status, engine_status,
                setup_valid, confirmation_complete, execution_valid, zero_float_status,
                permanent_invalidation, invalidation_reason, invalidation_ts_ms,
                needs_reanalysis_reason, objective_status,
                created_at_ms, valid_until_ms, last_tick_ms, last_tick_seq,
                last_closed_bar_ms_json, contract_json, state_json, updated_at_ms
            ) VALUES (
                :setup_id, :setup_version, :strategy_version, :contract_version, :symbol, :side,
                :scenario_priority, :scenario_status, :engine_status,
                :setup_valid, :confirmation_complete, :execution_valid, :zero_float_status,
                :permanent_invalidation, :invalidation_reason, :invalidation_ts_ms,
                :needs_reanalysis_reason, :objective_status,
                :created_at_ms, :valid_until_ms, :last_tick_ms, :last_tick_seq,
                :last_closed_bar_ms_json, :contract_json, :state_json, :updated_at_ms
            )
            ON CONFLICT(setup_id, setup_version) DO UPDATE SET
                engine_status=excluded.engine_status,
                setup_valid=excluded.setup_valid,
                confirmation_complete=excluded.confirmation_complete,
                execution_valid=excluded.execution_valid,
                zero_float_status=excluded.zero_float_status,
                permanent_invalidation=excluded.permanent_invalidation,
                invalidation_reason=excluded.invalidation_reason,
                invalidation_ts_ms=excluded.invalidation_ts_ms,
                needs_reanalysis_reason=excluded.needs_reanalysis_reason,
                objective_status=excluded.objective_status,
                last_tick_ms=excluded.last_tick_ms,
                last_tick_seq=excluded.last_tick_seq,
                last_closed_bar_ms_json=excluded.last_closed_bar_ms_json,
                state_json=excluded.state_json,
                updated_at_ms=excluded.updated_at_ms
            """,
            row,
        )

    def get_setup(self, setup_id: str, setup_version: int) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM zf_setups WHERE setup_id = ? AND setup_version = ?",
            (setup_id, setup_version),
        ).fetchone()
        return dict(row) if row else None

    def list_setups(self, symbol: str | None = None, active_only: bool = False) -> list[dict]:
        clauses, params = [], []
        if symbol:
            clauses.append("symbol = ?")
            params.append(symbol.upper())
        if active_only:
            clauses.append("engine_status IN ('WATCHING', 'CONFIRMED_AWAITING_ENTRY')")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self.conn.execute(
            f"SELECT * FROM zf_setups {where} ORDER BY symbol, scenario_priority, updated_at_ms DESC",
            params,
        ).fetchall()
        return [dict(r) for r in rows]

    def clear_symbol(self, symbol: str, now_ms: int, reason: str = "cleared with clear_v6") -> int:
        cur = self.conn.execute(
            """
            UPDATE zf_setups
            SET engine_status = 'CANCELLED',
                execution_valid = 0,
                zero_float_status = 'DENIED',
                updated_at_ms = ?,
                needs_reanalysis_reason = ?
            WHERE symbol = ? AND engine_status IN ('WATCHING', 'CONFIRMED_AWAITING_ENTRY')
            """,
            (now_ms, reason, symbol.upper()),
        )
        return cur.rowcount

    def record_event(self, event_key: str, setup_id: str, setup_version: int,
                     event_type: str, event_ts_ms: int, payload: dict, now_ms: int) -> bool:
        """Append-only idempotent event. Returns True if newly inserted, False if duplicate."""
        cur = self.conn.execute(
            """
            INSERT OR IGNORE INTO zf_events
                (event_key, setup_id, setup_version, event_type, event_ts_ms, payload_json, created_at_ms)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (event_key, setup_id, setup_version, event_type, event_ts_ms,
             json.dumps(payload, ensure_ascii=False, sort_keys=True), now_ms),
        )
        return cur.rowcount == 1

    def list_events(self, setup_id: str, setup_version: int) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM zf_events WHERE setup_id = ? AND setup_version = ? ORDER BY event_ts_ms, id",
            (setup_id, setup_version),
        ).fetchall()
        return [dict(r) for r in rows]

    def insert_signal(self, sig: dict[str, Any]) -> bool:
        """Insert a deduplicated final signal atomically. Returns True if newly inserted."""
        cur = self.conn.execute(
            """
            INSERT OR IGNORE INTO zf_signals (
                dedup_key, setup_id, setup_version, execution_event_key, symbol, side, mode,
                executable_price, quote_side, sl, tp1, tp2, tp3, live_rr, spread,
                primary_model_id, primary_model_name, execution_method, trigger_summary,
                collection_grade, conviction, confirmation_ts_ms, signal_ts_ms,
                telegram_text, delivered_at_ms, evidence_json, shadow_legacy_comparison_json, created_at_ms
            ) VALUES (
                :dedup_key, :setup_id, :setup_version, :execution_event_key, :symbol, :side, :mode,
                :executable_price, :quote_side, :sl, :tp1, :tp2, :tp3, :live_rr, :spread,
                :primary_model_id, :primary_model_name, :execution_method, :trigger_summary,
                :collection_grade, :conviction, :confirmation_ts_ms, :signal_ts_ms,
                :telegram_text, :delivered_at_ms, :evidence_json, :shadow_legacy_comparison_json, :created_at_ms
            )
            """,
            sig,
        )
        return cur.rowcount == 1

    def mark_signal_delivered(self, dedup_key: str, delivered_at_ms: int) -> None:
        self.conn.execute(
            "UPDATE zf_signals SET delivered_at_ms = ? WHERE dedup_key = ?",
            (delivered_at_ms, dedup_key),
        )

    def get_signal(self, dedup_key: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM zf_signals WHERE dedup_key = ?", (dedup_key,)
        ).fetchone()
        return dict(row) if row else None

    def list_signals(self, symbol: str | None = None, setup_id: str | None = None) -> list[dict]:
        clauses, params = [], []
        if symbol:
            clauses.append("symbol = ?")
            params.append(symbol.upper())
        if setup_id:
            clauses.append("setup_id = ?")
            params.append(setup_id)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self.conn.execute(f"SELECT * FROM zf_signals {where} ORDER BY signal_ts_ms, id", params).fetchall()
        return [dict(r) for r in rows]

    def record_legacy_watch(self, symbol: str, slot: str, side: str, watch_data: dict, now_ms: int) -> None:
        self.conn.execute(
            """
            INSERT INTO zf_legacy_watches
                (symbol, slot, side, contract_version, non_executable, watch_json, created_at_ms, updated_at_ms)
            VALUES (?, ?, ?, 'legacy_v0', 1, ?, ?, ?)
            """,
            (symbol.upper(), slot, side.upper(), json.dumps(watch_data, ensure_ascii=False), now_ms, now_ms),
        )

    def cancel_setup(self, setup_id: str, now_ms: int, setup_version: int | None = None,
                     reason: str = "cancelled") -> int:
        """Setup-specific cancellation — leaves unrelated scenarios (e.g. A vs B) completely untouched."""
        if setup_version is not None:
            cur = self.conn.execute(
                """
                UPDATE zf_setups
                SET engine_status = 'CANCELLED', execution_valid = 0, zero_float_status = 'DENIED',
                    updated_at_ms = ?, needs_reanalysis_reason = ?
                WHERE setup_id = ? AND setup_version = ?
                  AND engine_status IN ('WATCHING', 'CONFIRMED_AWAITING_ENTRY')
                """,
                (now_ms, reason, setup_id, setup_version),
            )
        else:
            cur = self.conn.execute(
                """
                UPDATE zf_setups
                SET engine_status = 'CANCELLED', execution_valid = 0, zero_float_status = 'DENIED',
                    updated_at_ms = ?, needs_reanalysis_reason = ?
                WHERE setup_id = ?
                  AND engine_status IN ('WATCHING', 'CONFIRMED_AWAITING_ENTRY')
                """,
                (now_ms, reason, setup_id),
            )
        return cur.rowcount

    def supersede_older_versions(self, setup_id: str, keep_version: int, now_ms: int) -> int:
        """Supersede older active versions of the SAME setup_id ONLY (never touches Scenario B)."""
        cur = self.conn.execute(
            """
            UPDATE zf_setups
            SET engine_status = 'CANCELLED', execution_valid = 0, zero_float_status = 'DENIED',
                updated_at_ms = ?, needs_reanalysis_reason = ?
            WHERE setup_id = ? AND setup_version < ?
              AND engine_status IN ('WATCHING', 'CONFIRMED_AWAITING_ENTRY')
            """,
            (now_ms, f"superseded by v{keep_version}", setup_id, keep_version),
        )
        return cur.rowcount

    def cancel_previous_analyses(self, symbol: str, analysis_created_at_ms: int, now_ms: int, *,
                                 new_setup_id: str, new_setup_version: int) -> int:
        """Cancel older, not-yet-entered v6 analyses of one symbol only.

        ``created_at_ms`` is the analysis grouping key supplied by the structured watch_v6
        contract: scenarios of one analysis share it, so both LONG and SHORT survive. Only
        the two pre-entry active states are eligible; EXECUTABLE_ALERTED and every terminal
        state are deliberately excluded. Only these zf_setups lifecycle fields change; V13,
        zf_post_signal, zf_signals, outbox delivery, entry-gate logic, and order placement are
        never touched.
        """
        cur = self.conn.execute(
            """
            UPDATE zf_setups
            SET engine_status = 'CANCELLED',
                execution_valid = 0,
                zero_float_status = 'DENIED',
                updated_at_ms = ?,
                needs_reanalysis_reason = ?
            WHERE symbol = ?
              AND created_at_ms < ?
              AND engine_status IN ('WATCHING', 'CONFIRMED_AWAITING_ENTRY')
              AND NOT (setup_id = ? AND setup_version = ?)
            """,
            (now_ms, f"superseded by {new_setup_id} v{new_setup_version}", symbol.upper(),
             analysis_created_at_ms, new_setup_id, new_setup_version),
        )
        return cur.rowcount

    def enqueue_outbox(self, item: dict[str, Any]) -> bool:
        """Transactional idempotent outbox insert. Returns True if newly enqueued."""
        cur = self.conn.execute(
            """
            INSERT OR IGNORE INTO zf_outbox (
                outbox_id, dedup_key, setup_id, setup_version, symbol, side, mode, state,
                attempts, telegram_text, valid_entry_low, valid_entry_high,
                candidate_exec_price, quote_side, confirmation_ts_ms,
                first_eligible_event_ts_ms, dispatch_ts_ms, last_error, created_at_ms, updated_at_ms
            ) VALUES (
                :outbox_id, :dedup_key, :setup_id, :setup_version, :symbol, :side, :mode, :state,
                :attempts, :telegram_text, :valid_entry_low, :valid_entry_high,
                :candidate_exec_price, :quote_side, :confirmation_ts_ms,
                :first_eligible_event_ts_ms, :dispatch_ts_ms, :last_error, :created_at_ms, :updated_at_ms
            )
            """,
            item,
        )
        return cur.rowcount == 1

    def enqueue_consolidated_emission(self, item: dict[str, Any], signal: dict[str, Any],
                                      authorization: dict[str, Any]) -> bool:
        """Atomically stage one consolidated outbox row, signal, and authority proof.

        Consolidated mode has no legacy fallback: if any of the three writes fails or the
        dedup key already exists, the transaction is rolled back and nothing is dispatchable.
        Legacy/shadow callers continue to use ``enqueue_outbox``/``insert_signal`` unchanged.
        """
        # Validate the complete bundle before opening the write transaction.  This local import
        # avoids making the low-level database module part of policy initialization.
        from .emission_authority import validate_persisted_emission_identity
        valid, reason = validate_persisted_emission_identity(authorization, item, signal)
        if not valid:
            raise ValueError(f"invalid consolidated emission bundle: {reason}")
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            if not self.enqueue_outbox(item):
                self.conn.execute("ROLLBACK")
                return False
            if not self.insert_signal(signal):
                raise RuntimeError("consolidated signal dedup conflict; emission rolled back")
            self.conn.execute(
                """
                INSERT INTO zf_emission_authorizations (
                    dedup_key, setup_id, setup_version, authority, policy_mode,
                    snapshot_id, provenance_json, created_at_ms
                ) VALUES (
                    :dedup_key, :setup_id, :setup_version, :authority, :policy_mode,
                    :snapshot_id, :provenance_json, :created_at_ms
                )
                """,
                authorization,
            )
            self.conn.execute("COMMIT")
            return True
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise

    def get_emission_authorization(self, dedup_key: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM zf_emission_authorizations WHERE dedup_key = ?", (dedup_key,)
        ).fetchone()
        return dict(row) if row else None

    def list_emission_authorizations(self, setup_id: str | None = None) -> list[dict]:
        if setup_id is None:
            rows = self.conn.execute(
                "SELECT * FROM zf_emission_authorizations ORDER BY created_at_ms, dedup_key"
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM zf_emission_authorizations WHERE setup_id = ? ORDER BY created_at_ms, dedup_key",
                (setup_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_outbox(self, outbox_id: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM zf_outbox WHERE outbox_id = ?", (outbox_id,)).fetchone()
        return dict(row) if row else None

    def list_outbox(self, states: tuple[str, ...] | None = None, symbol: str | None = None) -> list[dict]:
        clauses, params = [], []
        if states:
            clauses.append(f"state IN ({','.join('?' for _ in states)})")
            params.extend(states)
        if symbol:
            clauses.append("symbol = ?")
            params.append(symbol.upper())
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self.conn.execute(f"SELECT * FROM zf_outbox {where} ORDER BY created_at_ms", params).fetchall()
        return [dict(r) for r in rows]

    def list_stuck_outbox(self, states: tuple[str, ...], updated_before_ms: int) -> list[dict]:
        """Read-only: claimed rows not updated since ``updated_before_ms``. No telegram_text is loaded."""
        marks = ",".join("?" for _ in states)
        rows = self.conn.execute(
            f"""
            SELECT outbox_id, setup_id, symbol, state, attempts, updated_at_ms
            FROM zf_outbox
            WHERE state IN ({marks}) AND updated_at_ms <= ?
            ORDER BY updated_at_ms
            """,
            (*states, updated_before_ms),
        ).fetchall()
        return [dict(r) for r in rows]

    def update_outbox_state(self, outbox_id: str, state: str, now_ms: int, *,
                            attempts: int | None = None, dispatch_ts_ms: int | None = None,
                            last_error: str | None = None) -> None:
        fields = ["state = ?", "updated_at_ms = ?"]
        params: list[Any] = [state, now_ms]
        if attempts is not None:
            fields.append("attempts = ?")
            params.append(attempts)
        if dispatch_ts_ms is not None:
            fields.append("dispatch_ts_ms = ?")
            params.append(dispatch_ts_ms)
        if last_error is not None:
            fields.append("last_error = ?")
            params.append(last_error)
        params.append(outbox_id)
        self.conn.execute(f"UPDATE zf_outbox SET {', '.join(fields)} WHERE outbox_id = ?", params)

    def claim_outbox(self, outbox_id: str, now_ms: int, new_state: str = "DISPATCH_REVALIDATING") -> bool:
        """Atomic claim: moves a row to new_state only while it is still dispatchable.

        The state precondition is part of the UPDATE itself, so two workers reading the same row
        cannot both succeed: exactly one UPDATE sees the dispatchable state and reports rowcount 1.
        """
        cur = self.conn.execute(
            """
            UPDATE zf_outbox
            SET state = ?, updated_at_ms = ?
            WHERE outbox_id = ?
              AND state IN ('PENDING', 'OUTBOX_PENDING')
            """,
            (new_state, now_ms, outbox_id),
        )
        return cur.rowcount == 1

    def log_event_stream(self, row: dict[str, Any]) -> bool:
        cur = self.conn.execute(
            """
            INSERT OR IGNORE INTO zf_event_log (
                event_id, symbol, event_kind, broker_ts_ms, receive_ts_ms, process_ts_ms,
                sequence, bid, ask, tf, chronology_status, created_at_ms
            ) VALUES (
                :event_id, :symbol, :event_kind, :broker_ts_ms, :receive_ts_ms, :process_ts_ms,
                :sequence, :bid, :ask, :tf, :chronology_status, :created_at_ms
            )
            """,
            row,
        )
        return cur.rowcount == 1

    def upsert_post_signal(self, row: dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO zf_post_signal (
                record_id, setup_id, setup_version, parent_setup_id, symbol, side, status,
                reference_alert_price, actual_entry_price, actual_entry_ts_ms,
                actual_exit_price, actual_exit_ts_ms, hypothetical_outcome,
                hypothetical_mae_r, hypothetical_mfe_r, sl, tp1, tp2, tp3,
                notes_json, created_at_ms, updated_at_ms
            ) VALUES (
                :record_id, :setup_id, :setup_version, :parent_setup_id, :symbol, :side, :status,
                :reference_alert_price, :actual_entry_price, :actual_entry_ts_ms,
                :actual_exit_price, :actual_exit_ts_ms, :hypothetical_outcome,
                :hypothetical_mae_r, :hypothetical_mfe_r, :sl, :tp1, :tp2, :tp3,
                :notes_json, :created_at_ms, :updated_at_ms
            )
            ON CONFLICT(record_id) DO UPDATE SET
                status=excluded.status,
                actual_entry_price=excluded.actual_entry_price,
                actual_entry_ts_ms=excluded.actual_entry_ts_ms,
                actual_exit_price=excluded.actual_exit_price,
                actual_exit_ts_ms=excluded.actual_exit_ts_ms,
                hypothetical_outcome=excluded.hypothetical_outcome,
                hypothetical_mae_r=excluded.hypothetical_mae_r,
                hypothetical_mfe_r=excluded.hypothetical_mfe_r,
                notes_json=excluded.notes_json,
                updated_at_ms=excluded.updated_at_ms
            """,
            row,
        )

    def get_post_signal(self, record_id: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM zf_post_signal WHERE record_id = ?", (record_id,)).fetchone()
        return dict(row) if row else None

    def list_post_signals(self, symbol: str | None = None, setup_id: str | None = None) -> list[dict]:
        clauses, params = [], []
        if symbol:
            clauses.append("symbol = ?")
            params.append(symbol.upper())
        if setup_id:
            clauses.append("setup_id = ?")
            params.append(setup_id)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self.conn.execute(f"SELECT * FROM zf_post_signal {where} ORDER BY created_at_ms", params).fetchall()
        return [dict(r) for r in rows]

    def record_agent_reports(self, setup_id: str, setup_version: int, snapshot_ts_ms: int,
                             policy_version: str, reports: dict, now_ms: int) -> None:
        self.conn.execute(
            """
            INSERT INTO zf_agent_reports (setup_id, setup_version, snapshot_ts_ms, policy_version, reports_json, created_at_ms)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (setup_id, setup_version, snapshot_ts_ms, policy_version,
             json.dumps(reports, ensure_ascii=False, sort_keys=True, default=str), now_ms),
        )

    def record_replay_run(self, run_id: str, setup_id: str, setup_version: int, source_type: str,
                          intrabar_ordering_verified: bool, metrics: dict, now_ms: int) -> None:
        self.conn.execute(
            """
            INSERT OR REPLACE INTO zf_replay_runs
                (run_id, setup_id, setup_version, source_type, intrabar_ordering_verified, metrics_json, created_at_ms)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (run_id, setup_id, setup_version, source_type, int(intrabar_ordering_verified),
             json.dumps(metrics, ensure_ascii=False, sort_keys=True), now_ms),
        )

    def upsert_shadow_comparison(self, row: dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO zf_shadow_comparisons (
                shadow_id, symbol, setup_id, setup_version, legacy_watch_id,
                contract_completeness, missing_fields_json,
                legacy_decision, legacy_ts_ms, unified_decision, unified_ts_ms,
                first_conf_ts_ms, first_eligible_price, current_exec_price, current_rr,
                failed_gates_json, model_id, timing_relation, timing_delta_ms,
                gate_diffs_json, notes, created_at_ms, updated_at_ms
            ) VALUES (
                :shadow_id, :symbol, :setup_id, :setup_version, :legacy_watch_id,
                :contract_completeness, :missing_fields_json,
                :legacy_decision, :legacy_ts_ms, :unified_decision, :unified_ts_ms,
                :first_conf_ts_ms, :first_eligible_price, :current_exec_price, :current_rr,
                :failed_gates_json, :model_id, :timing_relation, :timing_delta_ms,
                :gate_diffs_json, :notes, :created_at_ms, :updated_at_ms
            )
            ON CONFLICT(shadow_id) DO UPDATE SET
                legacy_decision=excluded.legacy_decision,
                legacy_ts_ms=excluded.legacy_ts_ms,
                unified_decision=excluded.unified_decision,
                unified_ts_ms=excluded.unified_ts_ms,
                first_conf_ts_ms=COALESCE(zf_shadow_comparisons.first_conf_ts_ms, excluded.first_conf_ts_ms),
                first_eligible_price=COALESCE(zf_shadow_comparisons.first_eligible_price, excluded.first_eligible_price),
                current_exec_price=excluded.current_exec_price,
                current_rr=excluded.current_rr,
                failed_gates_json=excluded.failed_gates_json,
                model_id=excluded.model_id,
                timing_relation=excluded.timing_relation,
                timing_delta_ms=excluded.timing_delta_ms,
                gate_diffs_json=excluded.gate_diffs_json,
                notes=excluded.notes,
                updated_at_ms=excluded.updated_at_ms
            """,
            row,
        )

    def list_shadow_comparisons(self, symbol: str | None = None) -> list[dict]:
        if symbol:
            rows = self.conn.execute(
                "SELECT * FROM zf_shadow_comparisons WHERE symbol = ? ORDER BY updated_at_ms DESC",
                (symbol.upper(),),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM zf_shadow_comparisons ORDER BY updated_at_ms DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    # --- Agent Policy Consolidation shadow (migration 006) — isolated diagnostics, zero sends ---

    def record_agent_policy_shadow(self, row: dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO zf_agent_policy_shadow (
                shadow_id, setup_id, setup_version, symbol, side, snapshot_id, cycle_id,
                policy_mode, policy_version, registry_version, rollback_flag,
                legacy_decision, legacy_engine_status, proposed_decision, decision_changed,
                gate_differences_json, reasons_json, blocks_classified_json,
                hard_blocks_lost_json, unexplained_json, advisory_veto_removals_json,
                counterfactual_decision, counterfactual_would_relax, would_remove_vetoes_json,
                emission_allowed, feature_snapshot_json, telegram_sends, created_at_ms
            ) VALUES (
                :shadow_id, :setup_id, :setup_version, :symbol, :side, :snapshot_id, :cycle_id,
                :policy_mode, :policy_version, :registry_version, :rollback_flag,
                :legacy_decision, :legacy_engine_status, :proposed_decision, :decision_changed,
                :gate_differences_json, :reasons_json, :blocks_classified_json,
                :hard_blocks_lost_json, :unexplained_json, :advisory_veto_removals_json,
                :counterfactual_decision, :counterfactual_would_relax, :would_remove_vetoes_json,
                :emission_allowed, :feature_snapshot_json, :telegram_sends, :created_at_ms
            )
            ON CONFLICT(shadow_id) DO UPDATE SET
                policy_mode=excluded.policy_mode,
                legacy_decision=excluded.legacy_decision,
                legacy_engine_status=excluded.legacy_engine_status,
                proposed_decision=excluded.proposed_decision,
                decision_changed=excluded.decision_changed,
                gate_differences_json=excluded.gate_differences_json,
                reasons_json=excluded.reasons_json,
                blocks_classified_json=excluded.blocks_classified_json,
                hard_blocks_lost_json=excluded.hard_blocks_lost_json,
                unexplained_json=excluded.unexplained_json,
                advisory_veto_removals_json=excluded.advisory_veto_removals_json,
                counterfactual_decision=excluded.counterfactual_decision,
                counterfactual_would_relax=excluded.counterfactual_would_relax,
                would_remove_vetoes_json=excluded.would_remove_vetoes_json,
                emission_allowed=excluded.emission_allowed,
                feature_snapshot_json=excluded.feature_snapshot_json,
                telegram_sends=excluded.telegram_sends,
                created_at_ms=excluded.created_at_ms
            """,
            row,
        )

    def list_agent_policy_shadow(self, symbol: str | None = None, setup_id: str | None = None,
                                 limit: int = 200) -> list[dict]:
        clauses, params = [], []
        if symbol:
            clauses.append("symbol = ?")
            params.append(symbol.upper())
        if setup_id:
            clauses.append("setup_id = ?")
            params.append(setup_id)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self.conn.execute(
            f"SELECT * FROM zf_agent_policy_shadow {where} ORDER BY created_at_ms DESC LIMIT ?",
            (*params, max(1, int(limit))),
        ).fetchall()
        return [dict(r) for r in rows]

    def count_agent_policy_shadow(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) AS n FROM zf_agent_policy_shadow").fetchone()
        return int(row["n"]) if row else 0

    def agent_policy_shadow_summary(self) -> dict[str, Any]:
        """Acceptance counters: evaluations, changed decisions, lost hard blocks, unexplained diffs."""
        row = self.conn.execute(
            """
            SELECT COUNT(*) AS evaluations,
                   COALESCE(SUM(decision_changed), 0) AS decision_changes,
                   COALESCE(SUM(CASE WHEN hard_blocks_lost_json != '[]' THEN 1 ELSE 0 END), 0) AS hard_blocks_lost,
                   COALESCE(SUM(CASE WHEN unexplained_json != '[]' THEN 1 ELSE 0 END), 0) AS unexplained,
                   COALESCE(SUM(CASE WHEN advisory_veto_removals_json != '[]' THEN 1 ELSE 0 END), 0) AS advisory_veto_removals,
                   COALESCE(SUM(counterfactual_would_relax), 0) AS counterfactual_relaxations,
                   COALESCE(SUM(telegram_sends), 0) AS telegram_sends
            FROM zf_agent_policy_shadow
            """
        ).fetchone()
        return {k: int(row[k] or 0) for k in row.keys()} if row else {}

    def readiness_info(self) -> dict[str, Any]:
        jm = self.conn.execute("PRAGMA journal_mode;").fetchone()
        return {
            "path": str(self.db_path),
            "exists": self.db_path.exists(),
            "wal_exists": Path(str(self.db_path) + "-wal").exists(),
            "journal_mode": str(jm[0]) if jm else "unknown",
            "schema_version": self.schema_version(),
        }

    # ------------------------------------------------------------------
    # /lir mode: once-per-zone emission registry + zone models A/B state.
    # Additive only: nothing existing is ever modified or deleted by these.
    # ------------------------------------------------------------------
    def record_zone_emission(self, *, zone_key: str, setup_id: str, setup_version: int,
                             symbol: str, side: str, source: str, model_label: str,
                             dedup_key: str, now_ms: int, telegram_text: str) -> bool:
        """Durably mark the zone as signaled (INSERT OR IGNORE). True only for the FIRST
        confirmer — the primary key is the once-per-zone gate for old system, model A and B."""
        cur = self.conn.execute(
            """
            INSERT OR IGNORE INTO zf_zone_emissions (
                zone_key, setup_id, setup_version, symbol, side, source, model_label,
                dedup_key, emitted_at_ms, telegram_text
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (zone_key, setup_id, setup_version, symbol, side, source, model_label,
             dedup_key, int(now_ms), telegram_text),
        )
        return cur.rowcount == 1

    def first_delivered_ab_entry(self, zone_key: str) -> str | None:
        """The outbox_id of the FIRST delivered /lir zone-model entry ticket ("ABX:<zk>:<M>")
        for this zone, or None. Warning rows carry no entry price and never count."""
        row = self.conn.execute(
            """
            SELECT outbox_id FROM zf_outbox
            WHERE outbox_id LIKE ? AND candidate_exec_price != ''
              AND state IN ('SENT', 'AMBIGUOUS_MANUAL_CHECK')
            ORDER BY created_at_ms LIMIT 1
            """,
            (f"ABX:{zone_key}:%",),
        ).fetchone()
        return row["outbox_id"] if row else None

    def get_zone_emission(self, zone_key: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM zf_zone_emissions WHERE zone_key = ?", (zone_key,)
        ).fetchone()
        return dict(row) if row else None

    def list_trackable_setups(self, symbol: str | None = None) -> list[dict]:
        """Rows the /lir zone models A and B still follow: the two active pre-entry states
        PLUS the two states where the old system stopped but A/B keep following
        (NEEDS_REANALYSIS, MISSED_ENTRY). Terminal states are excluded here; A/B stop on them
        through sync() (the unified lifecycle notifications already covered the transition)."""
        statuses = ("WATCHING", "CONFIRMED_AWAITING_ENTRY", "NEEDS_REANALYSIS", "MISSED_ENTRY")
        placeholders = ",".join("?" for _ in statuses)
        params: list[Any] = [*statuses]
        where = f"engine_status IN ({placeholders})"
        if symbol:
            where += " AND symbol = ?"
            params.append(symbol.upper())
        rows = self.conn.execute(
            f"SELECT * FROM zf_setups WHERE {where} ORDER BY symbol, created_at_ms DESC",
            params,
        ).fetchall()
        return [dict(r) for r in rows]

    def save_ab_state(self, zone_key: str, model: str, symbol: str, side: str,
                      state_json: str, now_ms: int) -> None:
        self.conn.execute(
            """
            INSERT INTO zf_ab_state (zone_key, model, symbol, side, state_json, updated_at_ms)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(zone_key, model) DO UPDATE SET
                symbol=excluded.symbol, side=excluded.side,
                state_json=excluded.state_json, updated_at_ms=excluded.updated_at_ms
            """,
            (zone_key, model, symbol, side, state_json, int(now_ms)),
        )

    def load_ab_states(self) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM zf_ab_state ORDER BY zone_key, model").fetchall()
        return [dict(r) for r in rows]

    def count_outbox_with_prefix(self, prefix: str) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM zf_outbox WHERE outbox_id LIKE ? || '%'", (prefix,)
        ).fetchone()
        return int(row["n"]) if row else 0

    def last_outbox_created_at(self, prefix: str) -> int | None:
        row = self.conn.execute(
            "SELECT MAX(created_at_ms) AS m FROM zf_outbox WHERE outbox_id LIKE ? || '%'", (prefix,)
        ).fetchone()
        return int(row["m"]) if row and row["m"] is not None else None

    def has_delivered_unified_outbox(self, setup_id: str, setup_version: int) -> bool:
        """True when a Unified ENTER NOW outbox row for this setup was delivered (or may have
        been: AMBIGUOUS counts as possibly-delivered, same as the journal follow rule)."""
        row = self.conn.execute(
            """
            SELECT 1 AS x FROM zf_outbox
            WHERE setup_id = ? AND setup_version = ?
              AND outbox_id LIKE 'OBX:%'
              AND state IN ('SENT', 'AMBIGUOUS_MANUAL_CHECK')
            LIMIT 1
            """,
            (setup_id, setup_version),
        ).fetchone()
        return row is not None


def _split_sql(sql: str) -> list[str]:
    """Split a migration SQL script into executable statements, ignoring comment-only fragments."""
    cleaned_lines = [line for line in sql.splitlines() if not line.strip().startswith("--")]
    cleaned = "\n".join(cleaned_lines)
    return [part.strip() for part in cleaned.split(";") if part.strip()]
