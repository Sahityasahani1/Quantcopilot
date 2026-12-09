# Phase 0 — Critical Security Fixes, Data Hygiene & Leakage Elimination (Weeks 1–2)

> **Goal:** Eliminate all P0 security vulnerabilities, corporate-action split distortions (`-40%` to `-90%` fake crashes), missing Bhavcopy microstructure fields (`68.8%` zeros), train-serve feature skew, look-ahead leakage, and deceptive backtest metric clamping before training any new models.  
> **Prerequisites:** Python `.venv`, PostgreSQL, and Redis running locally (or test database available).  
> **Blocks:** Phase 1 (Accuracy Overhaul) and Phase 2 (Live Feeds & GNN).

---

## Step-by-Step Execution Tasks

### `P0-01` — Patch SQL Injection in NSE Market Router (`backend/app/routers/nse_market.py`)
- **Problem:** `search_indian_stocks` (`L328-338`) interpolates `{clean_q}` and `{limit}` directly into raw SQL strings (`CASE WHEN UPPER(symbol) = '{clean_q}' ... LIMIT {limit}`), and `list_securities_catalog` (`L419-425`) interpolates `{page_size}` and `{offset}`.
- **Action:**
  1. Refactor `search_indian_stocks` to pass `clean_q`, `f"{clean_q}%"`, and `limit` exclusively via `asyncpg` positional parameters (`$1`, `$2`, `$3`, ...).
  2. Refactor `list_securities_catalog` to parameterize `LIMIT $k OFFSET $m`.
  3. Audit all remaining `.py` files under `backend/` for any `f"""SELECT` or `f"""INSERT` string interpolation.
- **Verification:**
  - Run `bandit -r backend/app` (must report `0` B608 SQL injection issues).
  - Add a pytest security test sending `"RELIANCE'; DROP TABLE positions;--"` to `/api/v1/nse/search?query=...` and verify HTTP `200` with clean empty/safe results and intact tables.

---

### `P0-02` — Fix Insecure CORS & Default Credentials (`backend/app/config.py`, `backend/app/main.py`)
- **Problem:** `CORS_ORIGINS: list[str] = ["*"]` paired with `allow_credentials=True` in `main.py:26-32` violates browser CORS semantics and allows arbitrary cross-origin credentialed calls. Default `postgres:postgres` is hardcoded in `config.py:7-8` and `db_loader.py:22`.
- **Action:**
  1. Change `CORS_ORIGINS` default in `backend/app/config.py` to `["http://localhost:3000", "http://127.0.0.1:3000"]` and parse comma-separated env `CORS_ORIGINS` via a Pydantic validator.
  2. Fail fast on startup in `ENVIRONMENT=production` if `DATABASE_URL` / `POSTGRES_PASSWORD` still equals `"postgres"` or if `SECRET_KEY` is unset.
  3. Update `backend/.env.example` with `ENVIRONMENT`, `CORS_ORIGINS`, `SECRET_KEY`, and `DATA_STRICT_MODE=true`.

---

### `P0-03` — Build Corporate Action Adjuster & Fix Ticker Continuity (`ml_service/corporate_action_adjuster.py`)
- **Problem:** `quantcopilot_history.db` merges unadjusted NSE Bhavcopy prices with later bars, creating artificial `-40.15%` to `-89.87%` single-day drops (`BAJFINANCE 2025-06-20`, `SBIN 2014-11-20`, `TATASTEEL 2022-07-28`, `HDFCBANK 2011-07-14` & `2025-08-26`, `ICICIBANK 2014-12-04`, `INFY 2014-12-02`, `TCS 2018-05-31`, `RELIANCE 2017-09-07` & `2024-10-28`, `TATAMOTORS 2025-10-14`). `TATAMOTORS` history also halts on `2025-10-23` after its corporate restructuring (`TMPV.NS`).
- **Action:**
  1. Create `ml_service/corporate_action_adjuster.py` with:
     - Canonical corporate-action registry table (`corporate_actions` in PostgreSQL: `symbol`, `ex_date`, `action_type` [`SPLIT` | `BONUS` | `DEMERGER` | `DIVIDEND`], `ratio`, `adj_factor`).
     - Cross-validation against Yahoo Finance `yf.Ticker(yf_sym).actions` (splits + dividends) and NSE corporate action history.
     - Back-adjustment formula applied strictly chronologically backward from `t < ex_date`:
       - `Open, High, Low, Close, AvgPrice *= adj_factor`
       - `Volume, DelivQty /= adj_factor`
       - Recompute `pct_change = (Close_t / Close_{t-1} - 1) * 100`.
  2. Create a `ticker_lineage` mapping table (`old_symbol`, `new_symbol`, `effective_date`, `yf_symbol`) covering `TATAMOTORS` → `TMPV.NS` and `ZOMATO` → `ETERNAL.NS` so series are stitched continuously with demerger factor adjustment.
  3. Add an automated anomaly gate: flag or block ingestion if `|Close_t / Close_{t-1} - 1| > 0.20` without a verified circuit-revision or corporate action record.
- **Verification:**
  - Run adjustment across all `23` symbols and assert `max(|pct_change|) <= 20%` (except verified NSE F&O uncapped circuit days like `2020-03-23` COVID crash `-23.23%` on `BAJFINANCE`, explicitly allow-listed in `verified_market_shocks`).

---

### `P0-04` — Restore Complete NSE Bhavcopy Delivery % & Trades Data (`convert_bhavcopy_bank.py`, `yahoo_direct_db.py`)
- **Problem:** `2,705 / 3,930` rows (`68.8%`) in `quantcopilot_history.db` have `delivery_pct = 0` and `trades_count = 0` (`2010-06-10` to `2021-05-11` plus gaps like `2021-05-31`–`2021-06-04`), even though `NSE-Data-bank-main/data/` contains `4,001` `sec_bhavdata_full_*.csv` files (`2013`–`2025`) with `NO_OF_TRADES`, `DELIV_QTY`, and `DELIV_PER`. Furthermore, `yahoo_direct_db.py:177-185` omits `delivery_qty`, `delivery_pct`, and `trades_count`, while `db_loader.py` can overwrite or miss them.
- **Action:**
  1. Update `ml_service/convert_bhavcopy_bank.py` to ingest **all `4,001`** files in `NSE-Data-bank-main/data/` (2013–2025+) AND parse `TOTALTRADES`/`ISIN` from `NSE-Data-bank-main/historic_data/cm*bhav.csv` (`2,706` files) for 2010–2012, plus optional NSE MTO (`MTO_DDMMYYYY.DAT`) archive downloader for historical delivery backfill.
  2. Expand `TARGET_SYMBOLS` in `convert_bhavcopy_bank.py` from 20 symbols to the full **NIFTY 50 + NIFTY Next 50 / F&O ~180–200 liquid universe** (matching `db_init.py`).
  3. Update `backend/app/services/yahoo_direct_db.py` (`L173-185` and `L327-339`) so `ON CONFLICT (symbol, exchange, date) DO UPDATE` **preserves existing non-zero `avg_price`, `delivery_qty`, `delivery_pct`, and `trades_count`** (`COALESCE(NULLIF(historical_stock_data.delivery_pct, 0), EXCLUDED.delivery_pct)`), and stores `NULL` (not `0.0`) when Yahoo-only bars lack delivery metrics.
  4. Apply `corporate_action_adjuster.py` after merging Bhavcopy + Yahoo delta rows, and store both raw unadjusted and adjusted prices (`adj_close`, `adj_factor`) in `historical_stock_data`.

---

### `P0-05` — Make PostgreSQL Single Source of Truth in `ml_service/db_loader.py`
- **Problem:** `DatabaseMarketLoader.load_market_history()` (`db_loader.py:207-232`) reads SQLite (`quantcopilot_history.db`) **first** before PostgreSQL, causing ML training and inference to consume stale SQLite data even after PostgreSQL is synced. Also `limit_per_symbol` (`L103`) is unused in SQL queries, and `sync_bhavcopy_to_postgres()` uses slow `df.iterrows()`.
- **Action:**
  1. Reverse priority in `load_market_history()`: **PostgreSQL primary** → optional explicit `--source sqlite` or `--source csv` fallback ONLY when `DATA_SOURCE` / CLI flag requests it or in offline dev mode (logging a loud warning).
  2. Implement `limit_per_symbol` via `ROW_NUMBER() OVER (PARTITION BY symbol ORDER BY date DESC) <= $k` in `load_from_postgres_async()`.
  3. Vectorize record construction in `sync_bhavcopy_to_postgres()` (`itertuples(index=False)` or `copy_records_to_table` via `asyncpg`) instead of `df.iterrows()`.
  4. Add `exchange` parameter support (`NSE` vs `BSE`) to prevent cross-exchange symbol collisions (`RELIANCE` NSE vs BSE rows in the same table).

---

### `P0-06` — Unify Redis Live Tick Keys & Symbol Normalization (`indian_market_feed.py`, `db_loader.py`, `nse_market.py`)
- **Problem:** `indian_market_feed.py` writes `-EQ`-suffixed keys (`RELIANCE-EQ`) into Redis Hash `nse:latest_prices` (`L118`), whereas `db_loader.py:93` reads `r.get(f"market:live:{clean_sym}")` without `-EQ`, and `nse_market.py:272` reads `nse:latest_prices`. `SPOT_PRICE_MAP` in `fno.py:68-84`, `BASE_PRICES` in `websocket.py:12-31`, `DEFAULT_SPOT_PRICES` in `strategy.py:36-55`, and `DEFAULT_INDIAN_TICKERS` in `nse_market.py:44-78` all hold conflicting static prices (`RELIANCE` is `2985.40` in `nse_market.py` vs `1192.80` in `fno.py`!).
- **Action:**
  1. Standardize **clean uppercase symbols without `-EQ`** (`RELIANCE`, `NIFTY 50`) across all Redis keys (`HSET nse:latest_prices <CLEAN_SYM>` + `SET market:live:<CLEAN_SYM>` with TTL=60s, or unified `HGET nse:latest_prices <CLEAN_SYM>`).
  2. Remove duplicated spot price dictionaries (`SPOT_PRICE_MAP`, `DEFAULT_SPOT_PRICES`, `BASE_PRICES`) and read live/latest close prices from one shared cache accessor (`market_quote_cache`).

---

### `P0-07` — Eliminate Look-Ahead Leakage & Train-Serve Skew (`feature_engine.py`, `deep_forecaster.py`, `train_models.py`)
- **Problem:**
  - `ml_service/feature_engine.py` (`L68, L165-166`) calls `.bfill()`, leaking future prices/values backward across leading NaNs.
  - `feature_engine.py` (`L74-75`) hardcodes `Trades=5000` and `DelivPct=45.0` when columns are missing, creating dead/shifted constants.
  - `DeepForecasterEngine._extract_features` (`deep_forecaster.py:229`) calls `df.tail(75)` before computing 50-bar SMA/Vol features over the last 60 rows (`min_periods=1` warmup distortion), and when `df is None` (`L244-257`) generates **`np.random.normal(100000, 20000)` random volumes** and fake OHLC!
  - `train_models.py` (`L69-70`) filters `df[close_col].dropna()` into `prices` separately from `build_alpha_feature_matrix(df)`, causing index misalignment on any NaN `Close` row. Also `L53-67` appends `live_tick` without checking if today's date already exists (duplicate row).
- **Action:**
  1. Remove all `.bfill()` calls in `feature_engine.py`. Use strictly causal `.ffill()` for single-day trading halts (max limit `ffill(limit=2)`) and mask missing delivery/trades with `np.nan` + binary availability flag `has_delivery_data` (`0` or `1`).
  2. In `DeepForecasterEngine._extract_features`, require `df.tail(260)` (minimum `120` bars) before calling `build_alpha_feature_matrix`, then slice `mat[-60:]`. Remove the `np.random.normal` volume and synthetic OHLC branch—raise `ValueError` if full OHLCV history is missing rather than fabricating inputs.
  3. In `train_models.py`, deduplicate/sort by `Date`, drop invalid `Close <= 0` rows **before** calling `build_alpha_feature_matrix(df)`, and merge Redis live tick cleanly only when `live_date > df['Date'].max()`.

---

### `P0-08` — Stop Silent Fallback to Random Model Weights (`deep_forecaster.py`, `drl_policy.py`)
- **Problem:** Both `DeepForecasterEngine.__init__` (`deep_forecaster.py:213-217`) and `DRLExecutionSimulator.__init__` (`drl_policy.py:89-93`) wrap `torch.load(...)` in `except Exception: pass`, silently serving predictions from random initialized weights if checkpoints are missing, corrupt, or incompatible.
- **Action:**
  1. Load checkpoints with `weights_only=True` and a model metadata sidecar (`checkpoint_meta.json` containing `model_version`, `feature_names`, `git_sha`, `trained_at`, `oos_metrics`).
  2. Verify `feature_names == ALPHA_FEATURE_NAMES` and architecture hash on load. Raise `RuntimeError` in `DATA_STRICT_MODE=true` if loading fails, and log `CRITICAL` + expose `model_loaded: bool` in `/health` and `/api/v1/strategy/*` responses.

---

### `P0-09` — Remove Clamped Backtest Metrics & Hardcoded Fallbacks (`drl_policy.py`)
- **Problem:** `DRLExecutionSimulator.simulate_backtest` (`drl_policy.py:394-432`) returns hardcoded `sharpe=1.95, sortino=2.45, win_rate=60.0, profit_factor=2.10` when `returns_list` is empty, clamps `sharpeRatio >= 0.5`, `sortinoRatio >= 0.8`, `profitFactor in [0.8, 5.0]`, and only evaluates the **last 80 bars** (`L270`: `start_idx = max(15, len(prices) - 80)`).
- **Action:**
  1. Remove every artificial floor/clamp (`max(0.5, sharpe)`, `max(0.8, sortino)`, `max(0.8, profit_factor)`) and remove the fake `1.95 / 2.45` `else` branch (return `0.0` when `0` trades occur).
  2. Compute Sharpe, Sortino, and Max Drawdown over the **daily mark-to-market portfolio equity return series** (`eq_series[1:] / eq_series[:-1] - 1.0`) annualized by `sqrt(252)`—not sparse SL/TP trade exits.
  3. Record closed trades & deduct `transaction_cost_pct` on **both** SL/TP exits **and** signal-reversal flips (`L330`, `L338`), and implement `HEDGE` (close directional exposure / flat).
  4. Allow configurable OOS backtest date ranges (`start_date`, `end_date`) instead of truncating to 80 bars.

---

### `P0-10` — Fix Quick Deterministic Bugs in `pattern_detector.py` & `fno.py`
- **Problem:**
  - `ml_service/pattern_detector.py:430`: `_detect_inverse_head_and_shoulders` returns `"pattern_type": "PATTERN_DOUBLE_BOTTOM"` (copy-paste error).
  - `ml_service/pattern_detector.py:510`: `_detect_bull_flag` projects target timestamp as `current_time + 2400` (hardcoded 40 minutes regardless of chart timeframe `1D`/`1h`/`5m`).
  - `backend/app/routers/fno.py:962`: Dead ternary `"DEFENSIVE_BEARISH" if False else "MODERATE_BULLISH"`.
- **Action:**
  1. Set `"pattern_type": "PATTERN_INVERSE_HEAD_AND_SHOULDERS"` (and add it to `DetectedPatternAPI` in `frontend/types/trading.ts`).
  2. Pass `bar_interval_secs` into `detect_patterns(df, symbol, interval_secs=300)` so projected `target_pt["time"]` scales accurately on `1D` (`86400`), `1h` (`3600`), and `5m` (`300`).

---

### `P0-11` — Create Initial Hygiene, Math & Point-in-Time Leakage Test Suite (`backend/tests/`)
- **Action:** Create `pytest` suite (`backend/tests/test_phase0_hygiene.py`) covering:
  1. **Point-in-Time Feature Causality Test:** Perturb `Close/High/Low/Volume` at bar `t+1..T` and assert `build_alpha_feature_matrix(df)[:t+1]` is bit-for-bit identical at every row `<= t`.
  2. **Corporate Action Integrity Test:** Assert `0` symbols in PostgreSQL/CSV cache have unadjusted single-day drops `>20%` outside `verified_market_shocks`.
  3. **SQLi & CORS Security Test:** Verify parameterized search queries and restricted `CORS_ORIGINS`.
  4. **Backtest Accounting Test:** Assert zero-trade backtest returns `sharpeRatio == 0.0`, `totalTrades == 0` (no clamped `0.5`/`1.95`), and exact transaction-cost deduction on round-trip trades.

---

## Phase 0 Acceptance Exit Gate

| Gate Check | Verification Command | Required Result |
|---|---|---|
| Security Scan | `.venv\Scripts\python.exe -m bandit -r backend/app -ll` | `0` High/Medium issues (0 SQLi) |
| Data Integrity Audit | `.venv\Scripts\python.exe ml_service/corporate_action_adjuster.py --verify` | `0` unadjusted `>20%` jumps; `>95%` post-2013 rows have `delivery_pct > 0` |
| Causality & Hygiene Tests | `.venv\Scripts\python.exe -m pytest backend/tests/test_phase0_hygiene.py -v` | `100%` tests PASS |
| Checkpoints Strict Load | Set `DATA_STRICT_MODE=true` and run `/health` | Returns `model_loaded` metadata accurately without silent random fallback |
