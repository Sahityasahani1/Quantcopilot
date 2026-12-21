"""Persist live aggregated market bars.

Revision ID: 0005_intraday_bars
Revises: 0004_pit_and_shadow_parity
"""

from alembic import op

revision = "0005_intraday_bars"
down_revision = "0004_pit_and_shadow_parity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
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
    """)
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'timescaledb') THEN
                CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE;
                PERFORM create_hypertable('intraday_bars', 'ts', chunk_time_interval => INTERVAL '7 days', if_not_exists => TRUE);
            END IF;
        END $$;
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS intraday_bars")
