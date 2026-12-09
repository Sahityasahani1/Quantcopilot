"""Transactional PostgreSQL source of truth for the OMS/RMS.

The in-memory :class:`TradingLedger` remains the fast, dependency-free path used
by unit tests and single-worker local development. When PostgreSQL is
connected, order placement, risk limits, kill-switch state and the research-lab
position book are read and written here instead, inside a single transaction
that locks the account row. That removes the ``uvicorn --workers 2`` split-brain
where every worker had its own copy of the order state.
"""

from __future__ import annotations

import json
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

import asyncpg

from app.services.ledger import TradingLedger, default_risk
from app.services.oms import TERMINAL, OrderService, resolve_session_open

_ORDER_COLUMNS = (
    "id, client_order_id, account_id, symbol, exchange, segment, product_type, "
    "side, order_type, qty, filled_qty, limit_price, ltp, stop_loss_price, target_price, "
    "status, algo_id, strategy_version, signal_id, order_source, "
    "rejection_reason, rejection_rule, broker_order_id, created_at, updated_at"
)

_TERMINAL = tuple(sorted(TERMINAL))


def _epoch(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.timestamp()
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _order_row(row: asyncpg.Record) -> Dict[str, Any]:
    order = dict(row)
    order["created_at"] = _epoch(order.get("created_at"))
    order["updated_at"] = _epoch(order.get("updated_at"))
    order["ltp"] = float(order.get("ltp") or order.get("limit_price") or 0.0)
    order["spread_pct"] = 0.0
    order["l1_depth_empty"] = False
    order["amo"] = False
    order["lot_size"] = 1
    return order


def _risk_row(row: asyncpg.Record) -> Dict[str, Any]:
    risk = dict(row)
    if "account_id" not in risk:
        risk["account_id"] = None
    return risk


async def _insert_audit(conn: asyncpg.Connection, event: Dict[str, Any]) -> None:
    await conn.execute(
        """
        INSERT INTO audit_events (
            id, actor_id, account_id, event_type, entity_type, entity_id,
            payload_json, ip_address, created_at
        ) VALUES ($1,$2,$3,$4,$5,$6,$7::jsonb,$8,to_timestamp($9))
        ON CONFLICT (id) DO NOTHING
        """,
        event["id"],
        event.get("actor_id"),
        event.get("account_id"),
        event["event_type"],
        event["entity_type"],
        event.get("entity_id"),
        json.dumps(event.get("payload") or {}),
        event.get("ip_address"),
        float(event.get("created_at") or time.time()),
    )


async def _upsert_order(conn: asyncpg.Connection, order: Dict[str, Any]) -> None:
    await conn.execute(
        """
        INSERT INTO orders (
            id, client_order_id, account_id, symbol, exchange, segment, product_type,
            side, order_type, qty, filled_qty, limit_price, ltp, stop_loss_price, target_price,
            status, algo_id, strategy_version, signal_id, order_source,
            rejection_reason, rejection_rule, broker_order_id, created_at, updated_at
        ) VALUES (
            $1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20,
            $21,$22,$23,to_timestamp($24),to_timestamp($25)
        )
        ON CONFLICT (id) DO UPDATE SET
            status = EXCLUDED.status,
            filled_qty = EXCLUDED.filled_qty,
            rejection_reason = EXCLUDED.rejection_reason,
            rejection_rule = EXCLUDED.rejection_rule,
            broker_order_id = EXCLUDED.broker_order_id,
            updated_at = EXCLUDED.updated_at
        """,
        order["id"],
        order["client_order_id"],
        order["account_id"],
        order["symbol"],
        order["exchange"],
        order["segment"],
        order["product_type"],
        order["side"],
        order["order_type"],
        order["qty"],
        order["filled_qty"],
        order["limit_price"],
        order["ltp"],
        order["stop_loss_price"],
        order["target_price"],
        order["status"],
        order["algo_id"],
        order["strategy_version"],
        order["signal_id"],
        order["order_source"],
        order["rejection_reason"],
        order["rejection_rule"],
        order["broker_order_id"],
        float(order["created_at"]),
        float(order["updated_at"]),
    )


class PgOmsStore:
    """Async, transactional OMS/RMS repository."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self.pool = pool

    # ------------------------------------------------------------------ orders
    async def place_order(
        self,
        account_id: str,
        payload: Dict[str, Any],
        *,
        actor_id: str,
        session_open: Optional[bool] = None,
        ip_address: Optional[str] = None,
        redis_halted: bool = False,
    ) -> Dict[str, Any]:
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                account_row = await conn.fetchrow(
                    """
                    SELECT id, user_id, name, kind, cash, intraday_drawdown_pct
                    FROM accounts WHERE id = $1 FOR UPDATE
                    """,
                    account_id,
                )
                if account_row is None:
                    raise KeyError(f"Account {account_id} is not provisioned in PostgreSQL.")

                # The account row lock serialises concurrent retries: the second
                # transaction observes the first commit before this lookup.
                existing = await conn.fetchrow(
                    f"SELECT {_ORDER_COLUMNS} FROM orders WHERE account_id = $1 AND client_order_id = $2",
                    account_id,
                    payload["client_order_id"],
                )
                if existing is not None:
                    return _order_row(existing)

                risk_row = await conn.fetchrow(
                    "SELECT * FROM user_risk_settings WHERE account_id = $1 FOR UPDATE",
                    account_id,
                )
                if risk_row is None:
                    raise KeyError(f"Risk settings for account {account_id} are missing.")

                position_rows = await conn.fetch(
                    """
                    SELECT symbol, exchange, product_type, qty, avg_price, realized_pnl
                    FROM account_positions WHERE account_id = $1 FOR UPDATE
                    """,
                    account_id,
                )

                ledger = TradingLedger()
                account = dict(account_row)
                ledger.accounts[account_id] = account
                risk = _risk_row(risk_row)
                risk["account_id"] = account_id
                risk["trading_halted"] = bool(risk.get("trading_halted")) or redis_halted
                ledger.risk[account_id] = risk
                for row in position_rows:
                    key = (account_id, row["symbol"], row["exchange"], row["product_type"])
                    ledger.positions[key] = {
                        "qty": float(row["qty"]),
                        "avg_price": float(row["avg_price"]),
                        "realized_pnl": float(row["realized_pnl"]),
                    }

                audit_before = len(ledger.audit)
                if session_open is None:
                    session_open = resolve_session_open()
                order = OrderService(ledger).place_order(
                    account,
                    payload,
                    actor_id=actor_id,
                    session_open=session_open,
                    ip_address=ip_address,
                )

                await _upsert_order(conn, order)

                for execution in ledger.executions:
                    if execution["order_id"] != order["id"]:
                        continue
                    await conn.execute(
                        """
                        INSERT INTO executions (
                            id, order_id, account_id, symbol, fill_qty, fill_price,
                            brokerage, stt, exchange_fees, gst, sebi_fees, stamp_duty, executed_at
                        ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,to_timestamp($13))
                        ON CONFLICT (id) DO NOTHING
                        """,
                        execution["id"],
                        execution["order_id"],
                        execution["account_id"],
                        execution["symbol"],
                        execution["fill_qty"],
                        execution["fill_price"],
                        execution["brokerage"],
                        execution["stt"],
                        execution["exchange_fees"],
                        execution["gst"],
                        execution["sebi_fees"],
                        execution["stamp_duty"],
                        float(execution["executed_at"]),
                    )

                key = (account_id, order["symbol"], order["exchange"], order["product_type"])
                position = ledger.positions.get(key)
                if position is not None:
                    await conn.execute(
                        """
                        INSERT INTO account_positions (
                            account_id, symbol, exchange, product_type, qty, avg_price, realized_pnl
                        ) VALUES ($1,$2,$3,$4,$5,$6,$7)
                        ON CONFLICT (account_id, symbol, exchange, product_type) DO UPDATE SET
                            qty = EXCLUDED.qty,
                            avg_price = EXCLUDED.avg_price,
                            realized_pnl = EXCLUDED.realized_pnl
                        """,
                        account_id,
                        order["symbol"],
                        order["exchange"],
                        order["product_type"],
                        position["qty"],
                        position["avg_price"],
                        position["realized_pnl"],
                    )

                await conn.execute(
                    """
                    UPDATE accounts SET cash = $2, intraday_drawdown_pct = $3 WHERE id = $1
                    """,
                    account_id,
                    account["cash"],
                    account["intraday_drawdown_pct"],
                )
                await conn.execute(
                    """
                    UPDATE user_risk_settings
                    SET trading_halted = $2, updated_at = CURRENT_TIMESTAMP
                    WHERE account_id = $1
                    """,
                    account_id,
                    risk["trading_halted"],
                )
                for event in ledger.audit[audit_before:]:
                    await _insert_audit(conn, event)
                return order

    async def list_orders(self, account_id: str, limit: int = 500) -> List[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                f"SELECT {_ORDER_COLUMNS} FROM orders WHERE account_id = $1 "
                "ORDER BY created_at DESC LIMIT $2",
                account_id,
                int(limit),
            )
        return [_order_row(row) for row in rows]

    async def get_order(self, account_id: str, order_id: str) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                f"SELECT {_ORDER_COLUMNS} FROM orders WHERE account_id = $1 AND id = $2",
                account_id,
                order_id,
            )
        return _order_row(row) if row is not None else None

    # -------------------------------------------------------------------- risk
    async def get_risk(self, account_id: str) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM user_risk_settings WHERE account_id = $1", account_id
            )
        return _risk_row(row) if row is not None else None

    async def update_risk(
        self,
        account_id: str,
        values: Dict[str, Any],
        *,
        actor_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    """
                    INSERT INTO user_risk_settings (
                        account_id, max_var_pct, gnn_sensitivity, daily_drawdown_limit_pct,
                        max_order_notional, max_open_positions, auto_hedge_enabled, trading_halted
                    ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
                    ON CONFLICT (account_id) DO UPDATE SET
                        max_var_pct = EXCLUDED.max_var_pct,
                        gnn_sensitivity = EXCLUDED.gnn_sensitivity,
                        daily_drawdown_limit_pct = EXCLUDED.daily_drawdown_limit_pct,
                        max_order_notional = EXCLUDED.max_order_notional,
                        max_open_positions = EXCLUDED.max_open_positions,
                        auto_hedge_enabled = EXCLUDED.auto_hedge_enabled,
                        trading_halted = EXCLUDED.trading_halted,
                        updated_at = CURRENT_TIMESTAMP
                    RETURNING *
                    """,
                    account_id,
                    values["max_var_pct"],
                    values["gnn_sensitivity"],
                    values["daily_drawdown_limit_pct"],
                    values["max_order_notional"],
                    values["max_open_positions"],
                    values["auto_hedge_enabled"],
                    values.get("trading_halted", False),
                )
                if actor_id is not None:
                    now = time.time()
                    await _insert_audit(
                        conn,
                        {
                            "id": f"risk-{account_id}-{int(now * 1000)}",
                            "actor_id": actor_id,
                            "account_id": account_id,
                            "event_type": "RISK_SETTINGS_UPDATED",
                            "entity_type": "account",
                            "entity_id": account_id,
                            "payload": values,
                            "ip_address": None,
                            "created_at": now,
                        },
                    )
        return _risk_row(row)

    async def engage_kill_switch(self, account_id: str, actor_id: str) -> Dict[str, Any]:
        started = time.perf_counter()
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    """
                    UPDATE user_risk_settings
                    SET trading_halted = TRUE, updated_at = CURRENT_TIMESTAMP
                    WHERE account_id = $1 RETURNING *
                    """,
                    account_id,
                )
                if row is None:
                    raise KeyError(f"Risk settings for account {account_id} are missing.")

                open_rows = await conn.fetch(
                    """
                    SELECT id FROM orders
                    WHERE account_id = $1 AND status <> ALL($2::text[])
                    FOR UPDATE
                    """,
                    account_id,
                    list(_TERMINAL),
                )
                now = time.time()
                for open_row in open_rows:
                    await conn.execute(
                        "UPDATE orders SET status = 'CANCELLED', updated_at = CURRENT_TIMESTAMP WHERE id = $1",
                        open_row["id"],
                    )
                    await _insert_audit(
                        conn,
                        {
                            "id": f"ks-cancel-{open_row['id']}",
                            "actor_id": actor_id,
                            "account_id": account_id,
                            "event_type": "ORDER_STATE",
                            "entity_type": "order",
                            "entity_id": open_row["id"],
                            "payload": {"status": "CANCELLED", "reason": "KILL_SWITCH"},
                            "ip_address": None,
                            "created_at": now,
                        },
                    )

                elapsed_ms = (time.perf_counter() - started) * 1000.0
                await _insert_audit(
                    conn,
                    {
                        "id": f"ks-{account_id}-{int(now * 1000)}",
                        "actor_id": actor_id,
                        "account_id": account_id,
                        "event_type": "KILL_SWITCH",
                        "entity_type": "account",
                        "entity_id": account_id,
                        "payload": {
                            "cancelled": len(open_rows),
                            "elapsed_ms": elapsed_ms,
                        },
                        "ip_address": None,
                        "created_at": now,
                    },
                )
        return {
            "trading_halted": True,
            "cancelled_orders": len(open_rows),
            "elapsed_ms": elapsed_ms,
        }

    async def ensure_risk(self, account_id: str) -> Dict[str, Any]:
        defaults = default_risk(account_id)
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO user_risk_settings (
                    account_id, max_var_pct, gnn_sensitivity, daily_drawdown_limit_pct,
                    max_order_notional, max_open_positions, auto_hedge_enabled, trading_halted
                ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
                ON CONFLICT (account_id) DO NOTHING
                RETURNING *
                """,
                account_id,
                defaults["max_var_pct"],
                defaults["gnn_sensitivity"],
                defaults["daily_drawdown_limit_pct"],
                defaults["max_order_notional"],
                defaults["max_open_positions"],
                defaults["auto_hedge_enabled"],
                defaults["trading_halted"],
            )
            if row is None:
                row = await conn.fetchrow(
                    "SELECT * FROM user_risk_settings WHERE account_id = $1", account_id
                )
        return _risk_row(row)

    # ------------------------------------------------------------ research lab
    async def list_lab_positions(self, account_id: str) -> List[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT symbol, exchange, product_type, qty, avg_price, realized_pnl
                FROM account_positions
                WHERE account_id = $1 AND product_type IN ('LAB_LONG', 'LAB_SHORT')
                ORDER BY symbol ASC
                """,
                account_id,
            )
        positions: List[Dict[str, Any]] = []
        for row in rows:
            side = "LONG" if row["product_type"] == "LAB_LONG" else "SHORT"
            positions.append(
                {
                    "id": f"{row['symbol']}-{side}",
                    "symbol": row["symbol"],
                    "exchange": row["exchange"],
                    "side": side,
                    "quantity": abs(float(row["qty"])),
                    "entry_price": float(row["avg_price"]),
                    "realized_pnl": float(row["realized_pnl"]),
                    "added_at": None,
                }
            )
        return positions

    async def upsert_lab_position(
        self,
        account_id: str,
        *,
        symbol: str,
        side: str,
        quantity: float,
        entry_price: float,
        exchange: str = "NSE",
    ) -> Dict[str, Any]:
        clean = symbol.strip().upper().replace("-EQ", "")
        product_type = "LAB_LONG" if side == "LONG" else "LAB_SHORT"
        signed_qty = abs(quantity) if side == "LONG" else -abs(quantity)
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                existing = await conn.fetchrow(
                    """
                    SELECT qty, avg_price FROM account_positions
                    WHERE account_id = $1 AND symbol = $2 AND exchange = $3 AND product_type = $4
                    FOR UPDATE
                    """,
                    account_id,
                    clean,
                    exchange,
                    product_type,
                )
                if existing is not None and float(existing["qty"]) != 0:
                    old_qty = abs(float(existing["qty"]))
                    new_qty = old_qty + abs(quantity)
                    avg = (old_qty * float(existing["avg_price"]) + abs(quantity) * entry_price) / new_qty
                else:
                    new_qty = abs(quantity)
                    avg = entry_price
                signed = new_qty if side == "LONG" else -new_qty
                await conn.execute(
                    """
                    INSERT INTO account_positions (
                        account_id, symbol, exchange, product_type, qty, avg_price, realized_pnl
                    ) VALUES ($1,$2,$3,$4,$5,$6,0)
                    ON CONFLICT (account_id, symbol, exchange, product_type) DO UPDATE SET
                        qty = EXCLUDED.qty,
                        avg_price = EXCLUDED.avg_price
                    """,
                    account_id,
                    clean,
                    exchange,
                    product_type,
                    signed,
                    avg,
                )
        return {
            "id": f"{clean}-{side}",
            "symbol": clean,
            "exchange": exchange,
            "side": side,
            "quantity": round(new_qty, 6),
            "entry_price": round(avg, 6),
            "added_at": None,
        }

    async def delete_lab_position(
        self, account_id: str, symbol: str, side: Optional[str] = None
    ) -> int:
        clean = symbol.strip().upper().replace("-EQ", "")
        product_types = ["LAB_LONG", "LAB_SHORT"]
        if side == "LONG":
            product_types = ["LAB_LONG"]
        elif side == "SHORT":
            product_types = ["LAB_SHORT"]
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                """
                DELETE FROM account_positions
                WHERE account_id = $1 AND symbol = $2 AND product_type = ANY($3::text[])
                """,
                account_id,
                clean,
                product_types,
            )
        try:
            return int(result.split()[-1])
        except (AttributeError, IndexError, ValueError):
            return 0

    async def clear_lab_positions(self, account_id: str) -> int:
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                """
                DELETE FROM account_positions
                WHERE account_id = $1 AND product_type IN ('LAB_LONG', 'LAB_SHORT')
                """,
                account_id,
            )
        try:
            return int(result.split()[-1])
        except (AttributeError, IndexError, ValueError):
            return 0
