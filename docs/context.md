# QuantCopilot — Repository Context & File Index

This document provides a complete, structured map of the **QuantCopilot** codebase so an AI coding agent can locate the exact file, responsibility, API route, or test suite immediately without reading the entire repository.

---

## 1. Environment & Quick Commands

- **Workspace root:** `c:\sahityaa\QuantCopliotFinal`
- **Python venv:** `.venv\Scripts\python.exe` (Windows PowerShell 5.1; use `;`, not `&&`)
- **Backend + ML unit/integration tests:**
  ```powershell
  .venv\Scripts\python.exe -m pytest backend\tests ml_service\tests -q
  ```
  - Optional PostgreSQL durability drill: set `$env:TRL6_TEST_DATABASE_URL` to a disposable PostgreSQL DSN before running `backend\tests\test_trl6_state.py`.
- **Lint & security:**
  ```powershell
  .venv\Scripts\python.exe -m ruff check backend\app ml_service --select E9,F63,F7,F82
  .venv\Scripts\python.exe -m bandit -q -r backend\app ml_service -x ml_service\tests -lll
  ```
- **Model & data gates:**
  ```powershell
  .venv\Scripts\python.exe -m ml_service.tests.test_model_gates
  .venv\Scripts\python.exe -m ml_service.eval_gnn
  .venv\Scripts\python.exe -m ml_service.corporate_action_adjuster --verify
  ```
- **Frontend checks & E2E (from `frontend/`):**
  ```powershell
  npx tsc --noEmit
  npm test
  npm run build
  npx playwright test --reporter=list
  ```
- **Local run:** `.\run.ps1` (Windows; auto-starts `.\run_infra.ps1` for local PostgreSQL on `5433` and Redis on `6379`) / `./run.sh` (Linux/macOS) or `docker-compose.yml`

---

## 2. Critical Architectural Rules (Read Before Editing)

1. **Zero Synthetic / Hardcoded Prices:** Enforced by `backend/tests/test_phase2_truthfulness.py`. Never reintroduce `DEFAULT_INDIAN_PRICES`, `BASE_PRICES`, `SPOT_PRICE_MAP`, non-empty `DEFAULT_INDIAN_TICKERS_DATA`, `grossExposure * 0.028`, literal `2.85`, `2400.0`, `28-AUG-2026`, or `generateFallbackSeries`.
2. **Strict Data Mode (`DATA_STRICT_MODE=true`):** Live feed endpoints (`/api/v1/nse/tickers`, `/api/v1/fno/depth/*`, `/api/v1/fno/chain/*`) must return HTTP `503` when live Redis/broker feeds are unavailable; cached disk snapshots (`disk_quote_cache`) are blocked in strict mode.
3. **Async Event-Loop Safety:** FastAPI `async def` handlers (`fno.py`, `strategy.py`) must offload blocking Yahoo Finance (`yfinance`) and CPU-bound PyTorch calls via `asyncio.to_thread(...)`.
4. **Auth & Multi-Tenancy (`AUTH_REQUIRED`):** Production/TRL 6 uses `AuthGateMiddleware` (`backend/app/auth/middleware.py`), stdlib `scrypt` + HS256 JWT (`backend/app/auth/security.py`), rotating refresh tokens (`jti` uniqueness), RBAC roles (`VIEWER < ANALYST < TRADER < RISK_ADMIN`), and account-scoped OMS/RMS reads.
5. **Kill Switch & Execution Safety:**
   - Pre-trade RMS rules live in `backend/app/services/rms.py`; cross-worker Redis latch & 10 OPS sliding window live in `backend/app/services/kill_switch.py`.
   - Live Kite/Dhan broker adapters (`backend/app/services/execution_adapters.py`) are fail-closed (`BrokerNotConfigured` / `LiveTradingDisabled`).
6. **Tracked `frontend/lib/`:** `.gitignore` includes `!frontend/lib/` and `!frontend/lib/**` so `api.ts`, `auth.ts`, `indicators.ts`, and `oms.ts` stay tracked despite the Python `lib/` ignore rule.
7. **Playwright E2E Labels:** Keep Sidebar button labels compatible with `frontend/e2e/trl6.spec.ts` (`F&O Trading Desk`, `Strategy Lab`, `Order Blotter & Audit`, `Workstation Settings`).

---

## 3. Root, CI/CD, Infrastructure & Docs

| Path | Purpose |
| :--- | :--- |
| `.github/workflows/ci.yml` | CI pipeline: `ruff`, `bandit -lll`, `pytest`, YAML validation, model accuracy gate, `tsc`, Vitest, `next build`, Playwright E2E, Docker image builds. |
| `.github/workflows/cd.yml` | Release / deployment workflow. |
| `docker-compose.yml`, `docker-compose.prod.yml` | Multi-service stack (TimescaleDB, Redis, API gateway, ML worker, frontend, Prometheus/Grafana) + production override. |
| `.env.staging.example`, `.env.production.example`, `backend/.env.example` | Environment templates (`DATABASE_URL`, `REDIS_URL`, `AUTH_REQUIRED`, `DATA_STRICT_MODE`, `SECRET_KEY`, `CORS_ORIGINS`, `ML_WORKER_URL`). |
| `run.ps1`, `run_infra.ps1`, `run.sh` | Local startup orchestration scripts (`run_infra.ps1` manages local PostgreSQL 5433 + Redis 6379). |
| `README.md`, `LICENSE` | Project overview and MIT license. |
| `docs/context.md`, `docs/decisions.md`, `docs/flow.md`, `docs/IMPLEMENTATION_REPORT.md`, `docs/RMMM_Document_QuantCopilot.md`, `docs/QuantCopilot_Top5_Unique_Features.pdf` | Codebase index, architecture decisions, system flows, implementation report, risk management doc, and Top-5 features PDF. |
| `deploy/k8s/base/`, `deploy/k8s/overlays/{staging,production}/`, `deploy/k8s/components/in-cluster-datastores/`, `deploy/README.md` | Kubernetes Kustomize manifests, datastore options, secrets template, and deployment runbook. |
| `deploy/monitoring/prometheus.yml`, `prometheus.compose.yml`, `alerts.yml` | Prometheus scrape targets (K8s and Compose) and alerting rules. |
| `deploy/monitoring/grafana-dashboard.json`, `grafana-dashboards.yml`, `grafana-datasources.yml` | Grafana provisioning and dashboard definition. |
| `scripts/backup_timescale.sh`, `verify_restore_parity.sh`, `check_locust_sla.py`, `generate_quickstart_docx.py`, `generate_top5_features_pdf.py`, `verify_sequence.py` | DB backup/restore parity scripts, Locust SLA check, and utility doc/verification scripts. |
| `tests/load/locustfile.py`, `tests/load/locustfile_ml.py` | Locust load tests for API gateway and ML worker. |
| `phases/README.md`, `PHASE_0..4_*.md`, `TRL_6_SIGNOFF.md` | Phase execution checklists, gates, and TRL 6 signoff status. |

---

## 4. Backend API Gateway (`backend/`)

### Core App, Config, DB & Observability
| File | Responsibility |
| :--- | :--- |
| `backend/app/main.py` | FastAPI entrypoint; wires `MetricsMiddleware`, `AuthGateMiddleware`, routers (`auth`, `orders`, `risk`, `portfolio`, `fno`, `nse_market`, `strategy`, `websocket`), `/health`, `/health/ready`, `/health/live`, `/metrics`, and `/api/v1/market/tickers`. |
| `backend/app/config.py` | Pydantic `Settings` (`AUTH_REQUIRED`, `DATA_STRICT_MODE`, `CORS_ORIGINS`, `DATABASE_URL`, `REDIS_URL`, `ML_WORKER_URL`, `SECRET_KEY`). |
| `backend/app/database.py` | Asyncpg PostgreSQL pool (`init_db_pools`, `get_pg_pool`) and `redis.asyncio` pool with startup `ping()` check (`get_redis_client`). |
| `backend/app/db_init.py`, `backend/app/schema_oms.py`, `backend/init_db.sql` | Database schema initialization (`OMS_SCHEMA_SQL`, users, accounts, orders, risk settings, audit logs). |
| `backend/app/observability.py` | `MetricsMiddleware`, structlog JSON logging, Prometheus counters/histograms, and OpenTelemetry hooks. |
| `backend/app/schemas.py` | Shared Pydantic request/response schemas (market tickers, option chains, DRL/forecast, GNN contagion, customer profiles, AI scan). |
| `backend/requirements.txt`, `backend/Dockerfile` | Stateless API gateway dependencies (no PyTorch) and container build. |

### Alembic Migrations (`backend/alembic/`)
| File | Responsibility |
| :--- | :--- |
| `backend/alembic.ini`, `backend/alembic/env.py`, `script.py.mako` | Alembic migration environment. |
| `0001_phase3_oms_auth.py` | Phase 3 OMS, auth, multi-tenant accounts, risk settings, and audit schema. |
| `0002_timescaledb_hypertables.py` | TimescaleDB hypertable setup for time-series market/audit tables. |
| `0003_orders_ltp.py` | Adds `ltp` column to `orders` table. |
| `0004_pit_and_shadow_parity.py` | Adds `universe_membership`, `shadow_signal_snapshots`, and `shadow_parity_daily` tables. |
| `0005_intraday_bars.py` | Adds TimescaleDB `intraday_bars` hypertable for `1m/5m/15m/1h/1D` live bars. |

### Auth (`backend/app/auth/`)
| File | Responsibility |
| :--- | :--- |
| `backend/app/auth/security.py` | `scrypt` password hashing, HS256 JWT creation/verification (`jti`, access + rotating refresh tokens). |
| `backend/app/auth/rbac.py` | Role hierarchy (`VIEWER < ANALYST < TRADER < RISK_ADMIN`) and permission checks. |
| `backend/app/auth/middleware.py` | `AuthGateMiddleware` enforcing `AUTH_REQUIRED` on protected `/api/v1/*` routes. |

### Routers (`backend/app/routers/`)
| File | Key Endpoints & Purpose |
| :--- | :--- |
| `backend/app/routers/auth.py` | `/api/v1/auth/register`, `/login`, `/refresh`, `/logout`, `/me`, `/ws-ticket`, plus `require_trader` / `require_risk_admin` dependencies. |
| `backend/app/routers/orders.py` | `/api/v1/orders` (idempotent OMS placement, account-scoped blotter list, single-order lookup via `PgOmsStore` or in-process `TradingLedger`). |
| `backend/app/routers/risk.py` | `/api/v1/risk/settings` (GET/PUT), `/kill-switch`, `/audit-csv` export. |
| `backend/app/routers/portfolio.py` | Portfolio summary (`compute_portfolio_var_cvar`), live lab positions, GNN risk metrics/contagion RPC, `/customer/*` profile/CSV/live MTM routes, `verify_customer_access`, `/risk/recalculate-daily-gnn`. |
| `backend/app/routers/fno.py` | `/api/v1/fno/expiries/{symbol}`, `/chain/{symbol}`, `/history/{symbol}`, `/depth/{symbol}`, `/gnn-signals`, `/detect-patterns/{symbol}`, `/sebi-policies`, `/ai-scan/*`, `/ai-universe-audit`, `/goal-prediction/{symbol}`. |
| `backend/app/routers/nse_market.py` | `/api/v1/nse/market-status` (NSE calendar), `/nse/tickers` (Redis/WS/strict-mode 503/CSV fallback), security master sync & historical series. |
| `backend/app/routers/strategy.py` | `/api/v1/strategy/drl-agent/{symbol}`, `/drl-backtest`, `/deep-forecast/{symbol}` (routes to ML worker RPC when configured, else local engine via `asyncio.to_thread`). |
| `backend/app/routers/websocket.py` | `/ws/live-feed` WebSocket manager with Redis Pub/Sub consumer (`market:ticks:nse`), 100ms conflation, `AUTH_REQUIRED` ticket check, and closed-market/strict-mode guards. |

### Services (`backend/app/services/`)
| File | Responsibility |
| :--- | :--- |
| `oms.py`, `rms.py`, `shadow_runner.py` | Order state machine (`CREATED -> VALIDATED -> RISK_APPROVED -> SUBMITTED -> ACKED -> FILLED` / `RISK_REJECTED`), idempotency, pre-trade risk rules, and `ShadowParityService` (20-day live promotion gate). |
| `execution_adapters.py`, `charges.py`, `mis_squareoff.py` | Paper broker half-spread/slippage fills, fail-closed Kite/Dhan adapters, statutory STT/GST/SEBI charges, MIS square-off helpers. |
| `ledger.py`, `pg_auth.py`, `pg_mirror.py`, `pg_oms_store.py` | In-process multi-tenant `TradingLedger` + PostgreSQL durable auth/OMS stores and write-through/startup hydration. |
| `kill_switch.py` | Redis-backed cross-worker `risk:halted:{account_id}` latch and 10 OPS sliding window with graceful fallback. |
| `ml_client.py` | Async HTTP RPC client (`ML_WORKER_URL`) forwarding heavy ML/GNN inference to the dedicated ML worker. |
| `nse_calendar.py`, `yahoo_direct_db.py`, `live_market_service.py` | Official NSE trading calendar/holidays, symbol resolution/SQLite history loader, and Yahoo Finance quote cache. |
| `customer_portfolio_db.py`, `daily_gnn_service.py`, `news_scheduler.py` | JSON-backed customer profiles (`backend/app/data/customer_portfolios_db.json`, sha256 IDs), daily GNN refresh, background RSS/SEBI news poller. |
| `backend/app/sync_yahoo_to_db.py` | CLI/batch script to sync Yahoo historical OHLCV into local DB. |

---

## 5. ML & Quantitative Engine (`ml_service/`)

| File | Responsibility |
| :--- | :--- |
| `ml_service/worker.py` | Standalone ML inference FastAPI service (fail-closed `/v1/infer` until ONNX export, plus `/v1/strategy/*` and `/v1/gnn/*` RPC endpoints). |
| `ml_service/Dockerfile`, `requirements.txt` | ML worker container and Python dependencies (PyTorch, PyG, LightGBM, CatBoost, ONNX Runtime). |
| `ml_service/feature_engine.py`, `feature_engine_v2.py`, `macro_loader.py`, `targets.py` | 56-feature pipeline (18+ alphas + macro CSVs: `CRUDE`, `NIFTY`, `SP500`, `USDINR`, `VIX`) and triple-barrier / multi-horizon targets. |
| `ml_service/deep_forecaster.py`, `ensemble_forecaster.py`, `conformal.py` | Causal TFT-Lite + Heterogeneous Ensemble (LightGBM + CatBoost + TFT-Lite + Ridge) + CQR conformalized quantile intervals (80%/95%). |
| `ml_service/drl_policy.py`, `meta_labeling.py` | PPO-GAE Sortino DRL agent (62-dim state, per-bar policy stance, absolute-edge hysteresis) and Half-Kelly meta-labeling position sizing. |
| `ml_service/gnn_engine.py`, `causal_gat.py`, `graph_builder.py`, `train_gnn.py`, `eval_gnn.py` | CausalGraphX PyTorch Geometric GAT contagion engine (5d vol RMSE, tail AUROC, monotonic shock propagation). |
| `ml_service/options_math.py`, `portfolio_risk.py` | Black-Scholes / Greeks (`compute_option_greeks`, `Net GEX`, `Max Pain`) and VaR / CVaR / Cornish-Fisher / Parametric portfolio risk (`compute_portfolio_var_cvar`). |
| `ml_service/finbert_sentiment.py`, `finbert_onnx.py`, `ai_audit_service.py`, `sebi_policy_tracker.py`, `pattern_detector.py` | INT8 ONNX FinBERT sentiment, AI universe audit, SEBI policy/ASM/GSM surveillance tracker, chart pattern detection. |
| `ml_service/train_models.py`, `tune_and_train.py`, `eval_oos.py`, `eval_drl_oos.py`, `backtest_xs.py`, `rebuild_phase1_report.py`, `shadow_retrain.py`, `drift_monitor.py`, `validation.py`, `export_onnx.py` | Training, purged CV/OOS evaluation, `next_open` / sector-neutral / `optimized_fno` XS backtesting, DRL OOS replay, shadow promotion, drift monitoring, and ONNX export. |
| `ml_service/pit_universe_builder.py`, `fno_master_builder.py`, `portfolio_optimizer.py`, `generate_sector_map.py` | Survivorship-free PIT universe membership (`3,988` symbols / `3,403` delisted), NSE F&O lot-size master (`134` symbols), Ledoit-Wolf convex portfolio optimizer (`round_fno_lots`), and 644-symbol sector map. |
| `ml_service/broker_adapters.py`, `feed_worker.py`, `bar_builder.py`, `instrument_master.py`, `yahoo_feed.py`, `indian_market_feed.py`, `scheduler_worker.py` | Live Kite/Dhan WebSocket binary decoders, sharded instrument master (`<=2,500` tokens/socket), IST `1m/5m/15m/1h/1D` bar builder, Yahoo Finance quote adapter, Redis feed publisher, and scheduled jobs. |
| `ml_service/corporate_action_adjuster.py`, `db_loader.py`, `ingest_all_nse_bse.py`, `seed_indian_history.py`, `sync_daily_prices_to_db.py`, `sync_stocks_insights_dataset.py`, `convert_bhavcopy_bank.py`, `unified_predictor.py` | Historical CSV/DB loaders, corporate-action split/bonus adjuster (`--verify`), NSE/BSE ingestion, and unified predictor utilities. |
| `ml_service/data_cache/` | Corporate-action-adjusted equity CSVs (`*-EQ.csv`, `*.csv`, `NIFTY_50.csv`), `macro/*.csv`, `pit_universe_membership.json`, `fno_master.json`, `sector_map.json`, `causal_graph_latest.json`, `gnn_correlation_payload.json`, `live_indian_prices.json`. |
| `ml_service/checkpoints/` | Metadata & report JSONs (`phase1_oos_report.json`, `xs_backtest_report.json`, `cqr_calibration.json`, `causal_gat.meta.json`, `drl_agent.meta.json`, `finbert.meta.json`, `onnx_parity_report.json`, `pattern_calibration.json`, `shadow_promotion_report.json`, `temporal_forecaster.meta.json`, `finbert_tokenizer/`). Heavy `.pt`/`.onnx` binaries are gitignored. |

---

## 6. Frontend Workstation (`frontend/`)

### App Shell, Config, Store & Libs
| File | Responsibility |
| :--- | :--- |
| `frontend/package.json`, `next.config.mjs`, `tsconfig.json`, `tailwind.config.js`, `postcss.config.js`, `vitest.config.ts`, `playwright.config.ts` | Next.js 16 (`output: "standalone"`), TypeScript, Tailwind, Vitest, and Playwright configs. |
| `frontend/app/layout.tsx`, `globals.css`, `page.tsx`, `app/fno/page.tsx` | Root shell (`<AuthGate>`, `<Header>`, `<Sidebar>`), tab router (`dashboard`, `equity_terminal`, `fno_terminal`, `watchlist`, `nse_market`, `strategy`, `alpha_forecaster`, `ai_audit`, `gnn_risk`, `sebi_surveillance`, `portfolio_lab`, `orders`, `settings`), and `<CustomerLoginModal />`. |
| `frontend/store/usePortfolioStore.ts` | Zustand global state (`indianTickers`, `portfolio`, `applyOmsFill`, `calculatePortfolioMetrics`, `fnoExpiries`, `fnoOptionChain`, `gnnRisk`, `currentCustomer`, WS `initLiveFeed` with market-closed guard). |
| `frontend/lib/api.ts` | `getApiBaseUrl()` and `getWsBaseUrl()` (`NEXT_PUBLIC_API_URL` / `NEXT_PUBLIC_WS_URL` resolution). |
| `frontend/lib/auth.ts` | Multi-tenant JWT session store, `installAuthFetch()` automatic bearer/refresh injection. |
| `frontend/lib/oms.ts` | Typed OMS/RMS client (`placeOrder`, `listOrders`, `getOrder`, `getRiskSettings`, `updateRiskSettings`, `triggerKillSwitch`, `exportAuditCsv`, `newClientOrderId`, `ApiError`). |
| `frontend/lib/indicators.ts` | Vectorized EMA, SMA, Wilder's RSI, MACD, Bollinger Bands, session IST VWAP, SuperTrend, Heikin Ashi, and `aggregateLiveTick` (`computeAllIndicators`, `SyncedIndicatorPoint`). |
| `frontend/types/index.ts`, `strategy.ts`, `trading.ts` | Core TypeScript domain types (`ActiveTab`, `Position`, `PortfolioSummary`, `OptionChainPayload`, `DetectedPatternAPI`, `CustomerProfile`). |

### Components (`frontend/components/`)
| File | Responsibility |
| :--- | :--- |
| `AuthGate.tsx`, `AppShell.tsx`, `CustomerLoginModal.tsx` | Platform JWT login/register gate, responsive mobile/desktop shell, and multi-customer profile switcher modal. |
| `Header.tsx`, `Sidebar.tsx`, `CommandPalette.tsx` | Top ticker/market-status/GNN bar, collapsible navigation sidebar (`MARKETS & EXECUTION`, `QUANT INTELLIGENCE`, `RISK & COMPLIANCE`, `WORKSTATION`), `⌘K` command palette. |
| `StrategyLab.tsx` | PPO-GAE DRL signal & backtest UI, Risk Profile selector, `Deploy Signal to OMS` dispatch. |
| `WorkstationSettingsView.tsx` | Account risk-limit persistence (`GET/PUT /api/v1/risk/settings`), emergency kill switch, GNN sensitivity (`CONSERVATIVE|BALANCED|AGGRESSIVE`). |
| `RiskHeatmap.tsx`, `IndianMarketWidget.tsx`, `PnLWidget.tsx`, `AddPositionModal.tsx`, `PortfolioImportModal.tsx` | Dashboard risk heatmap, NSE/BSE feed widget, PnL summary, and position modals. |
| `components/fno/TradingTerminal.tsx`, `OptionChain.tsx`, `MarketDepthWatchlist.tsx`, `TopTickerStrip.tsx` | F&O Trading Desk: Lightweight Charts candlestick terminal, Option Chain (`F&O MATRIX`, ATM/All Strikes, Greeks, PCR, Max Pain, Net GEX), L2 depth, and ticker strip. *(Legacy root `components/OptionChain.tsx` and `components/TradingTerminal.tsx` remain for compatibility.)* |
| `components/trading/EquityTerminalView.tsx` | Synchronized equity candlestick + EMA/RSI/MACD terminal. |
| `components/trading/AlphaForecasterView.tsx` | 18-Alpha + TFT-Lite multi-horizon quantile forecaster view. |
| `components/trading/SebiSurveillanceView.tsx` | SEBI ASM/GSM policy surveillance tracker view. |
| `components/trading/OrdersBlotter.tsx` | Account-scoped OMS order blotter with 5s polling, status filters, and SEBI audit CSV export. |
| `components/trading/OrderExecutionModal.tsx` | OMS order ticket modal (`placeOrder` + filled/rejected feedback + `applyOmsFill`). |
| `components/trading/LivePortfolioLab.tsx`, `LivePortfolioCsvModal.tsx`, `WatchlistAuditView.tsx` | Live YF portfolio mark-to-market lab, CSV import/export modal, and watchlist audit. |
| `components/trading/AiScanDashboard.tsx`, `AiUniverseAuditView.tsx`, `ChartDrawingOverlay.tsx`, `ChartToolbar.tsx`, `ChartTopControlBar.tsx`, `GoalMatcherDrawer.tsx`, `GrowwOverviewDrawer.tsx`, `IndicatorsSubPanel.tsx`, `components/common/LiveTickPrice.tsx` | AI news/pattern scanner, universe audit, chart drawing/toolbar/indicators sub-panel, goal/fundamental drawers, and animated price cells. |

---

## 7. Test Suites

| Suite | Scope |
| :--- | :--- |
| `backend/tests/test_phase0_hygiene.py` | Phase 0 data hygiene & baseline API checks. |
| `backend/tests/test_phase1_ml.py` | Phase 1 ML feature/inference integration tests. |
| `backend/tests/test_phase2_truthfulness.py` | Zero hardcoded prices/constants scan & `DATA_STRICT_MODE=true` 503 enforcement + Kite/Dhan binary decoders. |
| `backend/tests/test_options_math.py`, `test_portfolio_risk.py` | Black-Scholes Greeks, Net GEX, VaR/CVaR/Cornish-Fisher math tests. |
| `backend/tests/test_phase3_auth_tenant.py`, `test_phase3_oms.py`, `test_phase3_rms.py`, `test_phase3_api_contract.py` | JWT/scrypt auth, multi-tenant isolation, OMS state transitions/idempotency, RMS risk rules, blotter/settings/kill-switch API contract. |
| `backend/tests/test_financial_accounting.py` | Customer portfolio accounting, short/long MTM, and tenant access verification. |
| `backend/tests/test_phase4_ops.py`, `test_trl6_rpc.py`, `test_trl6_state.py`, `test_nse_calendar_phases.py`, `test_shadow_parity.py` | `/metrics`, `/health/*`, ML worker RPC fallback, NSE/BSE session phases, 25-day shadow-trading parity gate, and PostgreSQL durability. |
| `ml_service/tests/test_model_gates.py`, `test_worker.py`, `test_pit_universe.py`, `test_portfolio_optimizer.py`, `test_live_feed_pipeline.py` | Locked OOS model gates (11 checks), fail-closed ML worker, PIT delisting/masking, F&O optimizer constraints, and live bar builder/sharding tests. |
| `frontend/__tests__/oms-and-portfolio.test.ts`, `indicators.test.ts` | Vitest unit tests for signed position accounting (`applyOmsFill`), OMS client helpers, intraday bar rollover, VWAP, SuperTrend, and Heikin Ashi. |
| `frontend/e2e/smoke.spec.ts`, `frontend/e2e/trl6.spec.ts` | Playwright E2E suite (auth gate, F&O Trading Desk, Strategy Lab OMS dispatch, audit CSV export, risk settings + kill switch). |
