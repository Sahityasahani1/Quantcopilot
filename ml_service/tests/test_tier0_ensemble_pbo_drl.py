"""Tests for Tier 0 ensemble uniqueness wiring, PBO audit, and DRL temperature scaling."""

from __future__ import annotations

import numpy as np
import torch

from ml_service.drl_policy import DeepRLTradingAgent
from ml_service.ensemble_forecaster import HeterogeneousEnsemble
from ml_service.feature_engine_v2 import ALPHA_FEATURE_NAMES_V2
from ml_service.targets import compute_label_uniqueness_weights
from ml_service.validation import compute_pbo


def test_ensemble_fit_accepts_uniqueness_weights() -> None:
    rng = np.random.default_rng(7)
    n = 120
    X = rng.normal(size=(n, len(ALPHA_FEATURE_NAMES_V2))).astype(np.float64)
    y_targets = {h: rng.normal(scale=0.5, size=n) for h in (1, 3, 5, 10, 20)}
    y_tb = rng.integers(0, 3, size=n)
    assets = np.array(["RELIANCE"] * 60 + ["TCS"] * 60)
    bar_idx = np.concatenate([np.arange(60), np.arange(60)])
    uw = compute_label_uniqueness_weights(assets, bar_idx, bar_idx + 10)
    dates = np.array([f"2025-01-{(i % 28) + 1:02d}" for i in range(n)])

    ens = HeterogeneousEnsemble(
        feature_names=ALPHA_FEATURE_NAMES_V2,
        lgbm_params={"n_estimators": 8, "max_depth": 3, "num_leaves": 7, "min_child_samples": 5, "verbose": -1},
        ridge_alpha=100.0,
    )
    ens.fit_fold_models(X, y_targets, y_tb, dates_train=dates, uniqueness_weights=uw)
    preds, tb_probs = ens.predict_tabular_batch(X[:10], dates=dates[:10])
    assert 20 in preds
    assert preds[20]["lgb_q"].shape == (10, 5)
    assert tb_probs.shape == (10, 3)


def test_compute_pbo_distinguishes_edge_from_noise() -> None:
    rng = np.random.default_rng(123)
    # 6 trials over 160 periods; trial 0 has genuine positive drift, others pure noise
    R = rng.normal(0.0, 0.01, size=(6, 160))
    R[0, :] += 0.004
    res = compute_pbo(R, n_splits=8, seed=123)
    assert 0.0 <= res["pbo"] <= 1.0
    assert res["pbo"] < 0.25


def test_drl_logit_temperature_scales_entropy() -> None:
    agent = DeepRLTradingAgent(state_dim=len(ALPHA_FEATURE_NAMES_V2) + 6, hidden_dim=32)
    agent.eval()
    x = torch.randn(4, len(ALPHA_FEATURE_NAMES_V2) + 6)
    with torch.no_grad():
        agent.logit_temperature.fill_(1.0)
        p_unit, _, _, _ = agent(x)
        agent.logit_temperature.fill_(0.5)
        p_sharp, _, _, _ = agent(x)

    assert torch.allclose(p_unit.sum(dim=-1), torch.ones(4), atol=1e-5)
    assert torch.allclose(p_sharp.sum(dim=-1), torch.ones(4), atol=1e-5)
    ent_unit = -(p_unit * torch.log(p_unit.clamp_min(1e-9))).sum(dim=-1).mean()
    ent_sharp = -(p_sharp * torch.log(p_sharp.clamp_min(1e-9))).sum(dim=-1).mean()
    assert ent_sharp <= ent_unit + 1e-5
