# Phase 2 — Authentic Market Feeds, Options Greeks, Trained Causal GNN & Real Portfolio Risk (Weeks 7–9)

> **Goal:** Eliminate all remaining synthetic mocks and hardcoded analytics (`fno.py`, `websocket.py`, `portfolio.py`, `gnn_engine.py`), connect live broker WebSockets and NSE holiday/option chains, implement vectorized Black-Scholes Greeks + Implied Volatility, train and serve `CausalGraphXGAT`, and compute authentic VaR/CVaR and pattern confidence.  
> **Prerequisites:** Phase 0 (Data Hygiene) and Phase 1 (Trained & Calibrated ML Models).  
> **Blocks:** Phase 3 (Execution OMS/RMS).

---

## Step-by-Step Execution Tasks

### `P2-01` — Build Broker WebSocket Feed Adapters & NSE Holiday Calendar (`ml_service/indian_market_feed.py`, `backend/app/routers/websocket.py`, `nse_market.py`)
- **Problem:**
  - `indian_market_feed.py:98` uses a hypothetical big-endian `>IffIIfQ` struct format that does not match real Zerodha Kite Connect, DhanHQ, or AngelOne SmartAPI binary packets, and `run_simulator_loop` ignores IST market hours.
  - `backend/app/routers/websocket.py:109-245` streams `random.gauss` synthetic ticks from hardcoded `BASE_PRICES` instead of real Redis `market:ticks:nse` pub/sub messages.
  - `get_indian_market_status()` (`nse_market.py:165-253`) only checks `weekday < 5` (Mon–Fri), falsely showing `OPEN` on NSE exchange holidays (Republic Day, Holi, Good Friday, Diwali, etc.).
- **Action:**
  1. Create `backend/app/services/nse_calendar.py` backed by official NSE annual holiday schedules (`exchange_holidays` table + `exchange_calendars` / `XNSE` calendar) and integrate into `get_indian_market_status()`.
  2. Implement pluggable broker binary decoders in `ml_service/broker_adapters.py`:
     - `KiteBinaryDecoder` (Zerodha Kite Connect packet protocol: 2-byte count, 2-byte length, `int32` paise prices `/ 100.0`, full 5-level depth `184-byte` mode)
     - `DhanBinaryDecoder` (DhanHQ v2 little-endian header `<BHBIf...`)
     - Explicit `SimulatedReplayFeed` (replays historical tick/bar files ONLY when `FEED_MODE=SIMULATOR` in non-prod)
  3. Refactor `backend/app/routers/websocket.py` into a pure **Redis Pub/Sub (`market:ticks:nse`) fan-out consumer** with backpressure batching (e.g., conflating >100ms per symbol) instead of generating synthetic `random.gauss` ticks inside FastAPI.
  4. Replace hardcoded `nse_count=2240, bse_count=4500` in `nse_market.py:815-816` with actual database sync status polling (`GET /api/v1/nse/master-sync-status`), and implement the unused `BSE_COMPANIES_URL` sync (`L35`).

---

### `P2-02` — Add Data Provenance Flags & Disable Silent Mock Fallbacks (`backend/app/schemas.py`, `frontend/types/index.ts`, `nse_market.py`, `portfolio.py`)
- **Problem:** When DB/yfinance fail, `nse_market.py:609-637` fabricates `np.random` candles and `portfolio.py:399` returns `price=1000.0` with no indicator to the trader.
- **Action:**
  1. Add `data_source: str`, `is_simulated: bool`, and `data_staleness_ms: Optional[int]` to `IndianMarketPayloadSchema`, `OptionChainPayloadSchema`, `MarketDepthSchema`, `HistoricalSeriesPayloadSchema`, `AiScanPayloadSchema`, and `LiveYfinanceQuoteSchema` (mirrored 1:1 in `frontend/types/index.ts` and `trading.ts`).
  2. When `DATA_STRICT_MODE=true` (production default):
     - Return HTTP `503 Service Unavailable` with actionable error detail if live quotes/candles cannot be fetched—NEVER return `price=1000.0` or `np.random` candles.
     - Surface a subtle warning badge in `frontend/components/Header.tsx` and `OptionChain.tsx` whenever `is_simulated == true` or `data_staleness_ms > 5000`.

---

### `P2-03` — Vectorized Black-Scholes / Black-76 Greeks, Brent IV Solver & GEX (`ml_service/options_math.py`, `backend/app/routers/fno.py`)
- **Problem:** `fno.py:103-175` uses `np.random.randint` for OI/Vol, linear heuristic `call_delta = 0.5 + (spot - strike)/(step*12)`, linear IV smile, Gaussian heuristic Gamma, and hardcoded `max_pain_strike=base_strike`, `gnn_gamma_risk_index=0.38`. `frontend/components/fno/OptionChain.tsx` also hardcodes 2026 expiries (`28-AUG-2026`, `04-SEP-2026`, `25-SEP-2026`).
- **Action:**
  1. Create `ml_service/options_math.py` implementing vectorized NumPy/SciPy:
     - **Black-Scholes-Merton** (for equity options) and **Black-76** (for NSE index options using synthetic futures / forward `F = S * exp((r - q) * T)`): price, `Delta`, `Gamma`, `Theta` (per calendar/trading day), `Vega` (per 1% IV move), `Rho`, `Vanna`, `Volga`.
     - **Brent / Hybrid Newton-Raphson Implied Volatility Solver** (`implied_volatility(market_ltp, S, K, T, r, q, option_type)` with no-arbitrage bounds check and fallback bisection).
     - **True Max Pain Calculator**: minimize aggregate option buyer payout `sum_k [OI_call(k)*max(0, S_exp - k) + OI_put(k)*max(0, k - S_exp)]` across all strikes.
     - **Dealer Gamma Exposure (GEX)** per strike: `GEX(K) = Gamma(K) * (Call_OI(K) - Put_OI(K)) * Lot_Size * Spot^2 * 0.01`, replacing synthetic `gamma_squeeze_prob = max(risk)*0.45` (`gnn_engine.py:137`) with real net-negative GEX regime detection!
  2. Replace synthetic `/chain/{symbol}` and `/depth/{symbol}` (`fno.py:1538-1570`) with authentic broker/NSE option chain & L2 depth feeds, and add dynamic `/api/v1/fno/expiries/{symbol}` endpoint replacing hardcoded expiry `<option>` tags in `frontend/components/fno/OptionChain.tsx`.

---

### `P2-04` — Unify & Train `CausalGraphXGAT` with Causal Partial Correlation & Granger Edges (`ml_service/causal_gat.py`, `ml_service/gnn_engine.py`)
- **Problem:** `gnn_engine.py` instantiates an untrained `MarketContagionGAT` with random weights on every startup; `CausalGraphXGAT` (`causal_gat.py`) is unused; `gnn_correlation_payload.json` stores static unadjusted correlations with 4-dim features; and `simulate_shock` (`gnn_engine.py:288`) ignores `post_system_risk` and returns `orig_system_risk + shock_magnitude * 0.4`.
- **Action:**
  1. **Dynamic Causal Graph Builder (`ml_service/graph_builder.py`)** computed over corporate-action-adjusted 60-day rolling windows:
     - **Ledoit-Wolf Shrinkage Covariance + Graphical Lasso Partial Correlation**: separates true direct pairwise links from broad NIFTY 50 beta co-movement.
     - **Directed Lead-Lag / Granger Causality Edges**: directed edges `i -> j` weighted by F-stat / partial cross-correlation at lag 1–2 days.
     - **Lower Tail Dependence / CoVaR**: edge weight boost when joint 5% left-tail co-exceedances occur.
     - **Structural Knowledge Edges**: conglomerate & sector adjacency (Tata Group, Adani Group, Reliance/Jio, PSU Banks, Private Banks, IT Services).
  2. **Train `CausalGraphXGAT` (`causal_gat.py` inside `train_models.py`)**:
     - Node inputs `X`: full 45+ PIT alpha matrix (matching Phase 1, NOT zero-padded 6-dim or linear `chg_24h` heuristics in `gnn_engine.py:317-336`).
     - Supervised multi-task losses:
       - `vol_head`: Huber loss predicting next-5d/20d realized volatility (`sigma_yz`).
       - `risk_head`: BCEWithLogitsLoss predicting tail-drawdown / contagion probability (`forward_5d_ret < -2.0 * sigma_20d`).
       - `domain_classifier` (via **Gradient Reversal Layer**, `alpha` scheduled via DANN `2/(1+exp(-10*p)) - 1`): adversarial invariance across 4 market regimes (`LOW_VOL_BULL`, `HIGH_VOL_BULL`, `SIDEWAYS`, `CRISIS`).
     - Save verified weights to `ml_service/checkpoints/causal_gat.pt` and load strictly in `gnn_engine.py`.
  3. **True Counterfactual Shock Diffusion in `simulate_shock`**:
     - Compute expected conditional return shock vector via shrinkage covariance: `E[dr_{-i} | dr_i = s] = Sigma_{-i, i} * s / Sigma_{i, i}`.
     - Perturb node `i` AND first-order conditional return/volatility features across nodes, pass through **trained `CausalGraphXGAT`** (using real learned multi-head `GATConv` attention weights), and report the **actual model delta** `post_system_risk - baseline_system_risk` (delete the `shock_magnitude * 0.4` overwrite!).

---

### `P2-05` — Authentic Portfolio Risk Engine: Historical/Cornish-Fisher VaR, CVaR & Real NAV Sharpe (`backend/app/routers/portfolio.py`, `frontend/store/usePortfolioStore.ts`)
- **Problem:** `portfolio.py:167` and `usePortfolioStore.ts:124,130` hardcode `realized_pnl=13200.0`, `sharpe_ratio=2.85`, `var_99=18200.0` (or `totalCurrent * 0.028`).
- **Action:**
  1. Add `portfolio_nav_history (account_id, date, nav, cash, invested, daily_return, benchmark_return)` table in PostgreSQL.
  2. Create `ml_service/portfolio_risk.py` computing:
     - **Historical Simulation 99% VaR & 99% CVaR (Expected Shortfall)** over the last 252–500 days of portfolio-weighted historical returns.
     - **Parametric & Cornish-Fisher VaR** (accounting for portfolio skewness & excess kurtosis) using **Ledoit-Wolf shrinkage covariance** across current holdings.
     - **Realized Sharpe, Sortino, Max Drawdown & Beta vs NIFTY 50** from `portfolio_nav_history` (returning `0.0` or `null` with `insufficient_history=true` when `< 5` NAV days exist, never `2.85`).
  3. Update `usePortfolioStore.ts` to consume backend-computed `var_99`, `cvar_99`, `sharpe_ratio`, and `realized_pnl` instead of hardcoded constants.

---

### `P2-06` — Connect AI Scan, Universe Audit & Goal Prediction to Live Trained Engines (`backend/app/routers/fno.py`)
- **Problem:** `get_ai_universe_audit` (`L501-999`), `get_single_stock_audit` (`L1252-1271`), and `get_ai_scan_data` (`L1398-1505`) return hardcoded `UNIVERSE_DEFINITIONS`, hardcoded `sentiment_map`, and deterministic algebraic curves (`exp_return = day_change_pct * 1.8`) instead of calling the trained ensemble forecaster, real FinBERT, and trained GNN.
- **Action:**
  1. Delete static `UNIVERSE_DEFINITIONS` and `sentiment_map` from `fno.py`.
  2. Precompute and cache daily/intraday audit snapshots in PostgreSQL/Redis (`ai_universe_audit_cache`) via a scheduled background job running:
     - Phase 1 Ensemble Forecaster + CQR bands
     - Phase 1 Quantized FinBERT sentiment aggregate + news history
     - Phase 2 Trained `CausalGraphXGAT` risk & centrality scores
     - Live `SebiPolicyTracker` matched dynamically against all `securities_master` company names/sectors (not just 8 tickers in `sebi_policy_tracker.py:180`).
  3. Upgrade `get_goal_prediction` (`fno.py:1644-1736`) to compute **true probabilistic feasibility** directly from the **CQR-calibrated forecast distribution** (`P(S_{t+days} >= target_price)` from predicted quantiles/Student-t fit), replacing `100.0 - daily_rate * 10.5`!

---

### `P2-07` — Upgrade Pattern Detector with ATR Normalization, Volume Confirmation & Hit-Rate Calibration (`ml_service/pattern_detector.py`)
- **Action:**
  1. Replace fixed `tolerance=0.025` with **ATR(14)-normalized ZigZag / Douglas-Peucker** pivot extraction (`0.75 * ATR` minimum swing threshold).
  2. Require volume confirmation (`breakout_vol >= 1.35 * SMA20(Volume)`) and optional RSI/MACD divergence bonus to distinguish `CONFIRMED_BREAKOUT` from false wicks.
  3. Add missing classic bearish/bilateral patterns: `Bear Flag`, `Descending Triangle`, `Symmetrical Triangle`, and `Cup & Handle`.
  4. Run a vectorized historical backtest across 15 years of adjusted NSE data per pattern/timeframe to calibrate `confidence_pct` to true empirical `target_hit_before_stop_loss` win probability.

---

## Phase 2 Acceptance Exit Gate

| Gate Check | Verification Command / Test | Required Result |
|---|---|---|
| **Zero Synthetic Production Endpoints** | Run `pytest backend/tests/test_phase2_truthfulness.py` with `DATA_STRICT_MODE=true` | No `np.random`, `BASE_PRICES`, `1000.0`, `sharpe=2.85`, or hardcoded `UNIVERSE_DEFINITIONS` returned |
| **Option Greeks & IV Accuracy** | Run `pytest backend/tests/test_options_math.py` | Put-Call Parity holds `< 1e-6`; Brent IV recovers input sigma `< 1e-5` across ITM/ATM/OTM strikes; GEX & Max Pain match reference |
| **Trained Causal GNN Verification** | Run `.venv\Scripts\python.exe -m ml_service.eval_gnn` | `causal_gat.pt` loads cleanly; OOS 5d vol RMSE `< 15%`; tail-event AUROC `>= 0.72`; `simulate_shock` output varies monotonically with GNN diffusion |
| **Real Portfolio Risk Calculation** | Run `pytest backend/tests/test_portfolio_risk.py` | Historical & Cornish-Fisher VaR/CVaR validated against closed-form portfolio return series |
