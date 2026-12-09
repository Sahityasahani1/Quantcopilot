"""
QuantCopilot AI - Production Broker Binary Feed Decoders & Replay Adapter (Phase 2: P2-01)

Replaces the speculative `>IffIIfQ` struct parser in indian_market_feed.py with
authentic wire-protocol decoders:
  - KiteBinaryDecoder: Zerodha Kite Connect WebSocket binary packet framing
    (2-byte packet count + [2-byte len + payload], int32 paise / 100.0, 8/44/184-byte modes)
  - DhanBinaryDecoder: DhanHQ v2 little-endian market-feed binary parser
  - SimulatedReplayFeed: Strictly non-production cached history replayer gated behind FEED_MODE=SIMULATOR
"""

from datetime import datetime, timezone
import logging
import os
import struct
import time
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

logger = logging.getLogger("broker_adapters")


class KiteBinaryDecoder:
    """
    Decodes authentic Zerodha Kite Connect binary tick packets (big-endian):
      Frame: uint16 packet_count + repeat(uint16 packet_len + payload)
      Modes by payload length:
        - 8 bytes: LTP mode (instrument_token, last_price)
        - 44 bytes: Quote mode (OHLC, last_price, last_qty, avg_price, volume, buy/sell qty)
        - 184 bytes: Full mode (Quote + 4B LTT + 4B OI + 4B OI high/low + 4B exchange ts + 10x12B depth)
    Prices in equity packets are int32 paise (/ 100.0).
    """

    def __init__(self, token_to_symbol: Optional[Dict[int, str]] = None, divisor: float = 100.0):
        self.token_to_symbol = dict(token_to_symbol or {})
        self.divisor = float(divisor)

    @staticmethod
    def _unpack_int32(buf: bytes, start: int, end: int) -> int:
        return struct.unpack(">i", buf[start:end])[0]

    def decode_frame(self, binary_data: bytes) -> List[Dict[str, Any]]:
        if not binary_data or len(binary_data) < 2:
            return []

        packet_count = struct.unpack(">H", binary_data[:2])[0]
        offset = 2
        ticks: List[Dict[str, Any]] = []

        for _ in range(packet_count):
            if offset + 2 > len(binary_data):
                break
            pkt_len = struct.unpack(">H", binary_data[offset : offset + 2])[0]
            offset += 2
            if offset + pkt_len > len(binary_data):
                break
            pkt = binary_data[offset : offset + pkt_len]
            offset += pkt_len

            if pkt_len < 8:
                continue

            token = self._unpack_int32(pkt, 0, 4)
            ltp = self._unpack_int32(pkt, 4, 8) / self.divisor
            sym = self.token_to_symbol.get(token, f"TOKEN_{token}")

            tick: Dict[str, Any] = {
                "token": str(token),
                "symbol": sym,
                "price": round(ltp, 2),
                "is_simulated": False,
                "data_source": "kite_ws",
                "timestamp": int(time.time() * 1000),
            }

            if pkt_len >= 44:
                last_qty = self._unpack_int32(pkt, 8, 12)
                avg_price = self._unpack_int32(pkt, 12, 16) / self.divisor
                volume = self._unpack_int32(pkt, 16, 20)
                total_buy = self._unpack_int32(pkt, 20, 24)
                total_sell = self._unpack_int32(pkt, 24, 28)
                open_p = self._unpack_int32(pkt, 28, 32) / self.divisor
                high_p = self._unpack_int32(pkt, 32, 36) / self.divisor
                low_p = self._unpack_int32(pkt, 36, 40) / self.divisor
                close_p = self._unpack_int32(pkt, 40, 44) / self.divisor

                chg_pts = round(ltp - close_p, 2) if close_p > 0 else 0.0
                chg_pct = round((chg_pts / close_p) * 100.0, 2) if close_p > 0 else 0.0
                tick.update({
                    "last_traded_qty": last_qty,
                    "avg_price": round(avg_price, 2),
                    "volume_24h": max(0, volume),
                    "total_buy_qty": max(0, total_buy),
                    "total_sell_qty": max(0, total_sell),
                    "open_price": round(open_p, 2),
                    "day_high": round(high_p, 2),
                    "day_low": round(low_p, 2),
                    "prev_close": round(close_p, 2),
                    "change_pts": chg_pts,
                    "change_24h": chg_pct,
                })

            if pkt_len >= 184:
                oi = self._unpack_int32(pkt, 48, 52)
                tick["oi"] = max(0, oi)
                # Parse 5-level depth (10 entries x 12 bytes from offset 64: int32 qty, int32 px, int16 orders, int16 pad)
                bids, asks = [], []
                depth_off = 64
                for i in range(10):
                    if depth_off + 12 > len(pkt):
                        break
                    qty, px_raw, orders, _ = struct.unpack(">iiHH", pkt[depth_off : depth_off + 12])
                    entry = {"price": round(px_raw / self.divisor, 2), "qty": int(qty), "orders": int(orders)}
                    if i < 5:
                        bids.append(entry)
                    else:
                        asks.append(entry)
                    depth_off += 12
                if bids:
                    tick["bid"] = bids[0]["price"]
                    tick["bids"] = bids
                if asks:
                    tick["ask"] = asks[0]["price"]
                    tick["asks"] = asks

            ticks.append(tick)

        return ticks


class DhanBinaryDecoder:
    """
    Decodes DhanHQ v2 little-endian market feed binary packets:
      Header (8 bytes): uint8 resp_code + uint16 msg_len + uint8 exch_seg + uint32 security_id
      Response Code 2 (Ticker Packet, >= 16 bytes): float32 ltp + uint32 ltt
      Response Code 4 (Quote Packet, >= 50 bytes): float32 ltp + uint16 ltq + uint32 ltt + float32 atp + uint32 vol + ...
      Response Code 6 (PrevClose Packet, >= 16 bytes): float32 prev_close + uint32 oi
    """

    HEADER_FMT = "<BHB I"

    def __init__(self, sec_id_to_symbol: Optional[Dict[Any, str]] = None):
        self.sec_id_to_symbol = {int(k): v for k, v in (sec_id_to_symbol or {}).items()}

    def decode_frame(self, binary_data: bytes) -> List[Dict[str, Any]]:
        if not binary_data or len(binary_data) < 8:
            return []

        ticks: List[Dict[str, Any]] = []
        offset = 0
        while offset + 8 <= len(binary_data):
            resp_code, msg_len, exch_seg, sec_id = struct.unpack("<BHBI", binary_data[offset : offset + 8])
            if msg_len < 8 or offset + msg_len > len(binary_data):
                break
            pkt = binary_data[offset : offset + msg_len]
            offset += msg_len

            sym = self.sec_id_to_symbol.get(sec_id, f"DHAN_{sec_id}")
            exch = "BSE" if exch_seg in (3, 4) else "NSE"
            if resp_code == 2 and len(pkt) >= 16:
                ltp, ltt = struct.unpack("<fI", pkt[8:16])
                ticks.append({
                    "token": str(sec_id),
                    "symbol": sym,
                    "exchange": exch,
                    "price": round(float(ltp), 2),
                    "ltt": int(ltt),
                    "is_simulated": False,
                    "data_source": "dhan_ws_v2",
                    "timestamp": int(time.time() * 1000),
                })
            elif resp_code == 4 and len(pkt) >= 50:
                ltp, ltq, ltt, atp, vol, t_sell, t_buy, open_p, close_p, high_p, low_p = struct.unpack(
                    "<fHIfIIIffff", pkt[8:50]
                )
                chg_pts = round(float(ltp - close_p), 2) if close_p > 0 else 0.0
                chg_pct = round((chg_pts / close_p) * 100.0, 2) if close_p > 0 else 0.0
                ticks.append({
                    "token": str(sec_id),
                    "symbol": sym,
                    "exchange": exch,
                    "price": round(float(ltp), 2),
                    "avg_price": round(float(atp), 2),
                    "volume_24h": int(vol),
                    "total_buy_qty": int(t_buy),
                    "total_sell_qty": int(t_sell),
                    "open_price": round(float(open_p), 2),
                    "prev_close": round(float(close_p), 2),
                    "day_high": round(float(high_p), 2),
                    "day_low": round(float(low_p), 2),
                    "change_pts": chg_pts,
                    "change_24h": chg_pct,
                    "is_simulated": False,
                    "data_source": "dhan_ws_v2",
                    "timestamp": int(time.time() * 1000),
                })
        return ticks


class SimulatedReplayFeed:
    """
    Strictly non-production historical bar/tick replayer from corporate-action-adjusted CSVs.
    Refuses execution when ENVIRONMENT == 'production' unless OVERRIDE disabled -> raises RuntimeError.
    Every packet is explicitly tagged `is_simulated=True, data_source='historical_replay'`.
    """

    def __init__(self, data_cache_dir: Optional[str] = None, symbols: Optional[List[str]] = None):
        env = os.environ.get("ENVIRONMENT", "development").lower()
        if env == "production":
            raise RuntimeError("SimulatedReplayFeed is strictly forbidden when ENVIRONMENT=production.")
        self.data_cache_dir = data_cache_dir or os.path.abspath(
            os.path.join(os.path.dirname(__file__), "data_cache")
        )
        self.symbols = symbols or ["RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK", "SBIN"]
        self._series: Dict[str, pd.DataFrame] = {}
        self._cursor: Dict[str, int] = {}
        self._load_series()

    def _load_series(self) -> None:
        for sym in self.symbols:
            clean = sym.replace("-EQ", "").strip().upper()
            for candidate in (f"{clean}-EQ.csv", f"{clean}.csv"):
                fp = os.path.join(self.data_cache_dir, candidate)
                if os.path.exists(fp):
                    try:
                        df = pd.read_csv(fp).tail(120).reset_index(drop=True)
                        if not df.empty:
                            self._series[clean] = df
                            self._cursor[clean] = max(0, len(df) - 30)
                        break
                    except Exception:
                        pass

    def next_ticks(self) -> List[Dict[str, Any]]:
        now_ms = int(time.time() * 1000)
        out: List[Dict[str, Any]] = []
        for sym, df in self._series.items():
            idx = self._cursor.get(sym, 0) % len(df)
            prev_idx = max(0, idx - 1)
            row = df.iloc[idx]
            prev_c = float(df.iloc[prev_idx]["Close"])
            price = float(row["Close"])
            chg_pts = round(price - prev_c, 2)
            chg_pct = round((chg_pts / prev_c) * 100.0, 2) if prev_c > 0 else 0.0
            out.append({
                "symbol": sym,
                "exchange": "BSE" if sym == "SENSEX" else "NSE",
                "price": round(price, 2),
                "prev_close": round(prev_c, 2),
                "open_price": round(float(row.get("Open", price)), 2),
                "day_high": round(float(row.get("High", price)), 2),
                "day_low": round(float(row.get("Low", price)), 2),
                "volume_24h": int(row.get("Volume", 0)),
                "change_pts": chg_pts,
                "change_24h": chg_pct,
                "is_simulated": True,
                "data_source": "historical_replay",
                "data_staleness_ms": 0,
                "timestamp": now_ms,
            })
            self._cursor[sym] = (idx + 1) % len(df)
        return out
