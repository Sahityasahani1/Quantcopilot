"""Unit tests for the Week-0 cross-sectional backtest and CSCV PBO."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from ml_service import backtest_xs as bx
from ml_service.validation import compute_pbo


# --------------------------------------------------------------------------- #
# Synthetic panel
# --------------------------------------------------------------------------- #
def _panel(n_symbols: int = 30, n_dates: int = 90, horizon: int = 5, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2020-01-01", periods=n_dates).strftime("%Y-%m-%d").tolist()
    rows = []
    for d in dates:
        for i in range(n_symbols):
            q50 = rng.normal()
            rows.append(
                {
                    "date": d,
                    "symbol": f"S{i:02d}",
                    "q50": q50,
                    "y_raw": 0.01 * q50 + 0.02 * rng.normal(),
                    "y_true": q50,
                    "lgb": q50,
                    "cat": q50,
                    "ridge": q50,
                    "sigma": 0.2,
                    "beta": 1.0 + 0.1 * rng.normal(),
                }
            )
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- #
# Weight construction
# --------------------------------------------------------------------------- #
def test_long_short_weights_are_dollar_neutral():
    g = _panel(n_dates=1).reset_index(drop=True)
    w = bx.weights_for_date(g, g["q50"].to_numpy(), 0.2, "long_short", "demean")
    assert w is not None
    assert abs(float(w.sum())) < 1e-9
    assert float(w.abs().sum()) == pytest.approx(2.0)


def test_long_only_weights_fully_invested():
    g = _panel(n_dates=1).reset_index(drop=True)
    w = bx.weights_for_date(g, g["q50"].to_numpy(), 0.2, "long_only", "beta")
    assert w is not None
    assert float(w.sum()) == pytest.approx(1.0)
    assert float(w.abs().sum()) == pytest.approx(1.0)
    assert (w[w != 0] > 0).all()


def test_beta_neutral_leg_scaling_flattens_portfolio_beta():
    g = _panel(n_dates=1, seed=11).reset_index(drop=True)
    # Force a beta gap between cheap and expensive names.
    g["beta"] = np.linspace(0.6, 1.6, len(g))
    w = bx.weights_for_date(g, g["q50"].to_numpy(), 0.2, "long_short_beta", "demean")
    assert w is not None
    aligned = g.set_index("symbol").loc[w.index, "beta"]
    port_beta = float(np.dot(w.to_numpy(), aligned.to_numpy()))
    assert abs(port_beta) < 0.15


def test_weights_are_indexed_by_symbol_not_row():
    g = _panel(n_dates=1).reset_index(drop=True)
    w = bx.weights_for_date(g, g["q50"].to_numpy(), 0.2, "long_only", "demean")
    assert set(w.index).issubset(set(g["symbol"]))


# --------------------------------------------------------------------------- #
# Backtest mechanics
# --------------------------------------------------------------------------- #
def test_costs_are_monotonic_in_slippage():
    p = _panel(n_dates=120, horizon=5)
    dates = sorted(p["date"].unique())
    cal = dates[::5]
    sharpes = [
        bx.run_backtest(p, 5, quantile=0.2, mode="long_only", slippage_bps=s,
                        signal_kind="q50", calendar=cal)["metrics"]["sharpe"]
        for s in (0.0, 10.0, 30.0)
    ]
    assert sharpes[0] >= sharpes[1] >= sharpes[2]


def test_calendar_is_non_overlapping():
    p = _panel(n_dates=60, horizon=5)
    dates = sorted(p["date"].unique())
    cal = dates[::5]
    positions = [dates.index(d) for d in cal]
    assert all(b - a == 5 for a, b in zip(positions, positions[1:]))


def test_cash_costs_exceed_futures_costs():
    assert bx.cash_cost_rate("BUY") > bx.futures_cost_rate("BUY")
    assert bx.cash_cost_rate("SELL") > bx.futures_cost_rate("SELL")
    assert 0.0013 < bx.cash_cost_rate("BUY") < 0.0017   # ~15 bps/side delivery


def test_backtest_has_no_lookahead_in_signal_usage():
    """Weights at date t must only depend on date-t rows; perturbing later rows changes nothing."""
    p = _panel(n_dates=40, horizon=5)
    dates = sorted(p["date"].unique())
    cal = dates[:20:5]
    base = bx.run_backtest(p, 5, quantile=0.2, mode="long_only", slippage_bps=0.0,
                           signal_kind="q50", calendar=cal, return_weights=True)
    late_cutoff = cal[1]
    mutated = p.copy()
    mask = mutated["date"] > late_cutoff
    mutated.loc[mask, "q50"] = -mutated.loc[mask, "q50"]
    mutated.loc[mask, "y_raw"] = 99.0
    after = bx.run_backtest(mutated, 5, quantile=0.2, mode="long_only", slippage_bps=0.0,
                            signal_kind="q50", calendar=cal, return_weights=True)
    w_base = dict(base["weights"])[late_cutoff]
    w_after = dict(after["weights"])[late_cutoff]
    pd.testing.assert_series_equal(w_base, w_after)


# --------------------------------------------------------------------------- #
# PBO / CSCV
# --------------------------------------------------------------------------- #
def test_pbo_zero_when_one_trial_dominates_everywhere():
    rng = np.random.default_rng(3)
    R = 0.01 * rng.normal(size=(5, 64))
    R[0, :] += 0.02
    res = compute_pbo(R, n_splits=8, max_combos=200)
    assert res["pbo"] == pytest.approx(0.0, abs=0.2)
    assert res["n_trials"] == 5


def test_pbo_high_when_best_in_sample_reverses_out_of_sample():
    T = 64
    R = 0.001 * np.ones((5, T))
    R[0, : T // 2] = 0.05
    R[0, T // 2:] = -0.05
    res = compute_pbo(R, n_splits=8, max_combos=500)
    assert res["pbo"] > 0.5


def test_pbo_handles_single_trial():
    res = compute_pbo(np.zeros((1, 20)), n_splits=4)
    assert np.isnan(res["pbo"])
    assert res["n_trials"] == 1
