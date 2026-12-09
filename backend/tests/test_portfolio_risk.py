"""Phase 2 Portfolio VaR/CVaR & Realized NAV Performance Verification Tests."""

import math
import os
import sys

import numpy as np
import pandas as pd
import pytest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
for p in (ROOT_DIR,):
    if p not in sys.path:
        sys.path.insert(0, p)

from ml_service.portfolio_risk import compute_nav_performance, compute_portfolio_var_cvar


def test_var_cvar_historical_and_cornish_fisher():
    rng = np.random.default_rng(7)
    n_days = 252
    # Asset A negatively skewed with crash tail, Asset B milder
    r_a = rng.normal(0.0005, 0.018, n_days)
    r_a[:5] = [-0.075, -0.062, -0.055, -0.048, -0.041]
    r_b = rng.normal(0.0003, 0.012, n_days)

    positions = [
        {"symbol": "AAA", "quantity": 100.0, "current_price": 1000.0, "side": "LONG", "leverage": 1.0},
        {"symbol": "BBB", "quantity": 50.0, "current_price": 2000.0, "side": "LONG", "leverage": 1.0},
    ]
    closes_a = pd.Series(np.concatenate([[100.0], 100.0 * np.cumprod(1.0 + r_a)]))
    closes_b = pd.Series(np.concatenate([[100.0], 100.0 * np.cumprod(1.0 + r_b)]))
    history_map = {"AAA": closes_a, "BBB": closes_b}
    res = compute_portfolio_var_cvar(positions, history_map=history_map, confidence=0.99, lookback_days=252)

    assert res["insufficient_history"] is False
    assert res["var_99"] > 0.0
    assert res["cvar_99"] >= res["var_99"]  # Expected Shortfall always >= VaR
    assert res["parametric_var_99"] > 0.0
    assert res["cornish_fisher_var_99"] > res["parametric_var_99"]  # Negative skew inflates CF tail


def test_var_insufficient_history_guard():
    positions = [{"symbol": "SHORT_HIST", "quantity": 10.0, "current_price": 500.0, "side": "LONG", "leverage": 1.0}]
    res = compute_portfolio_var_cvar(positions, history_map={"SHORT_HIST": np.array([0.01, -0.02, 0.005])})
    assert res["insufficient_history"] is True
    assert res["var_99"] == 0.0


def test_nav_performance_sharpe_and_guard():
    assert compute_nav_performance([0.5, 0.2, -0.1])["insufficient_history"] is True
    assert compute_nav_performance([0.5, 0.2, -0.1])["sharpe_ratio"] == 0.0

    # Closed-form daily return series (decimal) -> exact annualized Sharpe verification
    rng = np.random.default_rng(11)
    daily_dec = rng.normal(0.0012, 0.0085, 120)
    perf = compute_nav_performance(daily_dec.tolist(), risk_free_annual=0.065)
    assert perf["insufficient_history"] is False

    rf_daily = 0.065 / 252.0
    excess = daily_dec - rf_daily
    expected_sharpe = round((np.mean(excess) / np.std(excess, ddof=1)) * math.sqrt(252.0), 3)
    assert abs(perf["sharpe_ratio"] - expected_sharpe) < 1e-3
    assert perf["volatility_annualized_pct"] > 0.0
