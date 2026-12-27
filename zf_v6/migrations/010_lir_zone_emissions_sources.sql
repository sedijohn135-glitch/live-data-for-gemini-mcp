-- Migration 010: /lir zone models C, D, E and F become first-class confirmers in the
-- once-per-zone registry: zf_zone_emissions.source is widened from ('OLD','MODEL_A',
-- 'MODEL_B') to ('OLD','MODEL_A'..'MODEL_F'). Strictly additive: every existing row is
-- copied unchanged; the table is rebuilt because SQLite CHECK constraints cannot be
-- altered in place. ZERO order/broker execution tables (alerting only).

CREATE TABLE IF NOT EXISTS zf_zone_emissions_cf (
    zone_key TEXT PRIMARY KEY,          -- "<setup_id>:v<version>"
    setup_id TEXT NOT NULL,
    setup_version INTEGER NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('LONG', 'SHORT')),
    source TEXT NOT NULL CHECK (source IN
        ('OLD', 'MODEL_A', 'MODEL_B', 'MODEL_C', 'MODEL_D', 'MODEL_E', 'MODEL_F')),
    model_label TEXT NOT NULL,
    dedup_key TEXT NOT NULL,
    emitted_at_ms INTEGER NOT NULL,
    telegram_text TEXT NOT NULL
);

INSERT INTO zf_zone_emissions_cf
    (zone_key, setup_id, setup_version, symbol, side, source, model_label, dedup_key,
     emitted_at_ms, telegram_text)
SELECT zone_key, setup_id, setup_version, symbol, side, source, model_label, dedup_key,
       emitted_at_ms, telegram_text
FROM zf_zone_emissions;

DROP TABLE zf_zone_emissions;

ALTER TABLE zf_zone_emissions_cf RENAME TO zf_zone_emissions;

CREATE INDEX IF NOT EXISTS idx_zf_zone_emissions_setup
    ON zf_zone_emissions (setup_id, setup_version, emitted_at_ms);
