"""
QuantCopilot AI - Production WebSocket Feed Router (Phase 2: P2-01)

Consumes live broker/market ticks from Redis Pub/Sub channel `market:ticks:nse`
with 100ms per-symbol conflation windows and broadcasts authentic ticks to
subscribed FastAPI WebSocket clients.

Strict Zero-Synthetic Policy:
  - Eliminates hardcoded base prices and Gaussian random-walk synthesis completely.
  - When DATA_STRICT_MODE=true or ENVIRONMENT=production, refuses replay/simulated ticks.
  - Strictly non-production historical bar replay runs ONLY when FEED_MODE=SIMULATOR
    and ENVIRONMENT != 'production' and not DATA_STRICT_MODE, explicitly tagged `is_simulated=True`.
"""

import asyncio
import json
import logging
import os
import time
from typing import Any, Dict, List, Optional, Set

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.config import settings
from app.database import get_redis_client
from app.services.live_market_service import live_market_service

router: APIRouter = APIRouter(tags=["WebSockets"])
logger = logging.getLogger("websocket_feed")

REDIS_TICK_CHANNEL = "market:ticks:nse"
REDIS_PRICE_HASH = "nse:latest_prices"
CONFLATION_WINDOW_SECS = 0.10


class ConnectionManager:
    def __init__(self) -> None:
        self.active_connections: List[WebSocket] = []
        self.subscribed_symbols: Dict[WebSocket, Set[str]] = {}
        self.live_state: Dict[str, Dict[str, Any]] = {}
        self.broadcaster_task: Optional[asyncio.Task] = None
        self._stop_event: Optional[asyncio.Event] = None

        # Bootstrap state from cached quotes only when strict mode is disabled.
        if not settings.DATA_STRICT_MODE:
            try:
                self.update_from_live_service()
            except Exception as exc:  # pragma: no cover - defensive bootstrap
                logger.debug(f"Live market bootstrap unavailable: {exc}")

    async def start_redis_consumer(self) -> None:
        if self.broadcaster_task is None or self.broadcaster_task.done():
            self._stop_event = asyncio.Event()
            self.broadcaster_task = asyncio.create_task(self._redis_pubsub_loop())

    async def stop_redis_consumer(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        if self.broadcaster_task and not self.broadcaster_task.done():
            self.broadcaster_task.cancel()
            try:
                await self.broadcaster_task
            except asyncio.CancelledError:
                pass
        self.broadcaster_task = None

    async def _hydrate_from_redis(self) -> None:
        redis_client = await get_redis_client()
        if redis_client is None:
            return
        try:
            cached = await redis_client.hgetall(REDIS_PRICE_HASH)
            now_ms = int(time.time() * 1000)
            for sym, raw in cached.items():
                try:
                    tick = json.loads(raw)
                    clean_sym = str(tick.get("symbol", sym)).replace("-EQ", "").strip().upper()
                    tick.setdefault("is_simulated", False)
                    tick.setdefault("data_source", "redis_cache")
                    tick["data_staleness_ms"] = max(0, now_ms - int(tick.get("timestamp", now_ms)))
                    self.live_state[clean_sym] = tick
                except Exception:
                    continue
        except Exception as exc:
            logger.debug(f"Redis hash hydration unavailable: {exc}")

    def update_from_live_service(self) -> None:
        """Merge cached quotes from live market service into live state."""
        fresh_tickers = live_market_service.get_cached_tickers()
        for t in fresh_tickers:
            sym = t.symbol
            payload = t.model_dump()
            payload.setdefault("data_source", "disk_quote_cache")
            if payload.get("data_source") in (None, "", "yfinance", "yahoo"):
                payload["data_source"] = "disk_quote_cache"
            if sym in self.live_state:
                self.live_state[sym].update(payload)
            else:
                self.live_state[sym] = payload

    async def broadcast(self, message: Dict[str, Any]) -> None:
        payload = json.dumps(message, default=str)
        disconnected: List[WebSocket] = []
        for connection in list(self.active_connections):
            try:
                await connection.send_text(payload)
            except Exception:
                disconnected.append(connection)
        for conn in disconnected:
            self.disconnect(conn)

    async def sync_live_quotes_to_clients(self) -> None:
        self.update_from_live_service()
        if self.active_connections:
            snapshot = {
                "type": "INITIAL_SNAPSHOT",
                "tickers": list(self.live_state.values()),
                "is_simulated": any(bool(t.get("is_simulated")) for t in self.live_state.values()),
                "data_source": "live_market_service",
                "timestamp": time.time(),
            }
            await self.broadcast(snapshot)

    async def connect(self, websocket: WebSocket) -> bool:
        try:
            await websocket.accept()
        except Exception:
            return False

        self.active_connections.append(websocket)
        self.subscribed_symbols[websocket] = set()

        if not self.live_state:
            await self._hydrate_from_redis()
        self.update_from_live_service()

        await self.start_redis_consumer()

        snapshot = {
            "type": "INITIAL_SNAPSHOT",
            "tickers": [],
            "is_simulated": any(bool(t.get("is_simulated")) for t in self.live_state.values()),
            "data_source": "redis_live" if self.live_state else "unavailable",
            "timestamp": time.time(),
        }
        try:
            await websocket.send_text(json.dumps(snapshot, default=str))
        except Exception:
            pass
        return True

    def disconnect(self, websocket: WebSocket) -> None:
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
        self.subscribed_symbols.pop(websocket, None)

    def subscribe(self, websocket: WebSocket, symbol: str) -> None:
        if symbol.strip() == "*":
            if websocket in self.subscribed_symbols:
                self.subscribed_symbols[websocket] = {"*"}
            return
        clean = symbol.replace("-EQ", "").strip().upper()
        if websocket in self.subscribed_symbols:
            self.subscribed_symbols[websocket].add(clean)
            self.subscribed_symbols[websocket].add(symbol)

    def unsubscribe(self, websocket: WebSocket, symbol: str) -> None:
        clean = symbol.replace("-EQ", "").strip().upper()
        if websocket in self.subscribed_symbols:
            self.subscribed_symbols[websocket].discard(clean)
            self.subscribed_symbols[websocket].discard(symbol)

    def set_subscriptions(self, websocket: WebSocket, symbols: List[str]) -> None:
        if websocket not in self.subscribed_symbols:
            return
        normalized = {str(sym).strip() for sym in symbols if str(sym).strip()}
        if "*" in normalized:
            self.subscribed_symbols[websocket] = {"*"}
        else:
            self.subscribed_symbols[websocket] = normalized | {
                sym.replace("-EQ", "").strip().upper() for sym in normalized
            }

    async def _fanout_bar(self, bar: Dict[str, Any]) -> None:
        sym = str(bar.get("symbol", "")).replace("-EQ", "").strip().upper()
        payload = json.dumps(bar, default=str)
        disconnected: List[WebSocket] = []
        for connection in list(self.active_connections):
            subs = self.subscribed_symbols.get(connection, set())
            aliases = {str(bar.get("contract_symbol", "")).strip().upper()}
            if "*" in subs or sym in subs or aliases.intersection(subs):
                try:
                    await connection.send_text(payload)
                except Exception:
                    disconnected.append(connection)
        for conn in disconnected:
            self.disconnect(conn)

    async def _fanout_tick(self, sym: str, tick: Dict[str, Any]) -> None:
        if not self.active_connections:
            return
        payload = json.dumps({"type": "TICK", "symbol": sym, "ticker": tick,
                              "timestamp": time.time()}, default=str)
        disconnected: List[WebSocket] = []
        for connection in list(self.active_connections):
            subs = self.subscribed_symbols.get(connection, set())
            aliases = {str(tick.get("contract_symbol", "")).strip().upper()}
            if "*" in subs or sym in subs or sym.replace("-EQ", "") in subs or aliases.intersection(subs):
                try:
                    await connection.send_text(payload)
                except Exception:
                    disconnected.append(connection)
        for conn in disconnected:
            self.disconnect(conn)

    async def _redis_pubsub_loop(self) -> None:
        """
        Subscribes to Redis Pub/Sub `market:ticks:nse` with 100ms conflation per symbol.
        Falls back ONLY to strictly gated non-prod `SimulatedReplayFeed` when FEED_MODE=SIMULATOR.
        """
        replayer = None
        while self._stop_event is None or not self._stop_event.is_set():
            redis_client = await get_redis_client()
            if redis_client is not None:
                try:
                    pubsub = redis_client.pubsub()
                    await pubsub.subscribe(REDIS_TICK_CHANNEL)
                    await pubsub.psubscribe("market:bars:*:*")
                    logger.info(f"Subscribed to Redis Pub/Sub channel '{REDIS_TICK_CHANNEL}'.")
                    pending: Dict[str, Dict[str, Any]] = {}
                    pending_bars: Dict[str, Dict[str, Any]] = {}
                    last_flush = time.monotonic()

                    while self._stop_event is None or not self._stop_event.is_set():
                        msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.05)
                        if msg and msg.get("data"):
                            try:
                                tick = json.loads(msg["data"])
                                if tick.get("type") == "BAR" or str(msg.get("channel", "")).startswith("market:bars:"):
                                    tick.setdefault("type", "BAR")
                                    key = f"{tick.get('symbol', '').upper()}:{tick.get('timeframe', '')}"
                                    if key != ":":
                                        pending_bars[key] = tick
                                else:
                                    sym = str(tick.get("symbol", "")).replace("-EQ", "").strip().upper()
                                    if sym:
                                        now_ms = int(time.time() * 1000)
                                        tick.setdefault("is_simulated", False)
                                        tick.setdefault("data_source", "redis_pubsub")
                                        tick["data_staleness_ms"] = max(0, now_ms - int(tick.get("timestamp", now_ms)))
                                        pending[sym] = tick
                            except Exception:
                                pass

                        now_mono = time.monotonic()
                        if (pending or pending_bars) and (now_mono - last_flush >= CONFLATION_WINDOW_SECS):
                            batch = list(pending.items())
                            pending.clear()
                            bar_batch = list(pending_bars.values())
                            pending_bars.clear()
                            last_flush = now_mono
                            for bar in bar_batch:
                                await self._fanout_bar(bar)
                            for sym, tick in batch:
                                self.live_state[sym] = tick
                                await self._fanout_tick(sym, tick)
                        elif not msg:
                            await asyncio.sleep(0.02)
                except asyncio.CancelledError:
                    break
                except Exception as exc:
                    logger.debug(f"Redis Pub/Sub loop offline ({exc}); waiting...")

            # If Redis is offline: strictly no random generation; only allow gated non-prod replay
            can_simulate = (
                not settings.DATA_STRICT_MODE
                and settings.ENVIRONMENT.lower() != "production"
                and os.environ.get("FEED_MODE", "").upper() == "SIMULATOR"
            )
            if can_simulate:
                try:
                    if replayer is None:
                        from ml_service.broker_adapters import SimulatedReplayFeed
                        replayer = SimulatedReplayFeed()
                    for tick in replayer.next_ticks():
                        sym = str(tick.get("symbol", "")).upper()
                        self.live_state[sym] = tick
                        await self._fanout_tick(sym, tick)
                    await asyncio.sleep(1.0)
                    continue
                except Exception as exc:
                    logger.warning(f"SimulatedReplayFeed inactive ({exc}).")

            await asyncio.sleep(2.0)


manager: ConnectionManager = ConnectionManager()
connection_manager: ConnectionManager = manager


def _authorize_websocket(websocket: WebSocket) -> bool:
    """Validate the WS ticket/bearer token when auth is enabled."""
    if not settings.AUTH_REQUIRED:
        return True

    from app.auth.security import AuthError, decode_token

    ticket = websocket.query_params.get("ticket")
    bearer = websocket.headers.get("authorization", "")
    token = ticket or (bearer.split(" ", 1)[1].strip() if bearer.lower().startswith("bearer ") else "")
    expected = "ws" if ticket else "access"
    try:
        decode_token(token, expected_type=expected)
        return True
    except (AuthError, Exception):
        return False


@router.websocket("/ws")
@router.websocket("/ws/live-feed")
@router.websocket("/api/v1/ws")
@router.websocket("/api/v1/ws/live-feed")
async def websocket_live_feed(websocket: WebSocket) -> None:
    if not _authorize_websocket(websocket):
        await websocket.close(code=1008)
        return
    connected = await manager.connect(websocket)
    if not connected:
        return
    try:
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
                action = msg.get("action") or msg.get("event")
                symbol = msg.get("symbol")
                symbols = msg.get("symbols")
                if action in ["subscribe", "SUBSCRIBE"] and isinstance(symbols, list):
                    manager.set_subscriptions(websocket, symbols)
                    await websocket.send_text(json.dumps({"type": "SUBSCRIPTION_ACK", "symbols": symbols,
                                                          "timestamp": time.time()}))
                elif action in ["unsubscribe", "UNSUBSCRIBE"] and isinstance(symbols, list):
                    for item in symbols:
                        manager.unsubscribe(websocket, str(item))
                elif action in ["subscribe", "SUBSCRIBE"] and symbol:
                    manager.subscribe(websocket, symbol)
                    ack = {
                        "type": "SUBSCRIPTION_ACK",
                        "symbol": symbol,
                        "timestamp": time.time(),
                    }
                    await websocket.send_text(json.dumps(ack))
                elif action in ["unsubscribe", "UNSUBSCRIBE"] and symbol:
                    manager.unsubscribe(websocket, symbol)
                else:
                    await websocket.send_text(json.dumps({
                        "event": "ACK",
                        "received": msg,
                        "timestamp": time.time(),
                    }))
            except json.JSONDecodeError:
                await websocket.send_text(json.dumps({"event": "PONG", "timestamp": time.time()}))
            except Exception:
                pass
    except (WebSocketDisconnect, RuntimeError, Exception):
        manager.disconnect(websocket)
