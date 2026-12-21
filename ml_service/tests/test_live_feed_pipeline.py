from datetime import datetime, timezone

from ml_service.bar_builder import MultiTimeframeBarBuilder
from ml_service.instrument_master import shard_tokens
from ml_service.yahoo_feed import normalize_yahoo_quote, yahoo_symbol_map


def _tick(timestamp: datetime, price: float, volume: int, oi: int) -> dict:
    return {
        "symbol": "NIFTY 24500 CE",
        "exchange": "NFO",
        "price": price,
        "volume_24h": volume,
        "oi": oi,
        "timestamp": int(timestamp.replace(tzinfo=timezone.utc).timestamp() * 1000),
    }


def test_bar_builder_rolls_minute_bucket_and_carries_ohlc_volume_oi() -> None:
    builder = MultiTimeframeBarBuilder(timeframes={"1m": 60, "5m": 300})
    # 2026-12-18 09:14:55 IST then 09:15:05 IST.
    first = datetime(2026, 12, 18, 3, 44, 55)
    second = datetime(2026, 12, 18, 3, 45, 5)
    closed, _ = builder.update(_tick(first, 100.0, 1000, 50))
    assert closed == []
    closed, forming = builder.update(_tick(second, 101.0, 1005, 55))
    one_minute = next(bar for bar in closed if bar["timeframe"] == "1m")
    assert (one_minute["open"], one_minute["high"], one_minute["low"], one_minute["close"]) == (100.0, 100.0, 100.0, 100.0)
    assert one_minute["volume"] == 0
    current_one_minute = next(bar for bar in forming if bar["timeframe"] == "1m")
    assert current_one_minute["close"] == 101.0
    assert current_one_minute["volume"] == 5
    assert current_one_minute["oi"] == 55


def test_token_shards_respect_socket_limit_and_remove_duplicates() -> None:
    shards = shard_tokens(list(range(5001)) + [0], limit=2500)
    assert [len(shard) for shard in shards] == [2500, 2500, 1]
    assert all(len(shard) <= 2500 for shard in shards)
    assert len({token for shard in shards for token in shard}) == 5001


def test_yahoo_personal_feed_maps_nse_bse_and_index_symbols() -> None:
    symbols = yahoo_symbol_map(["RELIANCE", "INFY.BO", "^NSEI"])
    assert symbols["RELIANCE.NS"] == {"symbol": "RELIANCE", "exchange": "NSE"}
    assert symbols["INFY.BO"] == {"symbol": "INFY", "exchange": "BSE"}
    quote = normalize_yahoo_quote({"id": "RELIANCE.NS", "price": 1250.5, "time": 1_800_000_000, "day_volume": 250}, symbols)
    assert quote is not None
    assert quote["symbol"] == "RELIANCE"
    assert quote["exchange"] == "NSE"
    assert quote["timestamp"] == 1_800_000_000_000
    assert quote["volume_24h"] == 250
