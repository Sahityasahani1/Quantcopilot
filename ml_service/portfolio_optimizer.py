"""F&O-constrained convex portfolio optimizer with Ledoit-Wolf shrinkage and NSE lot rounding."""

from __future__ import annotations

from typing import Dict, List, Sequence, Tuple

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from sklearn.covariance import LedoitWolf


def estimate_shrunk_covariance(returns_df: pd.DataFrame) -> np.ndarray:
    """Estimate a positive-definite covariance matrix using Ledoit-Wolf shrinkage."""
    n_assets = returns_df.shape[1]
    if n_assets == 0:
        return np.zeros((0, 0), dtype=np.float64)
    clean = returns_df.fillna(0.0).to_numpy(dtype=np.float64)
    if clean.shape[0] < 10:
        var = np.var(clean, axis=0) if clean.shape[0] > 1 else np.full(n_assets, 0.0004)
        return np.diag(np.clip(var, 1e-6, 0.25))
    try:
        lw = LedoitWolf(assume_centered=False).fit(clean)
        cov = np.asarray(lw.covariance_, dtype=np.float64)
        return 0.5 * (cov + cov.T) + np.eye(n_assets) * 1e-6
    except Exception:
        cov = np.cov(clean, rowvar=False)
        return np.nan_to_num(cov, nan=1e-4) + np.eye(n_assets) * 1e-5


def optimize_daily_weights(
    alpha_vec: Sequence[float],
    cov_matrix: np.ndarray,
    prev_weights: Sequence[float],
    is_fno_mask: Sequence[bool],
    sector_vec: Sequence[str],
    adv_vec: Sequence[float],
    aum_inr: float = 1e7,
    mode: str = "fno_ls",
    risk_aversion: float = 2.5,
    tc_penalty: float = 0.002,
    max_single_weight: float = 0.05,
    max_adv_participation: float = 0.05,
    max_sector_net: float = 0.02,
) -> np.ndarray:
    """Solve convex mean-variance + L1-turnover QP with SEBI F&O shorting & sector caps.

    In ``fno_ls`` mode, net exposure sums to 0.0 and overnight shorts (w_i < 0) are
    strictly forbidden on non-F&O cash equities (lb = 0.0).
    In ``long_only_hedged`` mode, all weights are non-negative and sum to 1.0.
    """
    alpha = np.asarray(alpha_vec, dtype=np.float64)
    prev = np.asarray(prev_weights, dtype=np.float64)
    fno = np.asarray(is_fno_mask, dtype=bool)
    adv = np.asarray(adv_vec, dtype=np.float64)
    n = len(alpha)
    if n == 0:
        return np.zeros(0, dtype=np.float64)

    cov = np.asarray(cov_matrix, dtype=np.float64)
    if cov.shape != (n, n):
        cov = np.eye(n, dtype=np.float64) * 1e-4

    # Per-asset ADV liquidity cap
    adv_caps = np.where(
        np.isfinite(adv) & (adv > 0),
        np.minimum(max_single_weight, max_adv_participation * adv / max(aum_inr, 1.0)),
        max_single_weight,
    )
    adv_caps = np.clip(adv_caps, 0.002, max_single_weight)

    bounds: List[Tuple[float, float]] = []
    for i in range(n):
        cap = float(adv_caps[i])
        if mode == "long_only_hedged":
            bounds.append((0.0, cap))
        else:
            lb = -cap if bool(fno[i]) else 0.0
            bounds.append((lb, cap))

    target_net = 1.0 if mode == "long_only_hedged" else 0.0

    # Smooth L1 turnover approximation: sqrt((w - prev)^2 + eps)
    eps_l1 = 1e-6

    def objective(w: np.ndarray) -> float:
        ret_term = float(np.dot(alpha, w))
        risk_term = 0.5 * risk_aversion * float(w @ cov @ w)
        tc_term = tc_penalty * float(np.sum(np.sqrt((w - prev) ** 2 + eps_l1)))
        return -(ret_term - risk_term - tc_term)

    def grad(w: np.ndarray) -> np.ndarray:
        diff = w - prev
        tc_grad = tc_penalty * diff / np.sqrt(diff ** 2 + eps_l1)
        return -alpha + risk_aversion * (cov @ w) + tc_grad

    ones = np.ones(n, dtype=np.float64)
    constraints: List[Dict[str, object]] = [
        {"type": "eq", "fun": lambda w, t=target_net: float(np.sum(w) - t), "jac": lambda w, o=ones: o}
    ]
    if mode != "long_only_hedged":
        # Gross exposure cap <= 2.0 (smooth L1 norm)
        constraints.append({
            "type": "ineq",
            "fun": lambda w: 2.0 - float(np.sum(np.sqrt(w ** 2 + eps_l1))),
            "jac": lambda w: -(w / np.sqrt(w ** 2 + eps_l1)),
        })
        # Linear sector neutrality constraints (two one-sided inequalities with analytic Jacobians)
        sectors = [str(s) for s in sector_vec]
        unique_sectors = sorted(set(sectors))
        if len(unique_sectors) > 1:
            for sec in unique_sectors:
                mask = np.asarray([1.0 if s == sec else 0.0 for s in sectors], dtype=np.float64)
                if np.sum(mask) >= 2:
                    constraints.append({
                        "type": "ineq",
                        "fun": lambda w, m=mask, cap=max_sector_net: cap - float(np.dot(m, w)),
                        "jac": lambda w, m=mask: -m,
                    })
                    constraints.append({
                        "type": "ineq",
                        "fun": lambda w, m=mask, cap=max_sector_net: cap + float(np.dot(m, w)),
                        "jac": lambda w, m=mask: m,
                    })

    # Initial feasible point
    w0 = np.clip(prev, [b[0] for b in bounds], [b[1] for b in bounds])
    if np.sum(np.abs(w0)) < 1e-8:
        if mode == "long_only_hedged":
            w0 = np.full(n, 1.0 / n, dtype=np.float64)
        else:
            w0 = np.zeros(n, dtype=np.float64)

    res = minimize(
        objective,
        w0,
        jac=grad,
        method="SLSQP",
        bounds=bounds,
        constraints=constraints,
        options={"maxiter": 80, "ftol": 1e-6},
    )
    w_opt = np.asarray(res.x if res.success else w0, dtype=np.float64)

    # Strictly enforce non-F&O short prohibition & bounds post-solve
    for i, (lb, ub) in enumerate(bounds):
        w_opt[i] = float(np.clip(w_opt[i], lb, ub))
    return w_opt


def round_fno_lots(
    weights: Sequence[float],
    prices: Sequence[float],
    lot_sizes: Sequence[int],
    is_fno_mask: Sequence[bool],
    aum_inr: float = 1e7,
) -> Tuple[np.ndarray, float]:
    """Discretize F&O positions (and shorts) to exact NSE lot multiples; return (adj_weights, residual_l1)."""
    w = np.asarray(weights, dtype=np.float64).copy()
    px = np.asarray(prices, dtype=np.float64)
    lots = np.asarray(lot_sizes, dtype=np.int64)
    fno = np.asarray(is_fno_mask, dtype=bool)
    out = w.copy()

    for i in range(len(w)):
        if (w[i] < 0 or fno[i]) and px[i] > 0 and lots[i] > 1:
            target_shares = w[i] * aum_inr / px[i]
            n_lots = int(np.round(target_shares / lots[i]))
            if not fno[i]:
                n_lots = max(0, n_lots)
            rounded_shares = n_lots * int(lots[i])
            out[i] = (rounded_shares * px[i]) / max(aum_inr, 1.0)
        elif not fno[i] and out[i] < 0:
            out[i] = 0.0

    residual_l1 = float(np.sum(np.abs(out - w)))
    return out, residual_l1
