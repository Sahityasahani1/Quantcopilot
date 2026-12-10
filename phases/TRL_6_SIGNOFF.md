# TRL 6 Acceptance Sign-off (2026-12-09)

> **Verdict: hosted CI + PG18 + E2E verified green (5/7 gates green); Docker staging & 200-user soak pending.** Five of the seven
> gates are now green (hosted GitHub Actions CI, RPC-decoupled PyTorch-free gateway, real PostgreSQL 18 Alembic +
> multi-worker persistence, authenticated Playwright E2E, and backup/restore + shadow retrain); Gates 4 and 6 await
> a Docker staging host + live broker credentials + staging load soak. No gate is marked green on assumption. The merge preserves both the
> TRL 6 work (RPC split, PG/Redis OMS, zero-synthetic policy, E2E) and the incoming Equity Terminal /
> `live_market_service` / customer-portfolio features; the zero-synthetic truthfulness gate and the full merged
> suite pass on this tree.

| # | Gate | Status | Evidence / Blocker |
|---|---|---|---|
| 1 | Clean-environment CI is green | **Green (hosted CI verified)** | `.github/workflows/ci.yml` run [`48365999976`](https://github.com/Sahityasahani1/Quantcopilot/actions/runs/48365999976) on `main` (`33208bc`) passed all 4 jobs: `Backend + ML gates`, `Frontend typecheck + build`, `Playwright auth + OMS smoke`, and `Container image build` (API gateway, ML worker, frontend Docker builds, `docker compose config`, and Trivy scan). |
| 2 | Gateway is PyTorch-free and ML work is RPC-decoupled | **Green (local)** | `backend/Dockerfile` copies only light `ml_service` modules and `backend/requirements.txt` has no torch. `ML_WORKER_URL` unset -> in-process dev fallback; worker failure + `DATA_STRICT_MODE=true` -> HTTP 503. `test_trl6_rpc.py` **9 passed**, including a subprocess import with torch/transformers/onnxruntime blocked. |
| 3 | PG/Redis multi-worker OMS/RMS persistence and lab sync | **Green (PG18 verified + Redis unit)** | Transactional `pg_oms_store` hydrates a transient ledger under `accounts ... FOR UPDATE`, persists order/execution/position/cash/audit atomically, and serializes idempotent retries. Redis kill-switch latch + 10 OPS window tested with fake Redis; live PostgreSQL 18 (`55432`) executed `alembic upgrade head -> downgrade base -> upgrade head` (`0003_orders_ltp`) and the full merged suite passed (**90 passed, 0 skipped**, including `test_postgres_oms_survives_worker_restart` and the merged `test_financial_accounting.py`). Two independent uvicorn workers on 8010/8011 sharing one PG database and `SECRET_KEY` proved register-on-A / login+order-on-B / order+risk-visible-on-A. |
| 4 | 10-container staging stack boots with TimescaleDB + auth/feed soak | **Pending Docker host** | `docker-compose.yml` defines 10 services (TimescaleDB, Redis, MLflow, gateway, ML worker, feed worker, scheduler, frontend, Prometheus, Grafana) with gateway/ML healthchecks. Alembic `0002` creates hypertables. Docker Desktop is not installed in this environment and no live Kite/Dhan keys are available. |
| 5 | Playwright E2E: auth, F&O, Strategy Lab -> OMS, risk reload, kill switch, audit CSV | **Green (local)** | `frontend/e2e/trl6.spec.ts` **4 passed** against an authenticated gateway (`AUTH_REQUIRED=true`, PG-backed, production standalone Next build); the auth-smoke spec adds one more (**5 passed** full merged suite, 26.5s). The DRL signal is pinned in the browser for determinism; the resulting order goes through the real gateway OMS/RMS, and the kill-switch rejection (`RISK_REJECTED`, rule `KILL_SWITCH`) is asserted. |
| 6 | Locust SLA: API P95 < 25 ms, ML P95 < 15 ms, 0 5xx | **Harness ready / soak pending** | `tests/load/locustfile.py` (read/OMS/risk mix), `tests/load/locustfile_ml.py`, and `scripts/check_locust_sla.py` enforce P95 and failure budgets. A local 10-user smoke produced **526 requests, 0 failures**; ONNX inference P95 was **34 ms** (internal ONNX average **10.1 ms**), so the <15 ms HTTP gate is not met on this laptop and remains pending on staging hardware. A 200-user run needs the staging stack. |
| 7 | Backup/restore + shadow-retrain drills | **Green (PG18 dump/restore parity verified)** | `pg_dump`/`scripts/backup_timescale.sh` -> restore into `quantcopilot_restore`, then `scripts/verify_restore_parity.sh` returned **PASS** across 8 OMS/auth tables (e.g. `users 5/5`, `orders 6/6`, `audit_events 34/34`). The shadow promotion drill returned `promote: true` (`IC=0.041046`, `Sharpe=1.2695`). TimescaleDB hypertable-specific restore remains a staging-only step. |

## Local verification record

| Check | Command | Result |
|---|---|---|
| Backend + ML suite | `.venv/Scripts/python -m pytest backend/tests ml_service/tests -q` (with `TRL6_TEST_DATABASE_URL`) | **90 passed, 0 skipped** (real PG18 multi-worker drill, merged suite) |
| Backend + ML suite (no PG) | same command, `TRL6_TEST_DATABASE_URL` unset | **89 passed, 1 skipped** (PG-only test skipped) |
| RPC / strict-mode contract | `pytest backend/tests/test_trl6_rpc.py -q` | **9 passed** |
| Multi-worker state | `pytest backend/tests/test_trl6_state.py -q` (with `TRL6_TEST_DATABASE_URL`) | **3 passed, 0 skipped** |
| Locked accuracy gate | `python -m ml_service.tests.test_model_gates` | **11/11 PASS** |
| Lint / SAST | `ruff ... E9,F63,F7,F82` + `bandit -lll` | **clean / 0 high** |
| Frontend types | `npx tsc --noEmit` | **pass** |
| Frontend unit | `npm test` | **3 passed** |
| Frontend build | `npm run build` | **pass** (Next 16.3.0 standalone) |
| Playwright | `npx playwright test --reporter=list` | **5 passed** (26.5s, 4 TRL 6 + 1 auth smoke) |
| Compose / CI YAML | `yaml.safe_load` | **valid** |
| Alembic round-trip & head | `alembic -c alembic.ini upgrade head -> downgrade base -> upgrade head` | **0003_orders_ltp (head)** (`exit 0` on PG18) |
| Backup & restore parity | `pg_dump -Fc` + `pg_restore` -> row counts across 8 OMS tables | **PARITY_OK=True** |

## How to close the remaining gates

```bash
# Gate 1
git push && gh run watch

# Gates 3/4/6/7 (on a Docker host)
cp .env.staging.example .env   # fill live broker + random secrets
docker compose up --build -d
docker compose ps
TRL6_TEST_DATABASE_URL=postgresql://... pytest backend/tests/test_trl6_state.py -q
locust -f tests/load/locustfile.py --headless -H http://127.0.0.1:8000 \
  -u 200 -r 20 -t 3m --csv=backups/locust_trl6
python scripts/check_locust_sla.py --prefix backups/locust_trl6 --max-p95-ms 25
locust -f tests/load/locustfile_ml.py --headless -H http://127.0.0.1:8100 \
  -u 100 -r 10 -t 2m --csv=backups/locust_trl6_ml
python scripts/check_locust_sla.py --prefix backups/locust_trl6_ml --max-p95-ms 15
ALLOW_DESTRUCTIVE_RESTORE=1 RESTORE_DB=quantcopilot_restore \
  ./scripts/backup_timescale.sh restore backups/quantcopilot_<ts>.sql.gz
SOURCE_DB=quantcopilot TARGET_DB=quantcopilot_restore ./scripts/verify_restore_parity.sh
```

> **Staging is fail-closed:** `ENVIRONMENT=staging` refuses to boot with default
> `POSTGRES_PASSWORD`, a short/placeholder `SECRET_KEY`, `AUTH_REQUIRED=false`, or an
> unset `ML_WORKER_URL`. `DATA_STRICT_MODE=true` turns a worker outage into HTTP 503
> instead of silently degrading to in-process inference.
