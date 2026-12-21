"""Tests for Tier 0 ensemble uniqueness wiring, PBO audit, and DRL temperature scaling."""

from __future__ import annotations

import numpy as np
import pandas as pd
import torch

from ml_service.drl_policy import DeepRLTradingAgent
from ml_service.ensemble_forecaster import HeterogeneousEnsemble
from ml_service.feature_engine_v2 import ALPHA_FEATURE_NAMES_V2
from ml_service.targets import compute_label_uniqueness_weights
from ml_service.tune_and_train import _build_tactical_target_weights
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


def test_pbo_ignores_non_finite_returns() -> None:
    """A NaN-poisoned trial must not be ranked as an OOS loser."""
    rng = np.random.default_rng(11)
    R = rng.normal(0.0, 0.01, size=(5, 120))
    R[0, :] += 0.004  # genuine edge
    clean = compute_pbo(R, n_splits=8, seed=11)
    R_with_nan = R.copy()
    R_with_nan[2, ::7] = np.nan  # noisy trial with holes
    dirty = compute_pbo(R_with_nan, n_splits=8, seed=11)
    assert np.isfinite(dirty["pbo"])
    assert abs(dirty["pbo"] - clean["pbo"]) < 0.15
    assert dirty["pbo"] < 0.5


def test_tactical_long_only_weights_do_not_include_short_positions() -> None:
    n = 20
    panel = pd.DataFrame({
        "Date": ["2026-01-02"] * n,
        "Symbol": [f"S{i:02d}" for i in range(n)],
        "p1": np.arange(n, dtype=np.float64),
        "p5": np.arange(n, dtype=np.float64),
        "p20": np.arange(n, dtype=np.float64),
        "vix_norm": np.zeros(n, dtype=np.float64),
        "sigma_t": np.full(n, 0.015, dtype=np.float64),
    })

    long_only = _build_tactical_target_weights(panel, long_only=True)
    long_short = _build_tactical_target_weights(panel, long_only=False)

    assert (long_only["w_day"] >= 0.0).all()
    assert (long_only["w_day"] > 0.0).any()
    assert (long_short["w_day"] < 0.0).any()


def test_ensemble_accepts_per_horizon_uniqueness_weights() -> None:
    rng = np.random.default_rng(21)
    n = 90
    X = rng.normal(size=(n, len(ALPHA_FEATURE_NAMES_V2))).astype(np.float64)
    y_targets = {h: rng.normal(scale=0.5, size=n) for h in (1, 3, 5, 10, 20)}
    y_tb = rng.integers(0, 3, size=n)
    assets = np.array(["INFY"] * 45 + ["SBIN"] * 45)
    bar_idx = np.concatenate([np.arange(45), np.arange(45)])
    uw_by_h = {
        h: compute_label_uniqueness_weights(assets, bar_idx, bar_idx + h) for h in (1, 3, 5, 10, 20)
    }
    # Overlap grows with horizon: h=1 labels are far more unique than h=20 labels.
    assert uw_by_h[1].mean() > uw_by_h[5].mean() > uw_by_h[20].mean()
    assert uw_by_h[1].mean() > 0.4
    assert uw_by_h[20].mean() < 0.15

    dates = np.array([f"2025-02-{(i % 28) + 1:02d}" for i in range(n)])
    ens = HeterogeneousEnsemble(
        feature_names=ALPHA_FEATURE_NAMES_V2,
        lgbm_params={"n_estimators": 8, "max_depth": 3, "num_leaves": 7, "min_child_samples": 5, "verbose": -1},
        ridge_alpha=100.0,
    )
    ens.fit_fold_models(X, y_targets, y_tb, dates_train=dates, uniqueness_weights=uw_by_h)
    preds, _ = ens.predict_tabular_batch(X[:7])
    assert preds[1]["lgb_q"].shape == (7, 5)


def test_balanced_class_weights_and_temperature_fit() -> None:
    from ml_service.drl_policy import balanced_class_weights, fit_policy_temperature

    # 90% HOLD, 10% BUY -> BUY must end up weighted far above HOLD
    actions = [2] * 90 + [0] * 10
    w = balanced_class_weights(actions)
    assert w[2] > 0 and w[0] > 0
    assert w[0] > 4 * w[2]
    assert w[1] == 0.0 and w[3] == 0.0

    torch.manual_seed(0)
    agent = DeepRLTradingAgent(state_dim=len(ALPHA_FEATURE_NAMES_V2) + 6, hidden_dim=16)
    states = np.random.default_rng(0).normal(size=(24, len(ALPHA_FEATURE_NAMES_V2) + 6)).astype(np.float32)
    temp = fit_policy_temperature(agent, states, actions[:24])
    assert 0.5 <= temp <= 5.0

    # Temperature is monotone: it must never change the argmax action.
    x = torch.as_tensor(states)
    with torch.no_grad():
        agent.logit_temperature.fill_(0.5)
        p_sharp, _, _, _ = agent(x)
        agent.logit_temperature.fill_(5.0)
        p_flat, _, _, _ = agent(x)
    assert torch.equal(p_sharp.argmax(dim=-1), p_flat.argmax(dim=-1))
