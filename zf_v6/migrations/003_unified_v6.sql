-- Migration 003: Unified v6.1 transactional outbox, ordered event log, post-signal lifecycle, and agent reports.
-- Strictly read-only market observation & manual MT5 alert delivery; ZERO order/broker execution tables.

CREATE TABLE IF NOT EXISTS zf_outbox (
    outbox_id TEXT PRIMARY KEY,
    dedup_key TEXT NOT NULL UNIQUE,
    setup_id TEXT NOT NULL,
    setup_version INTEGER NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('LONG', 'SHORT')),
    mode TEXT NOT NULL CHECK (mode IN ('paper', 'live')),
    state TEXT NOT NULL CHECK (state IN (
        'PENDING', 'IN_FLIGHT', 'SENT', 'FAILED_RETRYABLE',
        'FAILED_EXPIRED', 'AMBIGUOUS_MANUAL_CHECK', 'SUPPRESSED_PAPER'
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

CREATE TABLE IF NOT EXISTS zf_event_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    symbol TEXT NOT NULL,
    event_kind TEXT NOT NULL CHECK (event_kind IN ('TICK', 'BAR_CLOSE', 'DISCONNECT', 'RECONNECT', 'OVERFLOW')),
    broker_ts_ms INTEGER,
    receive_ts_ms INTEGER NOT NULL,
    process_ts_ms INTEGER,
    sequence INTEGER NOT NULL DEFAULT 0,
    bid TEXT,
    ask TEXT,
    tf TEXT,
    chronology_status TEXT NOT NULL DEFAULT 'OK',
    created_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS zf_post_signal (
    record_id TEXT PRIMARY KEY,
    setup_id TEXT NOT NULL,
    setup_version INTEGER NOT NULL,
    parent_setup_id TEXT,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('LONG', 'SHORT')),
    status TEXT NOT NULL CHECK (status IN (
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

CREATE TABLE IF NOT EXISTS zf_agent_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    setup_id TEXT NOT NULL,
    setup_version INTEGER NOT NULL,
    snapshot_ts_ms INTEGER NOT NULL,
    policy_version TEXT NOT NULL,
    reports_json TEXT NOT NULL,
    created_at_ms INTEGER NOT NULL,
    FOREIGN KEY (setup_id, setup_version) REFERENCES zf_setups(setup_id, setup_version)
);

CREATE INDEX IF NOT EXISTS idx_zf_outbox_state ON zf_outbox (state, created_at_ms);
CREATE INDEX IF NOT EXISTS idx_zf_event_log_sym_ts ON zf_event_log (symbol, broker_ts_ms, sequence);
CREATE INDEX IF NOT EXISTS idx_zf_post_signal_setup ON zf_post_signal (setup_id, setup_version, status);
CREATE INDEX IF NOT EXISTS idx_zf_agent_reports_setup ON zf_agent_reports (setup_id, setup_version, snapshot_ts_ms);
