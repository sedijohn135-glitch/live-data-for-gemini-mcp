-- Migration 004 (Phase 5B.4): Explicit delivery/post-signal lifecycle states preserving all existing rows.

CREATE TABLE zf_outbox_new (
    outbox_id TEXT PRIMARY KEY,
    dedup_key TEXT NOT NULL UNIQUE,
    setup_id TEXT NOT NULL,
    setup_version INTEGER NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('LONG', 'SHORT')),
    mode TEXT NOT NULL CHECK (mode IN ('paper', 'live')),
    state TEXT NOT NULL CHECK (state IN (
        'PENDING', 'OUTBOX_PENDING', 'DISPATCH_REVALIDATING', 'DISPATCH_ABORTED',
        'DISPATCH_ATTEMPTED', 'IN_FLIGHT', 'DELIVERY_ACKNOWLEDGED', 'SENT',
        'FAILED_RETRYABLE', 'FAILED_EXPIRED', 'DELIVERY_AMBIGUOUS',
        'AMBIGUOUS_MANUAL_CHECK', 'SUPPRESSED_PAPER'
    )),
    attempts INTEGER NOT NULL DEFAULT 0,
    telegram_text TEXT NOT NULL,
    valid_entry_low TEXT NOT NULL,
    valid_entry_high TEXT NOT NULL,
    candidate_exec_price TEXT NOT NULL,
    quote_side TEXT NOT NULL CHECK (quote_side IN ('ASK', 'BID')),
    confirmation_ts_ms INTEGER NOT NULL,
    first_eligible_event_ts_ms INTEGER NOT NULL,
    dispatch_ts_ms INTEGER,
    last_error TEXT,
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    FOREIGN KEY (setup_id, setup_version) REFERENCES zf_setups(setup_id, setup_version)
);
INSERT INTO zf_outbox_new SELECT * FROM zf_outbox;
DROP TABLE zf_outbox;
ALTER TABLE zf_outbox_new RENAME TO zf_outbox;

CREATE TABLE zf_post_signal_new (
    record_id TEXT PRIMARY KEY,
    setup_id TEXT NOT NULL,
    setup_version INTEGER NOT NULL,
    parent_setup_id TEXT,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('LONG', 'SHORT')),
    status TEXT NOT NULL CHECK (status IN (
        'CANDIDATE_ELIGIBLE', 'OUTBOX_PENDING', 'DISPATCH_REVALIDATING',
        'DISPATCH_ABORTED', 'DISPATCH_ATTEMPTED', 'DELIVERY_ACKNOWLEDGED',
        'DELIVERY_AMBIGUOUS', 'SUPPRESSED_PAPER', 'PAPER_SIMULATED_ENTRY',
        'SIGNAL_SENT', 'PAPER_POSITION', 'USER_CONFIRMED_ENTRY',
        'ACTUAL_CONFIRMED_EXIT', 'HYPOTHETICAL_OUTCOME', 'ADVISORY_CANDIDATE'
    )),
    reference_alert_price TEXT,
    actual_entry_price TEXT,
    actual_entry_ts_ms INTEGER,
    actual_exit_price TEXT,
    actual_exit_ts_ms INTEGER,
    hypothetical_outcome TEXT,
    hypothetical_mae_r TEXT,
    hypothetical_mfe_r TEXT,
    sl TEXT,
    tp1 TEXT,
    tp2 TEXT,
    tp3 TEXT,
    notes_json TEXT NOT NULL DEFAULT '{}',
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL
);
INSERT INTO zf_post_signal_new SELECT * FROM zf_post_signal;
DROP TABLE zf_post_signal;
ALTER TABLE zf_post_signal_new RENAME TO zf_post_signal;
