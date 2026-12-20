-- Migration 001: Initial schema for MULTISNIPER07 v6.0 Zero Float Live Execution Engine
-- Read-only signal & execution-state persistence. No order/broker tables exist.

CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS zf_setups (
    setup_id TEXT NOT NULL,
    setup_version INTEGER NOT NULL,
    strategy_version TEXT NOT NULL,
    contract_version TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('LONG', 'SHORT')),
    scenario_priority INTEGER NOT NULL DEFAULT 1,
    scenario_status TEXT NOT NULL DEFAULT 'WATCH',
    engine_status TEXT NOT NULL DEFAULT 'WATCHING',
    setup_valid INTEGER NOT NULL DEFAULT 0,
    confirmation_complete INTEGER NOT NULL DEFAULT 0,
    execution_valid INTEGER NOT NULL DEFAULT 0,
    zero_float_status TEXT NOT NULL DEFAULT 'PENDING',
    permanent_invalidation INTEGER NOT NULL DEFAULT 0,
    invalidation_reason TEXT,
    invalidation_ts_ms INTEGER,
    needs_reanalysis_reason TEXT,
    objective_status TEXT NOT NULL DEFAULT 'LOCKED',
    created_at_ms INTEGER NOT NULL,
    valid_until_ms INTEGER,
    last_tick_ms INTEGER,
    last_tick_seq INTEGER,
    last_closed_bar_ms_json TEXT NOT NULL DEFAULT '{}',
    contract_json TEXT NOT NULL,
    state_json TEXT NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    PRIMARY KEY (setup_id, setup_version)
);

CREATE TABLE IF NOT EXISTS zf_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_key TEXT NOT NULL UNIQUE,
    setup_id TEXT NOT NULL,
    setup_version INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    event_ts_ms INTEGER NOT NULL,
    payload_json TEXT NOT NULL,
    created_at_ms INTEGER NOT NULL,
    FOREIGN KEY (setup_id, setup_version) REFERENCES zf_setups(setup_id, setup_version)
);

CREATE TABLE IF NOT EXISTS zf_signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_key TEXT NOT NULL UNIQUE,
    setup_id TEXT NOT NULL,
    setup_version INTEGER NOT NULL,
    execution_event_key TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('LONG', 'SHORT')),
    mode TEXT NOT NULL CHECK (mode IN ('paper', 'live')),
    executable_price TEXT NOT NULL,
    quote_side TEXT NOT NULL CHECK (quote_side IN ('ASK', 'BID')),
    sl TEXT NOT NULL,
    tp1 TEXT NOT NULL,
    tp2 TEXT,
    tp3 TEXT,
    live_rr TEXT NOT NULL,
    spread TEXT NOT NULL,
    primary_model_id INTEGER NOT NULL,
    primary_model_name TEXT NOT NULL,
    execution_method TEXT NOT NULL,
    trigger_summary TEXT NOT NULL,
    collection_grade TEXT NOT NULL,
    conviction TEXT NOT NULL,
    confirmation_ts_ms INTEGER NOT NULL,
    signal_ts_ms INTEGER NOT NULL,
    telegram_text TEXT NOT NULL,
    delivered_at_ms INTEGER,
    created_at_ms INTEGER NOT NULL,
    UNIQUE (setup_id, setup_version, execution_event_key),
    FOREIGN KEY (setup_id, setup_version) REFERENCES zf_setups(setup_id, setup_version)
);

CREATE TABLE IF NOT EXISTS zf_replay_runs (
    run_id TEXT PRIMARY KEY,
    setup_id TEXT NOT NULL,
    setup_version INTEGER NOT NULL,
    source_type TEXT NOT NULL CHECK (source_type IN ('ticks', 'ohlc')),
    intrabar_ordering_verified INTEGER NOT NULL DEFAULT 0,
    metrics_json TEXT NOT NULL,
    created_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS zf_legacy_watches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    slot TEXT NOT NULL,
    side TEXT NOT NULL,
    contract_version TEXT NOT NULL DEFAULT 'legacy_v0',
    non_executable INTEGER NOT NULL DEFAULT 1,
    watch_json TEXT NOT NULL,
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL
);
