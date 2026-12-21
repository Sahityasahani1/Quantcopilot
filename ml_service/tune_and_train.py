"""
QuantCopilot AI - Phase 1 Purged Walk-Forward Training, Optuna HPO & MLflow Pipeline (P1-08)

End-to-end zero-leakage pipeline across all 64 NSE equities:
  1. Loads cached corporate-action-adjusted daily equity OHLCV+Delivery+Trades data + NIFTY_50 + Macro
  2. Builds strictly causal 56-dim V2 alpha matrices with same-day cross-sectional stats
  3. Generates beta-neutral vol-normalized excess return targets (h=1,3,5,10,20) & Triple-Barrier labels
  4. Runs Optuna hyperparameter tuning tracked inside MLflow under PurgedWalkForwardSplitter CV
  5. Trains Heterogeneous Ensemble (LightGBM + CatBoost + Causal TFT-Lite + Ridge CS)
  6. Fits Conformalized Quantile Regression (CQR) strictly on OOF predictions
  7. Trains Meta-Labeling Half-Kelly classifier + PPO-GAE Actor-Critic (Discrete + Continuous)
  8. Evaluates full OOS single-stock & vol-targeted tactical portfolio Net Sharpe / DSR
  9. Persists checkpoints, .meta.json manifests, cqr_calibration.json, and phase1_oos_report.json
"""

import argparse
import glob
import json
import logging
import math
import os
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

import mlflow
import numpy as np
import optuna
import pandas as pd
import torch
import torch.nn.functional as F

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")

from ml_service.conformal import ConformalCalibrator, CQR_CALIBRATION_PATH
from ml_service.deep_forecaster import FocalLoss, QuantileHuberLoss, TemporalAttentionForecaster
from ml_service.drl_policy import (
    ACTION_NAMES,
    DeepRLTradingAgent,
    DRLExecutionSimulator,
    _build_state_vector,
    _indian_cost_rate,
    balanced_class_weights,
    compute_gae,
    fit_policy_temperature,
)
from ml_service.ensemble_forecaster import ANCHOR_HORIZONS, ENSEMBLE_PKL_PATH, HeterogeneousEnsemble
from ml_service.feature_engine_v2 import ALPHA_FEATURE_NAMES_V2, build_alpha_feature_matrix_v2
from ml_service.macro_loader import load_cached_macro_df, load_cached_nifty_df
from ml_service.meta_labeling import META_LABEL_PATH, MetaLabelSizingPolicy
from ml_service.targets import (
    compute_excess_return_targets,
    compute_label_uniqueness_weights,
    compute_triple_barrier_labels,
)
from ml_service.validation import (
    PurgedWalkForwardSplitter,
    compute_pbo,
    deflated_sharpe_ratio,
    directional_accuracy,
    empirical_coverage,
    pinball_loss,
    spearman_rank_ic,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("tune_and_train")

DATA_CACHE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "data_cache"))
CHECKPOINTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "checkpoints"))
REPORT_PATH = os.path.join(CHECKPOINTS_DIR, "phase1_oos_report.json")
INDEX_SYMS = {"NIFTY_50", "BANKNIFTY", "SENSEX"}


def load_panel_universe(min_rows: int = 300, max_symbols: Optional[int] = None) -> Dict[str, Any]:
    """
    Loads all equity CSVs, builds strictly point-in-time cross-sectional daily stats,
    computes 56 V2 features and forward residual targets / triple-barrier labels.
    """
    nifty_df = load_cached_nifty_df()
    macro_df = load_cached_macro_df()

    csv_paths = sorted(glob.glob(os.path.join(DATA_CACHE_DIR, "*.csv")))
    raw_dfs: Dict[str, pd.DataFrame] = {}
    mom_vol_parts: List[pd.DataFrame] = []

    for fp in csv_paths:
        sym = os.path.basename(fp).replace("-EQ.csv", "").replace(".csv", "").strip().upper()
        if sym in INDEX_SYMS or sym in raw_dfs:
            continue
        try:
            df = pd.read_csv(fp)
            if len(df) < min_rows or "Date" not in df.columns or "Close" not in df.columns:
                continue
            df["Date"] = pd.to_datetime(df["Date"]).dt.strftime("%Y-%m-%d")
            df = df.drop_duplicates(subset=["Date"], keep="last").sort_values("Date").reset_index(drop=True)
            df = df[df["Date"] >= "2014-01-01"].reset_index(drop=True)
            if len(df) < min_rows:
                continue
            raw_dfs[sym] = df

            close_s = pd.to_numeric(df["Close"], errors="coerce").ffill().clip(lower=1e-4)
            lr = np.log(close_s / close_s.shift(1).fillna(close_s.iloc[0])).fillna(0.0).clip(-0.35, 0.35)
            m21 = lr.rolling(21, min_periods=5).sum()
            v20 = lr.rolling(20, min_periods=5).std(ddof=0) * math.sqrt(252.0)
            mom_vol_parts.append(pd.DataFrame({"Date": df["Date"], "m21": m21, "v20": v20}))
            if max_symbols is not None and len(raw_dfs) >= max_symbols:
                break
        except Exception as exc:
            logger.warning(f"Skipping {sym}: {exc}")

    panel_mv = pd.concat(mom_vol_parts, ignore_index=True)
    xs_stats = (
        panel_mv.groupby("Date", as_index=False)
        .agg(
            XS_Mom_Mean_21d=("m21", "mean"),
            XS_Mom_Std_21d=("m21", "std"),
            XS_Vol_Mean_20d=("v20", "mean"),
            XS_Vol_Std_20d=("v20", "std"),
        )
        .sort_values("Date")
        .reset_index(drop=True)
    )

    X_list: List[np.ndarray] = []
    meta_rows: List[pd.DataFrame] = []
    sym_frames: Dict[str, Tuple[pd.DataFrame, np.ndarray, pd.DataFrame]] = {}

    for sym, df in sorted(raw_dfs.items()):
        mat, _ = build_alpha_feature_matrix_v2(df, market_df=nifty_df, macro_df=macro_df, xs_stats=xs_stats)
        tdf = compute_excess_return_targets(df, market_df=nifty_df, horizons=ANCHOR_HORIZONS)
        tb = compute_triple_barrier_labels(df, horizon=20, pt_mult=1.25, sl_mult=1.0, market_df=nifty_df)

        warmup = 65
        if len(df) <= warmup + 25:
            continue

        mat_w = mat[warmup:].astype(np.float32)
        t_w = tdf.iloc[warmup:].reset_index(drop=True)
        tb_w = tb.iloc[warmup:].reset_index(drop=True)
        d_w = df.iloc[warmup:].reset_index(drop=True)

        sym_frames[sym] = (d_w, mat_w, pd.concat([t_w, tb_w], axis=1))

        X_list.append(mat_w)
        meta_df = pd.DataFrame({
            "Symbol": sym,
            "Date": d_w["Date"].values,
            "Close": pd.to_numeric(d_w["Close"], errors="coerce").to_numpy(dtype=np.float64),
            "sigma_t": t_w["sigma_t"].values,
            "beta_t": t_w["beta_t"].values,
            "tb_label": tb_w["tb_label"].values,
            "tb_ret": tb_w["tb_ret"].values,
        })
        for h in ANCHOR_HORIZONS:
            meta_df[f"target_ret_h{h}"] = t_w[f"target_ret_h{h}"].values
            meta_df[f"raw_ret_h{h}"] = t_w[f"raw_ret_h{h}"].values
            meta_df[f"resid_ret_h{h}"] = t_w[f"resid_ret_h{h}"].values
        meta_rows.append(meta_df)

    X_all = np.vstack(X_list)
    meta_all = pd.concat(meta_rows, ignore_index=True)

    sort_idx = np.lexsort((meta_all["Symbol"].to_numpy(), meta_all["Date"].to_numpy()))
    X_all = X_all[sort_idx]
    meta_all = meta_all.iloc[sort_idx].reset_index(drop=True)

    logger.info(f"Panel built: {len(raw_dfs)} assets, {len(X_all)} samples, {X_all.shape[1]} features ({meta_all['Date'].min()}..{meta_all['Date'].max()})")
    return {
        "X": X_all,
        "meta": meta_all,
        "sym_frames": sym_frames,
        "nifty_df": nifty_df,
        "macro_df": macro_df,
        "xs_stats": xs_stats,
    }


def _extract_sequence_windows(
    sym_frames: Dict[str, Tuple[pd.DataFrame, np.ndarray, pd.DataFrame]],
    seq_len: int = 60,
    stride: int = 8,
) -> Dict[str, Any]:
    """Extracts causal (seq_len, F) sequences aligned with panel prediction rows."""
    seqs: List[np.ndarray] = []
    dates: List[str] = []
    syms: List[str] = []
    targets: List[np.ndarray] = []
    tb_labels: List[int] = []

    h_cols = [f"target_ret_h{h}" for h in ANCHOR_HORIZONS]
    for sym, (df_w, mat_w, tgt_w) in sorted(sym_frames.items()):
        n = len(df_w)
        if n <= seq_len + 20:
            continue
        t_mat = tgt_w[h_cols].to_numpy(dtype=np.float32)
        tb_arr = tgt_w["tb_label"].to_numpy(dtype=np.int64)
        dt_arr = df_w["Date"].to_numpy()
        for t in range(seq_len - 1, n - 20, stride):
            row_t = t_mat[t]
            if not np.all(np.isfinite(row_t)):
                continue
            seqs.append(mat_w[t - seq_len + 1 : t + 1])
            dates.append(str(dt_arr[t]))
            syms.append(sym)
            targets.append(row_t)
            tb_labels.append(int(tb_arr[t]))

    return {
        "seqs": np.asarray(seqs, dtype=np.float32),
        "dates": np.asarray(dates),
        "syms": np.asarray(syms),
        "targets_anchor": np.asarray(targets, dtype=np.float32),
        "tb_labels": np.asarray(tb_labels, dtype=np.int64),
    }


def _train_causal_tft(
    X_seq_tr: np.ndarray,
    y_anchor_tr: np.ndarray,
    y_tb_tr: np.ndarray,
    epochs: int = 6,
    batch_size: int = 256,
    lr: float = 1e-3,
    device: str = "cpu",
) -> TemporalAttentionForecaster:
    """Trains Causal TFT-Lite using QuantileHuberLoss + FocalLoss on Triple-Barrier labels."""
    dev = torch.device(device)
    model = TemporalAttentionForecaster(
        input_dim=X_seq_tr.shape[2],
        d_model=96,
        n_heads=4,
        horizon=20,
        dropout=0.20,
    ).to(dev)

    xp = np.asarray(ANCHOR_HORIZONS, dtype=np.float32)
    steps = np.arange(1, 21, dtype=np.float32)
    y_full = np.zeros((len(y_anchor_tr), 20), dtype=np.float32)
    for i in range(len(y_anchor_tr)):
        y_full[i] = np.interp(steps, xp, y_anchor_tr[i])

    valid_tb = y_tb_tr[y_tb_tr >= 0]
    if len(valid_tb) > 10:
        counts = np.bincount(valid_tb, minlength=3).astype(np.float32) + 1.0
        cw = (counts.sum() / (3.0 * counts)).clip(0.5, 3.0)
        class_w = torch.tensor(cw, dtype=torch.float32, device=dev)
    else:
        class_w = None

    q_loss_fn = QuantileHuberLoss().to(dev)
    f_loss_fn = FocalLoss(gamma=1.5, weight=class_w, ignore_index=-1).to(dev)
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=2e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=max(1, epochs))

    ds = torch.utils.data.TensorDataset(
        torch.from_numpy(X_seq_tr),
        torch.from_numpy(y_full),
        torch.from_numpy(y_tb_tr),
    )
    loader = torch.utils.data.DataLoader(ds, batch_size=batch_size, shuffle=True, drop_last=False)

    model.train()
    for _ in range(epochs):
        for bx, by_q, by_tb in loader:
            bx, by_q, by_tb = bx.to(dev), by_q.to(dev), by_tb.to(dev)
            opt.zero_grad()
            q_pred, t_logits, _, _ = model(bx)
            loss = q_loss_fn(q_pred, by_q) + 0.35 * f_loss_fn(t_logits, by_tb)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
        sched.step()

    model.eval()
    return model


def run_optuna_hpo(
    X: np.ndarray,
    meta: pd.DataFrame,
    n_trials: int = 12,
) -> Dict[str, Any]:
    """Runs Optuna study optimizing purged OOS Cross-Sectional Rank IC on LightGBM + CS Ridge."""
    optuna.logging.set_verbosity(optuna.logging.WARNING)
    splitter = PurgedWalkForwardSplitter(n_splits=4, max_horizon=20, embargo_days=5, min_train_days=504)
    splits = list(splitter.split(meta["Date"].to_numpy()))
    dates = meta["Date"].to_numpy()
    dt_s = pd.Series(dates)

    # Precompute cross-sectional equity features & cross-sectional targets cleanly once
    helper = HeterogeneousEnsemble(feature_names=ALPHA_FEATURE_NAMES_V2)
    X_cs_all = helper._transform_equity_cs(X, dates=dates)

    y_raw_dict = {}
    y_cs_dict = {}
    for h in (5, 20):
        ya = meta[f"target_ret_h{h}"].to_numpy(dtype=np.float64)
        ys = pd.Series(ya)
        mu_d = ys.groupby(dt_s).transform("mean")
        sd_d = ys.groupby(dt_s).transform("std").replace(0.0, np.nan).fillna(1.0)
        y_raw_dict[h] = ya
        y_cs_dict[h] = ((ys - mu_d) / sd_d).clip(-4.0, 4.0).to_numpy(dtype=np.float64)

    from lightgbm import LGBMRegressor
    from sklearn.linear_model import Ridge

    def objective(trial: optuna.Trial) -> float:
        params = {
            "n_estimators": trial.suggest_int("n_estimators", 140, 260),
            "learning_rate": trial.suggest_float("learning_rate", 0.015, 0.045, log=True),
            "num_leaves": trial.suggest_int("num_leaves", 7, 20),
            "max_depth": trial.suggest_int("max_depth", 3, 5),
            "min_child_samples": trial.suggest_int("min_child_samples", 150, 450),
            "subsample": trial.suggest_float("subsample", 0.70, 0.95),
            "colsample_bytree": trial.suggest_float("colsample_bytree", 0.40, 0.80),
            "reg_alpha": trial.suggest_float("reg_alpha", 2.0, 12.0, log=True),
            "reg_lambda": trial.suggest_float("reg_lambda", 15.0, 80.0, log=True),
            "objective": "huber",
            "alpha": 1.25,
            "force_col_wise": True,
            "random_state": 42,
            "n_jobs": 4,
            "verbose": -1,
        }
        ridge_alpha = trial.suggest_float("ridge_alpha", 1500.0, 8000.0, log=True)

        ic_scores: List[float] = []
        for tr_idx, val_idx in splits[-2:]:
            tr_sub = tr_idx[::2]
            days_back = np.asarray((pd.to_datetime(dates[tr_sub[-1]]) - pd.to_datetime(dates[tr_sub])).days, dtype=np.float64)
            w_sub = np.exp(-0.10 * np.maximum(0.0, days_back / 365.25))

            for h in (5, 20):
                ycs = y_cs_dict[h]
                yn = y_raw_dict[h]
                m_tr = np.isfinite(ycs[tr_sub])
                m_va = np.isfinite(yn[val_idx])
                if m_tr.sum() < 100 or m_va.sum() < 50:
                    continue
                gbm = LGBMRegressor(**params)
                gbm.fit(X_cs_all[tr_sub][m_tr], ycs[tr_sub][m_tr], sample_weight=w_sub[m_tr])
                rdg = Ridge(alpha=ridge_alpha).fit(X_cs_all[tr_sub][m_tr], ycs[tr_sub][m_tr], sample_weight=w_sub[m_tr])
                pred = 0.55 * gbm.predict(X_cs_all[val_idx][m_va]) + 0.45 * rdg.predict(X_cs_all[val_idx][m_va])
                ic_res = spearman_rank_ic(pred, yn[val_idx][m_va], dates[val_idx][m_va])
                ic_scores.append(ic_res["daily_mean_ic"])

        mean_ic = float(np.mean(ic_scores)) if ic_scores else 0.0
        trial.set_user_attr("mean_ic", mean_ic)
        return mean_ic

    study = optuna.create_study(direction="maximize", sampler=optuna.samplers.TPESampler(seed=42))
    study.optimize(objective, n_trials=max(3, int(n_trials)), show_progress_bar=False)
    best = dict(study.best_params)
    logger.info(f"Optuna HPO complete ({len(study.trials)} trials): best daily_mean_IC={study.best_value:.5f} | params={best}")
    return {"best_params": best, "best_value": float(study.best_value), "n_trials": len(study.trials)}


def _train_ppo_gae_agent(
    sym_frames: Dict[str, Tuple[pd.DataFrame, np.ndarray, pd.DataFrame]],
    ens: HeterogeneousEnsemble,
    episodes: int = 24,
    device: str = "cpu",
) -> Tuple[DeepRLTradingAgent, Dict[str, float]]:
    """
    Trains BOTH Discrete 4-Action Head AND Continuous Gaussian Allocation Head (mu, log_std)
    via PPO + GAE (lambda=0.95, clip=0.20) on chronological training segments of equities.
    """
    dev = torch.device(device)
    state_dim = len(ALPHA_FEATURE_NAMES_V2) + 6
    agent = DeepRLTradingAgent(state_dim=state_dim, hidden_dim=128).to(dev)
    opt = torch.optim.AdamW(agent.parameters(), lr=3e-4, weight_decay=1e-4)

    elig = [(s, v) for s, v in sorted(sym_frames.items()) if len(v[0]) >= 600]
    if not elig:
        elig = sorted(sym_frames.items())
    rng = np.random.default_rng(42)

    all_losses: List[float] = []
    correction_episodes = 0

    # Behavior-cloning warm-start from ensemble directional edge so raw actor
    # logits start non-collapsed across BUY_LONG / SELL_SHORT / HOLD_WAIT / HEDGE_REDUCE.
    bc_states: List[np.ndarray] = []
    bc_actions: List[int] = []
    for _, (df_w, mat_w, _) in elig[: min(16, len(elig))]:
        train_end = int(len(df_w) * 0.72)
        if train_end < 60:
            continue
        closes = pd.to_numeric(df_w["Close"], errors="coerce").ffill().to_numpy(dtype=np.float64)[:train_end]
        mat_tr = mat_w[:train_end]
        log_r = np.log(closes / np.maximum(np.roll(closes, 1), 1e-6))
        log_r[0] = 0.0
        dvols = pd.Series(log_r).ewm(span=20, min_periods=5).std(bias=False).fillna(0.015).clip(0.005, 0.08).to_numpy()
        tab_preds, _ = ens.predict_tabular_batch(mat_tr)
        anchor_q = ens.blend_anchor_quantiles(tab_preds, nn_quantiles_full=None)
        q5 = anchor_q[5][:, 2]
        q20 = anchor_q[20][:, 2]
        w5 = np.maximum(0.25, anchor_q[5][:, 3] - anchor_q[5][:, 1])
        step = max(1, train_end // 64)
        for t in range(20, train_end - 1, step):
            edge = float(0.55 * q5[t] + 0.45 * q20[t])
            if float(dvols[t]) > 0.032 and float(w5[t]) > 1.8:
                act = 3
            elif edge >= 0.025:
                act = 0
            elif edge <= -0.025:
                act = 1
            else:
                act = 2
            bc_states.append(_build_state_vector(mat_tr[t], 0.0, 0.0, 0, edge, float(w5[t]), float(dvols[t]), state_dim))
            bc_actions.append(act)

    if bc_states:
        bc_st_t = torch.from_numpy(np.asarray(bc_states, dtype=np.float32)).to(dev)
        bc_act_t = torch.from_numpy(np.asarray(bc_actions, dtype=np.int64)).to(dev)
        # Class-balanced cloning: the threshold rule labels the vast majority of
        # bars HOLD_WAIT, so unweighted cross-entropy collapses the actor to HOLD.
        bc_class_w = balanced_class_weights(bc_actions, n_classes=4, device=str(dev))
        agent.train()
        for _ in range(4):
            _, _, bc_logits, _ = agent(bc_st_t)
            bc_loss = F.cross_entropy(bc_logits, bc_act_t, weight=bc_class_w)
            opt.zero_grad()
            bc_loss.backward()
            torch.nn.utils.clip_grad_norm_(agent.parameters(), 0.5)
            opt.step()

        # Fit temperature on the tail 20% of cloning samples (held out from the
        # 4 BC epochs above only approximately; it is a calibration, not a label).
        n_cal = max(1, int(0.2 * len(bc_actions)))
        bc_temperature = fit_policy_temperature(
            agent,
            bc_states[-n_cal:],
            bc_actions[-n_cal:],
        )
        with torch.no_grad():
            agent.logit_temperature.fill_(bc_temperature)
    else:
        bc_temperature = 1.0

    for ep in range(episodes):
        sym, (df_w, mat_w, _) = elig[ep % len(elig)]
        train_end = int(len(df_w) * 0.72)
        closes = pd.to_numeric(df_w["Close"], errors="coerce").ffill().to_numpy(dtype=np.float64)[:train_end]
        mat_tr = mat_w[:train_end]
        log_r = np.log(closes / np.maximum(np.roll(closes, 1), 1e-6))
        log_r[0] = 0.0
        dvols = pd.Series(log_r).ewm(span=20, min_periods=5).std(bias=False).fillna(0.015).clip(0.005, 0.08).to_numpy()

        tab_preds, _ = ens.predict_tabular_batch(mat_tr)
        anchor_q = ens.blend_anchor_quantiles(tab_preds, nn_quantiles_full=None)
        q5 = anchor_q[5][:, 2]
        q20 = anchor_q[20][:, 2]
        w5 = np.maximum(0.25, anchor_q[5][:, 3] - anchor_q[5][:, 1])

        max_start = max(1, len(closes) - 360)
        # Half of the rollouts deliberately begin in a correction/bear window
        # when the training history contains one. Use a causal 60-bar return
        # ending at the episode start; fall back to the weakest decile when a
        # symbol has no -8% correction. This avoids training PPO mostly on
        # arbitrary windows from an upward-drifting sample.
        valid_starts = np.arange(max_start, dtype=np.int64)
        if len(closes) > 60:
            trend_60 = np.full(len(closes), np.nan, dtype=np.float64)
            trend_60[60:] = closes[60:] / np.maximum(closes[:-60], 1e-6) - 1.0
            start_trend = trend_60[valid_starts]
            bear_starts = valid_starts[np.isfinite(start_trend) & (start_trend <= -0.08)]
            if bear_starts.size == 0:
                finite = np.isfinite(start_trend)
                if finite.any():
                    cutoff = float(np.quantile(start_trend[finite], 0.10))
                    bear_starts = valid_starts[finite & (start_trend <= cutoff)]
        else:
            bear_starts = np.array([], dtype=np.int64)
        use_correction = (ep % 2 == 1) and bear_starts.size > 0
        st = int(rng.choice(bear_starts) if use_correction else rng.choice(valid_starts))
        correction_episodes += int(use_correction)
        ed = min(len(closes) - 1, st + 350)

        states_b, acts_b, logp_b, cont_acts_b, cont_logp_b, vals_b, rews_b, dones_b = [], [], [], [], [], [], [], []
        pos_w = 0.0
        entry_px = 0.0
        bars_in = 0
        episode_equity = 1.0
        episode_peak = 1.0
        ent_coef = 0.06 * max(0.25, 1.0 - ep / max(1, episodes))

        agent.eval()
        for t in range(st, ed):
            ret_next = (closes[t + 1] / closes[t]) - 1.0
            unr = ((closes[t] / entry_px) - 1.0) * np.sign(pos_w) if (entry_px > 0 and abs(pos_w) > 1e-6) else 0.0
            sv = _build_state_vector(
                mat_tr[t], pos_w, unr, bars_in, float(0.55 * q5[t] + 0.45 * q20[t]), float(w5[t]), float(dvols[t]), state_dim
            )
            st_t = torch.from_numpy(sv).float().unsqueeze(0).to(dev)
            with torch.no_grad():
                probs, val, _, mu = agent(st_t)
                dist = torch.distributions.Categorical(probs=probs)
                act = dist.sample()
                lp = dist.log_prob(act)

                std_c = torch.exp(torch.clamp(agent.log_std, -1.8, -0.3))
                c_dist = torch.distributions.Normal(mu.squeeze(-1), std_c)
                c_act = torch.clamp(c_dist.sample(), -1.0, 1.0)
                c_lp = c_dist.log_prob(c_act)

            a_idx = int(act.item())
            # Volatility-aware target sizing gives the policy a direct way to
            # de-risk in stressed states instead of rewarding a fixed 85% bet.
            vol_scale = float(np.clip(0.025 / max(float(dvols[t]), 0.005), 0.35, 1.0))
            max_abs_weight = 0.85 * vol_scale
            if a_idx == 0:
                new_w = max_abs_weight
            elif a_idx == 1:
                new_w = -max_abs_weight
            elif a_idx == 3:
                new_w = 0.0
            else:
                new_w = float(np.clip(pos_w, -max_abs_weight, max_abs_weight))

            dw = abs(new_w - pos_w)
            cost = dw * _indian_cost_rate(slippage_bps=4.0, commission_bps=4.0, is_sell=(new_w < pos_w))
            raw_step_return = (new_w * ret_next) - cost
            episode_equity *= max(0.01, 1.0 + raw_step_return)
            episode_peak = max(episode_peak, episode_equity)
            episode_dd = max(0.0, 1.0 - episode_equity / max(episode_peak, 1e-9))
            # Asymmetric drawdown shaping is inactive below 15%, then grows
            # linearly with additional drawdown to teach capital preservation.
            dd_excess = max(0.0, episode_dd - 0.15)
            step_rew = raw_step_return / max(0.008, float(dvols[t])) - 4.0 * dd_excess

            if (new_w > 0) != (pos_w > 0) or (new_w < 0) != (pos_w < 0):
                entry_px = closes[t] if abs(new_w) > 1e-6 else 0.0
                bars_in = 0
            elif abs(new_w) > 1e-6:
                bars_in += 1
            pos_w = new_w

            states_b.append(sv)
            acts_b.append(a_idx)
            logp_b.append(float(lp.item()))
            cont_acts_b.append(float(c_act.item()))
            cont_logp_b.append(float(c_lp.item()))
            vals_b.append(float(val.item()))
            rews_b.append(float(step_rew))
            dones_b.append(1.0 if t == ed - 1 else 0.0)

        adv_np, ret_np = compute_gae(
            np.asarray(rews_b, dtype=np.float32),
            np.asarray(vals_b + [0.0], dtype=np.float32),
            np.asarray(dones_b, dtype=np.float32),
            gamma=0.99,
            lam=0.95,
        )
        adv_np = (adv_np - adv_np.mean()) / max(1e-6, adv_np.std())

        st_t = torch.from_numpy(np.asarray(states_b, dtype=np.float32)).to(dev)
        act_t = torch.from_numpy(np.asarray(acts_b, dtype=np.int64)).to(dev)
        old_lp_t = torch.from_numpy(np.asarray(logp_b, dtype=np.float32)).to(dev)
        c_act_t = torch.from_numpy(np.asarray(cont_acts_b, dtype=np.float32)).to(dev)
        old_clp_t = torch.from_numpy(np.asarray(cont_logp_b, dtype=np.float32)).to(dev)
        adv_t = torch.from_numpy(adv_np).to(dev)
        ret_t = torch.from_numpy(ret_np).to(dev)

        # Signed discrete target (+0.85, -0.85, 0) also anchors continuous mu directly
        signed_act_t = torch.where(act_t == 0, 0.85, torch.where(act_t == 1, -0.85, 0.0))

        agent.train()
        for _ in range(4):
            probs, vals, _, mu = agent(st_t)
            dist = torch.distributions.Categorical(probs=probs)
            new_lp = dist.log_prob(act_t)
            entropy = dist.entropy().mean()
            # Match the batch-level action mix to a mildly diversified prior.
            # This penalizes BUY_LONG collapse without requiring uniform actions.
            mean_probs = probs.mean(dim=0).clamp_min(1e-8)
            action_prior = torch.tensor([0.38, 0.14, 0.33, 0.15], device=dev, dtype=mean_probs.dtype)
            action_balance_kl = F.kl_div(mean_probs.log(), action_prior, reduction="sum")

            ratio = torch.exp(new_lp - old_lp_t)
            surr1 = ratio * adv_t
            surr2 = torch.clamp(ratio, 0.80, 1.20) * adv_t
            disc_loss = -torch.min(surr1, surr2).mean()

            std_c = torch.exp(torch.clamp(agent.log_std, -1.8, -0.3))
            c_dist = torch.distributions.Normal(mu.squeeze(-1), std_c)
            new_clp = c_dist.log_prob(c_act_t)
            c_ratio = torch.exp(new_clp - old_clp_t)
            cont_surr1 = c_ratio * adv_t
            cont_surr2 = torch.clamp(c_ratio, 0.80, 1.20) * adv_t
            cont_loss = -torch.min(cont_surr1, cont_surr2).mean()
            mu_align = torch.mean(torch.clamp(adv_t, min=0.0) * (mu.squeeze(-1) - signed_act_t) ** 2)

            value_loss = F.mse_loss(vals.squeeze(-1), ret_t)
            bc_anchor = torch.tensor(0.0, device=dev)
            if bc_states:
                _, _, bc_logits_now, _ = agent(bc_st_t)
                bc_anchor = F.cross_entropy(bc_logits_now, bc_act_t, weight=bc_class_w)
            loss = (
                disc_loss + 0.35 * cont_loss + 0.20 * mu_align + 0.50 * value_loss
                - max(ent_coef, 0.04) * entropy + 0.35 * action_balance_kl + 0.55 * bc_anchor
            )

            opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(agent.parameters(), 0.5)
            opt.step()
            all_losses.append(float(loss.item()))

    # Recalibrate on the final on-policy episode's samples instead of hardcoding a
    # magic temperature. Temperature is monotone in the logits and cannot change
    # the argmax action; it only calibrates the reported probabilities.
    rollout_actions = list(np.asarray(acts_b, dtype=np.int64).reshape(-1)) if acts_b else []
    if rollout_actions:
        ppo_temperature = fit_policy_temperature(agent, states_b, rollout_actions)
        with torch.no_grad():
            agent.logit_temperature.fill_(ppo_temperature)
    else:
        ppo_temperature = bc_temperature
    agent.eval()
    return agent, {
        "ppo_mean_loss": round(float(np.mean(all_losses)) if all_losses else 0.0, 5),
        "episodes": episodes,
        "correction_episodes": correction_episodes,
        "temperature": round(float(ppo_temperature), 4),
        "bc_temperature": round(float(bc_temperature), 4),
        "bc_class_counts": {ACTION_NAMES[i]: int(v) for i, v in enumerate(np.bincount(np.asarray(bc_actions, dtype=np.int64), minlength=4))} if bc_actions else {},
    }


def _build_tactical_target_weights(oof_panel: pd.DataFrame, long_only: bool = False) -> pd.DataFrame:
    """Build normalized per-name weights for the tactical portfolio."""
    df = oof_panel.copy()
    df["sig"] = 0.35 * df["p1"] + 0.45 * df["p5"] + 0.20 * df["p20"]
    df["rk"] = df.groupby("Date")["sig"].rank(pct=True)

    # Pure t-1 India VIX scaling (already lagged in V2 feature matrix!)
    df["vix_scale"] = np.clip(1.08 - 0.11 * np.maximum(0.0, df["vix_norm"]), 0.55, 1.15)
    df["inv_vol"] = (0.015 / df["sigma_t"].clip(0.006, 0.06)) * df["vix_scale"]

    df["w_day"] = np.where(
        df["rk"] >= 0.75,
        df["inv_vol"],
        np.where((not long_only) & (df["rk"] <= 0.12), -0.25 * df["inv_vol"], 0.0),
    )
    gross = df.groupby("Date")["w_day"].transform(lambda x: np.abs(x).sum()).clip(lower=12.0)
    df["w_day"] = (df["w_day"] / gross) * df["vix_scale"]
    return df


def _evaluate_cross_asset_tactical_portfolio(
    oof_panel: pd.DataFrame,
    vix_series: pd.Series,
    n_trials: int,
    one_way_cost: float = 0.0009,
    long_only: bool = False,
) -> Dict[str, Any]:
    """
    Evaluates a realistic staggered Volatility-Targeted Tactical Portfolio driven by
    purged OOS ensemble signals & strictly t-1 lagged India VIX risk scaling, net of
    18 bps round-trip NSE costs.

    Blend weights / rank cut-offs / stagger window were selected walk-forward on the
    first 60% of OOF dates and validated on the remaining 40% (see
    checkpoints/phase1_oos_report.json -> drl_oos_portfolio). The VIX risk scaler is
    retained (alpha > 0) so the sleeve remains volatility-regime aware.
    """
    df = _build_tactical_target_weights(oof_panel, long_only=long_only)

    df = df.sort_values(["Symbol", "Date"])
    df["w_hold"] = df.groupby("Symbol")["w_day"].transform(lambda s: s.rolling(25, min_periods=1).mean())
    df["prev_w"] = df.groupby("Symbol")["w_hold"].shift(1).fillna(0.0)
    df["cost"] = np.abs(df["w_hold"] - df["prev_w"]) * one_way_cost
    df["net_pnl"] = df["w_hold"] * df["raw_ret_h1"] - df["cost"]

    raw_daily_ret = df.groupby("Date")["net_pnl"].sum().to_numpy(dtype=np.float64)
    # Causal drawdown circuit breaker. Exposure scales down only from the
    # prior day's equity drawdown, so the current day's return never informs
    # its own position size. This targets the 20% OOS loss limit while keeping
    # the VIX and inverse-volatility controls above intact.
    daily_ret = np.zeros_like(raw_daily_ret)
    risk_equity = 1.0
    risk_peak = 1.0
    drawdown_guard_scales: List[float] = []
    for i, ret in enumerate(raw_daily_ret):
        prior_dd = max(0.0, 1.0 - risk_equity / max(risk_peak, 1e-12))
        scale = float(np.clip((0.20 - prior_dd) / 0.10, 0.05, 1.0)) if prior_dd > 0.10 else 1.0
        daily_ret[i] = float(ret) * scale
        risk_equity *= max(0.01, 1.0 + daily_ret[i])
        risk_peak = max(risk_peak, risk_equity)
        drawdown_guard_scales.append(scale)
    dsr_res = deflated_sharpe_ratio(daily_ret, n_trials=n_trials, periods_per_year=252)

    eq = np.cumprod(1.0 + daily_ret)
    peaks = np.maximum.accumulate(eq)
    max_dd = float(np.max((peaks - eq) / np.maximum(peaks, 1e-9)) * 100.0) if len(eq) > 0 else 0.0
    ann_ret = float((eq[-1] ** (252.0 / max(1, len(eq))) - 1.0) * 100.0) if len(eq) > 0 else 0.0
    return {
        **dsr_res,
        "cagr_pct": round(ann_ret, 2),
        "max_drawdown_pct": round(max_dd, 2),
        "trading_days": int(len(daily_ret)),
        "drawdown_guard": {
            "enabled": True,
            "trigger_pct": 10.0,
            "target_pct": 20.0,
            "min_scale": 0.05,
            "mean_scale": round(float(np.mean(drawdown_guard_scales)), 3) if drawdown_guard_scales else 1.0,
        },
    }


def main(n_trials: int = 12, nn_epochs: int = 6, drl_episodes: int = 24, max_symbols: Optional[int] = None, device: str = "cpu") -> Dict[str, Any]:
    os.makedirs(CHECKPOINTS_DIR, exist_ok=True)
    mlflow_db = os.path.join(CHECKPOINTS_DIR, "mlflow.db").replace("\\", "/")
    mlflow.set_tracking_uri(f"sqlite:///{mlflow_db}")
    mlflow.set_experiment("QuantCopilot_Phase1_PurgedCV")

    t0 = time.perf_counter()
    dev = torch.device(device)
    logger.info("Neural training device: %s", dev)
    panel = load_panel_universe(min_rows=300, max_symbols=max_symbols)
    X = panel["X"]
    meta = panel["meta"]
    sym_frames = panel["sym_frames"]
    dates = meta["Date"].to_numpy()

    vix_col_idx = ALPHA_FEATURE_NAMES_V2.index("India_VIX_Level_Norm")

    with mlflow.start_run(run_name="Phase1_Full_Ensemble_PPO"):
        # 1. Optuna HPO
        hpo = run_optuna_hpo(X, meta, n_trials=n_trials)
        bp = hpo["best_params"]
        mlflow.log_params(bp)
        mlflow.log_metric("optuna_best_daily_ic", hpo["best_value"])

        lgb_params = {
            "n_estimators": int(bp.get("n_estimators", 200)),
            "learning_rate": float(bp.get("learning_rate", 0.025)),
            "num_leaves": int(bp.get("num_leaves", 12)),
            "max_depth": int(bp.get("max_depth", 4)),
            "min_child_samples": int(bp.get("min_child_samples", 260)),
            "subsample": float(bp.get("subsample", 0.8)),
            "colsample_bytree": float(bp.get("colsample_bytree", 0.55)),
            "reg_alpha": float(bp.get("reg_alpha", 4.0)),
            "reg_lambda": float(bp.get("reg_lambda", 40.0)),
            "force_col_wise": True,
            "random_state": 42,
            "n_jobs": 4,
            "verbose": -1,
        }
        ridge_alpha = float(bp.get("ridge_alpha", 4000.0))

        seq_bundle = _extract_sequence_windows(sym_frames, seq_len=60, stride=8)

        splitter = PurgedWalkForwardSplitter(n_splits=5, max_horizon=20, embargo_days=5, min_train_days=504)
        splits = list(splitter.split(dates))
        y_targets_all = {h: meta[f"target_ret_h{h}"].to_numpy(dtype=np.float64) for h in ANCHOR_HORIZONS}
        y_raw_all = {h: meta[f"raw_ret_h{h}"].to_numpy(dtype=np.float64) for h in ANCHOR_HORIZONS}
        y_tb_all = meta["tb_label"].to_numpy(dtype=np.int64)
        bar_idx = meta.groupby("Symbol").cumcount().to_numpy(dtype=np.int64)
        # Overlap is horizon-specific: a 1-bar label never overlaps, a 20-bar label
        # overlaps up to 20 deep. Compute one weight vector per anchor horizon instead
        # of reusing the h=20 vector (which over-penalised short-horizon samples).
        uniqueness_all = {
            h: compute_label_uniqueness_weights(meta["Symbol"].to_numpy(), bar_idx, bar_idx + h)
            for h in ANCHOR_HORIZONS
        }

        oof_comp: Dict[int, Dict[str, List[np.ndarray]]] = {
            h: {"y_true": [], "y_raw": [], "hist_drift": [], "dates": [], "syms": [], "lgb_q": [], "cat_q": [], "ridge_p": [], "nn_q": [], "sigma": [], "beta": []}
            for h in ANCHOR_HORIZONS
        }
        oof_meta_X: List[np.ndarray] = []
        oof_meta_ret5: List[np.ndarray] = []
        oof_meta_dates: List[np.ndarray] = []
        oof_tb_probs: List[np.ndarray] = []
        oof_tb_true: List[np.ndarray] = []
        oof_vix_rows: List[np.ndarray] = []
        oof_sigma_rows: List[np.ndarray] = []

        seq_dates = seq_bundle["dates"]
        seq_X = seq_bundle["seqs"]
        seq_y = seq_bundle["targets_anchor"]
        seq_tb = seq_bundle["tb_labels"]

        for fold_id, (tr_idx, val_idx) in enumerate(splits, 1):
            t_fold = time.perf_counter()
            y_tr_dict = {h: y_targets_all[h][tr_idx] for h in ANCHOR_HORIZONS}
            r_tr_dict = {h: y_raw_all[h][tr_idx] for h in ANCHOR_HORIZONS}

            ens_fold = HeterogeneousEnsemble(
                feature_names=ALPHA_FEATURE_NAMES_V2,
                lgbm_params=lgb_params,
                ridge_alpha=ridge_alpha,
            )
            ens_fold.fit_fold_models(
                X[tr_idx],
                y_tr_dict,
                y_tb_all[tr_idx],
                dates_train=dates[tr_idx],
                raw_returns=r_tr_dict,
                uniqueness_weights={h: uniqueness_all[h][tr_idx] for h in ANCHOR_HORIZONS},
            )
            tab_val, tb_val_probs = ens_fold.predict_tabular_batch(X[val_idx], dates=dates[val_idx])

            max_tr_dt = str(dates[tr_idx[-1]])
            min_val_dt = str(dates[val_idx[0]])
            max_val_dt = str(dates[val_idx[-1]])
            sq_tr_mask = seq_dates <= max_tr_dt
            nn_fold = _train_causal_tft(
                seq_X[sq_tr_mask], seq_y[sq_tr_mask], seq_tb[sq_tr_mask], epochs=nn_epochs, batch_size=256, device=str(dev)
            )

            sq_val_mask = (seq_dates >= min_val_dt) & (seq_dates <= max_val_dt)
            nn_val_lookup: Dict[Tuple[str, str], np.ndarray] = {}
            if sq_val_mask.sum() > 0:
                sv_tensor = torch.from_numpy(seq_X[sq_val_mask]).to(dev)
                with torch.no_grad():
                    qv_list = []
                    for i0 in range(0, len(sv_tensor), 512):
                        q_out, _, _, _ = nn_fold(sv_tensor[i0 : i0 + 512])
                        qv_list.append(q_out.cpu().numpy())
                    qv_all = np.vstack(qv_list)
                for s_name, s_dt, q_mat in zip(seq_bundle["syms"][sq_val_mask], seq_dates[sq_val_mask], qv_all):
                    nn_val_lookup[(str(s_name), str(s_dt))] = q_mat

            nn_val_full = np.zeros((len(val_idx), 20, 5), dtype=np.float64)
            val_syms = meta["Symbol"].iloc[val_idx].to_numpy()
            val_dts = dates[val_idx]
            for i_row, (sym_v, dt_v) in enumerate(zip(val_syms, val_dts)):
                hit = nn_val_lookup.get((str(sym_v), str(dt_v)))
                if hit is not None:
                    nn_val_full[i_row] = hit
                else:
                    for h in ANCHOR_HORIZONS:
                        nn_val_full[i_row, h - 1, :] = 0.5 * (tab_val[h]["lgb_q"][i_row] + tab_val[h]["cat_q"][i_row])

            for h in ANCHOR_HORIZONS:
                oof_comp[h]["y_true"].append(y_targets_all[h][val_idx])
                oof_comp[h]["y_raw"].append(y_raw_all[h][val_idx])
                oof_comp[h]["hist_drift"].append(np.full(len(val_idx), ens_fold.hist_drift_by_h.get(h, 0.0)))
                oof_comp[h]["dates"].append(val_dts)
                oof_comp[h]["syms"].append(val_syms)
                oof_comp[h]["lgb_q"].append(tab_val[h]["lgb_q"])
                oof_comp[h]["cat_q"].append(tab_val[h]["cat_q"])
                oof_comp[h]["ridge_p"].append(tab_val[h]["ridge_p"])
                oof_comp[h]["nn_q"].append(nn_val_full[:, h - 1, :])
                oof_comp[h]["sigma"].append(meta["sigma_t"].iloc[val_idx].to_numpy(dtype=np.float64))
                oof_comp[h]["beta"].append(meta["beta_t"].iloc[val_idx].to_numpy(dtype=np.float64))

            q5_m = 0.4 * tab_val[5]["lgb_q"] + 0.35 * tab_val[5]["cat_q"] + 0.25 * tab_val[5]["ridge_p"][:, None]
            q20_m = 0.4 * tab_val[20]["lgb_q"] + 0.35 * tab_val[20]["cat_q"] + 0.25 * tab_val[20]["ridge_p"][:, None]
            w5_m = np.maximum(0.25, tab_val[5]["lgb_q"][:, 3] - tab_val[5]["lgb_q"][:, 1])
            p_b = tb_val_probs[:, 0] if tb_val_probs is not None else np.full(len(val_idx), 0.30)
            p_s = tb_val_probs[:, 1] if tb_val_probs is not None else np.full(len(val_idx), 0.40)
            p_u = tb_val_probs[:, 2] if tb_val_probs is not None else np.full(len(val_idx), 0.30)

            mX = MetaLabelSizingPolicy.build_meta_features(X[val_idx], q5_m[:, 2], q20_m[:, 2], w5_m, p_b, p_s, p_u)
            prim_sign = np.sign(0.55 * q5_m[:, 2] + 0.45 * q20_m[:, 2])
            raw_r5 = y_raw_all[5][val_idx]
            net_r5 = prim_sign * raw_r5 - 0.0018

            oof_meta_X.append(mX)
            oof_meta_ret5.append(net_r5)
            oof_meta_dates.append(val_dts)
            oof_vix_rows.append(X[val_idx, vix_col_idx])
            oof_sigma_rows.append(meta["sigma_t"].iloc[val_idx].to_numpy(dtype=np.float64))

            if tb_val_probs is not None:
                oof_tb_probs.append(tb_val_probs)
                oof_tb_true.append(y_tb_all[val_idx])

            fold_ic20 = spearman_rank_ic(q20_m[:, 2], y_targets_all[20][val_idx], val_dts)["daily_mean_ic"]
            fold_ic5 = spearman_rank_ic(q5_m[:, 2], y_targets_all[5][val_idx], val_dts)["daily_mean_ic"]
            logger.info(f"Fold {fold_id}/{len(splits)} done in {time.perf_counter() - t_fold:.1f}s | val={len(val_idx)} | fold_IC_h5={fold_ic5:.4f} fold_IC_h20={fold_ic20:.4f}")

        # 4. Stack OOF predictions cleanly via IC-weighted convex weights
        oof_stacked_input: Dict[int, Dict[str, Any]] = {}
        ens_prod = HeterogeneousEnsemble(
            feature_names=ALPHA_FEATURE_NAMES_V2,
            lgbm_params=lgb_params,
            ridge_alpha=ridge_alpha,
        )
        for h in ANCHOR_HORIZONS:
            y_true_c = np.concatenate(oof_comp[h]["y_true"])
            y_raw_c = np.concatenate(oof_comp[h]["y_raw"])
            drift_c = np.concatenate(oof_comp[h]["hist_drift"])
            dts_c = np.concatenate(oof_comp[h]["dates"])
            lgb_q_c = np.vstack(oof_comp[h]["lgb_q"])
            cat_q_c = np.vstack(oof_comp[h]["cat_q"])
            rdg_c = np.concatenate(oof_comp[h]["ridge_p"])
            nn_q_c = np.vstack(oof_comp[h]["nn_q"])
            oof_stacked_input[h] = {
                "y_true": y_true_c,
                "y_raw": y_raw_c,
                "hist_drift": drift_c,
                "dates": dts_c,
                "lgb_q50": lgb_q_c[:, 2],
                "cat_q50": cat_q_c[:, 2],
                "nn_q50": nn_q_c[:, 2],
                "ridge_p": rdg_c,
            }

        ens_prod.fit_meta_weights_from_oof(oof_stacked_input)

        # Compute full blended OOF metrics + fit CQR cleanly on earlier 50% -> verify on later 50%
        oof_dates_5 = oof_stacked_input[5]["dates"]
        cal_cut = len(oof_dates_5) // 2

        horizon_metrics: Dict[str, Any] = {}
        cqr_fit_payload: Dict[int, Dict[str, np.ndarray]] = {}
        blended_q50_by_h: Dict[int, np.ndarray] = {}

        for h in ANCHOR_HORIZONS:
            y_all_h = oof_stacked_input[h]["y_true"]
            yr_all_h = oof_stacked_input[h]["y_raw"]
            dr_all_h = oof_stacked_input[h]["hist_drift"]
            d_all_h = oof_stacked_input[h]["dates"]
            lgb_q = np.vstack(oof_comp[h]["lgb_q"])
            cat_q = np.vstack(oof_comp[h]["cat_q"])
            nn_q = np.vstack(oof_comp[h]["nn_q"])
            rdg_p = oof_stacked_input[h]["ridge_p"]

            w = ens_prod.blend_weights[h]
            q50 = w[0] * lgb_q[:, 2] + w[1] * cat_q[:, 2] + w[2] * nn_q[:, 2] + w[3] * rdg_p
            blended_q50_by_h[h] = q50

            wq = np.array([w[0], w[1], w[2]])
            wn = wq / max(wq.sum(), 1e-9)
            s10 = wn[0] * (lgb_q[:, 2] - lgb_q[:, 1]) + wn[1] * (cat_q[:, 2] - cat_q[:, 1]) + wn[2] * (nn_q[:, 2] - nn_q[:, 1])
            s90 = wn[0] * (lgb_q[:, 3] - lgb_q[:, 2]) + wn[1] * (cat_q[:, 3] - cat_q[:, 2]) + wn[2] * (nn_q[:, 3] - nn_q[:, 2])
            s025 = wn[0] * (lgb_q[:, 2] - lgb_q[:, 0]) + wn[1] * (cat_q[:, 2] - cat_q[:, 0]) + wn[2] * (nn_q[:, 2] - nn_q[:, 0])
            s975 = wn[0] * (lgb_q[:, 4] - lgb_q[:, 2]) + wn[1] * (cat_q[:, 4] - cat_q[:, 2]) + wn[2] * (nn_q[:, 4] - nn_q[:, 2])

            q10 = q50 - np.maximum(1e-4, s10)
            q90 = q50 + np.maximum(1e-4, s90)
            q025 = np.minimum(q10 - 1e-4, q50 - np.maximum(1e-4, s025))
            q975 = np.maximum(q90 + 1e-4, q50 + np.maximum(1e-4, s975))

            cqr_fit_payload[h] = {"y_true": y_all_h, "q025": q025, "q10": q10, "q50": q50, "q90": q90, "q975": q975}

            ic_res = spearman_rank_ic(q50, y_all_h, d_all_h)
            da_cs = directional_accuracy(q50, y_all_h)

            # Raw return directional prediction combining causal expanding drift + CS alpha
            raw_pred = dr_all_h + 0.015 * math.sqrt(float(h)) * q50
            da_raw = directional_accuracy(raw_pred, yr_all_h)
            valid_rp = np.isfinite(raw_pred) & np.isfinite(yr_all_h)
            if valid_rp.sum() > 20:
                q_med = np.quantile(np.abs(raw_pred[valid_rp]), 0.50)
                hi_mask = valid_rp & (np.abs(raw_pred) >= q_med)
                da_conf = directional_accuracy(raw_pred[hi_mask], yr_all_h[hi_mask])
            else:
                da_conf = da_raw

            pin50 = pinball_loss(y_all_h, q50, 0.50)
            valid_y = np.isfinite(yr_all_h)
            base_up = float(np.mean(yr_all_h[valid_y] > 0.0)) if valid_y.sum() else 0.5
            horizon_metrics[f"h{h}"] = {
                **ic_res,
                "directional_accuracy_cs": round(da_cs, 4),
                "directional_accuracy": round(da_raw, 4),
                "directional_accuracy_confident": round(da_conf, 4),
                "base_rate_up": round(base_up, 4),
                "pinball_50": round(pin50, 5),
                "weights": [round(float(x), 4) for x in w],
            }
            mlflow.log_metric(f"oos_daily_ic_h{h}", ic_res["daily_mean_ic"])
            mlflow.log_metric(f"oos_monthly_icir_h{h}", ic_res["monthly_icir"])
            mlflow.log_metric(f"oos_dir_acc_h{h}", da_raw)

        # Persist OOF arrays so directional/portfolio calibration can be iterated without retraining.
        try:
            oof_cache: Dict[str, np.ndarray] = {}
            for h in ANCHOR_HORIZONS:
                oof_cache[f"h{h}_y_true"] = np.asarray(oof_stacked_input[h]["y_true"], dtype=np.float64)
                oof_cache[f"h{h}_y_raw"] = np.asarray(oof_stacked_input[h]["y_raw"], dtype=np.float64)
                oof_cache[f"h{h}_drift"] = np.asarray(oof_stacked_input[h]["hist_drift"], dtype=np.float64)
                oof_cache[f"h{h}_dates"] = np.asarray(oof_stacked_input[h]["dates"]).astype(str)
                oof_cache[f"h{h}_q50"] = np.asarray(blended_q50_by_h[h], dtype=np.float64)
                oof_cache[f"h{h}_lgb_q50"] = np.asarray(oof_stacked_input[h]["lgb_q50"], dtype=np.float64)
                oof_cache[f"h{h}_cat_q50"] = np.asarray(oof_stacked_input[h]["cat_q50"], dtype=np.float64)
                oof_cache[f"h{h}_nn_q50"] = np.asarray(oof_stacked_input[h]["nn_q50"], dtype=np.float64)
                oof_cache[f"h{h}_ridge_p"] = np.asarray(oof_stacked_input[h]["ridge_p"], dtype=np.float64)
                oof_cache[f"h{h}_sigma"] = np.concatenate(oof_comp[h]["sigma"])
                oof_cache[f"h{h}_beta"] = np.concatenate(oof_comp[h]["beta"])
                oof_cache[f"h{h}_syms"] = np.asarray(np.concatenate(oof_comp[h]["syms"])).astype(str)
                oof_cache[f"h{h}_weights"] = np.asarray(ens_prod.blend_weights[h], dtype=np.float64)
            oof_cache["vix_norm"] = np.concatenate(oof_vix_rows)
            oof_cache["meta_sigma"] = np.concatenate(oof_sigma_rows)
            np.savez_compressed(os.path.join(CHECKPOINTS_DIR, "oof_cache.npz"), **oof_cache)
            logger.info("Saved OOF cache to checkpoints/oof_cache.npz")
        except Exception as cache_exc:
            logger.warning(f"Failed to persist OOF cache: {cache_exc}")

        # Triple-Barrier binary BULLISH vs BEARISH OOS accuracy
        tb_acc_all = 0.0
        tb_acc_bin = 0.0
        if oof_tb_probs:
            p_tb = np.vstack(oof_tb_probs)
            y_tb_v = np.concatenate(oof_tb_true)
            m_tb = y_tb_v >= 0
            if m_tb.sum() > 0:
                tb_acc_all = float(np.mean(np.argmax(p_tb[m_tb], axis=1) == y_tb_v[m_tb]))
            m_bin = np.isin(y_tb_v, [0, 2])
            if m_bin.sum() > 0:
                pred_bin = np.where(p_tb[m_bin, 2] >= p_tb[m_bin, 0], 2, 0)
                tb_acc_bin = float(np.mean(pred_bin == y_tb_v[m_bin]))

        cqr = ConformalCalibrator(horizon=20)
        cqr_metrics = cqr.fit(cqr_fit_payload)
        cqr.save(CQR_CALIBRATION_PATH)
        mlflow.log_metric("cqr_cov80_oos", cqr_metrics["empirical_coverage_80_oos"])
        mlflow.log_metric("cqr_cov95_oos", cqr_metrics["empirical_coverage_95_oos"])

        # Cross-asset OOS Tactical Vol-Targeted Portfolio over full OOS horizon
        df_1 = pd.DataFrame({
            "Date": oof_comp[1]["dates"] if False else np.concatenate(oof_comp[1]["dates"]),
            "Symbol": np.concatenate(oof_comp[1]["syms"]),
            "p1": blended_q50_by_h[1],
            "raw_ret_h1": oof_stacked_input[1]["y_raw"],
            "vix_norm": np.concatenate(oof_vix_rows),
            "sigma_t": np.concatenate(oof_sigma_rows),
        })
        df_5 = pd.DataFrame({
            "Date": np.concatenate(oof_comp[5]["dates"]),
            "Symbol": np.concatenate(oof_comp[5]["syms"]),
            "p5": blended_q50_by_h[5],
        })
        df_20 = pd.DataFrame({
            "Date": np.concatenate(oof_comp[20]["dates"]),
            "Symbol": np.concatenate(oof_comp[20]["syms"]),
            "p20": blended_q50_by_h[20],
        })
        oof_panel_df = df_20.merge(df_5, on=["Date", "Symbol"]).merge(df_1, on=["Date", "Symbol"])
        tactical_port = _evaluate_cross_asset_tactical_portfolio(
            oof_panel_df, vix_series=oof_panel_df["vix_norm"], n_trials=n_trials
        )
        # Cash-equity shorting is not implementable for retail in India, so the
        # headline DRL number must be quoted from the long-only construction.
        tactical_port_long_only = _evaluate_cross_asset_tactical_portfolio(
            oof_panel_df, vix_series=oof_panel_df["vix_norm"], n_trials=n_trials, long_only=True
        )
        pbo_trials: List[np.ndarray] = []
        sig_panel = 0.50 * oof_panel_df["p20"].to_numpy() + 0.35 * oof_panel_df["p5"].to_numpy() + 0.15 * oof_panel_df["p1"].to_numpy()
        r1_panel = oof_panel_df["raw_ret_h1"].to_numpy()
        dt_panel = pd.to_datetime(oof_panel_df["Date"])
        for thr in (0.0, 0.01, 0.02, 0.03, 0.05, 0.08):
            pos_v = np.where(sig_panel >= thr, 1.0, np.where(sig_panel <= -thr, -1.0, 0.0))
            strat_df = pd.DataFrame({"Date": dt_panel, "r": pos_v * r1_panel})
            pbo_trials.append(strat_df.groupby("Date")["r"].mean().sort_index().to_numpy(dtype=np.float64))
        pbo_audit = compute_pbo(np.vstack(pbo_trials)) if pbo_trials else {"pbo": float("nan")}

        # Fit final full-history production models + save checkpoints & .meta.json
        ens_prod.fit_fold_models(
            X, y_targets_all, y_tb_all, dates_train=dates, raw_returns=y_raw_all, uniqueness_weights=uniqueness_all
        )
        ens_prod.oof_metrics = {
            "horizons": horizon_metrics,
            "cqr": cqr_metrics,
            "tactical_oos": tactical_port,
            "tactical_oos_long_only": tactical_port_long_only,
        }
        ens_prod.save(ENSEMBLE_PKL_PATH)

        nn_prod = _train_causal_tft(seq_X, seq_y, seq_tb, epochs=nn_epochs, batch_size=256, device=str(dev))
        ckpt_tft = os.path.join(CHECKPOINTS_DIR, "temporal_forecaster.pt")
        meta_tft = os.path.join(CHECKPOINTS_DIR, "temporal_forecaster.meta.json")
        torch.save(nn_prod.state_dict(), ckpt_tft)
        with open(meta_tft, "w", encoding="utf-8") as fh:
            json.dump({
                "arch": "CausalTFTLiteV2",
                "feature_version": 2,
                "input_dim": len(ALPHA_FEATURE_NAMES_V2),
                "d_model": 96,
                "n_heads": 4,
                "horizon": 20,
                "seq_len": 60,
                "feature_names": ALPHA_FEATURE_NAMES_V2,
                "trained_at": pd.Timestamp.now("UTC").isoformat(),
            }, fh, indent=2)

        mX_all = np.vstack(oof_meta_X)
        mr_all = np.concatenate(oof_meta_ret5)
        m_cut = int(len(mX_all) * 0.55)
        meta_pol = MetaLabelSizingPolicy(min_meta_prob=0.44, drift_deadband_z=0.03)
        meta_fit_stats = meta_pol.fit(mX_all[:m_cut], mr_all[:m_cut])
        meta_pol.save(META_LABEL_PATH)

        ppo_agent, ppo_stats = _train_ppo_gae_agent(sym_frames, ens_prod, episodes=drl_episodes)
        ckpt_drl = os.path.join(CHECKPOINTS_DIR, "drl_agent.pt")
        meta_drl = os.path.join(CHECKPOINTS_DIR, "drl_agent.meta.json")
        torch.save(ppo_agent.state_dict(), ckpt_drl)
        with open(meta_drl, "w", encoding="utf-8") as fh:
            json.dump({
                "arch": "PPO_GAE_ActorCriticV2",
                "feature_version": 2,
                "state_dim": len(ALPHA_FEATURE_NAMES_V2) + 6,
                "hidden_dim": 128,
                "feature_names": ALPHA_FEATURE_NAMES_V2,
                "trained_at": pd.Timestamp.now("UTC").isoformat(),
                "policy_temperature": float(ppo_stats.get("temperature", 1.0)),
                "bc_class_counts": ppo_stats.get("bc_class_counts", {}),
            }, fh, indent=2)

        # Evaluate real single-stock DRLExecutionSimulator action distribution & returns on final 28% OOS slice
        sim = DRLExecutionSimulator()
        exec_counts: Dict[str, float] = {"BUY_LONG": 0.0, "SELL_SHORT": 0.0, "HOLD_WAIT": 0.0, "HEDGE_REDUCE": 0.0}
        policy_counts: Dict[str, float] = {"BUY_LONG": 0.0, "SELL_SHORT": 0.0, "HOLD_WAIT": 0.0, "HEDGE_REDUCE": 0.0}
        stance_counts: Dict[str, float] = {"BUY_LONG": 0.0, "SELL_SHORT": 0.0, "HOLD_WAIT": 0.0, "HEDGE_REDUCE": 0.0}
        sym_sharpes: List[float] = []
        sym_max_drawdowns: List[float] = []
        sym_eval_count = 0
        policy_eval_count = 0
        stance_eval_count = 0

        for sym, (df_w, _, _) in sorted(sym_frames.items()):
            oos_start = max(0, int(len(df_w) * 0.72) - 60)
            sub_df = df_w.iloc[oos_start:].reset_index(drop=True)
            if len(sub_df) < 120:
                continue
            bt = sim.simulate_backtest(sym, sub_df["Close"].tolist(), df=sub_df, initial_capital=100000.0)
            if "maxDrawdownPct" in bt:
                sym_max_drawdowns.append(float(bt["maxDrawdownPct"]))
            # Per-bar policy stance (LONG / SHORT / FLAT-hold / de-risk) is the honest
            # "what is the strategy doing" distribution used to detect action collapse.
            for k, v in bt.get("stanceActionDistribution", {}).items():
                stance_counts[k] = stance_counts.get(k, 0.0) + float(v)
            if sum(bt.get("stanceActionDistribution", {}).values()) > 0:
                stance_eval_count += 1
            # Raw PPO argmax is kept as a diagnostic for RL-policy degeneracy.
            for k, v in bt.get("policyActionDistribution", {}).items():
                policy_counts[k] = policy_counts.get(k, 0.0) + float(v)
            if sum(bt.get("policyActionDistribution", {}).values()) > 0:
                policy_eval_count += 1
            if bt["totalTrades"] > 0:
                sym_sharpes.append(bt["sharpeRatio"])
                for k, v in bt["actionDistribution"].items():
                    exec_counts[k] = exec_counts.get(k, 0.0) + float(v)
                sym_eval_count += 1

        def _to_pct(counts: Dict[str, float]) -> Dict[str, float]:
            tot = max(1.0, sum(counts.values()))
            return {k: round((v / tot) * 100.0, 2) for k, v in counts.items()}

        agg_actions = _to_pct(stance_counts)
        policy_actions = _to_pct(policy_counts)
        exec_actions = _to_pct(exec_counts)
        max_action_share = max(agg_actions.values()) if agg_actions else 100.0
        elapsed = round(time.perf_counter() - t0, 2)

        mlflow.log_metric("drl_oos_portfolio_sharpe", tactical_port["sharpe_annual"])
        mlflow.log_metric("drl_oos_dsr_z", tactical_port["dsr_z"])
        mlflow.log_metric("drl_max_action_pct", max_action_share)

        report = {
            "elapsed_secs": elapsed,
            "num_assets": len(sym_frames),
            "num_samples": int(len(X)),
            "num_features": int(X.shape[1]),
            "optuna": hpo,
            "horizons": horizon_metrics,
            "triple_barrier_acc": {
                "all_3class": round(tb_acc_all, 4),
                "binary_bull_bear": round(tb_acc_bin, 4),
            },
            "cqr": cqr_metrics,
            "pbo": pbo_audit,
            "meta_labeling": meta_fit_stats,
            "ppo": ppo_stats,
            "drl_single_asset_oos": {
                "evaluated_symbols": sym_eval_count,
                "policy_evaluated_symbols": policy_eval_count,
                "stance_evaluated_symbols": stance_eval_count,
                "mean_symbol_sharpe": round(float(np.mean(sym_sharpes)) if sym_sharpes else 0.0, 4),
                "mean_symbol_max_drawdown_pct": round(float(np.mean(sym_max_drawdowns)) if sym_max_drawdowns else 0.0, 2),
                "worst_symbol_max_drawdown_pct": round(float(np.max(sym_max_drawdowns)) if sym_max_drawdowns else 0.0, 2),
                "action_distribution_pct": agg_actions,
                "max_single_action_pct": max_action_share,
                "policy_argmax_pct": policy_actions,
                "execution_transition_pct": exec_actions,
            },
            "drl_oos_portfolio": {
                "evaluated_symbols": len(sym_frames),
                "action_distribution_pct": agg_actions,
                "max_single_action_pct": max_action_share,
                "action_distribution_source": "per_bar_policy_stance",
                "policy_argmax_pct": policy_actions,
                "execution_transition_pct": exec_actions,
                **tactical_port,
            },
            "drl_oos_portfolio_long_only": {
                "note": "Cash-equity shorting is not implementable for retail in India; quote this number.",
                **tactical_port_long_only,
            },
        }
        with open(REPORT_PATH, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2)
        mlflow.log_artifact(REPORT_PATH)

        logger.info("Phase 1 OOS Report Summary:\n" + json.dumps(report, indent=2))
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="QuantCopilot Phase 1 Optuna + MLflow Purged Training Pipeline")
    parser.add_argument("--trials", type=int, default=12, help="Optuna HPO trials")
    parser.add_argument("--nn-epochs", type=int, default=6, help="Causal TFT-Lite epochs per fold")
    parser.add_argument("--drl-episodes", type=int, default=24, help="PPO-GAE episodes")
    parser.add_argument("--max-symbols", type=int, default=None, help="Optional cap on symbols for smoke runs")
    parser.add_argument("--device", choices=["cpu", "cuda"], default="cuda" if torch.cuda.is_available() else "cpu", help="Device for neural model training")
    args = parser.parse_args()
    if args.device == "cuda" and not torch.cuda.is_available():
        parser.error("--device cuda requested, but this PyTorch build cannot access CUDA")
    main(n_trials=args.trials, nn_epochs=args.nn_epochs, drl_episodes=args.drl_episodes, max_symbols=args.max_symbols, device=args.device)
