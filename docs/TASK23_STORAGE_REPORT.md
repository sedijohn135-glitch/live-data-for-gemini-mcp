# Task 23 — Unified v6.1 storage investigation (measured evidence)

> **Scope and honesty statement.** The author of this change has **no shell access to the
> production Railway container or volume**, so **no production file was measured directly**.
> Every number below labelled "measured" comes from running the **real production code paths
> locally** on synthetic data, and is explicitly marked as such. Nothing in this document is an
> assumption presented as a measurement. The production numbers must be produced by running the
> read-only diagnostic shipped here (`python -m zf_v6.storage_report <db_path> <data_dir>` or
> `storage_report()` in-process) inside the Railway service.

## 1. Configured paths (derived from code, not guessed)

| item | value | source |
|---|---|---|
| mounted data directory | `DATA_DIR` env var, default `data` | `main.py:122` `DATA = Path(env("DATA_DIR", "data"))` |
| mounted volume path (operator side) | whatever `DATA_DIR` points at — **must be confirmed in Railway UI** | `main.py:122` |
| SQLite database | `$DATA_DIR/zf_v6.db` (or `ZF_V6_DB_PATH` when set) | `zf_v6/config.py:130-141` `load_config()`; default `"data/zf_v6.db"` |
| path precedence | `ZF_V6_DB_PATH` → `DATA_DIR/zf_v6.db` → `data/zf_v6.db` | `zf_v6/config.py:131-141` |
| resolved path is logged at startup | `zf_v6 ready: ... db_path=... db_source=... journal_mode=...` | `main.py:1412-1417` `_get_zf()` |
| WAL / shm side files | `<db_path>-wal`, `<db_path>-shm` | `zf_v6/db.py:22-23` (`PRAGMA journal_mode=WAL`) |
| legacy state file | `$DATA_DIR/state.json` (full rewrite + fsync per `save()`) | `main.py:122-160` |
| legacy decision journal | `$DATA_DIR/confirmation.jsonl`, rotates to `.jsonl.1` past **50 MB** | `confirmation/state.py:273-291` |
| Railway start command | `python main.py` | `railway.json` |

**Action for the operator (read-only, no changes):** read the `zf_v6 ready:` log line to confirm
the exact `db_path` and `db_source`, then run the diagnostic in §7.

## 2. Measured root cause (local, real code paths, synthetic data)

Harness: the **real** `UnifiedV6Pipeline.evaluate(..., persist=True)` called exactly the way the
production tick loop calls it — **every tick × every active setup** — with **12 registered
XAUUSD setups** (production reality: ~12 Unified setups) and a neutral market picture.

**BEFORE the fix (measured):**

| measurement | value |
|---|---|
| 12 setups × 350 ticks | 4 200 `zf_agent_reports` rows |
| total SQLite footprint | **74.414 MiB** (main 70.418 + wal 3.965 + shm 0.031) |
| `zf_agent_reports` (dbstat, exact) | **71.109 MiB = 95.6 % of the whole database** |
| average `reports_json` per row | **17 449 B** (min = max) |
| growth per 100 ticks | **≈ +20.0 MiB** |
| **growth across a process restart** (fresh connection, 100 more ticks) | **+22.937 MiB** |
| `zf_setups` (dbstat) | 0.191 MiB |
| `zf_events` / `zf_outbox` / `zf_signals` / `zf_shadow_comparisons` / `zf_event_log` | 0–12 rows |
| WAL behaviour | self-limited at **≈ 3.96 MiB** (`wal_autocheckpoint=1000`) |

**Conclusion (measured):** the volume fills because `zf_agent_reports` grows by ~17 KB per
**setup per tick**, is never pruned, and is **write-only — nothing in the entire codebase ever
reads it** (verified: the only references are the migration, the index, the INSERT in
`zf_v6/db.py:379` and its single caller). With 12 active setups that is ~200 KB **per tick**;
500 MB is reached after a few thousand ticks of live market data, which is minutes to hours,
not months. **Growth continues across restarts**, because there is no retention anywhere.

## 3. Other suspects, ruled in/out with evidence

| suspect | verdict | evidence |
|---|---|---|
| **`zf_agent_reports` runaway producer** | ✅ **THE cause** | 95.6 % of measured DB; written every tick × every active setup; zero readers; zero retention |
| WAL / journal growth | ❌ **not primary** | measured WAL self-limited at ≈ 3.96 MiB (`wal_autocheckpoint=1000`); no long-lived read transactions (`isolation_level=None`) |
| runaway `zf_event_log` | ❌ ruled out | **0 rows** — `log_event_stream()` (`zf_v6/db.py:313`) has **no caller anywhere** (dead code) |
| duplicate outbox records | ❌ ruled out | `zf_outbox` 0 rows in measurement; `INSERT OR IGNORE` on a deterministic `outbox_id` |
| event/evaluation audit history (`zf_events`) | ❌ ruled out | 12 rows (one `SETUP_REGISTERED` per setup version), idempotent `INSERT OR IGNORE` |
| shadow / diagnostic rows | ❌ ruled out | `zf_shadow_comparisons`, `zf_post_signal`, `zf_replay_runs` = 0 rows |
| `state.json` | ⚠️ bounded, but write-amplifying | `journal` pruned at 180 days (`main.py:933`, only when the weekly report sends), `confirm` box pruned to 50 records (`confirmation/state.py:262`), `telegram_archive` bounded (`telegram_commands.py:30-41`) — but **every `save()` rewrites the whole file with fsync** (`main.py:151-160`) |
| `confirmation.jsonl` | ⚠️ bounded but large | rotates at 50 MB, so up to ~100 MB across `.jsonl` + `.jsonl.1` |
| `VACUUM` / `wal_checkpoint` / retention in production code | ❌ **none exist** | repository-wide grep: no `wal_checkpoint`, no `VACUUM`, no `backup(` call anywhere |

## 4. Does growth continue after deploy/restart?

**Yes — measured.** Reopening the same database with a fresh connection and running 100 more
ticks with 12 setups added **+22.937 MiB**. There is no retention, pruning, `VACUUM` or
`wal_checkpoint` in the production code path, so every restart resumes growth immediately.
(The only cleanup anywhere is the legacy `state.json` pruning, which is unrelated to SQLite.)

## 5. The fix — the unbounded producer itself (not a bigger volume)

`zf_v6/unified_authority.py` no longer inserts a snapshot on every evaluation. Policy
(**engineering choice, not a strategy-supplied trading parameter; no gate changed**):

* always write the **first** snapshot for a setup (a record always exists);
* write **immediately** whenever the decision signature changes — no real transition is missed;
* otherwise a **bounded heartbeat**, at most once per `AGENT_REPORT_HEARTBEAT_MS` (15 min) per setup.

The signature is built only from already-authoritative state (gate statuses, engine status,
validity flags, trap phase, normalised blocking reasons) and lives inside the **existing**
`state_json` — no schema migration. Blocking-reason digits are normalised **for the signature
only**, because measured reasons re-render a continuously incrementing counter
(`STALE_M1_CANDLES(1200200ms>180000ms)`) every tick, which defeated a naive content hash. The
unmodified reason text is still persisted in `state_json` and inside every snapshot written.

**AFTER the fix (measured, identical harness):**

| measurement | before | after |
|---|---|---|
| 12 setups × 350 ticks → total | 74.414 MiB | **4.492 MiB** |
| growth after the first 50 ticks | ≈ +20 MiB per 100 ticks | **0.000 MiB (flat)** |
| `zf_agent_reports` rows | 4 200 | **12** (one per setup) |
| `zf_agent_reports` size | 71.109 MiB (95.6 %) | **0.207 MiB** |
| 50 unchanged ticks, single setup | 50 rows | **1 row** |

Nothing is deleted by this change: pre-existing rows are preserved (regression-tested), and
setup/contract/audit/dedup state is untouched.

## 6. Registration staging / atomicity correction

Reproduced through the **real MCP tool path** before the fix (`sqlite3.OperationalError:
database or disk is full` injected at each stage):

| scenario | before | after |
|---|---|---|
| failure before any write | `INVALID_REQUEST` / `contract_validation`, note claimed "**contract validation fails before any database write**" although the contract was valid | `STORAGE_ERROR` / `persistence`, `registered:false` **verified by reading the DB**, note states the contract was **not** rejected |
| failure **after** the row committed | `INVALID_REQUEST` / `contract_validation`, note falsely claimed "this request **created no additional registration**" while the row **existed** (`WATCHING`) | `STORAGE_ERROR` / `persistence`, `registered:true`, "**IS committed in the database … this request DID persist the registration … Do not resubmit blindly**" |
| DB unreadable (disk still full) | `registered:false` + "No registration was persisted" — a claim made **without** a successful read | `registered:"UNKNOWN"` + "could **NOT** be verified … **do NOT assume nothing was stored**" |

Genuine contract rejections still return `INVALID_REQUEST` / `contract_validation` with their
exact dotted field paths (regression-tested).

## 7. What the operator should run in production (nothing here changes anything)

```bash
# 1) read-only measurement - safe at any time, opens the DB read-only
python -m zf_v6.storage_report "$ZF_V6_DB_PATH_OR_DATA_DIR/zf_v6.db" "$DATA_DIR"

# or in-process, from a shell inside the service
python -c "from zf_v6.storage_report import storage_report, format_report; \
           import os; p=os.environ.get('ZF_V6_DB_PATH', os.path.join(os.environ.get('DATA_DIR','data'),'zf_v6.db')); \
           print(format_report(storage_report(p, data_dir=os.environ.get('DATA_DIR','data'))))"
```

That prints: exact main/-wal/-shm sizes, `journal_mode`, per-table row counts, exact per-object
bytes via `dbstat`, the `zf_agent_reports` row count/average size/write rate, volume
free/total and the largest files on the mount — i.e. the production numbers this document
deliberately does not invent.

## 8. Smallest safe recovery (proposal only — nothing runs automatically)

Every helper is explicitly invoked and **dry-run by default**; the database file, `-wal`/`-shm`
files and the Railway volume must **never** be deleted.

1. **Backup first** (consistent, online backup API, deletes nothing, refuses to overwrite):
   `backup_database(db_path, dest_path)` — copy it **off the volume**.
2. **Measure** with `storage_report()` and confirm `zf_agent_reports` dominates.
3. **Retention on `zf_agent_reports` only** — `prune_agent_reports(db_path, keep_last_per_setup=5)`
   is a **dry run by default** and reports exactly how many rows and MiB it would reclaim. It
   **raises `ValueError` for every other table**, so `zf_setups`, `zf_events`, `zf_signals`,
   `zf_outbox`, `zf_shadow_comparisons`, `zf_legacy_watches`, `zf_post_signal`,
   `zf_replay_runs` and `schema_migrations` can never be touched.
4. **Checkpoint the WAL** after the backup, only if it is actually large:
   `checkpoint_wal(db_path, mode="TRUNCATE")` (default `PASSIVE`; deletes no rows).
5. **`VACUUM` only last, only after a verified backup**, and only once free space exists — it
   needs temporary free space comparable to the database size.

Because §5 stops the producer, growth stops **without** enlarging the volume and **without**
deleting anything; retention is only needed to reclaim the space already consumed.

## 9. What was NOT done

No production registrations, no Gemini retries, no cleanup or deletion, no Railway/LIVE setting
changes, no supersession implementation. The database, `-wal`/`-shm` files and the Railway
volume were not touched. This PR contains code, tests and this report only.
