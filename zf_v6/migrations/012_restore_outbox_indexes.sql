-- Migration 012: restore the zf_outbox state index.
-- Migration 004 rebuilt zf_outbox (CREATE new, copy, DROP old, RENAME), which discarded
-- idx_zf_outbox_state created in 003. This re-creates it. Additive only: no columns, no state
-- values and no existing rows are changed. dedup_key already has an implicit unique index
-- from its UNIQUE constraint, so no second index is created for it.

CREATE INDEX IF NOT EXISTS idx_zf_outbox_state ON zf_outbox (state, created_at_ms);
