-- Migration 008: /lir mode — the once-per-zone emission registry and the zone models A/B state.
-- Strictly additive: no existing row is modified or deleted; both tables are empty until the
-- owner switches to /lir. ZERO order/broker execution tables (alerting only).

CREATE TABLE IF NOT EXISTS zf_zone_emissions (
    zone_key TEXT PRIMARY KEY,          -- "<setup_id>:v<version>"
    setup_id TEXT NOT NULL,
    setup_version INTEGER NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('LONG', 'SHORT')),
    source TEXT NOT NULL CHECK (source IN ('OLD', 'MODEL_A', 'MODEL_B')),
    model_label TEXT NOT NULL,
    dedup_key TEXT NOT NULL,
    emitted_at_ms INTEGER NOT NULL,
    telegram_text TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_zf_zone_emissions_setup
    ON zf_zone_emissions (setup_id, setup_version, emitted_at_ms);

CREATE TABLE IF NOT EXISTS zf_ab_state (
    zone_key TEXT NOT NULL,             -- "<setup_id>:v<version>"
    model TEXT NOT NULL CHECK (model IN ('A', 'B')),
    symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('LONG', 'SHORT')),
    state_json TEXT NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    PRIMARY KEY (zone_key, model)
);
