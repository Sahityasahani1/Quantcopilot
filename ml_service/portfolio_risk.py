"""
QuantCopilot AI - Authentic Portfolio Risk Engine: Historical/Cornish-Fisher VaR, CVaR & NAV Analytics (Phase 2: P2-05)

Eliminates hardcoded portfolio risk constants (`sharpe=2.85`, `var_99=18200.0`, `totalCurrent * 0.028`)
using genuine Historical Simulation, Ledoit-Wolf Shrinkage Covariance, Cornish-Fisher skewness/kurtosis
VaR, Expected Shortfall (CVaR), and realized NAV Sharpe/Sortino/Beta calculations.
"""

import logging
import math
import os
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
from scipy import stats
from sklearn.covariance import LedoitWolf

logger = logging.getLogger("portfolio_risk")

DATA_CACHE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "data_cache"))


def load_symbol_close_series(symbol: str, lookback_days: int = 504) -> Optional[pd.Series]:
    clean = symbol.replace("-EQ", "").replace(".NS", "").replace(".BO", "").strip().upper()
    for fname in (f"{clean}-EQ.csv", f"{clean}.csv"):
        fp = os.path.join(DATA_CACHE_DIR, fname)
        if os.path.exists(fp):
            try:
                df = pd.read_csv(fp, usecols=["Date", "Close"])
                df["Date"] = pd.to_datetime(df["Date"]).dt.strftime("%Y-%m-%d")
                df["Close"] = pd.to_numeric(df["Close"], errors="coerce")
                df = df.dropna().drop_duplicates(subset=["Date"], keep="last").sort_values("Date").tail(lookback_days + 1)
                if len(df) >= 20:
                    return pd.Series(df["Close"].to_numpy(dtype=np.float64), index=df["Date"].to_numpy())
            except Exception as exc:
                logger.debug(f"Failed loading close cache for {clean}: {exc}")
    return None


def compute_portfolio_var_cvar(
    positions: List[Dict[str, Any]],
    history_map: Optional[Dict[str, pd.Series]] = None,
    confidence: float = 0.99,
    lookback_days: int = 252,
) -> Dict[str, Any]:
    """
    Computes genuine portfolio risk metrics from active positions & adjusted historical returns:
      - Historical Simulation VaR(99%) & CVaR / Expected Shortfall(99%)
      - Parametric Ledoit-Wolf Shrinkage VaR(99%)
      - Cornish-Fisher skewness & excess-kurtosis adjusted VaR(99%)
    Returns zeroed VaR with `insufficient_history=True` if positions are empty or < 15 overlapping days exist.
    """
    if not positions:
        return {
            "var_99": 0.0,
            "cvar_99": 0.0,
            "parametric_var_99": 0.0,
            "cornish_fisher_var_99": 0.0,
            "var_99_pct": 0.0,
            "cvar_99_pct": 0.0,
            "portfolio_vol_annual_pct": 0.0,
            "gross_exposure": 0.0,
            "net_exposure": 0.0,
            "lookback_days": 0,
            "insufficient_history": True,
        }

    # Build exposure dictionary per cleaned symbol
    sym_exposures: Dict[str, float] = {}
    gross_exp = 0.0
    net_exp = 0.0
    for pos in positions:
        sym = str(pos.get("symbol", "")).replace("-EQ", "").strip().upper()
        if not sym:
            continue
        qty = float(pos.get("quantity", 0.0) or 0.0)
        cur_p = float(pos.get("current_price") or pos.get("entry_price") or 0.0)
        side = str(pos.get("side", "LONG")).upper()
        lev = float(pos.get("leverage", 1.0) or 1.0)
        mult = -1.0 if side == "SHORT" else 1.0
        notional = qty * cur_p * lev
        signed = notional * mult
        sym_exposures[sym] = sym_exposures.get(sym, 0.0) + signed
        gross_exp += abs(notional)
        net_exp += signed

    if gross_exp <= 0.0:
        return {
            "var_99": 0.0,
            "cvar_99": 0.0,
            "parametric_var_99": 0.0,
            "cornish_fisher_var_99": 0.0,
            "var_99_pct": 0.0,
            "cvar_99_pct": 0.0,
            "portfolio_vol_annual_pct": 0.0,
            "gross_exposure": 0.0,
            "net_exposure": 0.0,
            "lookback_days": 0,
            "insufficient_history": True,
        }

    ret_cols: Dict[str, pd.Series] = {}
    hmap = history_map or {}
    for sym in sym_exposures:
        s = hmap.get(sym)
        if s is None:
            s = load_symbol_close_series(sym, lookback_days=lookback_days)
        if s is not None and len(s) >= 15:
            if not isinstance(s, pd.Series):
                s = pd.Series(np.asarray(s, dtype=np.float64))
            r = s.pct_change().replace([np.inf, -np.inf], np.nan).dropna()
            if len(r) >= 15:
                ret_cols[sym] = r

    if not ret_cols:
        return {
            "var_99": 0.0,
            "cvar_99": 0.0,
            "parametric_var_99": 0.0,
            "cornish_fisher_var_99": 0.0,
            "var_99_pct": 0.0,
            "cvar_99_pct": 0.0,
            "portfolio_vol_annual_pct": 0.0,
            "gross_exposure": round(gross_exp, 2),
            "net_exposure": round(net_exp, 2),
            "lookback_days": 0,
            "insufficient_history": True,
        }

    ret_df = pd.DataFrame(ret_cols).dropna(how="any").tail(lookback_days)
    if len(ret_df) < 15:
        # Try inner union across symbols with zero fill on isolated single missing holidays
        ret_df = pd.DataFrame(ret_cols).fillna(0.0).tail(lookback_days)

    if len(ret_df) < 15:
        return {
            "var_99": 0.0,
            "cvar_99": 0.0,
            "parametric_var_99": 0.0,
            "cornish_fisher_var_99": 0.0,
            "var_99_pct": 0.0,
            "cvar_99_pct": 0.0,
            "portfolio_vol_annual_pct": 0.0,
            "gross_exposure": round(gross_exp, 2),
            "net_exposure": round(net_exp, 2),
            "lookback_days": int(len(ret_df)),
            "insufficient_history": True,
        }

    active_syms = list(ret_df.columns)
    exp_vec = np.asarray([sym_exposures[s] for s in active_syms], dtype=np.float64)
    mat_r = ret_df[active_syms].to_numpy(dtype=np.float64)

    # Daily rupee PnL distribution & normalized portfolio return series
    daily_pnl = mat_r @ exp_vec
    daily_ret = daily_pnl / gross_exp

    alpha = 1.0 - float(confidence)
    q_pnl = float(np.quantile(daily_pnl, alpha))
    hist_var_inr = max(0.0, -q_pnl)
    tail_losses = daily_pnl[daily_pnl <= q_pnl]
    cvar_inr = max(hist_var_inr, float(-np.mean(tail_losses)) if len(tail_losses) > 0 else hist_var_inr)

    # Ledoit-Wolf shrinkage covariance parametric VaR + Cornish-Fisher adjustment
    try:
        lw = LedoitWolf(assume_centered=False).fit(mat_r)
        cov = lw.covariance_
    except Exception:
        cov = np.cov(mat_r, rowvar=False) if mat_r.shape[1] > 1 else np.array([[np.var(mat_r, ddof=1)]])

    port_var = float(exp_vec @ cov @ exp_vec)
    port_std_inr = math.sqrt(max(0.0, port_var))
    port_std_pct = port_std_inr / gross_exp
    mean_pnl = float(np.mean(daily_pnl))

    z = float(stats.norm.ppf(confidence))
    param_var_inr = max(0.0, z * port_std_inr - mean_pnl)

    skew = float(stats.skew(daily_ret, bias=False)) if len(daily_ret) >= 5 else 0.0
    kurt_ex = float(stats.kurtosis(daily_ret, fisher=True, bias=False)) if len(daily_ret) >= 6 else 0.0
    # Left-tail Cornish-Fisher expansion evaluates loss quantile (-z_alpha = z for loss sign flip -> invert skew sign)
    s_loss = -skew
    z_cf = (
        z
        + ((z ** 2 - 1.0) * s_loss) / 6.0
        + ((z ** 3 - 3.0 * z) * kurt_ex) / 24.0
        - ((2.0 * (z ** 3) - 5.0 * z) * (s_loss ** 2)) / 36.0
    )
    z_cf = max(1.0, min(6.0, z_cf))
    cf_var_inr = max(0.0, z_cf * port_std_inr - mean_pnl)

    return {
        "var_99": round(cf_var_inr if len(daily_ret) >= 30 else hist_var_inr, 2),
        "cvar_99": round(cvar_inr, 2),
        "historical_var_99": round(hist_var_inr, 2),
        "parametric_var_99": round(param_var_inr, 2),
        "cornish_fisher_var_99": round(cf_var_inr, 2),
        "var_99_pct": round((hist_var_inr / gross_exp) * 100.0, 3),
        "cvar_99_pct": round((cvar_inr / gross_exp) * 100.0, 3),
        "portfolio_vol_annual_pct": round(port_std_pct * math.sqrt(252.0) * 100.0, 2),
        "gross_exposure": round(gross_exp, 2),
        "net_exposure": round(net_exp, 2),
        "lookback_days": int(len(daily_ret)),
        "insufficient_history": False,
    }


def compute_nav_performance(
    nav_returns: Sequence[float],
    benchmark_returns: Optional[Sequence[float]] = None,
    risk_free_annual: float = 0.065,
) -> Dict[str, Any]:
    """
    Computes realized Sharpe, Sortino, Max Drawdown & Beta from actual daily NAV history.
    Returns zeroed metrics with `insufficient_history=True` when < 5 NAV days exist.
    """
    r = np.asarray(nav_returns, dtype=np.float64)
    r = r[np.isfinite(r)]
    if len(r) < 5:
        return {
            "sharpe_ratio": 0.0,
            "sortino_ratio": 0.0,
            "max_drawdown_pct": 0.0,
            "beta_nifty": None,
            "nav_days": int(len(r)),
            "insufficient_history": True,
        }

    rf_daily = float(risk_free_annual) / 252.0
    ex = r - rf_daily
    std = float(np.std(ex, ddof=1))
    sharpe = (float(np.mean(ex)) / std) * math.sqrt(252.0) if std > 1e-12 else 0.0

    down = ex[ex < 0.0]
    down_std = float(np.sqrt(np.mean(down ** 2))) if len(down) > 0 else 0.0
    sortino = (float(np.mean(ex)) / down_std) * math.sqrt(252.0) if down_std > 1e-12 else 0.0

    eq = np.cumprod(1.0 + r)
    peaks = np.maximum.accumulate(eq)
    max_dd = float(np.max((peaks - eq) / np.maximum(peaks, 1e-9)) * 100.0)

    beta = None
    if benchmark_returns is not None and len(benchmark_returns) == len(nav_returns):
        bm = np.asarray(benchmark_returns, dtype=np.float64)
        mask = np.isfinite(bm) & np.isfinite(np.asarray(nav_returns, dtype=np.float64))
        if mask.sum() >= 5:
            var_b = float(np.var(bm[mask], ddof=1))
            if var_b > 1e-12:
                cov_pb = float(np.cov(np.asarray(nav_returns, dtype=np.float64)[mask], bm[mask], ddof=1)[0, 1])
                beta = round(cov_pb / var_b, 3)

    return {
        "volatility_annualized_pct": round(std * math.sqrt(252.0) * 100.0, 2),
        "sharpe_ratio": round(sharpe, 3),
        "sortino_ratio": round(sortino, 3),
        "max_drawdown_pct": round(max_dd, 2),
        "beta_nifty": beta,
        "nav_days": int(len(r)),
        "insufficient_history": False,
    }
