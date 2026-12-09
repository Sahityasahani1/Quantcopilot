"""Order placement, blotter, and single-order lookup. All reads are account-scoped."""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.routers.auth import require_trader
from app.services.ledger import get_ledger
from app.services.oms import OrderService
from app.services.pg_mirror import mirror_audit_tail, mirror_order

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
    audit_before = len(ledger.audit)
    service = OrderService(ledger)
    try:
        order = service.place_order(
            account,
            body.model_dump(),
            actor_id=user["id"],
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
    rows = [_public_order(order) for order in get_ledger().orders.values() if order["account_id"] == account["id"]]
    rows.sort(key=lambda row: row["id"])
    return {"orders": rows}


@router.get("/{order_id}")
async def get_order(order_id: str, principal=Depends(require_trader)) -> Dict[str, Any]:
    _, account = principal
    order = get_ledger().orders.get(order_id)
    if order is None or order["account_id"] != account["id"]:
        raise HTTPException(status_code=404, detail="Order not found.")
    return _public_order(order)
