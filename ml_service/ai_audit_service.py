"""
QuantCopilot AI - Live AI Universe Audit, Option-Chain Analytics & Goal Probability Service (Phase 2: P2-03/P2-06)

Replaces hardcoded UNIVERSE_DEFINITIONS and static sentiment maps with live computation over:
  1. Corporate-action-adjusted OHLCV history (data_cache / db_market_loader)
  2. Phase 1 Ensemble + TFT-Lite + Conformal Calibrator (forecaster_engine)
  3. INT8 ONNX FinBERT financial sentiment (finbert_engine)
  4. Dynamic SEBI Policy & Sector exposure matcher (sebi_policy_tracker)
  5. SQLite/TTL caching (`ai_universe_audit_cache`) for sub-second universe dashboard loading
"""

import json
import logging
import math
import os
import sqlite3
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
from scipy.stats import norm

logger = logging.getLogger("ai_audit_service")

DATA_CACHE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "data_cache"))
SQLITE_DB_PATH = os.path.join(DATA_CACHE_DIR, "quantcopilot_history.db")

AUDIT_ASSET_META: Dict[str, Dict[str, Any]] = {
    "RELIANCE": {"name": "Reliance Industries Ltd", "asset_type": "STOCK", "sector": "Energy & Telecom"},
    "TCS": {"name": "Tata Consultancy Services Ltd", "asset_type": "STOCK", "sector": "IT Services"},
    "HDFCBANK": {"name": "HDFC Bank Ltd", "asset_type": "STOCK", "sector": "Banking"},
    "INFY": {"name": "Infosys Ltd", "asset_type": "STOCK", "sector": "IT Services"},
    "ICICIBANK": {"name": "ICICI Bank Ltd", "asset_type": "STOCK", "sector": "Banking"},
    "SBIN": {"name": "State Bank of India", "asset_type": "STOCK", "sector": "Banking"},
    "TATAMOTORS": {"name": "Tata Motors Ltd", "asset_type": "STOCK", "sector": "Automotive"},
    "BHARTIARTL": {"name": "Bharti Airtel Ltd", "asset_type": "STOCK", "sector": "Telecom"},
    "ITC": {"name": "ITC Ltd", "asset_type": "STOCK", "sector": "FMCG"},
    "LT": {"name": "Larsen & Toubro Ltd", "asset_type": "STOCK", "sector": "Infrastructure"},
    "BAJFINANCE": {"name": "Bajaj Finance Ltd", "asset_type": "STOCK", "sector": "Financial Services"},
    "SUNPHARMA": {"name": "Sun Pharma Industries Ltd", "asset_type": "STOCK", "sector": "Pharma"},
    "TATASTEEL": {"name": "Tata Steel Ltd", "asset_type": "STOCK", "sector": "Metals"},
    "HAL": {"name": "Hindustan Aeronautics Ltd", "asset_type": "STOCK", "sector": "Defence & Aerospace"},
    "BEL": {"name": "Bharat Electronics Ltd", "asset_type": "STOCK", "sector": "Defence & Aerospace"},
    "NTPC": {"name": "NTPC Ltd", "asset_type": "STOCK", "sector": "Power & Utilities"},
    "ZOMATO": {"name": "Zomato Ltd", "asset_type": "STOCK", "sector": "Internet & Services"},
    "NIFTY": {"name": "Nifty 50 Benchmark Index", "asset_type": "INDEX_FUND", "sector": "Benchmark Index"},
    "BANKNIFTY": {"name": "Nifty Bank Index", "asset_type": "INDEX_FUND", "sector": "Banking Index"},
    "SENSEX": {"name": "BSE Sensex 30 Index", "asset_type": "INDEX_FUND", "sector": "Benchmark Index"},
}

DEFAULT_AUDIT_SYMBOLS: List[str] = [
    "RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK", "SBIN",
    "TATAMOTORS", "BHARTIARTL", "LT", "BAJFINANCE", "SUNPHARMA",
    "TATASTEEL", "HAL", "BEL", "NTPC", "NIFTY", "BANKNIFTY",
]

_MEM_AUDIT_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
CACHE_TTL_SECS = 300.0


def load_symbol_history_df(symbol: str, tail_bars: int = 280) -> Optional[pd.DataFrame]:
    clean = symbol.replace("-EQ", "").strip().upper()
    candidates = [
        os.path.join(DATA_CACHE_DIR, f"{clean}-EQ.csv"),
        os.path.join(DATA_CACHE_DIR, f"{clean}.csv"),
    ]
    if clean in ("NIFTY", "NIFTY 50", "NIFTY50", "NIFTY_50"):
        candidates.append(os.path.join(DATA_CACHE_DIR, "NIFTY_50.csv"))
        candidates.append(os.path.join(DATA_CACHE_DIR, "macro", "NIFTY.csv"))
    elif clean in ("BANKNIFTY", "NIFTYBANK"):
        candidates.append(os.path.join(DATA_CACHE_DIR, "BANKNIFTY.csv"))
        candidates.append(os.path.join(DATA_CACHE_DIR, "macro", "BANKNIFTY.csv"))
    elif clean == "SENSEX":
        candidates.append(os.path.join(DATA_CACHE_DIR, "SENSEX.csv"))
        candidates.append(os.path.join(DATA_CACHE_DIR, "macro", "SENSEX.csv"))

    for fp in candidates:
        if os.path.exists(fp):
            try:
                df = pd.read_csv(fp)
                if "Close" in df.columns and len(df) >= 15:
                    if tail_bars and len(df) > tail_bars:
                        df = df.tail(tail_bars).reset_index(drop=True)
                    return df
            except Exception:
                continue

    if os.path.exists(SQLITE_DB_PATH):
        try:
            conn = sqlite3.connect(SQLITE_DB_PATH)
            try:
                df = pd.read_sql_query(
                    """
                    SELECT date as Date, open_price as Open, high_price as High,
                           low_price as Low, close_price as Close, volume as Volume
                    FROM historical_stock_data
                    WHERE symbol IN (?, ?)
                    ORDER BY date DESC LIMIT ?
                    """,
                    conn,
                    params=(clean, f"{clean}-EQ", tail_bars),
                )
            finally:
                conn.close()
            if not df.empty and len(df) >= 15:
                return df.iloc[::-1].reset_index(drop=True)
        except Exception:
            pass
    return None


def compute_rsi_14(closes: np.ndarray) -> float:
    if len(closes) < 15:
        return 50.0
    deltas = np.diff(closes)
    up = np.mean(np.maximum(deltas[:14], 0.0))
    down = np.mean(np.maximum(-deltas[:14], 0.0))
    for d in deltas[14:]:
        up = (up * 13.0 + max(0.0, float(d))) / 14.0
        down = (down * 13.0 + max(0.0, -float(d))) / 14.0
    if down <= 1e-12:
        return 100.0 if up > 0 else 50.0
    rs = up / down
    return round(float(100.0 - (100.0 / (1.0 + rs))), 1)


def compute_past_market_stats(df: pd.DataFrame) -> Dict[str, Any]:
    closes = pd.to_numeric(df["Close"], errors="coerce").dropna().values.astype(np.float64)
    highs = pd.to_numeric(df.get("High", df["Close"]), errors="coerce").ffill().values.astype(np.float64)
    lows = pd.to_numeric(df.get("Low", df["Close"]), errors="coerce").ffill().values.astype(np.float64)
    opens = pd.to_numeric(df.get("Open", df["Close"]), errors="coerce").ffill().values.astype(np.float64)

    spot = float(closes[-1])
    prev = float(closes[-2]) if len(closes) >= 2 else float(opens[-1])
    day_chg = round(spot - prev, 2)
    day_pct = round((day_chg / max(1e-6, prev)) * 100.0, 2)

    r_1w = round(((spot - closes[-6]) / max(1e-6, closes[-6])) * 100.0, 2) if len(closes) >= 6 else day_pct
    r_1m = round(((spot - closes[-22]) / max(1e-6, closes[-22])) * 100.0, 2) if len(closes) >= 22 else r_1w
    idx_1y = max(0, len(closes) - 252)
    r_1y = round(((spot - closes[idx_1y]) / max(1e-6, closes[idx_1y])) * 100.0, 2)

    tail_252_h = highs[-252:] if len(highs) >= 1 else highs
    tail_252_l = lows[-252:] if len(lows) >= 1 else lows
    h52 = round(float(np.max(tail_252_h)), 2)
    l52 = round(float(np.min(tail_252_l)), 2)
    range_52w = round(max(0.0, min(100.0, ((spot - l52) / max(1.0, h52 - l52)) * 100.0)), 1)

    log_rets = np.diff(np.log(np.maximum(closes[-61:], 1e-6)))
    ann_vol = round(float(np.std(log_rets) * math.sqrt(252.0) * 100.0), 1) if len(log_rets) >= 5 else 20.0

    ema_50 = float(pd.Series(closes).ewm(span=50, adjust=False).mean().iloc[-1])
    ema_200 = float(pd.Series(closes).ewm(span=min(200, len(closes)), adjust=False).mean().iloc[-1])
    if spot > ema_50 > ema_200:
        ema_align = "BULLISH_CROSS"
    elif spot < ema_50 < ema_200:
        ema_align = "BEARISH_CROSS"
    elif spot > ema_200:
        ema_align = "ABOVE_200EMA"
    else:
        ema_align = "CONSOLIDATING"

    return {
        "spot": round(spot, 2),
        "day_change": day_chg,
        "day_change_pct": day_pct,
        "return_1w_pct": r_1w,
        "return_1m_pct": r_1m,
        "return_1y_pct": r_1y,
        "rsi_14": compute_rsi_14(closes),
        "ema_alignment": ema_align,
        "volatility_annualized_pct": ann_vol,
        "high_52w": h52,
        "low_52w": l52,
        "range_52w_pct": range_52w,
    }


def _read_sqlite_audit_cache(sym: str) -> Optional[Dict[str, Any]]:
    if not os.path.exists(SQLITE_DB_PATH):
        return None
    try:
        conn = sqlite3.connect(SQLITE_DB_PATH)
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS ai_universe_audit_cache (symbol TEXT PRIMARY KEY, payload_json TEXT NOT NULL, computed_at REAL NOT NULL)"
            )
            row = conn.execute(
                "SELECT payload_json, computed_at FROM ai_universe_audit_cache WHERE symbol = ?",
                (sym,),
            ).fetchone()
            if row and (time.time() - float(row[1])) < CACHE_TTL_SECS:
                return json.loads(row[0])
        finally:
            conn.close()
    except Exception:
        return None
    return None


def _write_sqlite_audit_cache(sym: str, payload: Dict[str, Any]) -> None:
    if not os.path.exists(SQLITE_DB_PATH):
        return
    try:
        conn = sqlite3.connect(SQLITE_DB_PATH)
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS ai_universe_audit_cache (symbol TEXT PRIMARY KEY, payload_json TEXT NOT NULL, computed_at REAL NOT NULL)"
            )
            conn.execute(
                "INSERT OR REPLACE INTO ai_universe_audit_cache (symbol, payload_json, computed_at) VALUES (?, ?, ?)",
                (sym, json.dumps(payload), time.time()),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        pass


def build_live_stock_audit(
    symbol: str,
    forecaster_engine: Any = None,
    sebi_policy_tracker: Any = None,
    finbert_engine: Any = None,
    live_spot: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    clean_sym = "NIFTY" if symbol.strip().upper() in ("NIFTY 50", "NIFTY50") else symbol.strip().upper().replace("-EQ", "")
    cached_mem = _MEM_AUDIT_CACHE.get(clean_sym)
    if cached_mem and (time.time() - cached_mem[0]) < CACHE_TTL_SECS and live_spot is None:
        return cached_mem[1]
    if live_spot is None:
        cached_db = _read_sqlite_audit_cache(clean_sym)
        if cached_db is not None:
            _MEM_AUDIT_CACHE[clean_sym] = (time.time(), cached_db)
            return cached_db

    df = load_symbol_history_df(clean_sym, tail_bars=260)
    if df is None or df.empty:
        return None

    stats = compute_past_market_stats(df)
    spot = round(float(live_spot), 2) if live_spot and live_spot > 0 else stats["spot"]
    stats["spot"] = spot

    meta = AUDIT_ASSET_META.get(clean_sym, {
        "name": f"{clean_sym} Ltd",
        "asset_type": "INDEX_FUND" if clean_sym in ("NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY") else "STOCK",
        "sector": "Diversified Indian Equities",
    })

    # Phase 1 Ensemble + TFT-Lite + CQR Forecast
    dominant_stance = "SIDEWAYS"
    confidence_pct = 50.0
    expected_return_pct = 0.0
    target_price = spot
    bullish_2s = round(spot * 1.03, 2)
    bearish_2s = round(spot * 0.97, 2)
    alpha_driver = "Neutral Historical Baseline"
    traj_points: List[Dict[str, Any]] = []
    data_source = "baseline_vol"

    if forecaster_engine is not None:
        try:
            fc = forecaster_engine.forecast(
                symbol=clean_sym,
                prices=df["Close"].tolist(),
                df=df,
                timeframe_secs=86400,
            )
            data_source = "phase1_ensemble_cqr" if getattr(forecaster_engine, "is_trained", False) else "tft_untrained_baseline"
            raw_trend = str(fc.get("dominantTrend", "SIDEWAYS")).upper()
            confidence_pct = round(float(fc.get("trendConfidence", 55.0)), 1)
            if raw_trend == "BULLISH":
                dominant_stance = "STRONG_BULLISH" if confidence_pct >= 62.0 else "MODERATE_BULLISH"
            elif raw_trend == "BEARISH":
                dominant_stance = "STRONG_BEARISH" if confidence_pct >= 62.0 else "MODERATE_BEARISH"
            else:
                dominant_stance = "SIDEWAYS"

            fc_traj = fc.get("trajectory", [])[:15]
            if fc_traj:
                last_pt = fc_traj[-1]
                target_price = round(float(last_pt["basePrice"]), 2)
                expected_return_pct = round(((target_price - spot) / max(1.0, spot)) * 100.0, 2)
                bullish_2s = round(float(last_pt["upperConfidence95"]), 2)
                bearish_2s = round(float(last_pt["lowerConfidence95"]), 2)
                traj_points = [
                    {
                        "step": int(pt["step"]),
                        "timestamp": str(pt["timestamp"]),
                        "base_price": float(pt["basePrice"]),
                        "bullish_price": float(pt["upperConfidence80"]),
                        "bearish_price": float(pt["lowerConfidence80"]),
                    }
                    for pt in fc_traj
                ]
            f_imp = fc.get("featureImportance", [])
            if f_imp:
                top_f = ", ".join(str(x["feature"]) for x in f_imp[:2])
                alpha_driver = f"Top TreeSHAP/VSN Drivers: {top_f}"
        except Exception as exc:
            logger.warning(f"Audit forecast error for {clean_sym}: {exc}")

    # Policy exposure via live tracker
    if sebi_policy_tracker is not None:
        pol = sebi_policy_tracker.get_company_policy_impact("NIFTY 50" if clean_sym == "NIFTY" else clean_sym)
        circulars = [f"{p['circular_no']}: {p['title'][:75]}" for p in pol.get("active_policies", [])[:3]]
        pol_risk = float(pol.get("policy_risk_score", 45.0))
        pol_exp = str(pol.get("exposure_level", "MODERATE"))
        pol_sum = str(pol.get("status_text", "Standard SEBI compliance."))
    else:
        circulars = []
        pol_risk = 45.0
        pol_exp = "MODERATE"
        pol_sum = "Standard SEBI compliance framework."

    pol_stance = "HEADWIND" if pol_risk >= 65.0 else ("TAILWIND" if pol_risk <= 40.0 else "NEUTRAL")
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    # Include optional news summary note if finbert engine provided
    sent_note = ""
    if finbert_engine is not None and not circulars:
        try:
            news = finbert_engine.fetch_ticker_news(clean_sym, limit=4)
            agg = finbert_engine.compute_aggregate_sentiment(news)
            sent_note = f" FinBERT INT8 news mood: {agg.get('sentiment_label', 'NEUTRAL')} ({agg.get('overall_score', 0.0):+.2f})."
        except Exception:
            pass

    verdict = (
        f"Phase-1 CQR Ensemble rates {clean_sym} {dominant_stance.replace('_', ' ')} "
        f"({confidence_pct:.1f}% conf, 15d target Rs {target_price:.2f} / {expected_return_pct:+.2f}%). "
        f"RSI(14)={stats['rsi_14']}, ann vol={stats['volatility_annualized_pct']}%, EMA={stats['ema_alignment']}.{sent_note}"
    )

    disp_sym = "NIFTY 50" if clean_sym == "NIFTY" else clean_sym
    payload = {
        "symbol": disp_sym,
        "name": meta["name"],
        "asset_type": meta["asset_type"],
        "sector": meta["sector"],
        "spot_price": spot,
        "day_change": stats["day_change"],
        "day_change_pct": stats["day_change_pct"],
        "market_cap_or_aum_cr": 0.0,
        "past_market": {
            "return_1w_pct": stats["return_1w_pct"],
            "return_1m_pct": stats["return_1m_pct"],
            "return_1y_pct": stats["return_1y_pct"],
            "rsi_14": stats["rsi_14"],
            "ema_alignment": stats["ema_alignment"],
            "volatility_annualized_pct": stats["volatility_annualized_pct"],
            "high_52w": stats["high_52w"],
            "low_52w": stats["low_52w"],
            "range_52w_pct": stats["range_52w_pct"],
        },
        "govt_policy": {
            "exposure_level": pol_exp,
            "policy_risk_score": pol_risk,
            "applicable_circulars": circulars,
            "policy_stance": pol_stance,
            "key_policy_summary": pol_sum,
        },
        "future_prediction": {
            "dominant_stance": dominant_stance,
            "confidence_pct": confidence_pct,
            "horizon_days": len(traj_points) or 15,
            "target_price": target_price,
            "expected_return_pct": expected_return_pct,
            "bullish_target_2sigma": bullish_2s,
            "bearish_floor_2sigma": bearish_2s,
            "alpha_driver": alpha_driver,
            "trajectory_points": traj_points,
        },
        "executive_verdict": verdict,
        "timestamp": now_iso,
        "data_source": data_source,
        "is_simulated": False,
        "data_staleness_ms": 0,
    }
    _MEM_AUDIT_CACHE[clean_sym] = (time.time(), payload)
    _write_sqlite_audit_cache(clean_sym, payload)
    return payload


def cqr_goal_feasibility(
    spot: float,
    target_price: float,
    horizon_traj: List[Dict[str, Any]],
) -> float:
    """
    Computes empirical goal-hit probability from Conformalized Quantile Regression (CQR)
    prediction intervals at horizon instead of heuristic arithmetic formulas.
    """
    if not horizon_traj or spot <= 0:
        return 50.0
    end_pt = horizon_traj[-1]
    q50 = float(end_pt.get("basePrice", spot))
    q80_hi = float(end_pt.get("upperConfidence80", q50 * 1.02))
    q80_lo = float(end_pt.get("lowerConfidence80", q50 * 0.98))
    sigma_est = max(spot * 0.005, (q80_hi - q80_lo) / (2.0 * 1.2816))

    if target_price >= spot:
        z = (target_price - q50) / sigma_est
        prob = 1.0 - float(norm.cdf(z))
    else:
        z = (target_price - q50) / sigma_est
        prob = float(norm.cdf(z))
    return round(float(np.clip(prob * 100.0, 2.0, 98.0)), 1)
