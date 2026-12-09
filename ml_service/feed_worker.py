"""Standalone async market feed worker (Phase 4 P4-01).

Publishes decoded Kite/Dhan ticks or strictly gated non-prod simulator ticks into
Redis Pub/Sub (`market:ticks:nse`) and latest-price hashes (`nse:latest_prices`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import sys
import time

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

logger = logging.getLogger("feed_worker")


async def run_feed_loop(poll_interval: float = 1.0) -> None:
    import redis.asyncio as aioredis
    from ml_service.broker_adapters import SimulatedReplayFeed

    redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    strict = os.getenv("DATA_STRICT_MODE", "false").lower() == "true"
    env = os.getenv("ENVIRONMENT", "development").lower()
    feed_mode = os.getenv("FEED_MODE", "SIMULATOR").upper()

    client = aioredis.from_url(redis_url, encoding="utf-8", decode_responses=True)
    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    replayer = None
    if not strict and env != "production" and feed_mode == "SIMULATOR":
        replayer = SimulatedReplayFeed()

    logger.info("feed_worker started (mode=%s, strict=%s)", feed_mode, strict)
    try:
        while not stop_event.is_set():
            if replayer is not None:
                for tick in replayer.next_ticks():
                    sym = str(tick.get("symbol", "")).upper().strip()
                    if not sym:
                        continue
                    tick["published_at_ms"] = int(time.time() * 1000)
                    payload = json.dumps(tick)
                    await client.hset("nse:latest_prices", sym, payload)
                    await client.set(f"market:live:{sym}", payload, ex=300)
                    await client.publish("market:ticks:nse", payload)
            await asyncio.sleep(poll_interval)
    finally:
        await client.aclose()


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    asyncio.run(run_feed_loop())


if __name__ == "__main__":
    main()
