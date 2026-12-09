"""Structured JSON logging and Prometheus exposition middleware (Phase 4 P4-06)."""

from __future__ import annotations

import contextvars
import json
import logging
import time
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

_REQUEST_ID_CTX: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="")


class JsonLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: Dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        req_id = _REQUEST_ID_CTX.get("")
        if req_id:
            payload["request_id"] = req_id
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_structured_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    for handler in root.handlers:
        handler.setFormatter(JsonLogFormatter())
    if not root.handlers:
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(JsonLogFormatter())
        root.addHandler(stream_handler)


class MetricsRegistry:
    def __init__(self) -> None:
        self.http_requests: Dict[tuple[str, str, int], int] = defaultdict(int)
        self.http_5xx: int = 0
        self.latency_ms_sum: float = 0.0
        self.latency_count: int = 0
        self.drift_psi_max: float = 0.0
        self.latest_rank_ic: float = 0.0
        self.latest_cqr80_cov: float = 0.80

    def observe_request(self, method: str, path: str, status_code: int, duration_ms: float) -> None:
        self.http_requests[(method, path, int(status_code))] += 1
        if int(status_code) >= 500:
            self.http_5xx += 1
        self.latency_ms_sum += float(duration_ms)
        self.latency_count += 1

    def render_prometheus(self) -> str:
        from app.routers import websocket as ws_router
        from app.services.ledger import get_ledger

        lines = [
            "# HELP quantcopilot_http_requests_total Total HTTP requests processed by method, path, status.",
            "# TYPE quantcopilot_http_requests_total counter",
        ]
        for (method, path, status_code), val in sorted(self.http_requests.items()):
            lines.append(
                f'quantcopilot_http_requests_total{{method="{method}",path="{path}",status="{status_code}"}} {val}'
            )

        lines.extend(
            [
                "# HELP quantcopilot_http_errors_5xx_total Total HTTP 5xx server responses.",
                "# TYPE quantcopilot_http_errors_5xx_total counter",
                f"quantcopilot_http_errors_5xx_total {self.http_5xx}",
                "# HELP quantcopilot_http_duration_ms_sum Cumulative HTTP request duration in ms.",
                "# TYPE quantcopilot_http_duration_ms_sum counter",
                f"quantcopilot_http_duration_ms_sum {self.latency_ms_sum:.3f}",
                "# HELP quantcopilot_http_duration_ms_count Number of timed HTTP requests.",
                "# TYPE quantcopilot_http_duration_ms_count counter",
                f"quantcopilot_http_duration_ms_count {self.latency_count}",
                "# HELP quantcopilot_ws_clients_active Active live-feed WebSocket subscribers.",
                "# TYPE quantcopilot_ws_clients_active gauge",
                f"quantcopilot_ws_clients_active {len(ws_router.manager.active_connections)}",
            ]
        )

        # Feed staleness gauge (seconds)
        staleness_ms = 0
        for tick in ws_router.manager.live_state.values():
            staleness_ms = max(staleness_ms, int(tick.get("data_staleness_ms") or 0))
        lines.extend(
            [
                "# HELP quantcopilot_feed_staleness_seconds Maximum cached tick staleness in seconds.",
                "# TYPE quantcopilot_feed_staleness_seconds gauge",
                f"quantcopilot_feed_staleness_seconds {staleness_ms / 1000.0:.3f}",
            ]
        )

        # OMS status counts
        status_counts: Dict[str, int] = defaultdict(int)
        for order in get_ledger().orders.values():
            status_counts[str(order.get("status", "UNKNOWN"))] += 1
        lines.extend(
            [
                "# HELP quantcopilot_oms_orders_total Total tracked orders by lifecycle status.",
                "# TYPE quantcopilot_oms_orders_total gauge",
            ]
        )
        for st, cnt in sorted(status_counts.items()):
            lines.append(f'quantcopilot_oms_orders_total{{status="{st}"}} {cnt}')

        lines.extend(
            [
                "# HELP quantcopilot_model_rank_ic Latest recorded OOS Spearman Rank IC.",
                "# TYPE quantcopilot_model_rank_ic gauge",
                f"quantcopilot_model_rank_ic {self.latest_rank_ic:.6f}",
                "# HELP quantcopilot_cqr80_coverage Latest recorded 80% Conformal coverage.",
                "# TYPE quantcopilot_cqr80_coverage gauge",
                f"quantcopilot_cqr80_coverage {self.latest_cqr80_cov:.6f}",
                "# HELP quantcopilot_feature_psi_max Maximum feature PSI from latest drift check.",
                "# TYPE quantcopilot_feature_psi_max gauge",
                f"quantcopilot_feature_psi_max {self.drift_psi_max:.6f}",
            ]
        )
        return "\n".join(lines) + "\n"


METRICS = MetricsRegistry()


class MetricsMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        req_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        token = _REQUEST_ID_CTX.set(req_id)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        finally:
            _REQUEST_ID_CTX.reset(token)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        METRICS.observe_request(request.method, request.url.path, response.status_code, elapsed_ms)
        response.headers["X-Request-ID"] = req_id
        return response
