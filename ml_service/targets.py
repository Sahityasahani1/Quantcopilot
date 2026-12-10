"""
QuantCopilot AI - Point-in-Time Target Construction & Triple-Barrier Labeling (Phase 1: P1-03)

Generates training-only targets strictly separated from feature_engine:
  1. Beta-neutral, trailing-volatility-normalized forward residual excess returns across horizons [1, 3, 5, 10, 20]
  2. Triple-Barrier 3-class labels (0=BEARISH, 1=SIDEWAYS, 2=BULLISH) using asymmetric profit-take / stop-loss barriers
"""

from typing import Dict, Iterable, Optional, Sequence, Tuple, Union
import numpy as np
import pandas as pd

from ml_service.feature_engine_v2 import _align_series_by_date


# Calibrated triple-barrier presets. Horizon 20 / MID reproduces the legacy
# (pt_mult=1.25, sl_mult=1.0, deadband_mult=0.35) defaults so existing callers
# keep identical labels.
_BARRIER_HORIZONS: Tuple[int, ...] = (1, 3, 5, 10, 20)
_BARRIER_PRESETS: Dict[int, Tuple[float, float, float]] = {
    1: (0.75, 0.65, 0.20),
    3: (0.90, 0.80, 0.25),
    5: (1.00, 0.90, 0.28),
    10: (1.10, 0.95, 0.30),
    20: (1.25, 1.00, 0.35),
}

# VIX-conditional scaling of (pt_mult, sl_mult, deadband_mult). In HIGH-vol
# regimes barriers/deadbands tighten so SIDEWAYS does not dominate; LOW-vol
# regimes widen them slightly to avoid noise-driven stops.
_VIX_REGIME_SCALE: Dict[str, Tuple[float, float, float]] = {
    "LOW": (1.15, 1.05, 1.20),
    "MID": (1.00, 1.00, 1.00),
    "HIGH": (0.80, 0.90, 0.65),
}

_VIX_REGIME_ALIASES: Dict[str, str] = {
    "LOW": "LOW",
    "CALM": "LOW",
    "MID": "MID",
    "MEDIUM": "MID",
    "NORMAL": "MID",
    "HIGH": "HIGH",
    "ELEVATED": "HIGH",
    "STRESS": "HIGH",
}


def normalise_vix_regime(vix_regime: Optional[Union[str, float]] = None) -> str:
    """Maps a VIX regime label (or numeric VIX level) to LOW/MID/HIGH.

    Numeric levels use standard bands: <15 LOW, <25 MID, otherwise HIGH.
    Unknown labels fall back to MID so callers never crash on feed changes.
    """
    if vix_regime is None:
        return "MID"
    if isinstance(vix_regime, (int, float, np.integer, np.floating)) and not isinstance(vix_regime, bool):
        level = float(vix_regime)
        if not np.isfinite(level):
            return "MID"
        if level < 15.0:
            return "LOW"
        if level < 25.0:
            return "MID"
        return "HIGH"
    key = str(vix_regime).strip().upper()
    return _VIX_REGIME_ALIASES.get(key, "MID")


def _interpolate_horizon_preset(horizon: int) -> Tuple[float, float, float]:
    """Linearly interpolates the preset table for non-anchor horizons."""
    if horizon in _BARRIER_PRESETS:
        return _BARRIER_PRESETS[horizon]
    anchors = np.asarray(_BARRIER_HORIZONS, dtype=np.float64)
    values = np.asarray([_BARRIER_PRESETS[h] for h in _BARRIER_HORIZONS], dtype=np.float64)
    h = float(horizon)
    if h <= anchors[0]:
        return tuple(float(x) for x in values[0])  # type: ignore[return-value]
    if h >= anchors[-1]:
        return tuple(float(x) for x in values[-1])  # type: ignore[return-value]
    out = [float(np.interp(h, anchors, values[:, i])) for i in range(values.shape[1])]
    return out[0], out[1], out[2]


def get_barrier_config(
    horizon: int,
    vix_regime: Optional[Union[str, float]] = None,
) -> Tuple[float, float, float]:
    """Returns calibrated (pt_mult, sl_mult, deadband_mult) for a horizon/VIX regime.

    Args:
        horizon: Forecast horizon in bars; anchor presets exist for 1/3/5/10/20
            and intermediate values are linearly interpolated.
        vix_regime: 'LOW', 'MID', 'HIGH' (case-insensitive), a numeric VIX
            level, or None (treated as MID).
    """
    h = int(horizon)
    if h <= 0:
        raise ValueError(f"horizon must be a positive integer, got {horizon!r}")
    regime = normalise_vix_regime(vix_regime)
    base_pt, base_sl, base_db = _interpolate_horizon_preset(h)
    scale_pt, scale_sl, scale_db = _VIX_REGIME_SCALE[regime]
    return (
        round(base_pt * scale_pt, 4),
        round(base_sl * scale_sl, 4),
        round(base_db * scale_db, 4),
    )


def compute_label_uniqueness_weights(
    asset_ids: Sequence,
    start_indices: Sequence[int],
    end_indices: Sequence[int],
) -> np.ndarray:
    """Lopez de Prado average-uniqueness weights for overlapping labels.

    For every asset-bar t the concurrency c_t is the number of labels covering
    that bar *within the same asset*. A label spanning bars [start_i, end_i]
    receives ``u_i = mean(1 / c_t for t in [start_i, end_i])``. Non-overlapping
    labels therefore get weight 1.0, while N labels sharing the same span each
    get 1/N. The result is a float32 array in (0, 1] suitable as sample weights.

    Indices are positional bar indices (inclusive on both ends) and are
    interpreted independently per asset, so cross-asset panel rows never
    inflate one another's concurrency counts.
    """
    assets = np.asarray(asset_ids)
    starts = np.asarray(start_indices, dtype=np.int64).reshape(-1)
    ends = np.asarray(end_indices, dtype=np.int64).reshape(-1)

    if not (len(assets) == len(starts) == len(ends)):
        raise ValueError(
            "asset_ids, start_indices and end_indices must have identical lengths "
            f"({len(assets)}, {len(starts)}, {len(ends)})"
        )
    if starts.size == 0:
        return np.zeros(0, dtype=np.float32)
    if np.any(starts < 0):
        raise ValueError("start_indices must be non-negative positional bar indices")
    if np.any(ends < starts):
        raise ValueError("end_indices must be >= start_indices for every label")

    weights = np.zeros(len(starts), dtype=np.float32)
    for asset in pd.unique(assets):
        mask = assets == asset
        asset_starts = starts[mask]
        asset_ends = ends[mask]
        lo = int(asset_starts.min())
        hi = int(asset_ends.max())

        # Difference-array sweep gives concurrency for every bar in [lo, hi].
        delta = np.zeros(hi - lo + 2, dtype=np.float64)
        np.add.at(delta, asset_starts - lo, 1.0)
        np.add.at(delta, asset_ends - lo + 1, -1.0)
        concurrency = np.maximum(np.cumsum(delta[:-1]), 1.0)
        inv_concurrency = 1.0 / concurrency

        # Prefix sums allow O(1) average uniqueness per interval.
        prefix = np.concatenate(([0.0], np.cumsum(inv_concurrency)))
        spans = (asset_ends - asset_starts + 1).astype(np.float64)
        avg_uniqueness = (prefix[asset_ends - lo + 1] - prefix[asset_starts - lo]) / spans
        weights[mask] = np.clip(avg_uniqueness, 1e-12, 1.0).astype(np.float32)

    return weights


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
    pt_mult: Optional[float] = None,
    sl_mult: Optional[float] = None,
    vol_window: int = 20,
    market_df: Optional[pd.DataFrame] = None,
    min_warmup: int = 30,
    deadband_mult: Optional[float] = None,
    vix_regime: Optional[Union[str, float]] = None,
) -> pd.DataFrame:
    """
    Triple-Barrier classification labels:
      2 = BULLISH (upper barrier touched first, or terminal excess move >= +deadband*sigma*sqrt(h))
      1 = SIDEWAYS (neither barrier hit and terminal return inside deadband)
      0 = BEARISH (lower barrier touched first, or terminal excess move <= -deadband*sigma*sqrt(h))
     -1 = INVALID (warmup prefix or incomplete future tail [N-horizon:])

    Barrier multipliers default to ``get_barrier_config(horizon, vix_regime)`` so
    each horizon/VIX regime gets calibrated thresholds. Explicit ``pt_mult``,
    ``sl_mult`` or ``deadband_mult`` values still override the preset, preserving
    the previous API (horizon=20/MID reproduces the legacy 1.25/1.0/0.35 labels).
    """
    cfg_pt, cfg_sl, cfg_db = get_barrier_config(horizon, vix_regime)
    pt_mult = cfg_pt if pt_mult is None else float(pt_mult)
    sl_mult = cfg_sl if sl_mult is None else float(sl_mult)
    deadband_mult = cfg_db if deadband_mult is None else float(deadband_mult)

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
