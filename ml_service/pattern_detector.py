"""
QuantCopilot AI - Empirical ATR-Adaptive Chart Pattern Detector (Phase 2: P2-07)

Upgrades pattern recognition from fixed percentage rules to institutional technical analysis:
  1. Wilder ATR(14) adaptive ZigZag swing pivot extraction (`0.75 * ATR` minimum reversal filter)
  2. Volume breakout confirmation (`latest_vol >= 1.35 * SMA20(Volume)`)
  3. RSI(14) & MACD(12,26,9) histogram divergence validation at structural pivots
  4. Full 10-pattern coverage: Double Bottom/Top, H&S/Inv H&S, Bull/Bear Flag,
     Ascending/Descending/Symmetrical Triangle, and Cup & Handle
  5. 15-year empirical win-rate backtest persisted to `checkpoints/pattern_calibration.json`
"""

import glob
import json
import logging
import os
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

logger = logging.getLogger("pattern_detector")

CHECKPOINTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "checkpoints"))
PATTERN_CALIBRATION_PATH = os.path.join(CHECKPOINTS_DIR, "pattern_calibration.json")
DATA_CACHE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "data_cache"))


def _compute_atr14(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray) -> np.ndarray:
    n = len(closes)
    tr = np.zeros(n, dtype=np.float64)
    tr[0] = max(highs[0] - lows[0], 1e-6)
    for i in range(1, n):
        tr[i] = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
            1e-6,
        )
    atr = pd.Series(tr).ewm(alpha=1.0 / 14.0, adjust=False).mean().values
    return np.maximum(atr, closes * 0.003)


def _compute_rsi_and_macd_hist(closes: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    s = pd.Series(closes.astype(np.float64))
    delta = s.diff().fillna(0.0)
    gain = delta.clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    loss = (-delta).clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean().replace(0.0, 1e-9)
    rsi = (100.0 - 100.0 / (1.0 + gain / loss)).values

    ema12 = s.ewm(span=12, adjust=False).mean()
    ema26 = s.ewm(span=26, adjust=False).mean()
    macd = ema12 - ema26
    sig = macd.ewm(span=9, adjust=False).mean()
    hist = (macd - sig).values
    return rsi, hist


class ChartPatternDetector:
    """ATR-adaptive ZigZag chart pattern detector with volume & momentum divergence confirmation."""

    def __init__(self, tolerance: float = 0.025, pivot_window: int = 3, atr_mult: float = 0.75):
        self.tolerance = tolerance
        self.pivot_window = pivot_window
        self.atr_mult = atr_mult
        self._calibration: Dict[str, Dict[str, Any]] = self._load_calibration()

    @staticmethod
    def _load_calibration() -> Dict[str, Dict[str, Any]]:
        if os.path.exists(PATTERN_CALIBRATION_PATH):
            try:
                with open(PATTERN_CALIBRATION_PATH, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                    if isinstance(data, dict):
                        return data
            except Exception as exc:
                logger.warning(f"Could not read pattern_calibration.json: {exc}")
        return {}

    def reload_calibration(self) -> None:
        self._calibration = self._load_calibration()

    def find_pivots(self, df: pd.DataFrame) -> List[Dict[str, Any]]:
        """
        Extracts alternating swing highs and lows using ATR(14) ZigZag minimum reversal
        combined with local window extrema.
        """
        if len(df) < max(self.pivot_window * 2 + 1, 14):
            return []

        highs = df["High"].values.astype(np.float64)
        lows = df["Low"].values.astype(np.float64)
        closes = df["Close"].values.astype(np.float64)
        times = df["time"].values if "time" in df.columns else np.arange(len(df))
        atr = _compute_atr14(highs, lows, closes)

        pivots: List[Dict[str, Any]] = []
        w = self.pivot_window
        n = len(df)

        for i in range(w, n - w):
            if highs[i] == np.max(highs[i - w : i + w + 1]):
                pivots.append({"index": i, "time": int(times[i]), "price": round(float(highs[i]), 2), "type": "PEAK"})
            if lows[i] == np.min(lows[i - w : i + w + 1]):
                pivots.append({"index": i, "time": int(times[i]), "price": round(float(lows[i]), 2), "type": "TROUGH"})

        pivots.sort(key=lambda p: p["index"])
        filtered: List[Dict[str, Any]] = []
        for p in pivots:
            if not filtered:
                filtered.append(p)
                continue
            prev = filtered[-1]
            if prev["type"] == p["type"]:
                if p["type"] == "PEAK" and p["price"] > prev["price"]:
                    filtered[-1] = p
                elif p["type"] == "TROUGH" and p["price"] < prev["price"]:
                    filtered[-1] = p
            else:
                local_atr = float(atr[p["index"]])
                if abs(p["price"] - prev["price"]) >= self.atr_mult * local_atr:
                    filtered.append(p)
        return filtered

    def _post_process_pattern(
        self,
        pat: Optional[Dict[str, Any]],
        df: pd.DataFrame,
        rsi: np.ndarray,
        macd_hist: np.ndarray,
        vol_confirmed: bool,
        piv_a_idx: Optional[int] = None,
        piv_b_idx: Optional[int] = None,
        is_bullish: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        if pat is None:
            return None

        bull = is_bullish if is_bullish is not None else (pat["breakout_type"] == "BULLISH")
        divergence = "NONE"
        if piv_a_idx is not None and piv_b_idx is not None and 0 <= piv_a_idx < piv_b_idx < len(df):
            p_a = float(df["Low"].iloc[piv_a_idx] if bull else df["High"].iloc[piv_a_idx])
            p_b = float(df["Low"].iloc[piv_b_idx] if bull else df["High"].iloc[piv_b_idx])
            rsi_a, rsi_b = float(rsi[piv_a_idx]), float(rsi[piv_b_idx])
            mac_a, mac_b = float(macd_hist[piv_a_idx]), float(macd_hist[piv_b_idx])
            if bull and p_b <= p_a * 1.005 and (rsi_b > rsi_a + 1.5 or mac_b > mac_a):
                divergence = "BULLISH_DIVERGENCE"
            elif (not bull) and p_b >= p_a * 0.995 and (rsi_b < rsi_a - 1.5 or mac_b < mac_a):
                divergence = "BEARISH_DIVERGENCE"

        cal_entry = self._calibration.get(pat["pattern_type"], {})
        hist_win = cal_entry.get("historical_win_rate")

        base_conf = float(pat["confidence_pct"])
        if vol_confirmed and pat["status"] == "CONFIRMED_BREAKOUT":
            base_conf += 4.5
        elif not vol_confirmed and pat["status"] == "CONFIRMED_BREAKOUT":
            base_conf -= 5.0
        if divergence != "NONE":
            base_conf += 3.5

        if hist_win is not None:
            final_conf = round(float(np.clip(0.55 * float(hist_win) + 0.45 * base_conf, 35.0, 95.0)), 1)
        else:
            final_conf = round(float(np.clip(base_conf, 40.0, 93.0)), 1)

        pat["confidence_pct"] = final_conf
        pat["historical_win_rate"] = float(hist_win) if hist_win is not None else None
        pat["volume_confirmed"] = bool(vol_confirmed)
        pat["divergence"] = divergence
        return pat

    def detect_patterns(self, df: pd.DataFrame, symbol: str = "TICKER", interval_secs: int = 300) -> List[Dict[str, Any]]:
        """Scans candlestick DataFrame and detects calibrated classical patterns with volume & divergence signals."""
        if len(df) < 20:
            return []
        for col in ("Open", "High", "Low", "Close"):
            if col not in df.columns:
                return []

        closes = df["Close"].values.astype(np.float64)
        highs = df["High"].values.astype(np.float64)
        lows = df["Low"].values.astype(np.float64)
        vols = df["Volume"].values.astype(np.float64) if "Volume" in df.columns else np.zeros(len(df), dtype=np.float64)

        atr = _compute_atr14(highs, lows, closes)
        latest_atr = float(atr[-1])
        rsi, macd_hist = _compute_rsi_and_macd_hist(closes)

        vol_confirmed = False
        if len(vols) >= 21 and np.mean(vols[-21:-1]) > 0:
            sma20_vol = float(np.mean(vols[-21:-1]))
            vol_confirmed = float(vols[-1]) >= 1.35 * sma20_vol

        current_price = float(closes[-1])
        current_time = int(df["time"].iloc[-1]) if "time" in df.columns else int(time.time())
        pivots = self.find_pivots(df)

        detected: List[Dict[str, Any]] = []
        candidates = [
            self._detect_double_bottom(df, pivots, current_price, current_time, latest_atr),
            self._detect_double_top(df, pivots, current_price, current_time, latest_atr),
            self._detect_head_and_shoulders(df, pivots, current_price, current_time, latest_atr),
            self._detect_inverse_head_and_shoulders(df, pivots, current_price, current_time, latest_atr),
            self._detect_bull_flag(df, current_price, current_time, latest_atr, interval_secs),
            self._detect_bear_flag(df, current_price, current_time, latest_atr, interval_secs),
            self._detect_ascending_triangle(df, pivots, current_price, current_time, latest_atr, interval_secs),
            self._detect_descending_triangle(df, pivots, current_price, current_time, latest_atr, interval_secs),
            self._detect_symmetrical_triangle(df, pivots, current_price, current_time, latest_atr, interval_secs),
            self._detect_cup_and_handle(df, pivots, current_price, current_time, latest_atr, interval_secs),
        ]

        for item in candidates:
            if item is None:
                continue
            pivs = item.get("pivots", [])
            idx_a = int(pivs[0]["index"]) if len(pivs) >= 3 and "index" in pivs[0] else None
            idx_b = int(pivs[2]["index"]) if len(pivs) >= 3 and "index" in pivs[2] else None
            proc = self._post_process_pattern(item, df, rsi, macd_hist, vol_confirmed, idx_a, idx_b)
            if proc is not None:
                detected.append(proc)

        detected.sort(key=lambda x: x["confidence_pct"], reverse=True)
        return detected

    def _detect_double_bottom(
        self, df: pd.DataFrame, pivots: List[Dict[str, Any]], current_price: float, current_time: int, atr: float
    ) -> Optional[Dict[str, Any]]:
        troughs = [p for p in pivots if p["type"] == "TROUGH"]
        peaks = [p for p in pivots if p["type"] == "PEAK"]
        if len(troughs) < 2 or len(peaks) < 1:
            return None

        for i in range(len(troughs) - 1, 0, -1):
            t1, t2 = troughs[i - 1], troughs[i]
            central_peaks = [p for p in peaks if t1["index"] < p["index"] < t2["index"]]
            if not central_peaks:
                continue
            pk = max(central_peaks, key=lambda p: p["price"])
            if abs(t1["price"] - t2["price"]) > max(1.25 * atr, t1["price"] * 0.015):
                continue
            height = pk["price"] - min(t1["price"], t2["price"])
            if height < max(1.5 * atr, min(t1["price"], t2["price"]) * 0.01):
                continue

            neckline = pk["price"]
            target = round(neckline + height, 2)
            stop_loss = round(min(t1["price"], t2["price"]) - 0.5 * atr, 2)
            target_pct = round(((target - neckline) / neckline) * 100, 2)
            stop_loss_pct = round(((neckline - stop_loss) / neckline) * 100, 2)
            rr = round(target_pct / max(0.1, stop_loss_pct), 2)
            is_breakout = current_price >= neckline - 0.15 * atr
            diff_ratio = abs(t1["price"] - t2["price"]) / max(1e-6, atr)
            confidence = round(max(60.0, min(88.0, 82.0 - diff_ratio * 8.0)), 1)

            return {
                "id": f"ai-pat-db-{t2['time']}",
                "pattern_type": "PATTERN_DOUBLE_BOTTOM",
                "name": "Double Bottom (W)",
                "confidence_pct": confidence,
                "breakout_type": "BULLISH",
                "neckline_price": neckline,
                "target_price": target,
                "stop_loss_price": stop_loss,
                "target_pct": target_pct,
                "stop_loss_pct": stop_loss_pct,
                "risk_reward_ratio": rr,
                "status": "CONFIRMED_BREAKOUT" if is_breakout else "FORMING",
                "pivots": [
                    {"index": t1["index"], "time": t1["time"], "price": t1["price"], "label": "Bottom 1"},
                    {"index": pk["index"], "time": pk["time"], "price": pk["price"], "label": "Neckline Peak"},
                    {"index": t2["index"], "time": t2["time"], "price": t2["price"], "label": "Bottom 2"},
                    {"index": len(df) - 1, "time": current_time, "price": round(max(current_price, neckline), 2), "label": "Breakout"},
                    {"index": len(df) + 8, "time": current_time + max(1, t2["time"] - t1["time"]), "price": target, "label": "Target"},
                ],
                "description": f"ATR-filtered Bullish W reversal at ₹{neckline} neckline targeting ₹{target} (+{target_pct}%).",
            }
        return None

    def _detect_double_top(
        self, df: pd.DataFrame, pivots: List[Dict[str, Any]], current_price: float, current_time: int, atr: float
    ) -> Optional[Dict[str, Any]]:
        peaks = [p for p in pivots if p["type"] == "PEAK"]
        troughs = [p for p in pivots if p["type"] == "TROUGH"]
        if len(peaks) < 2 or len(troughs) < 1:
            return None

        for i in range(len(peaks) - 1, 0, -1):
            p1, p2 = peaks[i - 1], peaks[i]
            central_troughs = [t for t in troughs if p1["index"] < t["index"] < p2["index"]]
            if not central_troughs:
                continue
            tr = min(central_troughs, key=lambda t: t["price"])
            if abs(p1["price"] - p2["price"]) > max(1.25 * atr, p1["price"] * 0.015):
                continue
            height = max(p1["price"], p2["price"]) - tr["price"]
            if height < max(1.5 * atr, tr["price"] * 0.01):
                continue

            neckline = tr["price"]
            target = round(max(0.05, neckline - height), 2)
            stop_loss = round(max(p1["price"], p2["price"]) + 0.5 * atr, 2)
            target_pct = round(((target - neckline) / neckline) * 100, 2)
            stop_loss_pct = round(((stop_loss - neckline) / neckline) * 100, 2)
            rr = round(abs(target_pct) / max(0.1, stop_loss_pct), 2)
            is_breakdown = current_price <= neckline + 0.15 * atr
            diff_ratio = abs(p1["price"] - p2["price"]) / max(1e-6, atr)
            confidence = round(max(60.0, min(88.0, 82.0 - diff_ratio * 8.0)), 1)

            return {
                "id": f"ai-pat-dt-{p2['time']}",
                "pattern_type": "PATTERN_DOUBLE_TOP",
                "name": "Double Top (M)",
                "confidence_pct": confidence,
                "breakout_type": "BEARISH",
                "neckline_price": neckline,
                "target_price": target,
                "stop_loss_price": stop_loss,
                "target_pct": target_pct,
                "stop_loss_pct": stop_loss_pct,
                "risk_reward_ratio": rr,
                "status": "CONFIRMED_BREAKOUT" if is_breakdown else "FORMING",
                "pivots": [
                    {"index": p1["index"], "time": p1["time"], "price": p1["price"], "label": "Peak 1"},
                    {"index": tr["index"], "time": tr["time"], "price": tr["price"], "label": "Neckline Trough"},
                    {"index": p2["index"], "time": p2["time"], "price": p2["price"], "label": "Peak 2"},
                    {"index": len(df) - 1, "time": current_time, "price": round(min(current_price, neckline), 2), "label": "Breakdown"},
                    {"index": len(df) + 8, "time": current_time + max(1, p2["time"] - p1["time"]), "price": target, "label": "Target"},
                ],
                "description": f"ATR-filtered Bearish M breakdown below ₹{neckline} targeting ₹{target} ({target_pct}%).",
            }
        return None

    def _detect_head_and_shoulders(
        self, df: pd.DataFrame, pivots: List[Dict[str, Any]], current_price: float, current_time: int, atr: float
    ) -> Optional[Dict[str, Any]]:
        peaks = [p for p in pivots if p["type"] == "PEAK"]
        troughs = [p for p in pivots if p["type"] == "TROUGH"]
        if len(peaks) < 3 or len(troughs) < 2:
            return None

        for i in range(len(peaks) - 1, 1, -1):
            pls, phead, prs = peaks[i - 2], peaks[i - 1], peaks[i]
            if not (phead["price"] > pls["price"] + 0.5 * atr and phead["price"] > prs["price"] + 0.5 * atr):
                continue
            if abs(pls["price"] - prs["price"]) > max(1.6 * atr, pls["price"] * 0.03):
                continue
            tr_l = [t for t in troughs if pls["index"] < t["index"] < phead["index"]]
            tr_r = [t for t in troughs if phead["index"] < t["index"] < prs["index"]]
            if not tr_l or not tr_r:
                continue
            tl, tr = min(tr_l, key=lambda t: t["price"]), min(tr_r, key=lambda t: t["price"])
            neckline = round((tl["price"] + tr["price"]) / 2.0, 2)
            head_height = phead["price"] - neckline
            if head_height <= atr:
                continue
            target = round(max(0.05, neckline - head_height), 2)
            stop_loss = round(prs["price"] + 0.5 * atr, 2)
            target_pct = round(((target - neckline) / neckline) * 100, 2)
            stop_loss_pct = round(((stop_loss - neckline) / neckline) * 100, 2)
            rr = round(abs(target_pct) / max(0.1, stop_loss_pct), 2)
            return {
                "id": f"ai-pat-hs-{prs['time']}",
                "pattern_type": "PATTERN_HEAD_AND_SHOULDERS",
                "name": "Head & Shoulders",
                "confidence_pct": 80.0,
                "breakout_type": "BEARISH",
                "neckline_price": neckline,
                "target_price": target,
                "stop_loss_price": stop_loss,
                "target_pct": target_pct,
                "stop_loss_pct": stop_loss_pct,
                "risk_reward_ratio": rr,
                "status": "CONFIRMED_BREAKOUT" if current_price <= neckline + 0.15 * atr else "FORMING",
                "pivots": [
                    {"index": pls["index"], "time": pls["time"], "price": pls["price"], "label": "L Shoulder"},
                    {"index": tl["index"], "time": tl["time"], "price": tl["price"], "label": "L Neck"},
                    {"index": phead["index"], "time": phead["time"], "price": phead["price"], "label": "Head"},
                    {"index": tr["index"], "time": tr["time"], "price": tr["price"], "label": "R Neck"},
                    {"index": prs["index"], "time": prs["time"], "price": prs["price"], "label": "R Shoulder"},
                    {"index": len(df) - 1, "time": current_time, "price": round(min(current_price, neckline), 2), "label": "Neckline Break"},
                    {"index": len(df) + 10, "time": current_time + max(1, prs["time"] - pls["time"]), "price": target, "label": "Target"},
                ],
                "description": f"Head & Shoulders breakdown projecting ₹{target} ({target_pct}%).",
            }
        return None

    def _detect_inverse_head_and_shoulders(
        self, df: pd.DataFrame, pivots: List[Dict[str, Any]], current_price: float, current_time: int, atr: float
    ) -> Optional[Dict[str, Any]]:
        troughs = [p for p in pivots if p["type"] == "TROUGH"]
        peaks = [p for p in pivots if p["type"] == "PEAK"]
        if len(troughs) < 3 or len(peaks) < 2:
            return None

        for i in range(len(troughs) - 1, 1, -1):
            tls, thead, trs = troughs[i - 2], troughs[i - 1], troughs[i]
            if not (thead["price"] < tls["price"] - 0.5 * atr and thead["price"] < trs["price"] - 0.5 * atr):
                continue
            if abs(tls["price"] - trs["price"]) > max(1.6 * atr, tls["price"] * 0.03):
                continue
            pk_l = [p for p in peaks if tls["index"] < p["index"] < thead["index"]]
            pk_r = [p for p in peaks if thead["index"] < p["index"] < trs["index"]]
            if not pk_l or not pk_r:
                continue
            pl, pr = max(pk_l, key=lambda p: p["price"]), max(pk_r, key=lambda p: p["price"])
            neckline = round((pl["price"] + pr["price"]) / 2.0, 2)
            head_depth = neckline - thead["price"]
            if head_depth <= atr:
                continue
            target = round(neckline + head_depth, 2)
            stop_loss = round(trs["price"] - 0.5 * atr, 2)
            target_pct = round(((target - neckline) / neckline) * 100, 2)
            stop_loss_pct = round(((neckline - stop_loss) / neckline) * 100, 2)
            rr = round(target_pct / max(0.1, stop_loss_pct), 2)
            return {
                "id": f"ai-pat-ihs-{trs['time']}",
                "pattern_type": "PATTERN_INVERSE_HEAD_AND_SHOULDERS",
                "name": "Inverse Head & Shoulders",
                "confidence_pct": 81.0,
                "breakout_type": "BULLISH",
                "neckline_price": neckline,
                "target_price": target,
                "stop_loss_price": stop_loss,
                "target_pct": target_pct,
                "stop_loss_pct": stop_loss_pct,
                "risk_reward_ratio": rr,
                "status": "CONFIRMED_BREAKOUT" if current_price >= neckline - 0.15 * atr else "FORMING",
                "pivots": [
                    {"index": tls["index"], "time": tls["time"], "price": tls["price"], "label": "L Shoulder"},
                    {"index": pl["index"], "time": pl["time"], "price": pl["price"], "label": "L Neck"},
                    {"index": thead["index"], "time": thead["time"], "price": thead["price"], "label": "Head"},
                    {"index": pr["index"], "time": pr["time"], "price": pr["price"], "label": "R Neck"},
                    {"index": trs["index"], "time": trs["time"], "price": trs["price"], "label": "R Shoulder"},
                    {"index": len(df) - 1, "time": current_time, "price": round(max(current_price, neckline), 2), "label": "Neckline Break"},
                    {"index": len(df) + 10, "time": current_time + max(1, trs["time"] - tls["time"]), "price": target, "label": "Target"},
                ],
                "description": f"Inverse H&S reversal targeting ₹{target} (+{target_pct}%).",
            }
        return None

    def _detect_bull_flag(
        self, df: pd.DataFrame, current_price: float, current_time: int, atr: float, interval_secs: int = 300
    ) -> Optional[Dict[str, Any]]:
        if len(df) < 18:
            return None
        highs = df["High"].values.astype(np.float64)
        lows = df["Low"].values.astype(np.float64)
        times = df["time"].values if "time" in df.columns else np.arange(len(df))
        start_idx, peak_idx = len(df) - 15, len(df) - 7
        pole_height = highs[peak_idx] - lows[start_idx]
        if pole_height < max(2.2 * atr, lows[start_idx] * 0.02):
            return None
        flag_highs, flag_lows = highs[peak_idx:], lows[peak_idx:]
        if (np.max(flag_highs) - np.min(flag_lows)) > pole_height * 0.55:
            return None

        breakout_trigger = round(float(highs[peak_idx]), 2)
        target = round(current_price + pole_height, 2)
        stop_loss = round(float(np.min(flag_lows)) - 0.35 * atr, 2)
        target_pct = round(((target - current_price) / current_price) * 100, 2)
        stop_loss_pct = round(((current_price - stop_loss) / current_price) * 100, 2)
        return {
            "id": f"ai-pat-bflag-{int(times[peak_idx])}",
            "pattern_type": "PATTERN_BULL_FLAG",
            "name": "Bull Flag Channel",
            "confidence_pct": 80.0,
            "breakout_type": "BULLISH",
            "neckline_price": breakout_trigger,
            "target_price": target,
            "stop_loss_price": stop_loss,
            "target_pct": target_pct,
            "stop_loss_pct": stop_loss_pct,
            "risk_reward_ratio": round(target_pct / max(0.1, stop_loss_pct), 2),
            "status": "CONFIRMED_BREAKOUT" if current_price >= breakout_trigger - 0.15 * atr else "FORMING",
            "pivots": [
                {"index": start_idx, "time": int(times[start_idx]), "price": round(float(lows[start_idx]), 2), "label": "Pole Base"},
                {"index": peak_idx, "time": int(times[peak_idx]), "price": round(float(highs[peak_idx]), 2), "label": "Pole Peak"},
                {"index": len(df) - 4, "time": int(times[len(df) - 4]), "price": round(float(np.min(flag_lows)), 2), "label": "Flag Low"},
                {"index": len(df) - 1, "time": current_time, "price": round(current_price, 2), "label": "Breakout"},
                {"index": len(df) + 8, "time": current_time + 8 * interval_secs, "price": target, "label": "Target"},
            ],
            "description": f"Bull Flag continuation targeting ₹{target} (+{target_pct}%).",
        }

    def _detect_bear_flag(
        self, df: pd.DataFrame, current_price: float, current_time: int, atr: float, interval_secs: int = 300
    ) -> Optional[Dict[str, Any]]:
        if len(df) < 18:
            return None
        highs = df["High"].values.astype(np.float64)
        lows = df["Low"].values.astype(np.float64)
        times = df["time"].values if "time" in df.columns else np.arange(len(df))
        start_idx, trough_idx = len(df) - 15, len(df) - 7
        pole_drop = highs[start_idx] - lows[trough_idx]
        if pole_drop < max(2.2 * atr, highs[start_idx] * 0.02):
            return None
        flag_highs, flag_lows = highs[trough_idx:], lows[trough_idx:]
        if (np.max(flag_highs) - np.min(flag_lows)) > pole_drop * 0.55:
            return None

        breakdown_trigger = round(float(lows[trough_idx]), 2)
        target = round(max(0.05, current_price - pole_drop), 2)
        stop_loss = round(float(np.max(flag_highs)) + 0.35 * atr, 2)
        target_pct = round(((target - current_price) / current_price) * 100, 2)
        stop_loss_pct = round(((stop_loss - current_price) / current_price) * 100, 2)
        return {
            "id": f"ai-pat-bearflag-{int(times[trough_idx])}",
            "pattern_type": "PATTERN_BEAR_FLAG",
            "name": "Bear Flag Channel",
            "confidence_pct": 79.0,
            "breakout_type": "BEARISH",
            "neckline_price": breakdown_trigger,
            "target_price": target,
            "stop_loss_price": stop_loss,
            "target_pct": target_pct,
            "stop_loss_pct": stop_loss_pct,
            "risk_reward_ratio": round(abs(target_pct) / max(0.1, stop_loss_pct), 2),
            "status": "CONFIRMED_BREAKOUT" if current_price <= breakdown_trigger + 0.15 * atr else "FORMING",
            "pivots": [
                {"index": start_idx, "time": int(times[start_idx]), "price": round(float(highs[start_idx]), 2), "label": "Pole Top"},
                {"index": trough_idx, "time": int(times[trough_idx]), "price": round(float(lows[trough_idx]), 2), "label": "Pole Low"},
                {"index": len(df) - 4, "time": int(times[len(df) - 4]), "price": round(float(np.max(flag_highs)), 2), "label": "Flag High"},
                {"index": len(df) - 1, "time": current_time, "price": round(current_price, 2), "label": "Breakdown"},
                {"index": len(df) + 8, "time": current_time + 8 * interval_secs, "price": target, "label": "Target"},
            ],
            "description": f"Bear Flag continuation targeting ₹{target} ({target_pct}%).",
        }

    def _detect_ascending_triangle(
        self, df: pd.DataFrame, pivots: List[Dict[str, Any]], current_price: float, current_time: int, atr: float, interval_secs: int = 300
    ) -> Optional[Dict[str, Any]]:
        peaks = [p for p in pivots if p["type"] == "PEAK"]
        troughs = [p for p in pivots if p["type"] == "TROUGH"]
        if len(peaks) < 2 or len(troughs) < 2:
            return None
        p1, p2 = peaks[-2], peaks[-1]
        t1, t2 = troughs[-2], troughs[-1]
        if abs(p1["price"] - p2["price"]) > max(atr, p1["price"] * 0.012):
            return None
        if not (t2["price"] > t1["price"] + 0.35 * atr):
            return None
        resistance = round((p1["price"] + p2["price"]) / 2.0, 2)
        base_height = resistance - t1["price"]
        if base_height <= atr:
            return None
        target = round(resistance + base_height, 2)
        stop_loss = round(t2["price"] - 0.35 * atr, 2)
        target_pct = round(((target - resistance) / resistance) * 100, 2)
        stop_loss_pct = round(((resistance - stop_loss) / resistance) * 100, 2)
        return {
            "id": f"ai-pat-asctri-{p2['time']}",
            "pattern_type": "PATTERN_ASCENDING_TRIANGLE",
            "name": "Ascending Triangle",
            "confidence_pct": 80.0,
            "breakout_type": "BULLISH",
            "neckline_price": resistance,
            "target_price": target,
            "stop_loss_price": stop_loss,
            "target_pct": target_pct,
            "stop_loss_pct": stop_loss_pct,
            "risk_reward_ratio": round(target_pct / max(0.1, stop_loss_pct), 2),
            "status": "CONFIRMED_BREAKOUT" if current_price >= resistance - 0.15 * atr else "FORMING",
            "pivots": [
                {"index": t1["index"], "time": t1["time"], "price": t1["price"], "label": "Low 1"},
                {"index": p1["index"], "time": p1["time"], "price": p1["price"], "label": "Resistance 1"},
                {"index": t2["index"], "time": t2["time"], "price": t2["price"], "label": "Higher Low 2"},
                {"index": p2["index"], "time": p2["time"], "price": p2["price"], "label": "Resistance 2"},
                {"index": len(df) - 1, "time": current_time, "price": round(current_price, 2), "label": "Breakout"},
                {"index": len(df) + 8, "time": current_time + 8 * interval_secs, "price": target, "label": "Target"},
            ],
            "description": f"Ascending Triangle testing ₹{resistance} resistance with ₹{target} target.",
        }

    def _detect_descending_triangle(
        self, df: pd.DataFrame, pivots: List[Dict[str, Any]], current_price: float, current_time: int, atr: float, interval_secs: int = 300
    ) -> Optional[Dict[str, Any]]:
        peaks = [p for p in pivots if p["type"] == "PEAK"]
        troughs = [p for p in pivots if p["type"] == "TROUGH"]
        if len(peaks) < 2 or len(troughs) < 2:
            return None
        p1, p2 = peaks[-2], peaks[-1]
        t1, t2 = troughs[-2], troughs[-1]
        if abs(t1["price"] - t2["price"]) > max(atr, t1["price"] * 0.012):
            return None
        if not (p2["price"] < p1["price"] - 0.35 * atr):
            return None
        support = round((t1["price"] + t2["price"]) / 2.0, 2)
        base_height = p1["price"] - support
        if base_height <= atr:
            return None
        target = round(max(0.05, support - base_height), 2)
        stop_loss = round(p2["price"] + 0.35 * atr, 2)
        target_pct = round(((target - support) / support) * 100, 2)
        stop_loss_pct = round(((stop_loss - support) / support) * 100, 2)
        return {
            "id": f"ai-pat-desctri-{t2['time']}",
            "pattern_type": "PATTERN_DESCENDING_TRIANGLE",
            "name": "Descending Triangle",
            "confidence_pct": 79.0,
            "breakout_type": "BEARISH",
            "neckline_price": support,
            "target_price": target,
            "stop_loss_price": stop_loss,
            "target_pct": target_pct,
            "stop_loss_pct": stop_loss_pct,
            "risk_reward_ratio": round(abs(target_pct) / max(0.1, stop_loss_pct), 2),
            "status": "CONFIRMED_BREAKOUT" if current_price <= support + 0.15 * atr else "FORMING",
            "pivots": [
                {"index": p1["index"], "time": p1["time"], "price": p1["price"], "label": "High 1"},
                {"index": t1["index"], "time": t1["time"], "price": t1["price"], "label": "Support 1"},
                {"index": p2["index"], "time": p2["time"], "price": p2["price"], "label": "Lower High 2"},
                {"index": t2["index"], "time": t2["time"], "price": t2["price"], "label": "Support 2"},
                {"index": len(df) - 1, "time": current_time, "price": round(current_price, 2), "label": "Breakdown"},
                {"index": len(df) + 8, "time": current_time + 8 * interval_secs, "price": target, "label": "Target"},
            ],
            "description": f"Descending Triangle pressing ₹{support} support targeting ₹{target}.",
        }

    def _detect_symmetrical_triangle(
        self, df: pd.DataFrame, pivots: List[Dict[str, Any]], current_price: float, current_time: int, atr: float, interval_secs: int = 300
    ) -> Optional[Dict[str, Any]]:
        peaks = [p for p in pivots if p["type"] == "PEAK"]
        troughs = [p for p in pivots if p["type"] == "TROUGH"]
        if len(peaks) < 2 or len(troughs) < 2:
            return None
        p1, p2 = peaks[-2], peaks[-1]
        t1, t2 = troughs[-2], troughs[-1]
        if not (p2["price"] < p1["price"] - 0.3 * atr and t2["price"] > t1["price"] + 0.3 * atr):
            return None
        apex_mid = round((p2["price"] + t2["price"]) / 2.0, 2)
        base_height = max(p1["price"] - t1["price"], atr)
        is_bull = current_price >= apex_mid
        if is_bull:
            target = round(p2["price"] + 0.75 * base_height, 2)
            stop_loss = round(t2["price"] - 0.35 * atr, 2)
            breakout_type = "BULLISH"
            trig = p2["price"]
            status = "CONFIRMED_BREAKOUT" if current_price >= p2["price"] - 0.1 * atr else "FORMING"
        else:
            target = round(max(0.05, t2["price"] - 0.75 * base_height), 2)
            stop_loss = round(p2["price"] + 0.35 * atr, 2)
            breakout_type = "BEARISH"
            trig = t2["price"]
            status = "CONFIRMED_BREAKOUT" if current_price <= t2["price"] + 0.1 * atr else "FORMING"

        target_pct = round(((target - trig) / max(1e-6, trig)) * 100, 2)
        stop_loss_pct = round((abs(stop_loss - trig) / max(1e-6, trig)) * 100, 2)
        return {
            "id": f"ai-pat-symtri-{max(p2['time'], t2['time'])}",
            "pattern_type": "PATTERN_SYMMETRICAL_TRIANGLE",
            "name": "Symmetrical Triangle",
            "confidence_pct": 76.0,
            "breakout_type": breakout_type,
            "neckline_price": round(trig, 2),
            "target_price": target,
            "stop_loss_price": stop_loss,
            "target_pct": target_pct,
            "stop_loss_pct": stop_loss_pct,
            "risk_reward_ratio": round(abs(target_pct) / max(0.1, stop_loss_pct), 2),
            "status": status,
            "pivots": [
                {"index": p1["index"], "time": p1["time"], "price": p1["price"], "label": "High 1"},
                {"index": t1["index"], "time": t1["time"], "price": t1["price"], "label": "Low 1"},
                {"index": p2["index"], "time": p2["time"], "price": p2["price"], "label": "Lower High"},
                {"index": t2["index"], "time": t2["time"], "price": t2["price"], "label": "Higher Low"},
                {"index": len(df) - 1, "time": current_time, "price": round(current_price, 2), "label": "Apex Test"},
            ],
            "description": f"Symmetrical Triangle volatility contraction projecting {breakout_type.lower()} move to ₹{target}.",
        }

    def _detect_cup_and_handle(
        self, df: pd.DataFrame, pivots: List[Dict[str, Any]], current_price: float, current_time: int, atr: float, interval_secs: int = 300
    ) -> Optional[Dict[str, Any]]:
        peaks = [p for p in pivots if p["type"] == "PEAK"]
        troughs = [p for p in pivots if p["type"] == "TROUGH"]
        if len(peaks) < 2 or len(troughs) < 2:
            return None

        left_lip, right_lip = peaks[-2], peaks[-1]
        if right_lip["index"] - left_lip["index"] < 8:
            return None
        if abs(left_lip["price"] - right_lip["price"]) > max(1.8 * atr, left_lip["price"] * 0.03):
            return None
        cup_bottoms = [t for t in troughs if left_lip["index"] < t["index"] < right_lip["index"]]
        if not cup_bottoms:
            return None
        cup_low = min(cup_bottoms, key=lambda t: t["price"])
        rim = round(max(left_lip["price"], right_lip["price"]), 2)
        depth = rim - cup_low["price"]
        if depth < 2.0 * atr:
            return None

        handle_troughs = [t for t in troughs if t["index"] > right_lip["index"]]
        handle_low = handle_troughs[-1]["price"] if handle_troughs else float(np.min(df["Low"].iloc[right_lip["index"]:]))
        if rim - handle_low > 0.42 * depth or handle_low <= cup_low["price"]:
            return None

        target = round(rim + depth, 2)
        stop_loss = round(handle_low - 0.35 * atr, 2)
        target_pct = round(((target - rim) / rim) * 100, 2)
        stop_loss_pct = round(((rim - stop_loss) / rim) * 100, 2)
        return {
            "id": f"ai-pat-cup-{right_lip['time']}",
            "pattern_type": "PATTERN_CUP_AND_HANDLE",
            "name": "Cup & Handle",
            "confidence_pct": 82.0,
            "breakout_type": "BULLISH",
            "neckline_price": rim,
            "target_price": target,
            "stop_loss_price": stop_loss,
            "target_pct": target_pct,
            "stop_loss_pct": stop_loss_pct,
            "risk_reward_ratio": round(target_pct / max(0.1, stop_loss_pct), 2),
            "status": "CONFIRMED_BREAKOUT" if current_price >= rim - 0.15 * atr else "FORMING",
            "pivots": [
                {"index": left_lip["index"], "time": left_lip["time"], "price": left_lip["price"], "label": "Left Rim"},
                {"index": cup_low["index"], "time": cup_low["time"], "price": cup_low["price"], "label": "Cup Bottom"},
                {"index": right_lip["index"], "time": right_lip["time"], "price": right_lip["price"], "label": "Right Rim"},
                {"index": len(df) - 1, "time": current_time, "price": round(current_price, 2), "label": "Handle Test"},
                {"index": len(df) + 10, "time": current_time + 10 * interval_secs, "price": target, "label": "Target"},
            ],
            "description": f"Cup & Handle breakout setup above ₹{rim} rim targeting ₹{target} (+{target_pct}%).",
        }


def calibrate_patterns_over_history(
    data_cache_dir: str = DATA_CACHE_DIR,
    window_bars: int = 90,
    horizon_bars: int = 20,
    step_bars: int = 10,
    max_symbols: int = 25,
) -> Dict[str, Dict[str, Any]]:
    """
    Runs sliding-window historical evaluation across 15 years of corporate-action-adjusted CSVs
    to empirically calibrate win rates & realized risk-reward per pattern type.
    """
    detector = ChartPatternDetector()
    detector._calibration = {}
    csv_files = sorted(glob.glob(os.path.join(data_cache_dir, "*-EQ.csv")))[:max_symbols]
    if not csv_files:
        csv_files = sorted(glob.glob(os.path.join(data_cache_dir, "*.csv")))[:max_symbols]

    stats: Dict[str, Dict[str, Any]] = {}
    for fp in csv_files:
        try:
            df = pd.read_csv(fp)
            if not {"Open", "High", "Low", "Close"}.issubset(df.columns) or len(df) < window_bars + horizon_bars + 5:
                continue
            df = df.dropna(subset=["Open", "High", "Low", "Close"]).reset_index(drop=True)
            df["time"] = np.arange(len(df), dtype=np.int64) * 86400
            closes = df["Close"].values.astype(np.float64)
            highs = df["High"].values.astype(np.float64)
            lows = df["Low"].values.astype(np.float64)

            last_fired: Dict[str, int] = {}
            for end_idx in range(window_bars, len(df) - horizon_bars, step_bars):
                sub = df.iloc[end_idx - window_bars : end_idx].reset_index(drop=True)
                pats = detector.detect_patterns(sub, symbol=os.path.basename(fp))
                for p in pats:
                    if p.get("status") != "CONFIRMED_BREAKOUT":
                        continue
                    ptype = str(p["pattern_type"])
                    if end_idx - last_fired.get(ptype, -999) < horizon_bars:
                        continue
                    last_fired[ptype] = end_idx

                    entry = float(closes[end_idx - 1])
                    tgt = float(p["target_price"])
                    sl = float(p["stop_loss_price"])
                    bull = p["breakout_type"] == "BULLISH"

                    fut_h = highs[end_idx : end_idx + horizon_bars]
                    fut_l = lows[end_idx : end_idx + horizon_bars]
                    fut_end = float(closes[end_idx + horizon_bars - 1])

                    win = False
                    if bull:
                        hit_tgt = int(np.argmax(fut_h >= tgt)) if np.any(fut_h >= tgt) else 999
                        hit_sl = int(np.argmax(fut_l <= sl)) if np.any(fut_l <= sl) else 999
                        win = (hit_tgt < hit_sl) or (hit_tgt == 999 and hit_sl == 999 and fut_end > entry)
                        ret = (fut_end - entry) / max(1e-6, entry)
                    else:
                        hit_tgt = int(np.argmax(fut_l <= tgt)) if np.any(fut_l <= tgt) else 999
                        hit_sl = int(np.argmax(fut_h >= sl)) if np.any(fut_h >= sl) else 999
                        win = (hit_tgt < hit_sl) or (hit_tgt == 999 and hit_sl == 999 and fut_end < entry)
                        ret = (entry - fut_end) / max(1e-6, entry)

                    rec = stats.setdefault(ptype, {"samples": 0, "wins": 0, "rets": []})
                    rec["samples"] += 1
                    if win:
                        rec["wins"] += 1
                    rec["rets"].append(ret)
        except Exception as exc:
            logger.debug(f"Calibration skip on {fp}: {exc}")

    calibrated: Dict[str, Dict[str, Any]] = {}
    for ptype, rec in stats.items():
        n_s = int(rec["samples"])
        w_rate = round((rec["wins"] / max(1, n_s)) * 100.0, 2)
        mean_ret = round(float(np.mean(rec["rets"])) * 100.0, 2) if rec["rets"] else 0.0
        calibrated[ptype] = {
            "sample_count": n_s,
            "historical_win_rate": w_rate,
            "avg_20d_favorable_return_pct": mean_ret,
            "horizon_bars": horizon_bars,
            "calibrated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }

    os.makedirs(CHECKPOINTS_DIR, exist_ok=True)
    with open(PATTERN_CALIBRATION_PATH, "w", encoding="utf-8") as fh:
        json.dump(calibrated, fh, indent=2)
    logger.info(f"Pattern calibration saved ({len(calibrated)} pattern classes) -> {PATTERN_CALIBRATION_PATH}")
    return calibrated


pattern_detector_engine = ChartPatternDetector()

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    res = calibrate_patterns_over_history(max_symbols=30, step_bars=8)
    print(json.dumps(res, indent=2))
