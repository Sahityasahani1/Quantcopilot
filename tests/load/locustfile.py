"""Locust load test simulating 200 concurrent users against QuantCopilot API (Phase 4 P4-04)."""

from __future__ import annotations

import uuid
from locust import HttpUser, between, task


class QuantCopilotUser(HttpUser):
    wait_time = between(0.2, 1.0)

    def on_start(self) -> None:
        email = f"load_{uuid.uuid4().hex[:8]}@example.com"
        res = self.client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": "password123", "role": "TRADER"},
            name="/api/v1/auth/register",
        )
        if res.status_code == 200:
            tok = res.json().get("access_token", "")
            self.headers = {"Authorization": f"Bearer {tok}"}
        else:
            self.headers = {}

    @task(5)
    def health(self) -> None:
        self.client.get("/health", name="/health")

    @task(4)
    def portfolio_summary(self) -> None:
        self.client.get("/api/v1/portfolio/summary", headers=self.headers, name="/api/v1/portfolio/summary")

    @task(3)
    def fno_expiries(self) -> None:
        self.client.get("/api/v1/fno/expiries/NIFTY%2050", headers=self.headers, name="/api/v1/fno/expiries")

    @task(2)
    def fno_chain(self) -> None:
        self.client.get("/api/v1/fno/chain/NIFTY%2050", headers=self.headers, name="/api/v1/fno/chain")

    @task(1)
    def list_orders(self) -> None:
        self.client.get("/api/v1/orders", headers=self.headers, name="/api/v1/orders")
