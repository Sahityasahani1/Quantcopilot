# QuantCopilot AI — Deployment & Production Runbook

This guide covers both the single-VM Docker Compose production path (`docker-compose.prod.yml`) and the Kubernetes Kustomize staging/production release path (`deploy/k8s/` + `.github/workflows/cd.yml`).

---

## 1. Prerequisites

- **Containers / Cluster:** Docker Engine + Compose v2 (for VM deploy) or Kubernetes cluster with `cert-manager`, NGINX Ingress Controller (supporting WebSockets), and an RWX/ROM storage class for `checkpoints-pvc`.
- **PostgreSQL/TimescaleDB & Redis:** Managed services (recommended) or enable `deploy/k8s/components/in-cluster-datastores` in the Kustomize overlay.
- **ML Model Checkpoints:** Stored in object storage or release assets matching `ml_service/checkpoint_manifest.json` (`ensemble_forecaster.pkl`, `temporal_forecaster.pt`, `temporal_forecaster.onnx`, `causal_gat.pt`, `causal_gat.onnx`, `drl_agent.pt`, `drl_agent.onnx`, `meta_labeling.pkl`, `finbert_int8.onnx` + calibration JSONs).
- **DNS & TLS:** Point `app.staging.example.com` and `app.example.com` to your Ingress load balancer.

---

## 2. Option A — Single-VM Docker Compose (`.env.production`)

1. **Create production env file:**
   ```bash
   cp .env.production.example .env.production
   ```
   Fill in `POSTGRES_PASSWORD`, `SECRET_KEY` (>= 32 chars), `CORS_ORIGINS`, `NEXT_PUBLIC_API_URL`, `NEXT_PUBLIC_WS_URL`, `GRAFANA_ADMIN_*`, and broker feed credentials (`FEED_MODE=KITE` / `KITE_*`).
   `backend/app/config.py` (`Settings.validate_production_settings()`) fails startup if `DATA_STRICT_MODE=false`, `AUTH_REQUIRED=false`, `POSTGRES_PASSWORD=postgres`, `SECRET_KEY` is weak, `ML_WORKER_URL` is unset, or `CORS_ORIGINS` contains `*`.

2. **Place checkpoints locally:** Copy all required model artifacts into `ml_service/checkpoints/` and verify:
   ```bash
   python -m ml_service.checkpoint_sync --verify
   ```

3. **Run database migrations (`alembic -c alembic.ini upgrade head`):**
   ```bash
   docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.production up -d timescaledb redis
   docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.production --profile migrate run --rm migrate
   ```
   Alembic migrations (`0001_phase3_oms_auth` through `0005_intraday_bars`) are idempotent with `initialize_database_schema`.

4. **Boot full stack behind TLS reverse proxy:**
   ```bash
   docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.production up -d --build
   ```
   PostgreSQL (`5432`), Redis (`6379`), MLflow (`5000`), Prometheus (`9090`), and Grafana (`3002`) bind only to `127.0.0.1`. Route public `/api` and `/ws` -> `127.0.0.1:8000` (with WebSocket `Upgrade` headers) and `/` -> `127.0.0.1:3000`.

---

## 3. Option B — Kubernetes (Kustomize + GitHub Actions CD)

### 3.1 Manifest layout
- `deploy/k8s/base/` — `Namespace`, `ConfigMap`, managed `ExternalName` datastore services, `checkpoints-pvc` + `checkpoints-sync` Job, `alembic-migrate` Job, `api-gateway`, `ml-worker` (with `verify-checkpoints` initContainer + read-only PVC mount), `feed-worker`, `scheduler-worker`, `frontend`, `Ingress`, and internal-only `prometheus` + `grafana`.
- `deploy/k8s/components/in-cluster-datastores/` — Optional self-contained `timescaledb` + `redis` `StatefulSet`s with PVCs, probes, and daily `pg_dump` backup `CronJob`.
- `deploy/k8s/overlays/staging/` & `deploy/k8s/overlays/production/` — Environment patches for `ENVIRONMENT`, `CORS_ORIGINS`, Ingress host/TLS secret, and replicas.

### 3.2 Provision secrets out-of-band
Use `deploy/k8s/secret.example.yaml` as a reference and create the secret directly in the cluster (never commit real values):
```bash
kubectl create secret generic quantcopilot-secrets -n quantcopilot \
  --from-literal=POSTGRES_USER=quantcopilot \
  --from-literal=POSTGRES_PASSWORD='<strong-password>' \
  --from-literal=SECRET_KEY='<32-plus-random-chars>' \
  --from-literal=REDIS_URL='redis://redis.quantcopilot.svc.cluster.local:6379/0' \
  --from-literal=GF_SECURITY_ADMIN_USER='qc-admin' \
  --from-literal=GF_SECURITY_ADMIN_PASSWORD='<strong-grafana-password>' \
  --from-literal=CHECKPOINT_BASE_URL='https://artifacts.example.com/quantcopilot/checkpoints/v1'
```

### 3.3 Dry-run & manual deploy
```bash
kubectl apply --dry-run=server -k deploy/k8s/overlays/staging
kubectl apply -k deploy/k8s/overlays/staging
kubectl wait --for=condition=complete job/alembic-migrate -n quantcopilot --timeout=300s
```

### 3.4 GitHub Environments & Secrets for `.github/workflows/cd.yml`
Create GitHub environments **`staging`** and **`production`** (add required reviewers on `production`):
- **Secrets:** `KUBE_CONFIG_STAGING`, `KUBE_CONFIG_PRODUCTION`
- **Variables:** `DEPLOY_ENABLED=true`, `CHECKPOINT_SYNC_ENABLED=true` (when pulling via `checkpoints-sync`), `PUBLIC_API_URL`, `PUBLIC_WS_URL`, `STAGING_API_URL`, `PRODUCTION_API_URL`

Tagging `vX.Y.Z` (or running `workflow_dispatch`) builds & pushes:
- `ghcr.io/<owner>/quantcopilot-api:<tag|sha>`
- `ghcr.io/<owner>/quantcopilot-ml:<tag|sha>`
- `ghcr.io/<owner>/quantcopilot-frontend:<tag|sha>`
then deploys **Staging -> Alembic Migrate -> Rollout -> Smoke** and waits for manual approval before **Production -> Alembic Migrate -> Rollout -> Smoke**.

---

## 4. Model Checkpoints Refresh & Verification

When new model checkpoints are promoted:
1. Place updated artifacts in `ml_service/checkpoints/` and regenerate the SHA-256 manifest:
   ```bash
   python -m ml_service.checkpoint_sync --generate --version <new-version> --verify
   ```
2. Upload the `checkpoints/` artifacts to your `CHECKPOINT_BASE_URL` storage prefix and commit the updated `ml_service/checkpoint_manifest.json`.
3. Re-run `checkpoints-sync` (or trigger CD with `CHECKPOINT_SYNC_ENABLED=true`) before restarting `ml-worker`.

---

## 5. Health Checks, Strict Feeds & First User Bootstrap

- **Probes:**
  - `/health/live` -> `200 {"status": "ALIVE"}`
  - `/health/ready` -> `200 {"status": "HEALTHY"}` only when both PostgreSQL and Redis respond; returns **`503`** when degraded. (`ml_worker` `/health/ready` returns `503` until all `MODEL_FILES` exist.)
  - `/health` -> `200` summary (`HEALTHY` / `DEGRADED`) for dashboards.
  - `/metrics` -> Keep internal/cluster-only via Ingress/proxy rules.
- **Strict Mode & L2 Availability:** With `DATA_STRICT_MODE=true`, Level-2 order book depth and L2-dependent alpha factors remain explicitly `503` / unavailable unless live broker L2 credentials are active.
- **First Admin User:** Register the initial `RISK_ADMIN` account via `POST /api/v1/auth/register` (`{"email": "...", "password": "...", "role": "RISK_ADMIN"}`). Once one `RISK_ADMIN` exists, subsequent `RISK_ADMIN` self-registrations are blocked (`HTTP 403`).

---

## 6. Rollback & Incident Contacts

- **Automated Rollback:** `.github/workflows/cd.yml` runs `kubectl rollout undo` across `api-gateway`, `ml-worker`, `feed-worker`, `scheduler-worker`, and `frontend` if rollout status or post-deploy smoke checks fail.
- **Manual Rollback:**
  ```bash
  kubectl rollout undo deployment/api-gateway deployment/ml-worker deployment/frontend -n quantcopilot
  ```
  (Or re-run `cd.yml` `workflow_dispatch` targeting the previous release tag.)
- **Incident Contacts / Alert Routing (configure before go-live):**
  - Primary On-Call / Platform Owner: `<replace-with-oncall@domain>`
  - Risk / Trading Desk Escalation: `<replace-with-risk-desk@domain>`
  - Alertmanager Receiver (Slack / PagerDuty): `<replace-with-webhook-or-routing-key>`
