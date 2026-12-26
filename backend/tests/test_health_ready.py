"""Readiness probe tests: 200 when Postgres+Redis are healthy, 503 when degraded."""

from __future__ import annotations

import os
import sys

from fastapi.testclient import TestClient

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
BACKEND_DIR = os.path.join(ROOT_DIR, "backend")
for p in (ROOT_DIR, BACKEND_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

import app.main as main_mod
from app.config import settings


class _HealthyPool:
    async def fetchval(self, query: str) -> int:
        assert query == "SELECT 1"
        return 1


class _HealthyRedis:
    async def ping(self) -> bool:
        return True


class _FailingPool:
    async def fetchval(self, _query: str) -> int:
        raise ConnectionError("db down")


class _FailingRedis:
    async def ping(self) -> bool:
        raise ConnectionError("redis down")


def test_health_ready_returns_200_when_dependencies_healthy(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_REQUIRED", False)

    async def _pg():
        return _HealthyPool()

    async def _redis():
        return _HealthyRedis()

    monkeypatch.setattr(main_mod, "get_pg_pool", _pg)
    monkeypatch.setattr(main_mod, "get_redis_client", _redis)

    client = TestClient(main_mod.app)
    res = client.get("/health/ready")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "HEALTHY"
    assert body["postgres_connected"] is True
    assert body["redis_connected"] is True


def test_health_ready_returns_503_when_postgres_or_redis_unavailable(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_REQUIRED", False)
    client = TestClient(main_mod.app)

    async def _pg_none():
        return None

    async def _pg_fail():
        return _FailingPool()

    async def _pg_ok():
        return _HealthyPool()

    async def _redis_none():
        return None

    async def _redis_fail():
        return _FailingRedis()

    async def _redis_ok():
        return _HealthyRedis()

    # 1. Both missing
    monkeypatch.setattr(main_mod, "get_pg_pool", _pg_none)
    monkeypatch.setattr(main_mod, "get_redis_client", _redis_none)
    res = client.get("/health/ready")
    assert res.status_code == 503
    assert res.json()["status"] == "DEGRADED"
    assert res.json()["postgres_connected"] is False
    assert res.json()["redis_connected"] is False

    # Dashboard /health still returns 200 with DEGRADED body
    dash = client.get("/health")
    assert dash.status_code == 200
    assert dash.json()["status"] == "DEGRADED"

    # 2. Postgres ok, Redis failing
    monkeypatch.setattr(main_mod, "get_pg_pool", _pg_ok)
    monkeypatch.setattr(main_mod, "get_redis_client", _redis_fail)
    res_redis = client.get("/health/ready")
    assert res_redis.status_code == 503
    assert res_redis.json()["postgres_connected"] is True
    assert res_redis.json()["redis_connected"] is False

    # 3. Postgres failing, Redis ok
    monkeypatch.setattr(main_mod, "get_pg_pool", _pg_fail)
    monkeypatch.setattr(main_mod, "get_redis_client", _redis_ok)
    res_pg = client.get("/health/ready")
    assert res_pg.status_code == 503
    assert res_pg.json()["postgres_connected"] is False
    assert res_pg.json()["redis_connected"] is True

    # Liveness always remains 200
    assert client.get("/health/live").status_code == 200
