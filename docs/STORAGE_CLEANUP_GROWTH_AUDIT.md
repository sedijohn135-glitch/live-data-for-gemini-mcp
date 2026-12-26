# Automatic storage cleanup and growth audit

## Status and scope

This change is **code, synthetic tests, and this report only**. No Railway volume, production
database, Telegram account, deployment, restart, or configuration was accessed or changed. No
production file sizes were measured. The historical Task 23 measurements in
[`TASK23_STORAGE_REPORT.md`](TASK23_STORAGE_REPORT.md) used synthetic data and are not production
measurements either.

The only automatic deletion in this cleanup path (and the only new automatic deletion in this
change) is old rows in **`zf_agent_reports`**. The newest **5 rows per
`(setup_id, setup_version)`** are retained. Cleanup runs:

- in `ZFDatabase.__init__`, after SQLite is opened but before the existing WAL PRAGMAs,
  `migrate()`, and application writes;
- every **6 hours** thereafter, through `asyncio.to_thread`, so SQLite work does not run on the
  asyncio event loop;
- by default; `ZF_V6_PRUNE_REPORTS=false` (also `0`, `no`, or `off`) opts out.

Each delete transaction contains at most **100 rows**. `PRAGMA wal_checkpoint(TRUNCATE)` runs
before deletion starts and after every committed batch. There is **no VACUUM, database copy,
backup, or deletion from any other table** in this path. V13, entry conditions, signal/outbox
behavior, entered-trade accounting, shadow behavior, legacy behavior, and order placement are
not changed. Cleanup exceptions are logged with `STORAGE_CLEANUP` and contained; existing
fail-closed Unified startup behavior for an unavailable database remains unchanged.

Cleanup logs include main/WAL/SHM/journal file sizes, cumulative and per-batch deleted-row
counts, SQLite page count, freelist pages, and freelist bytes. A busy checkpoint is reported as
an error rather than being claimed as a successful truncation.

## Volume warning, including DB-write failure

- `statvfs` usage for `DATA_DIR` is checked every **15 minutes** and once during boot before DB
  initialization. The warning threshold is strictly **greater than 80%**, not exactly 80%.
- Telegram uses `telegram_reply`, hence `archive=False`: successful delivery does not call
  `save()`, write `state.json`, archive a message, or depend on SQLite.
- If DB initialization fails, a delivery attempt is made **before** the existing Unified abort
  or legacy degraded-mode branch. The same alert gate is passed to the periodic worker.
- `DailyAlertGate` permits at most one successful alert per Europe/Tirane calendar day in the
  running process. It also makes a best-effort small JSON state write for restart deduplication.

**Limit:** if every alert-state write fails and the process restarts, cross-restart deduplication
cannot be guaranteed without external persistent state. In-memory deduplication still prevents
repeats within that process. Real Telegram delivery was not tested; tests use a fake sender and
a writer that raises `database or disk is full`.

## Other growth findings — REPORT ONLY

No retention or deletion was added for any item below. These are code-inspection findings, not
measured production rankings. Run `python -m zf_v6.storage_report <db_path> <data_dir>` inside
the service to obtain actual file sizes, per-table rows, volume usage, and `dbstat` object sizes
where available.

| Location | Code-derived finding | Current action |
|---|---|---|
| `DATA_DIR/hybrid.jsonl` | `live.record()` appends candidate/fire/answer/outcome events. Weekly and status paths read the whole file; no rotation or retention was found. Growth is conditional on the hybrid feature and its event rate. | Report only; do not truncate or rotate in this change. |
| `DATA_DIR/state.json` | Every `save()` rewrites the whole file. The main journal is pruned only in the weekly-report path and retains `waiting`/`entered`/`watching` entries indefinitely; this is not a hard byte bound. Other state is keyed by distinct records. | Report only; legacy state behavior is unchanged. |
| `DATA_DIR/confirmation.jsonl` and `.jsonl.1` | Existing legacy rotation replaces `.1` after the active file is already over 50,000,000 bytes. File count is bounded, but this is not a strict combined-byte cap, especially for a large appended line. | Report only; existing rotation is unchanged. |
| `zf_agent_policy_shadow` | In `shadow`/`consolidated` policy modes with `persist=True`, `record_policy_shadow()` writes a diagnostic row keyed by setup/snapshot. No retention was found. This is conditional on non-default policy modes and evaluation volume. | Report only; diagnostic rows are protected. |
| `zf_event_log` | `log_event_stream()` uses `INSERT OR IGNORE` and has no retention. No production caller was found in the inspected Python call sites, so this is a latent risk, not evidence of current production growth. | Report only; do not enable or prune the writer here. |
| `zf_legacy_watches` | Legacy registration inserts rows and no retention was found; repeated distinct registrations can accumulate. | Report only; protected legacy state. |
| `zf_setups`, `zf_events`, `zf_signals`, `zf_outbox`, `zf_post_signal`, `zf_replay_runs`, `zf_shadow_comparisons`, `zf_emission_authorizations` | No retention was found. Dedup/upsert keys limit duplicates, and supersession changes setup status rather than deleting it, but distinct setups/events/signals/runs can still accumulate. Actual rates and sizes are unmeasured. | Report only; all are protected and no accounting/audit behavior changes. |
| `schema_migrations` | Rows correspond to versioned migration files, not tick/evaluation volume. | No cleanup needed or added. |
| `DATA_DIR/storage_cleanup_alert.json` | New best-effort alert dedup state contains one date; the atomic writer uses one fixed temporary name. It is not an append-only growth candidate. | No retention needed. |

`zf_agent_reports` is the only table in `PRUNABLE_TABLES`. Every other application table is
explicitly protected, and the dedicated tests compare all non-report table contents before and
after cleanup.

## Synthetic verification evidence

`test_storage_cleanup.py` covers default-on/opt-out, startup-before-WAL/migration/application
writes, five-row retention across setup versions and timestamp ties, 100-row batches,
initial/per-batch TRUNCATE checkpoints, every other table's contents, six-hour scheduling,
continuation after failures, event-loop responsiveness, exact alert threshold/daily dedup/
full-disk state-write failure, 15-minute alert scheduling, corrupt alert-state handling, boot
alert ordering, connection-open failure containment, sidecar-free dry-run/live-WAL refusal, and
a real `PRAGMA max_page_count` simulation. It is included in the Python 3.13 CI workflow.

Latest local run (Python **3.11.2**, synthetic temporary DBs):

- General batch case: 212 rows became 10 across two setups; 202 rows were deleted in batches of
  **100, 100, 2**, with four checkpoints including the initial one. WAL went from 3,188,912 to 0
  bytes in that case; freelist pages went from 0 to 15. The main file did not shrink merely
  because rows were deleted.
- Full-database simulation: `PRAGMA max_page_count` was fixed at the current **57 pages**. A
  roughly 2 MB insert raised `sqlite3.OperationalError: database or disk is full`. Cleanup deleted
  **200 rows in 100 + 100 batches**, retained 5, and increased freelist pages **0 → 15**. A small
  insert then succeeded, demonstrating page reuse in this synthetic case.
- In that simulation `page_count` stayed **57**, and the main file stayed **233,472 bytes** before
  and after cleanup. Thus the test does **not** show main-file/OS space reclamation.
- A trigger-injected delete failure returned `ok=False`, logged `STORAGE_CLEANUP`, and a subsequent
  small insert still succeeded. Connection-open failure was also contained and logged.
- Dry-run kept all 12 rows, ran no checkpoint, left the main file byte-identical, and created no
  WAL/SHM files. A separate live-WAL dry-run was refused rather than reading stale pages or
  creating sidecars.
- The legacy `test_storage_bounded_agent_reports.py` suite also passed after the integration.
- The complete CI script list (29 scripts plus the Telegram unittest) and the targeted pytest
  selection (**158 passed**) also passed locally on Python 3.11.2.

## What was NOT proven

- No actual Railway volume composition, production growth rate, free-space recovery, real
  six-hour timing, active-writer checkpoint behavior, or real Telegram delivery was measured.
- `max_page_count` is a SQLite simulation, not a physically full Railway disk. A large insert
  failed, but small inserts can still fit in existing free space; the cap does not prove that all
  writes fail. Page reuse was shown only for the synthetic case above.
- DELETE moves pages to SQLite's freelist for reuse. Without VACUUM it does not guarantee that
  the main file shrinks or that space returns to the OS. `wal_checkpoint(TRUNCATE)` can shrink
  the WAL, not ordinary main-DB freelist pages. No VACUUM was run.
- Checkpoint `busy` handling under a real concurrent writer was not integration-tested. The code
  logs/returns an error and leaves existing bot failure handling in place.
- Cross-restart alert deduplication is not guaranteed when all state writes fail, as noted above.
- Local validation used Python 3.11.2, not Python 3.13. Hosted Python 3.13 CI must be checked on
  the pull request before claiming that compatibility.
- No other growth candidate was deleted or modified; their production significance remains
  unmeasured and requires explicit user approval before any future retention change.
