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
from datetime import datetime
from urllib.parse import quote_plus, urlencode

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

logger = logging.getLogger("feed_worker")


async def run_feed_loop(poll_interval: float = 1.0) -> None:
    import redis.asyncio as aioredis
    from ml_service.broker_adapters import SimulatedReplayFeed
    from ml_service.bar_builder import MultiTimeframeBarBuilder
    from ml_service.instrument_master import (
        fetch_kite_instruments, select_kite_subscription_rows, shard_tokens, decoder_maps,
    )
    from ml_service.broker_adapters import KiteBinaryDecoder
    from ml_service.yahoo_feed import YahooFinanceWebSocketFeed, yahoo_symbol_map

    sys.path.insert(0, os.path.join(REPO_ROOT, "backend"))
    from app.services.nse_calendar import IST_OFFSET, nse_calendar

    redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    strict = os.getenv("DATA_STRICT_MODE", "false").lower() == "true"
    env = os.getenv("ENVIRONMENT", "development").lower()
    feed_mode = os.getenv("FEED_MODE", "SIMULATOR").upper()

    client = aioredis.from_url(redis_url, encoding="utf-8", decode_responses=True)
    builder = MultiTimeframeBarBuilder()
    pg_pool = None
    try:
        import asyncpg
        dsn = os.getenv("DATABASE_URL")
        if not dsn and os.getenv("POSTGRES_SERVER"):
            user = quote_plus(os.getenv("POSTGRES_USER", "postgres"))
            password = quote_plus(os.getenv("POSTGRES_PASSWORD", "postgres"))
            host = os.getenv("POSTGRES_SERVER", "localhost")
            port = os.getenv("POSTGRES_PORT", "5432")
            database = quote_plus(os.getenv("POSTGRES_DB", "quantcopilot"))
            dsn = f"postgresql://{user}:{password}@{host}:{port}/{database}"
        if dsn:
            pg_pool = await asyncpg.create_pool(dsn, min_size=1, max_size=3, command_timeout=10)
    except Exception as exc:
        logger.warning("Intraday bar database unavailable: %s", exc)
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
    master_rows = None
    master_sync_date = None

    async def publish_tick(tick: dict) -> None:
        sym = str(tick.get("symbol", "")).upper().strip()
        if not sym:
            return
        tick["published_at_ms"] = int(time.time() * 1000)
        payload = json.dumps(tick)
        await client.hset("nse:latest_prices", sym, payload)
        await client.set(f"market:live:{sym}", payload, ex=300)
        await client.publish("market:ticks:nse", payload)
        option_meta = tick.get("option_metadata")
        if option_meta:
            chain_key = f"fno:chain_ticks:{option_meta['underlying']}:{option_meta['expiry']}"
            await client.hset(chain_key, str(option_meta["strike"]) + option_meta["option_type"], payload)
            await client.expire(chain_key, 172800)
            await client.publish(f"fno:chain:{option_meta['underlying']}:{option_meta['expiry']}", payload)
        closed, forming = builder.update(tick)
        for bar in closed:
            await publish_bar(bar)
        for bar in forming:
            await publish_bar(bar)

    async def run_kite_shard(
        tokens: list[int], token_map: dict[int, str], contract_map: dict[int, str],
        exchange_map: dict[int, str], option_map: dict[int, dict], stop: asyncio.Event,
    ) -> None:
        import websockets
        decoder = KiteBinaryDecoder(token_map)
        api_key = os.getenv("KITE_API_KEY", "")
        access_token = os.getenv("KITE_ACCESS_TOKEN", "")
        uri = "wss://ws.kite.trade/?" + urlencode({"api_key": api_key, "access_token": access_token})
        delay = 1
        while not stop.is_set():
            try:
                async with websockets.connect(uri, ping_interval=10, ping_timeout=10, close_timeout=3) as ws:
                    await ws.send(json.dumps({"a": "subscribe", "v": tokens}))
                    await ws.send(json.dumps({"a": "mode", "v": ["full", tokens]}))
                    delay = 1
                    last_packet = time.monotonic()
                    while not stop.is_set():
                        try:
                            frame = await asyncio.wait_for(ws.recv(), timeout=10)
                        except asyncio.TimeoutError:
                            if time.monotonic() - last_packet >= 10:
                                raise TimeoutError("Kite shard silent for 10 seconds")
                            continue
                        if isinstance(frame, bytes):
                            last_packet = time.monotonic()
                            for decoded in decoder.decode_frame(frame):
                                contract = contract_map.get(int(decoded.get("token", 0)))
                                exchange = exchange_map.get(int(decoded.get("token", 0)))
                                option_meta = option_map.get(int(decoded.get("token", 0)))
                                if contract:
                                    decoded["contract_symbol"] = contract
                                if exchange:
                                    decoded["exchange"] = exchange
                                if option_meta:
                                    decoded["option_metadata"] = option_meta
                                await publish_tick(decoded)

            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Kite shard reconnecting after error: %s", exc)
                try:
                    await asyncio.wait_for(stop.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
                delay = min(delay * 2, 30)

    async def prepare_kite_shards() -> tuple[list[asyncio.Task], asyncio.Event]:
        nonlocal master_rows
        api_key = os.getenv("KITE_API_KEY", "")
        access_token = os.getenv("KITE_ACCESS_TOKEN", "")
        if not api_key or not access_token:
            logger.error("FEED_MODE=KITE requires KITE_API_KEY and daily KITE_ACCESS_TOKEN")
            return [], asyncio.Event()
        rows = master_rows or await asyncio.to_thread(fetch_kite_instruments, api_key, access_token)
        prices_raw = await client.hgetall("nse:latest_prices")
        prices: dict[str, float] = {}
        for symbol, raw in prices_raw.items():
            try:
                prices[symbol.upper()] = float(json.loads(raw).get("price", 0))
            except Exception:
                continue
        if "NIFTY 50" in prices:
            prices.setdefault("NIFTY", prices["NIFTY 50"])
        selected = select_kite_subscription_rows(rows, prices)
        if not selected:
            # At first boot there may be no cached spot ticks. Seed liquid index/stock spot tokens;
            # refresh at the next daily session init to add the rolling option window.
            selected = [r for r in rows if r["exchange"] in {"NSE", "BSE"} and r["instrument_type"] == "EQ"]
        mapping, _ = decoder_maps(selected)
        shards = shard_tokens(mapping.keys())
        contract_map = {int(row["token"]): row["contract_symbol"] for row in selected if row.get("contract_symbol")}
        exchange_map = {int(row["token"]): row["exchange"] for row in selected}
        option_map = {
            int(row["token"]): {
                "underlying": "NIFTY 50" if row.get("name", "").upper() == "NIFTY" else row.get("name", "").upper(),
                "expiry": str(row.get("expiry")), "strike": float(row["strike"]),
                "option_type": row["instrument_type"],
            }
            for row in selected if row.get("contract_symbol")
        }
        logger.info("Kite master loaded: %d instruments across %d shards", len(mapping), len(shards))
        socket_stop = asyncio.Event()
        tasks = [asyncio.create_task(run_kite_shard(shard, mapping, contract_map, exchange_map, option_map, socket_stop)) for shard in shards]
        return tasks, socket_stop

    async def publish_bar(bar: dict) -> None:
        key = f"market:bars:{bar['timeframe']}:{bar['symbol']}"
        payload = json.dumps(bar)
        await client.set(key, payload, ex=86400)
        await client.publish(key, payload)
        if pg_pool is not None and bar.get("closed"):
            from datetime import datetime, timezone
            await pg_pool.execute(
                """INSERT INTO intraday_bars(symbol, exchange, timeframe, ts, open, high, low, close, volume, oi)
                   VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
                   ON CONFLICT(symbol, exchange, timeframe, ts) DO UPDATE SET
                   high=GREATEST(intraday_bars.high, EXCLUDED.high),
                   low=LEAST(intraday_bars.low, EXCLUDED.low), close=EXCLUDED.close,
                   volume=GREATEST(intraday_bars.volume, EXCLUDED.volume), oi=EXCLUDED.oi""",
                bar["symbol"], bar["exchange"], bar["timeframe"],
                datetime.fromtimestamp(bar["time"], timezone.utc), bar["open"], bar["high"],
                bar["low"], bar["close"], bar["volume"], bar.get("oi"),
            )

    last_flush_date = None
    loaded_date = None
    attempted_date = None
    option_refresh_date = None
    option_refresh_after = None
    live_stop_event: asyncio.Event | None = None
    live_tasks: list[asyncio.Task] = []
    try:
        while not stop_event.is_set():
            phase = nse_calendar.get_market_phase()
            today = datetime.now(IST_OFFSET).date().isoformat()
            if phase == "PRE_SESSION_INIT" and loaded_date != today:
                loaded_date = today
            if phase == "PRE_SESSION_INIT" and master_sync_date != today and feed_mode in {"LIVE", "KITE"}:
                api_key, access_token = os.getenv("KITE_API_KEY", ""), os.getenv("KITE_ACCESS_TOKEN", "")
                if api_key and access_token:
                    try:
                        master_rows = await asyncio.to_thread(fetch_kite_instruments, api_key, access_token)
                        await client.set(f"nse:instrument_master:{today}", json.dumps(master_rows), ex=172800)
                        await client.delete("nse:instrument_tokens")
                        await client.hset("nse:instrument_tokens", mapping={r["token"]: r["symbol"] for r in master_rows})
                        master_sync_date = today
                        logger.info("Daily Kite instrument master refreshed (%d instruments)", len(master_rows))
                    except Exception as exc:
                        logger.error("Daily Kite instrument refresh failed: %s", exc)
            if phase in {"PRE_OPEN", "CONTINUOUS"} and attempted_date != today and feed_mode in {"LIVE", "KITE"}:
                attempted_date = today
                try:
                    live_tasks, live_stop_event = await prepare_kite_shards()
                    if live_tasks:
                        option_refresh_after = time.monotonic() + 60
                except Exception as exc:
                    logger.error("Kite feed startup failed: %s", exc)
            elif phase in {"PRE_OPEN", "CONTINUOUS"} and attempted_date != today and feed_mode == "YAHOO":
                attempted_date = today
                yahoo_symbols = os.getenv("YAHOO_SYMBOLS", os.getenv("FEED_SYMBOLS", "RELIANCE,TCS,INFY,HDFCBANK,ICICIBANK"))
                symbol_map = yahoo_symbol_map(yahoo_symbols.split(","))
                yahoo_feed = YahooFinanceWebSocketFeed(stale_after_secs=10.0)
                live_stop_event = asyncio.Event()
                live_tasks = [asyncio.create_task(yahoo_feed.run(symbol_map, publish_tick, live_stop_event))]
                logger.info("Yahoo personal-use feed subscribed to %d symbols", len(symbol_map))
            # A cold Redis cache has no spot to calculate the rolling option window.
            # Refresh once at 09:05 after the initial cash subscriptions have populated it.
            if (
                phase == "CONTINUOUS" and attempted_date == today and option_refresh_date != today
                and datetime.now(IST_OFFSET).time() >= datetime.strptime("09:05", "%H:%M").time()
                and option_refresh_after is not None and time.monotonic() >= option_refresh_after
                and feed_mode in {"LIVE", "KITE"}
            ):
                if live_tasks:
                    if live_stop_event:
                        live_stop_event.set()
                    for task in live_tasks:
                        task.cancel()
                    await asyncio.gather(*live_tasks, return_exceptions=True)
                    live_tasks.clear()
                try:
                    live_tasks, live_stop_event = await prepare_kite_shards()
                    option_refresh_date = today
                except Exception as exc:
                    logger.error("Kite option-window refresh failed: %s", exc)
                    option_refresh_date = today
            # Historical replay remains an opt-in development mode and follows exchange hours.
            if replayer is not None and phase in {"PRE_OPEN", "CONTINUOUS"}:
                for tick in replayer.next_ticks():
                    sym = str(tick.get("symbol", "")).upper().strip()
                    if not sym:
                        continue
                    tick["published_at_ms"] = int(time.time() * 1000)
                    await publish_tick(tick)

            # Keep the broker socket alive through the closing/settlement feed window;
            # stop and flush only after the 16:00 IST phase has ended.
            if phase == "CLOSED" and last_flush_date != today and (attempted_date == today or replayer is not None):
                if live_tasks:
                    if live_stop_event:
                        live_stop_event.set()
                    for task in live_tasks:
                        task.cancel()
                    await asyncio.gather(*live_tasks, return_exceptions=True)
                    live_tasks.clear()
                    live_stop_event = None
                for bar in builder.flush():
                    await publish_bar(bar)
                last_flush_date = today
            await asyncio.sleep(poll_interval)
    finally:
        if live_tasks:
            if live_stop_event:
                live_stop_event.set()
            for task in live_tasks:
                task.cancel()
            await asyncio.gather(*live_tasks, return_exceptions=True)
        if pg_pool is not None:
            await pg_pool.close()
        await client.aclose()


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    asyncio.run(run_feed_loop())


if __name__ == "__main__":
    main()
