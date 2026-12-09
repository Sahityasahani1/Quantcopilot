"""Account risk settings, kill switch, and audit export."""

from __future__ import annotations

import csv
import io
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.routers.auth import current_principal, require_trader
from app.services.ledger import get_ledger
from app.services.oms import OrderService
from app.services.pg_mirror import mirror_audit_tail, mirror_risk

router = APIRouter(tags=["Risk"])


class RiskSettingsIn(BaseModel):
    max_var_pct: float = Field(gt=0, le=20)
    gnn_sensitivity: str = "BALANCED"
    daily_drawdown_limit_pct: float = Field(gt=0, le=50)
    max_order_notional: float = Field(gt=0)
    max_open_positions: int = Field(ge=1, le=200)
    auto_hedge_enabled: bool = True


def _public_risk(risk: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "account_id": risk["account_id"],
        "max_var_pct": risk["max_var_pct"],
        "gnn_sensitivity": risk["gnn_sensitivity"],
        "daily_drawdown_limit_pct": risk["daily_drawdown_limit_pct"],
        "max_order_notional": risk["max_order_notional"],
        "max_open_positions": risk["max_open_positions"],
        "auto_hedge_enabled": risk["auto_hedge_enabled"],
        "trading_halted": risk["trading_halted"],
    }


@router.get("/risk/settings")
async def get_risk_settings(principal=Depends(current_principal)) -> Dict[str, Any]:
    _, account = principal
    risk = get_ledger().risk.get(account["id"])
    if risk is None:
        raise HTTPException(status_code=404, detail="Risk settings not found.")
    return _public_risk(risk)


@router.put("/risk/settings")
async def put_risk_settings(body: RiskSettingsIn, principal=Depends(require_trader)) -> Dict[str, Any]:
    user, account = principal
    if body.gnn_sensitivity not in ("CONSERVATIVE", "BALANCED", "AGGRESSIVE"):
        raise HTTPException(status_code=422, detail="Unknown GNN sensitivity.")
    ledger = get_ledger()
    before = len(ledger.audit)
    risk = ledger.risk[account["id"]]
    risk.update(body.model_dump())
    ledger.append_audit(
        "RISK_SETTINGS_UPDATED",
        "account",
        account["id"],
        account["id"],
        user["id"],
        body.model_dump(),
    )
    await mirror_risk(account["id"], risk)
    await mirror_audit_tail(ledger, before)
    return _public_risk(risk)


@router.post("/risk/kill-switch")
async def kill_switch(principal=Depends(require_trader)) -> Dict[str, Any]:
    user, account = principal
    ledger = get_ledger()
    before = len(ledger.audit)
    result = OrderService(ledger).engage_kill_switch(account["id"], user["id"])
    await mirror_risk(account["id"], ledger.risk[account["id"]])
    await mirror_audit_tail(ledger, before)
    return result


@router.get("/audit/export")
async def export_audit(fmt: str = "json", principal=Depends(require_trader)):
    _, account = principal
    events = [event for event in get_ledger().audit if event["account_id"] == account["id"]]
    if fmt == "csv":
        buffer = io.StringIO()
        writer = csv.DictWriter(
            buffer,
            fieldnames=["id", "created_at", "event_type", "entity_type", "entity_id", "actor_id"],
        )
        writer.writeheader()
        for event in events:
            writer.writerow({key: event.get(key) for key in writer.fieldnames})
        return Response(content=buffer.getvalue(), media_type="text/csv")
    return {"events": events}
