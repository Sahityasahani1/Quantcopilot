"""Best-effort PostgreSQL write-through. The in-memory ledger stays correct if the database is down."""

from __future__ import annotations

import json
import logging
from typing import Any, Dict

from app.database import get_pg_pool
from app.services.ledger import TradingLedger, get_ledger

logger = logging.getLogger(__name__)


async def mirror_registration(user: Dict[str, Any], account: Dict[str, Any], risk: Dict[str, Any]) -> None:
    pool = await get_pg_pool()
    if pool is None:
        return
    try:
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO users (id, email, password_hash, role)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (id) DO NOTHING
                """,
                user["id"], user["email"], user["password_hash"], user["role"],
            )
            await conn.execute(
                """
                INSERT INTO accounts (id, user_id, name, kind, cash, intraday_drawdown_pct)
                VALUES ($1, $2, $3, $4, $5, $6)
                ON CONFLICT (id) DO NOTHING
                """,
                account["id"], account["user_id"], account["name"], account["kind"],
                account["cash"], account["intraday_drawdown_pct"],
            )
            await conn.execute(
                """
                INSERT INTO user_risk_settings (
                    account_id, max_var_pct, gnn_sensitivity, daily_drawdown_limit_pct,
                    max_order_notional, max_open_positions, auto_hedge_enabled, trading_halted
                ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
                ON CONFLICT (account_id) DO NOTHING
                """,
                risk["account_id"], risk["max_var_pct"], risk["gnn_sensitivity"],
                risk["daily_drawdown_limit_pct"], risk["max_order_notional"],
                risk["max_open_positions"], risk["auto_hedge_enabled"], risk["trading_halted"],
            )
    except Exception:
        logger.exception("Failed to mirror registration")


async def mirror_order(ledger: TradingLedger, order: Dict[str, Any]) -> None:
    pool = await get_pg_pool()
    if pool is None:
        return
    try:
        async with pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    """
                    INSERT INTO orders (
                        id, client_order_id, account_id, symbol, exchange, segment, product_type,
                        side, order_type, qty, filled_qty, limit_price, ltp, stop_loss_price, target_price,
                        status, algo_id, strategy_version, signal_id, order_source,
                        rejection_reason, rejection_rule, broker_order_id
                    ) VALUES (
                        $1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20,$21,$22,$23
                    )
                    ON CONFLICT (id) DO UPDATE SET
                        status = EXCLUDED.status,
                        filled_qty = EXCLUDED.filled_qty,
                        rejection_reason = EXCLUDED.rejection_reason,
                        rejection_rule = EXCLUDED.rejection_rule,
                        broker_order_id = EXCLUDED.broker_order_id,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    order["id"], order["client_order_id"], order["account_id"], order["symbol"],
                    order["exchange"], order["segment"], order["product_type"], order["side"],
                    order["order_type"], order["qty"], order["filled_qty"], order["limit_price"],
                    order["ltp"], order["stop_loss_price"], order["target_price"], order["status"],
                    order["algo_id"], order["strategy_version"], order["signal_id"],
                    order["order_source"], order["rejection_reason"], order["rejection_rule"],
                    order["broker_order_id"],
                )
                account = ledger.accounts[order["account_id"]]
                await conn.execute(
                    "UPDATE accounts SET cash = $2, intraday_drawdown_pct = $3 WHERE id = $1",
                    account["id"], account["cash"], account["intraday_drawdown_pct"],
                )
                for execution in ledger.executions:
                    if execution["order_id"] != order["id"]:
                        continue
                    await conn.execute(
                        """
                        INSERT INTO executions (
                            id, order_id, account_id, symbol, fill_qty, fill_price,
                            brokerage, stt, exchange_fees, gst, sebi_fees, stamp_duty
                        ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)
                        ON CONFLICT (id) DO NOTHING
                        """,
                        execution["id"], execution["order_id"], execution["account_id"], execution["symbol"],
                        execution["fill_qty"], execution["fill_price"], execution["brokerage"], execution["stt"],
                        execution["exchange_fees"], execution["gst"], execution["sebi_fees"], execution["stamp_duty"],
                    )
                key_prefix = (order["account_id"], order["symbol"], order["exchange"], order["product_type"])
                pos = ledger.positions.get(key_prefix)
                if pos is not None:
                    await conn.execute(
                        """
                        INSERT INTO account_positions (account_id, symbol, exchange, product_type, qty, avg_price, realized_pnl)
                        VALUES ($1,$2,$3,$4,$5,$6,$7)
                        ON CONFLICT (account_id, symbol, exchange, product_type) DO UPDATE SET
                            qty = EXCLUDED.qty,
                            avg_price = EXCLUDED.avg_price,
                            realized_pnl = EXCLUDED.realized_pnl
                        """,
                        *key_prefix, pos["qty"], pos["avg_price"], pos["realized_pnl"],
                    )
                risk = ledger.risk[order["account_id"]]
                await conn.execute(
                    "UPDATE user_risk_settings SET trading_halted = $2, updated_at = CURRENT_TIMESTAMP WHERE account_id = $1",
                    order["account_id"], risk["trading_halted"],
                )
    except Exception:
        logger.exception("Failed to mirror order %s", order.get("id"))


async def mirror_risk(account_id: str, risk: Dict[str, Any]) -> None:
    pool = await get_pg_pool()
    if pool is None:
        return
    try:
        async with pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE user_risk_settings SET
                    max_var_pct = $2,
                    gnn_sensitivity = $3,
                    daily_drawdown_limit_pct = $4,
                    max_order_notional = $5,
                    max_open_positions = $6,
                    auto_hedge_enabled = $7,
                    trading_halted = $8,
                    updated_at = CURRENT_TIMESTAMP
                WHERE account_id = $1
                """,
                account_id, risk["max_var_pct"], risk["gnn_sensitivity"], risk["daily_drawdown_limit_pct"],
                risk["max_order_notional"], risk["max_open_positions"], risk["auto_hedge_enabled"], risk["trading_halted"],
            )
    except Exception:
        logger.exception("Failed to mirror risk settings")


async def mirror_audit_tail(ledger: TradingLedger, already: int) -> None:
    pool = await get_pg_pool()
    if pool is None:
        return
    fresh = ledger.audit[already:]
    if not fresh:
        return
    try:
        async with pool.acquire() as conn:
            for event in fresh:
                await conn.execute(
                    """
                    INSERT INTO audit_events (id, actor_id, account_id, event_type, entity_type, entity_id, payload_json, ip_address)
                    VALUES ($1,$2,$3,$4,$5,$6,$7::jsonb,$8)
                    ON CONFLICT (id) DO NOTHING
                    """,
                    event["id"], event["actor_id"], event["account_id"], event["event_type"],
                    event["entity_type"], event["entity_id"], json.dumps(event["payload"]), event["ip_address"],
                )
    except Exception:
        logger.exception("Failed to mirror audit events")


async def mirror_refresh_token(
    token_hash: str,
    user_id: str,
    *,
    revoked: bool = False,
    ttl_seconds: int = 7 * 24 * 60 * 60,
) -> None:
    pool = await get_pg_pool()
    if pool is None:
        return
    try:
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO refresh_tokens (token_hash, user_id, expires_at, revoked)
                VALUES ($1, $2, CURRENT_TIMESTAMP + ($3 || ' seconds')::interval, $4)
                ON CONFLICT (token_hash) DO UPDATE SET
                    revoked = EXCLUDED.revoked
                """,
                token_hash, user_id, str(int(ttl_seconds)), bool(revoked),
            )
    except Exception:
        logger.exception("Failed to mirror refresh token")


async def mirror_broker_credential(account_id: str, broker: str, ciphertext: str) -> None:
    pool = await get_pg_pool()
    if pool is None:
        return
    try:
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO broker_credentials (account_id, broker, ciphertext)
                VALUES ($1, $2, $3)
                ON CONFLICT (account_id) DO UPDATE SET
                    broker = EXCLUDED.broker,
                    ciphertext = EXCLUDED.ciphertext,
                    updated_at = CURRENT_TIMESTAMP
                """,
                account_id, broker, ciphertext,
            )
    except Exception:
        logger.exception("Failed to mirror broker credentials")


async def hydrate_ledger() -> None:
    """Load persisted multi-tenant OMS, risk, positions, and sessions after restart."""
    pool = await get_pg_pool()
    ledger = get_ledger()
    if pool is None or ledger.users:
        return
    try:
        async with pool.acquire() as conn:
            users = await conn.fetch("SELECT id, email, password_hash, role FROM users")
            accounts = await conn.fetch(
                "SELECT id, user_id, name, kind, cash, intraday_drawdown_pct FROM accounts"
            )
            risks = await conn.fetch("SELECT * FROM user_risk_settings")
            orders = await conn.fetch(
                """
                SELECT id, client_order_id, account_id, symbol, exchange, segment, product_type,
                       side, order_type, qty, filled_qty, limit_price, ltp, stop_loss_price, target_price,
                       status, algo_id, strategy_version, signal_id, order_source,
                       rejection_reason, rejection_rule, broker_order_id,
                       EXTRACT(EPOCH FROM created_at) AS created_at,
                       EXTRACT(EPOCH FROM updated_at) AS updated_at
                FROM orders
                ORDER BY created_at ASC
                """
            )
            executions = await conn.fetch(
                """
                SELECT id, order_id, account_id, symbol, fill_qty, fill_price,
                       brokerage, stt, exchange_fees, gst, sebi_fees, stamp_duty,
                       EXTRACT(EPOCH FROM executed_at) AS executed_at
                FROM executions
                ORDER BY executed_at ASC
                """
            )
            positions = await conn.fetch(
                "SELECT account_id, symbol, exchange, product_type, qty, avg_price, realized_pnl FROM account_positions"
            )
            audits = await conn.fetch(
                """
                SELECT id, actor_id, account_id, event_type, entity_type, entity_id,
                       payload_json, ip_address, EXTRACT(EPOCH FROM created_at) AS created_at
                FROM audit_events
                ORDER BY created_at ASC
                """
            )
            creds = await conn.fetch("SELECT account_id, broker, ciphertext FROM broker_credentials")
            tokens = await conn.fetch(
                "SELECT token_hash, user_id, revoked FROM refresh_tokens WHERE expires_at > CURRENT_TIMESTAMP"
            )

        for row in users:
            ledger.users[row["id"]] = dict(row)
        for row in accounts:
            ledger.accounts[row["id"]] = dict(row)
        for row in risks:
            ledger.risk[row["account_id"]] = {
                "account_id": row["account_id"],
                "max_var_pct": row["max_var_pct"],
                "gnn_sensitivity": row["gnn_sensitivity"],
                "daily_drawdown_limit_pct": row["daily_drawdown_limit_pct"],
                "max_order_notional": row["max_order_notional"],
                "max_open_positions": row["max_open_positions"],
                "auto_hedge_enabled": row["auto_hedge_enabled"],
                "trading_halted": row["trading_halted"],
            }
        for row in orders:
            rec = dict(row)
            rec["ltp"] = float(rec.get("ltp") or rec.get("limit_price") or 0.0)
            rec["spread_pct"] = 0.0
            rec["l1_depth_empty"] = False
            rec["amo"] = False
            rec["lot_size"] = 1
            ledger.orders[rec["id"]] = rec
        for row in executions:
            ex = dict(row)
            ex["total"] = float(
                (ex.get("brokerage") or 0.0)
                + (ex.get("stt") or 0.0)
                + (ex.get("exchange_fees") or 0.0)
                + (ex.get("gst") or 0.0)
                + (ex.get("sebi_fees") or 0.0)
                + (ex.get("stamp_duty") or 0.0)
            )
            ledger.executions.append(ex)
        for row in positions:
            key = (row["account_id"], row["symbol"], row["exchange"], row["product_type"])
            ledger.positions[key] = {
                "qty": float(row["qty"]),
                "avg_price": float(row["avg_price"]),
                "realized_pnl": float(row["realized_pnl"]),
            }
        for row in audits:
            ev = dict(row)
            raw_payload = ev.pop("payload_json", "{}")
            ev["payload"] = json.loads(raw_payload) if isinstance(raw_payload, str) else dict(raw_payload or {})
            ledger.audit.append(ev)
        for row in creds:
            ledger.secrets[row["account_id"]] = f"{row['broker']}:{row['ciphertext']}"
        for row in tokens:
            ledger.refresh_hashes[row["token_hash"]] = {
                "user_id": row["user_id"],
                "jti": "",
                "revoked": bool(row["revoked"]),
            }
    except Exception:
        logger.exception("Ledger hydrate skipped")
