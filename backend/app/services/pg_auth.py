"""Read-through helpers that keep every API worker's auth cache coherent.

The in-memory ledger is hydrated once at boot. Users registered *after* a
worker booted (or on another replica) would otherwise be invisible to that
worker. These helpers lazily pull the missing user/account/risk rows from
PostgreSQL and cache them in the worker-local ledger.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from app.database import get_pg_pool
from app.services.ledger import TradingLedger


async def fetch_user_by_email(ledger: TradingLedger, email: str) -> Optional[Dict[str, Any]]:
    cached = ledger.user_by_email(email)
    if cached is not None:
        return cached
    pool = await get_pg_pool()
    if pool is None:
        return None
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, email, password_hash, role FROM users WHERE lower(email) = lower($1)",
            email.strip(),
        )
    if row is None:
        return None
    user = dict(row)
    ledger.users[user["id"]] = user
    return user


async def fetch_user_by_id(ledger: TradingLedger, user_id: str) -> Optional[Dict[str, Any]]:
    cached = ledger.users.get(user_id)
    if cached is not None:
        return cached
    pool = await get_pg_pool()
    if pool is None:
        return None
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, email, password_hash, role FROM users WHERE id = $1", user_id
        )
    if row is None:
        return None
    user = dict(row)
    ledger.users[user["id"]] = user
    return user


async def fetch_account(ledger: TradingLedger, account_id: str) -> Optional[Dict[str, Any]]:
    cached = ledger.accounts.get(account_id)
    if cached is not None:
        return cached
    pool = await get_pg_pool()
    if pool is None:
        return None
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, user_id, name, kind, cash, intraday_drawdown_pct FROM accounts WHERE id = $1",
            account_id,
        )
    if row is None:
        return None
    account = dict(row)
    ledger.accounts[account["id"]] = account
    return account


async def fetch_primary_account(ledger: TradingLedger, user_id: str) -> Optional[Dict[str, Any]]:
    cached = ledger.primary_account(user_id)
    if cached is not None:
        return cached
    pool = await get_pg_pool()
    if pool is None:
        return None
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, user_id, name, kind, cash, intraday_drawdown_pct
            FROM accounts WHERE user_id = $1 ORDER BY created_at ASC LIMIT 1
            """,
            user_id,
        )
    if row is None:
        return None
    account = dict(row)
    ledger.accounts[account["id"]] = account
    return account


async def fetch_risk(ledger: TradingLedger, account_id: str) -> Optional[Dict[str, Any]]:
    cached = ledger.risk.get(account_id)
    if cached is not None:
        return cached
    pool = await get_pg_pool()
    if pool is None:
        return None
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM user_risk_settings WHERE account_id = $1", account_id
        )
    if row is None:
        return None
    risk = {
        "account_id": row["account_id"],
        "max_var_pct": row["max_var_pct"],
        "gnn_sensitivity": row["gnn_sensitivity"],
        "daily_drawdown_limit_pct": row["daily_drawdown_limit_pct"],
        "max_order_notional": row["max_order_notional"],
        "max_open_positions": row["max_open_positions"],
        "auto_hedge_enabled": row["auto_hedge_enabled"],
        "trading_halted": row["trading_halted"],
    }
    ledger.risk[account_id] = risk
    return risk


async def ensure_cached_principal(
    ledger: TradingLedger, user_id: str, account_id: str
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Populate user + account + risk from PostgreSQL on a worker cache miss."""
    user = await fetch_user_by_id(ledger, user_id)
    account = await fetch_account(ledger, account_id)
    if user is not None and account is not None:
        await fetch_risk(ledger, account_id)
    return user, account


async def fetch_refresh_token(ledger: TradingLedger, token_hash: str) -> Optional[Dict[str, Any]]:
    cached = ledger.refresh_hashes.get(token_hash)
    if cached is not None:
        return cached
    pool = await get_pg_pool()
    if pool is None:
        return None
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT token_hash, user_id, revoked FROM refresh_tokens
            WHERE token_hash = $1 AND expires_at > CURRENT_TIMESTAMP
            """,
            token_hash,
        )
    if row is None:
        return None
    stored = {"user_id": row["user_id"], "jti": "", "revoked": bool(row["revoked"])}
    ledger.refresh_hashes[token_hash] = stored
    return stored
