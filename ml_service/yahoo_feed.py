"""Personal-use Yahoo Finance quote stream adapter for NSE/BSE symbols."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable, Dict, Iterable, Optional

logger = logging.getLogger("yahoo_feed")


def yahoo_symbol_map(symbols: Iterable[str]) -> Dict[str, Dict[str, str]]:
    """Map configured symbols to Yahoo tickers; bare Indian symbols default to NSE."""
    result: Dict[str, Dict[str, str]] = {}
    aliases = {"^NSEI": ("NIFTY 50", "NSE"), "^NSEBANK": ("BANKNIFTY", "NSE"), "^BSESN": ("SENSEX", "BSE")}
    for raw in symbols:
        configured = str(raw).strip().upper()
        if not configured:
            continue
        if configured in aliases:
            display, exchange = aliases[configured]
            result[configured] = {"symbol": display, "exchange": exchange}
            continue
        yahoo_symbol = configured if configured.endswith((".NS", ".BO")) else f"{configured}.NS"
        exchange = "BSE" if yahoo_symbol.endswith(".BO") else "NSE"
        result[yahoo_symbol] = {"symbol": yahoo_symbol.rsplit(".", 1)[0], "exchange": exchange}
    return result


def normalize_yahoo_quote(message: Dict[str, Any], symbol_map: Dict[str, Dict[str, str]]) -> Optional[Dict[str, Any]]:
    yahoo_symbol = str(message.get("id", "")).upper()
    mapped = symbol_map.get(yahoo_symbol)
    try:
        price = float(message.get("price"))
    except (TypeError, ValueError):
        return None
    if not mapped or price <= 0:
        return None
    raw_time = message.get("time")
    try:
        timestamp = int(float(raw_time)) if raw_time is not None else int(time.time() * 1000)
        if timestamp < 10_000_000_000:
            timestamp *= 1000
    except (TypeError, ValueError):
        timestamp = int(time.time() * 1000)
    tick: Dict[str, Any] = {
        "symbol": mapped["symbol"], "exchange": mapped["exchange"], "price": round(price, 4),
        "timestamp": timestamp, "is_simulated": False, "data_source": "yahoo_finance_ws",
    }
    fields = {
        "day_volume": "volume_24h", "day_high": "day_high", "day_low": "day_low",
        "open_price": "open_price", "prev_close": "prev_close", "bid": "bid", "ask": "ask",
        "change": "change_pts", "change_percent": "change_24h",
    }
    for source, target in fields.items():
        if message.get(source) is not None:
            tick[target] = message[source]
    return tick


class YahooFinanceWebSocketFeed:
    """Run yfinance's async streaming client with reconnect and stale-feed handling."""

    def __init__(self, stale_after_secs: float = 10.0):
        self.stale_after_secs = stale_after_secs

    async def run(
        self,
        symbol_map: Dict[str, Dict[str, str]],
        on_tick: Callable[[Dict[str, Any]], Awaitable[None]],
        stop_event: asyncio.Event,
    ) -> None:
        import yfinance as yf

        if not symbol_map:
            logger.error("Yahoo feed has no configured symbols")
            return
        delay = 1.0
        while not stop_event.is_set():
            socket = yf.AsyncWebSocket(verbose=False)
            listener: Optional[asyncio.Task] = None
            last_message = time.monotonic()

            async def handle(message: Dict[str, Any]) -> None:
                nonlocal last_message
                tick = normalize_yahoo_quote(message, symbol_map)
                if tick is None:
                    return
                last_message = time.monotonic()
                await on_tick(tick)

            try:
                await socket.subscribe(list(symbol_map))
                listener = asyncio.create_task(socket.listen(handle))
                delay = 1.0
                while not stop_event.is_set():
                    if listener.done():
                        listener.result()
                        raise ConnectionError("Yahoo Finance stream ended")
                    if time.monotonic() - last_message > self.stale_after_secs:
                        raise TimeoutError("Yahoo Finance stream stale")
                    try:
                        await asyncio.wait_for(stop_event.wait(), timeout=0.25)
                    except asyncio.TimeoutError:
                        pass
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Yahoo Finance stream reconnecting: %s", exc)
            finally:
                if listener and not listener.done():
                    listener.cancel()
                    await asyncio.gather(listener, return_exceptions=True)
                try:
                    await socket.close()
                except Exception:
                    pass
            if not stop_event.is_set():
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
                delay = min(delay * 2, 30.0)
