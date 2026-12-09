"""HTTP bridge from the stateless API gateway to the PyTorch/ONNX ML worker.

The gateway pod deliberately does **not** install PyTorch. When
``ML_WORKER_URL`` is configured every model call is forwarded over HTTP. When
it is unset (single-process local dev) the routers fall back to an in-process
engine if that engine happens to be importable.

Failure policy:
* ``DATA_STRICT_MODE=true``  -> a worker error becomes ``HTTP 503`` (fail closed).
* ``DATA_STRICT_MODE=false`` -> the caller gets ``None`` and may try the
  in-process engine, preserving local development ergonomics.
"""

from __future__ import annotations

import io
import logging
from typing import Any, Dict, Optional

import httpx
from fastapi import HTTPException

from app.config import settings

logger = logging.getLogger(__name__)


class MlWorkerError(RuntimeError):
    """Raised when the ML worker is configured but cannot serve a request."""


def worker_configured() -> bool:
    return bool((settings.ML_WORKER_URL or "").strip())


def _base_url() -> str:
    return (settings.ML_WORKER_URL or "").rstrip("/")


async def post(path: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """POST a JSON payload to the ML worker and return its JSON response."""
    if not worker_configured():
        raise MlWorkerError("ML_WORKER_URL is not configured.")
    url = f"{_base_url()}{path}"
    try:
        async with httpx.AsyncClient(timeout=settings.ML_WORKER_TIMEOUT_SECS) as client:
            response = await client.post(url, json=payload)
    except httpx.HTTPError as exc:  # connect/read/timeout errors
        raise MlWorkerError(f"ML worker request to {path} failed: {exc}") from exc

    if response.status_code >= 400:
        detail: Any
        try:
            body = response.json()
            detail = body.get("detail", body) if isinstance(body, dict) else body
        except ValueError:
            detail = response.text[:500]
        raise MlWorkerError(f"ML worker {path} returned {response.status_code}: {detail}")

    try:
        return response.json()
    except ValueError as exc:
        raise MlWorkerError(f"ML worker {path} returned non-JSON output.") from exc


async def try_worker(path: str, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Forward to the worker when configured.

    Returns ``None`` when the worker is not configured or (in non-strict mode)
    when it fails, so the caller can use its in-process fallback. In strict mode
    any worker failure is surfaced as ``HTTP 503``.
    """
    if not worker_configured():
        return None
    try:
        return await post(path, payload)
    except MlWorkerError as exc:
        if settings.DATA_STRICT_MODE:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        logger.warning("ML worker fallback enabled: %s", exc)
        return None


def frame_to_json(df: Any) -> Optional[str]:
    """Serialize a pandas DataFrame for the worker without losing dtypes/index."""
    if df is None:
        return None
    try:
        return df.to_json(orient="split", date_format="iso")
    except Exception:  # pragma: no cover - defensive for exotic dtypes
        return None


def frame_from_json(payload: Optional[str]) -> Any:
    """Rebuild a DataFrame from :func:`frame_to_json` output."""
    if not payload:
        return None
    import pandas as pd

    try:
        return pd.read_json(io.StringIO(payload), orient="split")
    except Exception:  # pragma: no cover - defensive
        return None
