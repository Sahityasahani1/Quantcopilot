"""Add PIT universe membership and live shadow-parity tracking tables.

Revision ID: 0004_pit_and_shadow_parity
Revises: 0003_orders_ltp
Create Date: 2026-12-17
"""

from __future__ import annotations

from alembic import op

revision = "0004_pit_and_shadow_parity"
down_revision = "0003_orders_ltp"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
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
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS shadow_parity_daily")
    op.execute("DROP TABLE IF EXISTS shadow_signal_snapshots")
    op.execute("DROP TABLE IF EXISTS universe_membership")
