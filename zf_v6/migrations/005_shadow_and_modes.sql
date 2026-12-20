-- Migration 005: Separate diagnostic table for UNIFIED_SHADOW comparisons.
-- Completely isolated from production trade accounting (zf_post_signal / zf_signals / zf_outbox / accountant).

CREATE TABLE IF NOT EXISTS zf_shadow_comparisons (
    shadow_id TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    setup_id TEXT,
    setup_version INTEGER,
    legacy_watch_id TEXT,
    contract_completeness TEXT NOT NULL CHECK (contract_completeness IN (
        'COMPLETE_V61', 'SHADOW_CONTRACT_INCOMPLETE'
    )),
    missing_fields_json TEXT NOT NULL DEFAULT '[]',
    legacy_decision TEXT,
    legacy_ts_ms INTEGER,
    unified_decision TEXT,
    unified_ts_ms INTEGER,
    first_conf_ts_ms INTEGER,
    first_eligible_price TEXT,
    current_exec_price TEXT,
    current_rr TEXT,
    failed_gates_json TEXT NOT NULL DEFAULT '[]',
    model_id INTEGER,
    timing_relation TEXT NOT NULL DEFAULT 'PENDING' CHECK (timing_relation IN (
        'EARLIER', 'LATER', 'REJECTED', 'AGREE', 'INCOMPLETE', 'PENDING'
    )),
    timing_delta_ms INTEGER,
    gate_diffs_json TEXT NOT NULL DEFAULT '[]',
    notes TEXT,
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_zf_shadow_symbol_ts
    ON zf_shadow_comparisons (symbol, updated_at_ms DESC);
