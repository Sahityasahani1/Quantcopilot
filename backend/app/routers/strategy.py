import asyncio
import os
import sys
import json
import time
import math
import sqlite3
import pandas as pd
import numpy as np
from typing import List, Optional, Dict, Any, Tuple
from fastapi import APIRouter, Depends, HTTPException, Body

from app.schemas import (
    DRLAgentSignalResponseSchema,
    DRLBacktestRequestSchema,
    DRLBacktestResponseSchema,
    DRLTradeLogSchema,
    DeepForecastResponseSchema,
    DeepForecastPointSchema,
    FeatureAttentionItemSchema
)

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..")))
try:
    from ml_service.drl_policy import drl_engine
    from ml_service.deep_forecaster import forecaster_engine
    from ml_service.db_loader import db_market_loader
except ImportError as err:
    print(f"Warning: ML imports error in strategy.py: {err}")
    drl_engine = None
    forecaster_engine = None
    db_market_loader = None

router: APIRouter = APIRouter(prefix="/strategy", tags=["Deep Learning & Strategy Lab"])

from app.config import settings
from app.services import ml_client
from ml_service.ai_audit_service import SQLITE_DB_PATH, load_symbol_history_df

def resolve_db_symbols(symbol: str) -> List[str]:
    """Generates candidate symbol names for database matching."""
    s = symbol.strip().upper()
    candidates = [
        s,
        s.replace(" ", "_"),
        s.replace("_", " "),
        s.replace("-EQ", ""),
        f"{s}-EQ",
        s.replace(".NS", ""),
        s.replace(".BO", "")
    ]
    seen = set()
    return [c for c in candidates if not (c in seen or seen.add(c))]

def get_symbol_dataframe_and_prices(symbol: str, count: int = 150) -> Tuple[Optional[pd.DataFrame], List[float], float]:
    """
    Retrieves authentic historical DataFrame and prices from PostgreSQL/SQLite/CSV,
    or falls back dynamically to yfinance with caching.
    """
    clean_sym = symbol.strip().upper()
    candidates = resolve_db_symbols(clean_sym)
    
    # 1. Query unified loader
    if db_market_loader is not None:
        try:
            dfs = db_market_loader.load_market_history(candidates)
            for cand in candidates:
                if cand in dfs and not dfs[cand].empty:
                    df = dfs[cand].tail(count).reset_index(drop=True)
                    if "Close" in df.columns and len(df) >= 15:
                        prices = [float(p) for p in df["Close"].tolist()]
                        spot = prices[-1]
                        return df, prices, spot
        except Exception as e:
            print(f"db_market_loader lookup error for {symbol}: {e}")

    # 2. Query SQLite directly
    if os.path.exists(SQLITE_DB_PATH):
        try:
            conn = sqlite3.connect(SQLITE_DB_PATH)
            query = """
            SELECT date as Date, open_price as Open, high_price as High, low_price as Low,
                   close_price as Close, avg_price as AvgPrice, volume as Volume,
                   delivery_qty as DelivQty, delivery_pct as DelivPct, trades_count as Trades
            FROM historical_stock_data
            WHERE symbol IN (SELECT value FROM json_each(?))
            ORDER BY date ASC
            """
            raw_df = pd.read_sql_query(query, conn, params=(json.dumps(candidates),))
            conn.close()
            if not raw_df.empty and len(raw_df) >= 15:
                df = raw_df.tail(count).reset_index(drop=True)
                prices = [float(p) for p in df["Close"].tolist()]
                spot = prices[-1]
                return df, prices, spot
        except Exception as e:
            print(f"Direct SQLite lookup error for {symbol}: {e}")

    # 3. Local verified CSV cache fallback
    df_csv = load_symbol_history_df(clean_sym, tail_bars=count)
    if df_csv is not None and not df_csv.empty and "Close" in df_csv.columns and len(df_csv) >= 15:
        prices = [float(p) for p in df_csv["Close"].tolist()]
        return df_csv, prices, prices[-1]

    # 4. Dynamic Yahoo Finance fetch (zero synthetic sine-wave OHLCV)
    try:
        import yfinance as yf
        yf_symbol = f"{clean_sym.replace('_', '')}.NS" if not clean_sym.endswith((".NS", ".BO")) else clean_sym
        yf_df = yf.download(yf_symbol, period="6mo", interval="1d", progress=False)
        if (yf_df is None or yf_df.empty) and clean_sym in ("NIFTY 50", "NIFTY50"):
            yf_df = yf.download("^NSEI", period="6mo", interval="1d", progress=False)
        elif (yf_df is None or yf_df.empty) and clean_sym == "BANKNIFTY":
            yf_df = yf.download("^NSEBANK", period="6mo", interval="1d", progress=False)
        if yf_df is not None and not yf_df.empty and len(yf_df) >= 15:
            if isinstance(yf_df.columns, pd.MultiIndex):
                yf_df.columns = [col[0] for col in yf_df.columns]
            yf_df = yf_df.reset_index()
            rename_map = {"Date": "Date", "Open": "Open", "High": "High", "Low": "Low", "Close": "Close", "Volume": "Volume"}
            yf_df = yf_df.rename(columns=rename_map)[["Date", "Open", "High", "Low", "Close", "Volume"]].tail(count).reset_index(drop=True)
            yf_df["AvgPrice"] = yf_df["Close"]
            yf_df["DelivQty"] = 0
            yf_df["DelivPct"] = 0.0
            yf_df["Trades"] = 0
            prices = [float(p) for p in yf_df["Close"].tolist()]
            return yf_df, prices, prices[-1]
    except Exception as e:
        print(f"yfinance fallback error for {symbol}: {e}")

    raise HTTPException(
        status_code=503,
        detail=f"Authentic OHLCV history unavailable for strategy inference on {clean_sym}.",
    )


@router.get("/drl-agent/{symbol}", response_model=DRLAgentSignalResponseSchema)
async def get_drl_agent_signal(symbol: str):
    """
    Returns real-time PyTorch Deep Reinforcement Learning Agent signal and state analysis.
    Executes actual forward inference over historical 18-alpha features.
    """
    clean_sym = symbol.strip().upper()
    df, prices, spot = await asyncio.to_thread(get_symbol_dataframe_and_prices, clean_sym, 100)

    worker_payload = await ml_client.try_worker(
        "/v1/strategy/drl-signal",
        {
            "symbol": clean_sym,
            "prices": prices,
            "df_json": ml_client.frame_to_json(df),
            "current_price": spot,
            "current_position": 0.0,
        },
    )
    if worker_payload is not None:
        return DRLAgentSignalResponseSchema(**worker_payload)

    if drl_engine is not None:
        try:
            res = await asyncio.to_thread(
                drl_engine.evaluate_live_signal,
                clean_sym,
                prices,
                0.0,
                df,
                spot,
            )
            return DRLAgentSignalResponseSchema(**res)
        except Exception as e:
            print(f"Error evaluating live DRL signal for {clean_sym}: {e}")

    raise HTTPException(status_code=503, detail=f"DRL signal engine unavailable for {clean_sym}.")


@router.post("/drl-backtest", response_model=DRLBacktestResponseSchema)
async def run_drl_backtest(payload: DRLBacktestRequestSchema = Body(...)):
    """
    Executes historical DRL Agent backtest simulation using real historical bars and model decisions.
    """
    clean_sym = payload.symbol.strip().upper()
    df, prices, spot = await asyncio.to_thread(get_symbol_dataframe_and_prices, clean_sym, 250)

    worker_payload = await ml_client.try_worker(
        "/v1/strategy/drl-backtest",
        {
            "symbol": clean_sym,
            "prices": prices,
            "df_json": ml_client.frame_to_json(df),
            "initial_capital": payload.initialCapital,
            "leverage": payload.leverage,
            "risk_profile": payload.riskProfile.lower(),
        },
    )
    if worker_payload is not None:
        return DRLBacktestResponseSchema(**worker_payload)

    if drl_engine is not None:
        try:
            res = await asyncio.to_thread(
                drl_engine.simulate_backtest,
                symbol=clean_sym,
                prices=prices,
                df=df,
                initial_capital=payload.initialCapital,
                leverage=payload.leverage,
                risk_profile=payload.riskProfile,
            )
            return DRLBacktestResponseSchema(**res)
        except Exception as e:
            print(f"Error running DRL backtest for {clean_sym}: {e}")

    raise HTTPException(status_code=503, detail=f"DRL backtest engine unavailable for {clean_sym}.")


_ALPHA_FACTOR_META: List[Tuple[str, Optional[str], str, str, str]] = [
    ("alpha_01", "LogReturn_1d", "1-day return", "Trend", "How much the price moved in the latest session"),
    ("alpha_02", "LogReturn_5d", "5-day momentum", "Trend", "Cumulative price move over the last 5 sessions"),
    ("alpha_03", "LogReturn_20d", "20-day momentum", "Trend", "Cumulative price move over the last 20 sessions"),
    ("alpha_04", "RSI_14", "RSI (14-day)", "Indicators", "Relative strength index scaled 0 to 1 (0.5 = neutral)"),
    ("alpha_05", "MACD_DIFF", "MACD momentum", "Indicators", "MACD histogram difference scaled by price"),
    ("alpha_06", "Garman_Klass_Vol", "Garman-Klass volatility", "Risk", "Volatility estimate using open, high, low and close"),
    ("alpha_07", "Parkinson_Vol", "Parkinson volatility", "Risk", "Range-based volatility estimate using daily high and low"),
    ("alpha_08", "ATR_14", "Average true range (14-day)", "Risk", "Average daily trading range as a share of price"),
    ("alpha_09", "VWAP_Deviation", "Price vs average price", "Trend", "Gap between close and average traded price, scaled by daily range"),
    ("alpha_10", "Deliv_Ratio_SMA20", "Delivery volume trend", "Institutional", "Recent delivery percentage vs its 20-day average"),
    ("alpha_11", "Volume_Shock", "Volume spike", "Liquidity", "Latest volume vs its 20-day average"),
    ("alpha_12", "Trades_Intensity", "Trade count momentum", "Liquidity", "Latest trade count vs its 20-day average"),
    ("alpha_13", "Bollinger_ZScore", "Bollinger band position", "Indicators", "Close versus its 20-day mean in standard deviations"),
    ("alpha_14", "Trend_SMA20_SMA50", "20 vs 50-day trend", "Trend", "Short moving average relative to the longer moving average"),
    ("alpha_15", "Return_Skewness_20", "Return skewness (20-day)", "Risk", "Whether daily returns lean toward big up or down days"),
    ("alpha_16", "Normalized_Volume", "Volume vs 50-day average", "Liquidity", "Latest volume in 50-day standard deviation units"),
    ("alpha_17", None, "Buy vs sell order balance", "Liquidity", "Extra buying or selling interest across top price levels (needs live broker L2 depth)"),
    ("alpha_18", None, "Bid-ask spread", "Liquidity", "Width of the live bid-ask spread (needs live broker L2 depth)"),
]


def _factor_stance(z: Optional[float], available: bool) -> str:
    if not available or z is None:
        return "NEUTRAL"
    if z >= 0.25:
        return "BULLISH"
    if z <= -0.25:
        return "BEARISH"
    return "NEUTRAL"


def _live_l2_factor_values(clean_sym: str) -> Dict[str, Any]:
    """Returns L2 order-book factor values only when a genuine non-simulated depth tick exists."""
    try:
        from app.routers.websocket import manager
        tick = manager.live_state.get(clean_sym) or manager.live_state.get(clean_sym.replace("-EQ", ""))
        if not tick or tick.get("is_simulated", False):
            return {}
        bids = tick.get("bids") or []
        asks = tick.get("asks") or []
        if not bids or not asks:
            return {}
        bid_qty = sum(float(b.get("qty", 0) or 0) for b in bids[:5])
        ask_qty = sum(float(a.get("qty", 0) or 0) for a in asks[:5])
        total_qty = bid_qty + ask_qty
        best_bid = float(bids[0].get("price", 0) or 0)
        best_ask = float(asks[0].get("price", 0) or 0)
        if total_qty <= 0 or best_bid <= 0 or best_ask <= 0:
            return {}
        imbalance = (bid_qty - ask_qty) / total_qty
        mid = (best_bid + best_ask) / 2.0
        spread_pct = ((best_ask - best_bid) / mid) * 100.0 if mid > 0 else 0.0
        return {
            "order_imbalance": round(max(-3.0, min(3.0, imbalance * 3.0)), 2),
            "bid_ask_spread": round(max(-3.0, min(3.0, -spread_pct * 10.0)), 2),
        }
    except Exception:
        return {}


def _build_alpha_factors(df: Optional[pd.DataFrame], feature_importance: List[Dict[str, Any]], clean_sym: str) -> List[Dict[str, Any]]:
    """Builds the dynamic 18-alpha factor list from real computed features and model attributions."""
    weights: Dict[str, float] = {}
    for item in feature_importance or []:
        try:
            name = str(item.get("feature", ""))
            pct = float(item.get("importancePct", 0.0) or 0.0)
            if name and pct > 0:
                weights[name] = round(pct / 100.0, 4)
        except Exception:
            continue

    z_by_feature: Dict[str, float] = {}
    computable: set = set()
    try:
        from ml_service.feature_engine import ALPHA_FEATURE_NAMES, build_alpha_feature_matrix
        if df is not None and not df.empty and len(df) >= 15:
            meta = build_alpha_feature_matrix(df)
            mat = meta[0] if isinstance(meta, tuple) else meta
            names = meta[1] if isinstance(meta, tuple) and len(meta) > 1 else list(ALPHA_FEATURE_NAMES)
            if mat is not None and len(mat) > 0:
                arr = np.asarray(mat, dtype=np.float64)
                window = arr[-60:] if len(arr) >= 2 else arr
                for idx, name in enumerate(names):
                    if idx >= arr.shape[1]:
                        break
                    col = arr[:, idx]
                    base = window[:, idx]
                    std = float(np.std(base)) if len(base) > 1 else 0.0
                    mean = float(np.mean(base)) if len(base) > 0 else 0.0
                    if np.isfinite(std) and std > 1e-9:
                        z = float(np.clip((float(col[-1]) - mean) / std, -3.0, 3.0))
                    else:
                        z = 0.0
                    if np.isfinite(z):
                        z_by_feature[name] = round(z, 2)
                        computable.add(name)
            # Mark delivery / trade-count factors unavailable when the source columns are absent or empty
            if "DelivPct" not in df.columns or not (pd.to_numeric(df["DelivPct"], errors="coerce").fillna(0.0) > 0).any():
                computable.discard("Deliv_Ratio_SMA20")
            if "Trades" not in df.columns or not (pd.to_numeric(df["Trades"], errors="coerce").fillna(0.0) > 0).any():
                computable.discard("Trades_Intensity")
    except Exception as exc:
        print(f"Alpha factor feature computation failed for {clean_sym}: {exc}")
        computable = set()
        z_by_feature = {}

    l2_values = _live_l2_factor_values(clean_sym)
    factors: List[Dict[str, Any]] = []
    for factor_id, feature_name, label, category, desc in _ALPHA_FACTOR_META:
        if feature_name is not None:
            available = feature_name in computable
            z = z_by_feature.get(feature_name) if available else None
            weight = float(weights.get(feature_name, 0.0))
        else:
            key = "order_imbalance" if factor_id == "alpha_17" else "bid_ask_spread"
            available = key in l2_values
            z = l2_values.get(key) if available else None
            weight = 0.0
        factors.append({
            "id": factor_id,
            "name": label,
            "category": category,
            "zScore": z,
            "weight": round(weight, 4),
            "stance": _factor_stance(z, available),
            "desc": desc,
            "available": bool(available),
        })
    return factors


@router.get("/deep-forecast/{symbol}", response_model=DeepForecastResponseSchema)
async def get_deep_forecast(symbol: str):
    """
    Generates the model's 20-trading-day price outlook with 80% and 95% likely
    ranges and per-signal attention weights.

    The engine is trained for a fixed 20-bar horizon, so no horizon parameter is
    accepted; asking for 30/60/90 days would silently return the same 20-day
    numbers, which we do not want to present as a longer forecast.
    """
    clean_sym = symbol.strip().upper()
    df, prices, spot = await asyncio.to_thread(get_symbol_dataframe_and_prices, clean_sym, 100)

    worker_payload = await ml_client.try_worker(
        "/v1/strategy/deep-forecast",
        {
            "symbol": clean_sym,
            "prices": prices,
            "df_json": ml_client.frame_to_json(df),
            "timeframe_secs": 300,
        },
    )
    if worker_payload is not None:
        payload = dict(worker_payload)
        if not payload.get("alphaFactors"):
            payload["alphaFactors"] = await asyncio.to_thread(
                _build_alpha_factors, df, payload.get("featureImportance") or [], clean_sym
            )
        return DeepForecastResponseSchema(**payload)

    if forecaster_engine is not None:
        try:
            res = await asyncio.to_thread(
                forecaster_engine.forecast,
                symbol=clean_sym,
                prices=prices,
                df=df,
                timeframe_secs=300,
            )
            payload = dict(res)
            if not payload.get("alphaFactors"):
                payload["alphaFactors"] = await asyncio.to_thread(
                    _build_alpha_factors, df, payload.get("featureImportance") or [], clean_sym
                )
            return DeepForecastResponseSchema(**payload)
        except Exception as e:
            print(f"Error generating deep forecast for {clean_sym}: {e}")

    raise HTTPException(status_code=503, detail=f"Deep forecaster engine unavailable for {clean_sym}.")


