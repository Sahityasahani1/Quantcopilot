"""
QuantCopilot AI - Point-in-Time Alpha Feature Engine V2 (Phase 1: P1-01)

Expands the 18-feature Phase 0 baseline into 50+ strictly stationary, point-in-time causal
alpha signals incorporating:
  1. Original 18 Phase-0 technical & microstructure baselines (reused directly)
  2. Lopez de Prado Fixed-Window Fractional Differentiation (d=0.4) of price & volume
  3. NSE institutional delivery value & average trade-size conviction + quality gate flag
  4. Yang-Zhang OHLC volatility geometry, overnight/intraday split & Amihud illiquidity
  5. Multi-horizon momentum, Jegadeesh-Titman 12-1m proxy, skewness & return autocorrelation
  6. Idiosyncratic beta-neutralized alphas & downside beta relative to NIFTY_50
  7. Macro volatility surface (^INDIAVIX, VRP, USD/INR, Brent Crude) lagged strictly t-1
  8. Cross-sectional daily rank/Z-score slots + deterministic cyclic calendar covariates
"""

from typing import Dict, List, Optional, Tuple
import numpy as np
import pandas as pd

from ml_service.feature_engine import ALPHA_FEATURE_NAMES, build_alpha_feature_matrix


ALPHA_FEATURE_NAMES_V2_EXTRA: List[str] = [
    # 2. Fractional Differentiation (3)
    "FFD_Close_04_Z",
    "FFD_Volume_04_Z",
    "FracDiff_Trend_Div",
    # 3. NSE Delivery Conviction & Trade Size (5)
    "Deliv_Value_Ratio_20d",
    "Deliv_ZScore_60d",
    "Deliv_Return_Divergence",
    "Trades_AvgSize_Ratio",
    "Has_Delivery_Data",
    # 4. Volatility Geometry, Overnight/Intraday & Microstructure (7)
    "Yang_Zhang_Vol_20d",
    "Vol_Of_Vol_20d",
    "Overnight_Return_1d",
    "Intraday_Return_1d",
    "Overnight_Intraday_Div_5d",
    "Amihud_Illiquidity_20d",
    "Parkinson_Vol_10d",
    # 5. Multi-Horizon Momentum & Distribution Geometry (5)
    "LogRet_63d",
    "LogRet_126d",
    "Mom_12_1m_Proxy",
    "Return_Skew_20d",
    "Ret_Autocorr_20d",
    # 6. Idiosyncratic Beta-Neutralized Factors vs NIFTY_50 (7)
    "Market_Beta_60d",
    "Downside_Beta_60d",
    "Idio_Mom_5d",
    "Idio_Mom_21d",
    "Idio_Mom_63d",
    "Idio_Vol_Ratio",
    "RelStrength_Nifty_20d",
    # 7. Point-in-Time Lagged Macro & Volatility Risk Premium (6)
    "India_VIX_Level_Norm",
    "India_VIX_Change_5d",
    "Vol_Risk_Premium",
    "Macro_USDINR_Ret_5d",
    "Macro_Crude_Ret_5d",
    "Macro_SP500_Ret_5d",
    # 8. Cross-Sectional Rank & Calendar Covariates (5)
    "XS_Mom_Rank_21d",
    "XS_Vol_Rank_20d",
    "Calendar_Dow_Sin",
    "Calendar_Dow_Cos",
    "Calendar_Dom_Sin",
]

ALPHA_FEATURE_NAMES_V2: List[str] = list(ALPHA_FEATURE_NAMES) + list(ALPHA_FEATURE_NAMES_V2_EXTRA)


def _frac_diff_desc_weights(d: float = 0.4, thres: float = 1e-4, max_k: int = 80) -> np.ndarray:
    """Returns descending weights [w_0, w_1, ..., w_{K-1}] for fixed-width FFD."""
    w = [1.0]
    for k in range(1, max_k):
        w_k = -w[-1] * ((d - k + 1.0) / k)
        if abs(w_k) < thres:
            break
        w.append(w_k)
    return np.asarray(w, dtype=np.float64)


_FFD_WEIGHTS_04 = _frac_diff_desc_weights(d=0.4, thres=1e-4, max_k=80)


def _causal_ffd(series: np.ndarray, weights_desc: np.ndarray = _FFD_WEIGHTS_04) -> np.ndarray:
    """Strictly causal fractional differentiation: output[t] uses only input[0..t]."""
    n = len(series)
    if n == 0:
        return np.zeros(0, dtype=np.float64)
    anchored = series - series[0]
    conv = np.convolve(anchored, weights_desc, mode="full")[:n]
    return np.nan_to_num(conv, nan=0.0, posinf=0.0, neginf=0.0)


def _causal_zscore(series: pd.Series, window: int = 60, min_periods: int = 10, clip: float = 4.0) -> np.ndarray:
    """Strictly causal rolling Z-score with zero backward-fill."""
    mean = series.rolling(window=window, min_periods=min_periods).mean()
    std = series.rolling(window=window, min_periods=min_periods).std(ddof=0).replace(0.0, np.nan)
    z = (series - mean) / std
    return z.replace([np.inf, -np.inf], np.nan).fillna(0.0).clip(-clip, clip).to_numpy(dtype=np.float64)


def _safe_col(df: pd.DataFrame, col: str, default: float = 0.0) -> pd.Series:
    if col in df.columns:
        return pd.to_numeric(df[col], errors="coerce").replace([np.inf, -np.inf], np.nan)
    return pd.Series(np.full(len(df), default, dtype=np.float64), index=df.index)


def _align_series_by_date(
    target_dates: Optional[pd.Series],
    ext_df: Optional[pd.DataFrame],
    cols: List[str],
    lag_steps: int = 0,
) -> Dict[str, pd.Series]:
    """
    Strictly causal alignment of external daily DataFrame to equity dates.
    Applies forward-fill across holidays and optional t-lag shift BEFORE date merge.
    """
    n = len(target_dates) if target_dates is not None else 0
    empty = {c: pd.Series(np.full(n, np.nan, dtype=np.float64)) for c in cols}
    if target_dates is None or ext_df is None or ext_df.empty or "Date" not in ext_df.columns:
        return empty

    avail_cols = [c for c in cols if c in ext_df.columns]
    if not avail_cols:
        return empty

    ext = ext_df[["Date"] + avail_cols].copy()
    ext["Date"] = pd.to_datetime(ext["Date"]).dt.strftime("%Y-%m-%d")
    ext = ext.drop_duplicates(subset=["Date"], keep="last").sort_values("Date").reset_index(drop=True)
    for c in avail_cols:
        ext[c] = pd.to_numeric(ext[c], errors="coerce")
    ext[avail_cols] = ext[avail_cols].ffill()
    if lag_steps > 0:
        ext[avail_cols] = ext[avail_cols].shift(lag_steps)

    left = pd.DataFrame({"Date": pd.to_datetime(target_dates).dt.strftime("%Y-%m-%d")}).reset_index()
    # Exact/causal as-of merge requires sorted strings/timestamps
    ext["_dt"] = pd.to_datetime(ext["Date"])
    left["_dt"] = pd.to_datetime(left["Date"])
    left_sorted = left.sort_values("_dt")
    ext_sorted = ext.sort_values("_dt")
    merged = pd.merge_asof(
        left_sorted[["index", "_dt"]],
        ext_sorted[["_dt"] + avail_cols],
        on="_dt",
        direction="backward",
    ).sort_values("index")

    out: Dict[str, pd.Series] = {}
    for c in cols:
        if c in merged.columns:
            out[c] = pd.Series(merged[c].to_numpy(dtype=np.float64))
        else:
            out[c] = pd.Series(np.full(n, np.nan, dtype=np.float64))
    return out


def build_alpha_feature_matrix_v2(
    df: pd.DataFrame,
    market_df: Optional[pd.DataFrame] = None,
    macro_df: Optional[pd.DataFrame] = None,
    xs_stats: Optional[pd.DataFrame] = None,
    benchmark_lag_steps: int = 0,
) -> Tuple[np.ndarray, List[str]]:
    """
    Computes the 56-dimensional strictly causal V2 alpha matrix from OHLCV + Bhavcopy
    plus optional aligned NIFTY_50, macro covariates, and cross-sectional ranks.
    Every single operation is strictly backward-looking (0..t) with zero .bfill().

    ``benchmark_lag_steps`` controls when the NIFTY_50 close is considered
    observable to a signal stamped with equity date ``t``. The default ``0``
    uses benchmark Close[t], appropriate for a post-close signal generated after
    that session's close is known. Set it to ``1`` for a strict pre-close or
    intraday signal: the latest usable benchmark close is then Close[t-1]. This
    parameter only controls benchmark-derived features; it does not define the
    portfolio fill, which must be modeled separately (for example, at Open[t+1]).
    """
    n = len(df)
    if df is None or n == 0:
        return np.zeros((0, len(ALPHA_FEATURE_NAMES_V2)), dtype=np.float32), list(ALPHA_FEATURE_NAMES_V2)

    base18, _ = build_alpha_feature_matrix(df)

    # Clean strictly causal base series (no bfill!)
    close_s = _safe_col(df, "Close").ffill().fillna(1.0).clip(lower=1e-4)
    open_s = _safe_col(df, "Open").fillna(close_s).clip(lower=1e-4)
    high_s = _safe_col(df, "High").fillna(close_s).clip(lower=1e-4)
    low_s = _safe_col(df, "Low").fillna(close_s).clip(lower=1e-4)
    vol_s = _safe_col(df, "Volume").fillna(0.0).clip(lower=0.0)

    high_s = np.maximum(high_s, np.maximum(open_s, close_s))
    low_s = np.minimum(low_s, np.minimum(open_s, close_s)).clip(lower=1e-4)

    close_np = close_s.to_numpy(dtype=np.float64)
    vol_np = vol_s.to_numpy(dtype=np.float64)
    log_close = np.log(close_np)
    log_ret_1 = pd.Series(np.log(close_np / np.maximum(np.roll(close_np, 1), 1e-6)), dtype=np.float64)
    log_ret_1.iloc[0] = 0.0
    log_ret_1 = log_ret_1.clip(-0.35, 0.35)

    # --- 2. Fractional Differentiation (d=0.4) ---
    ffd_price = pd.Series(_causal_ffd(log_close, _FFD_WEIGHTS_04), dtype=np.float64)
    ffd_vol = pd.Series(_causal_ffd(np.log1p(vol_np), _FFD_WEIGHTS_04), dtype=np.float64)
    ffd_close_z = _causal_zscore(ffd_price, 60, 10, clip=4.0)
    ffd_vol_z = _causal_zscore(ffd_vol, 60, 10, clip=4.0)
    ret5_z = _causal_zscore(log_ret_1.rolling(5, min_periods=1).sum(), 60, 10, clip=4.0)
    frac_diff_div = np.clip(ffd_close_z - ret5_z, -5.0, 5.0)

    # --- 3. NSE Delivery Conviction & Trade Size ---
    deliv_pct_raw = _safe_col(df, "DelivPct")
    deliv_qty_raw = _safe_col(df, "DelivQty")
    trades_raw = _safe_col(df, "Trades")

    deliv_pct_clean = deliv_pct_raw.where(deliv_pct_raw > 0.0, np.nan)
    deliv_qty_clean = deliv_qty_raw.where(deliv_qty_raw > 0.0, np.nan)
    trades_clean = trades_raw.where(trades_raw > 0.0, np.nan)

    # Fallback Delivery Qty from DelivPct * Volume when DelivQty column absent
    est_deliv_qty = deliv_qty_clean.fillna((deliv_pct_clean / 100.0) * vol_s)
    deliv_value = (est_deliv_qty * close_s).where(est_deliv_qty > 0.0, np.nan)
    deliv_val_sma20 = deliv_value.rolling(20, min_periods=5).mean()
    deliv_val_ratio = (
        np.log((deliv_value / deliv_val_sma20).clip(lower=1e-3, upper=20.0))
        .replace([np.inf, -np.inf], np.nan)
        .fillna(0.0)
        .clip(-3.0, 3.0)
        .to_numpy(dtype=np.float64)
    )
    deliv_z60 = _causal_zscore(deliv_pct_clean, 60, 10, clip=4.0)
    deliv_ret_div = np.clip(
        deliv_z60 * (-np.tanh(log_ret_1.rolling(5, min_periods=1).sum().to_numpy(dtype=np.float64) * 15.0)),
        -4.0,
        4.0,
    )
    avg_trade_sz = (vol_s / trades_clean).where(trades_clean > 0.0, np.nan)
    avg_trade_sma20 = avg_trade_sz.rolling(20, min_periods=5).mean()
    trades_avg_ratio = (
        np.log((avg_trade_sz / avg_trade_sma20).clip(lower=1e-3, upper=20.0))
        .replace([np.inf, -np.inf], np.nan)
        .fillna(0.0)
        .clip(-3.0, 3.0)
        .to_numpy(dtype=np.float64)
    )
    has_deliv_data = np.where((deliv_pct_clean.notna()) & (trades_clean.notna()), 1.0, 0.0)

    # --- 4. Volatility Geometry, Overnight/Intraday & Microstructure ---
    prev_close = close_s.shift(1).fillna(close_s.iloc[0]).clip(lower=1e-4)
    overnight_ret = np.log((open_s / prev_close).clip(lower=0.5, upper=1.5)).fillna(0.0)
    intraday_ret = np.log((close_s / open_s).clip(lower=0.5, upper=1.5)).fillna(0.0)
    overnight_intraday_div5 = (
        overnight_ret.rolling(5, min_periods=1).sum() - intraday_ret.rolling(5, min_periods=1).sum()
    ).fillna(0.0).clip(-0.4, 0.4).to_numpy(dtype=np.float64)

    # Yang-Zhang 20-bar OHLC volatility estimator (annualized)
    n_yz = 20
    k_yz = 0.34 / (1.34 + (n_yz + 1.0) / max(1.0, n_yz - 1.0))
    sigma_o2 = overnight_ret.rolling(n_yz, min_periods=5).var(ddof=1).fillna(0.0)
    sigma_c2 = intraday_ret.rolling(n_yz, min_periods=5).var(ddof=1).fillna(0.0)
    u = np.log((high_s / open_s).clip(lower=1e-4))
    d_rs = np.log((low_s / open_s).clip(lower=1e-4))
    c_rs = intraday_ret
    rs_term = u * (u - c_rs) + d_rs * (d_rs - c_rs)
    sigma_rs2 = rs_term.rolling(n_yz, min_periods=5).mean().fillna(0.0).clip(lower=0.0)
    yz_vol = np.sqrt((sigma_o2 + k_yz * sigma_c2 + (1.0 - k_yz) * sigma_rs2).clip(lower=0.0) * 252.0).clip(0.0, 3.0)

    vol_5 = log_ret_1.rolling(5, min_periods=2).std(ddof=0)
    vol_60 = log_ret_1.rolling(60, min_periods=10).std(ddof=0).replace(0.0, np.nan)
    vol_of_vol = ((vol_5 / vol_60) - 1.0).replace([np.inf, -np.inf], np.nan).fillna(0.0).clip(-2.0, 4.0).to_numpy(dtype=np.float64)

    dollar_vol = (close_s * vol_s).clip(lower=1.0)
    amihud_raw = (log_ret_1.abs() / np.log1p(dollar_vol)).rolling(20, min_periods=5).mean()
    amihud_z = _causal_zscore(amihud_raw, 60, 10, clip=4.0)

    hl_sq = np.log((high_s / low_s).clip(lower=1.0)) ** 2
    parkinson_vol = (
        np.sqrt((1.0 / (4.0 * np.log(2.0))) * hl_sq.rolling(10, min_periods=3).mean().fillna(0.0) * 252.0)
        .clip(0.0, 3.0)
        .to_numpy(dtype=np.float64)
    )

    # --- 5. Multi-Horizon Momentum & Distribution Geometry ---
    ret_63 = log_ret_1.rolling(63, min_periods=10).sum().fillna(0.0).clip(-1.5, 1.5).to_numpy(dtype=np.float64)
    ret_126 = log_ret_1.rolling(126, min_periods=20).sum().fillna(0.0).clip(-2.0, 2.0).to_numpy(dtype=np.float64)
    mom_12_1 = log_ret_1.rolling(126, min_periods=20).sum().shift(21).fillna(0.0).clip(-2.0, 2.0).to_numpy(dtype=np.float64)
    ret_skew_20 = log_ret_1.rolling(20, min_periods=10).skew().replace([np.inf, -np.inf], np.nan).fillna(0.0).clip(-4.0, 4.0).to_numpy(dtype=np.float64)
    ret_autocorr_20 = (
        log_ret_1.rolling(20, min_periods=10).corr(log_ret_1.shift(1))
        .replace([np.inf, -np.inf], np.nan)
        .fillna(0.0)
        .clip(-1.0, 1.0)
        .to_numpy(dtype=np.float64)
    )

    # --- 6. Idiosyncratic Beta-Neutralized Factors vs NIFTY_50 ---
    dates_s = pd.Series(df["Date"].values) if "Date" in df.columns else None
    if benchmark_lag_steps < 0:
        raise ValueError("benchmark_lag_steps must be non-negative")
    mkt_aligned = _align_series_by_date(
        dates_s, market_df, ["Close"], lag_steps=benchmark_lag_steps
    )["Close"]
    if mkt_aligned.notna().sum() >= 15:
        mkt_close = mkt_aligned.ffill().fillna(mkt_aligned.dropna().iloc[0]).clip(lower=1e-4)
        mkt_ret = np.log(mkt_close / mkt_close.shift(1).fillna(mkt_close.iloc[0])).fillna(0.0).clip(-0.25, 0.25)
        cov_im = log_ret_1.rolling(60, min_periods=15).cov(mkt_ret)
        var_m = mkt_ret.rolling(60, min_periods=15).var().replace(0.0, np.nan)
        beta_60 = (cov_im / var_m).replace([np.inf, -np.inf], np.nan).fillna(1.0).clip(0.0, 3.0)

        down_mask = mkt_ret < 0.0
        r_down = log_ret_1.where(down_mask, np.nan)
        m_down = mkt_ret.where(down_mask, np.nan)
        cov_d = r_down.rolling(60, min_periods=8).cov(m_down)
        var_d = m_down.rolling(60, min_periods=8).var().replace(0.0, np.nan)
        down_beta_60 = (cov_d / var_d).replace([np.inf, -np.inf], np.nan).fillna(beta_60).clip(0.0, 3.5)

        resid_ret = log_ret_1 - beta_60 * mkt_ret
        idio_mom5 = resid_ret.rolling(5, min_periods=1).sum().fillna(0.0).clip(-0.5, 0.5).to_numpy(dtype=np.float64)
        idio_mom21 = resid_ret.rolling(21, min_periods=5).sum().fillna(0.0).clip(-0.8, 0.8).to_numpy(dtype=np.float64)
        idio_mom63 = resid_ret.rolling(63, min_periods=10).sum().fillna(0.0).clip(-1.5, 1.5).to_numpy(dtype=np.float64)
        tot_var20 = log_ret_1.rolling(20, min_periods=5).var().replace(0.0, np.nan)
        idio_var20 = resid_ret.rolling(20, min_periods=5).var().fillna(0.0)
        idio_vol_ratio = np.sqrt((idio_var20 / tot_var20).replace([np.inf, -np.inf], np.nan).fillna(1.0).clip(0.0, 2.25)).to_numpy(dtype=np.float64)
        stock_vol20 = (yz_vol / np.sqrt(252.0)) * np.sqrt(20.0) + 1e-4
        rel_strength_20 = (
            (log_ret_1.rolling(20, min_periods=5).sum() - mkt_ret.rolling(20, min_periods=5).sum()) / stock_vol20
        ).replace([np.inf, -np.inf], np.nan).fillna(0.0).clip(-5.0, 5.0).to_numpy(dtype=np.float64)
        beta_60_np = beta_60.to_numpy(dtype=np.float64)
        down_beta_np = down_beta_60.to_numpy(dtype=np.float64)
    else:
        beta_60_np = np.ones(n, dtype=np.float64)
        down_beta_np = np.ones(n, dtype=np.float64)
        idio_mom5 = log_ret_1.rolling(5, min_periods=1).sum().fillna(0.0).clip(-0.5, 0.5).to_numpy(dtype=np.float64)
        idio_mom21 = log_ret_1.rolling(21, min_periods=5).sum().fillna(0.0).clip(-0.8, 0.8).to_numpy(dtype=np.float64)
        idio_mom63 = ret_63 * 0.5
        idio_vol_ratio = np.ones(n, dtype=np.float64)
        rel_strength_20 = np.zeros(n, dtype=np.float64)

    # --- 7. Point-in-Time Lagged Macro & VRP (Mandatory lag_steps=1!) ---
    macro_aligned = _align_series_by_date(dates_s, macro_df, ["VIX", "USDINR", "CRUDE", "SP500"], lag_steps=1)
    vix_s = macro_aligned["VIX"].ffill()
    if vix_s.notna().sum() >= 5:
        vix_filled = vix_s.fillna(15.0).clip(lower=5.0, upper=85.0)
        vix_norm = ((vix_filled - 15.0) / 10.0).clip(-1.5, 5.0).to_numpy(dtype=np.float64)
        vix_chg5 = np.log(vix_filled / vix_filled.shift(5).fillna(vix_filled.iloc[0]).clip(lower=5.0)).fillna(0.0).clip(-1.0, 1.0).to_numpy(dtype=np.float64)
        vrp = ((vix_filled / 100.0) - yz_vol).fillna(0.0).clip(-1.0, 1.0).to_numpy(dtype=np.float64)
    else:
        vix_norm = np.zeros(n, dtype=np.float64)
        vix_chg5 = np.zeros(n, dtype=np.float64)
        vrp = np.zeros(n, dtype=np.float64)

    def _macro_ret5(col: str, clip_val: float) -> np.ndarray:
        s = macro_aligned[col].ffill()
        if s.notna().sum() < 6:
            return np.zeros(n, dtype=np.float64)
        prev = s.shift(5).replace(0.0, np.nan)
        return np.log((s / prev).clip(lower=0.2, upper=5.0)).replace([np.inf, -np.inf], np.nan).fillna(0.0).clip(-clip_val, clip_val).to_numpy(dtype=np.float64)

    usdinr_ret5 = _macro_ret5("USDINR", 0.15)
    crude_ret5 = _macro_ret5("CRUDE", 0.50)
    sp500_ret5 = _macro_ret5("SP500", 0.30)

    # --- 8. Cross-Sectional Rank & Calendar Covariates ---
    if xs_stats is not None and not xs_stats.empty and dates_s is not None:
        xs_aligned = _align_series_by_date(dates_s, xs_stats, ["XS_Mom_Mean_21d", "XS_Mom_Std_21d", "XS_Vol_Mean_20d", "XS_Vol_Std_20d"], lag_steps=0)
        raw_m21 = pd.Series(log_ret_1.rolling(21, min_periods=5).sum().fillna(0.0).to_numpy(dtype=np.float64))
        xs_m_mean = xs_aligned["XS_Mom_Mean_21d"].fillna(0.0)
        xs_m_std = xs_aligned["XS_Mom_Std_21d"].replace(0.0, np.nan).fillna(0.05)
        xs_mom_rank = np.tanh((raw_m21 - xs_m_mean) / (xs_m_std + 1e-4)).fillna(0.0).to_numpy(dtype=np.float64)

        xs_v_mean = xs_aligned["XS_Vol_Mean_20d"].fillna(0.25)
        xs_v_std = xs_aligned["XS_Vol_Std_20d"].replace(0.0, np.nan).fillna(0.10)
        xs_vol_rank = np.tanh((yz_vol - xs_v_mean) / (xs_v_std + 1e-4)).fillna(0.0).to_numpy(dtype=np.float64)
    else:
        xs_mom_rank = np.zeros(n, dtype=np.float64)
        xs_vol_rank = np.zeros(n, dtype=np.float64)

    if dates_s is not None:
        dt_parsed = pd.to_datetime(dates_s, errors="coerce")
        dow = dt_parsed.dt.dayofweek.fillna(0).to_numpy(dtype=np.float64)
        dom = dt_parsed.dt.day.fillna(15).to_numpy(dtype=np.float64)
        dow_sin = np.sin(2.0 * np.pi * dow / 5.0)
        dow_cos = np.cos(2.0 * np.pi * dow / 5.0)
        dom_sin = np.sin(2.0 * np.pi * (dom - 1.0) / 31.0)
    else:
        dow_sin = np.zeros(n, dtype=np.float64)
        dow_cos = np.ones(n, dtype=np.float64)
        dom_sin = np.zeros(n, dtype=np.float64)

    extra_cols = np.column_stack([
        ffd_close_z,
        ffd_vol_z,
        frac_diff_div,
        deliv_val_ratio,
        deliv_z60,
        deliv_ret_div,
        trades_avg_ratio,
        has_deliv_data,
        yz_vol.to_numpy(dtype=np.float64),
        vol_of_vol,
        overnight_ret.to_numpy(dtype=np.float64),
        intraday_ret.to_numpy(dtype=np.float64),
        overnight_intraday_div5,
        amihud_z,
        parkinson_vol,
        ret_63,
        ret_126,
        mom_12_1,
        ret_skew_20,
        ret_autocorr_20,
        beta_60_np,
        down_beta_np,
        idio_mom5,
        idio_mom21,
        idio_mom63,
        idio_vol_ratio,
        rel_strength_20,
        vix_norm,
        vix_chg5,
        vrp,
        usdinr_ret5,
        crude_ret5,
        sp500_ret5,
        xs_mom_rank,
        xs_vol_rank,
        dow_sin,
        dow_cos,
        dom_sin,
    ])

    extra_cols = np.nan_to_num(extra_cols, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)
    full = np.hstack([base18.astype(np.float32), extra_cols])
    return full, list(ALPHA_FEATURE_NAMES_V2)
