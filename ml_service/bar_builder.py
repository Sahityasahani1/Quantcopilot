"""Incremental IST-aligned OHLCV/OI aggregation for decoded market ticks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
TIMEFRAMES = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "1D": 86400}


@dataclass(slots=True)
class BarState:
    symbol: str
    exchange: str
    timeframe: str
    bucket: int
    open: float
    high: float
    low: float
    close: float
    volume: int = 0
    oi: Optional[int] = None
    last_volume: Optional[int] = None

    def payload(self, closed: bool = False) -> Dict[str, Any]:
        stamp = datetime.fromtimestamp(self.bucket, tz=timezone.utc)
        return {
            "type": "BAR", "symbol": self.symbol, "exchange": self.exchange,
            "timeframe": self.timeframe, "time": int(stamp.timestamp()),
            "open": self.open, "high": self.high, "low": self.low,
            "close": self.close, "volume": self.volume, "oi": self.oi,
            "closed": closed,
        }


class MultiTimeframeBarBuilder:
    """Build bars and return closed bars plus current forming bar updates."""

    def __init__(self, timeframes: Dict[str, int] | None = None):
        self.timeframes = dict(timeframes or TIMEFRAMES)
        self._states: Dict[Tuple[str, str, str], BarState] = {}
        self._last_cumulative: Dict[Tuple[str, str], int] = {}

    def update(self, tick: Dict[str, Any]) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        symbol = str(tick.get("contract_symbol") or tick.get("symbol", "")).replace("-EQ", "").strip().upper()
        price = _float(tick.get("price"))
        if not symbol or price is None or price <= 0:
            return [], []
        ts = _timestamp(tick)
        exchange = str(tick.get("exchange") or "NSE").upper()
        cumulative = _int(tick.get("volume_24h"))
        cumulative_key = (symbol, exchange)
        previous_cumulative = self._last_cumulative.get(cumulative_key)
        delta = max(0, cumulative - previous_cumulative) if cumulative is not None and previous_cumulative is not None else int(tick.get("last_traded_qty", 0) or 0)
        if cumulative is not None:
            self._last_cumulative[cumulative_key] = cumulative
        closed: List[Dict[str, Any]] = []
        forming: List[Dict[str, Any]] = []
        for timeframe, seconds in self.timeframes.items():
            local = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(IST)
            if timeframe == "1D":
                bucket = int(local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
            elif timeframe == "1h":
                bucket = int(local.replace(minute=0, second=0, microsecond=0).timestamp())
            else:
                # Floor in IST epoch; India has no DST, so epoch flooring is session aligned.
                bucket = int(ts // seconds * seconds)
            key = (symbol, exchange, timeframe)
            state = self._states.get(key)
            if state is None or state.bucket != bucket:
                if state is not None:
                    closed.append(state.payload(closed=True))
                state = BarState(symbol, exchange, timeframe, bucket, price, price, price, price)
                self._states[key] = state
            else:
                state.high = max(state.high, price)
                state.low = min(state.low, price)
                state.close = price
            state.volume += delta
            state.oi = _int(tick.get("oi"), state.oi)
            state.last_volume = cumulative
            forming.append(state.payload())
        return closed, forming

    def flush(self) -> List[Dict[str, Any]]:
        bars = [state.payload(closed=True) for state in self._states.values()]
        self._states.clear()
        self._last_cumulative.clear()
        return bars


def _float(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any, default: Optional[int] = None) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _timestamp(tick: Dict[str, Any]) -> int:
    value = tick.get("timestamp")
    try:
        numeric = float(value)
        return int(numeric / 1000 if numeric > 10_000_000_000 else numeric)
    except (TypeError, ValueError):
        return int(datetime.now(timezone.utc).timestamp())
