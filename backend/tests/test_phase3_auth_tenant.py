"""Phase 3 auth, RBAC and multi-tenant isolation exit-gate tests."""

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

from app.auth.security import (
    AuthError,
    decrypt_secret,
    decode_token,
    encrypt_secret,
    hash_password,
    issue_access_token,
    verify_password,
)
from app.config import settings
from app.services.ledger import reset_ledger

PASSWORD = "password123"


def _order_body(client_order_id: str = "tenant-order-0001"):
    return {
        "client_order_id": client_order_id,
        "symbol": "TCS",
        "exchange": "NSE",
        "segment": "EQ",
        "product_type": "INTRADAY",
        "side": "BUY",
        "order_type": "MARKET",
        "qty": 5.0,
        "ltp": 3500.0,
        "amo": True,
    }


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_REQUIRED", True)
    # Deterministic session so the tests do not depend on the NSE wall clock.
    monkeypatch.setattr("app.services.oms.resolve_session_open", lambda: True)
    reset_ledger()
    return TestClient(app=_app())


def _app():
    from app.main import app

    return app


def _register(client: TestClient, email: str, role: str = "TRADER"):
    response = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": PASSWORD, "role": role},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _headers(session):
    return {"Authorization": f"Bearer {session['access_token']}"}


# --------------------------------------------------------------------------- security primitives
def test_password_hashing_and_broker_secret_encryption_round_trip():
    stored = hash_password(PASSWORD)
    assert stored != PASSWORD and verify_password(PASSWORD, stored)
    assert not verify_password("wrong-password", stored)

    blob = encrypt_secret("kite-api-secret")
    assert "kite-api-secret" not in blob
    assert decrypt_secret(blob) == "kite-api-secret"

    token = issue_access_token("user-1", "acct-1", "TRADER")
    claims = decode_token(token, expected_type="access")
    assert claims["sub"] == "user-1" and claims["account_id"] == "acct-1"
    with pytest.raises(AuthError):
        decode_token(token, expected_type="refresh")


# --------------------------------------------------------------------------- authentication
def test_unauthenticated_routes_return_401(client):
    assert client.get("/api/v1/orders").status_code == 401
    assert client.get("/api/v1/risk/settings").status_code == 401
    assert client.post("/api/v1/orders", json=_order_body()).status_code == 401
    assert client.post("/api/v1/risk/kill-switch").status_code == 401


def test_register_login_and_refresh_rotation(client):
    session = _register(client, "alice@example.com")
    assert session["access_token"] and session["refresh_token"]
    assert session["user"]["role"] == "TRADER"

    login = client.post("/api/v1/auth/login", json={"email": "alice@example.com", "password": PASSWORD})
    assert login.status_code == 200
    assert decode_token(login.json()["access_token"])["sub"] == session["user"]["id"]

    rotated = client.post("/api/v1/auth/refresh", json={"refresh_token": session["refresh_token"]})
    assert rotated.status_code == 200
    assert rotated.json()["access_token"] != session["access_token"]

    replay = client.post("/api/v1/auth/refresh", json={"refresh_token": session["refresh_token"]})
    assert replay.status_code == 401


def test_invalid_and_wrong_password_login_rejected(client):
    _register(client, "bob@example.com")
    assert client.post("/api/v1/auth/login", json={"email": "bob@example.com", "password": "nope-nope"}).status_code == 401
    assert client.post("/api/v1/auth/login", json={"email": "missing@example.com", "password": PASSWORD}).status_code == 401


# --------------------------------------------------------------------------- RBAC
def test_viewer_role_cannot_submit_orders(client):
    viewer = _register(client, "viewer@example.com", role="VIEWER")
    response = client.post("/api/v1/orders", json=_order_body("viewer-order-0001"), headers=_headers(viewer))
    assert response.status_code == 403


# --------------------------------------------------------------------------- multi-tenant isolation
def test_tenant_cannot_read_another_tenants_order_or_risk(client):
    alice = _register(client, "tenant-a@example.com")
    bob = _register(client, "tenant-b@example.com")
    alice_h, bob_h = _headers(alice), _headers(bob)

    placed = client.post("/api/v1/orders", json=_order_body("bob-order-0001"), headers=bob_h)
    assert placed.status_code == 200, placed.text
    bob_order = placed.json()

    # Alice cannot see Bob's order, and her blotter is empty.
    assert client.get(f"/api/v1/orders/{bob_order['id']}", headers=alice_h).status_code == 404
    assert client.get("/api/v1/orders", headers=alice_h).json()["orders"] == []

    # Risk settings are scoped to the authenticated account.
    alice_risk = client.get("/api/v1/risk/settings", headers=alice_h).json()
    bob_risk = client.get("/api/v1/risk/settings", headers=bob_h).json()
    assert alice_risk["account_id"] == alice["account"]["id"]
    assert alice_risk["account_id"] != bob_risk["account_id"]

    update = {
        "max_var_pct": 1.5,
        "gnn_sensitivity": "CONSERVATIVE",
        "daily_drawdown_limit_pct": 2.0,
        "max_order_notional": 250000.0,
        "max_open_positions": 5,
        "auto_hedge_enabled": False,
    }
    assert client.put("/api/v1/risk/settings", json=update, headers=alice_h).status_code == 200
    bob_after = client.get("/api/v1/risk/settings", headers=bob_h).json()
    assert bob_after["max_order_notional"] == pytest.approx(5_000_000.0)
    assert bob_after["max_var_pct"] == pytest.approx(2.5)


def test_kill_switch_is_account_scoped(client):
    alice = _register(client, "ks-a@example.com")
    bob = _register(client, "ks-b@example.com")
    alice_h, bob_h = _headers(alice), _headers(bob)

    assert client.post("/api/v1/risk/kill-switch", headers=alice_h).status_code == 200
    assert client.get("/api/v1/risk/settings", headers=alice_h).json()["trading_halted"] is True
    assert client.get("/api/v1/risk/settings", headers=bob_h).json()["trading_halted"] is False

    placed = client.post("/api/v1/orders", json=_order_body("alice-after-kill"), headers=alice_h)
    assert placed.status_code == 200
    assert placed.json()["status"] == "RISK_REJECTED"
    assert placed.json()["rejection_rule"] == "KILL_SWITCH"


def test_audit_export_is_account_scoped(client):
    alice = _register(client, "audit-a@example.com")
    bob = _register(client, "audit-b@example.com")
    client.post("/api/v1/orders", json=_order_body("audit-bob-order"), headers=_headers(bob))

    events = client.get("/api/v1/audit/export", headers=_headers(alice)).json()["events"]
    alice_account = alice["account"]["id"]
    assert events and all(event["account_id"] == alice_account for event in events)
    csv_body = client.get("/api/v1/audit/export?fmt=csv", headers=_headers(alice))
    assert csv_body.status_code == 200 and "event_type" in csv_body.text
