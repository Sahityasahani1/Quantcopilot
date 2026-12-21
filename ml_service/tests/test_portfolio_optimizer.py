"""Unit tests for F&O-constrained convex portfolio optimizer and lot rounding."""

from __future__ import annotations

import numpy as np
import pandas as pd

from ml_service.portfolio_optimizer import (
    estimate_shrunk_covariance,
    optimize_daily_weights,
    round_fno_lots,
)


def test_fno_short_prohibition_and_sector_neutrality() -> None:
    rng = np.random.default_rng(7)
    rets = pd.DataFrame(rng.normal(0.0, 0.015, size=(120, 6)), columns=["A", "B", "C", "D", "E", "F"])
    cov = estimate_shrunk_covariance(rets)

    # B, D, F have negative alpha, but F is NOT F&O eligible so w[5] must be >= 0.0
    alpha = [0.05, -0.04, 0.04, -0.05, 0.03, -0.06]
    is_fno = [True, True, True, True, False, False]
    sectors = ["IT", "IT", "BANK", "BANK", "IT", "BANK"]
    adv = [5e8, 5e8, 5e8, 5e8, 5e8, 1e7]  # F also has lower ADV

    w = optimize_daily_weights(
        alpha_vec=alpha,
        cov_matrix=cov,
        prev_weights=np.zeros(6),
        is_fno_mask=is_fno,
        sector_vec=sectors,
        adv_vec=adv,
        aum_inr=1e7,
        mode="fno_ls",
        max_sector_net=0.02,
    )
    # Non-F&O symbols (index 4 and 5) must never be shorted
    assert w[4] >= -1e-9
    assert w[5] >= -1e-9
    # Net exposure ~ 0
    assert abs(float(np.sum(w))) < 1e-3
    # Sector net exposure <= 0.02 (+ solver tol)
    it_net = abs(float(w[0] + w[1] + w[4]))
    bank_net = abs(float(w[2] + w[3] + w[5]))
    assert it_net <= 0.025
    assert bank_net <= 0.025


def test_round_fno_lots_divisibility() -> None:
    weights = [-0.04, 0.04, -0.01]
    prices = [1000.0, 500.0, 200.0]
    lot_sizes = [250, 1, 1]
    is_fno = [True, False, False]
    aum = 1e7

    adj, resid = round_fno_lots(weights, prices, lot_sizes, is_fno, aum_inr=aum)
    shares_0 = round(adj[0] * aum / prices[0])
    assert shares_0 % 250 == 0
    # Non-F&O negative weight clamped to 0
    assert adj[2] == 0.0
    assert resid >= 0.0
