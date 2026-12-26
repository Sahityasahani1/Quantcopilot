"""Phase 3 hardening & Phase 4 observability, MIS square-off, drift, and OpenAPI contract tests."""

from __future__ import annotations

import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
from fastapi.testclient import TestClient

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
BACKEND_DIR = os.path.join(ROOT_DIR, "backend")
for p in (ROOT_DIR, BACKEND_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.config import settings
from app.main import app
from app.services.ledger import register_user, reset_ledger
from app.services.mis_squareoff import run_mis_squareoff, should_squareoff_mis
from app.services.oms import OrderService
from ml_service.drift_monitor import compute_psi, evaluate_drift_snapshot
from ml_service.shadow_retrain import evaluate_shadow_promotion


def test_broker_credentials_and_ws_ticket_security(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_REQUIRED", True)
    reset_ledger()
    client = TestClient(app)

    reg = client.post(
        "/api/v1/auth/register",
        json={"email": "ops-sec@example.com", "password": "password123", "role": "TRADER"},
    )
    assert reg.status_code == 200
    headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

    secret_key = "kite_super_secret_val_999"
    put_res = client.put(
        "/api/v1/auth/broker-credentials",
        json={
            "broker": "ZERODHA_KITE",
            "api_key": "kite_key_123",
            "api_secret": secret_key,
            "access_token": "tok_abc",
        },
        headers=headers,
    )
    assert put_res.status_code == 200
    assert put_res.json()["configured"] is True
    assert put_res.json()["broker"] == "ZERODHA_KITE"
    assert secret_key not in put_res.text

    get_res = client.get("/api/v1/auth/broker-credentials", headers=headers)
    assert get_res.status_code == 200
    assert get_res.json()["configured"] is True
    assert secret_key not in get_res.text

    ticket_res = client.post("/api/v1/auth/ws-ticket", headers=headers)
    assert ticket_res.status_code == 200
    assert ticket_res.json()["expires_in"] == 60
    assert len(ticket_res.json()["ticket"]) > 20


def test_health_probes_and_prometheus_metrics(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_REQUIRED", False)
    client = TestClient(app)

    assert client.get("/health/live").status_code == 200
    assert client.get("/health").status_code == 200
    assert client.get("/health/ready").status_code in (200, 503)

    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    body = metrics.text
    assert "quantcopilot_http_requests_total" in body
    assert "quantcopilot_oms_orders_total" in body
    assert "quantcopilot_feed_staleness_seconds" in body


def test_mis_intraday_auto_squareoff():
    ist = ZoneInfo("Asia/Kolkata")
    trading_early = datetime(2026, 12, 8, 10, 0, tzinfo=ist)
    trading_cutoff = datetime(2026, 12, 8, 15, 16, tzinfo=ist)
    assert should_squareoff_mis(trading_early) is False
    assert should_squareoff_mis(trading_cutoff) is True

    ledger = reset_ledger()
    created = register_user(ledger, "mis-test@example.com", "password123", role="TRADER")
    account = created["account"]
    svc = OrderService(ledger)
    svc.place_order(
        account,
        {
            "client_order_id": "mis-open-001",
            "symbol": "RELIANCE",
            "exchange": "NSE",
            "segment": "EQ",
            "product_type": "INTRADAY",
            "side": "BUY",
            "order_type": "MARKET",
            "qty": 5.0,
            "ltp": 1400.0,
        },
        actor_id=created["user"]["id"],
        session_open=True,
    )
    assert ledger.position_qty(account["id"], "RELIANCE", "INTRADAY") == 5.0

    closed = run_mis_squareoff(ledger, now_ist=trading_cutoff)
    assert len(closed) == 1
    assert closed[0]["status"] == "FILLED"
    assert closed[0]["side"] == "SELL"
    assert ledger.position_qty(account["id"], "RELIANCE", "INTRADAY") == 0.0


def test_psi_drift_monitor_and_shadow_promotion(tmp_path):
    rng = np.random.RandomState(0)
    base = rng.normal(0.0, 1.0, size=1000)
    same = rng.normal(0.0, 1.0, size=1000)
    shifted = rng.normal(2.5, 1.0, size=1000)

    assert compute_psi(base, same) < 0.08
    assert compute_psi(base, shifted) > 0.50

    out_drift = tmp_path / "drift_status.json"
    status = evaluate_drift_snapshot(out_path=str(out_drift))
    assert "healthy" in status
    assert out_drift.exists()

    report_file = os.path.join(ROOT_DIR, "ml_service", "checkpoints", "phase1_oos_report.json")
    if os.path.exists(report_file):
        verdict = evaluate_shadow_promotion(
            baseline_report_path=report_file,
            candidate_report_path=report_file,
            out_path=str(tmp_path / "shadow.json"),
        )
        assert verdict["gates_passed"] is True
        assert verdict["promote"] is True


def test_openapi_schema_contract_parity():
    schema = app.openapi()
    paths = schema["paths"]
    for required_path in (
        "/health",
        "/health/live",
        "/health/ready",
        "/metrics",
        "/api/v1/auth/register",
        "/api/v1/auth/login",
        "/api/v1/auth/ws-ticket",
        "/api/v1/auth/broker-credentials",
        "/api/v1/orders",
        "/api/v1/risk/settings",
        "/api/v1/risk/kill-switch",
        "/api/v1/audit/export",
        "/api/v1/portfolio/summary",
        "/api/v1/fno/expiries/{symbol}",
    ):
        assert required_path in paths, f"Missing OpenAPI route: {required_path}"
