"""Account risk settings, kill switch, and audit export.

When PostgreSQL is connected it is the source of truth (multi-worker safe).
Redis carries the kill-switch latch and the sliding-window OPS counter so every
API worker sees the same halt state immediately.
"""

from __future__ import annotations

import csv
import io
import json
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.database import get_pg_pool
from app.routers.auth import current_principal, require_trader
from app.services import kill_switch as risk_state
from app.services.ledger import get_ledger
from app.services.oms import OrderService
from app.services.pg_mirror import mirror_audit_tail, mirror_risk
from app.services.pg_oms_store import PgOmsStore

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


async def _audit_events(account_id: str) -> List[Dict[str, Any]]:
    pool = await get_pg_pool()
    if pool is None:
        return [event for event in get_ledger().audit if event["account_id"] == account_id]

    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, actor_id, account_id, event_type, entity_type, entity_id,
                   payload_json, ip_address, created_at
            FROM audit_events
            WHERE account_id = $1
            ORDER BY created_at ASC
            """,
            account_id,
        )
    events: List[Dict[str, Any]] = []
    for row in rows:
        raw = row["payload_json"]
        if isinstance(raw, str):
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = {}
        else:
            payload = raw or {}
        events.append(
            {
                "id": row["id"],
                "actor_id": row["actor_id"],
                "account_id": row["account_id"],
                "event_type": row["event_type"],
                "entity_type": row["entity_type"],
                "entity_id": row["entity_id"],
                "payload": payload,
                "ip_address": row["ip_address"],
                "created_at": row["created_at"].timestamp() if row["created_at"] else None,
            }
        )
    return events


@router.get("/risk/settings")
async def get_risk_settings(principal=Depends(current_principal)) -> Dict[str, Any]:
    _, account = principal
    pool = await get_pg_pool()
    if pool is not None:
        risk = await PgOmsStore(pool).ensure_risk(account["id"])
        risk["trading_halted"] = await risk_state.is_halted(
            account["id"], fallback=bool(risk.get("trading_halted"))
        )
        get_ledger().risk[account["id"]] = dict(risk)
        return _public_risk(risk)

    risk = get_ledger().risk.get(account["id"])
    if risk is None:
        raise HTTPException(status_code=404, detail="Risk settings not found.")
    return _public_risk(risk)


@router.put("/risk/settings")
async def put_risk_settings(body: RiskSettingsIn, principal=Depends(require_trader)) -> Dict[str, Any]:
    user, account = principal
    if body.gnn_sensitivity not in ("CONSERVATIVE", "BALANCED", "AGGRESSIVE"):
        raise HTTPException(status_code=422, detail="Unknown GNN sensitivity.")
    account_id = account["id"]

    pool = await get_pg_pool()
    if pool is not None:
        store = PgOmsStore(pool)
        values = body.model_dump()
        existing = await store.get_risk(account_id)
        values["trading_halted"] = await risk_state.is_halted(
            account_id,
            fallback=bool(existing["trading_halted"]) if existing else False,
        )
        risk = await store.update_risk(account_id, values, actor_id=user["id"])
        get_ledger().risk[account_id] = dict(risk)
        return _public_risk(risk)

    ledger = get_ledger()
    before = len(ledger.audit)
    risk = ledger.risk[account_id]
    risk.update(body.model_dump())
    ledger.append_audit(
        "RISK_SETTINGS_UPDATED",
        "account",
        account_id,
        account_id,
        user["id"],
        body.model_dump(),
    )
    await mirror_risk(account_id, risk)
    await mirror_audit_tail(ledger, before)
    return _public_risk(risk)


@router.post("/risk/kill-switch")
async def kill_switch(principal=Depends(require_trader)) -> Dict[str, Any]:
    user, account = principal
    account_id = account["id"]
    ledger = get_ledger()

    pool = await get_pg_pool()
    if pool is not None:
        result = await PgOmsStore(pool).engage_kill_switch(account_id, user["id"])
        await risk_state.set_halted(account_id, True)
        ledger.risk.setdefault(account_id, {})["trading_halted"] = True
        return result

    before = len(ledger.audit)
    result = OrderService(ledger).engage_kill_switch(account_id, user["id"])
    await mirror_risk(account_id, ledger.risk[account_id])
    await mirror_audit_tail(ledger, before)
    await risk_state.set_halted(account_id, True)
    return result


@router.get("/audit/export")
async def export_audit(fmt: str = "json", principal=Depends(require_trader)):
    _, account = principal
    events = await _audit_events(account["id"])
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
