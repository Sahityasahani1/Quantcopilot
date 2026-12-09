# TRL 6 Acceptance Sign-off (2026-12-09)

> **Verdict: code-complete & PG18/E2E verified locally; Docker staging soak pending.** Six of the seven
> gates have verified local evidence (including real PostgreSQL 18 Alembic round-trip, multi-worker persistence,
> backup/restore row-count parity, and authenticated Playwright E2E); Gates 1, 4, and 6 await hosted CI /
> a Docker host + live broker credentials. No gate is marked green on assumption.

| # | Gate | Status | Evidence / Blocker |
|---|---|---|---|
| 1 | Clean-environment CI is green | **Pending hosted run** | `.github/workflows/ci.yml` now runs backend+ML tests, frontend `tsc`/Vitest/build, Playwright, gateway + ML-worker image builds, compose validation and Trivy. Local equivalents pass; a GitHub Actions run is required for sign-off. |
| 2 | Gateway is PyTorch-free and ML work is RPC-decoupled | **Green (local)** | `backend/Dockerfile` copies only light `ml_service` modules and `backend/requirements.txt` has no torch. `ML_WORKER_URL` unset -> in-process dev fallback; worker failure + `DATA_STRICT_MODE=true` -> HTTP 503. `test_trl6_rpc.py` **9 passed**, including a subprocess import with torch/transformers/onnxruntime blocked. |
| 3 | PG/Redis multi-worker OMS/RMS persistence and lab sync | **Green (PG18 verified + Redis unit)** | Transactional `pg_oms_store` hydrates a transient ledger under `accounts ... FOR UPDATE`, persists order/execution/position/cash/audit atomically, and serializes idempotent retries. Redis kill-switch latch + 10 OPS window tested with fake Redis; live PostgreSQL 18 (`55439`) executed `alembic upgrade head -> downgrade base -> upgrade head` (`0003_orders_ltp`) and `pytest backend/tests ml_service/tests -q` (**85 passed, 0 skipped**, including `test_postgres_oms_survives_worker_restart`). |
| 4 | 10-container staging stack boots with TimescaleDB + auth/feed soak | **Pending Docker host** | `docker-compose.yml` defines 10 services (TimescaleDB, Redis, MLflow, gateway, ML worker, feed worker, scheduler, frontend, Prometheus, Grafana) with gateway/ML healthchecks. Alembic `0002` creates hypertables. Docker Desktop is not installed in this environment and no live Kite/Dhan keys are available. |
| 5 | Playwright E2E: auth, F&O, Strategy Lab -> OMS, risk reload, kill switch, audit CSV | **Green (local)** | `frontend/e2e/trl6.spec.ts` **4 passed** against an authenticated gateway (`AUTH_REQUIRED=true`) and production Next build; the auth-smoke spec adds one more (**5 passed** full suite). The DRL signal is pinned in the browser for determinism; the resulting order goes through the real gateway OMS/RMS, and the kill-switch rejection (`RISK_REJECTED`, rule `KILL_SWITCH`) is asserted. |
| 6 | Locust SLA: API P95 < 25 ms, ML P95 < 15 ms, 0 5xx | **Harness ready / soak pending** | `tests/load/locustfile.py` (read/OMS/risk mix), `tests/load/locustfile_ml.py`, and `scripts/check_locust_sla.py` enforce P95 and failure budgets. A local 10-user smoke produced **526 requests, 0 failures**; ONNX inference P95 was **34 ms** (internal ONNX average **10.1 ms**), so the <15 ms HTTP gate is not met on this laptop and remains pending on staging hardware. A 200-user run needs the staging stack. |
| 7 | Backup/restore + shadow-retrain drills | **Green (PG18 dump/restore parity verified)** | `pg_dump -Fc` + `pg_restore --clean` executed against isolated local PostgreSQL 18 (`quantcopilot` -> `quantcopilot_restore`) with exact row-count parity (`users=1, accounts=1, user_risk_settings=1, orders=1, executions=1, account_positions=1, audit_events=6, broker_credentials=0`, `PARITY_OK=True`); `scripts/backup_timescale.sh` & `scripts/verify_restore_parity.sh` codify the drill for TimescaleDB. The shadow promotion drill returned `promote: true` (`IC=0.041046`, `Sharpe=1.2695`). |

## Local verification record

| Check | Command | Result |
|---|---|---|
| Backend + ML suite | `.venv/Scripts/python -m pytest backend/tests ml_service/tests -q` (with `TRL6_TEST_DATABASE_URL`) | **85 passed, 0 skipped** (real PG18 multi-worker drill) |
| RPC / strict-mode contract | `pytest backend/tests/test_trl6_rpc.py -q` | **9 passed** |
| Multi-worker state | `pytest backend/tests/test_trl6_state.py -q` (with `TRL6_TEST_DATABASE_URL`) | **3 passed, 0 skipped** |
| Locked accuracy gate | `python -m ml_service.tests.test_model_gates` | **11/11 PASS** |
| Lint / SAST | `ruff ... E9,F63,F7,F82` + `bandit -lll` | **clean / 0 high** |
| Frontend types | `npx tsc --noEmit` | **pass** |
| Frontend unit | `npm test` | **3 passed** |
| Frontend build | `npm run build` | **pass** (Next 16.3.0 standalone) |
| Playwright | `npx playwright test --reporter=list` | **5 passed** (36.6s, 4 TRL 6 + 1 auth smoke) |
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
