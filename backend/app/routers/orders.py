"""Order placement, blotter, and single-order lookup. All reads are account-scoped.

PostgreSQL is the source of truth whenever it is connected (multi-worker safe).
The in-process ledger remains the fallback for tests and single-node dev.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.database import get_pg_pool
from app.routers.auth import require_trader
from app.services import kill_switch
from app.services.ledger import get_ledger
from app.services import oms as oms_service
from app.services.oms import OrderService
from app.services.pg_mirror import mirror_audit_tail, mirror_order
from app.services.pg_oms_store import PgOmsStore

router = APIRouter(prefix="/orders", tags=["Orders"])


class OrderIn(BaseModel):
    client_order_id: str = Field(min_length=8, max_length=64)
    symbol: str
    exchange: str = "NSE"
    segment: str = "EQ"
    product_type: str = "INTRADAY"
    side: str
    order_type: str = "MARKET"
    qty: float = Field(gt=0)
    limit_price: Optional[float] = None
    ltp: float = Field(gt=0)
    spread_pct: float = 0.0
    l1_depth_empty: bool = False
    stop_loss_price: Optional[float] = None
    target_price: Optional[float] = None
    amo: bool = False
    lot_size: int = 1
    algo_id: Optional[str] = None
    strategy_version: Optional[str] = None
    signal_id: Optional[str] = None


def _public_order(order: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": order["id"],
        "client_order_id": order["client_order_id"],
        "account_id": order["account_id"],
        "symbol": order["symbol"],
        "exchange": order["exchange"],
        "segment": order["segment"],
        "product_type": order["product_type"],
        "side": order["side"],
        "order_type": order["order_type"],
        "qty": order["qty"],
        "filled_qty": order["filled_qty"],
        "limit_price": order["limit_price"],
        "ltp": order["ltp"],
        "status": order["status"],
        "rejection_reason": order["rejection_reason"],
        "rejection_rule": order["rejection_rule"],
        "broker_order_id": order["broker_order_id"],
        "algo_id": order["algo_id"],
        "strategy_version": order["strategy_version"],
        "signal_id": order["signal_id"],
        "created_at": order.get("created_at"),
        "updated_at": order.get("updated_at"),
    }


@router.post("")
async def place_order(
    body: OrderIn,
    request: Request,
    principal=Depends(require_trader),
) -> Dict[str, Any]:
    user, account = principal
    ledger = get_ledger()
    payload = body.model_dump()
    session_open = oms_service.resolve_session_open()
    account_id = account["id"]

    # Cross-worker kill-switch latch. The fallback keeps single-worker dev honest.
    local_halted = bool(ledger.risk.get(account_id, {}).get("trading_halted", False))
    halted = await kill_switch.is_halted(account_id, fallback=local_halted)

    # Cross-worker 10 OPS sliding window.
    if not await kill_switch.consume_ops(account_id):
        raise HTTPException(status_code=429, detail="Order rate exceeds 10 orders per second.")

    pool = await get_pg_pool()
    if pool is not None:
        try:
            order = await PgOmsStore(pool).place_order(
                account_id,
                payload,
                actor_id=user["id"],
                session_open=session_open,
                ip_address=request.client.host if request.client else None,
                redis_halted=halted,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        # Keep the local ledger coherent for code paths that still read it.
        ledger.orders[order["id"]] = order
        if halted:
            ledger.risk.setdefault(account_id, {})["trading_halted"] = True
        return _public_order(order)

    audit_before = len(ledger.audit)
    if halted:
        ledger.risk.setdefault(account_id, {})["trading_halted"] = True
    service = OrderService(ledger)
    try:
        order = service.place_order(
            account,
            payload,
            actor_id=user["id"],
            session_open=session_open,
            ip_address=request.client.host if request.client else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await mirror_order(ledger, order)
    await mirror_audit_tail(ledger, audit_before)
    return _public_order(order)


@router.get("")
async def list_orders(principal=Depends(require_trader)) -> Dict[str, Any]:
    _, account = principal
    pool = await get_pg_pool()
    if pool is not None:
        orders = await PgOmsStore(pool).list_orders(account["id"])
        return {"orders": [_public_order(order) for order in orders]}

    rows = [
        _public_order(order)
        for order in get_ledger().orders.values()
        if order["account_id"] == account["id"]
    ]
    rows.sort(key=lambda row: row["id"])
    return {"orders": rows}


@router.get("/{order_id}")
async def get_order(order_id: str, principal=Depends(require_trader)) -> Dict[str, Any]:
    _, account = principal
    pool = await get_pg_pool()
    if pool is not None:
        order = await PgOmsStore(pool).get_order(account["id"], order_id)
        if order is None:
            raise HTTPException(status_code=404, detail="Order not found.")
        return _public_order(order)

    order = get_ledger().orders.get(order_id)
    if order is None or order["account_id"] != account["id"]:
        raise HTTPException(status_code=404, detail="Order not found.")
    return _public_order(order)
