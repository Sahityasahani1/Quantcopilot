"""Health, model-registry, real ONNX inference, and fail-closed tests for the ML worker."""

from __future__ import annotations

import os
import sys

import numpy as np
from fastapi.testclient import TestClient

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from ml_service.worker import MODEL_FILES, _path, app

client = TestClient(app)


def test_liveness():
    response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json()["status"] == "alive"


def test_readiness_reflects_committed_checkpoints():
    missing = [name for name in MODEL_FILES if not os.path.exists(_path(name))]
    response = client.get("/health/ready")
    if missing:
        assert response.status_code == 503
        assert response.json()["missing"] == missing
    else:
        assert response.status_code == 200
        assert response.json()["models"] == len(MODEL_FILES)


def test_model_registry_lists_every_artifact():
    rows = client.get("/v1/models").json()["models"]
    assert [row["name"] for row in rows] == list(MODEL_FILES)
    for row in rows:
        assert row["bytes"] >= 0
        if not row.get("missing"):
            assert len(row["sha256_12"]) == 12


def test_inference_endpoint_fails_closed_when_onnx_missing(monkeypatch):
    monkeypatch.setattr("ml_service.worker.CHECKPOINTS_DIR", os.path.join(REPO_ROOT, "ml_service", "__nonexistent__"))
    response = client.post("/v1/infer", json={"model": "forecaster", "symbol": "RELIANCE", "inputs": {}})
    assert response.status_code == 501
    assert "ONNX" in response.json()["detail"]


def test_inference_endpoint_runs_real_onnx_when_exported():
    tf_onnx = _path("temporal_forecaster.onnx")
    if not os.path.exists(tf_onnx):
        return
    x = np.random.RandomState(7).normal(size=(1, 60, 56)).astype(np.float32).tolist()
    response = client.post("/v1/infer", json={"model": "forecaster", "symbol": "RELIANCE", "inputs": {"x": x}})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["artifact"] == "temporal_forecaster.onnx"
    assert len(body["outputs"]["quantiles"]) == 1
    assert len(body["outputs"]["quantiles"][0]) == 20

    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert "ml_worker_infer_requests_total" in metrics.text
