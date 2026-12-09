"""Add the last-traded-price snapshot to orders for the multi-worker blotter.

Revision ID: 0003_orders_ltp
Revises: 0002_timescaledb_hypertables
Create Date: 2026-12-09
"""

from __future__ import annotations

from alembic import op

revision = "0003_orders_ltp"
down_revision = "0002_timescaledb_hypertables"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE orders ADD COLUMN IF NOT EXISTS ltp DOUBLE PRECISION")


def downgrade() -> None:
    op.execute("ALTER TABLE orders DROP COLUMN IF EXISTS ltp")
