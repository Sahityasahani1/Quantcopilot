"""Locust load profile for the API gateway (TRL 6 workstream 5).

Example:
    locust -f tests/load/locustfile.py --headless \
        -H http://127.0.0.1:8000 -u 200 -r 20 -t 3m \
        --csv=backups/locust_trl6

Set ``LOAD_TEST_EMAIL`` / ``LOAD_TEST_PASSWORD`` to reuse one provisioned
account. Without them each simulated user registers a throwaway account, which
also exercises the scrypt registration path.
"""

from __future__ import annotations

import os
import uuid

from locust import HttpUser, between, task

SHARED_EMAIL = os.getenv("LOAD_TEST_EMAIL", "").strip()
SHARED_PASSWORD = os.getenv("LOAD_TEST_PASSWORD", "password123")


class QuantCopilotUser(HttpUser):
    wait_time = between(0.2, 1.0)

    def on_start(self) -> None:
        self.headers = {}
        if SHARED_EMAIL:
            if self._authenticate(SHARED_EMAIL, SHARED_PASSWORD):
                return
        email = f"load_{uuid.uuid4().hex[:8]}@example.com"
        self._authenticate(email, "password123", register=True)

    def _authenticate(self, email: str, password: str, register: bool = False) -> bool:
        if not register:
            res = self.client.post(
                "/api/v1/auth/login",
                json={"email": email, "password": password},
                name="/api/v1/auth/login",
            )
            if res.status_code == 200:
                self.headers = {"Authorization": f"Bearer {res.json().get('access_token', '')}"}
                return True
        res = self.client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": password, "role": "TRADER"},
            name="/api/v1/auth/register",
        )
        if res.status_code == 200:
            self.headers = {"Authorization": f"Bearer {res.json().get('access_token', '')}"}
            return True
        return False

    @task(6)
    def health(self) -> None:
        self.client.get("/health", name="/health")

    @task(4)
    def portfolio_summary(self) -> None:
        self.client.get(
            "/api/v1/portfolio/summary", headers=self.headers, name="/api/v1/portfolio/summary"
        )

    @task(3)
    def risk_settings(self) -> None:
        self.client.get(
            "/api/v1/risk/settings", headers=self.headers, name="/api/v1/risk/settings"
        )

    @task(3)
    def fno_expiries(self) -> None:
        self.client.get(
            "/api/v1/fno/expiries/NIFTY%2050",
            headers=self.headers,
            name="/api/v1/fno/expiries",
        )

    @task(2)
    def fno_chain(self) -> None:
        self.client.get(
            "/api/v1/fno/chain/NIFTY%2050", headers=self.headers, name="/api/v1/fno/chain"
        )

    @task(2)
    def lab_positions(self) -> None:
        self.client.get(
            "/api/v1/portfolio/lab-positions",
            headers=self.headers,
            name="/api/v1/portfolio/lab-positions",
        )

    @task(1)
    def list_orders(self) -> None:
        self.client.get("/api/v1/orders", headers=self.headers, name="/api/v1/orders")

    @task(1)
    def place_order(self) -> None:
        self.client.post(
            "/api/v1/orders",
            headers=self.headers,
            json={
                "client_order_id": f"load-{uuid.uuid4().hex}",
                "symbol": "RELIANCE",
                "exchange": "NSE",
                "segment": "EQ",
                "product_type": "INTRADAY",
                "side": "BUY",
                "order_type": "MARKET",
                "qty": 1,
                "ltp": 100.0,
            },
            name="/api/v1/orders [POST]",
        )

    @task(1)
    def audit_export(self) -> None:
        self.client.get(
            "/api/v1/audit/export?fmt=csv",
            headers=self.headers,
            name="/api/v1/audit/export",
        )
