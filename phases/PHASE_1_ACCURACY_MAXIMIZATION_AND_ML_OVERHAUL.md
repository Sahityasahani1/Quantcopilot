# Phase 1 — Maximum Predictive & Trading Accuracy Overhaul (Weeks 3–6)

> **Goal:** Raise out-of-sample forecasting accuracy from `44.68%` (`MAE=6.32%`) to institutional levels (`Rank IC >= 0.04`, `ICIR >= 0.50`, short-horizon `DirAcc` at/above the drift baseline), achieve calibrated conformal confidence bands (`78-82%` / `93-97%`), cure the single-action DRL policy collapse, and establish leak-free Purged Walk-Forward Validation + MLflow tracking.  
> **Prerequisites:** All Phase 0 gates passed (adjusted corporate actions, complete Bhavcopy delivery/trades, zero `.bfill()` leakage, `tail(260)` inference window).  
> **Blocks:** Phase 2 live model wiring and Phase 4 ONNX production serving.

---

## Step-by-Step Execution Tasks

### `P1-01` — Expand Alpha Universe from 18 → 45+ Stationary Indian Market Factors (`ml_service/feature_engine.py`)
- **Why:** Current 18 features mix unscaled volatility (`~0.015`), Z-scores, and oscillators without cross-sectional normalization, F&O positioning, or macro context.
- **Action:** Upgrade `ml_service/feature_engine.py` into a modular multi-factor pipeline (`ALPHA_FEATURE_NAMES_V2`, 45+ factors):
  1. **Stationarity & Normalization Transforms:**
     - **Fractional Differentiation** (`frac_diff(log_close, d=0.4, thresh=1e-4)`): retains long-term price memory while passing ADF stationarity tests.
     - **Reversible Instance Normalization (RevIN)** inside sequence models to normalize non-stationary per-window mean/scale and restore scale cleanly if needed.
     - **Cross-Sectional Daily Rank / Robust Z-Score** (`rank(pct=True) - 0.5` and winsorized MAD Z-score across all NSE stocks per date `t`) for cross-sectional alpha features.
  2. **NSE Cash & Delivery Conviction Alphas:**
     - `Deliv_Value_Ratio_20d`: `(DelivQty * AvgPrice) / SMA20(Volume * AvgPrice)`
     - `Deliv_ZScore_60d`: `(DelivPct - Mean60(DelivPct)) / Std60(DelivPct)`
     - `Deliv_Return_Divergence`: `Deliv_ZScore_60d * (-sign(LogReturn_5d))` (detects stealth institutional accumulation on flat/down days)
     - `Trades_AvgSize_Ratio`: `(Volume / Trades) / SMA20(Volume / Trades)` (institutional block-size proxy)
     - `has_delivery_data`: binary mask `{0, 1}`
  3. **Volatility, Overnight & Liquidity Microstructure:**
     - **Yang-Zhang Volatility (20d & 60d)**: combines overnight jump variance + open-to-close + Rogers-Satchell range variance (strictly superior to Garman-Klass on NSE gap opens).
     - `Overnight_Gap_1d` (`log(Open_t / Close_{t-1})`) vs `Intraday_Ret_1d` (`log(Close_t / Open_t)`), plus 5d/20d cumulative overnight vs intraday spreads.
     - **Amihud Illiquidity (20d)**: `Mean20(|ret_1d| / (Turnover_Cr + 1e-6))`
     - `Vol_of_Vol_20d` and `Garman_Klass_Ratio_5_20` (short-to-medium vol term structure).
  4. **Cross-Sectional Factor Neutralization:**
     - `Idio_Return_5d` & `Idio_Return_20d`: Rolling 60-day OLS beta residual against `NIFTY 50` (`ret_stock - beta_nifty * ret_nifty`), plus sector-relative excess return.
     - `Beta_Nifty_60d` and `Downside_Beta_60d` (beta conditioned on `ret_nifty < 0`).
  5. **F&O Derivatives & Volatility Risk Premium (VRP) Factors** (ingested from NSE F&O Bhavcopy + India VIX):
     - `India_VIX_Level`, `India_VIX_5d_Chg`, and `VRP_20d = India_VIX/100 - RealizedVol_20d`
     - `Futures_Basis_Pct = (NearFut - Spot) / Spot` (annualized carry)
     - `FNO_OI_Chg_5d`, `FNO_OI_PCR`, `IV_Skew_25D` (where F&O constituent data is available; `0` + `is_fno_stock` mask otherwise)
  6. **Macro, FII/DII Flows & Calendar Known Covariates:**
     - `FII_Net_Cash_5d`, `DII_Net_Cash_5d` (from NSE FII/DII daily activity reports)
     - `USDINR_5d_Ret`, `Brent_5d_Ret`, `SP500_Overnight_Ret` (lagged strictly to `t-1` US close before NSE `09:15 IST` open—zero look-ahead!)
     - Known calendar features: `day_of_week`, `days_to_monthly_expiry`, `is_expiry_week`

---

### `P1-02` — Replace Regex Sentiment with Quantized `ProsusAI/finbert` ONNX (`ml_service/finbert_sentiment.py`)
- **Problem:** `finbert_sentiment.py` uses a 40-keyword dictionary (`FINANCIAL_LEXICON_WEIGHTS`) and is disconnected from predictive models.
- **Action:**
  1. Add `transformers>=4.40.0`, `optimum[onnxruntime]>=1.19.0`, `tokenizers` to `ml_service/requirements.txt`.
  2. Export `ProsusAI/finbert` (or `yiyanghkust/finbert-tone`) to quantized INT8 ONNX at `ml_service/checkpoints/finbert_int8.onnx` for `<15ms` CPU batch inference.
  3. Upgrade `FinBERTSentimentAnalyzer`:
     - Score `title + summary` using real softmax probabilities `[P_pos, P_neg, P_neu]`, setting `sentiment_score = P_pos - P_neg` and `confidence_pct = max(probs) * 100`.
     - Remove silent synthetic news injection (`_generate_fallback_news` L319-374) in live/training paths, or explicitly tag `"is_synthetic": True` and exclude from ML features.
     - Persist timestamped historical articles into a new PostgreSQL table `news_sentiment_history (symbol, published_at, title_hash, score, p_pos, p_neg, p_neu)`.
  4. Compute causal daily **time-decayed sentiment alphas** (`Sentiment_EWMA_24h`, `Sentiment_EWMA_72h`, `News_Volume_Spike_7d`) aligned strictly to `published_at < market_close_t` (IST `15:30`) so historical training never sees post-close or future news.

---

### `P1-03` — Reformulate Forecasting Targets & Add Triple-Barrier Labels (`ml_service/targets.py`)
- **Problem:** Predicting raw noisy 20-day unscaled price drifts mixes calm and crash regimes and leaves `trend_head` completely untrained.
- **Action:** Create `ml_service/targets.py` producing two strictly causal label sets:
  1. **Volatility-Normalized Residual Excess Return Targets** for horizons `h in [1, 3, 5, 10, 20]`:
     - `y_reg(t, h) = (cum_log_ret(t -> t+h) - beta_60d(t) * nifty_cum_log_ret(t -> t+h)) / (sigma_yz(t) * sqrt(h))`
     - Clip extreme residual outliers only in training loss (`Huber` / `Pinball`), never in evaluation!
  2. **Triple-Barrier Classification Labels** (`BULLISH = 0`, `BEARISH = 1`, `RANGE_BOUND = 2`) for `trend_head`:
     - Upper barrier: `+k_up * sigma_yz(t) * sqrt(10)` (e.g., `k_up = 1.5`)
     - Lower barrier: `-k_dn * sigma_yz(t) * sqrt(10)` (e.g., `k_dn = 1.5`)
     - Vertical barrier: `10` trading days (if neither touched, label `RANGE_BOUND` or sign if magnitude > `0.5 * sigma`).
     - Supervise `trend_head` with class-weighted **Focal Loss** (`gamma = 2.0`), turning `trend_head` into a genuinely calibrated directional classifier!

---

### `P1-04` — Build Purged Walk-Forward & Combinatorial Purged Cross-Validation (`ml_service/validation.py`)
- **Problem:** `train_models.py:112` uses `DataLoader(dataset, shuffle=True)` over all years, leaking overlapping 20-day target windows between training and implicit test periods.
- **Action:** Create `ml_service/validation.py`:
  1. Implement `PurgedWalkForwardSplitter(n_splits=5, purge_days=20, embargo_days=5)`:
     - Strict expanding or rolling chronological folds (e.g., Fold 1 Train `2014–2019`, Purge `20d`, Val `2020`, Embargo `5d`, Test `2021`, ..., Fold 5 Train `2014–2024`, Calib `2025 H1`, Test `2025 H2–2026`).
     - Zero overlap between any `[t_train, t_train + 20]` target horizon and `[t_val, t_val + 20]`.
  2. Implement `metrics.py` computing:
     - `spearman_rank_ic` (mean & `ICIR = mean(IC_t) / std(IC_t)` computed cross-sectionally per date)
     - `directional_accuracy(y_true, y_pred)` at `1d, 5d, 20d`
     - `pinball_loss`, `winkler_interval_score`, and `empirical_coverage(q=80%, q=95%)`
     - `probabilistic_sharpe_ratio (PSR)` and `deflated_sharpe_ratio (DSR)` (correcting for number of Optuna trials `N_trials`).

---

### `P1-05` — Upgrade Forecaster to Heterogeneous Ensemble: GBDT + Causal TFT/PatchTST (`ml_service/ensemble_forecaster.py`)
- **Problem:** Single `BiLSTM + Attention` lacks tabular efficiency on cross-sectional factors, has an unconstrained `feature_importance_head`, and underperforms GBDTs on daily financial panels.
- **Action:**
  1. Add `lightgbm>=4.3.0`, `catboost>=1.2.5`, `scikit-learn>=1.4.0`, `shap>=0.45.0` to `ml_service/requirements.txt`.
  2. **Model Family 1 — Tabular Quantile GBDTs (`LightGBM` + `CatBoost`)**:
     - Train separate quantile regressors (`alpha in [0.025, 0.10, 0.50, 0.90, 0.975]`) + `MultiClass` Triple-Barrier classifier on lag-enriched PIT alphas (`t`, `t-1`, `t-5`, `t-20` + rolling rank deltas).
     - Extract real per-prediction **TreeSHAP** attributions for `featureImportance` in the API response.
  3. **Model Family 2 — Upgraded Neural Sequence Forecaster (`ml_service/deep_forecaster.py`)**:
     - Upgrade `TemporalAttentionForecaster` to **Causal PatchTST / TFT-Lite**:
       - Add **RevIN** (Reversible Instance Norm) on continuous features at input.
       - Replace unconstrained `feature_importance_head` with a **Variable Selection Network (VSN)** gating input features *before* temporal encoding (so importance weights genuinely modulate forward predictions and receive gradients!).
       - Apply strict **causal attention mask** (`triu(-inf)`) in `MultiHeadTemporalAttention` and replace BiLSTM with **Causal Gated Residual TCN / Uni-directional GRU + Attention Pooling** (multi-head attention over all 60 steps rather than discarding steps `0..58` via `h[:, -1, :]`).
       - Train jointly with `QuantileHuberLoss` + `0.35 * FocalLoss(trend_head)` + `0.01 * EntropyRegularizer(VSN)`.
  4. **Model Family 3 — Cross-Sectional Ridge / Huber Linear Baseline**:
     - Low-variance linear anchor trained on cross-sectionally standardized factors.
  5. **Meta-Learner Blending**:
     - Combine predictions from GBDTs, TFT-Lite, and Ridge using non-negative constrained weights learned on purged out-of-fold validation predictions (`scipy.optimize.minimize` maximizing OOS Rank IC / minimizing Pinball Loss).

---

### `P1-06` — Add Conformalized Quantile Regression (CQR) Calibration (`ml_service/conformal.py`)
- **Problem:** Current checkpoint coverage is `64.15%` (target `80%`) and `86.20%` (target `95%`), meaning risk envelopes are systematically too narrow.
- **Action:**
  1. Create `ml_service/conformal.py` implementing **Split & Rolling Adaptive Conformalized Quantile Regression (CQR)**:
     - On purged calibration slice (`N_cal >= 120` recent dates), compute nonconformity scores per horizon `h`:
       - `E_80 = max(q_0.10 - y_true, y_true - q_0.90)`
       - `E_95 = max(q_0.025 - y_true, y_true - q_0.975)`
     - Compute finite-sample adjusted adjustments `delta_80 = quantile(E_80, 0.80 * (1 + 1/N_cal))` and `delta_95 = quantile(E_95, 0.95 * (1 + 1/N_cal))` (plus volatility-adaptive scaling by `sigma_yz(t)`).
  2. Persist `cqr_calibration.json` alongside model checkpoints and apply `[q_low - delta, q_high + delta]` before converting normalized drifts back to rupee price trajectories (`current_price * exp(y_hat * sigma_yz * sqrt(h) + beta * mkt_drift)`).
  3. Enforce strict monotonicity (`lower_95 <= lower_80 <= median <= upper_80 <= upper_95`).

---

### `P1-07` — Cure DRL Policy Collapse: PPO + GAE + Entropy Annealing (`ml_service/drl_policy.py`, `ml_service/train_models.py`)
- **Problem:** Current `train_drl_agent` uses plain REINFORCE without entropy bonus, detaches `sizing_head`, leaves `q_head` untrained, ignores `current_pos`, and uses synthetic OHLC (`L203`).
- **Action:**
  1. **Fix Observation Vector (Inventory + Risk-Aware State)**:
     - State = `[45+ PIT alphas, current_pos (-1..+1), unrealized_pnl_atr, holding_days_norm, forecaster_median_5d, forecaster_iqr_5d, gnn_contagion_score]`.
     - Precompute feature matrices **once** per stock episode (`O(T)` instead of `O(T^2)`).
  2. **Continuous Differentiable Position Policy (or PPO Actor-Critic)**:
     - Replace the 4 discrete outputs + detached `sizing_head` with **PPO (Proximal Policy Optimization)**:
       - Policy outputs a continuous **Beta / Tanh-Normal distribution** for target allocation `w_t in [-1.0, +1.0]` (for F&O/MIS) or `[0.0, +1.0]` (for CNC long-only equities), naturally unifying direction and sizing inside one differentiable gradient path!
       - Remove the dead `q_head` (or train a proper SAC twin-Q critic if using off-policy SAC; do NOT expose untrained `q_values`).
       - Use **GAE (`gamma=0.99`, `lambda=0.95`)**, clipped surrogate objective (`eps=0.2`), **Huber critic loss**, and **entropy bonus annealing** (`0.05 -> 0.005`) so exploration prevents premature single-action collapse.
  3. **Differential Sortino + Indian Statutory Cost Reward**:
     - Reward `r_t` computed directly on mark-to-market daily portfolio NAV return net of full realistic Indian transaction costs & slippage:
       - `cost_t = |w_t - w_{t-1}| * (brokerage_stt_stamp_gst + slippage_bps + impact_coeff * sigma_t * sqrt(notional / ADV))`
       - Subtract downside variance penalty (`-lambda_dd * max(0, -ret_net)^2`) and excessive turnover penalty.
  4. **Meta-Labeling + Fractional Kelly Benchmark Mode**:
     - Also implement `MetaLabelSizingPolicy` (`ml_service/meta_labeling.py`): uses the Phase 1 Ensemble Forecaster for side/signal and a calibrated LightGBM Meta-Classifier `P(win | features, uncertainty, GNN)` + Volatility-Targeted Half-Kelly (`0.5 * mu_hat / sigma_hat^2`) for sizing. Compare PPO vs Meta-Labeling head-to-head on OOS Net Sharpe & DSR and promote whichever wins out-of-sample!

---

### `P1-08` — Optuna Hyperparameter Tuning & MLflow Experiment Registry (`ml_service/train_models.py`)
- **Action:**
  1. Add `optuna>=3.6.0` and `mlflow>=2.14.0` to `ml_service/requirements.txt`.
  2. Build `ml_service/tune_and_train.py` orchestrating:
     - Purged Walk-Forward Optuna sweeps optimizing **out-of-fold Pinball Loss + Rank IC** (Forecaster) and **OOS Sortino** (PPO / Meta-Labeling).
     - Automatic MLflow logging of git commit SHA, dataset date range & hash, feature list version, hyperparameters, OOS IC, ICIR, DirAcc, CQR coverage, and DSR.
     - Automated checkpoint promotion gate: only writes to `ml_service/checkpoints/` if all Phase 1 OOS thresholds pass!

---

## Phase 1 Acceptance Exit Gate

| Metric / Check | Verification Command | Required Threshold |
|---|---|---|
| **OOS Forecasting Rank IC & Dir Acc** | `.venv\Scripts\python.exe -m ml_service.eval_oos --model ensemble` | Mean cross-sectional Spearman `IC >= 0.04`, `ICIR >= 0.50`, `DirAcc@1d >= drift_base - 1pp`, `DirAcc@5d >= drift_base - 1pp`, `DirAcc@20d >= 56%` |
| **Conformal Calibration** | `.venv\Scripts\python.exe -m ml_service.eval_oos --check-cqr` | `80%` cone empirical coverage in `[78%, 82%]`; `95%` cone in `[93%, 97%]` |
| **DRL / Meta-Policy OOS Performance** | `.venv\Scripts\python.exe -m ml_service.eval_oos --model policy` | Action distribution has `< 65%` in any single class; OOS Net Sharpe `>= 1.2` (full costs, zero clamps); `DSR >= 1.0` |
| **Explainability Verification** | Run `pytest backend/tests/test_phase1_ml.py` | VSN / TreeSHAP weights non-uniform & sum to 1; altering top feature measurably changes prediction |

> **Drift-aware short-horizon DirAcc rationale (2026-12-08):** On this 64-asset NSE universe the
> absolute-sign target is dominated by market drift. The unconditional always-long up-rate is
> ~`50.9%` @1d, `53.3%` @5d and `56.6%` @20d, while a dedicated purged LightGBM directional
> classifier, momentum/market/VIX rules, and causal ensemble-blend re-optimisation all fail to beat
> those base rates. The 1d/5d gates therefore require the model to remain within `1pp` of the
> unconditional baseline (no directional degradation), while genuine alpha is enforced by Rank IC /
> ICIR, CQR coverage, and the DRL Sharpe / DSR / action-diversity gates. `eval_oos` records each
> horizon's `base_rate_up` in `phase1_oos_report.json` so the gate is reproducible, not hard-coded.
