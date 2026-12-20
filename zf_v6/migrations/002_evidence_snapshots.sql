-- Migration 002: Evidence snapshots, legacy 0.5R comparison metadata, and symbol/status lookup indexes.

ALTER TABLE zf_signals ADD COLUMN evidence_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE zf_signals ADD COLUMN shadow_legacy_comparison_json TEXT;

CREATE INDEX IF NOT EXISTS idx_zf_setups_symbol_status
    ON zf_setups (symbol, engine_status);

CREATE INDEX IF NOT EXISTS idx_zf_events_setup
    ON zf_events (setup_id, setup_version, event_ts_ms);

CREATE INDEX IF NOT EXISTS idx_zf_signals_symbol_ts
    ON zf_signals (symbol, signal_ts_ms);

CREATE INDEX IF NOT EXISTS idx_zf_legacy_symbol
    ON zf_legacy_watches (symbol, updated_at_ms);
