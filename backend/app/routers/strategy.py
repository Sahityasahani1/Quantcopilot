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
        return DeepForecastResponseSchema(**worker_payload)

    if forecaster_engine is not None:
        try:
            res = await asyncio.to_thread(
                forecaster_engine.forecast,
                symbol=clean_sym,
                prices=prices,
                df=df,
                timeframe_secs=300,
            )
            return DeepForecastResponseSchema(**res)
        except Exception as e:
            print(f"Error generating deep forecast for {clean_sym}: {e}")

    raise HTTPException(status_code=503, detail=f"Deep forecaster engine unavailable for {clean_sym}.")


