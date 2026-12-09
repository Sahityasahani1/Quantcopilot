"""
QuantCopilot AI - Meta-Labeling Binary Filter & Fractional Half-Kelly Sizing (Phase 1: P1-07)

Pairs bidirectional alpha forecasts with a LightGBM binary Meta-Classifier estimating
P(win net of NSE statutory costs) and continuous Half-Kelly volatility-targeted sizing.
"""

import logging
import os
import pickle
from typing import Dict, List, Optional, Tuple

import numpy as np
from lightgbm import LGBMClassifier

logger = logging.getLogger("meta_labeling")

CHECKPOINTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "checkpoints"))
META_LABEL_PATH = os.path.join(CHECKPOINTS_DIR, "meta_labeling.pkl")


class MetaLabelSizingPolicy:
    """
    Two-stage quantitative execution layer:
      Stage 1: Primary directional view from predicted drift + cross-sectional alpha.
      Stage 2: Meta-Classifier estimates P(trade profitable net of transaction costs),
               converted via smooth Half-Kelly + volatility targeting into w in [-1, 1].
    """

    def __init__(
        self,
        min_meta_prob: float = 0.44,
        drift_deadband_z: float = 0.03,
        payoff_ratio: float = 1.25,
        kelly_fraction: float = 0.50,
    ):
        self.min_meta_prob = float(min_meta_prob)
        self.drift_deadband_z = float(drift_deadband_z)
        self.payoff_ratio = float(payoff_ratio)
        self.kelly_fraction = float(kelly_fraction)
        self.meta_clf: Optional[LGBMClassifier] = None
        self.feature_names: List[str] = []

    @staticmethod
    def build_meta_features(
        alpha_feats: np.ndarray,
        pred_q50_h5: np.ndarray,
        pred_q50_h20: np.ndarray,
        pred_width_h5: np.ndarray,
        p_bear: np.ndarray,
        p_side: np.ndarray,
        p_bull: np.ndarray,
    ) -> np.ndarray:
        primary_sig = 0.55 * pred_q50_h5 + 0.45 * pred_q50_h20
        abs_sig = np.abs(primary_sig)
        snr = abs_sig / np.maximum(0.25, pred_width_h5)
        dir_prob = np.where(primary_sig >= 0, p_bull, p_bear)
        side_flag = np.sign(primary_sig)
        meta_cols = np.column_stack([
            primary_sig,
            abs_sig,
            pred_q50_h5,
            pred_q50_h20,
            pred_width_h5,
            snr,
            dir_prob,
            p_side,
            side_flag,
        ])
        return np.hstack([alpha_feats.astype(np.float32), np.nan_to_num(meta_cols, nan=0.0).astype(np.float32)])

    def fit(
        self,
        meta_X: np.ndarray,
        net_trade_returns: np.ndarray,
    ) -> Dict[str, float]:
        """Trains binary meta-classifier on OOF net-of-cost directional trade outcomes."""
        valid = np.isfinite(net_trade_returns) & np.all(np.isfinite(meta_X), axis=1)
        Xv = meta_X[valid]
        rv = net_trade_returns[valid]
        y_bin = (rv > 0.0).astype(np.int64)

        wins = rv[rv > 0.0]
        losses = np.abs(rv[rv < 0.0])
        if len(wins) >= 10 and len(losses) >= 10:
            self.payoff_ratio = float(np.clip(np.mean(wins) / np.maximum(1e-6, np.mean(losses)), 0.85, 2.5))

        if len(y_bin) < 50 or len(np.unique(y_bin)) < 2:
            return {"samples": float(len(y_bin)), "pos_rate": 0.5, "payoff_ratio": self.payoff_ratio}

        self.meta_clf = LGBMClassifier(
            n_estimators=160,
            learning_rate=0.025,
            num_leaves=15,
            max_depth=4,
            min_child_samples=120,
            subsample=0.8,
            colsample_bytree=0.65,
            reg_alpha=3.0,
            reg_lambda=20.0,
            force_col_wise=True,
            class_weight="balanced",
            random_state=42,
            n_jobs=4,
            verbose=-1,
        )
        self.meta_clf.fit(Xv, y_bin)
        return {
            "samples": float(len(y_bin)),
            "pos_rate": round(float(np.mean(y_bin)), 4),
            "payoff_ratio": round(self.payoff_ratio, 4),
        }

    def predict_conviction(
        self,
        meta_X: np.ndarray,
        pred_q50_h5: np.ndarray,
        pred_q50_h20: np.ndarray,
        daily_vols: np.ndarray,
    ) -> Tuple[np.ndarray, np.ndarray]:
        """Returns signed Half-Kelly conviction weights in [-1, 1] and calibrated win probs."""
        primary_sig = 0.55 * np.asarray(pred_q50_h5, dtype=np.float64) + 0.45 * np.asarray(pred_q50_h20, dtype=np.float64)
        n = len(primary_sig)

        if self.meta_clf is not None:
            raw_p = self.meta_clf.predict_proba(meta_X)
            idx1 = int(np.where(self.meta_clf.classes_ == 1)[0][0]) if 1 in self.meta_clf.classes_ else -1
            meta_probs = raw_p[:, idx1] if idx1 >= 0 else np.full(n, 0.50)
        else:
            meta_probs = 0.50 + 0.25 * np.tanh(np.abs(primary_sig) * 2.0)

        b = max(0.95, self.payoff_ratio)
        # Smooth centered Kelly fraction combined with primary signal strength
        kelly_raw = meta_probs - (1.0 - meta_probs) / b
        kelly_scale = np.clip(0.25 + self.kelly_fraction * np.maximum(0.0, kelly_raw + 0.08) * 2.4, 0.15, 1.0)
        sig_strength = np.clip(np.abs(primary_sig) * 2.5, 0.20, 1.0)

        vol_damp = np.clip(0.017 / np.maximum(0.008, np.asarray(daily_vols, dtype=np.float64)), 0.45, 1.25)
        mag = np.clip(kelly_scale * sig_strength * vol_damp, 0.0, 1.0)

        active = (np.abs(primary_sig) >= self.drift_deadband_z) & (meta_probs >= self.min_meta_prob)
        signed_weight = np.where(active, np.sign(primary_sig) * mag, 0.0)
        return signed_weight, meta_probs

    def save(self, path: str = META_LABEL_PATH) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            pickle.dump(self, fh)

    @classmethod
    def load(cls, path: str = META_LABEL_PATH) -> Optional["MetaLabelSizingPolicy"]:
        if not os.path.exists(path):
            return None
        try:
            with open(path, "rb") as fh:
                return pickle.load(fh)
        except Exception:
            return None
