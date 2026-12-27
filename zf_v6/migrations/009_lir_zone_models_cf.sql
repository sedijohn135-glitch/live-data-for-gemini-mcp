-- Migration 009: /lir zone models C, D, E and F join A and B on the same live path
-- (same once-per-zone emission, same point-3 revalidate, same persistence).
-- zf_ab_state's model CHECK only allowed 'A','B': the table is rebuilt with 'A'..'F'.
-- Strictly additive: every existing row is copied unchanged, no state is lost.
-- ZERO order/broker execution tables (alerting only).

CREATE TABLE IF NOT EXISTS zf_ab_state_cf (
    zone_key TEXT NOT NULL,             -- "<setup_id>:v<version>"
    model TEXT NOT NULL CHECK (model IN ('A', 'B', 'C', 'D', 'E', 'F')),
    symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('LONG', 'SHORT')),
    state_json TEXT NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    PRIMARY KEY (zone_key, model)
);

INSERT INTO zf_ab_state_cf (zone_key, model, symbol, side, state_json, updated_at_ms)
SELECT zone_key, model, symbol, side, state_json, updated_at_ms
FROM zf_ab_state;

DROP TABLE zf_ab_state;

ALTER TABLE zf_ab_state_cf RENAME TO zf_ab_state;
