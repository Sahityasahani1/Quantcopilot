"""
QuantCopilot AI - Purged Walk-Forward Cross-Validation & Quantitative Scoring (Phase 1: P1-04)

Provides:
  - PurgedWalkForwardSplitter enforcing strict train_end + purge_days <= test_start
  - Vectorized Daily Cross-Sectional Spearman Rank IC, Daily/Monthly/Annualized ICIR
  - Directional Accuracy, Pinball Loss, Winkler Interval Score, Empirical Coverage
  - Probabilistic Sharpe Ratio (PSR) & Deflated Sharpe Ratio (DSR) correcting for non-normality & multi-testing
"""

from itertools import combinations
from typing import Dict, Iterator, List, Optional, Sequence, Tuple
import math
import numpy as np
import pandas as pd
from scipy import stats


class PurgedWalkForwardSplitter:
    """
    Expanding or sliding walk-forward splitter over chronological trading dates,
    strictly purging `max_horizon` days prior to every validation fold so future target
    windows never overlap with training targets, plus optional post-fold embargo.
    """

    def __init__(
        self,
        n_splits: int = 5,
        max_horizon: int = 20,
        embargo_days: int = 5,
        min_train_days: int = 504,
    ):
        self.n_splits = max(2, int(n_splits))
        self.max_horizon = max(1, int(max_horizon))
        self.embargo_days = max(0, int(embargo_days))
        self.min_train_days = max(60, int(min_train_days))

    def split(self, dates: Sequence) -> Iterator[Tuple[np.ndarray, np.ndarray]]:
        """Yields (train_indices, val_indices) strictly purged by max_horizon + embargo."""
        dt_arr = pd.to_datetime(pd.Series(dates)).to_numpy()
        unique_dates = np.sort(np.unique(dt_arr))
        total_days = len(unique_dates)
        purge_gap = self.max_horizon + self.embargo_days

        if total_days < self.min_train_days + purge_gap + 20:
            eff_min_train = max(30, int(total_days * 0.45))
        else:
            eff_min_train = self.min_train_days

        oos_days = total_days - eff_min_train - purge_gap
        if oos_days < self.n_splits * 10:
            eff_splits = max(2, min(self.n_splits, max(2, oos_days // 10)))
        else:
            eff_splits = self.n_splits

        fold_len = max(5, oos_days // eff_splits)
        oos_start_pos = eff_min_train + purge_gap

        for fold_idx in range(eff_splits):
            val_start_pos = oos_start_pos + fold_idx * fold_len
            val_end_pos = total_days if fold_idx == eff_splits - 1 else (val_start_pos + fold_len)
            if val_start_pos >= total_days:
                break

            train_end_pos = val_start_pos - purge_gap
            if train_end_pos <= 0:
                continue

            train_cutoff = unique_dates[train_end_pos - 1]
            val_start_dt = unique_dates[val_start_pos]
            val_end_dt = unique_dates[val_end_pos - 1]

            train_idx = np.where(dt_arr <= train_cutoff)[0]
            val_idx = np.where((dt_arr >= val_start_dt) & (dt_arr <= val_end_dt))[0]
            if len(train_idx) > 0 and len(val_idx) > 0:
                yield train_idx, val_idx


def spearman_rank_ic(
    y_pred: np.ndarray,
    y_true: np.ndarray,
    dates: Optional[Sequence] = None,
) -> Dict[str, float]:
    """
    Computes vectorized overall Spearman Rank IC and, when panel dates are provided,
    cross-sectional daily Spearman Rank IC mean, std, daily ICIR, monthly ICIR, and annualized ICIR.
    """
    yp = np.asarray(y_pred, dtype=np.float64)
    yt = np.asarray(y_true, dtype=np.float64)
    mask = np.isfinite(yp) & np.isfinite(yt)
    if mask.sum() < 5:
        return {
            "overall_ic": 0.0,
            "daily_mean_ic": 0.0,
            "daily_ic_std": 0.0,
            "daily_icir": 0.0,
            "monthly_icir": 0.0,
            "annualized_icir": 0.0,
            "icir": 0.0,
        }

    rho, _ = stats.spearmanr(yp[mask], yt[mask])
    overall_ic = float(rho) if np.isfinite(rho) else 0.0

    if dates is None:
        return {
            "overall_ic": round(overall_ic, 6),
            "daily_mean_ic": round(overall_ic, 6),
            "daily_ic_std": 0.0,
            "daily_icir": 0.0,
            "monthly_icir": 0.0,
            "annualized_icir": 0.0,
            "icir": 0.0,
        }

    df = pd.DataFrame({
        "date": pd.Series(dates).iloc[mask].values,
        "yp": yp[mask],
        "yt": yt[mask],
    })
    g = df.groupby("date")
    df = df[(g["yp"].transform("count") >= 4) & (g["yp"].transform("nunique") >= 2) & (g["yt"].transform("nunique") >= 2)].copy()
    if df.empty:
        return {
            "overall_ic": round(overall_ic, 6),
            "daily_mean_ic": 0.0,
            "daily_ic_std": 0.0,
            "daily_icir": 0.0,
            "monthly_icir": 0.0,
            "annualized_icir": 0.0,
            "icir": 0.0,
        }

    df["rp"] = df.groupby("date")["yp"].rank(method="average")
    df["rt"] = df.groupby("date")["yt"].rank(method="average")
    rp_c = df["rp"] - df.groupby("date")["rp"].transform("mean")
    rt_c = df["rt"] - df.groupby("date")["rt"].transform("mean")
    cov = (rp_c * rt_c).groupby(df["date"]).sum()
    denom = np.sqrt((rp_c ** 2).groupby(df["date"]).sum() * (rt_c ** 2).groupby(df["date"]).sum())
    ics = (cov / denom.replace(0.0, np.nan)).dropna().sort_index()

    if len(ics) < 3:
        return {
            "overall_ic": round(overall_ic, 6),
            "daily_mean_ic": 0.0,
            "daily_ic_std": 0.0,
            "daily_icir": 0.0,
            "monthly_icir": 0.0,
            "annualized_icir": 0.0,
            "icir": 0.0,
        }

    ic_arr = ics.to_numpy(dtype=np.float64)
    mean_ic = float(np.mean(ic_arr))
    std_ic = float(np.std(ic_arr, ddof=1))
    daily_icir = float(mean_ic / std_ic) if std_ic > 1e-8 else 0.0
    ann_icir = daily_icir * math.sqrt(252.0)

    # Monthly (21 trading-day non-overlapping blocks) Information Ratio of IC
    block_means = pd.Series(ic_arr).groupby(np.arange(len(ic_arr)) // 21).mean().to_numpy(dtype=np.float64)
    if len(block_means) >= 3 and np.std(block_means, ddof=1) > 1e-8:
        monthly_icir = float(np.mean(block_means) / np.std(block_means, ddof=1))
    else:
        monthly_icir = daily_icir * math.sqrt(21.0)

    return {
        "overall_ic": round(overall_ic, 6),
        "daily_mean_ic": round(mean_ic, 6),
        "daily_ic_std": round(std_ic, 6),
        "daily_icir": round(daily_icir, 6),
        "monthly_icir": round(monthly_icir, 6),
        "annualized_icir": round(ann_icir, 4),
        "icir": round(monthly_icir, 6),
    }


def directional_accuracy(y_pred: np.ndarray, y_true: np.ndarray) -> float:
    yp = np.asarray(y_pred, dtype=np.float64)
    yt = np.asarray(y_true, dtype=np.float64)
    mask = np.isfinite(yp) & np.isfinite(yt) & (np.abs(yt) > 1e-12)
    if mask.sum() == 0:
        return 0.0
    return float(np.mean(np.sign(yp[mask]) == np.sign(yt[mask])))


def pinball_loss(y_true: np.ndarray, y_pred_q: np.ndarray, q: float) -> float:
    yt = np.asarray(y_true, dtype=np.float64)
    yq = np.asarray(y_pred_q, dtype=np.float64)
    mask = np.isfinite(yt) & np.isfinite(yq)
    if mask.sum() == 0:
        return 0.0
    err = yt[mask] - yq[mask]
    return float(np.mean(np.maximum(q * err, (q - 1.0) * err)))


def winkler_score(y_true: np.ndarray, lower: np.ndarray, upper: np.ndarray, alpha: float) -> float:
    yt = np.asarray(y_true, dtype=np.float64)
    lo = np.asarray(lower, dtype=np.float64)
    hi = np.asarray(upper, dtype=np.float64)
    mask = np.isfinite(yt) & np.isfinite(lo) & np.isfinite(hi)
    if mask.sum() == 0:
        return 0.0
    yt_m, lo_m, hi_m = yt[mask], lo[mask], hi[mask]
    width = hi_m - lo_m
    penalty = np.where(yt_m < lo_m, (2.0 / alpha) * (lo_m - yt_m), 0.0) + np.where(
        yt_m > hi_m, (2.0 / alpha) * (yt_m - hi_m), 0.0
    )
    return float(np.mean(width + penalty))


def empirical_coverage(y_true: np.ndarray, lower: np.ndarray, upper: np.ndarray) -> float:
    yt = np.asarray(y_true, dtype=np.float64)
    lo = np.asarray(lower, dtype=np.float64)
    hi = np.asarray(upper, dtype=np.float64)
    mask = np.isfinite(yt) & np.isfinite(lo) & np.isfinite(hi)
    if mask.sum() == 0:
        return 0.0
    return float(np.mean((yt[mask] >= lo[mask]) & (yt[mask] <= hi[mask])))


def probabilistic_sharpe_ratio(
    returns: np.ndarray,
    benchmark_sr: float = 0.0,
    periods_per_year: int = 252,
) -> float:
    """
    Computes Probabilistic Sharpe Ratio (PSR) per Bailey & Lopez de Prado (2012),
    adjusting for skewness and excess kurtosis.
    """
    r = np.asarray(returns, dtype=np.float64)
    r = r[np.isfinite(r)]
    n = len(r)
    if n < 5:
        return 0.0
    std = float(np.std(r, ddof=1))
    if std <= 1e-12:
        return 0.0

    sr_daily = float(np.mean(r)) / std
    sr_bench_daily = float(benchmark_sr) / math.sqrt(float(periods_per_year))
    skew = float(stats.skew(r, bias=False)) if n > 2 else 0.0
    kurt_excess = float(stats.kurtosis(r, fisher=True, bias=False)) if n > 3 else 0.0
    kurt_pearson = kurt_excess + 3.0

    denom_sq = 1.0 - skew * sr_daily + ((kurt_pearson - 1.0) / 4.0) * (sr_daily ** 2)
    denom = math.sqrt(max(1e-9, denom_sq))
    z = ((sr_daily - sr_bench_daily) * math.sqrt(n - 1)) / denom
    return float(stats.norm.cdf(z))


def deflated_sharpe_ratio(
    returns: np.ndarray,
    n_trials: int = 20,
    variance_sr_trials: Optional[float] = None,
    periods_per_year: int = 252,
) -> Dict[str, float]:
    """
    Computes Deflated Sharpe Ratio (DSR) correcting Sharpe ratio for multiple testing bias
    across `n_trials` hyperparameter/feature experiments.
    """
    r = np.asarray(returns, dtype=np.float64)
    r = r[np.isfinite(r)]
    n = len(r)
    if n < 10:
        return {"sharpe_annual": 0.0, "psr": 0.0, "dsr_prob": 0.0, "dsr_z": 0.0}

    std = float(np.std(r, ddof=1))
    if std <= 1e-12:
        return {"sharpe_annual": 0.0, "psr": 0.0, "dsr_prob": 0.0, "dsr_z": 0.0}

    sr_daily = float(np.mean(r)) / std
    sr_annual = sr_daily * math.sqrt(float(periods_per_year))

    m = max(1, int(n_trials))
    if variance_sr_trials is None:
        variance_sr_daily = 0.04 / float(periods_per_year)
    else:
        variance_sr_daily = max(1e-9, float(variance_sr_trials))

    euler_gamma = 0.5772156649
    if m == 1:
        sr_star_daily = 0.0
    else:
        z1 = stats.norm.ppf(1.0 - 1.0 / m)
        z2 = stats.norm.ppf(1.0 - 1.0 / (m * math.e))
        sr_star_daily = math.sqrt(variance_sr_daily) * ((1.0 - euler_gamma) * z1 + euler_gamma * z2)

    skew = float(stats.skew(r, bias=False)) if n > 2 else 0.0
    kurt_excess = float(stats.kurtosis(r, fisher=True, bias=False)) if n > 3 else 0.0
    kurt_pearson = kurt_excess + 3.0

    denom_sq = 1.0 - skew * sr_daily + ((kurt_pearson - 1.0) / 4.0) * (sr_daily ** 2)
    denom = math.sqrt(max(1e-9, denom_sq))
    dsr_z = ((sr_daily - sr_star_daily) * math.sqrt(n - 1)) / denom
    dsr_prob = float(stats.norm.cdf(dsr_z))
    psr = probabilistic_sharpe_ratio(r, benchmark_sr=0.0, periods_per_year=periods_per_year)
    return {
        "sharpe_annual": round(sr_annual, 4),
        "psr": round(psr, 4),
        "dsr_prob": round(dsr_prob, 4),
        "dsr_z": round(dsr_z, 4),
    }


def _sharpe_of_series(r: np.ndarray) -> float:
    """Annualization-free Sharpe used only for relative ranking inside CSCV.

    Non-finite observations are dropped rather than propagated: a single NaN
    would otherwise make every comparison against this trial's performance
    ``False`` and silently mark the in-sample winner as an OOS loser, inflating
    PBO for reasons unrelated to overfitting.
    """
    arr = np.asarray(r, dtype=np.float64).reshape(-1)
    arr = arr[np.isfinite(arr)]
    if arr.size < 2:
        return 0.0
    sd = float(np.std(arr, ddof=0))
    if sd <= 1e-12:
        return 0.0
    return float(np.mean(arr) / sd)


def compute_pbo(
    returns_matrix: np.ndarray,
    n_splits: int = 8,
    max_combos: int = 2000,
    seed: int = 42,
) -> Dict[str, float]:
    """Combinatorially Symmetric Cross-Validation (CSCV) Probability of Backtest Overfitting.

    Bailey, Borwein, Lopez de Prado & Zhu (2014). Given an ``(n_trials, n_periods)``
    matrix of strategy/net returns, split the period axis into ``n_splits`` contiguous
    blocks, form every (or a random sample of) symmetric in-sample / out-of-sample
    half-splits, pick the best in-sample trial, and measure how often it lands below
    the out-of-sample median. ``PBO < 0.5`` means the selection rule is not
    systematically overfitting; ``PBO >= 0.5`` means the "winner" is noise.

    A single column (``n_trials < 2``) cannot be ranked and returns ``pbo = nan``.
    """
    R = np.asarray(returns_matrix, dtype=np.float64)
    if R.ndim != 2:
        raise ValueError("returns_matrix must be 2-D (n_trials, n_periods)")
    n_trials, n_periods = R.shape
    if n_trials < 2 or n_periods < 4:
        return {
            "pbo": float("nan"),
            "n_trials": int(n_trials),
            "n_periods": int(n_periods),
            "n_combos": 0,
            "mean_oos_rank_pct": float("nan"),
            "median_lambda": float("nan"),
        }

    n_splits = int(min(max(4, n_splits), n_periods))
    if n_splits % 2:
        n_splits -= 1
    half = n_splits // 2
    blocks = np.array_split(np.arange(n_periods), n_splits)

    combos: List[Tuple[int, ...]] = list(combinations(range(n_splits), half))
    rng = np.random.default_rng(seed)
    if len(combos) > max_combos:
        pick = rng.choice(len(combos), size=max_combos, replace=False)
        combos = [combos[i] for i in np.sort(pick)]

    lambdas: List[float] = []
    oos_rank_pct: List[float] = []
    for combo in combos:
        is_blocks = [blocks[i] for i in combo]
        oos_blocks = [blocks[i] for i in range(n_splits) if i not in combo]
        is_idx = np.concatenate(is_blocks)
        oos_idx = np.concatenate(oos_blocks)

        is_perf = np.array([_sharpe_of_series(R[t, is_idx]) for t in range(n_trials)])
        oos_perf = np.array([_sharpe_of_series(R[t, oos_idx]) for t in range(n_trials)])
        best = int(np.argmax(is_perf))

        # 1 = worst OOS, n_trials = best OOS
        rank = 1 + int(np.sum(oos_perf < oos_perf[best]))
        omega = rank / (n_trials + 1.0)
        omega = min(max(omega, 1e-6), 1.0 - 1e-6)
        lambdas.append(float(np.log(omega / (1.0 - omega))))
        oos_rank_pct.append(rank / n_trials)

    lam = np.asarray(lambdas, dtype=np.float64)
    return {
        "pbo": float(np.mean(lam <= 0.0)),
        "n_trials": int(n_trials),
        "n_periods": int(n_periods),
        "n_combos": int(len(combos)),
        "mean_oos_rank_pct": float(np.mean(oos_rank_pct)),
        "median_lambda": float(np.median(lam)),
    }


# ---------------------------------------------------------------------------
# Tradeable-outcome promotion gate (Week 0 reality check -> model promotion)
# ---------------------------------------------------------------------------

PROMOTION_THRESHOLDS: Dict[str, float] = {
    # Signal must rank *tradeable* forward returns, not only the vol-normalised target.
    "min_raw_ic": 0.02,
    "min_resid_ic": 0.03,
    # Long-only book must beat the equal-weight universe after Indian cash costs.
    "min_long_only_alpha_ann_pct": 1.0,
    "min_long_only_alpha_t": 2.0,
    # Long/short leg must survive costs; when the sector map is present the
    # sector-neutral book is used, otherwise the beta-neutral book is the proxy.
    # The gate uses the L/S book's alpha measure rather than CAGR, and its alpha
    # t-stat rather than the ordinary mean-return t-stat.
    "min_ls_net_spread_ann_pct": 2.0,
    "min_ls_net_t": 2.0,
    # Neither the strategy grid nor the threshold-rule trials may be overfit.
    "max_strategy_pbo": 0.50,
    "max_model_pbo": 0.50,
}


def evaluate_tradeable_promotion(
    report: Dict,
    xs_report: Optional[Dict] = None,
    horizon: str = "20",
    thresholds: Optional[Dict[str, float]] = None,
) -> Dict:
    """Evaluate whether a model has a *tradeable, cost-surviving* edge.

    This replaces the old hard-coded "h20 DirAcc >= 56%" promotion gate. Absolute
    directional accuracy over a rising universe is dominated by the unconditional
    up-rate, so it is retained only as a diagnostic. Promotion now requires:

      1. Raw-return rank IC (and beta-residual IC) on the OOF predictions.
      2. Positive long-only alpha vs an equal-weight benchmark after cash costs.
      3. Positive sector-neutral long/short alpha after costs when available,
         otherwise the beta-neutral proxy.
      4. Low CSCV PBO for the strategy grid and for the threshold-rule sweep.

    When available, the sector-neutral long/short book is the promotion metric;
    older reports without one retain the beta-neutral proxy.

    ``model_pbo`` comes from ``tune_and_train``'s six-threshold signal sweep on
    daily returns. It is a *threshold-rule sensitivity* PBO, not a PBO across
    model fits; it is deliberately labelled as such and kept as a conservative
    blocker. The report's ``snapshot`` diagnostics expose the cache path and
    generation time so a stale backtest report can be spotted at a glance.

    Returns a dict with ``checks`` (name/ok/detail), ``failed``, and ``passed``.
    """
    th = {**PROMOTION_THRESHOLDS, **(thresholds or {})}

    def _block(container: Dict, horizon_key: str) -> Dict:
        if not isinstance(container, dict):
            return {}
        for key in (str(horizon_key), f"h{horizon_key}"):
            if key in container:
                return container.get(key) or {}
        return {}

    horizons = (report or {}).get("horizons", {})
    h = _block(horizons, horizon)
    da = float(h.get("directional_accuracy", 0.0))
    base = float(h.get("base_rate_up", 0.5))

    xs_h: Dict = {}
    strategy_pbo = float("nan")
    xs_note = "xs_backtest_report.json missing"
    if isinstance(xs_report, dict):
        xs_h = _block(xs_report.get("horizons", {}) or {}, horizon)
        pbo_block = _block(xs_report.get("pbo", {}) or {}, horizon)
        strategy_pbo = float(pbo_block.get("pbo", float("nan")))
        xs_note = xs_report.get("neutralisation", "")

    diag = xs_h.get("signal_diagnostics", {}) or {}
    raw_ic = float(diag.get("mean_ic_raw_return", float("nan")))
    resid_ic = float(diag.get("mean_ic_beta_residual", float("nan")))
    long_only = xs_h.get("long_only", {}) or {}
    alpha_beta = long_only.get("alpha_beta", {}) or {}
    alpha_ann = float(alpha_beta.get("alpha_ann_pct", float("nan")))
    alpha_t = float(alpha_beta.get("alpha_tstat", float("nan")))
    sector_block = xs_h.get("long_short_sector_neutral", {}) or {}
    has_sector_neutral = int((sector_block.get("metrics", {}) or {}).get("n_periods", 0)) > 0
    ls_block = (sector_block if has_sector_neutral
                else xs_h.get("long_short_beta_neutral", {}) or {})
    ls = ls_block.get("metrics", {}) or {}
    ls_alpha_beta = ls_block.get("alpha_beta", {}) or {}
    # Prefer the beta-hedged alpha vs zero; fall back to net CAGR for old reports.
    if "alpha_ann_pct" in ls_alpha_beta:
        ls_spread = float(ls_alpha_beta.get("alpha_ann_pct", float("nan")))
    else:
        ls_spread = float(ls.get("cagr_pct", float("nan")))
    if "alpha_tstat" in ls_alpha_beta:
        ls_t = float(ls_alpha_beta.get("alpha_tstat", float("nan")))
    else:
        ls_t = float(ls.get("t_stat", float("nan")))
    model_pbo = float(((report or {}).get("pbo", {}) or {}).get("pbo", float("nan")))

    def _finite_ge(value: float, floor: float) -> bool:
        return bool(np.isfinite(value) and value >= floor)

    def _finite_le(value: float, cap: float) -> bool:
        return bool(np.isfinite(value) and value <= cap)

    checks = [
        {
            "name": f"Raw-return Rank IC h={horizon} >= {th['min_raw_ic']}",
            "ok": _finite_ge(raw_ic, th["min_raw_ic"]),
            "detail": "missing" if not np.isfinite(raw_ic) else f"{raw_ic:.4f}",
        },
        {
            "name": f"Beta-residual Rank IC h={horizon} >= {th['min_resid_ic']}",
            "ok": _finite_ge(resid_ic, th["min_resid_ic"]),
            "detail": "missing" if not np.isfinite(resid_ic) else f"{resid_ic:.4f}",
        },
        {
            "name": f"Long-only alpha vs EW >= {th['min_long_only_alpha_ann_pct']}%/yr",
            "ok": _finite_ge(alpha_ann, th["min_long_only_alpha_ann_pct"]),
            "detail": "missing" if not np.isfinite(alpha_ann) else f"{alpha_ann:+.2f}%/yr",
        },
        {
            "name": f"Long-only alpha t-stat >= {th['min_long_only_alpha_t']}",
            "ok": _finite_ge(alpha_t, th["min_long_only_alpha_t"]),
            "detail": "missing" if not np.isfinite(alpha_t) else f"{alpha_t:+.2f}",
        },
        {
            "name": f"{'Sector-neutral' if has_sector_neutral else 'Beta-neutral'} L/S net alpha >= {th['min_ls_net_spread_ann_pct']}%/yr",
            "ok": _finite_ge(ls_spread, th["min_ls_net_spread_ann_pct"]),
            "detail": "missing" if not np.isfinite(ls_spread) else f"{ls_spread:+.2f}%/yr",
        },
        {
            "name": f"{'Sector-neutral' if has_sector_neutral else 'Beta-neutral'} L/S net alpha t >= {th['min_ls_net_t']}",
            "ok": _finite_ge(ls_t, th["min_ls_net_t"]),
            "detail": "missing" if not np.isfinite(ls_t) else f"{ls_t:+.2f}",
        },
        {
            "name": f"Strategy-grid PBO <= {th['max_strategy_pbo']}",
            "ok": _finite_le(strategy_pbo, th["max_strategy_pbo"]),
            "detail": "missing" if not np.isfinite(strategy_pbo) else f"{strategy_pbo:.3f}",
        },
        {
            "name": f"Threshold-rule sensitivity PBO <= {th['max_model_pbo']}",
            "ok": _finite_le(model_pbo, th["max_model_pbo"]),
            "detail": "missing" if not np.isfinite(model_pbo) else f"{model_pbo:.3f}",
        },
    ]

    failed = [c["name"] for c in checks if not c["ok"]]
    return {
        "horizon": str(horizon),
        "checks": checks,
        "failed": failed,
        "passed": not failed,
        "diagnostics": {
            "directional_accuracy": round(da, 4),
            "base_rate_up": round(base, 4),
            "excess_vs_base_pp": round((da - base) * 100.0, 2),
            "normalised_target_ic": round(float(h.get("daily_mean_ic", 0.0)), 4),
            "neutralisation_note": xs_note,
            "sector_neutral_note": (
                f"Sector-neutral long/short evaluated using {xs_report.get('sector_map')} "
                f"({sector_block.get('sector_coverage_pct', 0)}% symbol coverage)."
                if has_sector_neutral and xs_report.get("sector_map") else
                "No sector map in report; beta-neutral long/short used as the disclosed proxy."
            ),
            "ls_metric_note": (
                "L/S gate uses beta-hedged alpha vs zero and its alpha t-stat, "
                "not CAGR or the ordinary mean-return t-stat."
            ),
            "pbo_metric_note": (
                "model_pbo is a six-threshold signal-rule sweep on daily "
                "returns, i.e. threshold-rule sensitivity, not model-fit PBO."
            ),
        },
        "snapshot": {
            "xs_generated_at": (xs_report or {}).get("generated_at"),
            "xs_cache": (xs_report or {}).get("cache"),
            "slippage_bps_per_side": (xs_report or {}).get("slippage_bps_per_side"),
            "fill_mode": (xs_report or {}).get("fill_mode"),
            "portfolio_mode": (xs_report or {}).get("portfolio_mode", "decile"),
            "fno_constrained": bool((xs_report or {}).get("fno_constrained", False)),
            "pit_universe": bool((xs_report or {}).get("pit_universe", False)),
        },
        "thresholds": th,
    }
