-- Migration 011: /mes zone models R (refuzim me bisht) and T (thyerje strukture) join
-- A-F on the same live path (same once-per-zone emission, same point-3 revalidate, same
-- persistence). zf_ab_state's model CHECK only allowed 'A'..'F' and zf_zone_emissions'
-- source CHECK only allowed OLD/MODEL_A..MODEL_F: both tables are rebuilt widened.
-- Strictly additive: every existing row is copied unchanged, no state is lost.
-- ZERO order/broker execution tables (alerting only).

CREATE TABLE IF NOT EXISTS zf_ab_state_mes (
    zone_key TEXT NOT NULL,             -- "<setup_id>:v<version>"
    model TEXT NOT NULL CHECK (model IN ('A', 'B', 'C', 'D', 'E', 'F', 'R', 'T')),
    symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('LONG', 'SHORT')),
    state_json TEXT NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    PRIMARY KEY (zone_key, model)
);

INSERT INTO zf_ab_state_mes (zone_key, model, symbol, side, state_json, updated_at_ms)
SELECT zone_key, model, symbol, side, state_json, updated_at_ms
FROM zf_ab_state;

DROP TABLE zf_ab_state;

ALTER TABLE zf_ab_state_mes RENAME TO zf_ab_state;

CREATE TABLE IF NOT EXISTS zf_zone_emissions_mes (
    zone_key TEXT PRIMARY KEY,          -- "<setup_id>:v<version>"
    setup_id TEXT NOT NULL,
    setup_version INTEGER NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('LONG', 'SHORT')),
    source TEXT NOT NULL CHECK (source IN
        ('OLD', 'MODEL_A', 'MODEL_B', 'MODEL_C', 'MODEL_D', 'MODEL_E', 'MODEL_F',
         'MODEL_R', 'MODEL_T')),
    model_label TEXT NOT NULL,
    dedup_key TEXT NOT NULL,
    emitted_at_ms INTEGER NOT NULL,
    telegram_text TEXT NOT NULL
);

INSERT INTO zf_zone_emissions_mes
    (zone_key, setup_id, setup_version, symbol, side, source, model_label, dedup_key,
     emitted_at_ms, telegram_text)
SELECT zone_key, setup_id, setup_version, symbol, side, source, model_label, dedup_key,
       emitted_at_ms, telegram_text
FROM zf_zone_emissions;

DROP TABLE zf_zone_emissions;

ALTER TABLE zf_zone_emissions_mes RENAME TO zf_zone_emissions;

CREATE INDEX IF NOT EXISTS idx_zf_zone_emissions_setup
    ON zf_zone_emissions (setup_id, setup_version, emitted_at_ms);
