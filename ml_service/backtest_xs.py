"""QuantCopilot AI - Week 0 Cross-Sectional Edge & Cost Reality Check.

Consumes the already-produced out-of-fold cache (``ml_service/checkpoints/oof_cache.npz``)
and answers two questions *before* any retraining:

1. Does the `h`-day ranking edge survive **real Indian transaction costs**?
   - Cash delivery: STT 0.10% both sides, brokerage 0.03%, exchange, SEBI, stamp, GST.
   - Single-stock futures: STT 0.02% sell side, brokerage 0.01%, etc.
   - Slippage is a scenario knob (0/5/10/20/40 bps per side) because impact needs ADV.
2. Is the search itself overfit? ``validation.compute_pbo`` runs CSCV over every
   portfolio variant tested here (signal family x quantile x leg mode x neutralisation).

Portfolios are **non-overlapping**: signals at date ``t`` are held for exactly ``h``
trading days, so realised period returns never overlap and Sharpe is not inflated.

Sector neutrality uses an optional symbol->sector JSON (with OTHER as fallback).
Execution returns can be computed from cached OHLC bars using close or next_open fills.

Run:
    python -m ml_service.backtest_xs
    python -m ml_service.backtest_xs --horizons 5 20 --write-report
"""

from __future__ import annotations

import argparse
import json
import math
import os
import time
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from ml_service.validation import compute_pbo

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CHECKPOINT_DIR = os.path.join(REPO_ROOT, "ml_service", "checkpoints")
OOF_CACHE_PATH = os.path.join(CHECKPOINT_DIR, "oof_cache.npz")
DATA_CACHE_DIR = os.path.join(REPO_ROOT, "ml_service", "data_cache")
REPORT_PATH = os.path.join(CHECKPOINT_DIR, "xs_backtest_report.json")

TRADING_DAYS = 252
EPS = 1e-12

# --------------------------------------------------------------------------- #
# Cost model (decimal of traded notional, per side)
# --------------------------------------------------------------------------- #
def cash_cost_rate(side: str, brokerage_bps: float = 3.0) -> float:
    """Indian cash-equity delivery statutory + brokerage rate for one side."""
    brokerage = brokerage_bps / 10_000.0
    stt = 0.0010                      # 0.10% delivery, both sides
    exchange = 0.0000345              # NSE transaction charge
    sebi = 0.000001
    stamp = 0.00015 if side.upper() == "BUY" else 0.0
    gst = 0.18 * (brokerage + exchange + sebi)
    return brokerage + stt + exchange + sebi + stamp + gst


def futures_cost_rate(side: str, brokerage_bps: float = 1.0) -> float:
    """Single-stock futures (carry-forward) statutory + brokerage rate for one side."""
    brokerage = brokerage_bps / 10_000.0
    stt = 0.0002 if side.upper() == "SELL" else 0.0   # 0.02% sell side (post Oct-2024)
    exchange = 0.000019
    sebi = 0.000001
    stamp = 0.00002 if side.upper() == "BUY" else 0.0
    gst = 0.18 * (brokerage + exchange + sebi)
    return brokerage + stt + exchange + sebi + stamp + gst


def trading_cost(traded_buy: float, traded_sell: float, instrument: str, slippage_bps: float) -> float:
    if traded_buy <= 0.0 and traded_sell <= 0.0:
        return 0.0
    rate = futures_cost_rate if instrument.lower().startswith("futures") else cash_cost_rate
    statutory = traded_buy * rate("BUY") + traded_sell * rate("SELL")
    slip = (traded_buy + traded_sell) * (slippage_bps / 10_000.0)
    return statutory + slip


# --------------------------------------------------------------------------- #
# Data loading
# --------------------------------------------------------------------------- #
def _col(cache: Dict[str, np.ndarray], key: str, q50_slice: bool = False) -> np.ndarray:
    arr = np.asarray(cache[key])
    if q50_slice and arr.ndim == 2:
        return arr[:, 2]
    return arr


def load_oof_panel(cache_path: str = OOF_CACHE_PATH, horizon: int = 20,
                   fill_mode: str = "close", data_dir: str = DATA_CACHE_DIR) -> pd.DataFrame:
    """Build a tidy (date, symbol, prediction, realised) panel for one horizon."""
    cache = np.load(cache_path, allow_pickle=True)
    p = f"h{horizon}"
    df = pd.DataFrame(
        {
            "date": _col(cache, f"{p}_dates").astype(str),
            "symbol": _col(cache, f"{p}_syms").astype(str),
            "y_raw": _col(cache, f"{p}_y_raw").astype(np.float64),
            "y_true": _col(cache, f"{p}_y_true").astype(np.float64),
            "q50": _col(cache, f"{p}_q50").astype(np.float64),
            "lgb": _col(cache, f"{p}_lgb_q50", q50_slice=True).astype(np.float64),
            "cat": _col(cache, f"{p}_cat_q50", q50_slice=True).astype(np.float64),
            "ridge": _col(cache, f"{p}_ridge_p").astype(np.float64),
            "sigma": _col(cache, f"{p}_sigma").astype(np.float64),
            "beta": _col(cache, f"{p}_beta").astype(np.float64),
        }
    )
    if fill_mode == "next_open":
        # Compute Close[t+h] / Open[t+1] - 1 from each asset's own trading calendar.
        # This avoids relying on cached close-to-close labels for an open execution.
        next_open_returns: Dict[Tuple[str, str], float] = {}
        for symbol in df["symbol"].unique():
            path = _symbol_file(data_dir, str(symbol))
            if not path:
                continue
            try:
                bars = pd.read_csv(path, usecols=["Date", "Open", "Close"])
                bars["date"] = pd.to_datetime(bars["Date"]).dt.strftime("%Y-%m-%d")
                bars["Open"] = pd.to_numeric(bars["Open"], errors="coerce")
                bars["Close"] = pd.to_numeric(bars["Close"], errors="coerce")
                bars = bars.dropna(subset=["Open", "Close"]).drop_duplicates("date", keep="last").sort_values("date")
                opens = bars["Open"].to_numpy(dtype=np.float64)
                closes = bars["Close"].to_numpy(dtype=np.float64)
                dates = bars["date"].to_numpy()
                for start, date in enumerate(dates):
                    entry = start + 1
                    exit_idx = start + horizon
                    if exit_idx < len(bars) and opens[entry] > 0:
                        next_open_returns[(str(symbol), str(date))] = float(closes[exit_idx] / opens[entry] - 1.0)
            except (OSError, ValueError, KeyError, pd.errors.ParserError):
                continue
        vals = [next_open_returns.get((str(s), str(d)), np.nan)
                for s, d in zip(df["symbol"], df["date"])]
        df["y_raw"] = np.asarray(vals, dtype=np.float64)
        df["y_raw"] = df["y_raw"].where(np.isfinite(df["y_raw"]), np.nan)
    elif fill_mode != "close":
        raise ValueError(f"unknown fill mode: {fill_mode}")
    return df


def build_signal(panel: pd.DataFrame, kind: str, horizon: int) -> pd.Series:
    """Predicted residual return sign/level. ``q50`` is already cross-sectionally meaningful."""
    if kind == "precomputed":
        if "signal" not in panel.columns:
            raise ValueError("signal_kind='precomputed' requires a 'signal' column")
        return panel["signal"]
    if kind == "q50":
        return panel["q50"]
    if kind == "calibrated":
        return panel["q50"] * panel["sigma"] * math.sqrt(float(horizon))
    if kind == "lgb":
        return panel["lgb"]
    if kind == "cat":
        return panel["cat"]
    if kind == "ridge":
        return panel["ridge"]
    raise ValueError(f"unknown signal kind: {kind}")


# --------------------------------------------------------------------------- #
# Portfolio construction
# --------------------------------------------------------------------------- #
def _neutralise(signal: np.ndarray, beta: np.ndarray, method: str) -> np.ndarray:
    s = signal - float(np.nanmean(signal))
    if method == "beta":
        b = beta - float(np.nanmean(beta))
        denom = float(np.dot(b, b))
        if denom > EPS:
            s = s - (float(np.dot(s, b)) / denom) * b
    return s


def _sector_demean(signal: np.ndarray, sectors: Sequence[str]) -> np.ndarray:
    """Remove each date's sector mean while preserving within-sector rankings."""
    s = np.asarray(signal, dtype=np.float64).copy()
    labels = np.asarray(sectors, dtype=str)
    for sector in np.unique(labels):
        idx = labels == sector
        s[idx] -= float(np.nanmean(s[idx]))
    return s


def weights_for_date(
    group: pd.DataFrame,
    signal: np.ndarray,
    quantile: float,
    mode: str,
    neutralise: str,
    sector_map: Optional[Dict[str, str]] = None,
) -> Optional[pd.Series]:
    """AUM-fraction weights for one rebalance date, indexed by symbol.

    Gross is 2 for long/short and 1 for long-only. Indexing by symbol is what makes
    turnover (and therefore cost) measurement correct across rebalances.
    """
    n = len(group)
    if n < 8:
        return None
    beta = group["beta"].to_numpy(dtype=np.float64)
    ok = np.isfinite(signal) & np.isfinite(beta) & np.isfinite(group["y_raw"].to_numpy(dtype=np.float64))
    if int(ok.sum()) < 8:
        return None
    group = group.loc[ok]
    signal = signal[ok]
    sectors = np.asarray([((sector_map or {}).get(str(sym), "OTHER"))
                          for sym in group["symbol"].to_numpy()], dtype=str)
    if mode == "long_short_sector":
        s = _sector_demean(signal, sectors)
        if neutralise == "beta":
            s = _neutralise(s, group["beta"].to_numpy(dtype=np.float64), "beta")
    else:
        s = _neutralise(signal, group["beta"].to_numpy(dtype=np.float64), neutralise)
    order = np.argsort(-s)
    k = max(1, int(round(len(group) * quantile)))
    long_pos = order[:k]
    w = pd.Series(0.0, index=group["symbol"].to_numpy())
    beta_arr = group["beta"].to_numpy(dtype=np.float64)
    if mode == "long_only":
        w.iloc[long_pos] = 1.0 / k
    elif mode == "long_short_sector":
        # Each eligible sector carries equal long and short gross weight.
        eligible = [sec for sec in np.unique(sectors)
                    if sec != "OTHER" and int(np.sum(sectors == sec)) >= 4]
        if not eligible:
            return None
        w[:] = 0.0
        sector_budget = 1.0 / len(eligible)
        for sec in eligible:
            members = np.flatnonzero(sectors == sec)
            sector_order = members[np.argsort(-s[members])]
            sec_k = max(1, min(len(members) // 2, int(round(len(members) * quantile))))
            long_pos, short_pos = sector_order[:sec_k], sector_order[-sec_k:]
            per_name = sector_budget / sec_k
            w.iloc[long_pos] += per_name
            w.iloc[short_pos] -= per_name
    else:
        short_pos = order[-k:]
        w.iloc[long_pos] = 1.0 / k
        w.iloc[short_pos] -= 1.0 / k
        if mode == "long_short_beta":
            b_long = float(np.mean(beta_arr[long_pos]))
            b_short = float(np.mean(beta_arr[short_pos]))
            if b_short > 1e-6:
                # Scale the short book so long-beta = short-beta -> portfolio beta ~ 0.
                scale = max(0.2, min(5.0, b_long / b_short))
                w.iloc[short_pos] *= scale
    return w


# --------------------------------------------------------------------------- #
# ADV / capacity
# --------------------------------------------------------------------------- #
def _symbol_file(data_dir: str, symbol: str) -> Optional[str]:
    for name in (f"{symbol}-EQ.csv", f"{symbol}.csv"):
        path = os.path.join(data_dir, name)
        if os.path.exists(path):
            return path
    return None


def load_adv_lookup(data_dir: str, symbols: Sequence[str], window: int = 60) -> Dict[str, pd.Series]:
    """60-day average traded value (Close x Volume, rupees) indexed by Timestamp."""
    lookup: Dict[str, pd.Series] = {}
    for sym in sorted(set(symbols)):
        path = _symbol_file(data_dir, sym)
        if not path:
            continue
        try:
            d = pd.read_csv(path, usecols=["Date", "Close", "Volume"])
            d["date"] = pd.to_datetime(d["Date"])
            turnover = (
                pd.to_numeric(d["Close"], errors="coerce")
                * pd.to_numeric(d["Volume"], errors="coerce")
            )
            adv = turnover.rolling(window, min_periods=5).mean()
            series = pd.Series(adv.to_numpy(), index=d["date"].to_numpy())
            lookup[sym] = series.groupby(level=0).last().sort_index()
        except Exception:
            continue
    return lookup


def capacity_estimate(
    date_weights: List[Tuple[str, pd.Series]],
    adv_lookup: Dict[str, pd.Series],
    participation: float = 0.01,
    max_stale_days: int = 30,
) -> Dict[str, float]:
    """Max AUM (rupees) such that every position stays under ``participation`` of 60d ADV.

    Names whose cached price history ends more than ``max_stale_days`` before the
    rebalance date are skipped rather than extrapolated.
    """
    caps: List[float] = []
    skipped_stale = 0
    for date, w in date_weights:
        query = pd.Timestamp(date)
        active = w[w.abs() > 1e-6]
        if active.empty:
            continue
        per_name: List[float] = []
        for sym, wt in active.items():
            adv = adv_lookup.get(str(sym))
            if adv is None or adv.empty:
                continue
            if adv.index[-1] < query - pd.Timedelta(days=max_stale_days):
                skipped_stale += 1
                continue
            value = float(adv.asof(query))
            if not np.isfinite(value) or value <= 0:
                continue
            per_name.append(participation * value / abs(float(wt)))
        if per_name:
            caps.append(min(per_name))
    if not caps:
        return {"capacity_cr_median": float("nan"), "capacity_cr_p10": float("nan"),
                "n_periods": 0, "skipped_stale_names": int(skipped_stale)}
    caps_arr = np.asarray(caps)
    return {
        "capacity_cr_median": round(float(np.median(caps_arr)) / 1e7, 1),
        "capacity_cr_p10": round(float(np.percentile(caps_arr, 10)) / 1e7, 1),
        "n_periods": int(caps_arr.size),
        "skipped_stale_names": int(skipped_stale),
    }


# --------------------------------------------------------------------------- #
# Metrics
# --------------------------------------------------------------------------- #
def summarise(period_returns: np.ndarray, periods_per_year: float) -> Dict[str, float]:
    r = np.asarray(period_returns, dtype=np.float64)
    r = r[np.isfinite(r)]
    n = r.size
    if n < 2:
        return {"n_periods": int(n)}
    mean = float(np.mean(r))
    sd = float(np.std(r, ddof=0))
    equity = np.cumprod(1.0 + r)
    peak = np.maximum.accumulate(equity)
    dd = equity / np.maximum(peak, EPS) - 1.0
    years = n / periods_per_year
    cagr = float(equity[-1] ** (1.0 / years) - 1.0) if years > 0 and equity[-1] > 0 else float("nan")
    sharpe = mean / sd * math.sqrt(periods_per_year) if sd > EPS else float("nan")
    tstat = mean / (sd / math.sqrt(n)) if sd > EPS else float("nan")
    return {
        "n_periods": int(n),
        "sharpe": round(sharpe, 3),
        "cagr_pct": round(100.0 * cagr, 2),
        "ann_vol_pct": round(100.0 * sd * math.sqrt(periods_per_year), 2),
        "max_drawdown_pct": round(100.0 * float(np.min(dd)), 2),
        "hit_rate_pct": round(100.0 * float(np.mean(r > 0.0)), 2),
        "t_stat": round(tstat, 2),
        "mean_period_ret_pct": round(100.0 * mean, 3),
    }


# --------------------------------------------------------------------------- #
# Backtest engine
# --------------------------------------------------------------------------- #
def run_backtest(
    panel: pd.DataFrame,
    horizon: int,
    quantile: float = 0.2,
    mode: str = "long_short",
    instrument: str = "cash",
    slippage_bps: float = 10.0,
    neutralise: str = "beta",
    signal_kind: str = "calibrated",
    calendar: Optional[List[str]] = None,
    return_weights: bool = False,
    sector_map: Optional[Dict[str, str]] = None,
) -> Dict[str, object]:
    """Non-overlapping `horizon`-day rebalanced cross-sectional portfolio."""
    p = panel.copy()
    p["signal"] = build_signal(p, signal_kind, horizon)
    p = p[np.isfinite(p["signal"]) & np.isfinite(p["y_raw"]) & np.isfinite(p["beta"])]

    if calendar is None:
        dates = sorted(p["date"].unique())
        calendar = dates[::horizon]

    groups = {d: g for d, g in p.groupby("date", sort=False)}
    ppy = TRADING_DAYS / float(horizon)

    prev_w = pd.Series(dtype=np.float64)
    rows: List[Dict[str, float]] = []
    weight_history: List[Tuple[str, pd.Series]] = []

    for date in calendar:
        g = groups.get(date)
        if g is None:
            continue
        w = weights_for_date(g, g["signal"].to_numpy(dtype=np.float64), quantile, mode, neutralise, sector_map)
        if w is None:
            continue
        realised = g.drop_duplicates("symbol").set_index("symbol")["y_raw"]
        ret = float(np.dot(w.to_numpy(), realised.reindex(w.index).to_numpy(dtype=np.float64)))

        all_idx = prev_w.index.union(w.index)
        delta = w.reindex(all_idx, fill_value=0.0) - prev_w.reindex(all_idx, fill_value=0.0)
        traded_buy = float(delta[delta > 0].sum())
        traded_sell = float(-delta[delta < 0].sum())
        cost = trading_cost(traded_buy, traded_sell, instrument, slippage_bps)

        rows.append(
            {
                "date": date,
                "gross_ret": ret,
                "cost": cost,
                "net_ret": ret - cost,
                "traded": traded_buy + traded_sell,
                "gross_exposure": float(w.abs().sum()),
                "n_names": int((w.abs() > 0).sum()),
            }
        )
        weight_history.append((date, w))
        prev_w = w

    if not rows:
        return {"metrics": {"n_periods": 0}, "weights": weight_history}

    bt = pd.DataFrame(rows)
    gross = summarise(bt["gross_ret"].to_numpy(), ppy)
    net = summarise(bt["net_ret"].to_numpy(), ppy)
    net.update(
        {
            "ann_turnover_ratio": round(float(bt["traded"].mean()) * ppy / 2.0, 2),
            "ann_cost_pct": round(100.0 * float(bt["cost"].mean()) * ppy, 2),
            "avg_gross_exposure": round(float(bt["gross_exposure"].mean()), 2),
            "avg_names": round(float(bt["n_names"].mean()), 1),
        }
    )
    out: Dict[str, object] = {
        "metrics": net,
        "gross_metrics": gross,
        "periods": int(len(bt)),
        "start": bt["date"].iloc[0],
        "end": bt["date"].iloc[-1],
        "series": list(zip(bt["date"].tolist(), bt["net_ret"].tolist())),
    }
    if return_weights:
        out["weights"] = weight_history
    return out


def align_series(series: List[Tuple[str, float]], calendar: Sequence[str],
                 fill: float = 0.0) -> np.ndarray:
    """Project a (date, net_ret) series onto a fixed calendar, ``fill``-ing untraded dates."""
    idx = {d: i for i, d in enumerate(calendar)}
    out = np.full(len(calendar), fill, dtype=np.float64)
    for date, value in series:
        if date in idx:
            out[idx[date]] = value
    return out


def alpha_beta(period_returns: np.ndarray, benchmark: np.ndarray, periods_per_year: float) -> Dict[str, float]:
    """CAPM-style alpha/beta vs an equal-weight-universe benchmark on the same periods."""
    y = np.asarray(period_returns, dtype=np.float64)
    x = np.asarray(benchmark, dtype=np.float64)
    mask = np.isfinite(y) & np.isfinite(x)
    y, x = y[mask], x[mask]
    n = y.size
    if n < 3:
        return {"beta": float("nan"), "alpha_ann_pct": float("nan"), "alpha_tstat": float("nan")}
    xm = x - x.mean()
    sxx = float(np.dot(xm, xm))
    beta = float(np.dot(y - y.mean(), xm) / sxx) if sxx > EPS else float("nan")
    alpha = float(y.mean() - beta * x.mean())
    resid = y - (alpha + beta * x)
    dof = max(1, n - 2)
    s = float(np.sqrt(np.dot(resid, resid) / dof))
    se = s * float(np.sqrt(1.0 / n + (x.mean() ** 2) / sxx)) if sxx > EPS else float("nan")
    tstat = alpha / se if se > EPS else float("nan")
    return {
        "beta": round(beta, 3),
        "alpha_ann_pct": round(100.0 * alpha * periods_per_year, 2),
        "alpha_tstat": round(tstat, 2),
    }


# --------------------------------------------------------------------------- #
# Signal diagnostics (the metric that actually matters)
# --------------------------------------------------------------------------- #
def signal_diagnostics(panel: pd.DataFrame, horizon: int, quantile: float = 0.2) -> Dict[str, object]:
    """Per-date rank IC of q50 against (a) volatility-normalised target and (b) the
    raw / beta-residual return that a portfolio can actually harvest.

    This is the honest scoreboard: the locked OOS report quotes IC vs the normalised
    target, which is ~4x larger than the IC against tradeable raw returns.
    """
    p = panel.dropna(subset=["q50", "y_raw", "y_true", "sigma", "beta"]).copy()
    p["resid"] = p["y_true"] * p["sigma"] * np.sqrt(float(horizon))
    ppy = TRADING_DAYS / float(horizon)

    rows: List[Dict[str, object]] = []
    for date, g in p.groupby("date"):
        if len(g) < 20:
            continue
        q = g["q50"]
        k = max(1, int(round(len(g) * quantile)))
        order = np.argsort(-q.to_numpy())
        yr = g["y_raw"].to_numpy()
        rs = g["resid"].to_numpy()
        yr_top, rs_top = yr[order[:k]], rs[order[:k]]
        rs_bot = rs[order[-k:]]
        rows.append(
            {
                "date": date,
                "ic_true": float(q.rank().corr(g["y_true"].rank())),
                "ic_raw": float(q.rank().corr(g["y_raw"].rank())),
                "ic_resid": float(q.rank().corr(g["resid"].rank())),
                "top_excess_raw": float(yr_top.mean() - yr.mean()),
                "top_excess_resid": float(rs_top.mean() - rs.mean()),
                "ls_resid": float(rs_top.mean() - rs_bot.mean()),
            }
        )
    if not rows:
        return {"n_dates": 0}
    d = pd.DataFrame(rows)
    d["year"] = d["date"].str[:4]

    def _t(x: pd.Series) -> float:
        return round(float(x.mean() / (x.std(ddof=0) / math.sqrt(len(x)))), 2) if len(x) > 2 else float("nan")

    per_year = {}
    for year, g in d.groupby("year"):
        per_year[str(year)] = {
            "n_dates": int(len(g)),
            "ic_raw": round(float(g["ic_raw"].mean()), 4),
            "ic_resid": round(float(g["ic_resid"].mean()), 4),
            "top_excess_resid_ann_pct": round(100.0 * float(g["top_excess_resid"].mean()) * ppy, 1),
        }

    return {
        "n_dates": int(len(d)),
        "mean_ic_normalised_target": round(float(d["ic_true"].mean()), 4),
        "mean_ic_raw_return": round(float(d["ic_raw"].mean()), 4),
        "mean_ic_beta_residual": round(float(d["ic_resid"].mean()), 4),
        "top_quintile_excess_raw_ann_pct": round(100.0 * float(d["top_excess_raw"].mean()) * ppy, 2),
        "top_quintile_excess_raw_t": _t(d["top_excess_raw"]),
        "top_quintile_excess_resid_ann_pct": round(100.0 * float(d["top_excess_resid"].mean()) * ppy, 2),
        "top_quintile_excess_resid_t": _t(d["top_excess_resid"]),
        "long_short_resid_spread_ann_pct_gross2": round(100.0 * float(d["ls_resid"].mean()) * ppy, 2),
        "long_short_resid_spread_t": _t(d["ls_resid"]),
        "per_year": per_year,
    }


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #
def run_optimized_fno_backtest(
    panel: pd.DataFrame,
    horizon: int,
    calendar: Sequence[str],
    sector_map: Dict[str, str],
    adv_lookup: Dict[str, pd.Series],
    slippage_bps: float = 10.0,
    aum_inr: float = 1e7,
) -> Dict[str, object]:
    """Run F&O-constrained convex portfolio backtest on rebalance dates."""
    from ml_service.fno_master_builder import is_fno_eligible, load_fno_master
    from ml_service.portfolio_optimizer import optimize_daily_weights

    fno_master = load_fno_master()
    ppy = TRADING_DAYS / float(horizon)
    by_date = {str(d): grp for d, grp in panel.groupby("date")}
    prev_w: Dict[str, float] = {}
    net_rets: List[float] = []
    turnovers: List[float] = []
    used_dates: List[str] = []

    for dt in calendar:
        grp = by_date.get(str(dt))
        if grp is None or len(grp) < 10:
            continue
        syms = grp["symbol"].astype(str).tolist()
        alphas = grp["q50"].to_numpy(dtype=np.float64)
        rets = grp["y_raw"].to_numpy(dtype=np.float64)
        mask = np.isfinite(alphas) & np.isfinite(rets)
        if mask.sum() < 10:
            continue
        syms = [s for s, m in zip(syms, mask) if m]
        alphas = alphas[mask]
        rets = rets[mask]
        # Demean alpha cross-sectionally and focus optimization on top/bottom 60 + active positions
        alphas = alphas - float(np.mean(alphas))
        if len(syms) > 120:
            order = np.argsort(alphas)
            keep_idx = set(order[:60].tolist()) | set(order[-60:].tolist())
            for i_s, s in enumerate(syms):
                if abs(prev_w.get(s, 0.0)) > 1e-6:
                    keep_idx.add(i_s)
            idx_list = sorted(keep_idx)
            syms = [syms[i] for i in idx_list]
            alphas = alphas[idx_list]
            rets = rets[idx_list]
        n = len(syms)
        cov = np.eye(n, dtype=np.float64) * 0.0004
        prev_vec = np.asarray([prev_w.get(s, 0.0) for s in syms], dtype=np.float64)
        fno_mask = [is_fno_eligible(s, fno_master) for s in syms]
        secs = [sector_map.get(s, "OTHER") for s in syms]
        advs = []
        for s in syms:
            ser = adv_lookup.get(s)
            val = float(ser.get(str(dt), 5e7)) if ser is not None and str(dt) in ser.index else 5e7
            advs.append(val if np.isfinite(val) and val > 0 else 5e7)

        w_opt = optimize_daily_weights(
            alpha_vec=alphas,
            cov_matrix=cov,
            prev_weights=prev_vec,
            is_fno_mask=fno_mask,
            sector_vec=secs,
            adv_vec=advs,
            aum_inr=aum_inr,
            mode="fno_ls",
        )
        new_w = {s: float(w) for s, w in zip(syms, w_opt)}
        turnover = sum(abs(new_w.get(s, 0.0) - prev_w.get(s, 0.0)) for s in set(new_w) | set(prev_w))
        cost = turnover * (slippage_bps / 10_000.0 + cash_cost_rate("BUY"))
        gross_r = float(np.dot(w_opt, rets))
        net_rets.append(gross_r - cost)
        turnovers.append(turnover)
        used_dates.append(str(dt))
        prev_w = new_w

    arr = np.asarray(net_rets, dtype=np.float64)
    metrics = summarise(arr, ppy)
    if turnovers:
        metrics["ann_turnover_ratio"] = round(float(np.mean(turnovers) * ppy), 2)
    return {
        "metrics": metrics,
        "series": [{"date": d, "net_return": float(r)} for d, r in zip(used_dates, net_rets)],
        "fno_eligible_symbols": int(sum(1 for s in panel["symbol"].unique() if is_fno_eligible(str(s), fno_master))),
    }


def build_report(horizons: Sequence[int], cache_path: str = OOF_CACHE_PATH,
                 data_dir: str = DATA_CACHE_DIR, slippage_bps: float = 10.0,
                 fill_mode: str = "close", sector_map_path: Optional[str] = None,
                 portfolio_mode: str = "decile") -> Dict[str, object]:
    if sector_map_path is None:
        candidate = os.path.join(data_dir, "sector_map.json")
        sector_map_path = candidate if os.path.isfile(candidate) else None
    sector_map: Dict[str, str] = {}
    if sector_map_path:
        with open(sector_map_path, "r", encoding="utf-8") as fh:
            raw_map = json.load(fh)
        sector_map = {str(k): str(v) for k, v in raw_map.items()}
    report: Dict[str, object] = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "cache": os.path.relpath(cache_path, REPO_ROOT),
        "neutralisation": "within-sector demean with equal sector long/short weights and beta-neutral signal",
        "sector_map": os.path.relpath(sector_map_path, REPO_ROOT) if sector_map_path else None,
        "fill_mode": fill_mode,
        "portfolio_mode": portfolio_mode,
        "fno_constrained": portfolio_mode == "optimized_fno",
        "pit_universe": os.path.isfile(os.path.join(data_dir, "pit_universe_membership.json")),
        "snapshot": {
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "cache": os.path.relpath(cache_path, REPO_ROOT),
            "fill_mode": fill_mode,
            "portfolio_mode": portfolio_mode,
            "fno_constrained": portfolio_mode == "optimized_fno",
            "pit_universe": os.path.isfile(os.path.join(data_dir, "pit_universe_membership.json")),
            "sector_map": os.path.relpath(sector_map_path, REPO_ROOT) if sector_map_path else None,
        },
        "signal": "q50 (out-of-fold median quantile, PIT walk-forward)",
        "benchmark": "equal-weight average of the same panel's h-day forward returns",
        "slippage_bps_per_side": slippage_bps,
        "cost_rates_bps": {
            "cash_buy": round(10_000 * cash_cost_rate("BUY"), 1),
            "cash_sell": round(10_000 * cash_cost_rate("SELL"), 1),
            "futures_buy": round(10_000 * futures_cost_rate("BUY"), 1),
            "futures_sell": round(10_000 * futures_cost_rate("SELL"), 1),
        },
        "horizons": {},
        "pbo": {},
    }

    for h in horizons:
        panel = load_oof_panel(cache_path, horizon=h, fill_mode=fill_mode, data_dir=data_dir)
        dates = sorted(panel["date"].unique())
        calendar = dates[::h]
        ppy = TRADING_DAYS / float(h)
        adv_lookup = load_adv_lookup(data_dir, panel["symbol"].unique())

        bench = panel.groupby("date")["y_raw"].mean().reindex(calendar)
        bench_arr = bench.to_numpy(dtype=np.float64)

        long_only = run_backtest(panel, h, quantile=0.2, mode="long_only", instrument="cash",
                                 slippage_bps=slippage_bps, signal_kind="q50",
                                 calendar=calendar, return_weights=True)
        ls_cash = run_backtest(panel, h, quantile=0.2, mode="long_short", instrument="cash",
                               slippage_bps=slippage_bps, signal_kind="q50", calendar=calendar)
        ls_beta = run_backtest(panel, h, quantile=0.2, mode="long_short_beta", instrument="cash",
                               slippage_bps=slippage_bps, signal_kind="q50", calendar=calendar)
        ls_fut = run_backtest(panel, h, quantile=0.2, mode="long_short_beta", instrument="futures",
                              slippage_bps=slippage_bps, signal_kind="q50", calendar=calendar)
        ls_sector = run_backtest(panel, h, quantile=0.2, mode="long_short_sector", instrument="cash",
                                 slippage_bps=slippage_bps, signal_kind="q50", calendar=calendar,
                                 sector_map=sector_map)

        def _series(res):
            return align_series(res.get("series", []), calendar, fill=np.nan)

        sensitivity = []
        for slip in (0.0, 5.0, 10.0, 20.0, 40.0):
            res = run_backtest(panel, h, quantile=0.2, mode="long_only", instrument="cash",
                               slippage_bps=slip, signal_kind="q50", calendar=calendar)["metrics"]
            sensitivity.append({"slippage_bps": slip, "net_sharpe": res.get("sharpe"),
                                "net_cagr_pct": res.get("cagr_pct")})

        report["horizons"][str(h)] = {
            "universe_symbols": int(panel["symbol"].nunique()),
            "periods": int(len(calendar)),
            "date_range": [dates[0], dates[-1]],
            "benchmark_ew": summarise(bench_arr, ppy),
            "signal_diagnostics": signal_diagnostics(panel, h),
            "long_only": {
                "metrics": long_only["metrics"],
                "gross_metrics": long_only["gross_metrics"],
                "alpha_beta": alpha_beta(_series(long_only), bench_arr, ppy),
            },
            "long_short_cash": {"metrics": ls_cash["metrics"],
                                "gross_metrics": ls_cash["gross_metrics"]},
            "long_short_beta_neutral": {
                "metrics": ls_beta["metrics"],
                "gross_metrics": ls_beta["gross_metrics"],
                "alpha_beta": alpha_beta(_series(ls_beta), bench_arr, ppy),
            },
            "long_short_sector_neutral": {
                "metrics": ls_sector["metrics"],
                "gross_metrics": ls_sector["gross_metrics"],
                "alpha_beta": alpha_beta(_series(ls_sector), bench_arr, ppy),
                "sector_coverage_pct": round(100.0 * sum(
                    sector_map.get(str(symbol), "OTHER") != "OTHER"
                    for symbol in panel["symbol"].unique()) / max(1, panel["symbol"].nunique()), 2),
            },
            "long_short_futures": {"metrics": ls_fut["metrics"]},
            "capacity": capacity_estimate(long_only.get("weights", []), adv_lookup),
            "cost_sensitivity": sensitivity,
        }
        if portfolio_mode == "optimized_fno":
            fno_opt = run_optimized_fno_backtest(
                panel, h, calendar=calendar, sector_map=sector_map,
                adv_lookup=adv_lookup, slippage_bps=slippage_bps,
            )
            fno_opt["alpha_beta"] = alpha_beta(_series(fno_opt), bench_arr, ppy)
            report["horizons"][str(h)]["fno_constrained_ls"] = fno_opt

        # CSCV PBO over the variant grid actually evaluated above.
        variant_series: Dict[str, np.ndarray] = {}
        for sig in ("q50", "calibrated", "lgb", "cat", "ridge"):
            for q in (0.1, 0.2, 0.3):
                for mode in ("long_only", "long_short", "long_short_beta", "long_short_sector"):
                    for neut in ("demean", "beta"):
                        res = run_backtest(panel, h, quantile=q, mode=mode, instrument="cash",
                                           slippage_bps=slippage_bps, neutralise=neut,
                                           signal_kind=sig, calendar=calendar, sector_map=sector_map)
                        if not res.get("periods"):
                            continue
                        name = f"{sig}|q{q}|{mode}|{neut}"
                        variant_series[name] = align_series(res["series"], calendar)

        if len(variant_series) > 1:
            names = list(variant_series)
            matrix = np.vstack([variant_series[n] for n in names])
            full = compute_pbo(matrix, n_splits=8, max_combos=500)
            full["n_variants"] = len(names)
            full["variants"] = names
            report["pbo"][str(h)] = full

            shortlist = [n for n in names if "long_only" in n]
            if len(shortlist) > 1:
                sub = np.vstack([variant_series[n] for n in shortlist])
                report["pbo"][str(h)]["shortlist_long_only"] = compute_pbo(
                    sub, n_splits=8, max_combos=500
                )
                report["pbo"][str(h)]["shortlist_long_only"]["variants"] = shortlist
        else:
            report["pbo"][str(h)] = {"pbo": float("nan"), "variants": list(variant_series)}

    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Cross-sectional cost-aware backtest + PBO")
    parser.add_argument("--horizons", type=int, nargs="+", default=[5, 20])
    parser.add_argument("--slippage-bps", type=float, default=10.0)
    parser.add_argument("--cache", default=OOF_CACHE_PATH)
    parser.add_argument("--data-dir", default=DATA_CACHE_DIR)
    parser.add_argument("--fill-mode", choices=["close", "next_open"], default="next_open")
    parser.add_argument("--portfolio-mode", choices=["decile", "optimized_fno"], default="decile")
    default_sector_map = os.path.join(DATA_CACHE_DIR, "sector_map.json")
    parser.add_argument("--sector-map", default=default_sector_map if os.path.isfile(default_sector_map) else None)
    parser.add_argument("--write-report", action="store_true")
    parser.add_argument("--out", default=REPORT_PATH)
    args = parser.parse_args()

    report = build_report(args.horizons, args.cache, args.data_dir, args.slippage_bps,
                          args.fill_mode, args.sector_map, args.portfolio_mode)
    print(f"Fill mode: {report['fill_mode']} | sector map: {report['sector_map'] or 'none'}")
    print(json.dumps(report["cost_rates_bps"], indent=2))
    for h, block in report["horizons"].items():
        bm = block["benchmark_ew"]
        lo = block["long_only"]
        ls = block["long_short_beta_neutral"]
        fu = block["long_short_futures"]["metrics"]
        lm, lg, lab = lo["metrics"], lo["gross_metrics"], lo["alpha_beta"]
        print(f"\n=== h={h} days | {block['universe_symbols']} symbols | {block['periods']} periods "
              f"({block['date_range'][0]} -> {block['date_range'][1]})")
        print(f"  EW benchmark : Sharpe {bm.get('sharpe')} | CAGR {bm.get('cagr_pct')}% | "
              f"vol {bm.get('ann_vol_pct')}%")
        sd = block["signal_diagnostics"]
        print(f"  Signal IC    : normalised {sd.get('mean_ic_normalised_target')} | "
              f"raw {sd.get('mean_ic_raw_return')} | beta-resid {sd.get('mean_ic_beta_residual')}")
        print(f"  Top-quintile : raw {sd.get('top_quintile_excess_raw_ann_pct')}%/yr "
              f"(t={sd.get('top_quintile_excess_raw_t')}) | "
              f"resid {sd.get('top_quintile_excess_resid_ann_pct')}%/yr "
              f"(t={sd.get('top_quintile_excess_resid_t')})")
        print(f"  Long-only    : gross Sharpe {lg.get('sharpe')} -> net Sharpe {lm.get('sharpe')} | "
              f"CAGR {lm.get('cagr_pct')}% | DD {lm.get('max_drawdown_pct')}% | cost {lm.get('ann_cost_pct')}%/yr")
        print(f"                 beta {lab.get('beta')} | alpha {lab.get('alpha_ann_pct')}%/yr "
              f"(t={lab.get('alpha_tstat')}) | turnover {lm.get('ann_turnover_ratio')}x")
        print(f"  LS beta-ntrl : net Sharpe {ls['metrics'].get('sharpe')} | "
              f"CAGR {ls['metrics'].get('cagr_pct')}% | beta {ls['alpha_beta'].get('beta')} | "
              f"alpha {ls['alpha_beta'].get('alpha_ann_pct')}% (t={ls['alpha_beta'].get('alpha_tstat')})")
        sector_ls = block["long_short_sector_neutral"]
        print(f"  LS sector-ntrl: net Sharpe {sector_ls['metrics'].get('sharpe')} | "
              f"alpha {sector_ls['alpha_beta'].get('alpha_ann_pct')}% "
              f"(t={sector_ls['alpha_beta'].get('alpha_tstat')}) | "
              f"coverage {sector_ls.get('sector_coverage_pct')}%")
        print(f"  LS futures   : net Sharpe {fu.get('sharpe')} | CAGR {fu.get('cagr_pct')}% | "
              f"cost {fu.get('ann_cost_pct')}%/yr")
        print(f"  Capacity     : median Rs {block['capacity'].get('capacity_cr_median')} cr | "
              f"p10 Rs {block['capacity'].get('capacity_cr_p10')} cr")
        print("  Cost sweep   : " + ", ".join(
            f"{c['slippage_bps']:.0f}bps->{c['net_sharpe']}" for c in block["cost_sensitivity"]))
        pbo = report["pbo"].get(h, {})
        sl = pbo.get("shortlist_long_only", {})
        print(f"  PBO          : full grid {pbo.get('pbo')} ({pbo.get('n_variants')} variants) | "
              f"long-only shortlist {sl.get('pbo')} ({sl.get('n_trials')} variants)")

    if args.write_report:
        os.makedirs(os.path.dirname(args.out), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2)
        print(f"\nReport written -> {args.out}")


if __name__ == "__main__":
    main()
