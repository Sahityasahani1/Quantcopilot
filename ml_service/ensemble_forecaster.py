"""
QuantCopilot AI - Heterogeneous Stacking Ensemble & TreeSHAP Engine (Phase 1: P1-05/P1-06)

Combines strictly orthogonal learners across anchor horizons [1, 3, 5, 10, 20]:
  1. LightGBM Huber Point Regressor + Quantile [0.10, 0.90] Regressors + Triple-Barrier Classifier
  2. CatBoost Symmetric-Tree RMSE Regressor
  3. Strongly Regularized Cross-Sectional Ridge Equity Alpha Model
  4. Causal TFT-Lite Neural Quantile/Trend Forecaster

Features an adaptive cross-sectional equity rank transformation (`_cs_transform`) with
saved reference median/MAD statistics so live single-stock inference matches panel training
without train-serve skew, plus IC-weighted diverse stacking and fast TreeSHAP explanations.
"""

import logging
import os
import pickle
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
import pandas as pd
import shap
from catboost import CatBoostRegressor
from lightgbm import LGBMClassifier, LGBMRegressor
from scipy import stats
from sklearn.linear_model import Ridge

from ml_service.validation import spearman_rank_ic

logger = logging.getLogger("ensemble_forecaster")

ANCHOR_HORIZONS: List[int] = [1, 3, 5, 10, 20]
TAIL_QUANTILES: List[float] = [0.10, 0.90]
CHECKPOINTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "checkpoints"))
ENSEMBLE_PKL_PATH = os.path.join(CHECKPOINTS_DIR, "ensemble_forecaster.pkl")


class HeterogeneousEnsemble:
    """Tabular + Neural multi-horizon quantile & triple-barrier stacking ensemble."""

    def __init__(
        self,
        feature_names: List[str],
        anchor_horizons: Sequence[int] = ANCHOR_HORIZONS,
        full_horizon: int = 20,
        lgbm_params: Optional[Dict[str, Any]] = None,
        cat_params: Optional[Dict[str, Any]] = None,
        ridge_alpha: float = 4000.0,
    ):
        self.feature_names = list(feature_names)
        self.anchor_horizons = [int(h) for h in anchor_horizons]
        self.full_horizon = int(full_horizon)
        self.eq_idx: List[int] = [
            i for i, c in enumerate(self.feature_names)
            if not c.startswith("Macro_")
            and not c.startswith("India_")
            and not c.startswith("Calendar_")
            and c not in ("XS_Mom_Rank_21d", "XS_Vol_Rank_20d", "Has_Delivery_Data")
        ]
        if not self.eq_idx:
            self.eq_idx = list(range(len(self.feature_names)))

        self.lgbm_params = lgbm_params or {
            "n_estimators": 200,
            "learning_rate": 0.025,
            "num_leaves": 12,
            "max_depth": 4,
            "min_child_samples": 260,
            "subsample": 0.8,
            "colsample_bytree": 0.55,
            "reg_alpha": 4.0,
            "reg_lambda": 40.0,
            "force_col_wise": True,
            "random_state": 42,
            "n_jobs": 4,
            "verbose": -1,
        }
        self.cat_params = cat_params or {
            "iterations": 220,
            "learning_rate": 0.03,
            "depth": 4,
            "l2_leaf_reg": 25.0,
            "loss_function": "RMSE",
            "random_seed": 42,
            "thread_count": 4,
            "verbose": 0,
        }
        self.ridge_alpha = float(ridge_alpha)

        # Saved equity distribution reference for zero-skew single-row live inference
        self.eq_ref_median: Optional[np.ndarray] = None
        self.eq_ref_scale: Optional[np.ndarray] = None
        self.hist_drift_by_h: Dict[int, float] = {h: 0.0 for h in self.anchor_horizons}

        self.lgbm_point: Dict[int, LGBMRegressor] = {}
        self.lgbm_quantiles: Dict[int, Dict[float, LGBMRegressor]] = {}
        self.cat_models: Dict[int, CatBoostRegressor] = {}
        self.ridge_models: Dict[int, Ridge] = {}
        self.trend_classifier: Optional[LGBMClassifier] = None

        self.blend_weights: Dict[int, np.ndarray] = {}
        self.trend_blend: Tuple[float, float] = (0.65, 0.35)
        self._shap_explainer: Optional[shap.TreeExplainer] = None
        self.oof_metrics: Dict[str, Any] = {}

    def _fit_eq_ref(self, X: np.ndarray) -> None:
        sub = X[:, self.eq_idx].astype(np.float64)
        med = np.nanmedian(sub, axis=0)
        mad = np.nanmedian(np.abs(sub - med), axis=0) * 1.4826
        std = np.nanstd(sub, axis=0)
        scale = np.where(mad > 1e-6, mad, np.where(std > 1e-6, std, 1.0))
        self.eq_ref_median = med.astype(np.float64)
        self.eq_ref_scale = scale.astype(np.float64)

    def _transform_equity_cs(self, X: np.ndarray, dates: Optional[Sequence] = None) -> np.ndarray:
        """
        Maps pure equity signals cleanly to [-1.732, +1.732] unit-variance ranks.
        Uses exact daily cross-sectional rank on multi-asset panels, or normal CDF via
        reference median/MAD for single-row live calls (consistent unit scale, zero leakage).
        """
        sub = X[:, self.eq_idx].astype(np.float64)
        if dates is not None and len(X) >= 50:
            df = pd.DataFrame(sub)
            dt_s = pd.Series(dates).values
            g_cnt = df.groupby(dt_s)[0].transform("count")
            if float(g_cnt.median()) >= 8.0:
                ranks = (df.groupby(dt_s).rank(pct=True).fillna(0.5).to_numpy(dtype=np.float64) - 0.5) * 3.464
                return ranks.astype(np.float32)

        if self.eq_ref_median is None or self.eq_ref_scale is None:
            return np.tanh(sub / 3.0).astype(np.float32) * 1.732

        z = (sub - self.eq_ref_median) / np.maximum(self.eq_ref_scale, 1e-6)
        # Normal CDF matches uniform percentile rank [-0.5, +0.5] * sqrt(12)
        pct_proxy = stats.norm.cdf(np.clip(z, -4.0, 4.0)) - 0.5
        return (pct_proxy * 3.464).astype(np.float32)

    def fit_fold_models(
        self,
        X_train: np.ndarray,
        y_targets: Dict[int, np.ndarray],
        y_tb: np.ndarray,
        dates_train: Optional[Sequence] = None,
        sample_weight: Optional[np.ndarray] = None,
        raw_returns: Optional[Dict[int, np.ndarray]] = None,
        uniqueness_weights: Optional[Union[np.ndarray, Dict[int, np.ndarray]]] = None,
    ) -> None:
        """Fits heterogeneous models on cross-sectionally centered/rank features & raw bands.

        ``uniqueness_weights`` may be a single array shared by every horizon (legacy
        behaviour) or a ``{horizon: array}`` mapping. Overlap is horizon-specific:
        a 1-bar label never overlaps while a 20-bar label overlaps up to 20 deep, so
        reusing the h=20 weights for h=1 over-penalises short-horizon samples.
        """
        self._fit_eq_ref(X_train)
        X_cs = self._transform_equity_cs(X_train, dates=dates_train)

        base_weight: Optional[np.ndarray] = sample_weight
        if base_weight is None and dates_train is not None and len(dates_train) > 0:
            max_dt = pd.to_datetime(dates_train[-1])
            days_back = np.asarray((max_dt - pd.to_datetime(dates_train)).days, dtype=np.float64)
            base_weight = np.exp(-0.10 * np.maximum(0.0, days_back / 365.25))

        dt_s = pd.Series(dates_train) if dates_train is not None else None

        def _weights_for_horizon(h: int) -> Optional[np.ndarray]:
            w = None if base_weight is None else np.asarray(base_weight, dtype=np.float64).copy()
            uw_raw = None
            if isinstance(uniqueness_weights, dict):
                uw_raw = uniqueness_weights.get(h)
            elif uniqueness_weights is not None:
                uw_raw = uniqueness_weights
            if uw_raw is not None:
                uw = np.clip(np.asarray(uw_raw, dtype=np.float64), 0.05, 1.0)
                w = uw if w is None else w * uw
            if w is None:
                return None
            mean_w = float(np.mean(w))
            if np.isfinite(mean_w) and mean_w > 1e-8:
                w = w / mean_w
            return w

        self.lgbm_point = {}
        self.lgbm_quantiles = {}
        self.cat_models = {}
        self.ridge_models = {}

        for h in self.anchor_horizons:
            sample_weight = _weights_for_horizon(h)
            y_arr = np.asarray(y_targets[h], dtype=np.float64)
            valid = np.isfinite(y_arr)

            # Record empirical raw equity drift cleanly per horizon for downstream direction/level
            if raw_returns is not None and h in raw_returns:
                rr = np.asarray(raw_returns[h], dtype=np.float64)
                m_r = valid & np.isfinite(rr)
                if m_r.sum() > 0:
                    wr = sample_weight[m_r] if sample_weight is not None else None
                    self.hist_drift_by_h[h] = float(np.average(rr[m_r], weights=wr))

            # Cross-sectionally standardized target for Rank IC models when panel dates exist
            if dt_s is not None:
                ys = pd.Series(y_arr)
                mu_d = ys.groupby(dt_s).transform("mean")
                sd_d = ys.groupby(dt_s).transform("std").replace(0.0, np.nan).fillna(1.0)
                y_cs = ((ys - mu_d) / sd_d).clip(-4.0, 4.0).to_numpy(dtype=np.float64)
            else:
                y_cs = y_arr

            X_cs_v = X_cs[valid]
            X_full_v = X_train[valid]
            y_cs_v = y_cs[valid]
            y_raw_v = y_arr[valid]
            w_v = sample_weight[valid] if sample_weight is not None else None

            pt_params = dict(self.lgbm_params)
            pt_params["objective"] = "huber"
            pt_params["alpha"] = 1.25
            pt_params["force_col_wise"] = True
            pt_m = LGBMRegressor(**pt_params)
            pt_m.fit(X_cs_v, y_cs_v, sample_weight=w_v)
            self.lgbm_point[h] = pt_m

            # Tail quantile intervals fit directly on volatility-normalized excess return targets
            q_models: Dict[float, LGBMRegressor] = {}
            for q in TAIL_QUANTILES:
                qp = dict(self.lgbm_params)
                qp["objective"] = "quantile"
                qp["alpha"] = q
                qp["n_estimators"] = min(140, int(qp.get("n_estimators", 200)))
                qp["force_col_wise"] = True
                qm = LGBMRegressor(**qp)
                # Quantile bands must use the same recency/uniqueness weighting as
                # the point model, otherwise the interval and the median are fitted
                # on different effective samples and calibration drifts.
                qm.fit(X_full_v, y_raw_v, sample_weight=w_v)
                q_models[q] = qm
            self.lgbm_quantiles[h] = q_models

            cat_m = CatBoostRegressor(**self.cat_params)
            cat_m.fit(X_cs_v, y_cs_v, sample_weight=w_v)
            self.cat_models[h] = cat_m

            rdg_m = Ridge(alpha=self.ridge_alpha)
            rdg_m.fit(X_cs_v, y_cs_v, sample_weight=w_v)
            self.ridge_models[h] = rdg_m

        tb_valid = y_tb >= 0
        if tb_valid.sum() >= 30 and len(np.unique(y_tb[tb_valid])) >= 2:
            clf_params = {
                "n_estimators": min(180, int(self.lgbm_params.get("n_estimators", 200))),
                "learning_rate": float(self.lgbm_params.get("learning_rate", 0.025)),
                "num_leaves": int(self.lgbm_params.get("num_leaves", 12)),
                "max_depth": int(self.lgbm_params.get("max_depth", 4)),
                "min_child_samples": max(80, int(self.lgbm_params.get("min_child_samples", 200))),
                "subsample": float(self.lgbm_params.get("subsample", 0.8)),
                "colsample_bytree": float(self.lgbm_params.get("colsample_bytree", 0.55)),
                "reg_alpha": float(self.lgbm_params.get("reg_alpha", 4.0)),
                "reg_lambda": float(self.lgbm_params.get("reg_lambda", 30.0)),
                "force_col_wise": True,
                "class_weight": "balanced",
                "random_state": 42,
                "n_jobs": 4,
                "verbose": -1,
            }
            self.trend_classifier = LGBMClassifier(**clf_params)
            self.trend_classifier.fit(X_train[tb_valid], y_tb[tb_valid])

        explainer_h = 5 if 5 in self.lgbm_point else self.anchor_horizons[0]
        try:
            self._shap_explainer = shap.TreeExplainer(self.lgbm_point[explainer_h])
        except Exception as exc:
            logger.warning(f"Could not init TreeSHAP explainer: {exc}")
            self._shap_explainer = None

    def predict_tabular_batch(
        self,
        X: np.ndarray,
        dates: Optional[Sequence] = None,
    ) -> Tuple[Dict[int, Dict[str, np.ndarray]], Optional[np.ndarray]]:
        X_cs = self._transform_equity_cs(X, dates=dates)
        out: Dict[int, Dict[str, np.ndarray]] = {}
        for h in self.anchor_horizons:
            pt = np.asarray(self.lgbm_point[h].predict(X_cs), dtype=np.float64)
            qm = self.lgbm_quantiles[h]
            raw_q10 = np.asarray(qm[0.10].predict(X), dtype=np.float64)
            raw_q90 = np.asarray(qm[0.90].predict(X), dtype=np.float64)
            q10 = np.minimum(pt - 1e-4, raw_q10)
            q90 = np.maximum(pt + 1e-4, raw_q90)
            sp_lo = np.maximum(0.25, pt - q10)
            sp_hi = np.maximum(0.25, q90 - pt)
            lgb_q = np.column_stack([pt - 1.53 * sp_lo, pt - sp_lo, pt, pt + sp_hi, pt + 1.53 * sp_hi])

            cat_pt = np.asarray(self.cat_models[h].predict(X_cs), dtype=np.float64)
            cat_q = np.column_stack([cat_pt - 1.53 * sp_lo, cat_pt - sp_lo, cat_pt, cat_pt + sp_hi, cat_pt + 1.53 * sp_hi])
            ridge_p = np.asarray(self.ridge_models[h].predict(X_cs), dtype=np.float64)
            out[h] = {"lgb_q": lgb_q, "cat_q": cat_q, "ridge_p": ridge_p}

        tb_probs = None
        if self.trend_classifier is not None:
            raw_probs = self.trend_classifier.predict_proba(X)
            tb_probs = np.zeros((len(X), 3), dtype=np.float64)
            for col_idx, cls_id in enumerate(self.trend_classifier.classes_):
                if 0 <= int(cls_id) <= 2:
                    tb_probs[:, int(cls_id)] = raw_probs[:, col_idx]
        return out, tb_probs

    def fit_meta_weights_from_oof(
        self,
        oof_by_h: Dict[int, Dict[str, np.ndarray]],
        dates: Optional[Sequence] = None,
    ) -> Dict[int, List[float]]:
        """
        Computes Rank-IC proportional diverse convex weights [w_lgb, w_cat, w_nn, w_ridge]
        with diversity regularization so single-fold variance never collapses weights onto 1 learner.
        """
        learned: Dict[int, List[float]] = {}
        for h, data in oof_by_h.items():
            yt = np.asarray(data["y_true"], dtype=np.float64)
            dt_h = data.get("dates", dates)
            comps = [
                np.asarray(data["lgb_q50"], dtype=np.float64),
                np.asarray(data["cat_q50"], dtype=np.float64),
                np.asarray(data["nn_q50"], dtype=np.float64),
                np.asarray(data["ridge_p"], dtype=np.float64),
            ]
            ics = []
            for p_arr in comps:
                r = spearman_rank_ic(p_arr, yt, dates=dt_h)
                ics.append(max(0.002, float(r.get("daily_mean_ic", 0.0))))

            # Prior diversity floors blended with positive IC weights
            raw_w = np.asarray(ics, dtype=np.float64)
            prior = np.array([0.30, 0.25, 0.15, 0.30], dtype=np.float64)
            ic_norm = raw_w / max(raw_w.sum(), 1e-9)
            w = 0.70 * ic_norm + 0.30 * prior
            w = w / w.sum()
            self.blend_weights[h] = w
            learned[h] = [round(float(x), 4) for x in w]
        return learned

    def blend_anchor_quantiles(
        self,
        tab_preds: Dict[int, Dict[str, np.ndarray]],
        nn_quantiles_full: Optional[np.ndarray] = None,
    ) -> Dict[int, np.ndarray]:
        blended: Dict[int, np.ndarray] = {}
        for h in self.anchor_horizons:
            lgb_q = tab_preds[h]["lgb_q"]
            cat_q = tab_preds[h]["cat_q"]
            ridge_p = tab_preds[h]["ridge_p"]
            w = self.blend_weights.get(h, np.array([0.32, 0.28, 0.12, 0.28], dtype=np.float64))

            if nn_quantiles_full is not None:
                nn_q = nn_quantiles_full[:, h - 1, :]
            else:
                nn_q = 0.5 * (lgb_q + cat_q)
                w = np.array([w[0] + 0.5 * w[2], w[1] + 0.5 * w[2], 0.0, w[3]], dtype=np.float64)
                w = w / max(w.sum(), 1e-9)

            w_q = np.array([w[0], w[1], w[2]], dtype=np.float64)
            w_q_sum = w_q.sum()
            if w_q_sum <= 1e-9:
                q_comb = 0.5 * (lgb_q + cat_q)
            else:
                q50 = w[0] * lgb_q[:, 2] + w[1] * cat_q[:, 2] + w[2] * nn_q[:, 2] + w[3] * ridge_p
                wn = w_q / w_q_sum
                spread_10 = wn[0] * (lgb_q[:, 2] - lgb_q[:, 1]) + wn[1] * (cat_q[:, 2] - cat_q[:, 1]) + wn[2] * (nn_q[:, 2] - nn_q[:, 1])
                spread_90 = wn[0] * (lgb_q[:, 3] - lgb_q[:, 2]) + wn[1] * (cat_q[:, 3] - cat_q[:, 2]) + wn[2] * (nn_q[:, 3] - nn_q[:, 2])
                spread_025 = wn[0] * (lgb_q[:, 2] - lgb_q[:, 0]) + wn[1] * (cat_q[:, 2] - cat_q[:, 0]) + wn[2] * (nn_q[:, 2] - nn_q[:, 0])
                spread_975 = wn[0] * (lgb_q[:, 4] - lgb_q[:, 2]) + wn[1] * (cat_q[:, 4] - cat_q[:, 2]) + wn[2] * (nn_q[:, 4] - nn_q[:, 2])

                q10 = q50 - np.maximum(1e-4, spread_10)
                q90 = q50 + np.maximum(1e-4, spread_90)
                q025 = np.minimum(q10 - 1e-4, q50 - np.maximum(1e-4, spread_025))
                q975 = np.maximum(q90 + 1e-4, q50 + np.maximum(1e-4, spread_975))
                q_comb = np.column_stack([q025, q10, q50, q90, q975])

            blended[h] = q_comb
        return blended

    def interpolate_full_trajectory(self, anchor_q: Dict[int, np.ndarray]) -> np.ndarray:
        xp = np.asarray(sorted(anchor_q.keys()), dtype=np.float64)
        n = anchor_q[int(xp[0])].shape[0]
        steps = np.arange(1, self.full_horizon + 1, dtype=np.float64)
        full = np.zeros((n, self.full_horizon, 5), dtype=np.float64)
        for qi in range(5):
            vals = np.vstack([anchor_q[h][:, qi] for h in xp])
            for row_i in range(n):
                full[row_i, :, qi] = np.interp(steps, xp, vals[:, row_i])
        return full

    def explain_row_shap(self, x_row: np.ndarray, top_k: int = 8) -> Optional[List[Tuple[str, float]]]:
        """Computes exact TreeSHAP attribution over equity alpha signals."""
        if self._shap_explainer is None:
            return None
        try:
            x_full = np.asarray(x_row, dtype=np.float32).reshape(1, -1)
            x_cs = self._transform_equity_cs(x_full, dates=None)
            sv = self._shap_explainer.shap_values(x_cs)
            if isinstance(sv, list):
                sv = sv[0]
            vals = np.asarray(sv, dtype=np.float64).reshape(-1)
            order = np.argsort(np.abs(vals))[::-1][:top_k]
            return [(self.feature_names[self.eq_idx[i]], float(vals[i])) for i in order]
        except Exception as exc:
            logger.debug(f"TreeSHAP explanation error: {exc}")
            return None

    def predict_single(
        self,
        x_row: np.ndarray,
        nn_quantiles: Optional[np.ndarray] = None,
        nn_probs: Optional[np.ndarray] = None,
    ) -> Dict[str, Any]:
        arr = np.asarray(x_row, dtype=np.float32).reshape(1, -1)
        tab_preds, tb_probs = self.predict_tabular_batch(arr, dates=None)
        nn_batch = nn_quantiles[np.newaxis, ...] if nn_quantiles is not None else None
        anchor_q = self.blend_anchor_quantiles(tab_preds, nn_quantiles_full=nn_batch)
        traj_q = self.interpolate_full_trajectory(anchor_q)[0]

        if tb_probs is not None and nn_probs is not None:
            w_t, w_n = self.trend_blend
            p_comb = w_t * tb_probs[0] + w_n * np.asarray(nn_probs, dtype=np.float64)
            p_comb = p_comb / max(p_comb.sum(), 1e-9)
        elif tb_probs is not None:
            p_comb = tb_probs[0]
        elif nn_probs is not None:
            p_comb = np.asarray(nn_probs, dtype=np.float64)
        else:
            p_comb = np.array([0.25, 0.50, 0.25], dtype=np.float64)

        shap_imp = self.explain_row_shap(arr[0], top_k=8)
        return {
            "quantiles": traj_q,
            "trend_probs": p_comb,
            "shap_importance": shap_imp,
        }

    def save(self, path: str = ENSEMBLE_PKL_PATH) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        explainer_backup = self._shap_explainer
        self._shap_explainer = None
        try:
            with open(path, "wb") as fh:
                pickle.dump(self, fh)
        finally:
            self._shap_explainer = explainer_backup

    @classmethod
    def load(cls, path: str = ENSEMBLE_PKL_PATH) -> "HeterogeneousEnsemble":
        with open(path, "rb") as fh:
            obj: HeterogeneousEnsemble = pickle.load(fh)
        explainer_h = 5 if 5 in getattr(obj, "lgbm_point", {}) else obj.anchor_horizons[0]
        try:
            obj._shap_explainer = shap.TreeExplainer(obj.lgbm_point[explainer_h])
        except Exception:
            obj._shap_explainer = None
        return obj
