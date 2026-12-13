"""
QuantCopilot AI - Upgraded Causal Deep Forecaster & Trajectory Engine (Phase 0 + Phase 1: P1-05/P1-06)

Upgrades the legacy neural forecaster with:
  1. RevIN (Reversible Instance Normalization per sequence window — strictly causal)
  2. Variable Selection Network (GRN softmax gating replacing the disconnected importance head)
  3. Causal Multi-Head Self-Attention (triu causal mask) + Learned Attention Pooling
  4. Non-crossing monotonic 5-quantile head [q025, q10, q50, q90, q975] across h=1..20 bars
  5. Supervised 3-class Triple-Barrier Trend Head [BEARISH, SIDEWAYS, BULLISH] + FocalLoss
  6. Heterogeneous Ensemble integration (LightGBM + CatBoost + Causal TFT-Lite + Ridge) + TreeSHAP + CQR
  7. Phase 0 strict mode (DATA_STRICT_MODE=true) checkpoint & .meta.json integrity verification
"""

from datetime import datetime, timedelta
import json
import logging
import math
import os
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
import torch.nn.functional as F

from ml_service.feature_engine import ALPHA_FEATURE_NAMES, build_alpha_feature_matrix
from ml_service.feature_engine_v2 import ALPHA_FEATURE_NAMES_V2, build_alpha_feature_matrix_v2
from ml_service.conformal import ConformalCalibrator, CQR_CALIBRATION_PATH

logger = logging.getLogger("deep_forecaster")

CHECKPOINTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "checkpoints"))


class QuantileHuberLoss(nn.Module):
    """Smooth pinball quantile loss across [0.025, 0.10, 0.50, 0.90, 0.975]."""

    def __init__(self, quantiles: Sequence[float] = (0.025, 0.10, 0.50, 0.90, 0.975), delta: float = 0.05):
        super().__init__()
        self.register_buffer("quantiles", torch.tensor(list(quantiles), dtype=torch.float32))
        self.delta = float(delta)

    def forward(self, preds: torch.Tensor, target: torch.Tensor, mask: Optional[torch.Tensor] = None) -> torch.Tensor:
        # preds: (B, H, Q), target: (B, H)
        err = target.unsqueeze(-1) - preds
        abs_err = torch.abs(err)
        huber = torch.where(abs_err <= self.delta, 0.5 * err ** 2 / self.delta, abs_err - 0.5 * self.delta)
        q = self.quantiles.view(1, 1, -1)
        pinball = torch.where(err >= 0, q * huber, (1.0 - q) * huber)
        loss_per_elem = pinball.mean(dim=-1)  # (B, H)
        if mask is not None:
            valid = mask.float()
            denom = valid.sum().clamp(min=1.0)
            return (loss_per_elem * valid).sum() / denom
        return loss_per_elem.mean()


class FocalLoss(nn.Module):
    """Class-weighted Focal Loss for imbalanced 3-class Triple-Barrier trend supervision."""

    def __init__(self, gamma: float = 1.5, weight: Optional[torch.Tensor] = None, ignore_index: int = -1):
        super().__init__()
        self.gamma = float(gamma)
        self.ignore_index = int(ignore_index)
        if weight is not None:
            self.register_buffer("weight", weight)
        else:
            self.weight = None

    def forward(self, logits: torch.Tensor, target: torch.Tensor) -> torch.Tensor:
        valid_mask = target != self.ignore_index
        if not torch.any(valid_mask):
            return logits.sum() * 0.0
        l_v = logits[valid_mask]
        t_v = target[valid_mask]
        ce = F.cross_entropy(l_v, t_v, weight=self.weight, reduction="none")
        pt = torch.exp(-ce)
        focal = ((1.0 - pt) ** self.gamma) * ce
        return focal.mean()


class RevIN(nn.Module):
    """Causal per-window instance standardization across time steps [0..T-1]."""

    def __init__(self, num_features: int, eps: float = 1e-5):
        super().__init__()
        self.eps = eps
        self.gamma = nn.Parameter(torch.ones(1, 1, num_features))
        self.beta = nn.Parameter(torch.zeros(1, 1, num_features))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        mean = x.mean(dim=1, keepdim=True)
        std = torch.sqrt(x.var(dim=1, unbiased=False, keepdim=True) + self.eps).clamp(min=1e-2)
        normed = (x - mean) / std
        return normed * self.gamma + self.beta


class VariableSelectionNetwork(nn.Module):
    """Learns data-driven feature importance weights cleanly conditioned on sequence state."""

    def __init__(self, input_dim: int, d_model: int, dropout: float = 0.15):
        super().__init__()
        self.input_proj = nn.Linear(input_dim, d_model)
        self.gate_net = nn.Sequential(
            nn.Linear(input_dim, max(32, d_model // 2)),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(max(32, d_model // 2), input_dim),
        )
        self.norm = nn.LayerNorm(d_model)

    def forward(self, x: torch.Tensor) -> Tuple[torch.Tensor, torch.Tensor]:
        # x: (B, T, F)
        weights = F.softmax(self.gate_net(x), dim=-1)  # (B, T, F)
        gated_x = x * weights * math.sqrt(float(x.shape[-1]))
        emb = F.gelu(self.input_proj(gated_x))
        return self.norm(emb), weights


class TemporalAttentionForecaster(nn.Module):
    """
    Causal TFT-Lite Multi-Horizon Quantile + Triple-Barrier Trend Forecaster.
    Produces guaranteed non-crossing quantiles [q025, q10, q50, q90, q975] per step
    and calibrated 3-class [BEARISH, SIDEWAYS, BULLISH] logits.
    """

    def __init__(
        self,
        input_dim: int = len(ALPHA_FEATURE_NAMES_V2),
        d_model: int = 96,
        n_heads: int = 4,
        horizon: int = 20,
        dropout: float = 0.20,
    ):
        super().__init__()
        self.input_dim = int(input_dim)
        self.d_model = int(d_model)
        self.horizon = int(horizon)

        self.revin = RevIN(self.input_dim)
        self.vsn = VariableSelectionNetwork(self.input_dim, d_model, dropout=dropout)
        self.lstm = nn.LSTM(
            input_size=d_model,
            hidden_size=d_model,
            num_layers=2,
            batch_first=True,
            dropout=dropout,
        )
        self.attn = nn.MultiheadAttention(embed_dim=d_model, num_heads=n_heads, dropout=dropout, batch_first=True)
        self.norm1 = nn.LayerNorm(d_model)
        self.ffn = nn.Sequential(
            nn.Linear(d_model, d_model * 2),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(d_model * 2, d_model),
        )
        self.norm2 = nn.LayerNorm(d_model)

        # Learned temporal attention pooling (replaces naive last-step slicing)
        self.pool_score = nn.Sequential(
            nn.Linear(d_model, d_model // 2),
            nn.Tanh(),
            nn.Linear(d_model // 2, 1),
        )

        # Non-crossing quantile delta parameterization: q50, d_lo80, d_hi80, d_lo95, d_hi95
        self.quantile_head = nn.Sequential(
            nn.Linear(d_model * 2, d_model),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(d_model, self.horizon * 5),
        )
        self.trend_head = nn.Sequential(
            nn.Linear(d_model * 2, d_model // 2),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(d_model // 2, 3),
        )

    def forward(self, x: torch.Tensor) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
        # x: (B, T, F)
        x_norm = self.revin(x)
        vsn_emb, vsn_weights = self.vsn(x_norm)
        lstm_out, _ = self.lstm(vsn_emb)

        seq_len = lstm_out.shape[1]
        causal_mask = torch.triu(
            torch.full((seq_len, seq_len), float("-inf"), device=x.device),
            diagonal=1,
        )
        attn_out, _ = self.attn(lstm_out, lstm_out, lstm_out, attn_mask=causal_mask, need_weights=False)
        h = self.norm1(lstm_out + attn_out)
        h = self.norm2(h + self.ffn(h))

        pool_logits = self.pool_score(h).squeeze(-1)  # (B, T)
        temporal_attn = F.softmax(pool_logits, dim=-1)  # (B, T)
        pooled = torch.sum(h * temporal_attn.unsqueeze(-1), dim=1)  # (B, d_model)
        ctx = torch.cat([pooled, h[:, -1, :]], dim=-1)  # (B, 2*d_model)

        raw_q = self.quantile_head(ctx).view(-1, self.horizon, 5)
        q50 = raw_q[:, :, 2]
        d_lo80 = F.softplus(raw_q[:, :, 1]) + 0.05
        d_hi80 = F.softplus(raw_q[:, :, 3]) + 0.05
        d_lo95 = F.softplus(raw_q[:, :, 0]) + 0.05
        d_hi95 = F.softplus(raw_q[:, :, 4]) + 0.05

        q10 = q50 - d_lo80
        q90 = q50 + d_hi80
        q025 = q10 - d_lo95
        q975 = q90 + d_hi95
        quantiles = torch.stack([q025, q10, q50, q90, q975], dim=-1)  # (B, H, 5)

        trend_logits = self.trend_head(ctx)  # (B, 3): BEARISH, SIDEWAYS, BULLISH
        feat_imp = vsn_weights[:, -5:, :].mean(dim=1)  # (B, F)
        return quantiles, trend_logits, temporal_attn, feat_imp


class DeepForecasterEngine:
    """
    Production inference engine supporting:
      - Trained Heterogeneous Ensemble (LightGBM + CatBoost + Causal TFT-Lite + Ridge + TreeSHAP)
      - Standalone Causal TFT-Lite Neural Checkpoint
      - Strictly calibrated Conformal Quantile Regression (CQR) bands
      - Exact schema compliance with DeepForecastResponseSchema
    """

    def __init__(self, horizon: int = 20, seq_len: int = 60, device: str = "cpu"):
        self.horizon = int(horizon)
        self.seq_len = int(seq_len)
        self.device = torch.device(device)
        self.strict_mode: bool = os.environ.get("DATA_STRICT_MODE", "false").lower() == "true"

        self.feature_names: List[str] = list(ALPHA_FEATURE_NAMES_V2)
        self.feature_version: int = 2
        self.model: TemporalAttentionForecaster = TemporalAttentionForecaster(
            input_dim=len(ALPHA_FEATURE_NAMES_V2),
            horizon=self.horizon,
        ).to(self.device)
        self.is_trained: bool = False
        self.ensemble_bundle: Optional[Any] = None
        self.cqr_calibrator: Optional[ConformalCalibrator] = None

        self._load_artifacts()

    def _load_artifacts(self) -> None:
        ckpt_path = os.path.join(CHECKPOINTS_DIR, "temporal_forecaster.pt")
        meta_path = os.path.join(CHECKPOINTS_DIR, "temporal_forecaster.meta.json")
        ens_path = os.path.join(CHECKPOINTS_DIR, "ensemble_forecaster.pkl")

        if os.path.exists(ckpt_path) or self.strict_mode:
            try:
                if not os.path.exists(meta_path):
                    raise FileNotFoundError(meta_path)
                with open(meta_path, "r", encoding="utf-8") as fh:
                    meta = json.load(fh)
                in_dim = int(meta.get("input_dim", len(ALPHA_FEATURE_NAMES_V2)))
                d_model = int(meta.get("d_model", 96))
                n_heads = int(meta.get("n_heads", 4))
                horizon = int(meta.get("horizon", self.horizon))
                self.horizon = horizon
                self.seq_len = int(meta.get("seq_len", self.seq_len))
                self.feature_version = int(meta.get("feature_version", 2 if in_dim > 20 else 1))
                self.feature_names = list(meta.get("feature_names") or (ALPHA_FEATURE_NAMES_V2 if self.feature_version == 2 else ALPHA_FEATURE_NAMES))

                self.model = TemporalAttentionForecaster(
                    input_dim=in_dim,
                    d_model=d_model,
                    n_heads=n_heads,
                    horizon=horizon,
                ).to(self.device)
                state = torch.load(ckpt_path, map_location=self.device, weights_only=True)
                self.model.load_state_dict(state)
                self.model.eval()
                self.is_trained = True
                logger.info(f"Loaded Causal TFT-Lite checkpoint (dim={in_dim}, horizon={horizon}, feature_v={self.feature_version}).")
            except Exception as exc:
                logger.critical(f"Failed loading temporal_forecaster checkpoint at {ckpt_path}: {exc}")
                if self.strict_mode:
                    raise RuntimeError(f"Strict mode: temporal_forecaster checkpoint invalid: {exc}") from exc
                self.model.eval()

        # Load heterogeneous ensemble if present
        if os.path.exists(ens_path):
            try:
                from ml_service.ensemble_forecaster import HeterogeneousEnsemble
                self.ensemble_bundle = HeterogeneousEnsemble.load(ens_path)
                self.is_trained = True
                logger.info("Loaded trained Heterogeneous Ensemble (LightGBM + CatBoost + TFT-Lite + Ridge).")
            except Exception as exc:
                logger.warning(f"Could not load ensemble_forecaster.pkl ({exc}); using TFT-Lite / baseline.")
                self.ensemble_bundle = None

        # Load CQR calibrator if present
        self.cqr_calibrator = ConformalCalibrator.load(CQR_CALIBRATION_PATH)
        if self.cqr_calibrator is not None:
            logger.info(f"Loaded CQR calibration offsets (OOS cov80={self.cqr_calibrator.metrics.get('empirical_coverage_80_oos')}).")

    def reload(self) -> None:
        self._load_artifacts()

    def _compute_feature_matrix(
        self,
        work_df: pd.DataFrame,
        market_df: Optional[pd.DataFrame] = None,
        macro_df: Optional[pd.DataFrame] = None,
    ) -> Tuple[np.ndarray, List[str]]:
        if self.feature_version == 1:
            return build_alpha_feature_matrix(work_df)
        if market_df is None:
            try:
                from ml_service.macro_loader import load_cached_nifty_df, load_cached_macro_df
                market_df = load_cached_nifty_df()
                if macro_df is None:
                    macro_df = load_cached_macro_df()
            except Exception:
                pass
        return build_alpha_feature_matrix_v2(work_df, market_df=market_df, macro_df=macro_df)

    def forecast(
        self,
        symbol: str,
        prices: List[float],
        volumes: Optional[List[float]] = None,
        df: Optional[pd.DataFrame] = None,
        target_return_pct: Optional[float] = None,
        timeframe_secs: Optional[int] = 300,
        market_df: Optional[pd.DataFrame] = None,
        macro_df: Optional[pd.DataFrame] = None,
    ) -> Dict[str, Any]:
        """Generates calibrated multi-horizon price trajectory with CQR cones & TreeSHAP/VSN attributions."""
        if df is not None and not df.empty:
            work_df = df.copy()
        else:
            p_arr = np.asarray(prices if prices else [100.0], dtype=np.float64)
            v_arr = np.asarray(volumes if volumes and len(volumes) == len(p_arr) else np.zeros_like(p_arr), dtype=np.float64)
            work_df = pd.DataFrame({
                "Open": p_arr,
                "High": p_arr * 1.005,
                "Low": p_arr * 0.995,
                "Close": p_arr,
                "AvgPrice": p_arr,
                "Volume": v_arr,
                "Trades": np.zeros_like(p_arr),
                "DelivPct": np.zeros_like(p_arr),
            })

        # Keep full 260-bar warmup window so EMA_200d / FFD / Beta_60d initialize cleanly
        if len(work_df) > 260:
            work_df = work_df.iloc[-260:].reset_index(drop=True)

        close_s = pd.to_numeric(work_df["Close"], errors="coerce").ffill().clip(lower=1e-4)
        curr_price = float(close_s.iloc[-1])

        log_ret = np.log(close_s / close_s.shift(1).fillna(close_s.iloc[0])).fillna(0.0).clip(-0.35, 0.35)
        sigma_t = float(log_ret.ewm(span=20, min_periods=5).std(bias=False).iloc[-1] if len(log_ret) >= 5 else 0.015)
        if not np.isfinite(sigma_t) or sigma_t <= 0.0:
            sigma_t = 0.015
        sigma_t = float(np.clip(sigma_t, 0.005, 0.08))

        mat, names = self._compute_feature_matrix(work_df, market_df=market_df, macro_df=macro_df)
        if len(mat) < self.seq_len:
            pad_rows = np.repeat(mat[:1], self.seq_len - len(mat), axis=0) if len(mat) > 0 else np.zeros((self.seq_len, len(names)), dtype=np.float32)
            seq = np.vstack([pad_rows, mat])
        else:
            seq = mat[-self.seq_len :]

        seq_tensor = torch.from_numpy(seq).float().unsqueeze(0).to(self.device)
        with torch.no_grad():
            q_nn, trend_logits_nn, attn_nn, feat_imp_nn = self.model(seq_tensor)

        q_nn_np = q_nn[0].cpu().numpy()  # (H, 5): [q025, q10, q50, q90, q975] in vol-norm space
        p_nn = torch.softmax(trend_logits_nn[0], dim=-1).cpu().numpy()
        attn_weights = attn_nn[0, -20:].cpu().numpy().tolist()
        vsn_weights = feat_imp_nn[0].cpu().numpy()

        last_feat_row = mat[-1] if len(mat) > 0 else np.zeros(len(names), dtype=np.float32)

        # Combine with heterogeneous ensemble if available
        shap_pairs: Optional[List[Tuple[str, float]]] = None
        if self.ensemble_bundle is not None and len(last_feat_row) == len(self.ensemble_bundle.feature_names):
            try:
                ens_out = self.ensemble_bundle.predict_single(
                    x_row=last_feat_row,
                    nn_quantiles=q_nn_np,
                    nn_probs=p_nn,
                )
                q_comb = ens_out["quantiles"]  # (H, 5)
                p_comb = ens_out["trend_probs"]  # (3,)
                shap_pairs = ens_out.get("shap_importance")
            except Exception as exc:
                logger.warning(f"Ensemble inference fallback to TFT-Lite: {exc}")
                q_comb = q_nn_np
                p_comb = p_nn
        elif self.is_trained:
            q_comb = q_nn_np
            p_comb = p_nn
        else:
            # Untrained strict mathematical zero-drift Gaussian baseline (no fake alpha)
            z_base = np.zeros(self.horizon, dtype=np.float64)
            q_comb = np.column_stack([
                z_base - 1.96,
                z_base - 1.2816,
                z_base,
                z_base + 1.2816,
                z_base + 1.96,
            ])
            p_comb = np.array([0.25, 0.50, 0.25], dtype=np.float64)

        # Apply Conformalized Quantile Regression (CQR) calibration + convert to INR prices
        now_dt = datetime.now()
        if timeframe_secs is None or not np.isfinite(float(timeframe_secs)) or float(timeframe_secs) <= 0:
            timeframe_secs = 300
        timeframe_secs = int(timeframe_secs)
        step_delta = timedelta(days=1) if timeframe_secs >= 86400 else timedelta(seconds=max(60, int(timeframe_secs)))
        scale_tf = math.sqrt(max(1.0, float(timeframe_secs)) / 86400.0) if timeframe_secs < 86400 else 1.0

        trajectory: List[Dict[str, Any]] = []
        for idx in range(self.horizon):
            step = idx + 1
            q025, q10, q50, q90, q975 = [float(v) for v in q_comb[idx]]
            if self.cqr_calibrator is not None:
                q025, q10, q50, q90, q975 = self.cqr_calibrator.calibrate_quantiles(q025, q10, q50, q90, q975, step=step)

            # Enforce non-crossing monotonicity
            q10 = min(q10, q50)
            q90 = max(q90, q50)
            q025 = min(q025, q10)
            q975 = max(q975, q90)

            step_scale = sigma_t * math.sqrt(float(step)) * scale_tf
            base_p = curr_price * (1.0 + q50 * step_scale)
            lo80_p = curr_price * (1.0 + q10 * step_scale)
            hi80_p = curr_price * (1.0 + q90 * step_scale)
            lo95_p = curr_price * (1.0 + q025 * step_scale)
            hi95_p = curr_price * (1.0 + q975 * step_scale)

            # Ensure strictly positive & ordered INR prices
            lo95_p = max(0.01, min(lo95_p, lo80_p, base_p))
            lo80_p = max(0.01, min(lo80_p, base_p))
            hi80_p = max(base_p, hi80_p)
            hi95_p = max(hi80_p, hi95_p)

            bull_p = max(base_p, 0.5 * (base_p + hi80_p))
            bear_p = min(base_p, 0.5 * (base_p + lo80_p))
            # Without an explicit target the goal path is the base trajectory; the
            # response schema requires a numeric value for every point.
            goal_p = round(base_p, 2)
            if target_return_pct is not None:
                frac = float(step) / float(self.horizon)
                goal_p = round(curr_price * (1.0 + (float(target_return_pct) / 100.0) * frac), 2)

            ts_str = (now_dt + step_delta * step).strftime("%Y-%m-%d" if timeframe_secs >= 86400 else "%Y-%m-%d %H:%M")
            trajectory.append({
                "step": step,
                "timestamp": ts_str,
                "basePrice": round(base_p, 2),
                "upperConfidence80": round(hi80_p, 2),
                "lowerConfidence80": round(lo80_p, 2),
                "upperConfidence95": round(hi95_p, 2),
                "lowerConfidence95": round(lo95_p, 2),
                "bullishPrice": round(bull_p, 2),
                "bearishPrice": round(bear_p, 2),
                "goalPathPrice": goal_p,
            })

        last_pt = trajectory[-1]
        expected_drift_pct = round(((last_pt["basePrice"] - curr_price) / curr_price) * 100.0, 3)
        vol_env_pct = round(((last_pt["upperConfidence80"] - last_pt["lowerConfidence80"]) / (2.0 * curr_price)) * 100.0, 3)

        # Supervised Triple-Barrier Trend classification [BEARISH=0, SIDEWAYS=1, BULLISH=2]
        class_idx = int(np.argmax(p_comb))
        labels = ["BEARISH", "SIDEWAYS", "BULLISH"]
        dominant_trend = labels[class_idx]
        trend_conf = round(float(p_comb[class_idx]) * 100.0, 2)

        # Build feature importance from TreeSHAP or VSN gating
        feature_importance: List[Dict[str, Any]] = []
        if shap_pairs:
            total_w = sum(abs(v) for _, v in shap_pairs) or 1.0
            for feat_name, val in shap_pairs[:8]:
                feature_importance.append({
                    "feature": str(feat_name),
                    "weight": round(float(val), 6),
                    "importancePct": round((abs(float(val)) / total_w) * 100.0, 2),
                })
        else:
            order = np.argsort(vsn_weights)[::-1][:8]
            total_v = float(np.sum(vsn_weights[order])) or 1.0
            for i in order:
                w_val = float(vsn_weights[i])
                feature_importance.append({
                    "feature": str(names[i]) if i < len(names) else f"Feature_{i}",
                    "weight": round(w_val, 6),
                    "importancePct": round((w_val / total_v) * 100.0, 2),
                })

        attn_sum = sum(attn_weights) or 1.0
        norm_attn = [round(float(a) / attn_sum, 4) for a in attn_weights]

        return {
            "symbol": symbol.upper(),
            "currentPrice": round(curr_price, 2),
            "horizonBars": self.horizon,
            "dominantTrend": dominant_trend,
            "trendConfidence": trend_conf,
            "expectedDriftPct": expected_drift_pct,
            "volatilityEnvelopePct": vol_env_pct,
            "trajectory": trajectory,
            "featureImportance": feature_importance,
            "recentTemporalAttention": norm_attn,
            "timestamp": now_dt.isoformat(),
        }


deep_forecaster = DeepForecasterEngine(horizon=20)
forecaster_engine = deep_forecaster
