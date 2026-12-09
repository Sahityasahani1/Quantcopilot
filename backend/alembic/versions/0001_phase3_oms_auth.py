"""Phase 3: users, accounts, orders, executions, risk settings, audit trail.

Revision ID: 0001_phase3_oms_auth
Revises:
Create Date: 2026-12-08
"""

from __future__ import annotations

from alembic import op

from app.schema_oms import OMS_SCHEMA_SQL

revision = "0001_phase3_oms_auth"
down_revision = None
branch_labels = None
depends_on = None

_DROP_ORDER = (
    "refresh_tokens",
    "broker_credentials",
    "account_positions",
    "audit_events",
    "executions",
    "orders",
    "user_risk_settings",
    "accounts",
    "users",
)


def _statements(sql_blob: str) -> list[str]:
    lines = [line for line in sql_blob.splitlines() if not line.strip().startswith("--")]
    cleaned = "\n".join(lines)
    return [stmt.strip() for stmt in cleaned.split(";") if stmt.strip()]


def upgrade() -> None:
    for stmt in _statements(OMS_SCHEMA_SQL):
        op.execute(stmt)


def downgrade() -> None:
    for table in _DROP_ORDER:
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
