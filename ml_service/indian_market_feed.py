"""
QuantCopilot AI - Indian Market Live Feed & Broker Adapter Service (Phase 2: P2-01)

Replaces synthetic random-walk generation and speculative struct formats with:
  1. Official NSE holiday & session gating (backend.app.services.nse_calendar)
  2. Real Zerodha Kite Connect & DhanHQ v2 binary WebSocket packet decoders
  3. Non-production SimulatedReplayFeed strictly gated behind FEED_MODE=SIMULATOR
  4. Unified Redis Pub/Sub ('market:ticks:nse'), hash ('nse:latest_prices'), and per-symbol live keys
"""

import asyncio
import json
import logging
import os
import sys
from typing import Any, Dict, Optional
import redis.asyncio as aioredis

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
BACKEND_DIR = os.path.join(ROOT_DIR, "backend")
for p in (ROOT_DIR, BACKEND_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from ml_service.broker_adapters import DhanBinaryDecoder, KiteBinaryDecoder, SimulatedReplayFeed

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("indian_market_feed")

REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
REDIS_TICK_CHANNEL = "market:ticks:nse"
REDIS_PRICE_HASH = "nse:latest_prices"


class LowLatencyNSEFeedEngine:
    def __init__(self, redis_url: str = REDIS_URL, broker_protocol: str = "kite") -> None:
        self.redis_url = redis_url
        self.redis: Optional[aioredis.Redis] = None
        self.running = False
        self.broker_protocol = broker_protocol.lower().strip()
        self.kite_decoder = KiteBinaryDecoder()
        self.dhan_decoder = DhanBinaryDecoder()

    async def connect_redis(self) -> bool:
        try:
            self.redis = aioredis.from_url(self.redis_url, decode_responses=True)
            await self.redis.ping()
            logger.info("Successfully connected to Redis pub/sub bus.")
            return True
        except Exception as exc:
            logger.warning(f"Redis unavailable ({exc}); running standalone.")
            self.redis = None
            return False

    def unpack_binary_packet(self, binary_packet: bytes) -> Dict[str, Any]:
        """Decodes binary frame via configured Kite/Dhan adapter cleanly."""
        if self.broker_protocol == "dhan":
            ticks = self.dhan_decoder.decode_frame(binary_packet)
        else:
            ticks = self.kite_decoder.decode_frame(binary_packet)
        if ticks:
            return ticks[0]
        return json.loads(binary_packet.decode("utf-8"))

    async def publish_tick(self, tick_data: Dict[str, Any]) -> None:
        if not self.redis:
            return
        try:
            clean_sym = str(tick_data.get("symbol", "")).replace("-EQ", "").strip().upper()
            if clean_sym:
                tick_data["symbol"] = clean_sym
            tick_json = json.dumps(tick_data)
            await self.redis.publish(REDIS_TICK_CHANNEL, tick_json)
            if clean_sym:
                await self.redis.hset(REDIS_PRICE_HASH, clean_sym, tick_json)
                await self.redis.setex(f"market:live:{clean_sym}", 60, tick_json)
        except Exception as exc:
            logger.error(f"Error publishing tick to Redis: {exc}")

    async def run_replay_loop(self, interval_secs: float = 0.5) -> None:
        """
        Replays real cached historical market bars strictly when FEED_MODE=SIMULATOR in non-prod
        and NSE market is open (unless REPLAY_IGNORE_HOURS=true for offline testing).
        """
        if os.environ.get("FEED_MODE", "LIVE").upper() != "SIMULATOR":
            raise RuntimeError("Replay loop requires FEED_MODE=SIMULATOR.")

        replayer = SimulatedReplayFeed()
        ignore_hours = os.environ.get("REPLAY_IGNORE_HOURS", "false").lower() == "true"

        try:
            from app.services.nse_calendar import nse_calendar
        except Exception:
            nse_calendar = None

        self.running = True
        logger.info("Started Historical Bar Replay Feed (non-production SIMULATOR mode).")
        while self.running:
            if not ignore_hours and nse_calendar is not None:
                sess = nse_calendar.get_session_status()
                if not sess.get("is_market_open"):
                    await asyncio.sleep(2.0)
                    continue

            for tick in replayer.next_ticks():
                await self.publish_tick(tick)
            await asyncio.sleep(interval_secs)

    async def connect_live_broker_feed(self, ws_url: str, auth_token: str, tokens: list) -> None:
        """Connects to authentic Zerodha Kite / DhanHQ WebSocket and fans out binary frames to Redis."""
        import websockets

        self.running = True
        await self.connect_redis()
        headers = {"Authorization": f"Bearer {auth_token}"}

        logger.info(f"Connecting to live broker WebSocket ({self.broker_protocol}): {ws_url}")
        async with websockets.connect(ws_url, extra_headers=headers) as ws:
            await ws.send(json.dumps({"a": "subscribe", "v": tokens}))
            while self.running:
                msg = await ws.recv()
                if isinstance(msg, bytes):
                    frames = (
                        self.dhan_decoder.decode_frame(msg)
                        if self.broker_protocol == "dhan"
                        else self.kite_decoder.decode_frame(msg)
                    )
                    for tick in frames:
                        await self.publish_tick(tick)
                else:
                    logger.debug(f"Broker WS text message: {msg}")


async def main() -> None:
    engine = LowLatencyNSEFeedEngine()
    await engine.connect_redis()
    feed_mode = os.environ.get("FEED_MODE", "SIMULATOR").upper()
    if feed_mode == "SIMULATOR" and os.environ.get("ENVIRONMENT", "development").lower() != "production":
        await engine.run_replay_loop()
    else:
        logger.info("Live feed service standing by (configure broker credentials to attach live WebSocket).")


if __name__ == "__main__":
    asyncio.run(main())
