-- Migration 006: Agent Policy Consolidation shadow table (strictly isolated diagnostics).
-- ADDITIVE ONLY: creates one new table + two indexes. No existing table, column or row is
-- altered, dropped or rewritten (upgrades a v5 database in place; fresh databases get the same
-- schema). This is why schema_version intentionally moves 5 -> 6 (see
-- docs/AGENT_POLICY_CONSOLIDATION.md section "Migration 006 and schema_version 5 -> 6").
--
-- Diagnostic rows compare legacy vs proposed consolidated decisions, gate differences with
-- reasons, and hard blocks that would be lost (must stay empty). The production pipeline
-- limits writes to the first row, decision/status/reason transitions and 15-minute heartbeats;
-- this schema does not change evaluation or emission frequency.
-- unexplained differences (must stay empty), advisory-veto removals (documented separately),
-- and the HYPOTHETICAL counterfactual verdict (may be more permissive; emission is permanently
-- disabled: CHECK (emission_allowed = 0) and CHECK (telegram_sends = 0)).
-- Completely isolated from zf_outbox / zf_signals / zf_post_signal: the shadow policy NEVER
-- sends Telegram and never changes the champion's decision or state.

CREATE TABLE IF NOT EXISTS zf_agent_policy_shadow (
    shadow_id TEXT PRIMARY KEY,
    setup_id TEXT NOT NULL,
    setup_version INTEGER NOT NULL,
    symbol TEXT NOT NULL DEFAULT '',
    side TEXT NOT NULL DEFAULT '',
    snapshot_id TEXT NOT NULL DEFAULT '',
    cycle_id TEXT NOT NULL DEFAULT '',
    policy_mode TEXT NOT NULL DEFAULT 'shadow' CHECK (policy_mode IN ('shadow', 'consolidated')),
    policy_version TEXT NOT NULL,
    registry_version TEXT NOT NULL,
    rollback_flag TEXT NOT NULL,
    legacy_decision TEXT,
    legacy_engine_status TEXT,
    proposed_decision TEXT,
    decision_changed INTEGER NOT NULL DEFAULT 0 CHECK (decision_changed IN (0, 1)),
    gate_differences_json TEXT NOT NULL DEFAULT '[]',
    reasons_json TEXT NOT NULL DEFAULT '[]',
    blocks_classified_json TEXT NOT NULL DEFAULT '[]',
    hard_blocks_lost_json TEXT NOT NULL DEFAULT '[]',
    unexplained_json TEXT NOT NULL DEFAULT '[]',
    advisory_veto_removals_json TEXT NOT NULL DEFAULT '[]',
    counterfactual_decision TEXT,
    counterfactual_would_relax INTEGER NOT NULL DEFAULT 0 CHECK (counterfactual_would_relax IN (0, 1)),
    would_remove_vetoes_json TEXT NOT NULL DEFAULT '[]',
    emission_allowed INTEGER NOT NULL DEFAULT 0 CHECK (emission_allowed = 0),
    feature_snapshot_json TEXT NOT NULL DEFAULT '{}',
    telegram_sends INTEGER NOT NULL DEFAULT 0 CHECK (telegram_sends = 0),
    created_at_ms INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_agent_policy_shadow_setup
    ON zf_agent_policy_shadow (setup_id, setup_version, created_at_ms DESC);

CREATE INDEX IF NOT EXISTS idx_agent_policy_shadow_created
    ON zf_agent_policy_shadow (created_at_ms DESC);
