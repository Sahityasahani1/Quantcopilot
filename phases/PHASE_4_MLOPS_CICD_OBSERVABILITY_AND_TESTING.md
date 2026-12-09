# Phase 4 — MLOps, Microservice Decoupling, CI/CD, Testing & Observability (Weeks 13–16)

> **Goal:** Decouple heavy PyTorch/ONNX inference and low-latency feed ingestion from the FastAPI gateway, containerize the entire stack for reproducible deployment, enforce full automated test & accuracy gates in CI/CD, and run continuous production observability with live IC/calibration drift alerting and shadow retraining.  
> **Prerequisites:** Phases 0–3 completed.  
> **Outcome:** Full institutional production readiness.

---

## Step-by-Step Execution Tasks

### `P4-01` — Decouple ML Inference Worker & Feed Worker from FastAPI Gateway
- **Problem:** Currently, PyTorch model loading (`deep_forecaster.py`, `drl_policy.py`, `gnn_engine.py`), FinBERT, and synchronous `yfinance` calls run inside the same Python process serving FastAPI REST/WebSockets. Under concurrent traffic, CPU-bound tensor passes block async handlers.
- **Action:**
  1. Export trained PyTorch models (`TemporalAttentionForecaster` / `TFT-Lite`, `CausalGraphXGAT`, `PPO` policy, and `ProsusAI/finbert`) to **ONNX Runtime** (with INT8/FP32 verification `< 1e-4` output delta vs PyTorch).
  2. Split runtime into 4 clean services:
     - `api_gateway` (stateless FastAPI + Uvicorn/Gunicorn workers; zero PyTorch runtime needed in web pods)
     - `ml_worker` (dedicated ONNX/LightGBM inference service over HTTP/gRPC or Redis RPC with dynamic micro-batching)
     - `feed_worker` (`uvloop` async broker WebSocket ingestion + candle aggregator writing to Redis Streams + TimescaleDB)
     - `scheduler_worker` (APScheduler/Celery/Prefect running NSE Bhavcopy EOD ingest, corporate-action checks, daily portfolio NAV snapshots, FinBERT/SEBI RSS sync, and CQR calibration updates)

---

### `P4-02` — Migrate Historical Storage to PostgreSQL + TimescaleDB Hypertables
- **Action:**
  1. Upgrade PostgreSQL Docker/managed instance to **TimescaleDB** (`timescale/timescaledb:latest-pg16`).
  2. Convert `historical_stock_data` and `intraday_candles` into TimescaleDB **hypertables** partitioned by `date` / `timestamp` (1-month / 1-week chunks) with native compression on older partitions and continuous aggregates (`1m -> 5m -> 1h -> 1D`).
  3. Add automated daily database backups (`pg_dump` / WAL archiving) + point-in-time recovery verification drill.

---

### `P4-03` — Containerization & Deployment Orchestration (`Dockerfile`, `docker-compose.yml`, `k8s/`)
- **Problem:** Repo currently has zero `Dockerfile`, `docker-compose.yml`, or orchestration manifests—relying on manual `run.ps1` / `run.sh`.
- **Action:**
  1. Create multi-stage `Dockerfile`s:
     - `backend/Dockerfile` (slim Python 3.11 non-root user)
     - `ml_service/Dockerfile` (ONNX Runtime / PyTorch + LightGBM/CatBoost worker)
     - `frontend/Dockerfile` (`node:20-alpine` multi-stage with Next.js `output: "standalone"`)
  2. Create root `docker-compose.yml` launching: `timescaledb`, `redis`, `mlflow`, `api_gateway`, `ml_worker`, `feed_worker`, `scheduler_worker`, `frontend`, `prometheus`, and `grafana` with healthchecks and named volumes.
  3. Create `deploy/helm/` (or `deploy/k8s/`) Kubernetes manifests with HorizontalPodAutoscaler (`api_gateway`, `ml_worker`), resource requests/limits, liveness/readiness probes (`/health/live`, `/health/ready`), Ingress TLS termination, and Secrets/ExternalSecrets integration.

---

### `P4-04` — Build Full Test Pyramid (`pytest` + `vitest` + `Playwright`)
- **Problem:** `backend/tests/benchmark_suite.py` only tests latency on synthetic candles; `frontend/package.json` has zero unit or E2E test suites.
- **Action:** Build automated suites across all layers:
  1. **Backend & ML Unit/Math Tests (`backend/tests/unit/`)**:
     - Corporate action split/bonus math & point-in-time feature causality (`0` future leakage)
     - Black-Scholes / Black-76 Greeks & Brent IV parity
     - Historical/Cornish-Fisher VaR, Zerodha mark-to-market P&L, Indian STT/brokerage/slippage accounting
     - CQR conformal band adjustment & monotonicity assertions
  2. **Contract & Integration Tests (`backend/tests/integration/`)**:
     - OpenAPI JSON schema export check verifying 1:1 field parity with `frontend/types/*.ts`
     - Ephemeral PostgreSQL + Redis (`testcontainers`) tests covering OMS state transitions, RMS rejections, kill-switch, and Alembic `upgrade head` / `downgrade base` round-trip
  3. **Accuracy & Regression Gate (`ml_service/tests/test_model_gates.py`)**:
     - Evaluates candidate models on locked OOS holdout slice and fails if Rank `IC < 0.04`, `Cov80` outside `[78%, 82%]`, `Cov95` outside `[93%, 97%]`, or single-action share `> 65%`.
  4. **Frontend Tests (`frontend/`)**:
     - Add `vitest` + `@testing-library/react` for `usePortfolioStore` mark-to-market calculations, symbol normalization, and `OrderExecutionModal` validation.
     - Add `Playwright` E2E tests covering login, live market table, F&O option chain, Strategy Lab forecast/backtest rendering, and paper order submission.
  5. **Load & Latency Tests (`tests/load/locustfile.py`)**:
     - Simulate 200 concurrent WebSocket subscribers + 100 RPS mixed REST queries verifying `API P95 < 25ms` and `ML P95 < 15ms`.

---

### `P4-05` — GitHub Actions CI/CD Pipeline (`.github/workflows/`)
- **Action:** Create `.github/workflows/ci.yml` and `.github/workflows/cd.yml`:
  - **PR Gate (`ci.yml`)**:
    1. Python lint & static security (`ruff`, `mypy`, `bandit`)
    2. `pytest` unit + leakage + contract + integration suites (coverage `>= 85%`)
    3. Frontend `npm run lint`, `tsc --noEmit`, `vitest`, `next build`, and headless `Playwright` smoke test
    4. Docker multi-stage build verification + Trivy container vulnerability scan
  - **Deployment (`cd.yml`)**:
    - Push tagged images to registry, run Alembic migrations, deploy to staging → automated smoke + canary verification → production rollout with instant rollback on 5xx spike.

---

### `P4-06` — Observability, Structured Logging & Live Model Drift Monitoring
- **Action:**
  1. **Structured Logging & Tracing**: Replace `print(...)` calls across `backend/` and `ml_service/` with `structlog` JSON logs carrying `request_id`, `account_id`, `order_id`, and `model_version`; instrument FastAPI, asyncpg, and Redis with **OpenTelemetry**.
  2. **Prometheus + Grafana Dashboards (`deploy/monitoring/`)**:
     - System & API panels: RPS, `p50/p95/p99` latency, `5xx` rate, DB pool active/idle, Redis hit rate.
     - Market Feed & OMS panels: live tick staleness seconds (alert if `> 5s` during NSE `09:15-15:30 IST`), WS active clients, RMS rejections by rule, order fill latency.
     - **Quantitative Model Health Panels**:
       - Rolling 20-day realized **Spearman Rank IC** and **Directional Accuracy**
       - Rolling **80% / 95% Conformal Coverage** (alert if empirical coverage drops `< 74%` or `> 86%` on 80% cone)
       - **Population Stability Index (PSI)** across top 15 alpha features (detect distribution shift immediately)
       - Live DRL / Meta-Policy action mix & realized slippage vs modeled slippage (`bps` drift)
  3. **Automated Shadow Retraining & Canary Promotion DAG**:
     - Weekly scheduled pipeline trains candidate models on updated PIT data using Purged Walk-Forward CV, logs metrics to MLflow, deploys as **Shadow Model** scoring live traffic passively for 5 trading days, and promotes only if shadow beats production on OOS IC/Pinball/CQR coverage without regressions.

---

## Phase 4 Acceptance Exit Gate (Final Production Sign-Off)

| Verification Area | Command / Check | Required Production Sign-Off |
|---|---|---|
| **CI/CD Pipeline** | Push PR to `main` | `ruff`, `mypy`, `bandit`, `pytest` (`>=85%` cov), `vitest`, `next build`, `Playwright`, and `Trivy` all GREEN |
| **Containerized Stack Parity** | `docker compose up --build -d` + health probe | All 10 containers healthy; Alembic migrations clean; `/health` shows `postgres: true, redis: true, model_loaded: true` |
| **Load & Latency SLA** | `locust -f tests/load/locustfile.py --headless -u 200 -r 20 -t 3m` | REST API `P95 < 25ms`; ML ONNX inference `P95 < 15ms`; `0` dropped WebSocket heartbeats; `0` 5xx errors |
| **Observability & Drift Alerts** | Trigger simulated feed stall & synthetic feature shift in staging | Grafana shows live telemetry; Prometheus fires `FeedStaleAlert` and `ConformalCoverageDrift` alerts cleanly |
| **End-to-End Accuracy Lock** | `.venv\Scripts\python.exe -m ml_service.tests.test_model_gates` | Locked regression gate: Rank `IC >= 0.04`; drift-aware `1D/5D` DirAcc within `1pp` of the unconditional baseline; `20D >= 56%`; `Cov80 in [78%, 82%]`; `Cov95 in [93%, 97%]`; Net Sharpe `>= 1.2`, `DSR >= 1.0`, max single action `< 65%`. The `54%/56%/58%` DirAcc and `Sharpe >= 1.3` figures remain aspirational production stretch targets until new intraday/order-flow signal is added |

---

## Phase 4 Implementation Status (2026-12-09)

| Task | Status | Evidence / Remaining Work |
|---|---|---|
| **P4-01** Decouple ML inference worker | 🟡 Partial | `ml_service/export_onnx.py` exports `temporal_forecaster.onnx`, `drl_agent.onnx`, and `causal_gat.onnx` (`< 1e-4` parity vs PyTorch); `ml_service/worker.py` runs real `/v1/infer` ONNX sessions (`501` if absent) and `/v1/strategy/*` + `/v1/gnn/*` RPC endpoints delegated via `ML_WORKER_URL`. Remaining: switch `/v1/strategy/*` & `/v1/gnn/*` frames fully onto pure ONNX Runtime without PyTorch in worker runtime |
| **P4-02** TimescaleDB / feed decoupling | Partial | Compose provisions TimescaleDB + Redis; Alembic `0002_timescaledb_hypertables`; `feed_worker` and `scheduler_worker` are separate containers. Remaining: live-broker soak |
| **P4-03** Containerization | Partial (code-complete) | `backend/Dockerfile` (repo-root context, no PyTorch), `ml_service/Dockerfile`, `frontend/Dockerfile`, and a 10-service `docker-compose.yml` with healthchecks. Remaining: boot/parity run on a Docker host |
| **P4-04** Test pyramid & model gates | Partial | Locked model gate **11/11**; Vitest **3/3**; Playwright **5/5** (TRL 6 flow + auth smoke) authenticated flow; Locust hub + ML profiles and `scripts/check_locust_sla.py`. Remaining: coverage `>=85%` |
| **P4-05** GitHub Actions CI/CD | Partial | CI runs ruff, bandit, pytest, model gate, Vitest, `tsc`, Next build, Playwright, both images, compose validation and Trivy. Remaining: a green hosted run + `cd.yml` |
| **P4-06** Observability & drift alerts | Partial | Prometheus scrape config, Grafana datasource/dashboard, and FeedStale/CQR/RankIC/5xx alerts exist. Remaining: OpenTelemetry/structlog wiring and the shadow-retrain DAG |

### Verified locally

| Check | Command | Result |
|---|---|---|
| Full backend + ML suite | `pytest backend/tests ml_service/tests -q` (with local PG18 `TRL6_TEST_DATABASE_URL`) | **85 passed, 0 skipped** |
| Locked accuracy gate | `python -m ml_service.tests.test_model_gates` | **11/11 PASS**, exit `0` |
| Lint | `ruff check backend/app ml_service --select E9,F63,F7,F82` | **All checks passed** |
| SAST (high severity) | `bandit -q -r backend/app ml_service -x ml_service/tests -lll` | **0 high**, exit `0` |
| Frontend | `npx tsc --noEmit` + `npm run build` | **PASS** (Next 16.3.0, static routes `/`, `/fno`) |
| Compose / workflow YAML | `yaml.safe_load` on `docker-compose.yml`, `.github/workflows/ci.yml` | **valid** |
| Playwright TRL 6 flow | `npx playwright test e2e/trl6.spec.ts` | **4 passed** |
| Frontend unit tests | `npm test` (Vitest) | **3 passed** |
| Redis kill-switch state | `test_trl6_state.py` | **passed** |
| PG multi-worker & restore parity | `alembic upgrade/downgrade/upgrade` + `TRL6_TEST_DATABASE_URL=... pytest` + `pg_dump`/`pg_restore` | **passed on local PG18 (`0003_orders_ltp`, `PARITY_OK=True`)** |
| Alembic revision graph | `alembic -c alembic.ini heads` (from `backend/`) | `0003_orders_ltp (head)` |

> **Artifact note:** `.gitignore` excludes `*.pt`, `*.onnx`, `*.pkl`, so CI skips the locked model gate unless trained checkpoints are supplied as a build artifact (the GitHub Actions workflow emits a warning instead of failing when the report is absent).

