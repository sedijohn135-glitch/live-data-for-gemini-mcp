# Automatic storage cleanup and growth audit

## Status and scope

This change is **code, synthetic tests, and documentation only**. No Railway volume, production
database, Telegram account, deployment, restart, or configuration was accessed or changed. No
production file sizes were measured. The historical Task 23 measurements in
[`TASK23_STORAGE_REPORT.md`](TASK23_STORAGE_REPORT.md) also used synthetic data.

## Current automatic deletion scope

Only two diagnostic tables are in `PRUNABLE_TABLES`:

| Table | Newest rows retained | Ordering / key evidence |
|---|---:|---|
| `zf_agent_reports` | **5 per `(setup_id, setup_version)`** | `snapshot_ts_ms DESC, rowid DESC` (`id` is the report integer primary key) |
| `zf_agent_policy_shadow` | **5 per `setup_id` only** | `created_at_ms DESC, rowid DESC`; `setup_version` is deliberately **not** a partition column and `shadow_id` is TEXT |

The shadow partition is intentionally different from report retention. All versions of one
setup share five shadow slots; each setup version still has its own five report slots. Tests
use two versions, timestamp ties, and the TEXT shadow key to prove this rather than assuming
the schemas are equivalent.

Cleanup behavior:

- The foreground pass in `ZFDatabase.__init__` runs before the existing WAL PRAGMAs and
  `migrate()`. It performs at most **one batch per table**, hence at most two batches total,
  then returns. A bounded victim probe sets `background_required` if history remains; it does
  not count or scan the whole remainder.
- Any remainder finishes in a daemon background thread using a **separate SQLite connection**.
  It can overlap migrations/application work; SQLite serializes writers. The startup connection
  keeps its normal same-thread ownership.
- Both tables run every **6 hours** thereafter through `asyncio.to_thread`, not on the asyncio
  event loop.
- Retention is on by default; `ZF_V6_PRUNE_REPORTS=false` (also `0`, `no`, or `off`) opts out.
- Each delete transaction contains at most **100 rows**. `PRAGMA wal_checkpoint(TRUNCATE)` runs
  before deletion and after every committed batch.
- There is **no VACUUM, database copy, backup, or deletion from any other table**. Setup,
  contract, event, signal, outbox, post-signal, emission, legacy, replay, and migration state
  remain protected. Cleanup exceptions are logged with `STORAGE_CLEANUP` and contained.

Every `migrate()` call, including the no-op migration during normal open, also logs an exact
`STORAGE_CLEANUP event=startup_table_count` row count for every table in `sqlite_master`,
including `schema_migrations` and SQLite internal tables.
Per-table read errors are logged as `rows=UNKNOWN` and contained.

## Policy-shadow write bound and production reader audit

### Independent reproduction and A/B proof

Before changing behavior, a real synthetic pipeline run with the environment parser set to
`ZF_V6_AGENT_POLICY=consolidated` produced **100 `WAIT/WATCHING` ticks → 100 shadow rows**, while
`zf_agent_reports` stayed at 1. Average `feature_snapshot_json` was **2,770.9 bytes** and
`reasons_json` **688.0 bytes** (3,458.9 bytes combined, before other columns), consistent with
the reported roughly 4 KB diagnostic rows.

The follow-up A/B regression forces the old guard to `True` for one run and uses the new guard
for the other. It compares every tick's decision, engine status, validity flags, complete gate
matrix, blocking reasons, inspector result, outbox/signal rows, Telegram text, and emission
flags. Result: **old 100 rows / new 1 row; all compared decision/gate/emission evidence
identical**. A separate canonical ENTER NOW A/B run also produced identical gates, inspector,
outbox, signal, and paper/live emission behavior.

An additional local before/after check ran the same script against a `git archive` of baseline
commit `b343fe6` and against the modified worktree, without switching branches. It also compared
`agent_summary`: all 100 WATCHING evidence records and the canonical ENTER NOW evidence, outbox,
and signals were identical. Baseline/current shadow rows were **100/1** for WATCHING and **1/1**
for the first ENTER NOW evaluation; report rows were **1/1**.

### What is coalesced

Consolidated evaluation, promotion, gates, final inspector, provenance, and ENTER NOW
authorization still run on every persisted evaluation. The guard surrounds **only**
`record_policy_shadow()`:

- write the first diagnostic row for a persisted setup state;
- write immediately when the decision/status/reason signature changes;
- otherwise write at most one heartbeat per **15 minutes** for that setup state.

The signature covers final and legacy decisions/statuses, zero-float status, proposed decision,
policy mode, blocking/policy reasons, promotion, and the exact compact `CONSOLIDATED:` reason
summary that is persisted. Continuously changing numbers are
normalized **only for this signature** (for example stale-candle millisecond counters); reason
categories and all persisted reason text remain unchanged. Bookkeeping lives in the existing
setup `state_json` under `agent_policy_shadow_sig`, `agent_policy_shadow_ts_ms`, and
`agent_policy_shadow_writes`; it is not an input to gates or emission.

Integration regression evidence: connected → disconnected changed the reason signature and
wrote row 2 immediately; an unchanged tick kept 2 rows; exactly +15 minutes with the same
signature wrote heartbeat row 3.

### Reader audit completed before pruning

Repository-wide Python/SQL inspection found no production signal-path reader of
`zf_agent_policy_shadow`:

- `emission_authority.py`, `outbox.py`, `post_signal.py`, `lifecycle_notify.py`, and `engine.py`
  contain no shadow-table SELECT or `list/count/summary` call.
- `ZFDatabase.list_agent_policy_shadow`, `count_agent_policy_shadow`, and
  `agent_policy_shadow_summary` are diagnostic methods; no production caller was found outside
  tests. The read-only storage report generically counts every table for diagnostics.
- The new dedup performs **no shadow-table lookup**. It reads the already-loaded setup
  `state_json`, so it adds no signal-path dependency on retained shadow history.

This is a code-inspection conclusion, not a claim about uninspected external tools. No external
production reader was accessed or tested.

## Volume warning, freelist accounting, and DB-write failure

- `statvfs` usage for `DATA_DIR` is checked every **15 minutes** and once during boot. The
  warning threshold remains strictly **greater than 80%**, not exactly 80%.
- SQLite freelist pages are reusable free space even though DELETE without VACUUM leaves them
  in the main file. The alert calculation therefore uses:

  `effective_used = raw_filesystem_used − min(sqlite_freelist_bytes, raw_filesystem_used)`

  `effective_free = raw_filesystem_free + accounted_freelist_bytes`

  Raw filesystem bytes/percent, freelist pages/bytes, and adjusted values are all retained in
  the usage evidence and alert text; the adjustment is not presented as OS reclamation.
- The existing runtime SQLite connection is preferred. A path fallback refuses a nonempty or
  unverifiable WAL/journal and otherwise uses read-only immutable mode, preventing `-wal`/`-shm`
  side effects. If freelist cannot be read safely, the warning falls back to raw statvfs usage
  and logs the error rather than blocking delivery.
- Telegram uses `telegram_reply`, hence `archive=False`: successful delivery does not call
  `save()`, write `state.json`, archive a message, or depend on SQLite.
- If DB initialization fails, a delivery attempt is made **before** the existing Unified abort
  or legacy degraded-mode branch. The same alert gate is passed to the periodic worker.
- `DailyAlertGate` permits at most one successful alert per Europe/Tirane calendar day in the
  running process and makes a best-effort small JSON state write for restart deduplication.

**Limit:** if every alert-state write fails and the process restarts, cross-restart
deduplication cannot be guaranteed without external persistent state. In-memory deduplication
still prevents repeats within that process. Real Telegram delivery was not tested; tests use a
fake sender and a writer that raises `database or disk is full`.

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
| `zf_event_log` | `log_event_stream()` uses `INSERT OR IGNORE` and has no retention. No production caller was found in the inspected Python call sites, so this is a latent risk, not evidence of current production growth. | Report only; do not enable or prune the writer here. |
| `zf_legacy_watches` | Legacy registration inserts rows and no retention was found; repeated distinct registrations can accumulate. | Report only; protected legacy state. |
| `zf_setups`, `zf_events`, `zf_signals`, `zf_outbox`, `zf_post_signal`, `zf_replay_runs`, `zf_shadow_comparisons`, `zf_emission_authorizations` | No retention was found. Dedup/upsert keys limit duplicates, and supersession changes setup status rather than deleting it, but distinct setups/events/signals/runs can still accumulate. Actual rates and sizes are unmeasured. | Report only; all are protected and no accounting/audit behavior changes. |
| `schema_migrations` | Rows correspond to versioned migration files, not tick/evaluation volume. | No cleanup needed or added. |
| `DATA_DIR/storage_cleanup_alert.json` | Best-effort alert dedup state contains one date; the atomic writer uses one fixed temporary name. It is not an append-only growth candidate. | No retention needed. |

Every application table other than the two documented diagnostic tables remains explicitly
protected. Dedicated tests compare non-target table contents before and after each cleanup.

## Synthetic verification evidence

### Existing storage baseline (re-run after the follow-up)

`test_storage_cleanup.py` passed all 12 groups after the follow-up: default-on/opt-out,
startup-before-WAL/migration ordering for the foreground pass, five-row report retention across
setup versions and timestamp ties, 100-row batches, initial/per-batch TRUNCATE checkpoints,
protected tables, six-hour scheduling, failure continuation, event-loop responsiveness, exact
alert threshold/daily dedup/full-disk state-write failure, 15-minute alert scheduling, corrupt
alert-state handling, boot alert ordering, connection-open containment, sidecar-free
dry-run/live-WAL refusal, and a real `PRAGMA max_page_count` simulation.

- General batch case: 212 reports became 10 across two setups; 202 rows were deleted in batches
  of **100, 100, 2**, with four checkpoints including initial. WAL went from 3,188,912 to 0 bytes
  in that case; freelist pages went 0 → 15. The main file did not shrink merely because rows
  were deleted.
- Full-database simulation: `PRAGMA max_page_count` was fixed at **57 pages**. A roughly 2 MB
  insert raised `database or disk is full`. Cleanup deleted **200 rows in 100 + 100 batches**,
  retained 5, and increased freelist pages **0 → 15**. A small insert then succeeded.
- In that simulation `page_count` stayed **57**, and the main file stayed **233,472 bytes**.
  This demonstrates page reuse, not main-file/OS reclamation.
- Trigger-injected delete failure and connection-open failure were contained and logged; a
  subsequent small insert succeeded.

### Follow-up shadow/startup regression

`test_storage_shadow_followup.py` passed all six groups on local Python **3.11.2** and is included
in the Python 3.13 CI workflow:

1. Old-policy reproduction and 100-tick A/B: 100 → 1 shadow rows, reports 1 → 1, identical
   decision/gate/emission evidence.
2. Signature transitions, exact 15-minute boundary, actual pipeline transition/heartbeat, and
   canonical ENTER NOW A/B with identical outbox/signal/emission results.
3. Shadow retention: 21 rows → 10, exactly 5 per `setup_id` across two versions; reports still
   retain 5 per version; protected tables and signal-path reader audit pass. A separate 40,000-row
   interleaved two-version query-plan/progress-handler test returned 100 victims using
   `SEARCH newer USING COVERING INDEX`, approximately **7,000 VM opcodes** and **0.00023 s** in
   that run; no full `SCAN newer` was present.
4. With 2,005 rows/table, foreground startup deleted one 100-row batch/table and returned with
   1,905 rows/table while background was deliberately blocked. The direct ASGI `/health` handler
   returned HTTP 200 in **0.0007 s** in that run; after release, background retention finished at
   5 rows/table. Startup took **0.0084 s** in that synthetic run. These are local measurements,
   not Railway benchmarks.
5. Freelist alert arithmetic: raw 90% with 15% freelist became 75% and sent no alert; raw 90%
   with 5% freelist became 85% and sent one direct alert. Read failure used raw usage. Path
   fallback created no sidecars and refused a live WAL without changing file sizes.
6. Every table's exact row count was present in startup logs and matched a direct SQL count.

The follow-up local run passed **all 30 workflow scripts plus the Telegram unittest (31/31)**
and the targeted pytest selection (**158 passed**) on Python 3.11.2. Hosted Python 3.13 also
passed for code commit `17bf189`: push run **51978323002** and pull-request run **51978330326**,
including the complete script list and 158 targeted tests. The previous PR baseline had its own
green hosted runs; those historical results were not treated as follow-up evidence.

## What was NOT proven

- No actual Railway volume composition, production growth rate, free-space recovery, real
  six-hour timing, active-writer checkpoint behavior, real HTTP proxy behavior, or real Telegram
  delivery was measured. The health regression invokes the ASGI handler directly with a blocked
  synthetic background cleanup.
- `max_page_count` is a SQLite simulation, not a physically full Railway disk. Small inserts can
  still fit in existing free space; the cap does not prove that all writes fail.
- DELETE moves pages to SQLite's freelist for reuse. Without VACUUM it does not guarantee that
  the main file shrinks or that space returns to the OS. `wal_checkpoint(TRUNCATE)` can shrink
  the WAL, not ordinary main-DB freelist pages. No VACUUM was run.
- Checkpoint `busy` handling under a real concurrent writer was not integration-tested. Background
  startup can overlap application writes; SQLite locking/busy handling applies, but Railway
  timing and lock contention were not measured.
- Cross-restart alert deduplication is not guaranteed when all state writes fail.
- Local and hosted Python 3.13 CI validate the synthetic suites, not Railway hardware, proxy,
  production data, or real service timing.
- No other growth candidate was deleted or modified; their production significance remains
  unmeasured and requires explicit user approval before any future retention change.
