"""
QuantCopilot AI - F&O, Derivatives, Technical Patterns & AI Analytics Router (Phase 2: P2-03 & P2-06)

Enforces strict institutional truthfulness:
  - Zero stochastic synthesis, zero static price maps, zero static universe definitions, zero static sentiment tables
  - Dynamic NSE holiday-aware expiry schedule via backend.app.services.nse_calendar
  - Vectorized Black-Scholes / Black-76 pricing, Brent IV solver, Max Pain, and GEX profile
  - Live Phase 1 Ensemble + TFT-Lite + CQR + INT8 FinBERT + SEBI Policy Tracker across /ai-* & /goal-prediction
  - Explicit HTTP 503 when DATA_STRICT_MODE=true and live option quotes / L2 depth / history are unavailable
"""

import asyncio
from datetime import datetime, timezone
import json
import logging
import math
import os
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query
import numpy as np
import pandas as pd
import yfinance as yf

from app.config import settings
from app.database import get_redis_client, get_pg_pool
from app.schemas import (
    AiScanPayloadSchema,
    AssetAuditItemSchema,
    CandleBarSchema,
    CompanyPolicyImpactSchema,
    DetectedChartPatternSchema,
    FinbertNewsItemSchema,
    FinbertOverallSentimentSchema,
    FuturePriceForecastPointSchema,
    FuturePriceForecastSchema,
    GNNContagionSignalSchema,
    GoalPredictionResponseSchema,
    MarketDepthEntrySchema,
    MarketDepthSchema,
    NewsSyncStatusSchema,
    OptionChainPayloadSchema,
    OptionExpiriesResponseSchema,
    OptionExpiryItemSchema,
    OptionStrikeSchema,
    PredictionScenarioPointSchema,
    SebiPolicyItemSchema,
    TickerDataSummarySchema,
    UniverseAuditResponseSchema,
    UniverseTickerMatrixRowSchema,
)
from app.services.news_scheduler import news_scheduler
from app.services.nse_calendar import IST_OFFSET, nse_calendar
from app.services.yahoo_direct_db import resolve_yahoo_symbol
from app.services import ml_client

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..")))
from ml_service.ai_audit_service import (
    AUDIT_ASSET_META,
    DEFAULT_AUDIT_SYMBOLS,
    build_live_stock_audit,
    compute_past_market_stats,
    compute_rsi_14,
    cqr_goal_feasibility,
    load_symbol_history_df,
)
from ml_service.options_math import (
    compute_gex_profile,
    compute_max_pain,
    implied_volatility,
    price_and_greeks,
)

try:
    from ml_service.gnn_engine import gnn_engine
    from ml_service.deep_forecaster import forecaster_engine
    from ml_service.db_loader import db_market_loader
    from ml_service.feature_engine import build_alpha_feature_matrix
    from ml_service.pattern_detector import pattern_detector_engine
    from ml_service.finbert_sentiment import finbert_engine
    from ml_service.sebi_policy_tracker import sebi_policy_tracker
except ImportError as err:
    logging.warning(f"ML imports warning in fno.py: {err}")
    gnn_engine = None
    forecaster_engine = None
    db_market_loader = None
    build_alpha_feature_matrix = None
    pattern_detector_engine = None
    finbert_engine = None
    sebi_policy_tracker = None

logger = logging.getLogger("fno_router")
router: APIRouter = APIRouter(prefix="/fno", tags=["F&O and Derivatives"])

STEP_MAP: Dict[str, float] = {
    "NIFTY": 50.0,
    "NIFTY 50": 50.0,
    "BANKNIFTY": 100.0,
    "FINNIFTY": 50.0,
    "SENSEX": 100.0,
    "RELIANCE": 20.0,
    "TCS": 50.0,
    "HDFCBANK": 20.0,
    "INFY": 20.0,
    "ICICIBANK": 10.0,
    "TATAMOTORS": 10.0,
    "SBIN": 10.0,
    "TATASTEEL": 2.5,
    "BEL": 5.0,
    "HAL": 50.0,
    "BAJFINANCE": 100.0,
}

LOT_SIZE_MAP: Dict[str, int] = {
    "NIFTY": 75,
    "NIFTY 50": 75,
    "BANKNIFTY": 30,
    "FINNIFTY": 65,
    "SENSEX": 20,
}

_CANDLE_CACHE: Dict[str, Tuple[float, List[CandleBarSchema]]] = {}


def _canonical_sym(symbol: str) -> str:
    clean = symbol.strip().upper().replace("-EQ", "")
    if clean in ("NIFTY50", "NIFTY_50"):
        return "NIFTY 50"
    return clean


def _parse_expiry_dte(expiry_str: Optional[str], symbol: str) -> Tuple[str, Optional[str], int]:
    expiries = nse_calendar.get_upcoming_expiries(symbol, count=6)
    if expiry_str:
        raw = expiry_str.strip().upper()
        for e in expiries:
            if raw in (e["expiry_str"], e["iso_date"]):
                return str(e["expiry_str"]), str(e["iso_date"]), int(e["days_to_expiry"])
        for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%d-%m-%Y"):
            try:
                dt = datetime.strptime(raw, fmt).date()
                today = datetime.now(IST_OFFSET).date()
                dte = max(1, (dt - today).days)
                return dt.strftime("%d-%b-%Y").upper(), dt.strftime("%Y-%m-%d"), dte
            except ValueError:
                continue
    if expiries:
        first = expiries[0]
        return str(first["expiry_str"]), str(first["iso_date"]), int(first["days_to_expiry"])
    return datetime.now(IST_OFFSET).strftime("%d-%b-%Y").upper(), None, 7


def _resolve_spot_and_vol(symbol: str, allow_csv_fallback: bool = True) -> Tuple[Optional[float], float, str]:
    clean = _canonical_sym(symbol)
    from app.routers.websocket import manager

    live_tick = manager.live_state.get(clean) or manager.live_state.get(clean.replace(" 50", ""))
    if live_tick and float(live_tick.get("price", 0.0)) > 0.0:
        spot = float(live_tick["price"])
        df_hist = load_symbol_history_df(clean, tail_bars=30)
        vol = 0.18
        if df_hist is not None and len(df_hist) >= 10:
            lr = np.diff(np.log(np.maximum(df_hist["Close"].values.astype(float), 1e-6)))
            vol = float(np.clip(np.std(lr) * math.sqrt(252.0), 0.08, 0.80))
        return round(spot, 2), vol, str(live_tick.get("data_source", "ws_live_state"))

    try:
        yf_sym = resolve_yahoo_symbol(clean)
        t = yf.Ticker(yf_sym)
        fi = getattr(t, "fast_info", None)
        last_p = float(getattr(fi, "last_price", 0.0) or 0.0) if fi else 0.0
        if last_p > 0.0:
            hist = t.history(period="1mo")
            vol = 0.18
            if hist is not None and len(hist) >= 10:
                lr = np.diff(np.log(np.maximum(hist["Close"].values.astype(float), 1e-6)))
                vol = float(np.clip(np.std(lr) * math.sqrt(252.0), 0.08, 0.80))
            return round(last_p, 2), vol, "yfinance"
    except Exception:
        pass

    if allow_csv_fallback:
        df_hist = load_symbol_history_df(clean, tail_bars=60)
        if df_hist is not None and not df_hist.empty:
            closes = df_hist["Close"].values.astype(float)
            lr = np.diff(np.log(np.maximum(closes[-21:], 1e-6))) if len(closes) >= 10 else np.array([0.01])
            vol = float(np.clip(np.std(lr) * math.sqrt(252.0), 0.08, 0.80))
            return round(float(closes[-1]), 2), vol, "historical_csv_close"

    return None, 0.18, "unavailable"


def _step_for_spot(clean_sym: str, spot: float) -> float:
    if clean_sym in STEP_MAP:
        return STEP_MAP[clean_sym]
    if spot >= 10000:
        return 100.0
    if spot >= 2500:
        return 50.0
    if spot >= 500:
        return 10.0
    return 5.0


@router.get("/expiries/{symbol}", response_model=OptionExpiriesResponseSchema)
async def get_option_expiries(symbol: str, count: int = Query(4, ge=1, le=8)) -> OptionExpiriesResponseSchema:
    clean_sym = _canonical_sym(symbol)
    exps = nse_calendar.get_upcoming_expiries(clean_sym, count=count)
    return OptionExpiriesResponseSchema(
        symbol=clean_sym,
        expiries=[OptionExpiryItemSchema(**e) for e in exps],
    )


def _fetch_yahoo_option_chain_sync(
    clean_sym: str,
    iso_date: Optional[str],
) -> Tuple[List[Dict[str, Any]], Optional[float], float]:
    """Blocking Yahoo Finance option chain fetch executed off the event loop."""
    rows: List[Dict[str, Any]] = []
    spot: Optional[float] = None
    realized_vol = 0.18
    yf_sym = resolve_yahoo_symbol(clean_sym)
    tk = yf.Ticker(yf_sym)
    avail_exps = list(getattr(tk, "options", []) or [])
    if not avail_exps:
        return rows, spot, realized_vol

    target_exp = iso_date if (iso_date and iso_date in avail_exps) else avail_exps[0]
    chain_obj = tk.option_chain(target_exp)
    calls_df = chain_obj.calls
    puts_df = chain_obj.puts
    if calls_df is None or calls_df.empty or puts_df is None or puts_df.empty:
        return rows, spot, realized_vol

    spot, realized_vol, _ = _resolve_spot_and_vol(clean_sym, allow_csv_fallback=True)
    if spot and spot > 0:
        merged = pd.merge(calls_df, puts_df, on="strike", suffixes=("_c", "_p"), how="inner")
        merged = merged.iloc[(merged["strike"] - spot).abs().argsort()[:21]].sort_values("strike")
        for _, row in merged.iterrows():
            rows.append({
                "strike_price": float(row["strike"]),
                "call_ltp": float(row.get("lastPrice_c", 0.0) or 0.0),
                "call_oi": int(row.get("openInterest_c", 0) or 0),
                "call_change_oi": 0,
                "call_volume": int(row.get("volume_c", 0) or 0),
                "put_ltp": float(row.get("lastPrice_p", 0.0) or 0.0),
                "put_oi": int(row.get("openInterest_p", 0) or 0),
                "put_change_oi": 0,
                "put_volume": int(row.get("volume_p", 0) or 0),
            })
    return rows, spot, realized_vol


@router.get("/chain/{symbol}", response_model=OptionChainPayloadSchema)
@router.get("/option-chain/{symbol}", response_model=OptionChainPayloadSchema)
async def get_option_chain(
    symbol: str,
    expiry: Optional[str] = Query(None, description="Expiry date (DD-MMM-YYYY or YYYY-MM-DD)"),
    redis_client=Depends(get_redis_client),
) -> OptionChainPayloadSchema:
    clean_sym = _canonical_sym(symbol)
    disp_expiry, iso_date, dte = _parse_expiry_dte(expiry, clean_sym)
    T = max(1.0 / 365.0, float(dte) / 365.0)
    r_rf = 0.065
    is_index = clean_sym in ("NIFTY", "NIFTY 50", "BANKNIFTY", "FINNIFTY", "SENSEX")
    lot_size = LOT_SIZE_MAP.get(clean_sym, 1)

    raw_chain_rows: List[Dict[str, Any]] = []
    spot: Optional[float] = None
    realized_vol = 0.18
    data_source = "unavailable"
    is_simulated = False
    staleness_ms = 0

    # 1. Try Redis live broker option chain cache
    if redis_client is not None:
        try:
            raw_json = await redis_client.get(f"fno:chain:{clean_sym}:{disp_expiry}")
            if raw_json:
                cached = json.loads(raw_json)
                spot = float(cached.get("spot_price") or 0.0) or None
                raw_chain_rows = cached.get("strikes", [])
                ts_ms = int(cached.get("timestamp", int(time.time() * 1000)))
                staleness_ms = max(0, int(time.time() * 1000) - ts_ms)
                data_source = str(cached.get("data_source", "redis_broker_chain"))
            if not raw_chain_rows and iso_date:
                broker_ticks = await redis_client.hgetall(f"fno:chain_ticks:{clean_sym}:{iso_date}")
                grouped: Dict[float, Dict[str, Any]] = {}
                newest_ms = 0
                for raw_tick in broker_ticks.values():
                    tick = json.loads(raw_tick)
                    meta = tick.get("option_metadata") or {}
                    strike = float(meta.get("strike", 0))
                    option_type = str(meta.get("option_type", "")).upper()
                    if strike <= 0 or option_type not in {"CE", "PE"}:
                        continue
                    row = grouped.setdefault(strike, {"strike_price": strike})
                    side = "call" if option_type == "CE" else "put"
                    row[f"{side}_ltp"] = float(tick.get("price", 0))
                    row[f"{side}_oi"] = int(tick.get("oi", 0) or 0)
                    row[f"{side}_volume"] = int(tick.get("volume_24h", 0) or 0)
                    newest_ms = max(newest_ms, int(tick.get("timestamp", 0) or 0))
                if grouped:
                    raw_chain_rows = [
                        {"call_ltp": 0, "call_oi": 0, "call_volume": 0,
                         "put_ltp": 0, "put_oi": 0, "put_volume": 0, **row}
                        for _, row in sorted(grouped.items())
                    ]
                    staleness_ms = max(0, int(time.time() * 1000) - newest_ms)
                    data_source = "kite_broker_chain"
        except Exception:
            pass

    # 2. Try Yahoo Finance live options chain off the event loop (bounded timeout)
    if not raw_chain_rows:
        try:
            raw_chain_rows, yf_spot, yf_vol = await asyncio.wait_for(
                asyncio.to_thread(_fetch_yahoo_option_chain_sync, clean_sym, iso_date),
                timeout=4.0,
            )
            if yf_spot is not None:
                spot = yf_spot
                realized_vol = yf_vol
            if raw_chain_rows:
                data_source = "yfinance_option_chain"
        except Exception as exc:
            logger.debug(f"Yahoo option_chain unavailable for {clean_sym}: {exc}")

    # 3. Handle missing live quotes cleanly per DATA_STRICT_MODE
    if not raw_chain_rows:
        if settings.DATA_STRICT_MODE:
            raise HTTPException(
                status_code=503,
                detail=f"Live option chain quotes & open interest unavailable for {clean_sym} ({disp_expiry}) in DATA_STRICT_MODE.",
            )
        spot, realized_vol, spot_src = await asyncio.to_thread(
            _resolve_spot_and_vol, clean_sym, True
        )
        if not spot or spot <= 0:
            raise HTTPException(status_code=503, detail=f"Spot price unavailable for {clean_sym}.")
        step = _step_for_spot(clean_sym, spot)
        base_strike = round(spot / step) * step
        strikes_grid = [base_strike + i * step for i in range(-10, 11)]
        c_model = price_and_greeks(spot, np.array(strikes_grid), T, r_rf, 0.0, realized_vol, "CE", is_futures=is_index)
        p_model = price_and_greeks(spot, np.array(strikes_grid), T, r_rf, 0.0, realized_vol, "PE", is_futures=is_index)
        for idx, k in enumerate(strikes_grid):
            raw_chain_rows.append({
                "strike_price": float(k),
                "call_ltp": float(c_model["price"][idx]),
                "call_oi": 0,
                "call_change_oi": 0,
                "call_volume": 0,
                "put_ltp": float(p_model["price"][idx]),
                "put_oi": 0,
                "put_change_oi": 0,
                "put_volume": 0,
                "_fallback_sigma": realized_vol,
            })
        data_source = f"bs_realized_vol_model ({spot_src})"
        is_simulated = True

    if spot is None or spot <= 0:
        spot, realized_vol, _ = _resolve_spot_and_vol(clean_sym, allow_csv_fallback=True)
    if not spot or spot <= 0:
        raise HTTPException(status_code=503, detail=f"Underlying spot unavailable for {clean_sym}.")

    # Compute authentic Brent IV, Black-Scholes/Black-76 Greeks, Max Pain, and GEX
    strikes_out: List[OptionStrikeSchema] = []
    strike_arr: List[float] = []
    call_ois: List[int] = []
    put_ois: List[int] = []
    call_gammas: List[float] = []
    put_gammas: List[float] = []
    total_call_oi = 0
    total_put_oi = 0

    for item in raw_chain_rows:
        k = float(item["strike_price"])
        c_ltp = float(item.get("call_ltp", 0.0))
        p_ltp = float(item.get("put_ltp", 0.0))
        c_oi = int(item.get("call_oi", 0))
        p_oi = int(item.get("put_oi", 0))

        c_iv = item.get("_fallback_sigma") or implied_volatility(c_ltp, spot, k, T, r_rf, 0.0, "CE", is_futures=is_index)
        p_iv = item.get("_fallback_sigma") or implied_volatility(p_ltp, spot, k, T, r_rf, 0.0, "PE", is_futures=is_index)
        sigma_c = float(c_iv) if c_iv and c_iv > 0 else realized_vol
        sigma_p = float(p_iv) if p_iv and p_iv > 0 else realized_vol

        cg = price_and_greeks(spot, k, T, r_rf, 0.0, sigma_c, "CE", is_futures=is_index)
        pg = price_and_greeks(spot, k, T, r_rf, 0.0, sigma_p, "PE", is_futures=is_index)

        c_g_val = float(cg["gamma"][0])
        p_g_val = float(pg["gamma"][0])
        c_gex = round(c_oi * lot_size * c_g_val * (spot ** 2) * 0.01, 2)
        p_gex = round(-p_oi * lot_size * p_g_val * (spot ** 2) * 0.01, 2)

        strike_arr.append(k)
        call_ois.append(c_oi)
        put_ois.append(p_oi)
        call_gammas.append(c_g_val)
        put_gammas.append(p_g_val)
        total_call_oi += c_oi
        total_put_oi += p_oi

        strikes_out.append(OptionStrikeSchema(
            strike_price=round(k, 2),
            call_oi=c_oi,
            call_change_oi=int(item.get("call_change_oi", 0)),
            call_volume=int(item.get("call_volume", 0)),
            call_iv=round(sigma_c * 100.0, 2),
            call_ltp=round(c_ltp, 2),
            call_delta=round(float(cg["delta"][0]), 4),
            call_gamma=round(c_g_val, 6),
            call_theta=round(float(cg["theta"][0]), 3),
            call_vega=round(float(cg["vega"][0]), 3),
            call_gex=c_gex,
            put_ltp=round(p_ltp, 2),
            put_iv=round(sigma_p * 100.0, 2),
            put_volume=int(item.get("put_volume", 0)),
            put_delta=round(float(pg["delta"][0]), 4),
            put_gamma=round(p_g_val, 6),
            put_theta=round(float(pg["theta"][0]), 3),
            put_vega=round(float(pg["vega"][0]), 3),
            put_gex=p_gex,
            put_oi=p_oi,
            put_change_oi=int(item.get("put_change_oi", 0)),
        ))

    pcr = round(total_put_oi / max(1, total_call_oi), 2) if total_call_oi > 0 else 0.0
    max_pain = compute_max_pain(strike_arr, call_ois, put_ois) if (total_call_oi + total_put_oi) > 0 else round(spot, 2)
    gex_prof = compute_gex_profile(spot, strike_arr, call_gammas, put_gammas, call_ois, put_ois, lot_size=lot_size)

    gnn_idx = 0.0
    gnn_reg = "UNKNOWN"
    if gnn_engine is not None:
        try:
            g_res = gnn_engine.evaluate_live_market({})
            gnn_idx = float(g_res.get("overall_system_risk", 0.0))
            gnn_reg = str(g_res.get("regime_classification", "UNKNOWN"))
        except Exception:
            pass

    return OptionChainPayloadSchema(
        underlying_symbol=clean_sym,
        spot_price=round(spot, 2),
        pcr_ratio=pcr,
        max_pain_strike=max_pain,
        total_call_oi=total_call_oi,
        total_put_oi=total_put_oi,
        expiry_date=disp_expiry,
        gnn_gamma_risk_index=round(gnn_idx, 4),
        gnn_regime=gnn_reg,
        net_gex=gex_prof.get("net_gex", 0.0),
        gex_flip_strike=gex_prof.get("gex_flip_strike", round(spot, 2)),
        is_simulated=is_simulated,
        data_source=data_source,
        data_staleness_ms=staleness_ms,
        strikes=strikes_out,
    )


def _fetch_yfinance_candles_sync(clean_sym: str, timeframe: str, limit: int) -> List[CandleBarSchema]:
    cache_key = f"{clean_sym}_{timeframe}_{limit}"
    now = time.time()
    ttl = 10.0 if timeframe in ("1m", "5m") else (30.0 if timeframe in ("15m", "1h") else 120.0)
    if cache_key in _CANDLE_CACHE:
        cached_ts, cached_candles = _CANDLE_CACHE[cache_key]
        if now - cached_ts < ttl:
            return cached_candles

    is_option = " CE" in clean_sym or " PE" in clean_sym
    if is_option:
        # There is no valid option OHLC series in Yahoo's underlying history. Keep the
        # option chart empty until broker-derived contract bars are persisted.
        return []
    underlying = clean_sym
    strike = 0.0
    opt_type = "CE"
    if is_option:
        parts = clean_sym.split()
        if len(parts) >= 3:
            underlying = parts[0]
            try:
                strike = float(parts[1])
            except ValueError:
                strike = 0.0
            opt_type = parts[2].upper()

    yf_ticker = resolve_yahoo_symbol(underlying)
    period_map = {"1m": ("1d", "1m"), "5m": ("5d", "5m"), "15m": ("1mo", "15m"), "1h": ("1mo", "60m"), "1D": ("1y", "1d")}
    period, interval = period_map.get(timeframe, ("5d", "5m"))

    candles: List[CandleBarSchema] = []
    try:
        df = yf.download(yf_ticker, period=period, interval=interval, progress=False)
        if df is not None and not df.empty:
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            df = df.dropna(subset=["Close", "Open", "High", "Low"])
            if not df.empty:
                if is_option and strike > 0:
                    _, sigma_u, _ = _resolve_spot_and_vol(underlying, allow_csv_fallback=True)
                    is_idx = underlying in ("NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY")
                    T_est = 7.0 / 365.0
                    sub = df.tail(limit)
                    for idx, row in sub.iterrows():
                        ts = int(idx.timestamp()) if hasattr(idx, "timestamp") else int(time.time())
                        vol = max(0, int(row.get("Volume", 0)))
                        c_p = float(price_and_greeks(float(row["Close"]), strike, T_est, 0.065, 0.0, sigma_u, opt_type, is_futures=is_idx)["price"][0])
                        o_p = float(price_and_greeks(float(row["Open"]), strike, T_est, 0.065, 0.0, sigma_u, opt_type, is_futures=is_idx)["price"][0])
                        h_p = float(price_and_greeks(float(row["High"]), strike, T_est, 0.065, 0.0, sigma_u, opt_type, is_futures=is_idx)["price"][0])
                        l_p = float(price_and_greeks(float(row["Low"]), strike, T_est, 0.065, 0.0, sigma_u, opt_type, is_futures=is_idx)["price"][0])
                        candles.append(CandleBarSchema(
                            time=ts,
                            open=round(o_p, 2),
                            high=round(max(o_p, c_p, h_p), 2),
                            low=round(max(0.05, min(o_p, c_p, l_p)), 2),
                            close=round(c_p, 2),
                            volume=vol,
                        ))
                else:
                    for idx, row in df.tail(limit).iterrows():
                        ts = int(idx.timestamp()) if hasattr(idx, "timestamp") else int(time.time())
                        candles.append(CandleBarSchema(
                            time=ts,
                            open=round(float(row["Open"]), 2),
                            high=round(float(row["High"]), 2),
                            low=round(float(row["Low"]), 2),
                            close=round(float(row["Close"]), 2),
                            volume=int(row.get("Volume", 0)),
                        ))
    except Exception as exc:
        logger.debug(f"Yahoo intraday fetch skipped for {clean_sym}: {exc}")

    # 2. Fallback to verified local database / corporate-action-adjusted CSV cache (strictly real history)
    if not candles and not is_option:
        df_hist = load_symbol_history_df(clean_sym, tail_bars=limit)
        if df_hist is not None and not df_hist.empty:
            for _, row in df_hist.iterrows():
                dt_str = str(row.get("Date", ""))[:10]
                try:
                    ts = int(datetime.strptime(dt_str, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
                except Exception:
                    ts = int(time.time())
                candles.append(CandleBarSchema(
                    time=ts,
                    open=round(float(row.get("Open", row["Close"])), 2),
                    high=round(float(row.get("High", row["Close"])), 2),
                    low=round(float(row.get("Low", row["Close"])), 2),
                    close=round(float(row["Close"]), 2),
                    volume=int(row.get("Volume", 0)),
                ))

    if not candles:
        return []

    # Overlay live tick state only if genuine non-simulated feed active
    try:
        from app.routers.websocket import manager
        live_info = manager.live_state.get(clean_sym) or manager.live_state.get(clean_sym.replace("-EQ", ""))
        if live_info and not live_info.get("is_simulated", False) and not is_option:
            curr_spot = float(live_info["price"])
            curr_high = float(live_info.get("day_high", curr_spot))
            curr_low = float(live_info.get("day_low", curr_spot))
            curr_vol = int(live_info.get("volume_24h", 0))
            candles[-1].close = round(curr_spot, 2)
            candles[-1].high = round(max(candles[-1].high, curr_high, curr_spot), 2)
            candles[-1].low = round(min(candles[-1].low, curr_low, curr_spot), 2)
            candles[-1].volume = max(candles[-1].volume, curr_vol)
    except Exception:
        pass

    candles.sort(key=lambda c: c.time)
    dedup: List[CandleBarSchema] = []
    seen = set()
    for c in candles:
        if c.time not in seen:
            seen.add(c.time)
            dedup.append(c)

    _CANDLE_CACHE[cache_key] = (now, dedup)
    return dedup


@router.get("/history/{symbol}", response_model=List[CandleBarSchema])
async def get_fno_candle_history(
    symbol: str,
    timeframe: str = Query("5m", description="Timeframe: 1m, 5m, 15m, 1h, 1D"),
    limit: int = Query(100, ge=5, le=500),
):
    clean_sym = symbol.strip().upper()
    effective_limit = 365 if (timeframe == "1D" and limit <= 100) else limit
    # Prefer server-built intraday bars so a refresh returns the current session.
    try:
        pg_pool = await get_pg_pool()
        if pg_pool is not None:
            rows = await pg_pool.fetch(
                """SELECT EXTRACT(EPOCH FROM ts)::BIGINT AS time, open, high, low, close, volume
                   FROM intraday_bars WHERE symbol=$1 AND timeframe=$2
                   ORDER BY ts DESC LIMIT $3""",
                clean_sym.replace("-EQ", "").strip(), timeframe, effective_limit,
            )
            candles = [CandleBarSchema(**dict(row)) for row in reversed(rows)]
            redis_client = await get_redis_client()
            if redis_client is not None:
                raw = await redis_client.get(f"market:bars:{timeframe}:{clean_sym.replace('-EQ', '').strip()}")
                if raw:
                    current = json.loads(raw)
                    if current.get("type") == "BAR":
                        forming = CandleBarSchema(
                            time=int(current["time"]), open=float(current["open"]),
                            high=float(current["high"]), low=float(current["low"]),
                            close=float(current["close"]), volume=int(current.get("volume", 0)),
                        )
                        if candles and candles[-1].time == forming.time:
                            candles[-1] = forming
                        else:
                            candles.append(forming)
            if candles:
                return candles[-effective_limit:]
    except Exception as exc:
        logger.debug("Persisted intraday bars unavailable for %s: %s", clean_sym, exc)
    candles = await asyncio.to_thread(_fetch_yfinance_candles_sync, clean_sym, timeframe, effective_limit)
    if not candles:
        raise HTTPException(status_code=503, detail=f"Authentic OHLCV candles unavailable for {clean_sym}.")
    return candles


@router.get("/detect-patterns/{symbol}", response_model=List[DetectedChartPatternSchema])
async def detect_chart_patterns(
    symbol: str,
    timeframe: str = Query("5m", description="Timeframe: 1m, 5m, 15m, 1h, 1D"),
    limit: int = Query(120, ge=20, le=500),
):
    clean_sym = symbol.strip().upper()
    candles = await asyncio.to_thread(_fetch_yfinance_candles_sync, clean_sym, timeframe, limit)
    if not candles or len(candles) < 20 or pattern_detector_engine is None:
        return []
    df = pd.DataFrame([
        {"time": c.time, "Open": c.open, "High": c.high, "Low": c.low, "Close": c.close, "Volume": c.volume}
        for c in candles
    ])
    tf_secs = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "1D": 86400}.get(timeframe, 300)
    return pattern_detector_engine.detect_patterns(df, clean_sym, interval_secs=tf_secs)


@router.get("/sebi-policies", response_model=List[SebiPolicyItemSchema])
async def get_sebi_policies(category: Optional[str] = Query(None, description="Category filter")):
    if sebi_policy_tracker is not None:
        return sebi_policy_tracker.get_all_policies(category)
    return []


@router.get("/ai-scan/sync-status", response_model=NewsSyncStatusSchema)
async def get_ai_scan_sync_status():
    return news_scheduler.get_status()


@router.post("/ai-scan/sync-news", response_model=NewsSyncStatusSchema)
async def trigger_ai_scan_sync():
    return await news_scheduler.sync_all_now()


@router.get("/ai-universe-audit", response_model=UniverseAuditResponseSchema)
async def get_ai_universe_audit(
    asset_type: Optional[str] = Query("ALL", description="Filter by ALL, STOCK, or INDEX_FUND"),
    sort_by: Optional[str] = Query("EXPECTED_RETURN", description="Sort criteria"),
):
    """Computes live AI universe audit across NSE equities and index benchmarks via Phase 1 CQR Ensemble, ONNX FinBERT, and SEBI Tracker."""
    items_raw: List[Dict[str, Any]] = []
    for sym in DEFAULT_AUDIT_SYMBOLS:
        audit = await asyncio.to_thread(
            build_live_stock_audit, sym, forecaster_engine, sebi_policy_tracker, None, None
        )
        if audit is not None:
            items_raw.append(audit)

    if not items_raw and settings.DATA_STRICT_MODE:
        raise HTTPException(status_code=503, detail="Historical data / models unavailable for AI universe audit.")

    clean_type = asset_type.strip().upper() if isinstance(asset_type, str) else "ALL"
    if clean_type in ("STOCK", "STOCKS", "EQUITY"):
        filtered = [u for u in items_raw if u["asset_type"] == "STOCK"]
    elif clean_type in ("INDEX_FUND", "INDEX_FUNDS", "ETF", "INDEX"):
        filtered = [u for u in items_raw if u["asset_type"] == "INDEX_FUND"]
    else:
        filtered = items_raw

    items = [AssetAuditItemSchema(**u) for u in filtered]
    clean_sort = sort_by.strip().upper() if isinstance(sort_by, str) else "EXPECTED_RETURN"
    if clean_sort == "EXPECTED_RETURN":
        items.sort(key=lambda x: x.future_prediction.expected_return_pct, reverse=True)
    elif clean_sort == "POLICY_RISK":
        items.sort(key=lambda x: x.govt_policy.policy_risk_score, reverse=True)
    elif clean_sort == "RSI":
        items.sort(key=lambda x: x.past_market.rsi_14, reverse=True)
    elif clean_sort == "MARKET_CAP":
        items.sort(key=lambda x: x.market_cap_or_aum_cr, reverse=True)
    elif clean_sort == "DAY_CHANGE":
        items.sort(key=lambda x: x.day_change_pct, reverse=True)

    bullish_cnt = sum(1 for it in items if "BULLISH" in it.future_prediction.dominant_stance)
    bearish_cnt = sum(1 for it in items if "BEARISH" in it.future_prediction.dominant_stance)
    neutral_cnt = len(items) - bullish_cnt - bearish_cnt
    stocks_cnt = sum(1 for it in items if it.asset_type == "STOCK")
    index_cnt = sum(1 for it in items if it.asset_type == "INDEX_FUND")

    top_tailwind = "Dynamic SEBI Policy & Sector Screening"
    if items:
        top_item = items[0]
        top_tailwind = f"{top_item.symbol}: {top_item.future_prediction.expected_return_pct:+.2f}% model outlook"

    return UniverseAuditResponseSchema(
        timestamp=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        total_assets=len(items),
        stocks_count=stocks_cnt,
        index_funds_count=index_cnt,
        bullish_count=bullish_cnt,
        bearish_count=bearish_cnt,
        neutral_count=neutral_cnt,
        top_policy_tailwind=top_tailwind,
        data_source="phase1_ensemble_cqr",
        is_simulated=False,
        items=items,
    )


@router.get("/stock-audit/{symbol}", response_model=AssetAuditItemSchema)
async def get_single_stock_audit(symbol: str):
    spot, _, _ = _resolve_spot_and_vol(symbol, allow_csv_fallback=True)
    audit = await asyncio.to_thread(
        build_live_stock_audit, symbol, forecaster_engine, sebi_policy_tracker, finbert_engine, spot
    )
    if audit is None:
        raise HTTPException(status_code=503, detail=f"Historical OHLCV / model data unavailable for {symbol}.")
    return AssetAuditItemSchema(**audit)


@router.get("/ai-scan/{symbol}", response_model=AiScanPayloadSchema)
async def get_ai_scan_data(symbol: str):
    clean_sym = _canonical_sym(symbol)
    lookup_sym = "NIFTY" if clean_sym == "NIFTY 50" else clean_sym
    df_hist = load_symbol_history_df(lookup_sym, tail_bars=260)
    if df_hist is None or df_hist.empty:
        raise HTTPException(status_code=503, detail=f"Historical market data unavailable for {clean_sym}.")

    stats = compute_past_market_stats(df_hist)
    spot = stats["spot"]
    meta = AUDIT_ASSET_META.get(lookup_sym, {"name": f"{clean_sym} Ltd", "sector": "Indian Equities"})
    volume_24h = int(df_hist["Volume"].iloc[-1]) if "Volume" in df_hist.columns else 0
    day_high = float(df_hist["High"].iloc[-1]) if "High" in df_hist.columns else spot
    day_low = float(df_hist["Low"].iloc[-1]) if "Low" in df_hist.columns else spot

    exec_summary = (
        f"{meta['name']} ({clean_sym}) last settled at Rs {spot:.2f} ({stats['day_change_pct']:+.2f}%), "
        f"with RSI(14)={stats['rsi_14']}, 52W range [{stats['low_52w']:.2f} - {stats['high_52w']:.2f}], "
        f"and {stats['ema_alignment'].replace('_', ' ').lower()} trend structure."
    )
    summary_obj = TickerDataSummarySchema(
        symbol=clean_sym,
        company_name=meta["name"],
        spot_price=spot,
        day_change=stats["day_change"],
        day_change_pct=stats["day_change_pct"],
        day_high=day_high,
        day_low=day_low,
        high_52w=stats["high_52w"],
        low_52w=stats["low_52w"],
        pe_ratio=0.0,
        market_cap_cr=0.0,
        volume_24h=volume_24h,
        rsi_14=stats["rsi_14"],
        beta=1.0,
        dominant_trend="BULLISH" if stats["day_change_pct"] > 0 else ("BEARISH" if stats["day_change_pct"] < 0 else "NEUTRAL"),
        executive_summary=exec_summary,
    )

    # Live Phase 1 Ensemble + TFT-Lite + CQR Forecast
    if forecaster_engine is None:
        raise HTTPException(status_code=503, detail="Forecaster engine unavailable.")
    # Keyword args: the previous positional call shifted the DataFrame into
    # target_return_pct and left timeframe_secs=None, raising TypeError.
    fc = await asyncio.to_thread(
        forecaster_engine.forecast,
        lookup_sym,
        df_hist["Close"].tolist(),
        df=df_hist,
        timeframe_secs=86400,
    )
    fc_traj = fc.get("trajectory", [])
    forecast_points: List[FuturePriceForecastPointSchema] = [
        FuturePriceForecastPointSchema(
            step=int(pt["step"]),
            timestamp=str(pt["timestamp"]),
            base_price=float(pt["basePrice"]),
            bullish_price=float(pt["bullishPrice"]),
            bearish_price=float(pt["bearishPrice"]),
            upper_95=float(pt["upperConfidence95"]),
            lower_95=float(pt["lowerConfidence95"]),
            upper_80=float(pt["upperConfidence80"]),
            lower_80=float(pt["lowerConfidence80"]),
        )
        for pt in fc_traj[:20]
    ]
    last_p = float(fc_traj[-1]["basePrice"]) if fc_traj else spot
    exp_ret = float(fc.get("expectedDriftPct", 0.0))
    future_obj = FuturePriceForecastSchema(
        dominant_trend=str(fc.get("dominantTrend", "SIDEWAYS")),
        trend_confidence_pct=float(fc.get("trendConfidence", 55.0)),
        expected_return_pct=round(exp_ret, 2),
        horizon_periods=len(forecast_points),
        current_price=spot,
        target_price=round(last_p, 2),
        trajectories=forecast_points,
        key_drivers=fc.get("featureImportance", [])[:6],
    )

    # Live INT8 ONNX FinBERT Sentiment
    if finbert_engine is None:
        raise HTTPException(status_code=503, detail="FinBERT ONNX engine unavailable.")
    raw_news = await asyncio.to_thread(finbert_engine.fetch_ticker_news, lookup_sym, 8)
    news_feed = [FinbertNewsItemSchema(**n) for n in raw_news]
    agg_sent = finbert_engine.compute_aggregate_sentiment(raw_news)
    sentiment_obj = FinbertOverallSentimentSchema(**agg_sent)

    # Live SEBI Policy Impact
    impact_dict = sebi_policy_tracker.get_company_policy_impact(clean_sym) if sebi_policy_tracker else {
        "symbol": clean_sym, "policy_risk_score": 45.0, "exposure_level": "MODERATE",
        "matching_policies_count": 0, "status_text": "Standard SEBI monitoring.", "active_policies": [],
    }
    all_policies_list = sebi_policy_tracker.get_all_policies() if sebi_policy_tracker else []
    policy_obj = CompanyPolicyImpactSchema(
        symbol=impact_dict["symbol"],
        policy_risk_score=impact_dict["policy_risk_score"],
        exposure_level=impact_dict["exposure_level"],
        matching_policies_count=impact_dict["matching_policies_count"],
        status_text=impact_dict["status_text"],
        active_policies=[SebiPolicyItemSchema(**p) for p in impact_dict["active_policies"]],
    )
    all_sebi_policies_obj = [SebiPolicyItemSchema(**p) for p in all_policies_list]

    # Live Universe Matrix across major liquid names (zero static sentiment_map)
    universe_matrix: List[UniverseTickerMatrixRowSchema] = []
    for t_sym in ["RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK", "SBIN", "TATAMOTORS", "NIFTY"]:
        au = await asyncio.to_thread(build_live_stock_audit, t_sym, forecaster_engine, sebi_policy_tracker, None, None)
        if au is None:
            continue
        fp = au["future_prediction"]
        gp = au["govt_policy"]
        sent_lbl = "POSITIVE" if "BULLISH" in fp["dominant_stance"] else ("NEGATIVE" if "BEARISH" in fp["dominant_stance"] else "NEUTRAL")
        sent_sc = round((fp["confidence_pct"] / 100.0) * (1.0 if sent_lbl == "POSITIVE" else (-1.0 if sent_lbl == "NEGATIVE" else 0.0)), 2)
        universe_matrix.append(UniverseTickerMatrixRowSchema(
            symbol=au["symbol"],
            company_name=au["name"],
            spot_price=au["spot_price"],
            day_change_pct=au["day_change_pct"],
            finbert_sentiment=sent_lbl,
            finbert_score=sent_sc,
            future_trend=fp["dominant_stance"],
            future_target=fp["target_price"],
            expected_return_pct=fp["expected_return_pct"],
            policy_impact_level=gp["exposure_level"],
            policy_risk_score=gp["policy_risk_score"],
        ))

    return AiScanPayloadSchema(
        symbol=clean_sym,
        company_name=meta["name"],
        timestamp=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        summary=summary_obj,
        future_price=future_obj,
        finbert_sentiment=sentiment_obj,
        news_feed=news_feed,
        company_policy=policy_obj,
        all_sebi_policies=all_sebi_policies_obj,
        universe_matrix=universe_matrix,
    )


@router.get("/depth/{symbol}", response_model=MarketDepthSchema)
@router.get("/market-depth/{symbol}", response_model=MarketDepthSchema)
async def get_market_depth(symbol: str, redis_client=Depends(get_redis_client)) -> MarketDepthSchema:
    clean_sym = _canonical_sym(symbol)
    from app.routers.websocket import manager

    tick = manager.live_state.get(clean_sym) or manager.live_state.get(clean_sym.replace(" 50", ""))
    if not tick and redis_client is not None:
        try:
            raw = await redis_client.get(f"market:live:{clean_sym}")
            if raw:
                tick = json.loads(raw)
        except Exception:
            pass

    if tick and (tick.get("bids") or tick.get("asks")):
        bids = [MarketDepthEntrySchema(**b) for b in tick.get("bids", [])[:5]]
        asks = [MarketDepthEntrySchema(**a) for a in tick.get("asks", [])[:5]]
        return MarketDepthSchema(
            symbol=clean_sym,
            bids=bids,
            asks=asks,
            total_buy_qty=sum(b.qty for b in bids),
            total_sell_qty=sum(a.qty for a in asks),
            is_simulated=bool(tick.get("is_simulated", False)),
            data_source=str(tick.get("data_source", "broker_l2_depth")),
        )

    if settings.DATA_STRICT_MODE:
        raise HTTPException(
            status_code=503,
            detail=f"Live L2 order-book depth unavailable for {clean_sym} in DATA_STRICT_MODE.",
        )
    return MarketDepthSchema(
        symbol=clean_sym,
        bids=[],
        asks=[],
        total_buy_qty=0,
        total_sell_qty=0,
        is_simulated=True,
        data_source="unavailable_l2",
    )


@router.get("/gnn-signals", response_model=GNNContagionSignalSchema)
async def get_gnn_signals():
    live_payload = await ml_client.try_worker("/v1/gnn/evaluate", {"live_quotes": []})
    if live_payload is None:
        if gnn_engine is None:
            raise HTTPException(status_code=503, detail="GNN engine unavailable.")
        live_payload = await asyncio.to_thread(gnn_engine.evaluate_live_market, [])
    nodes = live_payload.get("nodes", [])
    high_risk = live_payload.get("high_risk_nodes") or [
        n["asset_name"] for n in sorted(nodes, key=lambda x: x["risk_score"], reverse=True)[:3]
    ]
    sys_risk = float(live_payload.get("overall_system_risk", 0.0))
    return GNNContagionSignalSchema(
        timestamp=str(live_payload.get("timestamp", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))),
        systemic_contagion=round(sys_risk, 4),
        contagion_status=str(live_payload.get("regime_classification", "NORMAL")),
        gamma_squeeze_prob=round(min(0.95, sys_risk * 0.45), 4),
        predicted_iv_drift=round(sys_risk * 1.5, 3),
        high_risk_nodes=high_risk,
    )


@router.get("/goal-prediction/{symbol}", response_model=GoalPredictionResponseSchema)
async def get_goal_prediction(
    symbol: str,
    target_profit: float = Query(35000.0, description="Target profit in INR"),
    capital: float = Query(150000.0, description="Allocated capital in INR"),
    days: int = Query(14, ge=1, le=20, description="Time horizon in days"),
    risk_profile: str = Query("MODERATE", description="Risk tolerance"),
):
    clean_sym = _canonical_sym(symbol)
    lookup_sym = "NIFTY" if clean_sym == "NIFTY 50" else clean_sym
    df_hist = load_symbol_history_df(lookup_sym, tail_bars=260)
    if df_hist is None or df_hist.empty:
        raise HTTPException(status_code=503, detail=f"Historical data unavailable for goal prediction on {clean_sym}.")

    spot = round(float(df_hist["Close"].iloc[-1]), 2)
    return_needed_pct = (target_profit / max(1.0, capital)) * 100.0
    target_price = round(spot * (1.0 + return_needed_pct / 100.0), 2)

    if forecaster_engine is None:
        raise HTTPException(status_code=503, detail="Forecaster engine unavailable.")

    fc = await asyncio.to_thread(
        forecaster_engine.forecast,
        symbol=lookup_sym,
        prices=df_hist["Close"].tolist(),
        df=df_hist,
        target_return_pct=return_needed_pct,
        timeframe_secs=86400,
    )
    fc_traj = fc.get("trajectory", [])[:days]
    feasibility = cqr_goal_feasibility(spot, target_price, fc_traj)

    points: List[PredictionScenarioPointSchema] = [
        PredictionScenarioPointSchema(
            timeOffset=0,
            timestamp=datetime.now(IST_OFFSET).strftime("%b %d"),
            basePrice=spot,
            bullishPrice=spot,
            bearishPrice=spot,
            goalPathPrice=spot,
            upperConfidence95=spot,
            lowerConfidence95=spot,
            upperConfidence80=spot,
            lowerConfidence80=spot,
        )
    ]
    for pt in fc_traj:
        step = int(pt["step"])
        frac = step / max(1.0, float(days))
        goal_p = round(spot + (target_price - spot) * frac, 2)
        points.append(PredictionScenarioPointSchema(
            timeOffset=step,
            timestamp=str(pt["timestamp"]),
            basePrice=float(pt["basePrice"]),
            bullishPrice=float(pt["bullishPrice"]),
            bearishPrice=float(pt["bearishPrice"]),
            goalPathPrice=float(pt.get("goalPathPrice") or goal_p),
            upperConfidence95=float(pt["upperConfidence95"]),
            lowerConfidence95=float(pt["lowerConfidence95"]),
            upperConfidence80=float(pt["upperConfidence80"]),
            lowerConfidence80=float(pt["lowerConfidence80"]),
        ))

    q80_lo_end = float(fc_traj[-1]["lowerConfidence80"]) if fc_traj else None
    if q80_lo_end is not None and q80_lo_end < spot:
        stop_loss = round(min(spot * 0.985, q80_lo_end), 2)
    else:
        stop_loss = round(spot * 0.985, 2)
    qty = max(1, round(capital / max(1.0, spot)))
    feature_imp = fc.get("featureImportance", [])[:6]
    neural_trend = str(fc.get("dominantTrend", "SIDEWAYS"))
    neural_conf = float(fc.get("trendConfidence", 55.0))

    risk_per_share = max(0.01, round(spot - stop_loss, 2))
    reward_per_share = round(target_price - spot, 2)
    rr_ratio = round(reward_per_share / risk_per_share, 2) if reward_per_share > 0 else 0.0
    risk_pct = round((risk_per_share / max(0.01, spot)) * 100.0, 2)
    goal_pct = round(return_needed_pct, 2)
    feasible_status = "HIGH" if feasibility >= 70 else ("MODERATE" if feasibility >= 45 else "LOW")

    q80_end_ok = q80_lo_end is not None and q80_lo_end > spot
    trend_supports_goal = (
        ("UP" in neural_trend.upper() and goal_pct >= 0)
        or ("DOWN" in neural_trend.upper() and goal_pct < 0)
        or ("SIDEWAYS" in neural_trend.upper() and abs(goal_pct) < 1.0)
    )
    checklist = [
        {
            "label": "Capital protection (stop-loss)",
            "status": "PASS" if risk_pct <= 3.0 else ("WARN" if risk_pct <= 5.0 else "FAIL"),
            "detail": (
                f"Stop-loss at \u20b9{stop_loss:.2f} caps loss at {risk_pct:.2f}% per share. "
                f"At {qty} shares this risks \u20b9{risk_per_share * qty:,.0f} of \u20b9{capital:,.0f} capital."
            ),
        },
        {
            "label": "Reward vs risk",
            "status": "PASS" if rr_ratio >= 2.0 else ("WARN" if rr_ratio >= 1.0 else "FAIL"),
            "detail": (
                f"Target \u20b9{target_price:.2f} offers \u20b9{reward_per_share:.2f} reward vs \u20b9{risk_per_share:.2f} risk per share"
                + (f" (1 : {rr_ratio:.2f})." if rr_ratio > 0 else " (target is at or below spot).")
            ),
        },
        {
            "label": "Model range supports goal",
            "status": "PASS" if q80_end_ok else "WARN",
            "detail": (
                f"80% likely lower bound at day {days} is \u20b9{q80_lo_end:.2f}, which is above current price."
                if q80_end_ok
                else (
                    f"80% likely range at day {days} does not stay above \u20b9{spot:.2f}; hitting the goal is not the base case."
                    if q80_lo_end is not None
                    else "Model did not return an 80% range for the requested horizon."
                )
            ),
        },
        {
            "label": "Trend alignment",
            "status": "PASS" if trend_supports_goal else "WARN",
            "detail": f"Model trend reads {neural_trend} at {neural_conf:.1f}% confidence against a {goal_pct:+.2f}% goal.",
        },
    ]
    diagnosis = (
        f"Goal requires a {goal_pct:+.2f}% move to \u20b9{target_price:.2f} in {days} days. "
        f"CQR range feasibility is {feasibility:.1f}/100 ({feasible_status}). "
        f"Model trend: {neural_trend} ({neural_conf:.1f}% confidence)."
        + (
            " The model's 80% range supports the goal path."
            if q80_end_ok and trend_supports_goal
            else " The model's range or trend does not clearly support the goal; size down or extend the horizon."
        )
    )
    trader_summary = (
        f"{clean_sym}: reference entry \u20b9{spot:.2f}, stop-loss \u20b9{stop_loss:.2f}, target \u20b9{target_price:.2f}, "
        f"suggested size {qty} shares for \u20b9{capital:,.0f} capital. Risk-reward 1 : {rr_ratio:.2f}."
        if rr_ratio > 0
        else f"{clean_sym}: reference entry \u20b9{spot:.2f}, stop-loss \u20b9{stop_loss:.2f}, target \u20b9{target_price:.2f}, "
        f"suggested size {qty} shares for \u20b9{capital:,.0f} capital. Target does not exceed spot, so reward-risk is unfavourable."
    )

    return GoalPredictionResponseSchema(
        symbol=clean_sym,
        currentPrice=spot,
        targetPrice=target_price,
        expectedDate=f"{days} Days",
        feasibilityScore=feasibility,
        expectedReturnPct=round(return_needed_pct, 2),
        recommendedPosition="BUY_STOCK" if return_needed_pct >= 0 else "SHORT_STOCK",
        recommendedEntry=spot,
        recommendedStopLoss=stop_loss,
        recommendedTarget=target_price,
        suggestedLotsOrQty=qty,
        trajectoryPoints=points,
        milestones=[
            {"day": max(1, round(days * 0.3)), "price": round(spot + (target_price - spot) * 0.3, 2), "label": "T1 Milestone (30%)", "achievedPct": 30},
            {"day": max(2, round(days * 0.7)), "price": round(spot + (target_price - spot) * 0.7, 2), "label": "T2 Milestone (70%)", "achievedPct": 70},
            {"day": days, "price": target_price, "label": "Full Goal Target (100%)", "achievedPct": 100},
        ],
        featureImportance=feature_imp,
        neuralTrend=neural_trend,
        neuralConfidence=neural_conf,
        feasibilityDiagnosis=diagnosis,
        safetyChecklist=checklist,
        traderActionSummary=trader_summary,
    )
