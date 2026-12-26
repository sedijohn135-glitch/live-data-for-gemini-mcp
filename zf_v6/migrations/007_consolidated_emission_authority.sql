-- Migration 007: persistent, additive proof that UnifiedAuthority authorized a consolidated emission.
-- Existing outbox/signal rows are untouched.  Rows predating this migration have no authorization
-- and therefore fail closed if a consolidated dispatcher encounters them.

CREATE TABLE IF NOT EXISTS zf_emission_authorizations (
    dedup_key TEXT PRIMARY KEY,
    setup_id TEXT NOT NULL,
    setup_version INTEGER NOT NULL,
    authority TEXT NOT NULL,
    policy_mode TEXT NOT NULL,
    snapshot_id TEXT NOT NULL,
    provenance_json TEXT NOT NULL,
    created_at_ms INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_zf_emission_authorizations_setup
    ON zf_emission_authorizations (setup_id, setup_version, created_at_ms);
