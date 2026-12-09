"""Redis-backed risk state shared by every API worker.

PostgreSQL is the durable source of truth for risk limits. Redis is the
low-latency cross-worker gate for the two safety-critical flags:

* ``risk:halted:{account_id}`` - kill-switch latch.
* ``risk:ops:{account_id}``    - sliding-window order-rate counter.

Every helper degrades gracefully (returns the caller-supplied fallback / True)
when Redis is unavailable, so single-worker local development keeps working.
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Optional

from app.database import get_redis_client

logger = logging.getLogger(__name__)

OPS_LIMIT = 10
OPS_WINDOW_SECONDS = 1.0
OPS_MAX_WINDOW_SECS = 5


def _halted_key(account_id: str) -> str:
    return f"risk:halted:{account_id}"


def _ops_key(account_id: str) -> str:
    return f"risk:ops:{account_id}"


async def is_halted(account_id: str, fallback: bool = False) -> bool:
    client = await get_redis_client()
    if client is None:
        return fallback
    try:
        value = await client.get(_halted_key(account_id))
    except Exception:
        logger.exception("Redis kill-switch read failed for %s", account_id)
        return fallback
    if value is None:
        return fallback
    return str(value) == "1"


async def set_halted(account_id: str, halted: bool) -> None:
    client = await get_redis_client()
    if client is None:
        return
    try:
        await client.set(_halted_key(account_id), "1" if halted else "0")
    except Exception:
        logger.exception("Redis kill-switch write failed for %s", account_id)


async def clear_halted(account_id: str) -> None:
    """Remove the latch (used by tests and risk-admin re-enable flows)."""
    client = await get_redis_client()
    if client is None:
        return
    try:
        await client.delete(_halted_key(account_id))
    except Exception:
        logger.exception("Redis kill-switch clear failed for %s", account_id)


async def consume_ops(
    account_id: str,
    limit: int = OPS_LIMIT,
    window_seconds: float = OPS_WINDOW_SECONDS,
) -> bool:
    """Record an order attempt and return ``False`` when the account is over rate."""
    client = await get_redis_client()
    if client is None:
        return True
    now = time.time()
    key = _ops_key(account_id)
    try:
        pipe = client.pipeline(transaction=True)
        pipe.zremrangebyscore(key, 0, now - window_seconds)
        pipe.zadd(key, {f"{now:.6f}:{uuid.uuid4().hex[:8]}": now})
        pipe.zcard(key)
        pipe.expire(key, OPS_MAX_WINDOW_SECS)
        results = await pipe.execute()
        count = int(results[2])
        return count <= limit
    except Exception:
        logger.exception("Redis OPS window failed for %s", account_id)
        return True
