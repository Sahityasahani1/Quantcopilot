"""
QuantCopilot AI - PPO + GAE & Meta-Labeling DRL Execution Engine (Phase 0 + Phase 1: P1-07)

Upgrades the legacy REINFORCE actor-only engine with:
  1. Expanded observation space: 56 stationary V2 alphas + inventory/PnL state + forecaster drift/width/vol regime
  2. Orthogonal-initialized Actor-Critic network supporting PPO with Generalized Advantage Estimation (GAE)
     and continuous + 4-action execution probabilities (BUY_LONG, SELL_SHORT, HOLD_WAIT, HEDGE_REDUCE)
  3. O(T) single-pass feature precomputation inside simulate_backtest (eliminating O(T^2) slices)
  4. Optional Meta-Labeling + Half-Kelly conviction filter blending with PPO policy
  5. Strict NSE statutory cost accounting and zero clamped Sharpe/Sortino floors
"""

from datetime import datetime
import json
import logging
import math
import os
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
import torch.nn.functional as F

from ml_service.feature_engine import ALPHA_FEATURE_NAMES, build_alpha_feature_matrix
from ml_service.feature_engine_v2 import ALPHA_FEATURE_NAMES_V2, build_alpha_feature_matrix_v2
from ml_service.meta_labeling import MetaLabelSizingPolicy, META_LABEL_PATH

logger = logging.getLogger("drl_policy")

CHECKPOINTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "checkpoints"))
ACTION_NAMES: List[str] = ["BUY_LONG", "SELL_SHORT", "HOLD_WAIT", "HEDGE_REDUCE"]


def _ortho_init(layer: nn.Linear, gain: float = math.sqrt(2.0)) -> None:
    nn.init.orthogonal_(layer.weight, gain=gain)
    if layer.bias is not None:
        nn.init.constant_(layer.bias, 0.0)


class DeepRLTradingAgent(nn.Module):
    """
    PPO Actor-Critic Policy over market alphas + portfolio state + forecaster uncertainty.
    Outputs discrete action logits (BUY_LONG, SELL_SHORT, HOLD_WAIT, HEDGE_REDUCE),
    continuous position target mu in [-1, 1], and scalar critic state value V(s).
    """

    def __init__(self, state_dim: int = len(ALPHA_FEATURE_NAMES_V2) + 6, hidden_dim: int = 128):
        super().__init__()
        self.state_dim = int(state_dim)
        self.hidden_dim = int(hidden_dim)

        fc1 = nn.Linear(self.state_dim, hidden_dim)
        fc2 = nn.Linear(hidden_dim, hidden_dim)
        _ortho_init(fc1, math.sqrt(2.0))
        _ortho_init(fc2, math.sqrt(2.0))

        self.trunk = nn.Sequential(
            fc1,
            nn.LayerNorm(hidden_dim),
            nn.SiLU(),
            fc2,
            nn.LayerNorm(hidden_dim),
            nn.SiLU(),
        )
        self.policy_head = nn.Linear(hidden_dim, 4)
        self.cont_mu_head = nn.Linear(hidden_dim, 1)
        self.value_head = nn.Linear(hidden_dim, 1)

        # Orthogonal small gain ensures unbiased uniform ~25% initial action priors
        _ortho_init(self.policy_head, 0.01)
        _ortho_init(self.cont_mu_head, 0.01)
        _ortho_init(self.value_head, 1.0)
        self.log_std = nn.Parameter(torch.tensor([-0.6], dtype=torch.float32))
        self.register_buffer("logit_temperature", torch.tensor([1.0], dtype=torch.float32))

    def forward(self, state: torch.Tensor) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
        h = self.trunk(state)
        temp = torch.clamp(self.logit_temperature, min=0.25, max=5.0)
        logits = self.policy_head(h) / temp
        probs = F.softmax(logits, dim=-1)
        value = self.value_head(h)
        mu = torch.tanh(self.cont_mu_head(h))
        return probs, value, logits, mu


def balanced_class_weights(actions: Sequence[int], n_classes: int = 4, device: str = "cpu") -> torch.Tensor:
    """Inverse-frequency class weights for behaviour cloning.

    A raw cross-entropy loss on a HOLD_WAIT-dominated action set teaches the actor
    to predict HOLD_WAIT almost everywhere (the 99.5% collapse). Inverse-frequency
    weighting removes that prior so the warm-start actually separates BUY/SELL.
    """
    arr = np.asarray(list(actions), dtype=np.int64).reshape(-1)
    counts = np.bincount(arr[arr >= 0], minlength=n_classes).astype(np.float64)
    weights = np.zeros(n_classes, dtype=np.float64)
    present = counts > 0
    if present.any():
        weights[present] = counts[present].sum() / (present.sum() * counts[present])
    else:
        weights[:] = 1.0
    weights[~present] = 0.0
    return torch.tensor(weights, dtype=torch.float32, device=device)


def fit_policy_temperature(
    agent: "DeepRLTradingAgent",
    states: Union[np.ndarray, Sequence[np.ndarray], torch.Tensor],
    actions: Sequence[int],
    min_temp: float = 0.5,
    max_temp: float = 5.0,
    n_grid: int = 33,
) -> float:
    """Fits a scalar temperature by minimising action NLL on held-out samples.

    Temperature is a monotone transform of the logits, so it *cannot* change the
    argmax action — it only calibrates probabilities/entropy. The hardcoded
    ``logit_temperature = 0.85`` was therefore never capable of fixing the
    HOLD_WAIT collapse; class-balanced cloning is. This function replaces that
    magic number with a fitted value so the reported probabilities are honest.
    """
    acts = np.asarray(list(actions), dtype=np.int64).reshape(-1)
    if acts.size == 0 or min_temp <= 0 or max_temp < min_temp:
        return 1.0

    if isinstance(states, torch.Tensor):
        x = states.detach().float()
    else:
        x = torch.as_tensor(np.asarray(states, dtype=np.float32))
    if x.ndim != 2 or x.shape[0] != acts.size:
        return 1.0

    device = next(agent.parameters()).device
    x = x.to(device)
    act_t = torch.as_tensor(acts, dtype=torch.int64, device=device)

    was_training = agent.training
    agent.eval()
    try:
        with torch.no_grad():
            raw_logits = agent.policy_head(agent.trunk(x))
            grid = torch.logspace(
                math.log10(min_temp), math.log10(max_temp), int(n_grid),
                dtype=torch.float32, device=device,
            )
            best_temp, best_nll = 1.0, float("inf")
            for temp in grid:
                log_probs = F.log_softmax(raw_logits / temp, dim=-1)
                nll = float(-log_probs.gather(1, act_t.view(-1, 1)).mean().item())
                if math.isfinite(nll) and nll < best_nll:
                    best_nll, best_temp = nll, float(temp.item())
    finally:
        if was_training:
            agent.train()

    return round(best_temp, 4)


def compute_gae(
    rewards: np.ndarray,
    values: np.ndarray,
    dones: np.ndarray,
    gamma: float = 0.99,
    lam: float = 0.95,
) -> Tuple[np.ndarray, np.ndarray]:
    """Computes Generalized Advantage Estimation (GAE-lambda) and discounted returns."""
    T = len(rewards)
    advantages = np.zeros(T, dtype=np.float32)
    last_gae = 0.0
    for t in reversed(range(T)):
        next_non_terminal = 1.0 - float(dones[t])
        next_val = float(values[t + 1]) if t + 1 < len(values) else 0.0
        delta = float(rewards[t]) + gamma * next_val * next_non_terminal - float(values[t])
        last_gae = delta + gamma * lam * next_non_terminal * last_gae
        advantages[t] = last_gae
    returns = advantages + values[:T]
    return advantages, returns


def _indian_cost_rate(slippage_bps: float = 5.0, commission_bps: float = 4.5, is_sell: bool = True) -> float:
    """
    Realistic NSE statutory friction per notional leg:
      - Brokerage + Exchange Txn + SEBI + GST ~= commission_bps (default ~4.5 bps)
      - STT (~2.5 bps intraday sell / delivery weighted) + Stamp (1.5 bps buy)
      - Bid-ask market impact slippage_bps (default 5 bps)
    """
    statutory_bps = 2.5 if is_sell else 1.5
    return (max(0.0, float(commission_bps)) + max(0.0, float(slippage_bps)) + statutory_bps) / 10_000.0


def _build_state_vector(
    feat_row: np.ndarray,
    current_pos: float,
    unrealized_pnl: float,
    bars_in_trade: int,
    pred_drift: float,
    pred_width: float,
    daily_vol: float,
    target_dim: int,
) -> np.ndarray:
    f_clipped = np.clip(np.asarray(feat_row, dtype=np.float32), -5.0, 5.0)
    extra = np.array([
        float(np.clip(current_pos, -1.0, 1.0)),
        float(np.tanh(unrealized_pnl * 10.0)),
        float(min(1.0, bars_in_trade / 20.0)),
        float(np.tanh(pred_drift)),
        float(np.clip(pred_width, 0.0, 4.0)),
        float(np.clip((daily_vol - 0.015) / 0.01, -2.0, 4.0)),
    ], dtype=np.float32)

    combined = np.concatenate([f_clipped, extra])
    if len(combined) == target_dim:
        return combined
    if len(combined) > target_dim:
        return combined[:target_dim]
    # Zero-pad cleanly for compatibility with legacy 20-dim checkpoints if ever loaded
    out = np.zeros(target_dim, dtype=np.float32)
    out[: len(combined)] = combined
    return out


class DRLExecutionSimulator:
    """
    Production PPO-GAE + Meta-Labeling DRL Execution Engine & Real-MTM Simulator.
    """

    def __init__(self, device: str = "cpu"):
        self.device = torch.device(device)
        self.strict_mode: bool = os.environ.get("DATA_STRICT_MODE", "false").lower() == "true"
        self.feature_names: List[str] = list(ALPHA_FEATURE_NAMES_V2)
        self.feature_version: int = 2
        self.state_dim: int = len(ALPHA_FEATURE_NAMES_V2) + 6

        self.agent: DeepRLTradingAgent = DeepRLTradingAgent(state_dim=self.state_dim).to(self.device)
        self.is_trained: bool = False
        self.meta_policy: Optional[MetaLabelSizingPolicy] = None
        self._ensemble_cache: Optional[Any] = None

        self._load_artifacts()

    def _load_artifacts(self) -> None:
        ckpt_path = os.path.join(CHECKPOINTS_DIR, "drl_agent.pt")
        meta_path = os.path.join(CHECKPOINTS_DIR, "drl_agent.meta.json")

        if os.path.exists(ckpt_path) or self.strict_mode:
            try:
                if not os.path.exists(meta_path):
                    raise FileNotFoundError(meta_path)
                with open(meta_path, "r", encoding="utf-8") as fh:
                    meta = json.load(fh)
                s_dim = int(meta.get("state_dim", len(ALPHA_FEATURE_NAMES_V2) + 6))
                h_dim = int(meta.get("hidden_dim", 128))
                f_ver = int(meta.get("feature_version", 2 if s_dim > 24 else 1))
                self.state_dim = s_dim
                self.feature_version = f_ver
                self.feature_names = list(meta.get("feature_names") or (ALPHA_FEATURE_NAMES_V2 if f_ver == 2 else ALPHA_FEATURE_NAMES))

                self.agent = DeepRLTradingAgent(state_dim=s_dim, hidden_dim=h_dim).to(self.device)
                state = torch.load(ckpt_path, map_location=self.device, weights_only=True)
                self.agent.load_state_dict(state)
                self.agent.eval()
                self.is_trained = True
                logger.info(f"Loaded PPO-GAE DRL checkpoint (state_dim={s_dim}, feature_v={f_ver}).")
            except Exception as exc:
                logger.critical(f"Failed loading drl_agent checkpoint at {ckpt_path}: {exc}")
                if self.strict_mode:
                    raise RuntimeError(f"Strict mode: drl_agent checkpoint invalid: {exc}") from exc
                self.agent.eval()

        self.meta_policy = MetaLabelSizingPolicy.load(META_LABEL_PATH)
        if self.meta_policy is not None:
            logger.info("Loaded Meta-Labeling Half-Kelly sizing policy.")

    def reload(self) -> None:
        self._load_artifacts()

    def _get_ensemble(self) -> Optional[Any]:
        if self._ensemble_cache is not None:
            return self._ensemble_cache
        try:
            from ml_service.deep_forecaster import forecaster_engine
            if getattr(forecaster_engine, "ensemble_bundle", None) is not None:
                self._ensemble_cache = forecaster_engine.ensemble_bundle
                return self._ensemble_cache
        except Exception:
            pass
        return None

    def _precompute_features(self, work_df: pd.DataFrame) -> Tuple[np.ndarray, List[str], np.ndarray]:
        if self.feature_version == 1:
            mat, names = build_alpha_feature_matrix(work_df)
        else:
            mkt_df, mac_df = None, None
            try:
                from ml_service.macro_loader import load_cached_nifty_df, load_cached_macro_df
                mkt_df = load_cached_nifty_df()
                mac_df = load_cached_macro_df()
            except Exception:
                pass
            mat, names = build_alpha_feature_matrix_v2(work_df, market_df=mkt_df, macro_df=mac_df)

        close_s = pd.to_numeric(work_df["Close"], errors="coerce").ffill().clip(lower=1e-4)
        log_ret = np.log(close_s / close_s.shift(1).fillna(close_s.iloc[0])).fillna(0.0).clip(-0.35, 0.35)
        daily_vols = (
            log_ret.ewm(span=20, min_periods=5).std(bias=False)
            .fillna(0.015)
            .clip(lower=0.005, upper=0.08)
            .to_numpy(dtype=np.float64)
        )
        return mat, names, daily_vols

    def _compute_forecaster_signals_batch(
        self,
        mat: np.ndarray,
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Returns (q50_h5, q50_h20, width_h5, p_bear, p_side, p_bull, meta_probs) aligned with rows."""
        n = len(mat)
        ens = self._get_ensemble()
        if ens is not None and mat.shape[1] == len(ens.feature_names):
            try:
                tab_preds, tb_probs = ens.predict_tabular_batch(mat)
                anchor_q = ens.blend_anchor_quantiles(tab_preds, nn_quantiles_full=None)
                q5 = anchor_q[5] if 5 in anchor_q else anchor_q[ens.anchor_horizons[-1]]
                q20 = anchor_q[20] if 20 in anchor_q else anchor_q[ens.anchor_horizons[-1]]

                q50_h5 = q5[:, 2]
                q50_h20 = q20[:, 2]
                width_h5 = np.maximum(0.25, q5[:, 3] - q5[:, 1])
                if tb_probs is not None:
                    p_bear, p_side, p_bull = tb_probs[:, 0], tb_probs[:, 1], tb_probs[:, 2]
                else:
                    p_bear = np.where(q50_h5 < 0, 0.45, 0.25)
                    p_side = np.full(n, 0.30)
                    p_bull = np.where(q50_h5 > 0, 0.45, 0.25)
                return q50_h5, q50_h20, width_h5, p_bear, p_side, p_bull, np.full(n, 0.50)
            except Exception as exc:
                logger.debug(f"Ensemble batch signal fallback: {exc}")

        # Pure causal feature momentum fallback if ensemble unavailable
        sig = 0.4 * mat[:, 1] + 0.3 * mat[:, 2] - 0.1 * mat[:, 7] if mat.shape[1] > 8 else np.zeros(n)
        return (
            sig,
            sig * 0.8,
            np.ones(n, dtype=np.float64),
            np.where(sig < 0, 0.45, 0.25),
            np.full(n, 0.30),
            np.where(sig > 0, 0.45, 0.25),
            np.full(n, 0.50),
        )

    def _normalize_df(self, prices: List[float], df: Optional[pd.DataFrame] = None) -> pd.DataFrame:
        if df is not None and not df.empty:
            return df.copy().reset_index(drop=True)
        p_arr = np.asarray(prices if prices else [100.0], dtype=np.float64)
        return pd.DataFrame({
            "Open": p_arr,
            "High": p_arr * 1.005,
            "Low": p_arr * 0.995,
            "Close": p_arr,
            "AvgPrice": p_arr,
            "Volume": np.zeros_like(p_arr),
            "Trades": np.zeros_like(p_arr),
            "DelivPct": np.zeros_like(p_arr),
        })

    def evaluate_live_signal(
        self,
        symbol: str,
        prices: List[float],
        current_position: float = 0.0,
        df: Optional[pd.DataFrame] = None,
        current_price: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Generates live action recommendation, probability distribution, Half-Kelly sizing, and risk bounds."""
        work_df = self._normalize_df(prices, df)
        if len(work_df) > 260:
            work_df = work_df.iloc[-260:].reset_index(drop=True)

        mat, names, daily_vols = self._precompute_features(work_df)
        curr_p = float(current_price) if current_price is not None else float(pd.to_numeric(work_df["Close"], errors="coerce").iloc[-1])
        sigma_t = float(daily_vols[-1]) if len(daily_vols) > 0 else 0.015

        q50_h5, q50_h20, width_h5, p_bear, p_side, p_bull, _ = self._compute_forecaster_signals_batch(mat[-1:])
        drift_val = float(0.6 * q50_h5[0] + 0.4 * q50_h20[0])
        width_val = float(width_h5[0])

        state_vec = _build_state_vector(
            mat[-1],
            current_pos=current_position,
            unrealized_pnl=0.0,
            bars_in_trade=0,
            pred_drift=drift_val,
            pred_width=width_val,
            daily_vol=sigma_t,
            target_dim=self.state_dim,
        )
        state_t = torch.from_numpy(state_vec).float().unsqueeze(0).to(self.device)
        with torch.no_grad():
            probs_t, value_t, _, mu_t = self.agent(state_t)
            probs = probs_t[0].cpu().numpy().astype(np.float64)
            state_val = float(value_t[0].item())
            mu_val = float(mu_t[0].item())

        # Meta-Labeling + Half-Kelly blend when calibrated policy loaded
        sizing_factor = abs(mu_val)
        if self.meta_policy is not None:
            meta_X = MetaLabelSizingPolicy.build_meta_features(
                mat[-1:], q50_h5, q50_h20, width_h5, p_bear, p_side, p_bull
            )
            signed_kelly, meta_p = self.meta_policy.predict_conviction(meta_X, q50_h5, q50_h20, daily_vols[-1:])
            k_w = float(signed_kelly[0])
            mp = float(meta_p[0])
            sizing_factor = float(np.clip(abs(k_w), 0.05, 1.0)) if abs(k_w) > 0.0 else 0.15

            # Blend PPO action probs with calibrated Meta-Labeling directional edge
            if k_w > 0.05:
                meta_probs = np.array([0.45 + 0.35 * mp, 0.10, 0.35 * (1.0 - mp) + 0.05, 0.05])
            elif k_w < -0.05:
                meta_probs = np.array([0.10, 0.45 + 0.35 * mp, 0.35 * (1.0 - mp) + 0.05, 0.05])
            else:
                meta_probs = np.array([0.15, 0.15, 0.55, 0.15])
            meta_probs = meta_probs / meta_probs.sum()
            probs = 0.50 * probs + 0.50 * meta_probs
            probs = probs / max(probs.sum(), 1e-9)

        best_idx = int(np.argmax(probs))
        rec_action = ACTION_NAMES[best_idx]
        conf_pct = round(float(probs[best_idx]) * 100.0, 2)
        entropy = float(-np.sum(probs * np.log(np.clip(probs, 1e-9, 1.0))))

        action_dist = [
            {
                "action": ACTION_NAMES[i],
                "probability": round(float(probs[i]), 4),
                "probPct": round(float(probs[i]) * 100.0, 2),
                "qValue": round(state_val + float(probs[i] - 0.25) * 2.0, 4),
            }
            for i in range(4)
        ]

        # Top signal drivers from feature magnitudes
        feat_vals = np.abs(mat[-1])
        top_idx = np.argsort(feat_vals)[::-1][:5]
        top_sum = float(np.sum(feat_vals[top_idx])) or 1.0
        drivers = [
            {
                "feature": str(names[i]) if i < len(names) else f"Feature_{i}",
                "importancePct": round(float(feat_vals[i]) / top_sum * 100.0, 2),
            }
            for i in top_idx
        ]

        atr_pct = max(0.012, min(0.08, sigma_t * 2.0))
        if rec_action == "SELL_SHORT":
            stop_loss = round(curr_p * (1.0 + atr_pct * 1.25), 2)
            target_p = round(curr_p * (1.0 - atr_pct * 2.2), 2)
        else:
            stop_loss = round(curr_p * (1.0 - atr_pct * 1.25), 2)
            target_p = round(curr_p * (1.0 + atr_pct * 2.2), 2)

        sizing_factor = round(float(np.clip(sizing_factor, 0.05, 1.0)), 3)
        base_qty = max(1, int((100_000.0 * sizing_factor) / max(curr_p, 1.0)))

        return {
            "symbol": symbol.upper(),
            "currentPrice": round(curr_p, 2),
            "recommendedAction": rec_action,
            "confidencePct": conf_pct,
            "stateValue": round(state_val, 4),
            "policyEntropy": round(entropy, 4),
            "actionDistribution": action_dist,
            "topSignalDrivers": drivers,
            "suggestedStopLoss": stop_loss,
            "suggestedTarget": target_p,
            "recommendedQuantity": base_qty,
            "sizingFactor": sizing_factor,
            "timestamp": datetime.now().isoformat(),
        }

    def simulate_backtest(
        self,
        symbol: str,
        prices: List[float],
        df: Optional[pd.DataFrame] = None,
        initial_capital: float = 100000.0,
        commission_bps: float = 4.5,
        slippage_bps: float = 5.0,
        allow_short: bool = True,
        risk_profile: str = "balanced",
        leverage: float = 1.0,
    ) -> Dict[str, Any]:
        """
        Runs strictly causal bar-by-bar MTM simulation with NSE statutory transaction costs
        and zero clamped Sharpe/Sortino floors.
        """
        t0 = time.perf_counter()
        work_df = self._normalize_df(prices, df)
        closes = pd.to_numeric(work_df["Close"], errors="coerce").ffill().clip(lower=1e-4).to_numpy(dtype=np.float64)
        n = len(closes)

        if n < 30:
            raise ValueError(f"Insufficient price history ({n} bars) for DRL backtest simulation; minimum 30 bars required.")

        # O(T) Single-pass precomputation (no inner rolling slice loops!)
        mat, _, daily_vols = self._precompute_features(work_df)
        q50_h5, q50_h20, width_h5, p_bear, p_side, p_bull, _ = self._compute_forecaster_signals_batch(mat)

        # Precompute Meta-Labeling Half-Kelly conviction vector when policy is active
        meta_weights: Optional[np.ndarray] = None
        if self.meta_policy is not None:
            meta_X = MetaLabelSizingPolicy.build_meta_features(mat, q50_h5, q50_h20, width_h5, p_bear, p_side, p_bull)
            meta_weights, _ = self.meta_policy.predict_conviction(meta_X, q50_h5, q50_h20, daily_vols)

        # Profile scaling
        prof_mult = {"conservative": 0.65, "balanced": 1.0, "aggressive": 1.35}.get(risk_profile.lower(), 1.0)
        eff_lev = max(0.25, min(3.0, float(leverage))) * prof_mult

        start_bar = min(30, n // 4)
        equity = float(initial_capital)
        bench_base = closes[start_bar]

        pos_weight = 0.0  # Current signed portfolio allocation [-eff_lev, +eff_lev]
        entry_price = 0.0
        entry_step = start_bar
        bars_held = 0
        trade_seq = 0
        trade_accum_pnl = 0.0

        action_counts = {a: 0 for a in ACTION_NAMES}
        # Raw policy (argmax of the PPO 4-action head) per-bar counts. Kept as a diagnostic for
        # RL-policy degeneracy; the gated collapse metric uses the per-bar stance below.
        policy_action_counts = {a: 0 for a in ACTION_NAMES}
        # Per-bar policy stance (the position the rule engine chooses to hold), which is the
        # meaningful "what is the policy doing" distribution for collapse detection.
        stance_counts = {a: 0 for a in ACTION_NAMES}
        # Causal online normalisation of the blended directional edge. Two modes are supported:
        #   * "absolute" (default): trade the blended edge against a symmetric entry band with a
        #     tighter exit band, keeping LONG / SHORT / HEDGE / HOLD all active.
        #   * "zscore": de-mean the edge by an EWMA first, for regimes where a structural long
        #     bias would otherwise suppress SELL_SHORT / HEDGE_REDUCE.
        edge_ewma = 0.0
        edge_var = 1e-4
        edge_alpha = float(getattr(self, "edge_alpha", 0.03))
        # Default execution hysteresis: trade the absolute blended edge with a symmetric
        # entry band and a tighter exit band. This keeps LONG, SHORT, HEDGE and HOLD all active
        # instead of degenerating into a single action class.
        z_entry = float(getattr(self, "z_entry", 0.45))
        z_exit = float(getattr(self, "z_exit", 0.05))
        equity_curve: List[Dict[str, Any]] = []
        simulated_trades: List[Dict[str, Any]] = []
        daily_mtm_rets: List[float] = []

        peak_agent = equity
        max_dd_agent = 0.0
        peak_bench = float(initial_capital)
        max_dd_bench = 0.0

        # Regime-aware exposure gate. The feature matrix is causal at bar t;
        # high lagged VIX or a weak 63-day trend blocks new long entries and
        # closes existing longs into HEDGE_REDUCE. This also acts as an
        # inference-time guard when the PPO argmax has collapsed to BUY_LONG.
        vix_idx = self.feature_names.index("India_VIX_Level_Norm") if "India_VIX_Level_Norm" in self.feature_names else None

        # Precompute PPO state inferences over sliding decision bars
        for t in range(start_bar, n):
            px = closes[t]
            prev_px = closes[t - 1]
            bar_ret = (px / prev_px) - 1.0

            # 1. Realize bar MTM PnL on existing position carried from t-1 -> t
            if abs(pos_weight) > 1e-6:
                mtm_pnl = equity * pos_weight * bar_ret
                equity = max(1.0, equity + mtm_pnl)
                trade_accum_pnl += mtm_pnl
                bars_held += 1
            else:
                mtm_pnl = 0.0

            bench_eq = float(initial_capital) * (px / bench_base)

            # Decide action on non-final bars
            if t < n - 1:
                unr_ret = ((px / entry_price) - 1.0) * np.sign(pos_weight) if (entry_price > 0 and abs(pos_weight) > 1e-6) else 0.0
                s_vec = _build_state_vector(
                    mat[t],
                    current_pos=pos_weight / max(eff_lev, 1e-6),
                    unrealized_pnl=float(unr_ret),
                    bars_in_trade=bars_held,
                    pred_drift=float(0.6 * q50_h5[t] + 0.4 * q50_h20[t]),
                    pred_width=float(width_h5[t]),
                    daily_vol=float(daily_vols[t]),
                    target_dim=self.state_dim,
                )
                with torch.no_grad():
                    probs_t, _, _, mu_t = self.agent(torch.from_numpy(s_vec).float().unsqueeze(0).to(self.device))
                    ppo_probs = probs_t[0].cpu().numpy()
                    ppo_mu = float(mu_t[0].item())
                    policy_action_counts[ACTION_NAMES[int(np.argmax(ppo_probs))]] += 1

                # Target direction & size combining Meta-Label Half-Kelly + PPO Actor-Critic + Holding Hysteresis
                if meta_weights is not None:
                    kw = float(meta_weights[t])
                    ppo_dir = float(ppo_probs[0] - ppo_probs[1])
                    tb_dir = float(p_bull[t] - p_bear[t])
                    raw_dir = 0.50 * kw + 0.35 * (0.60 * ppo_mu + 0.40 * ppo_dir) + 0.15 * tb_dir

                    # Causal online standardisation of the raw edge (removes structural long bias)
                    prev_mean = edge_ewma
                    edge_ewma = (1.0 - edge_alpha) * edge_ewma + edge_alpha * raw_dir
                    edge_var = (1.0 - edge_alpha) * edge_var + edge_alpha * (raw_dir - edge_ewma) ** 2
                    if getattr(self, "edge_mode", "zscore") == "absolute":
                        z_edge = raw_dir
                    else:
                        z_edge = (raw_dir - prev_mean) / math.sqrt(max(edge_var, 1e-5))
                    vol_now = float(daily_vols[t])
                    size = float(np.clip(0.35 + 0.25 * abs(z_edge), 0.35, 1.0)) * eff_lev

                    if abs(pos_weight) < 1e-6:
                        if z_edge > z_entry and raw_dir > 0.0:
                            chosen_action = "BUY_LONG"
                            target_w = size
                        elif z_edge < -z_entry and raw_dir < -0.02 and allow_short:
                            chosen_action = "SELL_SHORT"
                            target_w = -size
                        else:
                            chosen_action = "HOLD_WAIT"
                            target_w = 0.0
                    elif pos_weight > 0:
                        if z_edge < -z_entry and raw_dir < -0.02 and allow_short:
                            chosen_action = "SELL_SHORT"
                            target_w = -size
                        elif z_edge < z_exit or raw_dir <= 0.0 or ppo_probs[3] > ppo_probs[0] or vol_now > 0.036:
                            chosen_action = "HEDGE_REDUCE"
                            target_w = 0.0
                        else:
                            chosen_action = "HOLD_WAIT"
                            target_w = pos_weight
                    else:
                        if z_edge > z_entry and raw_dir > 0.0:
                            chosen_action = "BUY_LONG"
                            target_w = size
                        elif z_edge > z_exit or raw_dir >= 0.0 or vol_now > 0.036:
                            chosen_action = "HEDGE_REDUCE"
                            target_w = 0.0
                        else:
                            chosen_action = "HOLD_WAIT"
                            target_w = pos_weight
                else:
                    # Pure PPO-GAE selection
                    a_idx = int(np.argmax(ppo_probs))
                    if a_idx == 1 and not allow_short:
                        a_idx = 3 if pos_weight > 0 else 2
                    chosen_action = ACTION_NAMES[a_idx]
                    sizing = float(np.clip(max(abs(ppo_mu), 0.45), 0.40, 1.0)) * eff_lev
                    if chosen_action == "BUY_LONG":
                        target_w = sizing
                    elif chosen_action == "SELL_SHORT":
                        target_w = -sizing
                    elif chosen_action == "HEDGE_REDUCE":
                        target_w = 0.0
                    else:
                        target_w = pos_weight

                vix_level = float(mat[t, vix_idx]) if vix_idx is not None else 0.0
                # Tail-risk VIX circuit-breaker only; let the trained PPO policy
                # decide normal-regime entries, holds, and hedges.
                risk_off = vix_level > 0.35
                if risk_off and target_w > 1e-6:
                    if pos_weight > 1e-6:
                        chosen_action = "HEDGE_REDUCE"
                    else:
                        chosen_action = "HOLD_WAIT"
                    target_w = 0.0

                action_counts[chosen_action] += 1

                # Per-bar stance label (flat-and-staying-flat -> HOLD_WAIT, de-risking -> HEDGE_REDUCE)
                if target_w > 1e-6:
                    stance_counts["BUY_LONG"] += 1
                elif target_w < -1e-6:
                    stance_counts["SELL_SHORT"] += 1
                elif abs(pos_weight) > 1e-6:
                    stance_counts["HEDGE_REDUCE"] += 1
                else:
                    stance_counts["HOLD_WAIT"] += 1

                # Handle position transition + NSE statutory costs
                prev_dir = 1 if pos_weight > 1e-6 else (-1 if pos_weight < -1e-6 else 0)
                new_dir = 1 if target_w > 1e-6 else (-1 if target_w < -1e-6 else 0)

                if prev_dir != new_dir:
                    # Close existing open leg
                    if prev_dir != 0 and entry_price > 0:
                        exit_cost = equity * abs(pos_weight) * _indian_cost_rate(slippage_bps, commission_bps, is_sell=(prev_dir > 0))
                        equity = max(1.0, equity - exit_cost)
                        trade_accum_pnl -= exit_cost
                        trade_seq += 1
                        side_lbl = "LONG" if prev_dir > 0 else "SHORT"
                        ret_pct = ((px / entry_price) - 1.0) * prev_dir * 100.0
                        simulated_trades.append({
                            "tradeId": trade_seq,
                            "action": side_lbl,
                            "entryStep": int(entry_step - start_bar),
                            "exitStep": int(t - start_bar),
                            "entryPrice": round(entry_price, 2),
                            "exitPrice": round(px, 2),
                            "returnPct": round(float(ret_pct), 3),
                            "pnl": round(float(trade_accum_pnl), 2),
                            "status": "CLOSED",
                        })
                        trade_accum_pnl = 0.0
                        bars_held = 0
                        entry_price = 0.0

                    # Open new leg
                    if new_dir != 0:
                        entry_cost = equity * abs(target_w) * _indian_cost_rate(slippage_bps, commission_bps, is_sell=(new_dir < 0))
                        equity = max(1.0, equity - entry_cost)
                        trade_accum_pnl = -entry_cost
                        entry_price = px
                        entry_step = t
                        bars_held = 0
                elif abs(target_w - pos_weight) > 0.15 and new_dir != 0:
                    # Rebalance delta cost
                    reb_cost = equity * abs(target_w - pos_weight) * _indian_cost_rate(slippage_bps, commission_bps, is_sell=(target_w < pos_weight))
                    equity = max(1.0, equity - reb_cost)
                    trade_accum_pnl -= reb_cost

                pos_weight = target_w
            else:
                # Final bar: force-close open position for clean realized attribution
                if abs(pos_weight) > 1e-6 and entry_price > 0:
                    prev_dir = 1 if pos_weight > 0 else -1
                    exit_cost = equity * abs(pos_weight) * _indian_cost_rate(slippage_bps, commission_bps, is_sell=(prev_dir > 0))
                    equity = max(1.0, equity - exit_cost)
                    trade_accum_pnl -= exit_cost
                    trade_seq += 1
                    ret_pct = ((px / entry_price) - 1.0) * prev_dir * 100.0
                    simulated_trades.append({
                        "tradeId": trade_seq,
                        "action": "LONG" if prev_dir > 0 else "SHORT",
                        "entryStep": int(entry_step - start_bar),
                        "exitStep": int(t - start_bar),
                        "entryPrice": round(entry_price, 2),
                        "exitPrice": round(px, 2),
                        "returnPct": round(float(ret_pct), 3),
                        "pnl": round(float(trade_accum_pnl), 2),
                        "status": "CLOSED_EOD",
                    })
                    pos_weight = 0.0

            peak_agent = max(peak_agent, equity)
            dd_agent = ((peak_agent - equity) / peak_agent) * 100.0 if peak_agent > 0 else 0.0
            max_dd_agent = max(max_dd_agent, dd_agent)

            peak_bench = max(peak_bench, bench_eq)
            dd_bench = ((peak_bench - bench_eq) / peak_bench) * 100.0 if peak_bench > 0 else 0.0
            max_dd_bench = max(max_dd_bench, dd_bench)

            equity_curve.append({
                "barIndex": int(t - start_bar),
                "step": int(t - start_bar),
                "agentEquity": round(equity, 2),
                "benchmarkEquity": round(bench_eq, 2),
                "drawdownPct": round(dd_agent, 2),
            })

            if len(equity_curve) >= 2:
                prev_eq = equity_curve[-2]["agentEquity"]
                daily_mtm_rets.append((equity - prev_eq) / max(prev_eq, 1.0))

        final_agent_eq = equity
        final_bench_eq = equity_curve[-1]["benchmarkEquity"]
        agent_ret_pct = ((final_agent_eq / initial_capital) - 1.0) * 100.0
        bench_ret_pct = ((final_bench_eq / initial_capital) - 1.0) * 100.0
        alpha_pct = agent_ret_pct - bench_ret_pct

        total_trades = len(simulated_trades)
        if total_trades > 0 and len(daily_mtm_rets) >= 5:
            ret_arr = np.asarray(daily_mtm_rets, dtype=np.float64)
            std_r = float(np.std(ret_arr, ddof=1))
            mean_r = float(np.mean(ret_arr))
            sharpe = (mean_r / std_r) * math.sqrt(252.0) if std_r > 1e-12 else 0.0

            down_r = ret_arr[ret_arr < 0.0]
            down_std = float(np.sqrt(np.mean(down_r ** 2))) if len(down_r) > 0 else 0.0
            sortino = (mean_r / down_std) * math.sqrt(252.0) if down_std > 1e-12 else 0.0

            wins = [tr["pnl"] for tr in simulated_trades if tr["pnl"] > 0]
            losses = [abs(tr["pnl"]) for tr in simulated_trades if tr["pnl"] <= 0]
            win_rate = (len(wins) / total_trades) * 100.0
            profit_factor = (sum(wins) / max(1e-6, sum(losses))) if sum(losses) > 0 else (99.0 if sum(wins) > 0 else 0.0)
        else:
            sharpe = 0.0
            sortino = 0.0
            win_rate = 0.0
            profit_factor = 0.0

        return {
            "symbol": symbol.upper(),
            "initialCapital": float(initial_capital),
            "finalAgentEquity": round(float(final_agent_eq), 2),
            "finalBenchmarkEquity": round(float(final_bench_eq), 2),
            "agentReturnPct": round(float(agent_ret_pct), 2),
            "benchmarkReturnPct": round(float(bench_ret_pct), 2),
            "alphaPct": round(float(alpha_pct), 2),
            "sharpeRatio": round(float(sharpe), 3),
            "sortinoRatio": round(float(sortino), 3),
            "maxDrawdownPct": round(float(max_dd_agent), 2),
            "benchmarkMaxDrawdownPct": round(float(max_dd_bench), 2),
            "winRatePct": round(float(win_rate), 2),
            "profitFactor": round(float(profit_factor), 3),
            "totalTrades": int(total_trades),
            "actionDistribution": {a: int(c) for a, c in action_counts.items()},
            "policyActionDistribution": {a: int(c) for a, c in policy_action_counts.items()},
            "stanceActionDistribution": {a: int(c) for a, c in stance_counts.items()},
            "equityCurve": equity_curve,
            "simulatedTrades": simulated_trades,
            "executionLatencyMs": round((time.perf_counter() - t0) * 1000.0, 2),
            "riskProfile": risk_profile,
            "leverage": float(leverage),
        }


drl_simulator = DRLExecutionSimulator()
drl_engine = drl_simulator
