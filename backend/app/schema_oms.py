"""
Phase 3 relational schema: users, accounts, orders, executions, risk, audit.

Applied on startup from db_init and mirrored by backend/alembic/versions/0001_oms_auth.py.
Identifiers are TEXT so asyncpg does not need a UUID codec.
"""

OMS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS intraday_bars (
    symbol TEXT NOT NULL,
    exchange TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    ts TIMESTAMPTZ NOT NULL,
    open DOUBLE PRECISION NOT NULL,
    high DOUBLE PRECISION NOT NULL,
    low DOUBLE PRECISION NOT NULL,
    close DOUBLE PRECISION NOT NULL,
    volume BIGINT NOT NULL DEFAULT 0,
    oi BIGINT,
    PRIMARY KEY (symbol, exchange, timeframe, ts)
);
CREATE INDEX IF NOT EXISTS idx_intraday_bars_lookup
    ON intraday_bars (symbol, timeframe, ts DESC);

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('VIEWER', 'ANALYST', 'TRADER', 'RISK_ADMIN')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'PAPER' CHECK (kind IN ('PAPER', 'LIVE', 'RESEARCH_LAB')),
    cash DOUBLE PRECISION NOT NULL DEFAULT 0,
    intraday_drawdown_pct DOUBLE PRECISION NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_accounts_user ON accounts (user_id);

CREATE TABLE IF NOT EXISTS user_risk_settings (
    account_id TEXT PRIMARY KEY REFERENCES accounts(id),
    max_var_pct DOUBLE PRECISION NOT NULL DEFAULT 2.5,
    gnn_sensitivity TEXT NOT NULL DEFAULT 'BALANCED',
    daily_drawdown_limit_pct DOUBLE PRECISION NOT NULL DEFAULT 5.0,
    max_order_notional DOUBLE PRECISION NOT NULL DEFAULT 5000000,
    max_open_positions INTEGER NOT NULL DEFAULT 25,
    auto_hedge_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    trading_halted BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    client_order_id TEXT NOT NULL,
    account_id TEXT NOT NULL REFERENCES accounts(id),
    symbol TEXT NOT NULL,
    exchange TEXT NOT NULL DEFAULT 'NSE',
    segment TEXT NOT NULL DEFAULT 'EQ',
    product_type TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
    order_type TEXT NOT NULL CHECK (order_type IN ('MARKET', 'LIMIT')),
    qty DOUBLE PRECISION NOT NULL,
    filled_qty DOUBLE PRECISION NOT NULL DEFAULT 0,
    limit_price DOUBLE PRECISION,
    ltp DOUBLE PRECISION,
    trigger_price DOUBLE PRECISION,
    stop_loss_price DOUBLE PRECISION,
    target_price DOUBLE PRECISION,
    status TEXT NOT NULL,
    algo_id TEXT,
    strategy_version TEXT,
    signal_id TEXT,
    order_source TEXT NOT NULL DEFAULT 'API',
    rejection_reason TEXT,
    rejection_rule TEXT,
    broker_order_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_account_client_order UNIQUE (account_id, client_order_id)
);
CREATE INDEX IF NOT EXISTS idx_orders_account_status ON orders (account_id, status);

-- Idempotent upgrade for databases created before TRL 6.
ALTER TABLE orders ADD COLUMN IF NOT EXISTS ltp DOUBLE PRECISION;

CREATE TABLE IF NOT EXISTS executions (
    id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL REFERENCES orders(id),
    account_id TEXT NOT NULL REFERENCES accounts(id),
    symbol TEXT NOT NULL,
    fill_qty DOUBLE PRECISION NOT NULL,
    fill_price DOUBLE PRECISION NOT NULL,
    brokerage DOUBLE PRECISION NOT NULL DEFAULT 0,
    stt DOUBLE PRECISION NOT NULL DEFAULT 0,
    exchange_fees DOUBLE PRECISION NOT NULL DEFAULT 0,
    gst DOUBLE PRECISION NOT NULL DEFAULT 0,
    sebi_fees DOUBLE PRECISION NOT NULL DEFAULT 0,
    stamp_duty DOUBLE PRECISION NOT NULL DEFAULT 0,
    executed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS audit_events (
    id TEXT PRIMARY KEY,
    actor_id TEXT,
    account_id TEXT,
    event_type TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT,
    payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    ip_address TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_audit_account_time ON audit_events (account_id, created_at DESC);

CREATE TABLE IF NOT EXISTS account_positions (
    account_id TEXT NOT NULL REFERENCES accounts(id),
    symbol TEXT NOT NULL,
    exchange TEXT NOT NULL DEFAULT 'NSE',
    product_type TEXT NOT NULL,
    qty DOUBLE PRECISION NOT NULL,
    avg_price DOUBLE PRECISION NOT NULL,
    realized_pnl DOUBLE PRECISION NOT NULL DEFAULT 0,
    PRIMARY KEY (account_id, symbol, exchange, product_type)
);

CREATE TABLE IF NOT EXISTS broker_credentials (
    account_id TEXT PRIMARY KEY REFERENCES accounts(id),
    broker TEXT NOT NULL,
    ciphertext TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS refresh_tokens (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    expires_at TIMESTAMPTZ NOT NULL,
    revoked BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS universe_membership (
    isin TEXT NOT NULL,
    symbol TEXT NOT NULL,
    start_date DATE NOT NULL,
    end_date DATE NOT NULL,
    exit_reason TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (exit_reason IN ('ACTIVE', 'DELISTED', 'MERGED', 'SUSPENDED')),
    delist_recovery_px DOUBLE PRECISION,
    sector TEXT NOT NULL DEFAULT 'OTHER',
    is_fno BOOLEAN NOT NULL DEFAULT FALSE,
    lot_size INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (isin, start_date)
);
CREATE INDEX IF NOT EXISTS idx_universe_dates ON universe_membership (start_date, end_date);

CREATE TABLE IF NOT EXISTS shadow_signal_snapshots (
    run_id TEXT NOT NULL,
    trade_date DATE NOT NULL,
    symbol TEXT NOT NULL,
    target_weight DOUBLE PRECISION NOT NULL,
    pred_q50 DOUBLE PRECISION NOT NULL,
    cqr_lo80 DOUBLE PRECISION,
    cqr_hi80 DOUBLE PRECISION,
    model_version TEXT NOT NULL DEFAULT 'v2',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (run_id, symbol)
);
CREATE INDEX IF NOT EXISTS idx_shadow_signals_date ON shadow_signal_snapshots (trade_date DESC);

CREATE TABLE IF NOT EXISTS shadow_parity_daily (
    trade_date DATE PRIMARY KEY,
    live_nav DOUBLE PRECISION NOT NULL,
    bt_nav DOUBLE PRECISION NOT NULL,
    live_ret DOUBLE PRECISION NOT NULL,
    bt_ret DOUBLE PRECISION NOT NULL,
    impl_shortfall_bps DOUBLE PRECISION NOT NULL,
    weight_te_pct DOUBLE PRECISION NOT NULL,
    rolling_20d_corr DOUBLE PRECISION NOT NULL,
    psi_max DOUBLE PRECISION NOT NULL DEFAULT 0,
    missed_fills_count INTEGER NOT NULL DEFAULT 0,
    parity_ok BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""
