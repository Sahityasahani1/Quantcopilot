# Deployment Gap Remediation Implementation Plan

Status: Implemented — Phases 1–4 delivered (2026-12-26); CI baseline and container runtime fixes verified locally (2026-12-29). Remaining operator-supplied prerequisites are listed in §11.
Scope: Make QuantCopilot AI deployable to a real staging/production environment from this repository with repeatable, verifiable releases.

Current verdict (original, 2026-12-25): **the application is deployable, but not yet turnkey.** The application code builds and passes tests, and CI/container/Kubernetes scaffolding exists, but the release workflow (`cd.yml`), Kubernetes manifests, model-artifact delivery, and production runtime configuration have gaps that would block a first real deployment.

Current verdict (updated, 2026-12-29): **the repository side of the deployment gap is closed; a first real staging/production deployment still needs environment-specific operator inputs.** Phases 1–4 are implemented and pushed on `main` (commits `3a710f5`, `dbbc55e`, `10b0900`, `f5f069d`, `58f1e28`). See §11 for the implementation record, verification evidence, and remaining external prerequisites.

---

## 1. Goals and non-goals

### Goals
1. A tagged release (`vX.Y.Z`) or manual dispatch builds all three images (API gateway, ML worker, frontend) from the correct build contexts and pushes them to GHCR.
2. A staging deployment can be performed end-to-end (migrations → rollout → smoke checks) without manual commands.
3. A production deployment is gated by manual approval, production config validation, and smoke checks.
4. ML model checkpoints are delivered deterministically to workers; missing artifacts fail readiness instead of silently starting.
5. The documented single-VM `docker compose` path also works with production-grade settings.
6. Deployment docs and regression checks prevent the same gaps from returning.

### Non-goals
- No change to trading/model strategy, alpha logic, or UI features.
- No live broker order routing (paper broker and existing execution path remain as-is).
- No new cloud vendor lock-in; managed Postgres/Redis and object storage are supported as prerequisites.
- No multi-region HA or autoscaling tuning beyond existing HPA manifests.

---

## 2. Gap summary

| # | Gap | Impact | Fix phase |
|---|---|---|---|
| G1 | `cd.yml` builds API image with `context: ./backend`, but `backend/Dockerfile` expects repo root | Release image build fails | Phase 1 |
| G2 | CD logs in/pushes only on tag pushes; manual dispatch does not push | Manual releases produce no deployable image | Phase 1 |
| G3 | CD image names (`ghcr.io/<owner>/quantcopilot-api:<tag>`) do not match k8s manifests (`ghcr.io/quantcopilot/api:latest`) | Deploy pulls wrong/nonexistent images | Phase 1, 3 |
| G4 | Deploy job only validates YAML; `kubectl apply` / `alembic upgrade` are commented out; no rollout verification | No automated deployment or migration | Phase 1, 4 |
| G5 | K8s manifests have no Postgres/TimescaleDB or Redis workloads/services | API pods point at missing services | Phase 3 |
| G6 | K8s has no model-checkpoint volume; `.dockerignore` excludes `ml_service/checkpoints`; ML worker `/health/ready` returns 503 when models are missing | ML worker never becomes ready | Phase 3 |
| G7 | Frontend `NEXT_PUBLIC_API_URL` / `WS_URL` are baked at build time and default to `127.0.0.1:8000` / `ws://127.0.0.1:8000` | Public frontend talks to end-user localhost | Phase 1, 2 |
| G8 | Compose defaults are development-only (`AUTH_REQUIRED=false`, `DATA_STRICT_MODE=false`, `ENVIRONMENT=development`, default secrets); no migration service; frontend depends only on `service_started` | Public compose deployment is insecure or fails strict validation when switched to production | Phase 2 |
| G9 | `/health/ready` returns HTTP 200 even when `status=DEGRADED` (Postgres/Redis down) | K8s readiness probes route traffic to unhealthy pods | Phase 2 |
| G10 | Monitoring scrape targets use compose names (`api_gateway`, `ml_worker`), while k8s Services are `api-gateway`, `ml-worker`; Prometheus/Grafana are not deployed in k8s | Broken dashboards/alerting in cluster | Phase 3 |
| G11 | Container images and Playwright E2E have not been run locally (Docker not installed); CI image builds have no runtime smoke test | Packaging bugs found only after deploy | Phase 1 |
| G12 | Production requires `DATA_STRICT_MODE=true` and real feeds/creds; without broker/L2 feeds, some UI signals intentionally stay unavailable | Users see unavailable states if feeds are misconfigured | Phase 2 (docs/config) |

---

## 3. Phase 0 — Baseline and guardrails (0.5 day)

**Tasks**
1. Run the local baseline and record results:
   - `pytest backend/tests ml_service/tests -q`
   - `cd frontend && npx tsc --noEmit && npm test && npm run build`
   - `python -m ml_service.tests.test_model_gates`
   - `docker compose config --quiet`
2. Verify CI workflow health in GitHub Actions for `main`; fix any pre-existing failures before changing pipelines.
3. Create GitHub environments `staging` and `production` with:
   - required reviewers on `production`;
   - secrets: `KUBE_CONFIG_STAGING`, `KUBE_CONFIG_PRODUCTION`, `GHCR_READ_TOKEN` (if cluster pull secret needs one), `CHECKPOINT_STORAGE_*` (see Phase 3);
   - variables: `STAGING_API_URL`, `PRODUCTION_API_URL`, registry prefix if not the repo owner.
4. Freeze a canonical registry/image convention, e.g.:
   - `ghcr.io/sahityasahani1/quantcopilot-api`
   - `ghcr.io/sahityasahani1/quantcopilot-ml`
   - `ghcr.io/sahityasahani1/quantcopilot-frontend`
   (Use `${{ github.repository_owner }}` in workflows and matching names in manifests.)

**Exit criteria:** baseline green; environments and naming convention documented.

---

## 4. Phase 1 — Fix release pipeline (`cd.yml`, `ci.yml`, images) (1–2 days)

### 4.1 Fix `cd.yml` build contexts and push behavior
Files: `.github/workflows/cd.yml`

- API gateway build:
  ```yaml
  - name: Build API Gateway image
    uses: docker/build-push-action@v6
    with:
      context: .
      file: ./backend/Dockerfile
      platforms: linux/amd64
      push: true
      tags: |
        ghcr.io/${{ github.repository_owner }}/quantcopilot-api:${{ github.ref_name }}
        ghcr.io/${{ github.repository_owner }}/quantcopilot-api:${{ github.sha }}
  ```
- Log in to GHCR for both tag pushes and `workflow_dispatch` (remove the `if: github.event_name == 'push'` guard or change to `if: github.event_name != 'pull_request'`).
- Set `push: true` for all three images; add `platforms: linux/amd64` (and `linux/arm64` only if needed).
- Frontend image build arguments:
  ```yaml
  build-args: |
    NEXT_PUBLIC_API_URL=${{ vars.PUBLIC_API_URL }}
    NEXT_PUBLIC_WS_URL=${{ vars.PUBLIC_WS_URL }}
    NEXT_PUBLIC_AUTH_REQUIRED=true
  ```
- For environment-specific frontend builds, build the frontend twice (staging/production) or use same-origin URLs (`https://<host>`) so a single image matches every environment through the ingress.
- Add concurrency and retention settings for release images.

### 4.2 Runtime smoke tests in CI (`ci.yml` containers job)
Files: `.github/workflows/ci.yml`

- After building the API image, run it with minimal env and assert `GET /health/live` returns 200. This catches missing copied `ml_service` modules or import regressions.
- After building the ML worker image, start it with a fixture checkpoint directory and assert `/health/live` is 200 and `/health/ready` reports clearly (200 when artifacts mounted, 503 when not).
- Start the frontend image and assert `GET /` is 200.
- Run `docker compose up -d --build` with a CI test env file and smoke `/health/live`; tear down afterwards. This validates the compose path (currently untested).
- Keep Trivy scan but move from `exit-code: "0"` to fail on CRITICAL after triaging current findings (or document a temporary allowlist).

### 4.3 Verify backend image dependency boundary
Files: `backend/Dockerfile` (only if smoke finds missing modules)

- Current gateway image intentionally copies only `ml_service/__init__.py`, `ai_audit_service.py`, `options_math.py`, `portfolio_risk.py`; heavier imports are wrapped in `try/except ImportError`.
- Confirm imports in `app/routers/fno.py`, `strategy.py`, `news_scheduler.py`, `daily_gnn_service.py`, `websocket.py` degrade gracefully in the container and that worker RPC (`ML_WORKER_URL`) handles strategy/GNN/FNO endpoints as intended.
- If any router returns a 500 instead of an explicit unavailable/worker-degraded response, fix the optional import handling; do not copy PyTorch into the gateway image.

### 4.4 Optional: build ML image with checkpoints (choose one in Phase 3)
- Prefer a **separate release-artifact flow** (initContainer pulls checkpoints into a PVC) to keep the ML image small and model artifacts versioned independently.
- Alternative: dedicated `ml_service/Dockerfile.release` that downloads checkpoints from object storage or a GitHub Release during build. Do not remove the root `.dockerignore` checkpoint exclusion for the default build context.

**Exit criteria:**
- Manual `workflow_dispatch` pushes all three images to GHCR with the canonical names.
- CI containers job proves API, ML worker, and frontend images boot.

---

## 5. Phase 2 — Production runtime configuration and Compose path (1–2 days)

### 5.1 Add production env template and documentation
Files: `.env.production.example`, `deploy/README.md` (new)

Required values:
- `ENVIRONMENT=production`
- `DATA_STRICT_MODE=true` (enforced by `validate_production_settings()`, startup fails otherwise)
- `AUTH_REQUIRED=true`
- `POSTGRES_*` pointing at managed/real database with non-default password
- `SECRET_KEY` ≥ 32 random chars
- `REDIS_URL`
- `ML_WORKER_URL`
- `CORS_ORIGINS=["https://<public-host>"]` (no wildcard)
- `NEXT_PUBLIC_API_URL=https://<public-host>`, `NEXT_PUBLIC_WS_URL=wss://<public-host>`, `NEXT_PUBLIC_AUTH_REQUIRED=true` (build-time args)
- Feed credentials: `FEED_MODE=KITE` + `KITE_*` (or Yahoo feeds) per chosen data strategy. Document that L2 alpha factors and strict-mode-only endpoints remain explicitly unavailable without live broker depth.
- Grafana admin credentials (never defaults).

Also document account bootstrap / registration flow and admin roles for the first user.

### 5.2 Add production Compose override
Files: `docker-compose.prod.yml` (new), `docker-compose.yml` (small adjustments)

- `docker-compose.prod.yml`:
  - `api_gateway`: `ENVIRONMENT=production`, `DATA_STRICT_MODE=true`, `AUTH_REQUIRED=true`, strong secrets from `.env`, `CORS_ORIGINS` from env; remove hard-coded dev defaults where possible; `restart: unless-stopped`; `depends_on` conditions: `timescaledb: service_healthy`, `redis: service_healthy`, `ml_worker: service_healthy`.
  - `frontend`: `depends_on: api_gateway: condition: service_healthy`; build args from `.env`; `restart: unless-stopped`.
  - `ml_worker`: healthcheck already exists; mount checkpoints read-only; `restart: unless-stopped`.
  - `feed_worker`, `scheduler_worker`: shared env + `restart: unless-stopped`; pass `FEED_MODE` and credentials.
  - Do not publish `timescaledb`, `redis`, `mlflow`, `prometheus`, `grafana` ports publicly in production override (internal network only; expose only frontend/API through reverse proxy).
- Add a one-shot `migrate` service (same API image):
  ```yaml
  migrate:
    build: { context: ., dockerfile: backend/Dockerfile }
    command: ["alembic", "-c", "alembic.ini", "upgrade", "head"]
    env_file: .env
    depends_on:
      timescaledb: { condition: service_healthy }
    profiles: ["migrate"]
  ```
  or use a startup/init step documented in the runbook. Verify idempotency with the existing `initialize_database_schema` boot path.
- Prefix compose project name or ports to avoid conflicts when both dev and prod stacks run.

### 5.3 Readiness semantics and health checks
Files: `backend/app/main.py`, `backend/tests/`

- Separate liveness from readiness:
  - `/health/live` stays 200 while process is alive.
  - `/health/ready` returns **503** with the same JSON body when Postgres or Redis is not connected; returns 200 only when both are connected.
  - `/health` can keep returning 200 with `DEGRADED` for dashboards, or align with `/health/ready`; document the choice.
- Update/add tests covering ready=200 healthy and ready=503 degraded (mock pools).
- Verify Docker healthcheck and k8s probes use `/health/ready` for readiness and `/health/live` for liveness.
- Optionally protect `/metrics` behind auth/network policy or document that it is scraped only inside the cluster.

**Exit criteria:**
- `docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.production up -d --build` on a test VM reaches healthy API/ML/frontend with strict mode on.
- First real user can register/login; demo bypass is absent outside development.

---

## 6. Phase 3 — Complete Kubernetes manifests (2–3 days)

### 6.1 Restructure manifests for reusable environments
Files: `deploy/k8s/**`

- Convert `deployments.yaml` into a kustomize base plus overlays (`staging`, `production`) or keep a single file plus overlays; set:
  - canonical image names and tags (CI updates tag to `github.sha`/release tag via `kubectl set image` or kustomize `images:`);
  - real ingress host per environment (`app.staging.example.com`, `app.example.com`);
  - replicas/resources per environment.
- Add `imagePullSecrets` if GHCR packages are private.

### 6.2 Database and Redis
- **Recommended:** use managed PostgreSQL/TimescaleDB and managed Redis; create ExternalName Services (or direct hostnames in `ConfigMap`/`Secret`) named `timescaledb` and `redis` in the namespace so existing env values resolve. Document backups, extensions (`timescaledb`), and TLS requirements.
- **Self-contained option:** add `StatefulSet` + `Service` + PVC (and backup CronJob) for Postgres/TimescaleDB and Redis, with readiness probes. Do not run production DBs without PVC/backup.

### 6.3 Secrets
- Add `deploy/k8s/secret.example.yaml` documenting required keys (`POSTGRES_USER`, `POSTGRES_PASSWORD`, `SECRET_KEY`, `REDIS_URL`, feed/broker creds, `GF_SECURITY_ADMIN_PASSWORD`, checkpoint storage keys).
- Create the real secret out-of-band (`kubectl create secret generic quantcopilot-secrets ...`) or via External Secrets Operator; never commit values.

### 6.4 ML checkpoints delivery
- Store `.onnx/.pt/.pkl` checkpoints in object storage (S3/GCS/Azure Blob) or publish them as a release artifact with SHA-256 manifest.
- Add a `checkpoints-pvc` (ReadWriteMany or per-pod ReadOnlyMany depending on storage class) populated by an initContainer that downloads and verifies the artifact (or a `checkpoints-sync` Job).
- Mount the PVC read-only at `/app/ml_service/checkpoints` in `ml-worker`, `feed-worker`, and `scheduler-worker`.
- Ensure `ml_service/worker.py` readiness (`/health/ready`) fails until all required `MODEL_FILES` exist; confirm k8s readiness probe uses it (already does).
- Add a `checkpoint_manifest.json` (paths + SHA-256 + version) and verification step in CD; fail deployment if checksums mismatch or required files are missing.

### 6.5 Migrations and rollout ordering
- Add a Kubernetes `Job` (Helm hook / Argo sync hook / pipeline step) running `alembic -c alembic.ini upgrade head` before updating API deployments.
- In CD deploy job:
  1. configure kubeconfig from environment secret;
  2. run migration Job and wait for completion;
  3. update image tags and `kubectl rollout status` for `api-gateway`, `ml-worker`, `frontend`, workers;
  4. run post-deploy smoke checks (`/health/live`, `/health/ready`, authenticated API call, frontend HTTP 200);
  5. rollback (`kubectl rollout undo`) automatically or document manual rollback.

### 6.6 Probes, ingress and frontend
- Add readiness/liveness probes for frontend (HTTP `/`), readiness for feed/scheduler workers if they expose health endpoints; otherwise add lightweight health checks or document why absent.
- Set `securityContext` (`runAsNonRoot: true`, `allowPrivilegeEscalation: false`, read-only root filesystem where possible) — Dockerfiles already run as non-root users.
- Verify ingress routes `/api` and `/ws` to `api-gateway` and `/` to `frontend`; set WebSocket proxy timeouts/annotations if ingress controller requires them.
- Build frontend with same-origin public URLs and `NEXT_PUBLIC_AUTH_REQUIRED=true`; confirm CORS allows the ingress origin.

### 6.7 Monitoring and observability
- Align `deploy/monitoring/prometheus.yml` targets with the deployed service names (`api-gateway.quantcopilot.svc.cluster.local:8000`, `ml-worker.quantcopilot.svc.cluster.local:8100`) or patch per environment.
- Either add Prometheus/Grafana manifests (with PVC + secret-backed admin password) or document managed monitoring; do not expose unauthenticated Grafana/MLflow publicly.
- Add alerts for API readiness failures, ML worker not ready, migration Job failure, and error-rate spikes.

**Exit criteria:**
- `kubectl apply --dry-run=server` succeeds on the target cluster for all manifests.
- Staging release reaches all pods Ready, migration Job Completed, smoke checks pass, dashboards show targets UP.

---

## 7. Phase 4 — Release flow, verification and rollback (1 day)

### 7.1 End-to-end release workflow
Files: `.github/workflows/cd.yml`

```text
tag vX.Y.Z (or workflow_dispatch)
  -> build & push api, ml-worker, frontend images (sha + tag)
  -> verify checkpoint manifest checksums
  -> deploy staging: migration Job -> image update -> rollout status -> smoke checks
  -> manual approval (production environment)
  -> deploy production: migration Job -> canary/rolling update -> rollout status -> smoke checks
  -> automatic rollback on failed rollout/smoke
```

- Gate production on the `production` GitHub Environment reviewers.
- Store `KUBE_CONFIG_STAGING` / `KUBE_CONFIG_PRODUCTION` as environment secrets; encode as base64 or use a service account token.
- Keep deploy steps behind `vars.DEPLOY_ENABLED == 'true'` only if a cluster is intentionally absent; otherwise remove the dead gate.
- Publish release notes with image digests (not just tags).

### 7.2 Verification matrix (run before first production cut)

| Check | Command / action | Expected |
|---|---|---|
| Backend tests | `pytest backend/tests ml_service/tests -q` | all pass (1 known skip allowed) |
| Frontend checks | `npx tsc --noEmit && npm test && npm run build` | clean / pass |
| E2E | `npx playwright test` against staging build with `AUTH_REQUIRED=true` | pass |
| Compose staging smoke | `docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build` then curl health endpoints | HEALTHY, strict mode on |
| Container smoke | CI `containers` job runs each image and checks health | pass |
| K8s dry-run | `kubectl apply --dry-run=server -k deploy/k8s/overlays/staging` | accepted |
| Migration | alembic Job on staging DB | completed, idempotent on rerun |
| Rollout | CD deploy to staging; then production with approval | all pods Ready, smoke green |
| Rollback | `kubectl rollout undo deployment/api-gateway` and CD re-deploy previous tag | previous version healthy |
| Strict/offline behavior | staging cut with feeds off | explicit 503/`unavailable` responses, no synthetic numbers |

### 7.3 Runbook
Files: `deploy/README.md`

Include:
- prerequisites (cluster, managed DB/Redis, DNS, TLS/cert-manager, GHCR access, checkpoint bucket);
- how to create secrets and run migrations;
- how to deploy staging/production and roll back;
- how to refresh model checkpoints;
- how to verify strict-mode feeds and broker credentials;
- incident contacts / alert routing placeholders.

---

## 8. File change map

| File | Action | Phase |
|---|---|---|
| `.github/workflows/cd.yml` | Fix API build context, GHCR login/push, image names/tags, frontend build args, real deploy/migration/rollout/smoke steps | 1, 4 |
| `.github/workflows/ci.yml` | Add image runtime smoke, compose up smoke, tighten Trivy policy | 1 |
| `backend/app/main.py` | `/health/ready` returns 503 when Postgres/Redis unavailable + tests | 2 |
| `backend/tests/test_health_ready.py` (new) | Ready 200/503 coverage | 2 |
| `.env.production.example` (new) | Production env template + required values | 2 |
| `docker-compose.prod.yml` (new) | Production override, restart policies, internal-only datastores, migrate profile | 2 |
| `deploy/k8s/deployments.yaml` → `deploy/k8s/base/**` + overlays | Canonical images, probes, secrets refs, checkpoint PVC, DB/Redis option, ingress per env | 3 |
| `deploy/k8s/secret.example.yaml` (new) | Required secret keys without values | 3 |
| `deploy/k8s/migrate-job.yaml` or Job in base | Alembic upgrade Job before rollout | 3 |
| `deploy/monitoring/prometheus.yml` | Fix k8s target DNS; document env patching | 3 |
| `deploy/README.md` (new) | Deploy/runbook/rollback/checkpoint docs | 4 |
| `ml_service/checkpoint_manifest.json` (or generated by release) | Model artifact checksums/version | 3 |

---

## 9. Sequenced commit plan (suggested)

1. `ci: fix release build contexts, GHCR auth and canonical image names`
2. `ci: add container runtime smoke tests and compose smoke job`
3. `fix(api): return 503 from readiness when dependencies are unavailable`
4. `feat(deploy): add production env template, compose override and migration step`
5. `feat(k8s): complete manifests with secrets, data stores, checkpoint delivery and probes`
6. `feat(release): wire migrations, rollout verification, smoke checks and runbook`

---

## 10. Risks and decisions needed before Phase 2

1. **Target platform:** single VM with Docker Compose vs managed containers vs Kubernetes. The plan supports all three; the chosen path determines how much of Phase 3 is required.
2. **Managed vs in-cluster Postgres/Redis:** managed is recommended for backups/HA; in-cluster requires StatefulSets, PVCs, and backup jobs.
3. **Checkpoint storage:** object storage bucket vs GitHub Release asset vs committed artifacts. Artifacts are ~hundreds of MB and must stay out of normal git.
4. **Public URLs and DNS/TLS:** decide `app.<domain>` and whether frontend and API share the same origin (recommended so a single frontend build works across environments).
5. **Live data credentials:** production `DATA_STRICT_MODE=true` implies real feed credentials; decide `KITE`/`DHAN`/Yahoo mix and confirm whether L2-dependent alpha factors remain intentionally unavailable.
6. **Deployment environment access:** who can approve production, who owns GHCR package permissions and cluster secrets.

**Definition of done for this plan:** a release tag deploys to staging automatically, passes migrations + rollout + smoke checks, requires approval for production, and can roll back cleanly; the compose path reaches the same healthy state with strict mode enabled.

---

## 11. Implementation record (2026-12-29)

### Delivered commits on `main`

| Commit | Scope |
|---|---|
| `3a710f5` | Repository hygiene: docs moved to `docs/`, utility scripts to `scripts/`, `archive/` ignored |
| `dbbc55e` | `/health/ready` returns HTTP 503 when Postgres or Redis are unavailable, with regression tests (`backend/tests/test_health_ready.py`) |
| `10b0900` | `.env.production.example`, `docker-compose.prod.yml` override, container healthchecks |
| `f5f069d` | Kustomize base/overlays, optional in-cluster datastores, checkpoint SHA-256 sync/verify (`ml_service/checkpoint_sync.py`), cluster monitoring |
| `58f1e28` | Release workflow build contexts and GHCR push, CI container build + runtime/compose smoke tests, CD migrations/rollout/smoke/rollback, `deploy/README.md` |
| `1bdd3df` | Cap `torch<2.16` in `ml_service/requirements.txt` (torch-geometric import break) and update stale auth-gate selector in `frontend/e2e/smoke.spec.ts` |
| `af68b59` | Record implementation status, verification evidence, and operator prerequisites in this document (§11) |
| `8fff490` | Resolve gateway cache paths via `backend/app/paths.py` so the container layout (`/app/app` + `/app/ml_service`) no longer attempts to create `/ml_service`; regression tests in `backend/tests/test_deployment_paths.py` |

### Gap disposition

- G1–G4: addressed in `.github/workflows/cd.yml` (repo-root build contexts, GHCR login/push for tag + `workflow_dispatch`, canonical image names, migration Job, rollout status, smoke checks, rollback).
- G5, G6, G10: addressed in `deploy/k8s/` (managed `ExternalName` datastores with optional in-cluster StatefulSets, `checkpoints-pvc` + sync Job + `verify-checkpoints` initContainer, in-cluster Prometheus/Grafana with corrected scrape targets).
- G7, G8, G12: addressed in `.env.production.example`, `docker-compose.prod.yml`, frontend build args, and production settings validation in `backend/app/config.py`; strict mode still intentionally shows unavailable states when real feeds/credentials are absent.
- G9: addressed by `dbbc55e`.
- G11: CI now builds API, ML worker, and frontend images and runs runtime + compose smoke tests (`.github/workflows/ci.yml` `containers` job). CI run 19 on `af68b59` passed the three images' builds and exposed a container-only gateway startup failure (see below), fixed in `8fff490`. Docker is not installed on the development host, so local container builds remain unverified outside CI.

### Baseline verification fixes (2026-12-29)

Two pre-existing CI failures on `main` (present since 2026-12-14/17, before the deployment work) were reproduced locally and fixed:

1. **Backend + ML gates** failed at collection with exit code 2. `torch==2.16.0` removed `torch.jit.script`, but `torch-geometric==2.8.1` calls it at import time (`SelectOutput = torch.jit.script(SelectOutput)`), breaking `import app.main`. `ml_service/requirements.txt` now caps `torch>=2.0.0,<2.16`; verified with Python 3.11 + `torch==2.15.0` + `torch-geometric==2.8.1`.
2. **Playwright auth + OMS smoke** failed because `frontend/e2e/smoke.spec.ts` still matched the old auth-gate copy "Sign in to the multi-tenant trading workstation"; `AuthGate.tsx` now renders "Sign in to your trading account." The selector was updated to match, and all 5 Playwright tests pass locally against a production build with `NEXT_PUBLIC_AUTH_REQUIRED=true`.

### Container runtime fix (CI run 19, 2026-12-29)

CI run 19 on `af68b59` passed Backend + ML gates, Frontend typecheck + build, and Playwright, and all three container images built. It failed in the `containers` job at "Runtime smoke test" because the API gateway container exited on import:

- `backend/Dockerfile` copies `backend/app` to `/app/app` (no `backend/` directory level), while `live_market_service.py`, `nse_market.py`, `portfolio.py`, and `daily_gnn_service.py` resolved `ml_service/data_cache` by walking three `..` levels from `__file__`. In the container that resolved to `/ml_service/data_cache`, and `os.makedirs` raised `PermissionError: [Errno 13] Permission denied: '/ml_service'` as the non-root `appuser`.
- Fix (`8fff490`): new `backend/app/paths.py` walks up from `__file__` to find the `ml_service` package directory (supporting both `<repo>/backend/app` and `/app/app` layouts, plus `ML_SERVICE_DIR` / `ML_DATA_CACHE_DIR` overrides and an ephemeral temp fallback if the cache directory is not writable). All four backend modules now use `ml_data_cache_dir()`.
- Regression tests: `backend/tests/test_deployment_paths.py` covers checkout layout, container layout, env override, non-writable fallback, and asserts the gateway module cache constants stay under `ml_service/data_cache`.
- Local verification: a simulated container tree (`app/` = `backend/app`, `ml_service/` = the four files copied by `backend/Dockerfile`, no `backend/` level) imports `app.main` successfully and resolves every cache path under `<sim>/ml_service/data_cache`; targeted tests pass (7 passed).

### Local verification evidence (2026-12-29)

- `pytest backend/tests ml_service/tests -q` from a clean checkout of `58f1e28`: 177 passed, 1 skipped (Python 3.13 venv).
- Python 3.11 clean-dependency environment (latest remaining unpinned deps + `torch==2.15.0`, `torch-geometric==2.8.1`, matching CI): `pytest backend/tests ml_service/tests -q` from a clean checkout → 177 passed, 1 skipped (exit 0). With `torch==2.16.0` the same environment failed collection with exit code 2 (3 errors) until the `<2.16` cap was applied.
- Locked model accuracy gate (`python -m ml_service.tests.test_model_gates`): all 11 locked checks pass; stretch targets reported as informational only.
- CI config sanity (`YAML parse` + `python -m ml_service.checkpoint_sync --verify --manifest-only`): passing.
- `npx tsc --noEmit`, `npm test` (vitest), `npm run build`: passing.
- Playwright (`e2e/smoke.spec.ts` + `e2e/trl6.spec.ts`, 5 tests) against a production frontend build and live local API gateway: 5 passed.
- `python -m ml_service.checkpoint_sync --verify --manifest-only`: passing (manifest-only; heavy model artifacts are gitignored and not present in a clean checkout).
- `kubectl kustomize deploy/k8s/overlays/staging` and `.../production`: render successfully (kubectl v1.38.0 / Kustomize v5.8.3).
- Container-layout simulation of the API gateway image (`/app/app` + `/app/ml_service`, no `backend/` level): `import app.main` succeeds, all gateway cache paths resolve inside `<sim>/ml_service/data_cache`, and `backend/tests/test_deployment_paths.py` passes.

### Remaining operator prerequisites (not repo work)

1. Create GitHub environments `staging` and `production` (required reviewers on `production`) and configure `KUBE_CONFIG_STAGING`, `KUBE_CONFIG_PRODUCTION`, `GHCR_READ_TOKEN`, `CHECKPOINT_STORAGE_*`, `STAGING_API_URL`, `PRODUCTION_API_URL` variables/secrets.
2. Replace placeholder ingress hosts (`app.staging.example.com`, `app.example.com`) and TLS secret names with real DNS/TLS values.
3. Upload the heavy model checkpoints to the configured object storage / release asset location so `checkpoints-sync` and ML worker `/health/ready` can succeed in-cluster.
4. Supply production broker/live-feed credentials (`FEED_MODE=KITE` / `KITE_*`, or chosen providers) and confirm intended `DATA_STRICT_MODE=true` unavailable states.
5. Confirm the selected deployment target (single-VM Compose vs Kubernetes) and run the first staging release (`vX.Y.Z` tag or `workflow_dispatch`) to validate container builds and rollout end-to-end.
