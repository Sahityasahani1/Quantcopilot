"""Phase 3 UI-facing API contract tests.

The Order Blotter and Workstation Settings UI depend on these exact fields and
status codes. Locking them here prevents a backend refactor from silently
breaking the Phase 3 UI persistence smoke check.
"""

from __future__ import annotations

import os
import sys

import pytest
from fastapi.testclient import TestClient

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
BACKEND_DIR = os.path.join(ROOT_DIR, "backend")
for p in (ROOT_DIR, BACKEND_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.config import settings
from app.services.ledger import reset_ledger

PASSWORD = "password123"


def _app():
    from app.main import app

    return app


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_REQUIRED", True)
    monkeypatch.setattr("app.services.oms.resolve_session_open", lambda: True)
    reset_ledger()
    return TestClient(app=_app())


def _session(client: TestClient) -> dict:
    response = client.post(
        "/api/v1/auth/register",
        json={"email": "ui-contract@example.com", "password": PASSWORD, "role": "TRADER"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _headers(session: dict) -> dict:
    return {"Authorization": f"Bearer {session['access_token']}"}


def _order_body(client_order_id: str = "ui-contract-order-0001") -> dict:
    return {
        "client_order_id": client_order_id,
        "symbol": "RELIANCE",
        "exchange": "NSE",
        "segment": "EQ",
        "product_type": "INTRADAY",
        "side": "BUY",
        "order_type": "MARKET",
        "qty": 10.0,
        "ltp": 1000.0,
        "algo_id": "web_order_modal",
        "strategy_version": "manual",
    }


def test_order_blotter_contract_fields(client):
    session = _session(client)
    headers = _headers(session)

    placed = client.post("/api/v1/orders", json=_order_body(), headers=headers)
    assert placed.status_code == 200, placed.text
    order = placed.json()

    # Fields consumed by frontend/components/trading/OrdersBlotter.tsx.
    for field in (
        "id",
        "client_order_id",
        "symbol",
        "side",
        "product_type",
        "qty",
        "filled_qty",
        "status",
        "rejection_rule",
        "rejection_reason",
        "broker_order_id",
        "created_at",
        "updated_at",
        "ltp",
    ):
        assert field in order, f"missing blotter field: {field}"

    assert order["status"] == "FILLED"
    assert order["filled_qty"] == pytest.approx(10.0)
    assert isinstance(order["created_at"], (int, float)) and order["created_at"] > 0

    listed = client.get("/api/v1/orders", headers=headers)
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()["orders"]] == [order["id"]]


def test_risk_settings_round_trip_and_kill_switch_gate(client):
    session = _session(client)
    headers = _headers(session)

    current = client.get("/api/v1/risk/settings", headers=headers)
    assert current.status_code == 200
    initial = current.json()
    for field in (
        "account_id",
        "max_var_pct",
        "gnn_sensitivity",
        "daily_drawdown_limit_pct",
        "max_order_notional",
        "max_open_positions",
        "auto_hedge_enabled",
        "trading_halted",
    ):
        assert field in initial, f"missing risk field: {field}"

    updated_body = {
        "max_var_pct": 3.0,
        "gnn_sensitivity": "CONSERVATIVE",
        "daily_drawdown_limit_pct": 4.0,
        "max_order_notional": 2_500_000.0,
        "max_open_positions": 12,
        "auto_hedge_enabled": False,
    }
    updated = client.put("/api/v1/risk/settings", json=updated_body, headers=headers)
    assert updated.status_code == 200, updated.text
    assert updated.json()["max_var_pct"] == pytest.approx(3.0)
    assert updated.json()["gnn_sensitivity"] == "CONSERVATIVE"

    reread = client.get("/api/v1/risk/settings", headers=headers).json()
    assert reread["max_open_positions"] == 12
    assert reread["auto_hedge_enabled"] is False

    halted = client.post("/api/v1/risk/kill-switch", headers=headers)
    assert halted.status_code == 200, halted.text
    assert halted.json()["trading_halted"] is True

    blocked = client.post(
        "/api/v1/orders",
        json=_order_body("ui-contract-order-0002"),
        headers=headers,
    )
    assert blocked.status_code == 200
    assert blocked.json()["status"] == "RISK_REJECTED"
    assert blocked.json()["rejection_rule"] == "KILL_SWITCH"

    audit = client.get("/api/v1/audit/export?fmt=csv", headers=headers)
    assert audit.status_code == 200
    assert audit.headers["content-type"].startswith("text/csv")
    assert "RISK_SETTINGS_UPDATED" in audit.text
    assert "KILL_SWITCH" in audit.text
