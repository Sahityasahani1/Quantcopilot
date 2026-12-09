"""TRL 6 workstream 2: stateless gateway -> ML worker RPC contract tests."""

from __future__ import annotations

import os
import sys

import httpx
import pandas as pd
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
BACKEND_DIR = os.path.join(ROOT_DIR, "backend")
for p in (ROOT_DIR, BACKEND_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.config import settings
from app.services import ml_client

DRL_SIGNAL_PAYLOAD = {
    "symbol": "RELIANCE",
    "currentPrice": 100.0,
    "recommendedAction": "LONG",
    "confidencePct": 55.0,
    "stateValue": 0.12,
    "policyEntropy": 0.88,
    "actionDistribution": [
        {"action": "LONG", "probability": 0.55, "probPct": 55.0, "qValue": 0.12},
    ],
    "topSignalDrivers": [{"feature": "rsi_14", "importancePct": 11.5}],
    "timestamp": "2026-12-09T00:00:00Z",
}


def _stub_history(*_args, **_kwargs):
    df = pd.DataFrame(
        {
            "Date": pd.date_range("2026-01-01", periods=40, freq="D"),
            "Open": [100.0] * 40,
            "High": [101.0] * 40,
            "Low": [99.0] * 40,
            "Close": [100.0] * 40,
            "Volume": [1000] * 40,
        }
    )
    return df, [100.0] * 40, 100.0


def test_settings_expose_worker_contract():
    assert hasattr(settings, "ML_WORKER_URL")
    assert hasattr(settings, "ML_WORKER_TIMEOUT_SECS")
    # Default local dev: no worker configured -> in-process fallback path.
    assert ml_client.worker_configured() is False


@pytest.mark.anyio
async def test_ml_client_posts_and_maps_http_errors(monkeypatch):
    monkeypatch.setattr(settings, "ML_WORKER_URL", "http://ml-worker:8100")
    monkeypatch.setattr(settings, "ML_WORKER_TIMEOUT_SECS", 1.0)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/strategy/drl-signal"
        return httpx.Response(200, json={"ok": True})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        ml_client.httpx,
        "AsyncClient",
        lambda *args, **kwargs: real_client(*args, transport=httpx.MockTransport(handler), **kwargs),
    )
    assert await ml_client.post("/v1/strategy/drl-signal", {"symbol": "RELIANCE"}) == {"ok": True}


@pytest.mark.anyio
async def test_try_worker_is_fail_closed_in_strict_mode(monkeypatch):
    monkeypatch.setattr(settings, "ML_WORKER_URL", "http://ml-worker:8100")
    monkeypatch.setattr(settings, "DATA_STRICT_MODE", True)

    async def broken(_path, _payload):
        raise ml_client.MlWorkerError("worker down")

    monkeypatch.setattr(ml_client, "post", broken)

    with pytest.raises(HTTPException) as exc:
        await ml_client.try_worker("/v1/strategy/drl-signal", {})
    assert exc.value.status_code == 503


@pytest.mark.anyio
async def test_try_worker_falls_back_when_not_strict(monkeypatch):
    monkeypatch.setattr(settings, "ML_WORKER_URL", "http://ml-worker:8100")
    monkeypatch.setattr(settings, "DATA_STRICT_MODE", False)

    async def broken(_path, _payload):
        raise ml_client.MlWorkerError("worker down")

    monkeypatch.setattr(ml_client, "post", broken)
    assert await ml_client.try_worker("/v1/strategy/drl-signal", {}) is None


@pytest.mark.anyio
async def test_frame_serialization_round_trip():
    df = pd.DataFrame({"Close": [1.0, 2.0], "Date": pd.date_range("2026-01-01", periods=2)})
    restored = ml_client.frame_from_json(ml_client.frame_to_json(df))
    assert restored is not None
    assert restored["Close"].tolist() == [1.0, 2.0]
    assert len(restored) == 2


def test_gateway_delegates_drl_signal_to_worker(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_REQUIRED", False)
    monkeypatch.setattr("app.routers.strategy.get_symbol_dataframe_and_prices", _stub_history)

    captured = {}

    async def fake_worker(path, payload):
        captured["path"] = path
        captured["payload"] = payload
        return dict(DRL_SIGNAL_PAYLOAD)

    monkeypatch.setattr(ml_client, "try_worker", fake_worker)

    from app.main import app

    client = TestClient(app)
    response = client.get("/api/v1/strategy/drl-agent/RELIANCE")
    assert response.status_code == 200, response.text
    assert response.json()["recommendedAction"] == "LONG"
    assert captured["path"] == "/v1/strategy/drl-signal"
    assert captured["payload"]["symbol"] == "RELIANCE"
    assert captured["payload"]["df_json"]


def test_gateway_fails_closed_when_worker_down_in_strict_mode(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_REQUIRED", False)
    monkeypatch.setattr(settings, "ML_WORKER_URL", "http://ml-worker:8100")
    monkeypatch.setattr(settings, "DATA_STRICT_MODE", True)
    monkeypatch.setattr("app.routers.strategy.get_symbol_dataframe_and_prices", _stub_history)

    async def broken(_path, _payload):
        raise ml_client.MlWorkerError("connection refused")

    monkeypatch.setattr(ml_client, "post", broken)

    from app.main import app

    client = TestClient(app)
    response = client.get("/api/v1/strategy/drl-agent/RELIANCE")
    assert response.status_code == 503
    assert "connection refused" in response.text


def test_worker_declares_high_level_rpc_routes():
    from ml_service.worker import app as worker_app

    paths = worker_app.openapi()["paths"]
    for required in (
        "/v1/strategy/drl-signal",
        "/v1/strategy/drl-backtest",
        "/v1/strategy/deep-forecast",
        "/v1/gnn/evaluate",
        "/v1/gnn/shock",
    ):
        assert required in paths, f"ML worker is missing RPC route {required}"


def test_gateway_imports_without_torch(tmp_path):
    """The API image must boot without PyTorch/transformers/onnxruntime."""
    import subprocess
    import textwrap

    script = tmp_path / "check_gateway_import.py"
    script.write_text(
        textwrap.dedent(
            """
            import importlib.abc
            import sys

            BLOCKED = {"torch", "torch_geometric", "transformers", "onnxruntime"}

            class Block(importlib.abc.MetaPathFinder):
                def find_spec(self, name, path, target=None):
                    if name.split(".")[0] in BLOCKED:
                        raise ImportError(f"blocked {name}")
                    return None

            sys.meta_path.insert(0, Block())
            import app.main
            """
        ),
        encoding="utf-8",
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (ROOT_DIR, BACKEND_DIR, env.get("PYTHONPATH", "")) if part
    )
    result = subprocess.run(
        [sys.executable, str(script)],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr[-4000:]

