"""TimescaleDB hypertables, intraday candles, and compression policies (Phase 4 P4-02).

Revision ID: 0002_timescaledb_hypertables
Revises: 0001_phase3_oms_auth
Create Date: 2026-12-09
"""

from __future__ import annotations

from alembic import op

revision = "0002_timescaledb_hypertables"
down_revision = "0001_phase3_oms_auth"
branch_labels = None
depends_on = None

INTRADAY_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS intraday_candles (
    symbol VARCHAR(50) NOT NULL,
    exchange VARCHAR(10) NOT NULL DEFAULT 'NSE',
    timeframe VARCHAR(10) NOT NULL DEFAULT '1m',
    bucket_ts TIMESTAMPTZ NOT NULL,
    open_price DOUBLE PRECISION NOT NULL,
    high_price DOUBLE PRECISION NOT NULL,
    low_price DOUBLE PRECISION NOT NULL,
    close_price DOUBLE PRECISION NOT NULL,
    volume BIGINT NOT NULL DEFAULT 0,
    PRIMARY KEY (symbol, exchange, timeframe, bucket_ts)
)
"""

INTRADAY_INDEX_SQL = "CREATE INDEX IF NOT EXISTS idx_intraday_bucket_desc ON intraday_candles (bucket_ts DESC)"

TIMESCALEDB_BLOCK_SQL = """
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'timescaledb') THEN
        CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE;

        PERFORM create_hypertable(
            'intraday_candles',
            'bucket_ts',
            chunk_time_interval => INTERVAL '7 days',
            if_not_exists => TRUE
        );

        IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_name = 'historical_stock_data') THEN
            BEGIN
                ALTER TABLE historical_stock_data DROP CONSTRAINT IF EXISTS historical_stock_data_pkey;
                ALTER TABLE historical_stock_data ADD PRIMARY KEY (symbol, exchange, date, id);
            EXCEPTION WHEN OTHERS THEN
                NULL;
            END;
            PERFORM create_hypertable(
                'historical_stock_data',
                'date',
                chunk_time_interval => INTERVAL '180 days',
                if_not_exists => TRUE,
                migrate_data => TRUE
            );
        END IF;

        ALTER TABLE intraday_candles SET (
            timescaledb.compress,
            timescaledb.compress_segmentby = 'symbol,exchange,timeframe'
        );
        PERFORM add_compression_policy('intraday_candles', INTERVAL '14 days', if_not_exists => TRUE);
    END IF;
END
$$
"""


def upgrade() -> None:
    op.execute(INTRADAY_TABLE_SQL)
    op.execute(INTRADAY_INDEX_SQL)
    op.execute(TIMESCALEDB_BLOCK_SQL)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS intraday_candles CASCADE")
