"""
QuantCopilot AI - Point-in-Time Target Construction & Triple-Barrier Labeling (Phase 1: P1-03)

Generates training-only targets strictly separated from feature_engine:
  1. Beta-neutral, trailing-volatility-normalized forward residual excess returns across horizons [1, 3, 5, 10, 20]
  2. Triple-Barrier 3-class labels (0=BEARISH, 1=SIDEWAYS, 2=BULLISH) using asymmetric profit-take / stop-loss barriers
"""

from typing import Dict, Iterable, Optional, Tuple
import numpy as np
import pandas as pd

from ml_service.feature_engine_v2 import _align_series_by_date


def _compute_causal_vol_and_beta(
    df: pd.DataFrame,
    market_df: Optional[pd.DataFrame] = None,
    beta_window: int = 60,
    vol_window: int = 20,
) -> Tuple[pd.Series, pd.Series, pd.Series, Optional[pd.Series]]:
    close = pd.to_numeric(df["Close"], errors="coerce").ffill().clip(lower=1e-4)
    log_ret = np.log(close / close.shift(1).fillna(close.iloc[0])).fillna(0.0).clip(-0.35, 0.35)
    # Strictly backward EWMA/rolling daily volatility floored to prevent blowups in low-vol pockets
    sigma_t = (
        log_ret.ewm(span=vol_window, min_periods=max(5, vol_window // 2)).std(bias=False)
        .fillna(log_ret.expanding(min_periods=2).std().fillna(0.015))
        .clip(lower=0.005, upper=0.12)
    )

    if market_df is not None and not market_df.empty and "Date" in df.columns:
        mkt_aligned = _align_series_by_date(pd.Series(df["Date"].values), market_df, ["Close"], lag_steps=0)["Close"]
        if mkt_aligned.notna().sum() >= 20:
            mkt_close = mkt_aligned.ffill().clip(lower=1e-4)
            mkt_ret = np.log(mkt_close / mkt_close.shift(1).fillna(mkt_close.iloc[0])).fillna(0.0).clip(-0.25, 0.25)
            cov_im = log_ret.rolling(beta_window, min_periods=15).cov(mkt_ret)
            var_m = mkt_ret.rolling(beta_window, min_periods=15).var().replace(0.0, np.nan)
            beta_t = (cov_im / var_m).replace([np.inf, -np.inf], np.nan).fillna(1.0).clip(0.0, 2.5)
            return close, sigma_t, beta_t, mkt_close

    beta_t = pd.Series(np.ones(len(df), dtype=np.float64), index=df.index)
    return close, sigma_t, beta_t, None


def compute_excess_return_targets(
    df: pd.DataFrame,
    market_df: Optional[pd.DataFrame] = None,
    horizons: Iterable[int] = (1, 3, 5, 10, 20),
    beta_window: int = 60,
    vol_window: int = 20,
    clip_z: float = 6.0,
) -> pd.DataFrame:
    """
    Computes forward residual excess returns normalized by causal t volatility * sqrt(h):
      y_{t,h} = clip((r_{t->t+h} - beta_t * r_{mkt, t->t+h}) / (sigma_t * sqrt(h)), -clip_z, clip_z)
    Rows within [len(df)-h:] remain NaN so models never train on incomplete horizons.
    """
    close, sigma_t, beta_t, mkt_close = _compute_causal_vol_and_beta(
        df, market_df=market_df, beta_window=beta_window, vol_window=vol_window
    )
    out = pd.DataFrame(index=df.index)
    out["sigma_t"] = sigma_t.to_numpy(dtype=np.float64)
    out["beta_t"] = beta_t.to_numpy(dtype=np.float64)

    for h in horizons:
        fwd_price = close.shift(-h)
        raw_ret = (fwd_price / close) - 1.0
        if mkt_close is not None:
            mkt_fwd = (mkt_close.shift(-h) / mkt_close) - 1.0
            mkt_fwd_safe = mkt_fwd.where(np.isfinite(mkt_fwd), 0.0)
            resid_ret = raw_ret - beta_t * mkt_fwd_safe
        else:
            resid_ret = raw_ret

        scale = sigma_t * np.sqrt(float(h))
        norm_y = (resid_ret / scale).clip(-clip_z, clip_z)
        out[f"raw_ret_h{h}"] = raw_ret.to_numpy(dtype=np.float64)
        out[f"resid_ret_h{h}"] = resid_ret.to_numpy(dtype=np.float64)
        out[f"target_ret_h{h}"] = norm_y.to_numpy(dtype=np.float64)

    return out


def compute_triple_barrier_labels(
    df: pd.DataFrame,
    horizon: int = 20,
    pt_mult: float = 1.25,
    sl_mult: float = 1.0,
    vol_window: int = 20,
    market_df: Optional[pd.DataFrame] = None,
    min_warmup: int = 30,
) -> pd.DataFrame:
    """
    Triple-Barrier classification labels:
      2 = BULLISH (upper barrier touched first, or terminal excess move >= +0.5*sigma*sqrt(h))
      1 = SIDEWAYS (neither barrier hit and terminal return inside deadband)
      0 = BEARISH (lower barrier touched first, or terminal excess move <= -0.5*sigma*sqrt(h))
     -1 = INVALID (warmup prefix or incomplete future tail [N-horizon:])
    """
    close, sigma_t, beta_t, mkt_close = _compute_causal_vol_and_beta(
        df, market_df=market_df, beta_window=60, vol_window=vol_window
    )
    high = pd.to_numeric(df.get("High", close), errors="coerce").fillna(close).to_numpy(dtype=np.float64)
    low = pd.to_numeric(df.get("Low", close), errors="coerce").fillna(close).to_numpy(dtype=np.float64)
    c_arr = close.to_numpy(dtype=np.float64)
    sig_arr = sigma_t.to_numpy(dtype=np.float64)
    beta_arr = beta_t.to_numpy(dtype=np.float64)
    m_arr = mkt_close.to_numpy(dtype=np.float64) if mkt_close is not None else None

    n = len(df)
    labels = np.full(n, -1, dtype=np.int64)
    barrier_rets = np.full(n, np.nan, dtype=np.float64)
    touch_steps = np.full(n, horizon, dtype=np.int64)

    deadband_mult = 0.35
    scale_h = np.sqrt(float(horizon))

    for t in range(min_warmup, max(min_warmup, n - horizon)):
        c0 = c_arr[t]
        vol_h = sig_arr[t] * scale_h
        up_thresh = pt_mult * vol_h
        dn_thresh = sl_mult * vol_h

        m0 = m_arr[t] if (m_arr is not None and np.isfinite(m_arr[t]) and m_arr[t] > 0) else None
        bt = beta_arr[t]

        hit_label = None
        hit_ret = None
        hit_step = horizon

        for k in range(1, horizon + 1):
            idx = t + k
            mkt_adj = bt * ((m_arr[idx] / m0) - 1.0) if (m0 is not None and np.isfinite(m_arr[idx])) else 0.0
            hi_ex = ((high[idx] / c0) - 1.0) - mkt_adj
            lo_ex = ((low[idx] / c0) - 1.0) - mkt_adj
            cl_ex = ((c_arr[idx] / c0) - 1.0) - mkt_adj

            hit_up = hi_ex >= up_thresh
            hit_dn = lo_ex <= -dn_thresh
            if hit_up and not hit_dn:
                hit_label = 2
                hit_ret = up_thresh
                hit_step = k
                break
            elif hit_dn and not hit_up:
                hit_label = 0
                hit_ret = -dn_thresh
                hit_step = k
                break
            elif hit_up and hit_dn:
                if cl_ex >= 0:
                    hit_label = 2
                    hit_ret = up_thresh
                else:
                    hit_label = 0
                    hit_ret = -dn_thresh
                hit_step = k
                break

        if hit_label is None:
            mkt_adj = bt * ((m_arr[t + horizon] / m0) - 1.0) if (m0 is not None and np.isfinite(m_arr[t + horizon])) else 0.0
            term_ex = ((c_arr[t + horizon] / c0) - 1.0) - mkt_adj
            hit_ret = term_ex
            if term_ex >= deadband_mult * vol_h:
                hit_label = 2
            elif term_ex <= -deadband_mult * vol_h:
                hit_label = 0
            else:
                hit_label = 1

        labels[t] = hit_label
        barrier_rets[t] = float(hit_ret)
        touch_steps[t] = int(hit_step)

    return pd.DataFrame({
        "tb_label": labels,
        "tb_ret": barrier_rets,
        "tb_touch_step": touch_steps,
    }, index=df.index)
