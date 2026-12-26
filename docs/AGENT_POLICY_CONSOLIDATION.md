# Agent Policy Consolidation (separate PR: `policy/agent-consolidation`)

Status: **implemented, shadow-first, default OFF (`legacy`)**. This PR only adds the registry,
shared immutable feature snapshot, shadow/cutover mechanics and the single rollback flag. It does
**not** change any threshold, TP1/DOL logic, SL logic or any safety gate, and does **not** declare
profitability.

## 1. Policy registry — 33 logical names (32 agents + supervisor)

Source of truth: `zf_v6/agent_policy_registry.py` (`AGENT_POLICY_REGISTRY`, `validate_registry()`).
Each name maps to a REAL legacy file under `confirmation/agents/*.py` (kept on disk one release
after cutover), a `bridge_key` in `agent_res["reconciled"]` (verified 1:1 in
`test_registry_bridge_keys_match_real_agent_bridge_output`), a classification, the canonical
consumer of its output, the tests that cover it and the rollback flag (`ZF_V6_AGENT_POLICY`).

| Classification | Names | Can veto? |
|---|---|---|
| `HARD_CANONICAL` | risk, invalidation, session, news, spread, feed, htf, inspector, supervisor | YES — only through the canonical deterministic gate |
| `MERGED` | intake, zone_touch, metrics, price_action, structure, liquidity, ltf, magnets, hunter, false_confirm, final, manager | canonical gate only (see `veto_rule`); advisory opinions never |
| `SOFT_WATCH` | quality | NO — WATCH ranking only, never promotes B → A (`RANK_ONLY`) |
| `MEASURE_ONLY` | momentum, volatility, patterns, historian, intermarket, first30, reporter, accountant, manipulation | NO — narrative/measurement only |
| `DISABLED` | institution, consensus | NO — runtime voters disabled |

Role notes:
- `manipulation`: narrative = MEASURE_ONLY; the veto exists ONLY in the canonical deterministic
  confirmed opposing trap (`U17_MANIPULATION_TRAPS`: `TYPE_4_CHOCH_TRAP`,
  `LIQUIDITY_TRAP_CONFIRMED`).
- `false_confirm`: HARD only for deterministic direction/TF/levels/sequence contradictions
  (`FALSE_CONFIRMATION_PROOF`, `U19_FALSE_CONFIRM_PROOF`); narrative disobedience is ignored.
- `final` + `manager` = orchestrator (single authority / post-signal orchestrator).
- `inspector` = HARD only for schema / arithmetic / units / direction / SL-TP / timestamps defects.
- `reporter` = not a gate (output formatter); `accountant` = ledger / outcomes / costs.
- `supervisor` = watchdog: errors (`AGENT_ERROR`, stuck, critical fault) are HARD fail-closed;
  opinions / spot-check narrative are MEASURE_ONLY.
- `CONSENSUS_CAN_VETO = False` and `WEIGHTED_SCORING_ENABLED = False` are module constants enforced
  by `validate_registry()` — old score weights and consensus veto are OFF forever.

## 2. Shared immutable feature snapshot

`zf_v6/agent_policy.py::build_shared_feature_snapshot(shared)` runs ONCE per evaluation inside
`UnifiedV6Pipeline.evaluate` and returns a deeply frozen `MappingProxyType` (tuples / strings):

`atr` (M1, M5, period 14 via `structure.compute_atr`), `swings` (confirmed non-repainting pivots
M1/M5/M15, k=2), `sweep`, `displacement`, `fvg`, `mss`, `spread`, `liquidity_distances`
(sweep levels, TP1/TP2/TP3, structural SL, invalidation level, primary objective).
All consumers receive the exact same object; `_thaw()` is used only for JSON persistence.

## 3. Shadow before cutover (single flag `ZF_V6_AGENT_POLICY`)

| Value | Behaviour |
|---|---|
| `legacy` (**default**) | champion decision unchanged; NO shadow rows; zero new writes |
| `shadow` | champion decides exactly as before. A diagnostic row is written to `zf_agent_policy_shadow` (migration 006) for the first evaluation, a decision/status/reason transition, or a once-per-15-minutes-per-setup heartbeat—not for every unchanged tick. Rows contain legacy decision, proposed decision, gate differences + reasons, classified legacy blocks, hard blocks that would be lost (must stay `[]`), unexplained differences (must stay `[]`), and advisory-veto removals. Evaluation still runs every tick; only persistence is coalesced. **Zero Telegram, zero extra outbox/signal writes** (`CHECK telegram_sends = 0`). |
| `consolidated` | proposed verdict applies as a decision input and can be stricter than the champion: unexplained difference / any failed or unknown required gate (G01..G28) ⇒ `WAIT`, `enter_now=False`. A champion `WAIT` held in `CONFIRMED_AWAITING_ENTRY` SOLELY by a legacy agent-policy gate that the consolidated policy replaces (`UPGRADEABLE_POLICY_WAIT_GATES`: U25, U26, U27, U29, U30) may become `ENTER NOW` ONLY when the real consolidated evaluation is ENTER NOW with all 28/28 required gates PASS, final invariants are valid, there is no duplicate and no non-replaceable legacy failure — and only after `unified_authority` itself rebuilds the ticket, re-runs the single FinalInspector and enqueues one outbox row (`SUPPRESSED_PAPER` in paper). Strategy/data/risk/news/spread/feed/invalidation/contract/freshness/final-invariant failures are never replaceable; the evaluator never writes outbox/Telegram. |

Unknown/empty flag values resolve to `legacy` (fail-safe: `resolve_policy_mode`).

### Shadow evaluation vs production authorization

`evaluate_shadow` returns TWO separate views:

- `proposed_decision` — the **authorization view** of the shadow evaluator. It can never be more
  permissive than the champion decision; the cutover guard (`consolidated_decision_or_fail_closed`)
  can only keep or tighten it. The ONLY path by which a champion `WAIT` can become `ENTER NOW` is
  the separate, explicitly bounded promotion hook in `unified_authority` described in §3 (legacy
  WAIT caused solely by a replaceable policy gate + consolidated 28/28 PASS + re-inspection).
- `counterfactual_decision` + `would_remove_vetoes` — a **hypothetical diagnostic** answering
  "what would the proposed policy decide if its advisory-veto removals were applied". It MAY be
  more permissive than the champion (e.g. `counterfactual_decision = "ENTER NOW"` while the
  champion stays `WAIT`); this case is recorded (`counterfactual_would_relax = 1`) for shadow
  analysis only. Emission is structurally disabled: `emission_allowed = False`,
  `counterfactual_emission = "DISABLED"`, `telegram_sends = 0`, and the storage layer additionally
  enforces `CHECK (emission_allowed = 0)` + `CHECK (telegram_sends = 0)` (extra guard, not the
  primary proof — the evaluator itself never returns an emission and the cutover guard ignores the
  counterfactual).
- `DROPPED_ADVISORY` rules (`CONSENSUS_VETO(`, `INSTITUTION_VETO(`, `ADVISORY_VETO(`,
  `ADVISORY_BLOCK(`, `MANIPULATION_NARRATIVE`, `FALSE_CONFIRM_NARRATIVE`, `QC_RANK_ONLY(`) are the
  ONLY relaxable legacy vetoes. Unknown blocks (`UNEXPLAINED`), retained hard safety blocks
  (`RETAINED_HARD`) and declared model dependencies (`RETAINED_MODEL_REQUIRED`, incl.
  `MODEL_REQUIRED_BLOCK`) are never relaxable — with any of them present the counterfactual stays
  at the legacy decision.

Legacy hard block mapping (`_BLOCK_RULES`, `classify_legacy_block`): every known block string from
`agent_bridge.run_unified_agents` (`safety_blocks` / `missing_required`) maps to the canonical gate
that owns it (`RETAINED_HARD` or `RETAINED_MODEL_REQUIRED`). Missing required dependency
(`MODEL_REQUIRED_AGENT` / `MODEL_REQUIRED_UNAVAILABLE` / `MODEL_REQUIRED_BLOCK`) is retained as a
BLOCK and is never treated as an "advisory veto" removal. Any unmapped block is `UNEXPLAINED` and
forces a fail-closed `WAIT` — it can never be silently dropped.

## 3b. Migration 006 and `schema_version` 5 → 6 (why the assertion moved)

`db.schema_version()` returns `MAX(version)` of `schema_migrations`; every `*.sql` file in
`zf_v6/migrations/` is one version applied in sorted order (`db.migrate()`).
Migration 006 (`006_agent_policy_shadow.sql`) intentionally adds **one new table**
(`zf_agent_policy_shadow`) + two indexes, so `schema_version()` legitimately moves from 5 to 6.

It is strictly additive and non-destructive:
- only `CREATE TABLE IF NOT EXISTS` / `CREATE INDEX IF NOT EXISTS` statements — no
  `DROP / DELETE / ALTER / UPDATE / RENAME / TRUNCATE` anywhere in the file;
- upgrading an existing v5 database leaves every v5 table definition (`sqlite_master.sql`),
  every existing index and all existing rows byte-identical; `PRAGMA integrity_check = ok`;
- idempotent: re-running `db.migrate()` returns `[]`; restarting on the upgraded file reports 6;
- a fresh database gets the identical `zf_agent_policy_shadow` definition.

Tests (in `test_agent_policy_consolidation.py`):
`test_schema_v5_to_v6_upgrade_is_additive_and_non_destructive` (builds a real v5 DB by applying
migrations 1..5, inserts probe data, upgrades in place, compares schema/rows, re-runs migrate,
reopens, and compares with a fresh DB) and `test_migration_006_shadow_table_isolated_and_constrained`
(fresh DB `migrate() == [1..6]`, idempotence, CHECK constraints).

The three existing assertions of `schema_version() == 5`
(`test_zf_v6.py`, `test_phase5d_stress.py`, `test_phase6_production_readiness.py` migration list)
were updated to 6 **because migration 006 is part of this PR**; nothing else in those tests changed.

## 3c. Safety evidence tested (not only test count)

- default `legacy` == baseline: decision, engine status, blocking reasons, gate statuses and
  trace event identical for ENTER NOW / WAIT / news-block / disconnected fixtures;
- unknown legacy block ⇒ `UNEXPLAINED` ⇒ `WAIT` fail-closed (also in the counterfactual view);
- `MODEL_REQUIRED_BLOCK` is never an advisory veto removal; missing model dependency blocks;
- news / feed (disconnect, stale tick, queue overflow, reconnect uncertainty) / spread (abnormal,
  missing baseline) / invalidation / risk (RR fail) / final (no confirmation ⇒ WAIT) invariants
  hold in ALL three modes (legacy, shadow, consolidated);
- shadow / consolidated evaluation never calls the outbox/Telegram dispatcher and leaves champion
  state (`state_json`, `updated_at_ms`), outbox, signals and post-signal rows identical to the
  legacy run; the shadow table is the ONLY extra write;
- restart / rollback does not create a duplicate emission (dedup guard) and preserves shadow rows;
- shared features are computed ONCE per evaluation (call counter test) and the snapshot is
  deeply immutable (recursive check: every nested container is `MappingProxyType` or `tuple`;
  mutation at any depth raises `TypeError`);
- DB CHECKs (`telegram_sends = 0`, `emission_allowed = 0`) are extra guards, not the primary proof.

## 4. Cutover acceptance criteria (operational, NOT profitability proof)

1. CI + all correctness tests pass (`test_agent_policy_consolidation.py`,
   `test_phase6_production_readiness.py`, full pytest suite).
2. Every old hard block mapped to a canonical gate or explicitly active; zero safety gate lost
   (`hard_blocks_that_would_be_lost == []` on every shadow row).
3. Measure-only / soft-watch failure never changes the baseline decision; disabled voters have no
   effect; missing required dependency blocks.
4. Shadow mode = zero Telegram (and zero extra outbox/signals).
5. Zero unexplained decision differences (`unexplained_json == '[]'`). Differences only from
   advisory / double-veto removal, reported separately via `advisory_veto_removals_json` and
   `gate_differences_json`.
6. Hypothesis to be tested before cutover: at least **1,000 replay candidate evaluations** and
   **5 trading days live canary** in `shadow` mode with zero safety regression, read from
   `ZFDatabase.agent_policy_shadow_summary()`.
7. Only after 1–6: set `ZF_V6_AGENT_POLICY=consolidated`.

## 5. Rollback

Single flag: set `ZF_V6_AGENT_POLICY=legacy` (or remove it). This restores the legacy agent
policy immediately. Shadow rows and state/logs are preserved (never deleted), and re-evaluation on
the same database does not regenerate duplicate signals (dedup guard). Tested in
`test_rollback_flag_restores_legacy_without_losing_state_or_duplicate_signals`.

## 6. Cleanup after cutover

- Legacy agent code under `confirmation/agents/` stays on disk for one release after cutover.
- Dead runtime voters (e.g. `institution`, `consensus`) are deleted ONLY after logs confirm they are
  unused; until then they remain `DISABLED` in the registry.

## 7. Forbidden in this PR (and enforced)

- Reactivating weighted scoring or consensus veto (constants OFF + `validate_registry()`).
- WATCH score producing ENTER NOW (consolidated guard can only tighten).
- Deleting news / feed / spread / invalidation / risk / QC hard safety.
- Changing thresholds or TP1 / DOL logic.
- Declaring "more profit" without OOS outcomes.
