-- Migration 006: Agent Policy Consolidation shadow table (strictly isolated diagnostics).
-- One row per candidate evaluation: legacy decision vs proposed consolidated decision,
-- gate differences with reasons, hard blocks that would be lost (must stay empty),
-- unexplained differences (must stay empty), advisory-veto removals (documented separately).
-- Completely isolated from zf_outbox / zf_signals / zf_post_signal: the shadow policy NEVER
-- sends Telegram and never changes the champion's decision.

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
    feature_snapshot_json TEXT NOT NULL DEFAULT '{}',
    telegram_sends INTEGER NOT NULL DEFAULT 0 CHECK (telegram_sends = 0),
    created_at_ms INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_agent_policy_shadow_setup
    ON zf_agent_policy_shadow (setup_id, setup_version, created_at_ms DESC);

CREATE INDEX IF NOT EXISTS idx_agent_policy_shadow_created
    ON zf_agent_policy_shadow (created_at_ms DESC);
