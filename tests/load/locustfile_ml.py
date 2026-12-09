"""Locust profile for the ONNX ML worker (TRL 6 ML latency SLA).

Example:
    locust -f tests/load/locustfile_ml.py --headless \
        -H http://127.0.0.1:8100 -u 100 -r 10 -t 2m \
        --csv=backups/locust_trl6_ml

An HTTP 501 is expected until ``temporal_forecaster.onnx`` has been exported;
export the model before treating this run as the latency gate.
"""

from __future__ import annotations

from locust import HttpUser, between, task

# temporal_forecaster.onnx expects float32 [batch, 60, 56]; one zero-filled
# lookback window is a stable latency probe that does not touch the database.
FORECAST_INPUT = [[[0.0] * 56 for _ in range(60)]]


class MlInferUser(HttpUser):
    wait_time = between(0.05, 0.2)

    @task(5)
    def live(self) -> None:
        self.client.get("/health/live", name="/health/live")

    @task(1)
    def infer(self) -> None:
        self.client.post(
            "/v1/infer",
            json={"model": "forecaster", "symbol": "RELIANCE", "inputs": {"x": FORECAST_INPUT}},
            name="/v1/infer",
        )
