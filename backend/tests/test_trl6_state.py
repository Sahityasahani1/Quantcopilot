"""TRL 6 workstream 3: cross-worker risk state, PG OMS persistence, lab book."""

from __future__ import annotations

import os
import sys
import uuid

import pytest
from fastapi.testclient import TestClient

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
BACKEND_DIR = os.path.join(ROOT_DIR, "backend")
for p in (ROOT_DIR, BACKEND_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.config import settings
from app.database import get_pg_pool
from app.services import kill_switch


class FakePipeline:
    def __init__(self, store: "FakeRedis") -> None:
        self.store = store
        self.ops = []

    def zremrangebyscore(self, key, minimum, maximum):
        self.ops.append(("zrem", key, minimum, maximum))

    def zadd(self, key, mapping):
        self.ops.append(("zadd", key, mapping))

    def zcard(self, key):
        self.ops.append(("zcard", key))

    def expire(self, key, seconds):
        self.ops.append(("expire", key, seconds))

    async def execute(self):
        results = []
        for op in self.ops:
            if op[0] == "zrem":
                _, key, minimum, maximum = op
                bucket = self.store.zsets.setdefault(key, {})
                for member, score in list(bucket.items()):
                    if minimum <= score <= maximum:
                        bucket.pop(member, None)
                results.append(0)
            elif op[0] == "zadd":
                _, key, mapping = op
                self.store.zsets.setdefault(key, {}).update(mapping)
                results.append(len(mapping))
            elif op[0] == "zcard":
                _, key = op
                results.append(len(self.store.zsets.get(key, {})))
            elif op[0] == "expire":
                results.append(True)
        return results


class FakeRedis:
    def __init__(self) -> None:
        self.values = {}
        self.zsets = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value):
        self.values[key] = value

    async def delete(self, key):
        self.values.pop(key, None)

    def pipeline(self, transaction: bool = True):
        return FakePipeline(self)


@pytest.mark.anyio
async def test_redis_kill_switch_latch_and_ops_window(monkeypatch):
    fake = FakeRedis()

    async def get_fake():
        return fake

    monkeypatch.setattr(kill_switch, "get_redis_client", get_fake)
    account_id = "acct-test"

    assert await kill_switch.is_halted(account_id) is False
    await kill_switch.set_halted(account_id, True)
    assert await kill_switch.is_halted(account_id) is True
    await kill_switch.clear_halted(account_id)
    assert await kill_switch.is_halted(account_id, fallback=True) is True

    allowed = [await kill_switch.consume_ops(account_id) for _ in range(11)]
    assert allowed[:10] == [True] * 10
    assert allowed[10] is False


def test_lab_positions_round_trip_without_postgres(monkeypatch):
    from app.main import app
    from app.services.ledger import reset_ledger

    monkeypatch.setattr(settings, "AUTH_REQUIRED", False)
    reset_ledger()
    app.dependency_overrides[get_pg_pool] = lambda: None
    try:
        client = TestClient(app)
        created = client.post(
            "/api/v1/portfolio/lab-positions",
            json={
                "symbol": "RELIANCE",
                "side": "LONG",
                "quantity": 50,
                "entry_price": 1180.0,
                "exchange": "NSE",
            },
        )
        assert created.status_code == 200, created.text
        assert created.json()["position"]["symbol"] == "RELIANCE"

        merged = client.post(
            "/api/v1/portfolio/lab-positions",
            json={
                "symbol": "RELIANCE",
                "side": "LONG",
                "quantity": 50,
                "entry_price": 1220.0,
                "exchange": "NSE",
            },
        )
        assert merged.status_code == 200, merged.text
        assert merged.json()["position"]["quantity"] == 100
        assert merged.json()["position"]["entry_price"] == pytest.approx(1200.0)

        listed = client.get("/api/v1/portfolio/lab-positions")
        assert listed.status_code == 200
        assert len(listed.json()["positions"]) == 1

        deleted = client.delete("/api/v1/portfolio/lab-positions/RELIANCE?side=LONG")
        assert deleted.status_code == 200
        assert deleted.json()["removed"] == 1
        assert client.get("/api/v1/portfolio/lab-positions").json()["positions"] == []
    finally:
        app.dependency_overrides.pop(get_pg_pool, None)


PG_DSN = os.getenv("TRL6_TEST_DATABASE_URL")


@pytest.mark.skipif(
    not PG_DSN,
    reason="Set TRL6_TEST_DATABASE_URL to a disposable PostgreSQL database to run the persistence drill.",
)
@pytest.mark.anyio
async def test_postgres_oms_survives_worker_restart(monkeypatch):
    """A second worker (fresh ledger) must see the first worker's committed order."""
    import asyncpg

    from app.services.ledger import register_user, reset_ledger
    from app.services.pg_mirror import hydrate_ledger, mirror_registration
    from app.services.pg_oms_store import PgOmsStore

    assert PG_DSN is not None
    pool = await asyncpg.create_pool(dsn=PG_DSN, min_size=1, max_size=4)
    # The auth mirror and hydrator read the process-wide pool, so point it at
    # the disposable database for the duration of the drill.
    from app.database import db_state

    previous_pool = db_state.pg_pool
    db_state.pg_pool = pool
    try:
        from app.db_init import initialize_database_schema

        async with pool.acquire() as conn:
            await initialize_database_schema(conn)

        monkeypatch.setattr(settings, "AUTH_REQUIRED", False)
        reset_ledger()
        from app.services.ledger import get_ledger

        ledger = get_ledger()
        email = f"trl6-{uuid.uuid4().hex[:10]}@example.com"
        created = register_user(ledger, email, "trl6-password", role="TRADER")
        await mirror_registration(
            created["user"], created["account"], ledger.risk[created["account"]["id"]]
        )
        account_id = created["account"]["id"]
        store = PgOmsStore(pool)

        payload = {
            "client_order_id": f"trl6-{uuid.uuid4().hex[:16]}",
            "symbol": "RELIANCE",
            "exchange": "NSE",
            "segment": "EQ",
            "product_type": "INTRADAY",
            "side": "BUY",
            "order_type": "MARKET",
            "qty": 10,
            "limit_price": None,
            "ltp": 100.0,
            "spread_pct": 0.0,
            "l1_depth_empty": False,
            "stop_loss_price": None,
            "target_price": None,
            "amo": False,
            "lot_size": 1,
            "algo_id": None,
            "strategy_version": None,
            "signal_id": None,
        }
        first = await store.place_order(
            account_id, payload, actor_id=created["user"]["id"], session_open=True
        )
        assert first["status"] == "FILLED"
        second = await store.place_order(
            account_id, payload, actor_id=created["user"]["id"], session_open=True
        )
        assert second["id"] == first["id"], "client_order_id must be idempotent across workers"
        assert len(await store.list_orders(account_id)) == 1

        # Simulate a second API worker booting with an empty in-memory ledger.
        reset_ledger()
        await hydrate_ledger()
        revived = get_ledger().orders[first["id"]]
        assert revived["account_id"] == account_id
        assert revived["status"] == "FILLED"

        killed = await store.engage_kill_switch(account_id, created["user"]["id"])
        assert killed["trading_halted"] is True
        risk = await store.get_risk(account_id)
        assert risk is not None and risk["trading_halted"] is True

        lab = await store.upsert_lab_position(
            account_id, symbol="TCS", side="SHORT", quantity=5, entry_price=2100.0
        )
        assert lab["side"] == "SHORT"
        rows = await store.list_lab_positions(account_id)
        assert any(row["symbol"] == "TCS" and row["quantity"] == 5 for row in rows)
        await store.clear_lab_positions(account_id)
        assert await store.list_lab_positions(account_id) == []
    finally:
        db_state.pg_pool = previous_pool
        await pool.close()
