"""QuantCopilot ONNX ML Worker (Phase 4 P4-01).

Stateless HTTP inference service decoupled from the FastAPI gateway:
* ``/health/live`` and ``/health/ready`` expose liveness and checkpoint/ONNX readiness.
* ``/v1/models`` lists all PyTorch/LightGBM/ONNX artifacts with byte sizes and SHA-256 digests.
* ``/v1/infer`` executes real ``onnxruntime`` inference against ``temporal_forecaster.onnx``,
  ``drl_agent.onnx``, or ``causal_gat.onnx``, failing closed (HTTP 501) when the ONNX file
  has not been exported.
* ``/metrics`` exposes Prometheus text counters and inference latency histograms.
"""

from __future__ import annotations

import hashlib
import os
import time
from typing import Any, Dict, List, Optional

import numpy as np
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel

CHECKPOINTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "checkpoints"))

MODEL_FILES = (
    "ensemble_forecaster.pkl",
    "temporal_forecaster.pt",
    "temporal_forecaster.onnx",
    "causal_gat.pt",
    "causal_gat.onnx",
    "drl_agent.pt",
    "drl_agent.onnx",
    "meta_labeling.pkl",
    "finbert_int8.onnx",
)

ONNX_ARTIFACTS = {
    "forecaster": "temporal_forecaster.onnx",
    "drl": "drl_agent.onnx",
    "gat": "causal_gat.onnx",
}

app = FastAPI(title="QuantCopilot ML Worker", version="1.0.0")

_SESSIONS: Dict[str, Any] = {}
_METRICS: Dict[str, Any] = {
    "requests_total": {},
    "latency_ms_sum": 0.0,
    "latency_count": 0,
}


class InferRequest(BaseModel):
    model: str = "forecaster"
    symbol: Optional[str] = None
    inputs: Dict[str, Any] = {}


class FrameDrivenRequest(BaseModel):
    """Common payload for price/DataFrame driven model calls."""

    symbol: str
    prices: List[float]
    df_json: Optional[str] = None


class DRLSignalRequest(FrameDrivenRequest):
    current_position: float = 0.0
    current_price: Optional[float] = None


class DRLBacktestRequest(FrameDrivenRequest):
    initial_capital: float = 100000.0
    leverage: float = 1.0
    risk_profile: str = "balanced"
    commission_bps: float = 4.5
    slippage_bps: float = 5.0
    allow_short: bool = True


class DeepForecastRequest(FrameDrivenRequest):
    timeframe_secs: int = 300


class GnnEvaluateRequest(BaseModel):
    live_quotes: List[Dict[str, Any]] = []


class GnnShockRequest(BaseModel):
    symbol: str
    shock_percentage: float
    damping: float = 0.82


def _path(name: str) -> str:
    return os.path.join(CHECKPOINTS_DIR, name)


def _digest(path: str) -> str:
    sha = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()[:12]


def _get_session(model_key: str):
    if model_key not in ONNX_ARTIFACTS:
        raise HTTPException(status_code=422, detail=f"Unknown model key '{model_key}'. Choose one of {sorted(ONNX_ARTIFACTS)}.")
    onnx_path = _path(ONNX_ARTIFACTS[model_key])
    if not os.path.exists(onnx_path):
        raise HTTPException(
            status_code=501,
            detail=f"ONNX artifact not exported for '{model_key}'. Run `python -m ml_service.export_onnx` first.",
        )
    sess = _SESSIONS.get(onnx_path)
    if sess is None:
        import onnxruntime as ort

        # Small tabular/sequence models are faster under concurrent load with a
        # single intra-op thread; the default all-core pool thrashes when several
        # requests arrive together. Override for large models via env.
        options = ort.SessionOptions()
        options.intra_op_num_threads = int(os.getenv("ML_ONNX_INTRA_OP_THREADS", "1"))
        options.inter_op_num_threads = 1
        sess = ort.InferenceSession(
            onnx_path,
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )
        _SESSIONS[onnx_path] = sess
    return sess, onnx_path


@app.get("/health/live")
def live() -> dict:
    return {"status": "alive"}


@app.get("/health/ready")
def ready():
    missing = [name for name in MODEL_FILES if not os.path.exists(_path(name))]
    if missing:
        return JSONResponse(status_code=503, content={"status": "not_ready", "missing": missing})
    return {"status": "ready", "models": len(MODEL_FILES)}


@app.get("/v1/models")
def models() -> dict:
    rows = []
    for name in MODEL_FILES:
        path = _path(name)
        if os.path.exists(path):
            rows.append({"name": name, "bytes": os.path.getsize(path), "sha256_12": _digest(path)})
        else:
            rows.append({"name": name, "bytes": 0, "sha256_12": None, "missing": True})
    return {"checkpoints_dir": CHECKPOINTS_DIR, "models": rows}


@app.post("/v1/infer")
def infer(body: InferRequest) -> Dict[str, Any]:
    started = time.perf_counter()
    model_key = body.model.strip().lower()
    session, onnx_path = _get_session(model_key)

    expected_inputs = {inp.name: inp.shape for inp in session.get_inputs()}
    feed: Dict[str, np.ndarray] = {}
    for name, shape in expected_inputs.items():
        if name not in body.inputs:
            raise HTTPException(
                status_code=422,
                detail=f"Missing required ONNX input '{name}' with shape {shape} for model '{model_key}'.",
            )
        feed[name] = np.asarray(body.inputs[name], dtype=np.float32)

    out_names = [out.name for out in session.get_outputs()]
    try:
        raw_outputs = session.run(out_names, feed)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"ONNX inference shape/input error: {exc}") from exc

    latency_ms = (time.perf_counter() - started) * 1000.0
    _METRICS["requests_total"][model_key] = _METRICS["requests_total"].get(model_key, 0) + 1
    _METRICS["latency_ms_sum"] += latency_ms
    _METRICS["latency_count"] += 1

    return {
        "model": model_key,
        "symbol": body.symbol,
        "artifact": os.path.basename(onnx_path),
        "latency_ms": round(latency_ms, 3),
        "outputs": {name: arr.tolist() for name, arr in zip(out_names, raw_outputs)},
    }


def _frame_from_json(payload: Optional[str]):
    if not payload:
        return None
    import io

    import pandas as pd

    return pd.read_json(io.StringIO(payload), orient="split")


def _engine_errors(exc: Exception):
    raise HTTPException(status_code=503, detail=f"ML engine failed: {exc}") from exc


@app.post("/v1/strategy/drl-signal")
def drl_signal(body: DRLSignalRequest) -> Dict[str, Any]:
    from ml_service.drl_policy import drl_engine

    try:
        return drl_engine.evaluate_live_signal(
            body.symbol,
            body.prices,
            current_position=body.current_position,
            df=_frame_from_json(body.df_json),
            current_price=body.current_price,
        )
    except HTTPException:
        raise
    except Exception as exc:  # pragma: no cover - engine/runtime specific
        _engine_errors(exc)


@app.post("/v1/strategy/drl-backtest")
def drl_backtest(body: DRLBacktestRequest) -> Dict[str, Any]:
    from ml_service.drl_policy import drl_engine

    try:
        return drl_engine.simulate_backtest(
            symbol=body.symbol,
            prices=body.prices,
            df=_frame_from_json(body.df_json),
            initial_capital=body.initial_capital,
            leverage=body.leverage,
            risk_profile=body.risk_profile,
            commission_bps=body.commission_bps,
            slippage_bps=body.slippage_bps,
            allow_short=body.allow_short,
        )
    except HTTPException:
        raise
    except Exception as exc:  # pragma: no cover
        _engine_errors(exc)


@app.post("/v1/strategy/deep-forecast")
def deep_forecast(body: DeepForecastRequest) -> Dict[str, Any]:
    from ml_service.deep_forecaster import forecaster_engine

    try:
        return forecaster_engine.forecast(
            symbol=body.symbol,
            prices=body.prices,
            df=_frame_from_json(body.df_json),
            timeframe_secs=body.timeframe_secs,
        )
    except HTTPException:
        raise
    except Exception as exc:  # pragma: no cover
        _engine_errors(exc)


@app.post("/v1/gnn/evaluate")
def gnn_evaluate(body: GnnEvaluateRequest) -> Dict[str, Any]:
    from ml_service.gnn_engine import gnn_engine

    try:
        return gnn_engine.evaluate_live_market(body.live_quotes)
    except HTTPException:
        raise
    except Exception as exc:  # pragma: no cover
        _engine_errors(exc)


@app.post("/v1/gnn/shock")
def gnn_shock(body: GnnShockRequest) -> Dict[str, Any]:
    from ml_service.gnn_engine import gnn_engine

    try:
        return gnn_engine.simulate_shock(body.symbol, body.shock_percentage, body.damping)
    except HTTPException:
        raise
    except Exception as exc:  # pragma: no cover
        _engine_errors(exc)


@app.get("/metrics", response_class=PlainTextResponse)
def metrics() -> str:
    lines = [
        "# HELP ml_worker_infer_requests_total Total ONNX inference requests by model.",
        "# TYPE ml_worker_infer_requests_total counter",
    ]
    for model_key, count in sorted(_METRICS["requests_total"].items()):
        lines.append(f'ml_worker_infer_requests_total{{model="{model_key}"}} {count}')
    lines.extend(
        [
            "# HELP ml_worker_infer_latency_ms_sum Cumulative ONNX inference time in milliseconds.",
            "# TYPE ml_worker_infer_latency_ms_sum counter",
            f'ml_worker_infer_latency_ms_sum {_METRICS["latency_ms_sum"]:.3f}',
            "# HELP ml_worker_infer_latency_ms_count Number of completed ONNX inference calls.",
            "# TYPE ml_worker_infer_latency_ms_count counter",
            f'ml_worker_infer_latency_ms_count {_METRICS["latency_count"]}',
        ]
    )
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    import uvicorn

    # Binding all interfaces is intentional inside a container.
    uvicorn.run(app, host=os.getenv("ML_WORKER_HOST", "0.0.0.0"), port=int(os.getenv("ML_WORKER_PORT", "8100")))
